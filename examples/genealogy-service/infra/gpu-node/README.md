# Istoki GPU-node (private, opt-in)

This folder defines a **separate Ubuntu 26.04 GPU node** for the genealogical platform, not the public web frontend. No production service is changed by merging these files alone.

## Topology

Central genealogy worker -> edge private HTTP 18100 -> edge loopback 18101 -> reverse SSH tunnel -> GPU loopback 8100 -> localhost 8101 / 8102 / 8103.

The node uses three distinct NVIDIA P104-100 8 GiB cards and already downloaded local weights. It does **not** download models, change NVIDIA drivers, or install global CUDA.

- 8101 / GPU 0: Manuscript OCR, full-page EAST + TRBA
- 8102 / GPU 1: CRNN-CTC Russian, cropped text **line** only
- 8103 / GPU 2: Kansallisarkisto, cropped text **line** only
- 8100 / local loopback: bearer-token authenticated gateway

## Deploy from a fresh Ubuntu server

This is a **reproducible GPU OCR runtime installer**, not a universal OS image.
A working NVIDIA driver is the only major hardware prerequisite installed
separately. Do **not** automatically replace the driver or upgrade PyTorch to
current CUDA 12/13 builds on P104-100 cards (Pascal sm_61).

Requires: Ubuntu Linux x86_64, **three NVIDIA CUDA-capable GPUs** (the tested
setup uses 3 x P104-100 8 GiB), outbound HTTPS to GitHub / Hugging Face / PyPI,
disk space for ~3 GB of models plus Python wheels/cache, sudo access for system
packages and systemd. The bootstrap deliberately aborts if fewer than three
GPUs are detected. Python 3.12 is installed by `uv`; a global CUDA toolkit
or `nvcc` is **not** necessary.

After installing a suitable driver (see `DRIVER.md`) and checking `nvidia-smi`, clone this
project's **feature/istoki-gpu-node** branch or a reviewed release:

```bash
git clone --branch feature/istoki-gpu-node --single-branch \
  https://github.com/Hillariot/GenealogicalProject.git "$HOME/istoki-gpu-code"
cd "$HOME/istoki-gpu-code/examples/genealogy-service/infra/gpu-node"

# Option A: one command to install all components (explicit opt-in):
bash ./deploy-new-node.sh --confirm-new-node

# Option B: do the same steps manually instead of Option A:
# Install basic Ubuntu libraries and uv, but NOT NVIDIA drivers:
bash ./bootstrap-prereqs.sh

# Create all environments, clone pinned model code and download all weights:
ISTOKI_MODELS_ROOT="$HOME/Desktop/istoki-models" bash ./bootstrap-fresh.sh

# After weights are downloaded and checked, register and boot-enable services:
ISTOKI_MODELS_ROOT="$HOME/Desktop/istoki-models" bash ./install.sh

# Read-only readiness check (no sample images needed):
bash ./doctor.sh
```

The `install.sh` step asks for a random 32+ character token. Generate it
using `openssl rand -hex 32`; keep it out of Git, logs and this chat.
The GPU SSH tunnel should be installed **only** after provisioning a dedicated
account on edge using `REVERSE_SSH.md`. A clean GPU install needs no inbound
network ports; only loopback 8100–8103 are bound.

### Pinned runtime choices

| Component | Frozen compatibility choice |
| --- | --- |
| Python | 3.12 through `uv` |
| Manuscript OCR | upstream repository commit `1325a4d91295a31d24991f20495c2a759957fd91`, v0.1.13 |
| EAST / TRBA | `east_50_g1` and `trba_base_g1` ONNX models |
| ONNX Runtime | `onnxruntime-gpu==1.18.1` + CUDA11/cuDNN8 libraries |
| PyTorch | `torch==2.6.0+cu118` / `torchvision==0.21.0+cu118` |
| Polyscriptor inference | upstream commit `52524ed1f7b32c3b983e6533c442cbe197e34fb0` (only native PyLaia module) |
| Russian CRNN weights | Hugging Face commit `ebb5fc91eb44f40f049bafd74bc95f7c0e2b1ee8` |
| Kansallisarkisto weights | Hugging Face commit `c96846f8809f06b16d2e48dfe0b7d211bf5eb49b` |
| Transformers | `transformers==4.49.0`, `numpy==1.26.4` |

The manuscript download script verifies model assets against the pinned
upstream registry (SHA-256 and exact sizes), and reuses an existing verified
`~/.manuscript/weights` cache. The HF Hub client uses a pinned model
revision and its normal content-addressed download validation. PyTorch
checkpoints are third-party artifacts; review their provenance before deployment.
The original `processor_config.json` is not overwritten; a compatible
`preprocessor_config.json` is generated for Transformers 4.49.

