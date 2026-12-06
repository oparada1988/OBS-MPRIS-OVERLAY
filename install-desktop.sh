#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$DESKTOP_DIR"

cat > "${DESKTOP_DIR}/mpris-obs-overlay.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=MPRIS OBS Overlay
Comment=Customizable MPRIS Now Playing HTML overlay & server for OBS Browser Source
Exec=/usr/bin/python3 "${APP_DIR}/main.py"
Path=${APP_DIR}
Icon=audio-x-generic
Terminal=false
Categories=AudioVideo;Utility;
StartupWMClass=io.github.oparada1988.MprisObsOverlay
EOF

chmod +x "${APP_DIR}/main.py"
echo "Installed launcher: ${DESKTOP_DIR}/mpris-obs-overlay.desktop"
