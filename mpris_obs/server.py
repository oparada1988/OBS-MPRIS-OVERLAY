"""Threaded localhost HTTP + SSE + Album Art Proxy server for OBS Browser Source."""

from __future__ import annotations

import json
import mimetypes
import queue
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from .config import sanitize_config
from .mpris import MprisMonitor

MAX_ART_BYTES = 6 * 1024 * 1024
MAX_ART_CACHE_ITEMS = 32


def sniff_image_mime(data: bytes, fallback: str = "image/jpeg") -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.lstrip().startswith(b"<svg"):
        return "image/svg+xml"
    return fallback


class ArtCache:
    """Thread-safe bounded in-memory album art proxy cache for http(s):// and file:// URLs."""

    def __init__(self, max_items: int = MAX_ART_CACHE_ITEMS) -> None:
        self._max_items = max_items
        self._lock = threading.Lock()
        self._data: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._hash_to_url: OrderedDict[str, str] = OrderedDict()

    def remember_url(self, art_hash: str, art_url: str) -> None:
        if not art_hash or not art_url:
            return
        with self._lock:
            self._hash_to_url[art_hash] = art_url
            self._hash_to_url.move_to_end(art_hash)
            while len(self._hash_to_url) > self._max_items * 2:
                self._hash_to_url.popitem(last=False)

    def fetch(self, art_hash: str, fallback_url: str | None = None) -> tuple[bytes, str] | None:
        with self._lock:
            if art_hash in self._data:
                self._data.move_to_end(art_hash)
                return self._data[art_hash]
            url = fallback_url or self._hash_to_url.get(art_hash)

        if not url:
            return None

        fetched = self._load_url(url)
        if not fetched:
            return None

        with self._lock:
            self._data[art_hash] = fetched
            self._data.move_to_end(art_hash)
            while len(self._data) > self._max_items:
                self._data.popitem(last=False)
        return fetched

    @staticmethod
    def _load_url(url: str) -> tuple[bytes, str] | None:
        try:
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme == "file":
                local_path = Path(urllib.parse.unquote(parsed.path))
                if not local_path.is_file():
                    return None
                if local_path.stat().st_size > MAX_ART_BYTES:
                    return None
                raw = local_path.read_bytes()
                guessed = mimetypes.guess_type(local_path.name)[0] or "image/jpeg"
                return raw, sniff_image_mime(raw, guessed)

            if parsed.scheme in ("http", "https"):
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "MPRIS-OBS-Overlay/1.0"},
                )
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    raw = resp.read(MAX_ART_BYTES + 1)
                    if not raw or len(raw) > MAX_ART_BYTES:
                        return None
                    hdr_ct = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
                    mime = sniff_image_mime(raw, hdr_ct if hdr_ct.startswith("image/") else "image/jpeg")
                    return raw, mime
        except Exception:
            return None
        return None


