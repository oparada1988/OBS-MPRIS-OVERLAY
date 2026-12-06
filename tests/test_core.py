"""Unit and integration tests for MPRIS OBS Overlay."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from mpris_obs.config import DEFAULT_CONFIG, load_config, sanitize_config, save_config
from mpris_obs.mpris import (
    MprisMonitor,
    PlayerSnapshot,
    choose_active_player,
    friendly_name_from_bus,
    parse_mpris_metadata,
)
from mpris_obs.server import OverlayServer, sniff_image_mime

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"

# Minimal valid 1x1 PNG bytes for file:// art proxy testing
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


class FakeMonitor(MprisMonitor):
    def __init__(self, players: dict[str, PlayerSnapshot]) -> None:
        super().__init__()
        self._players = dict(players)


class TestMprisObsOverlay(unittest.TestCase):
    def test_config_sanitize_and_roundtrip(self) -> None:
        cfg = sanitize_config(
            {
                "port": 99999,
                "style": "invalid",
                "bg_opacity": -10,
                "corner_radius": 99,
                "text_scale": 500,
                "accent_color": "not-a-hex",
                "align": "diagonal",
            }
        )
        self.assertEqual(cfg["port"], 65535)
        self.assertEqual(cfg["style"], "glass")
        self.assertEqual(cfg["bg_opacity"], 0)
        self.assertEqual(cfg["corner_radius"], 32)
        self.assertEqual(cfg["text_scale"], 140)
        self.assertEqual(cfg["accent_color"], DEFAULT_CONFIG["accent_color"])
        self.assertEqual(cfg["align"], "left")

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            cfg["style"] = "vinyl"
            cfg["accent_mode"] = "custom"
            cfg["accent_color"] = "#ff5500"
            save_config(cfg, p)
            loaded = load_config(p)
            self.assertEqual(loaded["style"], "vinyl")
            self.assertEqual(loaded["accent_mode"], "custom")
            self.assertEqual(loaded["accent_color"], "#ff5500")

    def test_metadata_parsing_and_friendly_names(self) -> None:
        parsed = parse_mpris_metadata(
            {
                "xesam:title": "Midnight City",
                "xesam:artist": ["M83", "Guest"],
                "xesam:album": "Hurry Up, We're Dreaming",
                "mpris:length": 243_500_000,
                "mpris:artUrl": "https://example.com/cover.jpg",
                "mpris:trackid": "/org/mpris/track/1",
            }
        )
        self.assertEqual(parsed["title"], "Midnight City")
        self.assertEqual(parsed["artist"], "M83, Guest")
        self.assertEqual(parsed["album"], "Hurry Up, We're Dreaming")
        self.assertEqual(parsed["duration_ms"], 243500)
        self.assertTrue(len(parsed["art_hash"]) == 14)

        self.assertEqual(
            friendly_name_from_bus("org.mpris.MediaPlayer2.io_music_assistant_companion.instance7551"),
            "Music Assistant",
        )
        self.assertEqual(friendly_name_from_bus("org.mpris.MediaPlayer2.spotify"), "Spotify")

    def test_player_selection_auto_and_pinned(self) -> None:
        players = {
            "org.mpris.MediaPlayer2.chromium.instance1": PlayerSnapshot(
                bus_name="org.mpris.MediaPlayer2.chromium.instance1",
                identity="Chrome",
                status="Playing",
                title="Random Tab",
            ),
            "org.mpris.MediaPlayer2.spotify": PlayerSnapshot(
                bus_name="org.mpris.MediaPlayer2.spotify",
                identity="Spotify",
                status="Paused",
                title="Starlight",
            ),
            "org.mpris.MediaPlayer2.io_music_assistant_companion.instance9": PlayerSnapshot(
                bus_name="org.mpris.MediaPlayer2.io_music_assistant_companion.instance9",
                identity="Music Assistant",
                status="Playing",
                title="Time",
            ),
        }

        # Auto ignores browser and prefers Playing dedicated app (Music Assistant)
        active = choose_active_player(players, "auto", ignore_browsers_in_auto=True)
        self.assertIsNotNone(active)
        assert active is not None
        self.assertEqual(active.identity, "Music Assistant")

        # User can explicitly pin Chrome even when ignore_browsers_in_auto=True
        pinned_chrome = choose_active_player(players, "org.mpris.MediaPlayer2.chromium.instance1", True)
        self.assertIsNotNone(pinned_chrome)
        assert pinned_chrome is not None
        self.assertEqual(pinned_chrome.identity, "Chrome")

        # User can pin Spotify by short name or full bus name
        pinned_sp = choose_active_player(players, "spotify", True)
        self.assertIsNotNone(pinned_sp)
        assert pinned_sp is not None
        self.assertEqual(pinned_sp.identity, "Spotify")

    def test_http_api_sse_and_local_art_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            art_file = Path(tmp) / "cover.png"
            art_file.write_bytes(TINY_PNG)
            art_url = art_file.as_uri()
            meta = parse_mpris_metadata(
                {
                    "xesam:title": "Resonance",
                    "xesam:artist": ["HOME"],
                    "xesam:album": "Odyssey",
                    "mpris:length": 212_000_000,
                    "mpris:artUrl": art_url,
                }
            )
            snap = PlayerSnapshot(
                bus_name="org.mpris.MediaPlayer2.spotify",
                identity="Spotify",
                status="Playing",
                title=meta["title"],
                artist=meta["artist"],
                album=meta["album"],
                art_url=meta["art_url"],
                art_hash=meta["art_hash"],
                duration_ms=meta["duration_ms"],
                position_ms=42_000,
            )
            monitor = FakeMonitor({snap.bus_name: snap})
            server = OverlayServer(monitor=monitor, web_dir=WEB_DIR, initial_config=DEFAULT_CONFIG)
            port = server.start(port=0)
            try:
                base = f"http://127.0.0.1:{port}"

                # Static files
                with urllib.request.urlopen(f"{base}/", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    html = r.read().decode("utf-8")
                    self.assertIn("MPRIS OBS Overlay", html)

                with urllib.request.urlopen(f"{base}/overlay.css", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("style-vinyl", r.read().decode("utf-8"))

                # State API
                with urllib.request.urlopen(f"{base}/api/state", timeout=3) as r:
                    data = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(data["track"]["title"], "Resonance")
                    self.assertEqual(data["track"]["artist"], "HOME")
                    self.assertEqual(data["config"]["style"], "glass")
                    art_ep = data["track"]["art_endpoint"]

                # File:// art proxy serves PNG bytes with CORS header
                with urllib.request.urlopen(f"{base}{art_ep}", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    self.assertEqual(r.headers.get("Content-Type"), "image/png")
                    self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "*")
                    self.assertEqual(r.read(), TINY_PNG)

                # SSE live stream receives initial snapshot + live config push
                received: list[dict] = []

                def read_sse() -> None:
                    with urllib.request.urlopen(f"{base}/events", timeout=5) as resp:
                        for raw_line in resp:
                            line = raw_line.decode("utf-8").strip()
                            if line.startswith("data: "):
                                received.append(json.loads(line[6:]))
                                if len(received) >= 2:
                                    break

                t = threading.Thread(target=read_sse, daemon=True)
                t.start()

                # Wait briefly for initial SSE payload, then push a config update
                import time

                deadline = time.time() + 3.0
                while len(received) < 1 and time.time() < deadline:
                    time.sleep(0.05)

                updated_cfg = dict(DEFAULT_CONFIG)
                updated_cfg["style"] = "compact"
                updated_cfg["accent_color"] = "#ff00aa"
                server.update_config(updated_cfg)

                t.join(timeout=3.0)
                self.assertGreaterEqual(len(received), 2)
                self.assertEqual(received[0]["config"]["style"], "glass")
                self.assertEqual(received[1]["config"]["style"], "compact")
                self.assertEqual(received[1]["config"]["accent_color"], "#ff00aa")
            finally:
                server.stop()

    def test_mime_sniffing(self) -> None:
        self.assertEqual(sniff_image_mime(TINY_PNG), "image/png")
        self.assertEqual(sniff_image_mime(b"\xff\xd8\xff\xe0test"), "image/jpeg")
        self.assertEqual(sniff_image_mime(b"RIFF1234WEBPdata"), "image/webp")


if __name__ == "__main__":
    unittest.main()
