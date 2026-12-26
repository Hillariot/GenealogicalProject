#!/usr/bin/env bash
# Live acceptance against an existing worker image and model nodes.
# The only PostgreSQL operation is the explicitly READ ONLY snapshot query.
set -euo pipefail
umask 077

usage() {
  cat >&2 <<'EOF'
Usage:
  bash infra/verify-semantic-v3.3.7.sh --worker CONTAINER \
      --reference-job JOB_ID [--target-gold /private/5183.json] \
      [--reference-gold /private/10672.json] [--grammar-probe]

  --target-job JOB_ID       Default: id_ee883c73c1d243d0858e7b8c2d735e39
  --candidate-sha SHA       Required for a source archive without .git
  --target-version ID       Optional immutable input version
  --reference-version ID    Optional immutable input version
  --reference-gold FILE     Also serves as source if no reference job is available
  --target-gold FILE        Private annotated JSON (text, people, parents, marriages, surname_changes)
  --capture-dir DIR         Optional owned mode-0700 directory outside all Git checkouts
  --capture-ttl SECONDS     Default 3600; run the documented prune command afterward
  --max-calls N             New calls per full experiment, default 16
  --max-tokens N            New reserved tokens per experiment, default 200000
  --max-cycles N            Default 4
  --deadline SECONDS        Default 300 per phase

Run during an idle NLP period. Stdout contains JSON reports only.
The script never deploys, builds, restarts or updates a production container.
EOF
}

worker=""
candidate_sha=""
target_job="id_ee883c73c1d243d0858e7b8c2d735e39"
target_version=""
reference_job=""
reference_version=""
target_gold=""
reference_gold=""
capture=""
capture_ttl=3600
max_calls=16
max_tokens=200000
max_cycles=4
deadline=300
grammar=0

while (( $# )); do
  case "$1" in
    --worker) worker="${2:?Missing worker}"; shift 2 ;;
    --candidate-sha) candidate_sha="${2:?Missing SHA}"; shift 2 ;;
    --target-job) target_job="${2:?Missing target job}"; shift 2 ;;
    --target-version) target_version="${2:?Missing target version}"; shift 2 ;;
    --reference-job) reference_job="${2:?Missing reference job}"; shift 2 ;;
    --reference-version) reference_version="${2:?Missing reference version}"; shift 2 ;;
    --target-gold) target_gold="${2:?Missing target gold}"; shift 2 ;;
    --reference-gold) reference_gold="${2:?Missing reference gold}"; shift 2 ;;
    --capture-dir) capture="${2:?Missing capture directory}"; shift 2 ;;
    --capture-ttl) capture_ttl="${2:?Missing retention}"; shift 2 ;;
    --max-calls) max_calls="${2:?Missing calls}"; shift 2 ;;
    --max-tokens) max_tokens="${2:?Missing tokens}"; shift 2 ;;
    --max-cycles) max_cycles="${2:?Missing cycles}"; shift 2 ;;
    --deadline) deadline="${2:?Missing deadline}"; shift 2 ;;
    --grammar-probe) grammar=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
done
[[ -n "$worker" && ( -n "$reference_job" || -n "$reference_gold" ) ]] || { usage; exit 2; }

service="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
candidate_dirty=false
if repo="$(git -C "$service" rev-parse --show-toplevel 2>/dev/null)"; then
  checked_sha="$(git -C "$service" rev-parse HEAD)"
  [[ -z "$candidate_sha" || "$candidate_sha" == "$checked_sha" ]] || { echo "Candidate SHA differs from checkout." >&2; exit 2; }
  candidate_sha="$checked_sha"
  [[ -z "$(git -C "$service" status --porcelain -- .)" ]] || candidate_dirty=true
else
  repo="$service"
fi
[[ "$candidate_sha" =~ ^[0-9a-f]{40}$ ]] || { echo "Supply the full candidate SHA for an exported archive." >&2; exit 2; }
repo="$(realpath -- "$repo")"
exporter="$service/services/extraction/export_semantic_v337.py"
runner="/candidate/services/extraction/verify_semantic_v337_server.py"
[[ -f "$exporter" && -f "$service/services/extraction/verify_semantic_v337_server.py" ]]

