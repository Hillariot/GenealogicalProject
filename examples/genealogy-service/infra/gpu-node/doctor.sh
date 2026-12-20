#!/usr/bin/env bash
# Read-only local diagnostic. Never prints keys, model contents, or bearer tokens.
set -uo pipefail
ROOT="${ISTOKI_MODELS_ROOT:-$HOME/Desktop/istoki-models}"
echo "=== Host ==="
uname -srm
command -v nvidia-smi >/dev/null && nvidia-smi --query-gpu=index,name,memory.total --format=csv,noheader || echo "NVIDIA driver unavailable"
echo "=== Models and environments ==="
for p in \
  .venv-manuscript-gpu/bin/python .venv-crnn/bin/python .venv-kansallis/bin/python \
  .venv-gpu-gateway/bin/python manuscript-ocr crnn-ctc-russian/best_model.pt \
  crnn-ctc-russian/symbols.txt polyscriptor/inference_pylaia_native.py \
  kansallisarkisto/model.safetensors kansallisarkisto/preprocessor_config.json; do
  if [[ -e "$ROOT/$p" ]]; then echo "OK  $p"; else echo "MISSING $p"; fi
done
echo "=== systemd unit state ==="
for n in manuscript crnn kansallis gateway reverse-ssh; do
  unit="istoki-gpu-$n.service"
  if systemctl list-unit-files "$unit" --no-legend 2>/dev/null | grep -q "^$unit"; then
    printf "%-35s enabled=%-10s active=%s\n" "$unit" \
      "$(systemctl is-enabled "$unit" 2>/dev/null || true)" \
      "$(systemctl is-active "$unit" 2>/dev/null || true)"
  fi
done
echo "=== Local HTTP readiness (OCR does not run on these requests) ==="
for item in 8101:manuscript 8102:crnn 8103:kansallis; do
  port="${item%%:*}"
  name="${item#*:}"
  result="$(curl -sS --max-time 3 "http://127.0.0.1:$port/health" 2>/dev/null)" || result="unavailable"
  printf '%-11s %s\n' "$name" "$result"
done
echo "=== Gateway port (401 without token is correct) ==="
curl -s -o /dev/null -w 'gateway HTTP %{http_code}\n' --max-time 3 http://127.0.0.1:8100/health || true
echo "=== Verify no public listeners on 8100-8103 ==="
ss -lnt | grep -E ':(8100|8101|8102|8103)[[:space:]]' || true
