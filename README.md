# N2-Unleasher (v1.0.6)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Native Debian / Ubuntu / Armbian **GTK3** and **zero-GTK headless CLI** suite for monitoring, stress-testing, and reversibly overclocking **ODROID S922X / G12B** single-board computers (**N2**, **N2+**, **N2L**, and **GO Ultra**).

> Looking for the standalone headless CLI-only repository? See **[N2-Unleasher-CLI](https://github.com/tehvillagidiot/N2-Unleasher-CLI)**.

## Features

- **Single Startup Admin Auth & Auto DRAM Readout (GUI):**
  - Prompts for administrator authentication **once at startup** via a persistent `n2-unleasher-helper --daemon` IPC session (also used for Mlucas `nice -10` priority with zero extra prompts).
  - Automatically reads live **DRAM PLL**, **`DMC_DRAM_*` hardware timings**, and **BL2 straps** immediately after authentication and displays the live RAM clock in the header.
- **Live Monitor** (**500 / 1000 / 1500 / 2000 ms** refresh): per-core clock, bar, load %, Min/Peak, governor, Mali-G52 GPU, CPU/DDR temps, `VDDCPU_A`/`VDDCPU_B`, live RAM clock, Boost badge, and Always on top.
- **CPU Overclock** (DT `turbo-mode` overlay + safe `userspace`-parked boost transition): dynamic downclocking with **`ondemand`** (`1000 MHz .. cap`; mainline Linux `schedutil` caps at the non-boost boot frequency), locked `performance` presets, 15-second auto-revert confirmation, and a direct **Open CPU Stress Test (Mlucas)** button.
- **GPU Overclock** (Mali-G52 up to **1000 MHz** via `gp0_pll` DT overlay): `840–1000 MHz` steps with 15-second auto-revert confirmation and a direct **Open 3D GPU Stress Test** button.
- **Integrated Stress Tests** (GUI **Stress Tests** tab + CLI subcommands):
  - **CPU / RAM — Mlucas (Prime95 ARM64):** Residue-verified FFT torture test (`Small`, `Large`, `Blend`, `Custom 40K–1024K`, excluding `32K`), pinned `-cpu`, priority control, `85 °C` cutoff, live `Res64`/`MaxErr`.
  - **GPU — 3D Load & Artifact Test (Mali-G52 Panfrost):** Offscreen GBM + EGL + GLES2 3D raymarcher (`light` `512×512`, `heavy` `768×768 + FBM`, `extreme` `1024×1024`) with periodic deterministic SHA-256 frame verification, `glGetError()` monitoring, stall guard, `85 °C` cutoff, and live `256×256` GUI preview.
- **RAM Overclock & Timing Straps** (DDR4 boards: N2 / N2+; read-only PLL/DMC readout on LPDDR4 boards: N2L / GO Ultra):
  - Live `AM_DDR_PLL_CNTL0` (`0xff638c00`) and `DMC_DRAM_*` timing register readout (`0xff638400`, with automatic TrustZone-mask detection).
  - **Required Stock BL2 Backup & Unlock Gate:** Before DDR4 frequency or timing strap flashing unlocks, you must export a verified 64 KB backup of your own board's stock BL2 to a safe location (and copy it off the SD card for external recovery — BL2 must match the U-Boot/FIP in sectors `129+`), or explicitly confirm an existing external off-device backup.
  - Frequency ladder up to **1500 MHz (DDR4-3000)** on sectors `1..128` (MBR & SPI flash untouched, SHA-256 readback verified).
  - Safe timing straps only: **>= CL18 timing bins** (`Auto`, `1320`, `1466`, `1600 MHz`) with live JEDEC/CL/ns readout (`19-19-19-43`, `21-21-21-47`, `22-22-22-52`), **`tRFC` `350 ns` (7) or `550 ns` (8 stock)** only (`160 ns`/`260 ns` removed), **2T command rate enforced** (`1T` removed), **Revert Timing Straps to Stock** (restores each board's own saved `bl2.stock.bin` factory timing straps while keeping the current DRAM clock), and a direct **Open RAM Stress Test (Mlucas Large FFTs)** button.
- **System & Safety Tab:** Opt-in `n2-unleasher.service` reboot persistence and **Full Revert Everything to Stock**.
- **About & Credits Tab:** Clickable links (opens your default web browser) to every GitHub/GitLab repository and upstream source.

## Supported Boards & Hardware Caps

| Board | Big (Cortex-A73) Cap | LITTLE (Cortex-A53) Cap | Max CPU Voltage | RAM Type | GPU Cap | RAM OC (BL2) |
|---|---|---|---|---|---|---|
| **ODROID-N2** | **2208 MHz** | **2208 MHz** | `1022 mV` (PWM ceiling) | DDR4 *(1.2 V fixed)* | **1000 MHz** | Up to **DDR4-3000** (`1500 MHz`) |
| **ODROID-N2+** | **2496 MHz** | **2304 MHz** | `1040 mV` (PWM ceiling) | DDR4 *(1.2 V fixed)* | **1000 MHz** | Up to **DDR4-3000** (`1500 MHz`) |
| **ODROID-N2L** | **2496 MHz** | **2304 MHz** | `1040 mV` (PWM ceiling) | LPDDR4 *(1608 MHz, 1.1 V fixed)* | **1000 MHz** | Disabled *(readout only)* |
| **ODROID-GO Ultra** | **2496 MHz** | **2304 MHz** | `1025 / 1012.5 mV` (RK818/817) | LPDDR4 *(1608 MHz, 1.1 V fixed)* | **1000 MHz** | Disabled *(readout only)* |

> **Hardware Notes:**
> - **DRAM voltage:** DDR4 (N2 / N2+) is fixed at **1.2 V**; LPDDR4 (N2L / GO Ultra) is fixed at **1.1 V**.
> - **SPI Flash Safety:** N2-Unleasher never opens or writes `/dev/mtd*` or onboard SPI flash. BL2 operations strictly target the MMC/SD boot device holding `/`.

## Dependencies

| Dependency | Package(s) (Debian / Ubuntu / Armbian) | Required For |
|---|---|---|
| **Python 3** | `python3` (3.9+) | GUI, CLI, helper daemon, GPU & Mlucas runners |
| **GTK 3 & PyGObject** | `python3-gi`, `gir1.2-gtk-3.0`, `gir1.2-gdkpixbuf-2.0` | Desktop GUI & live 3D preview (`--headless` skips these) |
| **Device Tree Compiler** | `device-tree-compiler` (`dtc`, `fdtoverlay`) | Compiling & validating CPU/GPU DT overlays |
| **PolicyKit** | `pkexec` (older releases: `policykit-1`) | Single startup admin prompt for GUI |
| **Mesa GBM / EGL / GLES2** | `libgbm1`, `libegl1`, `libgles2` | Headless & GUI 3D Mali-G52 stress test (`Panfrost`) |
| **Mlucas** *(optional)* | `mlucas` (or `~/.local/bin/mlucas`) | Integrated Prime95 ARM64 FFT torture test |
| **System Utilities** | `systemd`, `util-linux` (`lsblk`, `findmnt`), `coreutils` (`dd`, `sha256sum`) | Persistence service, boot device detection & BL2 verification |
| **Windows PowerShell** *(external recovery)* | PowerShell 5.1+ (Run as Administrator) | `recovery\restore-bl2-sd.ps1` |

## Quick Install (.deb package, recommended)

Download the package from the [latest release](https://github.com/tehvillagidiot/N2-Unleasher/releases/latest) and install it with `apt`, which pulls in all required dependencies automatically:

```bash
wget https://github.com/tehvillagidiot/N2-Unleasher/releases/download/v1.0.6/n2-unleasher_1.0.6_all.deb
sudo apt install ./n2-unleasher_1.0.6_all.deb
```

- Installs `n2-unleasher` (GUI), `n2-unleasher-cli`, and `n2-unleasher-helper` to `/usr/bin`, the app menu entry, and the Windows recovery kit to `/usr/share/n2-unleasher/recovery/`.
- `mlucas` is a *recommended* package and is installed automatically when available in your distribution's repositories.
- **Upgrade:** install a newer `.deb` the same way. **Uninstall:** run `sudo n2-unleasher-cli revert` first (to return clocks to stock), then `sudo apt remove n2-unleasher`. Saved state and your stock BL2 backup in `/var/lib/n2-unleasher/` are intentionally kept.
- `n2-unleasher` and the headless [`n2-unleasher-cli`](https://github.com/tehvillagidiot/N2-Unleasher-CLI) package conflict with each other (they ship the same commands); install only one.

> **Upgrading from an `install.sh` user install?** `~/.local/bin` takes precedence over `/usr/bin`, so remove the old copy first:
> ```bash
> rm -f ~/.local/bin/n2-unleasher ~/.local/bin/n2-unleasher-cli ~/.local/bin/n2-unleasher-helper
> rm -f ~/.local/share/applications/n2-unleasher.desktop ~/Desktop/N2-Unleasher.desktop
> rm -rf ~/.local/share/n2-unleasher
> ```

### Build the .deb from Source
Only `dpkg-deb` (part of `dpkg`) is needed; no root required:
```bash
git clone https://github.com/tehvillagidiot/N2-Unleasher.git
cd N2-Unleasher
./packaging/build-deb.sh          # -> dist/n2-unleasher_<version>_all.deb
sudo apt install ./dist/n2-unleasher_*_all.deb
```

## Manual Install & Build Instructions (Debian / Ubuntu / Armbian)

### 1. Clone the Repository
```bash
git clone https://github.com/tehvillagidiot/N2-Unleasher.git
cd N2-Unleasher
```

### 2. Install System Dependencies
Desktop (GUI + CLI + 3D GPU test):
```bash
sudo apt update
sudo apt install python3 python3-gi gir1.2-gtk-3.0 gir1.2-gdkpixbuf-2.0 device-tree-compiler pkexec libgbm1 libegl1 libgles2
```
*(On older Debian/Ubuntu releases without a `pkexec` package, use `policykit-1` instead.)*
Headless / CLI-only (no GTK3/X11 needed):
```bash
sudo apt update
sudo apt install python3 device-tree-compiler libgbm1 libegl1 libgles2
```

### 3. Install or Build Optional Mlucas (Prime95 ARM64)
Option A — from distribution packages (when available):
```bash
sudo apt install mlucas
```
Option B — build from source on ARM64:
```bash
git clone https://github.com/primesearch/Mlucas.git
cd Mlucas
# Follow upstream ARM64 build instructions and place/symlink the binary at ~/.local/bin/mlucas
```

### 4. Install N2-Unleasher
```bash
chmod +x install.sh
./install.sh                  # user-space (~/.local/bin, no sudo)
# or:
sudo ./install.sh --system    # system-wide (/usr/local/bin)
./install.sh --headless       # CLI + helper only (no GTK3/X11 needed)
```

### 5. Verify Installation
```bash
n2-unleasher --selftest
n2-unleasher-cli --selftest
n2-unleasher-helper --selftest
```

## Headless / CLI Usage (`n2-unleasher-cli`)

```bash
# Interactive menu
sudo n2-unleasher-cli

# Telemetry, live monitor & credits (no root required)
n2-unleasher-cli status [--json]
n2-unleasher-cli monitor --interval 500
n2-unleasher-cli about

# Integrated stress tests (no root required)
n2-unleasher-cli gpu-stress --preset heavy --duration 60
n2-unleasher-cli mlucas --profile large --cores all --duration 120

# Scriptable overclocking & management (root required)
sudo n2-unleasher-cli cpu --policy policy2 --min 1000 --max 2160 --gov ondemand
sudo n2-unleasher-cli gpu --max 912 --gov simple_ondemand
sudo n2-unleasher-cli overlay cpu install
sudo n2-unleasher-cli overlay gpu install
sudo n2-unleasher-cli dram status
sudo n2-unleasher-cli dram backup ~/bl2-stock.bin   # required once before RAM OC (copy off SD card!)
# or, if you already hold an off-device backup:
sudo n2-unleasher-cli dram unlock --yes
sudo n2-unleasher-cli dram set 1344 --yes
sudo n2-unleasher-cli dram timings --timing-bin 1466 --rfc 8 --yes
sudo n2-unleasher-cli dram timings-revert --yes
sudo n2-unleasher-cli dram restore
sudo n2-unleasher-cli persist enable
sudo n2-unleasher-cli revert
```

## External Recovery on Windows (`recovery/restore-bl2-sd.ps1`)

If a DRAM clock or timing change fails training (black screen on boot):

1. Insert the microSD card into your Windows PC.
2. Open **PowerShell as Administrator** and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File "recovery\restore-bl2-sd.ps1"
   ```
   *(No proprietary vendor BL2 image is bundled. Type `B` at the prompt to open a Windows file picker, drag-and-drop your saved backup `.bin` file from any folder/USB drive, or pass `-Bl2Path "C:\path\to\bl2-stock.bin"`. Any 64 KB `*.bin` backup placed beside the script is also detected automatically.)*
3. Pick the microSD card's Disk Number. The script inspects the SD card's existing BL2 first and **refuses to flash across mismatched DRAM types** (for example, refusing to write a DDR4 N2 backup onto an LPDDR4 N2L / GO Ultra card unless `-Force` is explicitly passed).
4. Review the side-by-side current vs. backup summary and type `RESTORE`.

Writes **ONLY bytes `512..66047` (sectors `1..128`)** with exact SHA-256 readback verification, rolling back **both** BL2 DRAM frequency and all BL2 timing straps bit-for-bit while leaving MBR sector 0 and all partitions untouched. Use `-BackupOnly` (recommended before DRAM OC on any board/U-Boot build so BL2 matches sectors `129+` FIP) or `-VerifyOnly` for dry-run checks. *(DT overlays and `n2-unleasher.service` live inside the `ext4` root filesystem; remove those via `sudo n2-unleasher-cli revert` or from Linux/WSL2 if ever needed.)*

## About & Credits

| Project | Authors | Role | Links |
|---|---|---|---|
| **Mlucas (GIMPS ARM64 FFT Engine)** | Ernst W. Mayer & Great Internet Mersenne Prime Search (GIMPS) | Residue-verified Lucas-Lehmer FFT CPU & RAM torture-test engine | [GitHub: primesearch/Mlucas](https://github.com/primesearch/Mlucas) · [Mlucas README](https://www.mersenneforum.org/mayer/README.html) · [GIMPS](https://www.mersenne.org/) |
| **Armbian** | Armbian Project & contributors | Linux OS, kernel packaging, DT overlay loader (`armbianEnv.txt`), and U-Boot packaging | [GitHub: armbian/build](https://github.com/armbian/build) · [armbian.com](https://www.armbian.com/) |
| **Hardkernel ODROID (N2 / N2+ / N2L / GO Ultra) & U-Boot** | Hardkernel Co., Ltd. | Hardware platforms, wikis, and `odroidg12-v2015.01` DDR/BL2 `timing.h` & `timing.c` reference | [GitHub: hardkernel/u-boot](https://github.com/hardkernel/u-boot) · [N2 Wiki](https://wiki.odroid.com/odroid-n2/odroid-n2) · [N2L Wiki](https://wiki.odroid.com/odroid-n2l/odroid-n2l) · [GO Ultra Wiki](https://wiki.odroid.com/odroid_go_ultra/odroid_go_ultra) |
| **Amlogic S922X / G12B SoC & Mainline Linux (`meson-g12b`)** | Amlogic Inc., BayLibre (Neil Armstrong, Kevin Hilman), Martin Blumenstingl & `linux-amlogic` contributors | S922X datasheet, DMC/DDR_PLL register docs, cpufreq, and `meson-g12b` device trees | [GitHub: torvalds/linux](https://github.com/torvalds/linux) · [kernel.org](https://www.kernel.org/) |
| **Mesa / Panfrost (Mali-G52 OpenGL ES, EGL & GBM)** | Mesa 3D Graphics Library & Panfrost developers (Alyssa Rosenzweig, Boris Brezillon, Collabora, et al.) | Open-source Mali-G52 GPU driver powering the headless/embedded 3D raymarch load & artifact test | [GitLab: mesa/mesa](https://gitlab.freedesktop.org/mesa/mesa) · [Panfrost Docs](https://docs.mesa3d.org/drivers/panfrost.html) |
| **GTK 3 & PyGObject** | The GNOME Project | Native Linux desktop GUI toolkit and Python GObject introspection bindings | [GitLab: GNOME/gtk](https://gitlab.gnome.org/GNOME/gtk) · [GitLab: GNOME/pygobject](https://gitlab.gnome.org/GNOME/pygobject) · [gtk.org](https://www.gtk.org/) |
| **Device Tree Compiler (`dtc` / `fdtoverlay`)** | David Gibson, Jon Loeliger & contributors | Compiles and dry-run validates CPU and GPU overclock Device Tree overlays | [GitHub: dgibson/dtc](https://github.com/dgibson/dtc) · [kernel.org git](https://git.kernel.org/pub/scm/utils/dtc/dtc.git/) |
| **glmark2** | Linaro / Alexandros Frantzis & Jesse Barker | Optional external OpenGL ES 2.0 benchmark reference | [GitHub: glmark2/glmark2](https://github.com/glmark2/glmark2) |
| **Debian & Ubuntu ARM64** | Debian Project & Canonical Ubuntu | Upstream ARM64 binary packages (`mlucas`, `mesa`, `python3-gi`, `device-tree-compiler`, `policykit-1`) | [debian.org](https://www.debian.org/) · [ubuntu.com](https://ubuntu.com/) |

## License

All original source code, scripts, and documentation in this repository are licensed under the **[MIT License](LICENSE)** (`Copyright (c) 2026 tehvillagidiot`).

- **No Warranty / Overclocking Risk:** This software is provided **"AS IS"**, without warranty of any kind. Overclocking CPU, GPU, or DRAM frequencies and modifying BL2 bootloader straps carry inherent risks of instability or data loss and are performed at your own risk.
- **Third-Party Components:** External tools and libraries invoked or linked by this software (including Mlucas, GTK 3 / PyGObject, Mesa / Panfrost, `dtc`, Armbian, and Debian/Ubuntu packages) are not bundled and remain governed by their respective upstream licenses. No proprietary vendor BL2 firmware is redistributed; each user backs up their own board's stock BL2 prior to RAM overclocking.
