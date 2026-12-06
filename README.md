# MPRIS OBS Overlay

A lightweight, zero-dependency Linux **MPRIS → OBS Browser Source** HTML overlay with a native **GTK4 / Libadwaita** desktop control window.

Works out of the box with **Spotify**, **Music Assistant**, **Chrome / Firefox**, **VLC**, **Rhythmbox**, and any other MPRIS-compatible Linux media player — including **Flatpak OBS Studio** (built-in local album art proxy handles `https://`, `http://`, and `file://` covers cleanly).

## Features

- **User-Controlled GTK4 / Libadwaita Window:** Start and stop the local server whenever you want, copy your OBS URL in one click, and open a studio transparency preview in your browser.
- **Player Selector:** Pick **Auto (Active Playing)** (with an option to ignore browser tabs) or pin any discovered MPRIS player.
- **3 Customizable Broadcast Presets (Live SSE Push to OBS):**
  - **Frosted Glass Card** (recommended OBS size: `520 × 156`)
  - **Compact Minimal Bar** (recommended OBS size: `560 × 92`)
  - **Vinyl / Cover Card** with spinning vinyl record (recommended OBS size: `340 × 396`)
- **Live Customization:** Card surface (`Dark`, `Midnight`, `Light`), **Match Album Art** automatic color extraction or custom accent color, opacity, corner radius, text scale, alignment, marquee title scrolling, and auto-hide on pause/stop.
- **Zero Extra Dependencies:** Uses system `python3` + `PyGObject (GTK4 / Adw / Gio.DBus)` and Python's standard library.

## Requirements

- **Linux** with a desktop session D-Bus (MPRIS2)
- **Python 3.10+** with **PyGObject**, **GTK 4**, and **Libadwaita** (no `pip` packages required):
  - **Ubuntu / Debian / Pop!_OS:** `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1`
  - **Fedora:** `sudo dnf install python3-gobject gtk4 libadwaita`
  - **Arch Linux:** `sudo pacman -S python-gobject gtk4 libadwaita`

## Quick Start

```bash
git clone https://github.com/oparada1988/OBS-MPRIS-OVERLAY.git
cd OBS-MPRIS-OVERLAY
./main.py
```

1. Click **Start Server** in the top-right header bar.
2. Click the **Copy URL** icon (`http://127.0.0.1:19420/`).
3. In **OBS Studio**, add a **Browser Source**:
   - **URL:** `http://127.0.0.1:19420/`
   - **Width / Height:** match the recommended size shown in the app (e.g., `520 × 156` for Frosted Glass Card).
4. Tweak styles, colors, or players in the GTK4 window — OBS updates live immediately!

### Optional Headless Mode

Run the local overlay server directly from a terminal or autostart script without the GTK4 window:

```bash
./main.py --headless
# or with a custom port:
./main.py --headless --port 19420
```

### Optional Desktop App Launcher

```bash
./install-desktop.sh
```

### Optional URL Query Overrides (Multi-Scene OBS Use)

You can override presets per OBS Browser Source without changing your saved settings:

- `http://127.0.0.1:19420/?style=compact` (`glass`, `compact`, `vinyl`)
- `http://127.0.0.1:19420/?player=spotify`
- `http://127.0.0.1:19420/?align=right&autohide=1`
- `http://127.0.0.1:19420/?preview=1` (adds a dark checkerboard preview backdrop)
