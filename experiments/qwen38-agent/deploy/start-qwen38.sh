#!/usr/bin/env bash
set -euo pipefail

ROOT="$HOME/istoki-tools/llama-b12648/runtime"
SERVER="$ROOT/llama-b12648/llama-server"
MODEL="$HOME/istoki-models/qwen3.8-27b/Qwen3.8-27B-UD-IQ3_XXS.gguf"

LIBDIRS="$(
  find "$ROOT" \( -type f -o -type l \) \
    -name '*.so*' -printf '%h\n' |
  sort -u | paste -sd: -
)"

export LD_LIBRARY_PATH="${LIBDIRS}${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CUDA_VISIBLE_DEVICES=1,2

exec "$SERVER" \
  -m "$MODEL" \
  --split-mode layer \
  --tensor-split 1,1 \
  -ngl 99 \
  -c 4096 \
  -np 1 \
  --cache-ram 0 \
  --ctx-checkpoints 0 \
  -b 64 \
  -ub 32 \
  -t 4 \
  --host 127.0.0.1 \
  --port 18083
