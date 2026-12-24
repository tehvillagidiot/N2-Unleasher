#!/usr/bin/env bash
# Native Debian / Ubuntu / Armbian installer for N2-Unleasher.
# Default: user-space install into ~/.local/bin (no sudo required).
# Pass --system with sudo to install system-wide into /usr/local/bin.

set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEM_INSTALL=0
HEADLESS_INSTALL=0
for arg in "$@"; do
    case "${arg}" in
        --system)
            SYSTEM_INSTALL=1
            ;;
        --headless)
            HEADLESS_INSTALL=1
            ;;
        -h|--help)
            echo "Usage: $0 [--system] [--headless]"
            echo "  --system    Install system-wide into /usr/local/bin (requires sudo)"
            echo "  --headless  Skip GUI launcher and .desktop files (CLI + helper only)"
            exit 0
            ;;
        *)
            echo "ERROR: Unknown option: ${arg}" >&2
            exit 1
            ;;
    esac
done

if (( SYSTEM_INSTALL == 1 )); then
    if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
        echo "ERROR: --system requires sudo / root." >&2
        exit 1
    fi
    BIN_DIR="/usr/local/bin"
    APP_DIR="/usr/local/share/n2-unleasher"
    DESKTOP_DIR="/usr/share/applications"
else
    BIN_DIR="${HOME}/.local/bin"
    APP_DIR="${HOME}/.local/share/n2-unleasher"
    DESKTOP_DIR="${HOME}/.local/share/applications"
fi

echo "Installing N2-Unleasher..."
echo "  Source   : ${SRC_DIR}"
echo "  App dir  : ${APP_DIR}"
echo "  Bin dir  : ${BIN_DIR}"
echo "  Headless : $( (( HEADLESS_INSTALL == 1 )) && echo yes || echo no )"

mkdir -p "${BIN_DIR}" "${APP_DIR}"

if [[ "${SRC_DIR}" != "${APP_DIR}" ]]; then
    rm -rf "${APP_DIR}/n2_unleasher"
    cp -r "${SRC_DIR}/n2_unleasher" "${APP_DIR}/"
    cp -f "${SRC_DIR}/README.md" "${APP_DIR}/" 2>/dev/null || true
fi

# Always install headless CLI & privileged helper wrappers
cat > "${BIN_DIR}/n2-unleasher-cli" <<EOF
#!/usr/bin/env python3
import sys
sys.path.insert(0, "${APP_DIR}")
from n2_unleasher.cli import main
main()
EOF

cat > "${BIN_DIR}/n2-unleasher-helper" <<EOF
#!/usr/bin/env python3
import sys
sys.path.insert(0, "${APP_DIR}")
from n2_unleasher.helper import main
main()
EOF

chmod 755 "${BIN_DIR}/n2-unleasher-cli" "${BIN_DIR}/n2-unleasher-helper"

if (( HEADLESS_INSTALL == 0 )); then
    mkdir -p "${DESKTOP_DIR}"
    cat > "${BIN_DIR}/n2-unleasher" <<EOF
#!/usr/bin/env python3
import sys
sys.path.insert(0, "${APP_DIR}")
from n2_unleasher.gui import main
main()
EOF
    chmod 755 "${BIN_DIR}/n2-unleasher"

    cat > "${DESKTOP_DIR}/n2-unleasher.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=N2-Unleasher
Comment=CPU, GPU & RAM overclocking, stress testing, and monitor for ODROID S922X boards
Exec=${BIN_DIR}/n2-unleasher
Icon=utilities-system-monitor
Terminal=false
Categories=System;Settings;HardwareSettings;Monitor;
EOF

    if (( SYSTEM_INSTALL == 0 )) && [[ -d "${HOME}/Desktop" ]]; then
        cp -f "${DESKTOP_DIR}/n2-unleasher.desktop" "${HOME}/Desktop/N2-Unleasher.desktop"
        chmod 755 "${HOME}/Desktop/N2-Unleasher.desktop"
        echo "  Desktop  : ${HOME}/Desktop/N2-Unleasher.desktop"
    fi
fi

echo "N2-Unleasher installed successfully!"
if (( HEADLESS_INSTALL == 1 )); then
    echo "Headless CLI installed: ${BIN_DIR}/n2-unleasher-cli"
else
    echo "Launch GUI from your menu or run: ${BIN_DIR}/n2-unleasher"
    echo "Headless CLI installed: ${BIN_DIR}/n2-unleasher-cli"
fi