class _ReuseThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class OverlayServer:
    """Controls the localhost HTTP/SSE overlay server cleanly from GTK or CLI."""

    def __init__(
        self,
        monitor: MprisMonitor,
        web_dir: Path,
        initial_config: dict[str, Any],
        on_clients_changed: Callable[[int], None] | None = None,
    ) -> None:
        self._monitor = monitor
        self._web_dir = web_dir
        self._config = sanitize_config(initial_config)
        self._on_clients_changed = on_clients_changed
        self._art_cache = ArtCache()

        self._lock = threading.Lock()
        self._httpd: _ReuseThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = self._config["port"]
        self._sse_clients: list[tuple[queue.Queue[str | None], str | None]] = []

        self._monitor.add_listener(self.broadcast_state)

    @property
    def running(self) -> bool:
        with self._lock:
            return self._httpd is not None

    @property
    def port(self) -> int:
        with self._lock:
            return self._port

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    @property
    def client_count(self) -> int:
        with self._lock:
            return len(self._sse_clients)

    def get_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._config)

    def update_config(self, new_config: dict[str, Any]) -> None:
        with self._lock:
            self._config = sanitize_config(new_config)
        self.broadcast_state()

    def build_payload(self, player_override: str | None = None) -> dict[str, Any]:
        cfg = self.get_config()
        sel_player = player_override if player_override else cfg.get("selected_player", "auto")
        ignore_browsers = bool(cfg.get("ignore_browsers_in_auto", True))

        active = self._monitor.get_active(sel_player, ignore_browsers)
        if active and active.art_hash and active.art_url:
            self._art_cache.remember_url(active.art_hash, active.art_url)

        players_summary = []
        for p in self._monitor.get_players():
            if p.art_hash and p.art_url:
                self._art_cache.remember_url(p.art_hash, p.art_url)
            players_summary.append(
                {
                    "bus_name": p.bus_name,
                    "identity": p.identity,
                    "status": p.status,
                    "title": p.title,
                }
            )

        return {
            "track": active.to_dict() if active else None,
            "config": cfg,
            "players": players_summary,
            "server_time": time.time(),
        }

    def fetch_art(self, art_hash: str) -> tuple[bytes, str] | None:
        fallback = self._monitor.find_art_url_by_hash(art_hash)
        return self._art_cache.fetch(art_hash, fallback)

    def broadcast_state(self) -> None:
        with self._lock:
            clients = list(self._sse_clients)
        if not clients:
            return

        # Cache serialized payloads per unique player_override
        cache: dict[str | None, str] = {}
        for q, p_override in clients:
            if p_override not in cache:
                cache[p_override] = json.dumps(self.build_payload(p_override), separators=(",", ":"))
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                q.put_nowait(cache[p_override])
            except Exception:
                pass

    def _register_sse(self, player_override: str | None) -> queue.Queue[str | None]:
        q: queue.Queue[str | None] = queue.Queue(maxsize=8)
        with self._lock:
            self._sse_clients.append((q, player_override))
            count = len(self._sse_clients)
        if self._on_clients_changed:
            self._on_clients_changed(count)
        return q

    def _unregister_sse(self, q: queue.Queue[str | None]) -> None:
        with self._lock:
            self._sse_clients = [(cq, po) for (cq, po) in self._sse_clients if cq is not q]
            count = len(self._sse_clients)
        if self._on_clients_changed:
            self._on_clients_changed(count)

    def start(self, port: int | None = None) -> int:
        with self._lock:
            if self._httpd is not None:
                return self._port
            bind_port = int(port if port is not None else self._config["port"])

        owner = self

        class RequestHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _send_bytes(self, status: int, content_type: str, body: bytes, cache_ctl: str = "no-store") -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache_ctl)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _serve_static(self, filename: str, content_type: str) -> None:
                p = owner._web_dir / filename
                if not p.is_file():
                    self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"Not Found")
                    return
                self._send_bytes(HTTPStatus.OK, content_type, p.read_bytes(), cache_ctl="no-store")

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                params = urllib.parse.parse_qs(parsed.query)
                player_override = (params.get("player") or [None])[0]

                if path in ("/", "/index.html"):
                    self._serve_static("index.html", "text/html; charset=utf-8")
                    return
                if path == "/overlay.css":
                    self._serve_static("overlay.css", "text/css; charset=utf-8")
                    return
                if path == "/overlay.js":
                    self._serve_static("overlay.js", "application/javascript; charset=utf-8")
                    return
                if path == "/api/state":
                    body = json.dumps(owner.build_payload(player_override)).encode("utf-8")
                    self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                    return
                if path.startswith("/art/"):
                    art_hash = path.removeprefix("/art/").strip("/")
                    fetched = owner.fetch_art(art_hash)
                    if not fetched:
                        self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"No art")
                        return
                    raw, mime = fetched
                    self._send_bytes(HTTPStatus.OK, mime, raw, cache_ctl="public, max-age=3600")
                    return
                if path == "/events":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache, no-store")
                    self.send_header("Connection", "keep-alive")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()

                    q = owner._register_sse(player_override)
                    try:
                        initial = json.dumps(owner.build_payload(player_override), separators=(",", ":"))
                        self.wfile.write(f"data: {initial}\n\n".encode("utf-8"))
                        self.wfile.flush()

                        while owner.running:
                            try:
                                msg = q.get(timeout=15.0)
                            except queue.Empty:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                                continue
                            if msg is None:
                                break
                            self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        owner._unregister_sse(q)
                    return

                self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"Not Found")

        httpd = _ReuseThreadingHTTPServer(("127.0.0.1", bind_port), RequestHandler)
        actual_port = int(httpd.server_address[1])
        t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.25}, name="mpris-obs-http", daemon=True)
        with self._lock:
            self._httpd = httpd
            self._thread = t
            self._port = actual_port
        t.start()
        return actual_port

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
            clients = list(self._sse_clients)

        for q, _ in clients:
            try:
                q.put_nowait(None)
            except Exception:
                pass

        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass

        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

        with self._lock:
            self._sse_clients.clear()
        if self._on_clients_changed:
            self._on_clients_changed(0)
