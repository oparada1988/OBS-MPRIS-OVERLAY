"""Zero-dependency Linux MPRIS D-Bus monitor using Gio.DBus."""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from gi.repository import Gio, GLib

MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
MPRIS_ROOT_IFACE = "org.mpris.MediaPlayer2"
MPRIS_PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
DBUS_PROPS_IFACE = "org.freedesktop.DBus.Properties"

BROWSER_HINTS = (
    "chromium",
    "chrome",
    "firefox",
    "brave",
    "vivaldi",
    "edge",
    "opera",
    "zen",
    "floorp",
    "epiphany",
    "waterfox",
    "librewolf",
)

DEDICATED_MUSIC_HINTS = (
    "spotify",
    "music_assistant",
    "music-assistant",
    "tidal",
    "rhythmbox",
    "strawberry",
    "clementine",
    "lollypop",
    "amberol",
    "elisa",
    "audacious",
    "cmus",
    "mpd",
    "vlc",
    "plexamp",
    "gapless",
    "g4music",
    "feishin",
    "youtube_music",
)


def is_browser_player(bus_name: str, identity: str = "") -> bool:
    hay = f"{bus_name} {identity}".lower()
    return any(tok in hay for tok in BROWSER_HINTS)


def player_priority_score(bus_name: str, identity: str, status: str, title: str) -> tuple[int, int, int, str]:
    """Higher tuple wins in Auto mode: Playing > Paused > Stopped, dedicated music apps > browsers."""
    status_rank = {"Playing": 3, "Paused": 2, "Stopped": 1}.get(status, 0)
    has_title = 1 if title.strip() else 0
    hay = f"{bus_name} {identity}".lower()
    if any(tok in hay for tok in DEDICATED_MUSIC_HINTS):
        app_rank = 3
    elif is_browser_player(bus_name, identity):
        app_rank = 1
    else:
        app_rank = 2
    return (status_rank, has_title, app_rank, identity.lower())


def friendly_name_from_bus(bus_name: str) -> str:
    short = bus_name.removeprefix(MPRIS_PREFIX)
    # Strip Chromium / companion ".instance1234" suffixes
    if ".instance" in short:
        short = short.split(".instance", 1)[0]
    if short.startswith("io_music_assistant"):
        return "Music Assistant"
    parts = [p for p in short.replace("_", " ").replace("-", " ").split(".") if p and p not in ("org", "com", "io", "net", "gnome")]
    label = " ".join(parts) if parts else short
    return label.title() if label.islower() else label


def parse_mpris_metadata(raw_meta: dict[str, Any]) -> dict[str, Any]:
    """Normalizes an unpacked MPRIS Metadata dict into clean JSON-safe fields."""
    title = str(raw_meta.get("xesam:title") or "").strip()
    raw_artist = raw_meta.get("xesam:artist")
    if isinstance(raw_artist, (list, tuple)):
        artists = [str(a).strip() for a in raw_artist if str(a).strip()]
        artist = ", ".join(artists)
    elif isinstance(raw_artist, str):
        artist = raw_artist.strip()
    else:
        artist = ""

    if not artist:
        raw_aa = raw_meta.get("xesam:albumArtist")
        if isinstance(raw_aa, (list, tuple)):
            artist = ", ".join(str(a).strip() for a in raw_aa if str(a).strip())
        elif isinstance(raw_aa, str):
            artist = raw_aa.strip()

    album = str(raw_meta.get("xesam:album") or "").strip()
    art_url = str(raw_meta.get("mpris:artUrl") or "").strip()
    track_id = str(raw_meta.get("mpris:trackid") or "").strip()

    raw_len = raw_meta.get("mpris:length", 0)
    try:
        length_us = max(0, int(raw_len))
    except (TypeError, ValueError):
        length_us = 0

    art_hash = hashlib.sha1(art_url.encode("utf-8")).hexdigest()[:14] if art_url else ""

    return {
        "title": title,
        "artist": artist,
        "album": album,
        "art_url": art_url,
        "art_hash": art_hash,
        "track_id": track_id,
        "duration_ms": length_us // 1000,
    }


