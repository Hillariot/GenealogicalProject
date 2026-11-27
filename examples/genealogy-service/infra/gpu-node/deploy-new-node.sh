#!/usr/bin/env bash
# Guided full installation from a clean Ubuntu host with NVIDIA driver already working.
set -Eeuo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export PATH="$HOME/.local/bin:$PATH"

if [[ "${1:-}" != "--confirm-new-node" ]]; then
  cat >&2 <<'HELP'
This installs OS libraries, isolated OCR Python environments, model files
(several gigabytes), and creates enabled systemd services.
It does NOT install the NVIDIA driver, configure edge, or expose ports.
Do NOT use it for an already-working GPU node.
Usage: bash deploy-new-node.sh --confirm-new-node
HELP
  exit 2
fi
[[ "$EUID" -ne 0 ]] || { echo "Run without sudo (as the intended service user)." >&2; exit 1; }
nvidia-smi -L || { echo "NVIDIA driver not ready. Follow DRIVER.md first." >&2; exit 1; }
bash "$HERE/bootstrap-prereqs.sh"
bash "$HERE/bootstrap-fresh.sh"
bash "$HERE/install.sh"
bash "$HERE/doctor.sh"
echo "GPU node installed. Reverse SSH requires provisioning the edge account; see REVERSE_SSH.md."
