"""Persistent configuration for MPRIS OBS Overlay."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "port": 19420,
    "selected_player": "auto",  # "auto" or MPRIS bus name (e.g. "org.mpris.MediaPlayer2.spotify")
    "ignore_browsers_in_auto": True,
    "style": "glass",  # "glass" | "compact" | "vinyl"
    "theme_surface": "dark",  # "dark" | "midnight" | "light"
    "accent_mode": "album",  # "album" | "custom"
    "accent_color": "#38bdf8",
    "bg_opacity": 78,  # 0..100
    "corner_radius": 18,  # 0..32 px
    "text_scale": 100,  # 80..140 %
    "align": "left",  # "left" | "center" | "right"
    "show_art": True,
    "show_progress": True,
    "show_album": False,
    "show_player_badge": True,
    "marquee": True,
    "autohide": True,
}

STYLE_RECOMMENDED_SIZES: dict[str, tuple[int, int]] = {
    "glass": (520, 156),
    "compact": (560, 92),
    "vinyl": (340, 396),
}


def config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "mpris-obs-overlay" / "config.json"


def sanitize_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    for key, default in DEFAULT_CONFIG.items():
        if key not in raw:
            continue
        val = raw[key]
        if isinstance(default, bool):
            cfg[key] = bool(val)
        elif isinstance(default, int):
            try:
                cfg[key] = int(val)
            except (TypeError, ValueError):
                pass
        elif isinstance(default, str) and isinstance(val, str):
            cfg[key] = val.strip()

    cfg["port"] = max(1024, min(65535, int(cfg["port"])))
    cfg["bg_opacity"] = max(0, min(100, int(cfg["bg_opacity"])))
    cfg["corner_radius"] = max(0, min(32, int(cfg["corner_radius"])))
    cfg["text_scale"] = max(80, min(140, int(cfg["text_scale"])))

    if cfg["style"] not in ("glass", "compact", "vinyl"):
        cfg["style"] = "glass"
    if cfg["theme_surface"] not in ("dark", "midnight", "light"):
        cfg["theme_surface"] = "dark"
    if cfg["accent_mode"] not in ("album", "custom"):
        cfg["accent_mode"] = "album"
    if cfg["align"] not in ("left", "center", "right"):
        cfg["align"] = "left"
    if not cfg["accent_color"].startswith("#") or len(cfg["accent_color"]) not in (4, 7):
        cfg["accent_color"] = DEFAULT_CONFIG["accent_color"]
    if not cfg["selected_player"]:
        cfg["selected_player"] = "auto"

    return cfg


def load_config(path: Path | None = None) -> dict[str, Any]:
    p = path or config_path()
    try:
        if p.is_file():
            with p.open("r", encoding="utf-8") as fh:
                return sanitize_config(json.load(fh))
    except Exception:
        pass
    return copy.deepcopy(DEFAULT_CONFIG)


def save_config(cfg: dict[str, Any], path: Path | None = None) -> None:
    p = path or config_path()
    clean = sanitize_config(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(clean, fh, indent=2)
    tmp.replace(p)