@dataclass
class PlayerSnapshot:
    bus_name: str
    identity: str
    status: str = "Stopped"
    title: str = ""
    artist: str = ""
    album: str = ""
    art_url: str = ""
    art_hash: str = ""
    track_id: str = ""
    duration_ms: int = 0
    position_ms: int = 0
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "bus_name": self.bus_name,
            "identity": self.identity,
            "status": self.status,
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "art_url": self.art_url,
            "art_hash": self.art_hash,
            "art_endpoint": f"/art/{self.art_hash}" if self.art_hash else "",
            "track_id": self.track_id,
            "duration_ms": self.duration_ms,
            "position_ms": self.position_ms,
            "updated_at": self.updated_at,
        }


def choose_active_player(
    players: dict[str, PlayerSnapshot],
    selected_player: str = "auto",
    ignore_browsers_in_auto: bool = True,
) -> PlayerSnapshot | None:
    """Selects either a user-pinned player (exact or prefix match) or best active player in Auto mode."""
    if not players:
        return None

    if selected_player and selected_player != "auto":
        if selected_player in players:
            return players[selected_player]
        # Allow instance-independent prefix match (e.g. "spotify" or "org.mpris.MediaPlayer2.io_music_assistant_companion")
        sel_low = selected_player.lower()
        for bus_name, snap in players.items():
            if bus_name.lower().startswith(sel_low) or sel_low in bus_name.lower() or snap.identity.lower() == sel_low:
                return snap
        return None

    candidates = list(players.values())
    if ignore_browsers_in_auto:
        non_browsers = [p for p in candidates if not is_browser_player(p.bus_name, p.identity)]
        if non_browsers:
            candidates = non_browsers

    candidates.sort(
        key=lambda p: player_priority_score(p.bus_name, p.identity, p.status, p.title),
        reverse=True,
    )
    return candidates[0] if candidates else None


