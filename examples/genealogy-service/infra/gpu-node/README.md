# Istoki GPU-node (private, opt-in)

This folder defines a **separate Ubuntu 26.04 GPU node** for the genealogical platform, not the public web frontend. No production service is changed by merging these files alone.

## Topology

Central genealogy worker -> edge private HTTP 18100 -> WireGuard tunnel -> GPU node's WireGuard IP:8100 -> localhost 8101 / 8102 / 8103.

The node uses three distinct NVIDIA P104-100 8 GiB cards and already downloaded local weights. It does **not** download models, change NVIDIA drivers, or install global CUDA.

- 8101 / GPU 0: Manuscript OCR, full-page EAST + TRBA
- 8102 / GPU 1: CRNN-CTC Russian, cropped text **line** only
- 8103 / GPU 2: Kansallisarkisto, cropped text **line** only
- 8100 / private VPN IP: bearer-token authenticated gateway

## Install (after WireGuard interface has its stable private IPv4)

On GPU as regular Linux account, copy or clone this repository, then:

```bash
cd examples/genealogy-service/infra/gpu-node
ISTOKI_MODELS_ROOT="$HOME/Desktop/istoki-models" bash ./install.sh
bash ./ocr-control.sh status
bash ./ocr-control.sh logs gateway
```

The installer installs the FastAPI gateway into `.venv-gpu-gateway` and small API dependencies into the three existing virtualenvs; creates four systemd units `istoki-gpu-{gateway,manuscript,crnn,kansallis}`; enables them for automatic boot startup. It prompts for the **VPN interface IP** and a private 32+ character token. The token must be identical to central's `OCR_NODE_TOKEN`, and is written only to root-owned `/etc/istoki/gpu-node.env` mode 0600. The installed units use the account which ran the installer.

The shell scripts in GitHub may not preserve executable mode; invoke them with `bash` as shown.

**Private transport is mandatory**: limit GPU TCP 8100 to edge's WireGuard IP using firewall rules; NEVER publish ports 8100–8103 to the internet. Ports 8101–8103 listen on loopback only. Configure the edge side using `barbaris-server/docs/ISTOKI_GPU_PRIVATE_EDGE.md`.

## Control and readiness

```bash
bash ./ocr-control.sh start
bash ./ocr-control.sh stop
bash ./ocr-control.sh restart
bash ./ocr-control.sh status
bash ./ocr-control.sh logs manuscript
```

Once the VPN/firewall and token are configured:

```bash
curl -H "Authorization: Bearer $OCR_NODE_TOKEN" "http://GPU_VPN_IP:8100/health"
curl -H "Authorization: Bearer $OCR_NODE_TOKEN" -F "file=@page.jpg" "http://GPU_VPN_IP:8100/v1/ocr/manuscript"
```

Do not put the bearer token in shell history on shared systems. Use protected environment variables or systemd credentials.

## Central configuration

The central `genealogy_api.pipeline:process` recognizes pages via the private GPU node when `OCR_NODE_URL` is set. Add `OCR_NODE_TOKEN` to a protected deployment secret and `OCR_NODE_ENGINE=manuscript` to the **worker** environment. The URL must be `http://EDGE_PRIVATE_IP:18100` and not a public hostname. The existing `PageOutcome` shape and extraction pipeline are preserved. In remote mode `OCR_CATALOG_PATH` and `OCR_WEIGHTS_ROOT` are not needed.

Only full-page Manuscript OCR is wired into the central background worker; CRNN and Kansallisarkisto remain accessible over the private node API for cropped line images, but cannot yet process whole pages. Layout/coordinate results are currently **not provided** by the remote adapter. No claim is made about accuracy.

## Constraints / deployment gates

- Source files were not exercised on the user's GPU host; startup may reveal version-specific OCR APIs (especially the CRNN inference method). Check `systemctl status` and `journalctl -u istoki-gpu-...` first.
- 20 MiB image limit for the gateway; 2 MiB response maximum on central.
- Edge and GPU WireGuard addresses are deliberately not invented, firewall/VPN provisioning is not automated, and no existing edge gateway configuration is changed in production.
- Central's pre-existing `PROCESSING_TIMEOUT_SECONDS` / job lease/worker deadline may need tuning for slow GPU inference.
- Model versions are reported as `gpu-node-unversioned` pending an immutable verified weights manifest; do not treat them as reproducible cryptographic model versions.
- All production changes must be staged, smoke-tested, and deployed through existing operator controls.
