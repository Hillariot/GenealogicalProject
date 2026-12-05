#!/usr/bin/env bash
set -euo pipefail

BASE="$HOME/istoki-qwen38-agent"
SOURCE="$(realpath "${1:?Укажите путь к документу}")"

cd "$BASE"

test -f "$SOURCE"

LOG="$(mktemp "$BASE/logs/pipeline-XXXXXXXX.log")"

echo "========== ПРОВЕРКА QWEN =========="

curl --noproxy '*' -fsS --max-time 15 \
  http://127.0.0.1:18083/health

echo
echo "========== EXTRACTOR =========="

python3 -u agent.py "$SOURCE" \
  --memory --limit 0 | tee "$LOG"

CACHE="$(sed -n 's/^Кеш: //p' "$LOG" | tail -1)"

test -n "$CACHE"
test -d "$CACHE"

echo "========== AGGREGATOR =========="

python3 aggregator.py "$SOURCE" "$CACHE"

echo "========== REVIEWER =========="

python3 -u reviewer.py "$CACHE"

echo "========== ПОИСК КЕША REVIEWER =========="

REVIEW="$(python3 - "$CACHE" <<'PY'
import sys
import json
import hashlib
from pathlib import Path
import reviewer

cache = Path(sys.argv[1])
first = sorted(cache.glob("chunk_*.json"))[0]

model = json.loads(
    first.read_text(encoding="utf-8")
)["model"]

identity = hashlib.sha256(
    json.dumps(
        [
            reviewer.SYSTEM,
            reviewer.SCHEMA,
            model,
            450,
            600,
            1000
        ],
        sort_keys=True
    ).encode()
).hexdigest()[:12]

print(
    reviewer.BASE / "review"
    / cache.name / identity
)
PY
)"

test -d "$REVIEW"

echo "========== RESOLVER =========="

python3 resolver.py "$SOURCE" "$CACHE" "$REVIEW"

echo "========== РЕЗУЛЬТАТ =========="

echo "$BASE/results/$(basename "$CACHE")/resolved.json"

echo "========== СОСТОЯНИЕ QWEN =========="

systemctl --user show istoki-qwen38.service \
  -p ActiveState \
  -p Result \
  -p MemoryCurrent \
  -p MemorySwapCurrent

echo "PIPELINE_COMPLETE"
