#!/usr/bin/env bash
set -euo pipefail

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

printf '\nProvide the PRIVATE VPN interface address (e.g. 10.77.0.3): '
read -r VPN_IP
[[ "$VPN_IP" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "Invalid IPv4 address" >&2; exit 1; }
printf 'Provide the SAME 32+ character token you will put on central: '
read -rs TOKEN
echo
[[ ${#TOKEN} -ge 32 && "$TOKEN" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "Token must be 32+ URL-safe characters" >&2; exit 1; }
sudo install -d -m 750 /etc/istoki
# Secrets never enter the Git repository; only root may read this file.
printf 'ISTOKI_GPU_TOKEN=%s\nGPU_NODE_BIND_IP=%s\n' "$TOKEN" "$VPN_IP" | sudo tee /etc/istoki/gpu-node.env >/dev/null
sudo chown root:root /etc/istoki/gpu-node.env
sudo chmod 600 /etc/istoki/gpu-node.env
for engine in manuscript crnn kansallis gateway; do
  unit="istoki-gpu-$engine.service"
  temp="$(mktemp)"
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
LimitNOFILE=8192

[Install]
WantedBy=multi-user.target
UNIT
  sudo install -m 644 "$temp" "/etc/systemd/system/$unit"
  rm -f "$temp"
done
sudo systemctl daemon-reload
sudo systemctl enable --now istoki-gpu-manuscript istoki-gpu-crnn istoki-gpu-kansallis istoki-gpu-gateway
echo "Services installed. Firewall must restrict port 8100 to the trusted VPN peer."
echo "Check: systemctl status 'istoki-gpu-*' --no-pager"
