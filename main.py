#!/usr/bin/env python3
"""Entry point for MPRIS OBS Overlay (GTK4 UI by default, optional --headless mode)."""

from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path

from mpris_obs.config import load_config
from mpris_obs.mpris import MprisMonitor
from mpris_obs.server import OverlayServer

APP_DIR = Path(__file__).resolve().parent
WEB_DIR = APP_DIR / "web"


def run_headless(port_override: int | None) -> int:
    cfg = load_config()
    if port_override is not None:
        cfg["port"] = port_override

    monitor = MprisMonitor(poll_interval=0.75)
    server = OverlayServer(monitor=monitor, web_dir=WEB_DIR, initial_config=cfg)
    monitor.start()
    actual_port = server.start(port=cfg["port"])
    print(f"MPRIS OBS Overlay running at http://127.0.0.1:{actual_port}/ (Ctrl+C to stop)", flush=True)

    stop = False

    def _handle_sig(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        while not stop:
            time.sleep(0.5)
    finally:
        server.stop()
        monitor.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MPRIS Now Playing HTML overlay & GTK4 controller for OBS.")
    parser.add_argument("--headless", action="store_true", help="Run the localhost overlay server without GTK UI")
    parser.add_argument("--port", type=int, default=None, help="Override localhost port (headless mode)")
    args, gtk_args = parser.parse_known_args(argv)

    if args.headless:
        return run_headless(args.port)

    from mpris_obs.window import MprisObsApp

    app = MprisObsApp(WEB_DIR)
    return app.run([sys.argv[0], *gtk_args])


if __name__ == "__main__":
    raise SystemExit(main())
