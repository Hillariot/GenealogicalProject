#!/usr/bin/env bash
# Ubuntu system prerequisites only. NVIDIA driver installation is explicitly excluded.
set -Eeuo pipefail
[[ "$EUID" -ne 0 ]] || { echo "Run without sudo: sudo is invoked only for apt" >&2; exit 1; }
source /etc/os-release
[[ "$ID" == "ubuntu" ]] || { echo "Ubuntu required" >&2; exit 1; }
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  ca-certificates curl git openssh-client openssl \
  libgl1 libglib2.0-0 libgomp1
if ! command -v uv >/dev/null; then
  echo "uv not found. Installing official Astral uv user tool."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
command -v uv >/dev/null || {
  echo "uv installed but not on PATH; open a new shell or add ~/.local/bin"; exit 1;
}
command -v nvidia-smi >/dev/null || {
  echo "NVIDIA driver not detected. Bootstrap will not install a driver automatically."
  echo "Install the driver suitable for the actual GPUs and Ubuntu, reboot, then run bootstrap-fresh.sh."
  exit 2
}
nvidia-smi -L
echo "Prerequisites ready. Now run: bash bootstrap-fresh.sh"