class MprisMonitor:
    """Polls and tracks all active Linux MPRIS media players on a dedicated background thread."""

    def __init__(self, poll_interval: float = 0.75) -> None:
        self._poll_interval = max(0.25, poll_interval)
        self._lock = threading.Lock()
        self._players: dict[str, PlayerSnapshot] = {}
        self._unresponsive_until: dict[str, float] = {}
        self._listeners: list[Callable[[], None]] = []
        self._stop_evt = threading.Event()
        self._wake_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_digest: str = ""

    def add_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._run_loop, name="mpris-dbus-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        self._wake_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def trigger_refresh(self) -> None:
        with self._lock:
            self._unresponsive_until.clear()
        self._wake_evt.set()

    def get_players(self) -> list[PlayerSnapshot]:
        with self._lock:
            items = list(self._players.values())
        items.sort(key=lambda p: (0 if p.status == "Playing" else 1, p.identity.lower(), p.bus_name))
        return items

    def get_active(self, selected_player: str = "auto", ignore_browsers_in_auto: bool = True) -> PlayerSnapshot | None:
        with self._lock:
            snap_copy = dict(self._players)
        return choose_active_player(snap_copy, selected_player, ignore_browsers_in_auto)

    def find_art_url_by_hash(self, art_hash: str) -> str | None:
        if not art_hash:
            return None
        with self._lock:
            for p in self._players.values():
                if p.art_hash == art_hash and p.art_url:
                    return p.art_url
        return None

    def _notify(self) -> None:
        with self._lock:
            cbs = list(self._listeners)
        for cb in cbs:
            try:
                cb()
            except Exception:
                pass

    def _dbus_get(self, bus: Gio.DBusConnection, bus_name: str, iface: str, prop: str, timeout_ms: int = 350) -> Any:
        res = bus.call_sync(
            bus_name,
            MPRIS_PATH,
            DBUS_PROPS_IFACE,
            "Get",
            GLib.Variant("(ss)", (iface, prop)),
            None,
            Gio.DBusCallFlags.NONE,
            timeout_ms,
            None,
        )
        return res.unpack()[0]

    def _poll_once(self, bus: Gio.DBusConnection) -> bool:
        now = time.time()
        try:
            res = bus.call_sync(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "ListNames",
                None,
                None,
                Gio.DBusCallFlags.NONE,
                500,
                None,
            )
            names = [n for n in res.unpack()[0] if n.startswith(MPRIS_PREFIX)]
        except Exception:
            return False

        new_players: dict[str, PlayerSnapshot] = {}
        with self._lock:
            prev_players = dict(self._players)
            backoff_map = dict(self._unresponsive_until)

        for bus_name in names:
            if backoff_map.get(bus_name, 0.0) > now:
                if bus_name in prev_players:
                    new_players[bus_name] = prev_players[bus_name]
                continue

            try:
                prev = prev_players.get(bus_name)
                if prev and prev.identity:
                    identity = prev.identity
                else:
                    try:
                        identity = str(self._dbus_get(bus, bus_name, MPRIS_ROOT_IFACE, "Identity", 350) or "").strip()
                    except Exception:
                        identity = ""
                    if not identity:
                        identity = friendly_name_from_bus(bus_name)

                status = str(self._dbus_get(bus, bus_name, MPRIS_PLAYER_IFACE, "PlaybackStatus", 350) or "Stopped")
                raw_meta = self._dbus_get(bus, bus_name, MPRIS_PLAYER_IFACE, "Metadata", 350)
                meta = parse_mpris_metadata(raw_meta if isinstance(raw_meta, dict) else {})

                pos_ms = 0
                try:
                    raw_pos = self._dbus_get(bus, bus_name, MPRIS_PLAYER_IFACE, "Position", 300)
                    pos_ms = max(0, int(raw_pos) // 1000)
                except Exception:
                    pos_ms = 0

                if meta["duration_ms"] > 0:
                    pos_ms = min(pos_ms, meta["duration_ms"])

                new_players[bus_name] = PlayerSnapshot(
                    bus_name=bus_name,
                    identity=identity,
                    status=status,
                    title=meta["title"],
                    artist=meta["artist"],
                    album=meta["album"],
                    art_url=meta["art_url"],
                    art_hash=meta["art_hash"],
                    track_id=meta["track_id"],
                    duration_ms=meta["duration_ms"],
                    position_ms=pos_ms,
                    updated_at=now,
                )
            except Exception:
                # Stalled/sandboxed player (e.g. idle Flatpak portal) — back off 10s so healthy players stay snappy
                with self._lock:
                    self._unresponsive_until[bus_name] = now + 10.0

        # Build compact change digest (quantize position to 2s buckets when playing so SSE stays light,
        # while always broadcasting immediately on track/status/player/seek changes)
        digest_parts: list[str] = []
        for b in sorted(new_players.keys()):
            p = new_players[b]
            prev = prev_players.get(b)
            # Detect seek jumps > 2.5s immediately
            seek_jump = False
            if prev and prev.track_id == p.track_id and prev.status == p.status == "Playing":
                expected = prev.position_ms + int((p.updated_at - prev.updated_at) * 1000)
                if abs(p.position_ms - expected) > 2500:
                    seek_jump = True
            pos_bucket = p.position_ms if (seek_jump or p.status != "Playing") else (p.position_ms // 5000)
            digest_parts.append(
                f"{b}|{p.identity}|{p.status}|{p.title}|{p.artist}|{p.album}|{p.art_hash}|{p.duration_ms}|{pos_bucket}"
            )
        digest = "||".join(digest_parts)

        with self._lock:
            self._players = new_players
            # Clean backoff entries for exited players
            active_set = set(names)
            for k in list(self._unresponsive_until.keys()):
                if k not in active_set:
                    del self._unresponsive_until[k]

        if digest != self._last_digest:
            self._last_digest = digest
            return True
        return False

    def _run_loop(self) -> None:
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception:
            return

        while not self._stop_evt.is_set():
            changed = self._poll_once(bus)
            if changed:
                self._notify()
            self._wake_evt.wait(timeout=self._poll_interval)
            self._wake_evt.clear()
