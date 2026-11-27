#!/usr/bin/env bash
# Provision a NEW Ubuntu GPU node (GPU driver must already be installed).
# Does NOT replace NVIDIA drivers, reboot the machine, configure SSH or touch Central.
set -Eeuo pipefail
export PATH="$HOME/.local/bin:$PATH"

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${ISTOKI_MODELS_ROOT:-$HOME/Desktop/istoki-models}"
MANUSCRIPT_REV="1325a4d91295a31d24991f20495c2a759957fd91"
POLYSCRIPTOR_REV="52524ed1f7b32c3b983e6533c442cbe197e34fb0"
CRNN_REV="ebb5fc91eb44f40f049bafd74bc95f7c0e2b1ee8"
KANSALLIS_REV="c96846f8809f06b16d2e48dfe0b7d211bf5eb49b"

die() { echo "ERROR: $*" >&2; exit 1; }
[[ "$EUID" -ne 0 ]] || die "Run as a regular user, without sudo."
[[ "$(uname -s)" == "Linux" ]] || die "This bootstrap supports Linux only."
[[ -r /etc/os-release ]] || die "Cannot identify distribution"
# shellcheck disable=SC1091
source /etc/os-release
[[ "$ID" == "ubuntu" ]] || die "Expected Ubuntu; detected $ID"
command -v nvidia-smi >/dev/null || die "NVIDIA driver not ready. Install/test the compatible driver separately, then rerun."
nvidia-smi -L || die "NVIDIA GPUs are not responding"
gpu_count="$(nvidia-smi --query-gpu=index --format=csv,noheader | wc -l)"
(( gpu_count >= 3 )) || die "Three GPUs are required for dedicated GPU 0/1/2 mapping; found $gpu_count."
if [[ "$gpu_count" -gt 3 ]]; then
  echo "WARNING: more than three GPUs detected. Verify CUDA_VISIBLE_DEVICES mapping manually."
fi
echo "NVIDIA driver detected; DO NOT install system CUDA toolkit or replace it for this bootstrap."
command -v git >/dev/null || die "Install git first: sudo apt-get install git"
command -v curl >/dev/null || die "Install curl first: sudo apt-get install curl"
command -v uv >/dev/null || die "Install uv first: curl -LsSf https://astral.sh/uv/install.sh | sh ; reopen shell."
mkdir -p "$ROOT"
ROOT="$(cd "$ROOT" && pwd)"

clone_pinned() {
  local url="$1" dir="$2" rev="$3"
  if [[ -d "$dir/.git" ]]; then
    echo "Using existing checkout: $dir"
    # Never reset the user's existing working tree.
    return
  fi
  [[ ! -e "$dir" ]] || die "$dir already exists and is not a git checkout."
  mkdir -p "$dir"
  git -C "$dir" init -q
  git -C "$dir" remote add origin "$url"
  git -C "$dir" fetch --depth 1 origin "$rev"
  git -C "$dir" -c advice.detachedHead=false checkout -q --detach FETCH_HEAD
}

echo "[1/6] Cloning pinned OCR code"
clone_pinned https://github.com/konstantinkozhin/manuscript-ocr.git "$ROOT/manuscript-ocr" "$MANUSCRIPT_REV"
clone_pinned https://github.com/achimrabus/polyscriptor.git "$ROOT/polyscriptor" "$POLYSCRIPTOR_REV"

echo "[2/6] Isolated Python 3.12 environments"
for env in manuscript-gpu crnn kansallis bootstrap; do
  uv venv --python 3.12 --allow-existing "$ROOT/.venv-$env"
done
M="$ROOT/.venv-manuscript-gpu/bin/python"
C="$ROOT/.venv-crnn/bin/python"
K="$ROOT/.venv-kansallis/bin/python"
B="$ROOT/.venv-bootstrap/bin/python"

echo "[3/6] Installing pinned Manuscript OCR + ONNX Runtime for CUDA 11.8"
uv pip install --python "$M" -e "$ROOT/manuscript-ocr"
uv pip install --python "$M" \
  "numpy==1.26.4" "opencv-python==4.10.0.84" "onnxruntime-gpu==1.18.1" \
  "nvidia-cublas-cu11==11.11.3.6" "nvidia-cuda-runtime-cu11==11.8.89" \
  "nvidia-cudnn-cu11==8.9.6.50" "nvidia-curand-cu11==10.3.0.86" \
  "nvidia-cufft-cu11==10.9.0.58" "nvidia-cusolver-cu11==11.4.1.48" \
  "nvidia-cusparse-cu11==11.7.5.86"
uv pip check --python "$M"

echo "[4/6] Installing CUDA 11.8 PyTorch (Pascal sm_61 compatible)"
for py in "$C" "$K"; do
  uv pip install --python "$py" \
    "torch==2.6.0+cu118" "torchvision==0.21.0+cu118" \
    --index-url https://download.pytorch.org/whl/cu118
  uv pip install --python "$py" "numpy==1.26.4" "pillow==11.1.0"
done
uv pip install --python "$K" \
  "transformers==4.49.0" "accelerate==1.5.1" \
  "sentencepiece==0.2.0" "safetensors==0.5.3"
uv pip check --python "$C"
uv pip check --python "$K"

echo "[5/6] Downloading model assets (network and several GB of disk required)"
uv pip install --python "$B" "huggingface-hub==0.36.0"
"$B" - "$ROOT" "$CRNN_REV" "$KANSALLIS_REV" <<'PY'
import sys
from pathlib import Path
from huggingface_hub import snapshot_download
root, crnn_rev, kansallis_rev = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
for repo, revision, dest, files in [
    ("achimrabus/crnn-ctc-russian", crnn_rev, root / "crnn-ctc-russian",
     ["best_model.pt", "symbols.txt", "model_config.json"]),
    ("Kansallisarkisto/cyrillic-large-handwritten", kansallis_rev, root / "kansallisarkisto",
     ["config.json", "generation_config.json", "model.safetensors",
      "processor_config.json", "tokenizer.json", "tokenizer_config.json"]),
]:
    print("Downloading:", repo, "revision:", revision, flush=True)
    snapshot_download(repo_id=repo, revision=revision, local_dir=str(dest),
                      allow_patterns=files)
    for name in files:
        p = dest / name
        if not p.is_file() or p.stat().st_size == 0:
            raise RuntimeError(f"Missing/empty model artifact: {p}")
    print("Downloaded:", repo, flush=True)
PY

# Older Transformers expects the image preprocessing metadata in its own file;
# preserve the model publisher's processor_config.json unmodified.
"$K" - "$ROOT/kansallisarkisto" <<'PY'
import json
import sys
from pathlib import Path
directory = Path(sys.argv[1])
source = json.loads((directory / "processor_config.json").read_text())
processor = source["image_processor"]
processor["image_processor_type"] = "BitImageProcessor"
(directory / "preprocessor_config.json").write_text(
    json.dumps(processor, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
)
PY

echo "[6/6] Building verified Manuscript registry cache"
MANUSCRIPT_HOME="$HOME/.manuscript" "$M" "$HERE/prepare_manuscript.py"
echo
echo "Models installed at: $ROOT"
echo "Now register and enable systemd services:"
echo "ISTOKI_MODELS_ROOT=\"$ROOT\" bash \"$HERE/install.sh\""
echo "Then check with: bash \"$HERE/ocr-control.sh\" status"
echo "Reverse SSH is a separate step, after edge credentials are provisioned."
