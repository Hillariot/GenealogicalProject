#!/usr/bin/env bash
set -euo pipefail
# On GPU node, after the edge operator provisions the dedicated "istoki-tunnel"
# SSH account and authorizes this node's public key.
[[ "$EUID" -ne 0 ]] || { echo "Run without sudo" >&2; exit 1; }
EDGE_HOST="${1:?Usage: bash setup-reverse-ssh.sh EDGE_SSH_HOST [SSH_PORT]}"
SSH_PORT="${2:-22}"
[[ "$SSH_PORT" =~ ^[0-9]+$ ]] && ((SSH_PORT >= 1 && SSH_PORT <= 65535)) || exit 2
NODE_USER="$(id -un)"
NODE_HOME="$HOME"
KEY="$NODE_HOME/.ssh/istoki_gpu_ed25519"
mkdir -p "$NODE_HOME/.ssh"
chmod 700 "$NODE_HOME/.ssh"
if [[ ! -f "$KEY" ]]; then
  ssh-keygen -t ed25519 -N '' -f "$KEY" -C "istoki-gpu-reverse-tunnel"
fi
chmod 600 "$KEY"
echo
echo "Add the following PUBLIC key on the edge to the dedicated tunnel account:"
cat "$KEY.pub"
echo
echo "Verify the edge host SSH fingerprint using an independent trusted channel,"
echo "then add that host key to $NODE_HOME/.ssh/known_hosts."
echo "This script does NOT disable SSH host-key verification."
read -r -p "Have you provisioned edge account/key and pinned its SSH host key? [yes/NO] " ANSWER
[[ "$ANSWER" == "yes" ]] || exit 1
SSH_KNOWN="$NODE_HOME/.ssh/known_hosts"
[[ -s "$SSH_KNOWN" ]] || { echo "known_hosts missing" >&2; exit 1; }
tmp="$(mktemp)"
cat > "$tmp" <<UNIT
[Unit]
Description=Istoki GPU reverse SSH tunnel to edge
Wants=network-online.target
After=network-online.target istoki-gpu-gateway.service
Requires=istoki-gpu-gateway.service

[Service]
Type=simple
User=$NODE_USER
WorkingDirectory=$NODE_HOME
ExecStart=/usr/bin/ssh -N -T -p $SSH_PORT -i $KEY -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=20 -o ServerAliveCountMax=3 -R 127.0.0.1:18101:127.0.0.1:8100 istoki-tunnel@$EDGE_HOST
Restart=always
RestartSec=10
StartLimitIntervalSec=0
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$NODE_HOME/.ssh
[Install]
WantedBy=multi-user.target
UNIT
sudo install -m 644 "$tmp" /etc/systemd/system/istoki-gpu-reverse-ssh.service
rm -f "$tmp"
sudo systemctl daemon-reload
sudo systemctl enable --now istoki-gpu-reverse-ssh.service
echo "Check: sudo journalctl -u istoki-gpu-reverse-ssh -n 40 --no-pager"
