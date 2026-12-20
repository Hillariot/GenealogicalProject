# NVIDIA driver: clean Ubuntu GPU host

The driver is a **host-level prerequisite**, installed separately from the OCR
Python environments. This project intentionally does not download kernel
modules or install/upgrade drivers non-interactively.

Tested host hardware: three NVIDIA P104-100 cards, 8 GiB each,
Ubuntu 26.04, NVIDIA Linux driver 580.178.04 reporting CUDA 13.0.
The Python applications use **CUDA 11.8 runtime wheels**, which are
compatible with this newer driver, so there is no need to install system
`nvcc` or change the driver to "CUDA 11.8".

## On a new server without a working driver

Inspect actual GPU hardware before selecting a package:

```bash
lspci -nn | grep -Ei 'NVIDIA|VGA|3D controller'
cat /etc/os-release
sudo ubuntu-drivers devices
apt-cache policy nvidia-driver-580
```

On an **equivalent P104-100 / Ubuntu 26.04** host, verify that
`nvidia-driver-580` is available and appropriate in the enabled Ubuntu
repositories; only then install under an administrator's supervision:

```bash
sudo apt-get update
sudo apt-get install nvidia-driver-580
sudo reboot
```

After the reboot verify:

```bash
nvidia-smi
nvidia-smi -L
```

This driver step may require Secure Boot module enrollment, compatible
kernel headers, a maintenance window, and physical/console access for
recovery. Do not copy this driver command blindly for other GPUs or
Ubuntu releases. Do not uninstall a functioning GPU driver merely because
`nvidia-smi` reports a newer CUDA API version.

Once the driver is confirmed, return to `README.md` and run
`bootstrap-prereqs.sh`, `bootstrap-fresh.sh`, and `install.sh`.
