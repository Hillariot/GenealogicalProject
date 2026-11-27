#!/usr/bin/env bash
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"

# Run as the normal owner of ~/Desktop/istoki-models (not as root).
ROOT="${ISTOKI_MODELS_ROOT:-$HOME/Desktop/istoki-models}"
SRC="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
USER_NAME="$(id -un)"
[[ "$EUID" -ne 0 ]] || { echo "Run without sudo: sudo is used only for systemd installation" >&2; exit 1; }
for name in .venv-manuscript-gpu .venv-crnn .venv-kansallis; do
  [[ -x "$ROOT/$name/bin/python" ]] || { echo "Missing $ROOT/$name" >&2; exit 1; }
done
command -v uv >/dev/null || { echo "uv not found" >&2; exit 1; }
uv venv --python 3.12 "$ROOT/.venv-gpu-gateway"
uv pip install --python "$ROOT/.venv-gpu-gateway/bin/python" fastapi 'uvicorn[standard]' httpx python-multipart
for name in .venv-manuscript-gpu .venv-crnn .venv-kansallis; do
  uv pip install --python "$ROOT/$name/bin/python" fastapi 'uvicorn[standard]' python-multipart
done

printf 'Provide the SAME 32+ character token you will put on central: '
read -rs TOKEN
echo
[[ ${#TOKEN} -ge 32 && "$TOKEN" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "Token must be 32+ URL-safe characters" >&2; exit 1; }
# The Manuscript registry resolves model metadata and copies verified local weights
# into ~/.manuscript/models; it needs this narrowly scoped writable cache.
mkdir -p "$HOME/.manuscript/registries" "$HOME/.manuscript/models"
sudo install -d -m 750 /etc/istoki
# Secrets never enter the Git repository; only root may read this file.
printf 'ISTOKI_GPU_TOKEN=%s\n' "$TOKEN" | sudo tee /etc/istoki/gpu-node.env >/dev/null
sudo chown root:root /etc/istoki/gpu-node.env
sudo chmod 600 /etc/istoki/gpu-node.env
for engine in manuscript crnn kansallis gateway; do
  unit="istoki-gpu-$engine.service"
  temp="$(mktemp)"
  # Limit the exception to the manuscript worker; other units keep HOME read-only.
  EXTRA_READ_WRITE=""
  if [[ "$engine" == "manuscript" ]]; then
    EXTRA_READ_WRITE="ReadWritePaths=$HOME/.manuscript"
  fi
  cat > "$temp" <<UNIT
[Unit]
Description=Istoki GPU OCR $engine
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=$USER_NAME
WorkingDirectory=$SRC
EnvironmentFile=/etc/istoki/gpu-node.env
Environment=ISTOKI_MODELS_ROOT=$ROOT
ExecStart=/usr/bin/bash $SRC/run-service.sh $engine
Restart=always
RestartSec=10
TimeoutStartSec=180
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$ROOT
$EXTRA_READ_WRITE
LimitNOFILE=8192

[Install]
WantedBy=multi-user.target
UNIT
  sudo install -m 644 "$temp" "/etc/systemd/system/$unit"
  rm -f "$temp"
done
sudo systemctl daemon-reload
sudo systemctl enable --now istoki-gpu-manuscript istoki-gpu-crnn istoki-gpu-kansallis istoki-gpu-gateway
echo "Services installed; gateway listens only on 127.0.0.1:8100."
echo "Next: provision reverse SSH using setup-reverse-ssh.sh and the dedicated edge tunnel account."
echo "Check: systemctl status 'istoki-gpu-*' --no-pager"