The bootstrap does not run OCR on actual historical images and therefore
cannot validate recognition quality. It should be tested on a staging node
before production installation; don't run it on the already working GPU
host unless you intend to verify or update its environments.

### Limitations and recovery

- This version **does not automatically install NVIDIA drivers** or change
  their configuration. It requires driver compatibility and three usable GPUs.
  For another GPU generation, review all pinned CUDA/torch dependencies.
- The bootstrap can be rerun after network interruption; it uses separate
  environments and verified/downloaded model assets. It will not reset a
  dirty existing Git checkout or silently replace a corrupted Manuscript
  weights file. Investigate such errors before retrying.
- Model downloads are large and may be slow or blocked by network restrictions.
  HTTP 429/rate limiting should be resolved by reusing the cache or retrying,
  not by disabling hash checks.
- Full-page recognition is provided by Manuscript. CRNN and Kansallisarkisto
  require individually cropped **lines**. No line segmentation is deployed
  on Central yet.
- For new nodes, keep model environments outside the Git checkout and **do not
  commit model files or tokens** to GitHub.

## Install (reverse SSH, no WireGuard)

On GPU as regular Linux account, copy or clone this repository, then:

```bash
cd examples/genealogy-service/infra/gpu-node
ISTOKI_MODELS_ROOT="$HOME/Desktop/istoki-models" bash ./install.sh
bash ./ocr-control.sh status
bash ./ocr-control.sh logs gateway
```

The installer installs the FastAPI gateway into `.venv-gpu-gateway` and small API dependencies into the three existing virtualenvs; creates four systemd units `istoki-gpu-{gateway,manuscript,crnn,kansallis}`; enables them for automatic boot startup. It prompts for a private 32+ character bearer token. The token must be identical to central's `OCR_NODE_TOKEN`, and is written only to root-owned `/etc/istoki/gpu-node.env` mode 0600. The installed units use the account which ran the installer.

The shell scripts in GitHub may not preserve executable mode; invoke them with `bash` as shown.

**Private transport is mandatory**: ports 8100–8103 listen only on GPU loopback. Provision the reverse SSH systemd service using `setup-reverse-ssh.sh` and follow `REVERSE_SSH.md`. Never publish the GPU API to the internet.

## Control and readiness

```bash
bash ./ocr-control.sh start
bash ./ocr-control.sh stop
bash ./ocr-control.sh restart
bash ./ocr-control.sh status
bash ./ocr-control.sh logs manuscript
bash ./ocr-control.sh logs reverse-ssh
```

Once reverse SSH, the edge private Nginx route, and the token are configured:

```bash
curl -H "Authorization: Bearer $OCR_NODE_TOKEN" "http://127.0.0.1:8100/health"
curl -H "Authorization: Bearer $OCR_NODE_TOKEN" -F "file=@page.jpg" "http://127.0.0.1:8100/v1/ocr/manuscript"
```

Do not put the bearer token in shell history on shared systems. Use protected environment variables or systemd credentials.

## Central configuration

The central `genealogy_api.pipeline:process` recognizes pages via the private GPU node when `OCR_NODE_URL` is set. Add `OCR_NODE_TOKEN` to a protected deployment secret and `OCR_NODE_ENGINE=manuscript` to the **worker** environment. The URL must be `http://EDGE_PRIVATE_IP:18100` and not a public hostname. The existing `PageOutcome` shape and extraction pipeline are preserved. In remote mode `OCR_CATALOG_PATH` and `OCR_WEIGHTS_ROOT` are not needed.

Only full-page Manuscript OCR is wired into the central background worker; CRNN and Kansallisarkisto remain accessible over the private node API for cropped line images, but cannot yet process whole pages. Layout/coordinate results are currently **not provided** by the remote adapter. No claim is made about accuracy.

## Constraints / deployment gates

- Source files were not exercised on the user's GPU host; model-specific OCR inference and GPU session readiness must be verified before production use. Check `systemctl status` and `journalctl -u istoki-gpu-...` first.
- 32 MiB image limit for the gateway; 2 MiB response maximum on central. Uploads above 32 MiB are rejected.
- Edge/central private IPs are deliberately not invented, reverse SSH account and firewall provisioning are not fully automated, and no existing edge gateway configuration is changed in production.
- Central's pre-existing `PROCESSING_TIMEOUT_SECONDS` / job lease/worker deadline may need tuning for slow GPU inference.
- Model versions are reported as `gpu-node-unversioned` pending an immutable verified weights manifest; do not treat them as reproducible cryptographic model versions.
- All production changes must be staged, smoke-tested, and deployed through existing operator controls.