outside_git() {
  local path="$1"
  case "$path" in "$repo"|"$repo"/*) return 1 ;; esac
  ! git -C "$(dirname -- "$path")" rev-parse --is-inside-work-tree >/dev/null 2>&1
}

private_file() {
  local path
  path="$(realpath -- "$1")"
  [[ -f "$path" ]] && outside_git "$path" || { echo "Private fixture must be outside Git." >&2; return 2; }
  printf '%s\n' "$path"
}
[[ -z "$target_gold" ]] || target_gold="$(private_file "$target_gold")"
[[ -z "$reference_gold" ]] || reference_gold="$(private_file "$reference_gold")"

temp_root="$(realpath -- "${TMPDIR:-/tmp}")"
outside_git "$temp_root/placeholder" || { echo "TMPDIR must be outside Git." >&2; exit 2; }
work="$(mktemp -d "$temp_root/genealogy-v337.XXXXXXXX")"
cleanup() {
  # mktemp allocated this directory immediately above; source checkout and production
  # mounts are never cleanup targets.
  case "$work" in "$temp_root"/genealogy-v337.*) rm -rf -- "$work" ;; esac
}
trap cleanup EXIT

docker_id="$(docker inspect --type container --format '{{.Id}}' "$worker")"
[[ "$(docker inspect --type container --format '{{.State.Running}}' "$docker_id")" == true ]]
image="$(docker inspect --type container --format '{{.Image}}' "$docker_id")"
echo "Candidate commit: $candidate_sha; using existing worker image dependencies." >&2
printf '{"candidate_sha":"%s","candidate_dirty":%s,"status":"starting"}\n' "$candidate_sha" "$candidate_dirty"

export_args=(--target-job "$target_job")
[[ -z "$target_version" ]] || export_args+=(--target-version "$target_version")
[[ -z "$reference_job" ]] || export_args+=(--reference-job "$reference_job")
[[ -z "$reference_version" ]] || export_args+=(--reference-version "$reference_version")
# No TTY, shell variable expansion inside the query, or secrets in CLI arguments.
docker exec -i "$docker_id" python - "${export_args[@]}" < "$exporter" > "$work/snapshot.json"
[[ -s "$work/snapshot.json" ]]

mounts=(--mount "type=bind,src=$service,dst=/candidate,readonly"
        --mount "type=bind,src=$work,dst=/private")
[[ -z "$target_gold" ]] || mounts+=(--mount "type=bind,src=$target_gold,dst=/target-gold.json,readonly")
[[ -z "$reference_gold" ]] || mounts+=(--mount "type=bind,src=$reference_gold,dst=/reference-gold.json,readonly")
capture_args=()
if [[ -n "$capture" ]]; then
  capture="$(realpath -m -- "$capture")"
  outside_git "$capture" || { echo "Capture destination must be outside Git." >&2; exit 2; }
  [[ -d "$capture" ]] || mkdir -m 700 -- "$capture"
  [[ "$(stat -c '%a:%u' "$capture")" == "700:$(id -u)" ]] || { echo "Capture directory requires owner mode 0700." >&2; exit 2; }
  mounts+=(--mount "type=bind,src=$capture,dst=/capture")
  capture_args=(--capture /capture --capture-ttl "$capture_ttl")
fi

failed=0
phase() {
  local name="$1" schema="$2"
  local gold_args=() schema_args=()
  if [[ "$name" == full-reference && -n "$reference_gold" ]]; then
    gold_args=(--gold /reference-gold.json)
  elif [[ ( "$name" == full-target || "$name" == recover-window ) && -n "$target_gold" ]]; then
    gold_args=(--gold /target-gold.json)
  fi
  [[ "$schema" == 0 ]] || schema_args=(--schema)
  # Re-check production idleness immediately before each independent experiment.
  if ! docker exec -i "$docker_id" python - --check-idle < "$exporter" >/dev/null; then
    printf '{"phase":"%s","status":"not_run_active_or_unavailable_production","acceptance":false}\n' "$name"
    failed=1
    return
  fi
  # Shares only the worker's network namespace for the existing node origins.
  # No production database credentials, storage volumes, Redis or Worker process.
  if ! docker run --rm --pull=never --read-only --network "container:$docker_id" \
      --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
      --tmpfs "/tmp:rw,nosuid,nodev,size=256m" \
      --env PYTHONDONTWRITEBYTECODE=1 --env PYTHONUTF8=1 \
      --env PYTHONPATH=/candidate/services/extraction/src:/candidate/services/genealogy/src \
      "${mounts[@]}" --entrypoint python "$image" "$runner" \
      --snapshot /private/snapshot.json --private-dir /private --phase "$name" \
      --max-calls "$max_calls" --max-tokens "$max_tokens" --max-cycles "$max_cycles" --deadline "$deadline" \
      "${gold_args[@]}" "${schema_args[@]}" "${capture_args[@]}"; then
    failed=1
  fi
}

phase recover-window 0
phase fresh-window 0
phase full-target 0
phase full-reference 0
if [[ "$grammar" == 1 ]]; then
  phase fresh-window 1
fi
exit "$failed"
