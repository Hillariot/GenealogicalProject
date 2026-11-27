#!/usr/bin/env bash
set -euo pipefail
ENGINE="${1:?engine required}"
ROOT="${ISTOKI_MODELS_ROOT:-$HOME/Desktop/istoki-models}"
SRC="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
case "$ENGINE" in
 manuscript)
   export CUDA_VISIBLE_DEVICES=0 OCR_ENGINE=manuscript
   PY="$ROOT/.venv-manuscript-gpu/bin/python"
   SITE="$ROOT/.venv-manuscript-gpu/lib/python3.12/site-packages"
   for sub in cublas cuda_runtime cudnn curand cufft cusolver cusparse; do
     export LD_LIBRARY_PATH="$SITE/nvidia/$sub/lib:${LD_LIBRARY_PATH:-}"
   done
   exec "$PY" -m uvicorn ocr_engine:app --host 127.0.0.1 --port 8101 --workers 1 ;;
 crnn)
   export CUDA_VISIBLE_DEVICES=1 OCR_ENGINE=crnn
   exec "$ROOT/.venv-crnn/bin/python" -m uvicorn ocr_engine:app --host 127.0.0.1 --port 8102 --workers 1 ;;
 kansallis)
   export CUDA_VISIBLE_DEVICES=2 OCR_ENGINE=kansallis
   exec "$ROOT/.venv-kansallis/bin/python" -m uvicorn ocr_engine:app --host 127.0.0.1 --port 8103 --workers 1 ;;
 gateway)
   [[ -n "${GPU_NODE_BIND_IP:-}" ]] || { echo "GPU_NODE_BIND_IP is required" >&2; exit 1; }
   exec "$ROOT/.venv-gpu-gateway/bin/python" -m uvicorn gateway:app --host "$GPU_NODE_BIND_IP" --port 8100 --workers 1 ;;
 *) echo "Unknown engine" >&2; exit 2 ;;
esac
