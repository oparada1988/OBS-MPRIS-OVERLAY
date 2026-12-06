"""GTK4 / Libadwaita control window for MPRIS OBS Overlay."""

from __future__ import annotations

import copy
import threading
import time
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .config import DEFAULT_CONFIG, STYLE_RECOMMENDED_SIZES, load_config, save_config
from .mpris import MprisMonitor, PlayerSnapshot, friendly_name_from_bus
from .server import OverlayServer

STYLE_KEYS = ["glass", "compact", "vinyl"]
STYLE_LABELS = ["Frosted Glass Card", "Compact Minimal Bar", "Vinyl / Cover Card"]

SURFACE_KEYS = ["dark", "midnight", "light"]
SURFACE_LABELS = ["Frosted Dark", "Midnight Black", "Frosted Light"]

ACCENT_MODE_KEYS = ["album", "custom"]
ACCENT_MODE_LABELS = ["Match Album Art", "Custom Color"]

ALIGN_KEYS = ["left", "center", "right"]
ALIGN_LABELS = ["Left", "Center", "Right"]

APP_CSS = """
.now-playing-card {
  background-color: alpha(@card_bg_color, 0.92);
  border-radius: 14px;
  padding: 14px;
  border: 1px solid alpha(@borders, 0.75);
}
.np-art-frame {
  border-radius: 10px;
  background-color: alpha(@accent_bg_color, 0.16);
  min-width: 72px;
  min-height: 72px;
}
.np-title {
  font-size: 16px;
  font-weight: 700;
}
.np-sub {
  opacity: 0.78;
  font-size: 13px;
}
.np-badge {
  font-size: 11px;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 999px;
  background-color: alpha(@accent_bg_color, 0.2);
  color: @accent_color;
}
.np-badge-idle {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background-color: alpha(@window_fg_color, 0.08);
  color: alpha(@window_fg_color, 0.65);
}
.np-time {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  opacity: 0.65;
}
.url-pill {
  font-family: monospace;
  font-size: 12px;
  padding: 4px 10px;
  border-radius: 8px;
  background-color: alpha(@window_fg_color, 0.07);
}
"""


def _format_ms(ms: int) -> str:
    sec = max(0, int(ms) // 1000)
    return f"{sec // 60}:{sec % 60:02d}"


def _hex_to_rgba(hex_str: str) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    if not rgba.parse(hex_str):
        rgba.parse("#38bdf8")
    return rgba


def _rgba_to_hex(rgba: Gdk.RGBA) -> str:
    r = max(0, min(255, round(rgba.red * 255)))
    g = max(0, min(255, round(rgba.green * 255)))
    b = max(0, min(255, round(rgba.blue * 255)))
    return f"#{r:02x}{g:02x}{b:02x}"


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, web_dir: Path) -> None:
        super().__init__(application=app)
        self.set_title("MPRIS OBS Overlay")
        self.set_default_size(640, 760)
        self.set_size_request(460, 560)

        self._config: dict[str, Any] = load_config()
        self._updating_ui = False
        self._player_bus_ids: list[str] = ["auto"]
        self._last_art_hash: str = ""
        self._current_track: PlayerSnapshot | None = None
        self._client_count: int = 0

        self._monitor = MprisMonitor(poll_interval=0.75)
        self._server = OverlayServer(
            monitor=self._monitor,
            web_dir=web_dir,
            initial_config=self._config,
            on_clients_changed=self._on_clients_changed_bg,
        )
        self._monitor.add_listener(self._on_mpris_changed_bg)

        self._install_css()
        self._build_ui()
        self._sync_ui_from_config()
        self._update_server_widgets()

        self._monitor.start()
        self._tick_source = GLib.timeout_add(500, self._tick_now_playing_progress)
        self.connect("close-request", self._on_close_request)

    def _install_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_string(APP_CSS)
        display = Gdk.Display.get_default()
        if display:
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

    def _build_ui(self) -> None:
        self._toast_overlay = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()

        # HeaderBar with explicit Start / Stop server control
        header = Adw.HeaderBar()
        self._win_title = Adw.WindowTitle(title="MPRIS OBS Overlay", subtitle="Server Stopped")
        header.set_title_widget(self._win_title)

        self._server_btn = Gtk.Button()
        self._server_btn.connect("clicked", self._on_toggle_server)
        header.pack_end(self._server_btn)
        toolbar.add_top_bar(header)

        # Scrollable clamped body
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp()
        clamp.set_maximum_size(640)
        clamp.set_tightening_threshold(480)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        root_box.set_margin_top(16)
        root_box.set_margin_bottom(24)
        root_box.set_margin_start(16)
        root_box.set_margin_end(16)

        # 1. Live Now Playing Preview Card
        root_box.append(self._build_now_playing_card())

        # 2. OBS Browser Source & Server Controls
        root_box.append(self._build_obs_group())

        # 3. MPRIS Player Picker
        root_box.append(self._build_player_group())

        # 4. Overlay Style & Appearance Customizer
        root_box.append(self._build_appearance_group())

        # 5. Display Element Toggles
        root_box.append(self._build_toggles_group())

        # Reset button
        reset_btn = Gtk.Button(label="Reset Appearance to Defaults")
        reset_btn.set_halign(Gtk.Align.CENTER)
        reset_btn.add_css_class("flat")
        reset_btn.connect("clicked", self._on_reset_appearance)
        root_box.append(reset_btn)

        clamp.set_child(root_box)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self._toast_overlay.set_child(toolbar)
        self.set_content(self._toast_overlay)

    def _build_now_playing_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        card.add_css_class("now-playing-card")

        art_frame = Gtk.Box()
        art_frame.add_css_class("np-art-frame")
        art_frame.set_overflow(Gtk.Overflow.HIDDEN)
        art_frame.set_valign(Gtk.Align.CENTER)

        self._art_stack = Gtk.Stack()
        self._art_stack.set_size_request(72, 72)

        fallback_icon = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
        fallback_icon.set_pixel_size(32)
        fallback_icon.set_opacity(0.65)
        self._art_stack.add_named(fallback_icon, "fallback")

        self._art_picture = Gtk.Picture()
        self._art_picture.set_content_fit(Gtk.ContentFit.COVER)
        self._art_picture.set_size_request(72, 72)
        self._art_stack.add_named(self._art_picture, "art")
        self._art_stack.set_visible_child_name("fallback")

        art_frame.append(self._art_stack)
        card.append(art_frame)

        meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        meta.set_hexpand(True)
        meta.set_valign(Gtk.Align.CENTER)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._np_badge = Gtk.Label(label="No Active Player")
        self._np_badge.add_css_class("np-badge-idle")
        self._np_badge.set_halign(Gtk.Align.START)
        top_row.append(self._np_badge)
        meta.append(top_row)

        self._np_title = Gtk.Label(label="Nothing Playing")
        self._np_title.add_css_class("np-title")
        self._np_title.set_xalign(0.0)
        self._np_title.set_ellipsize(3)  # Pango.EllipsizeMode.END
        meta.append(self._np_title)

        self._np_sub = Gtk.Label(label="Start Spotify, Music Assistant, or any MPRIS player")
        self._np_sub.add_css_class("np-sub")
        self._np_sub.set_xalign(0.0)
        self._np_sub.set_ellipsize(3)
        meta.append(self._np_sub)

        prog_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        prog_box.set_margin_top(4)
        self._np_elapsed = Gtk.Label(label="0:00")
        self._np_elapsed.add_css_class("np-time")
        self._np_progress = Gtk.ProgressBar()
        self._np_progress.set_hexpand(True)
        self._np_progress.set_valign(Gtk.Align.CENTER)
        self._np_total = Gtk.Label(label="0:00")
        self._np_total.add_css_class("np-time")
        prog_box.append(self._np_elapsed)
        prog_box.append(self._np_progress)
        prog_box.append(self._np_total)
        meta.append(prog_box)

        card.append(meta)
        return card

    def _build_obs_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="OBS Browser Source",
            description="Start the local server when you're ready, then add this URL as an OBS Browser Source.",
        )

        self._url_row = Adw.ActionRow(title="Overlay URL")
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_valign(Gtk.Align.CENTER)

        self._url_label = Gtk.Label()
        self._url_label.add_css_class("url-pill")
        self._url_label.set_selectable(True)
        btn_box.append(self._url_label)

        copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        copy_btn.set_tooltip_text("Copy OBS Browser Source URL")
        copy_btn.add_css_class("flat")
        copy_btn.connect("clicked", self._on_copy_url)
        btn_box.append(copy_btn)

        preview_btn = Gtk.Button.new_from_icon_name("web-browser-symbolic")
        preview_btn.set_tooltip_text("Open Live Preview in Browser")
        preview_btn.add_css_class("flat")
        preview_btn.connect("clicked", self._on_open_preview)
        btn_box.append(preview_btn)

        self._url_row.add_suffix(btn_box)
        group.add(self._url_row)

        port_adj = Gtk.Adjustment(value=19420, lower=1024, upper=65535, step_increment=1, page_increment=10)
        self._port_row = Adw.SpinRow(
            title="Local Server Port",
            subtitle="Bound strictly to 127.0.0.1 (localhost only)",
            adjustment=port_adj,
        )
        self._port_row.connect("notify::value", self._on_port_changed)
        group.add(self._port_row)

        return group

    def _build_player_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Media Source",
            description="Follow whichever player is playing, or lock the overlay to a specific MPRIS app.",
        )

        self._player_model = Gtk.StringList.new(["Auto (Active Playing)"])
        self._player_row = Adw.ComboRow(
            title="MPRIS Player",
            subtitle="Automatically detects Spotify, Music Assistant, browsers, VLC, and more",
            model=self._player_model,
        )
        self._player_row.connect("notify::selected", self._on_player_selected)

        refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_btn.set_tooltip_text("Rescan active MPRIS players")
        refresh_btn.set_valign(Gtk.Align.CENTER)
        refresh_btn.add_css_class("flat")
        refresh_btn.connect("clicked", self._on_refresh_players)
        self._player_row.add_suffix(refresh_btn)
        group.add(self._player_row)

        self._ignore_browsers_row = Adw.SwitchRow(
            title="Ignore Browsers in Auto Mode",
            subtitle="Prevent Chrome/Firefox tabs from overriding Spotify or Music Assistant automatically",
        )
        self._ignore_browsers_row.connect("notify::active", self._on_setting_changed)
        group.add(self._ignore_browsers_row)

        return group

    def _build_appearance_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Overlay Appearance",
            description="Every change pushes live to OBS immediately without refreshing the Browser Source.",
        )

        self._style_row = Adw.ComboRow(
            title="Layout Preset",
            model=Gtk.StringList.new(STYLE_LABELS),
        )
        self._style_row.connect("notify::selected", self._on_setting_changed)
        group.add(self._style_row)

        self._surface_row = Adw.ComboRow(
            title="Card Surface",
            model=Gtk.StringList.new(SURFACE_LABELS),
        )
        self._surface_row.connect("notify::selected", self._on_setting_changed)
        group.add(self._surface_row)

        self._accent_mode_row = Adw.ComboRow(
            title="Accent Color",
            subtitle="Automatically sample album art colors or pick a fixed brand accent",
            model=Gtk.StringList.new(ACCENT_MODE_LABELS),
        )
        self._accent_mode_row.connect("notify::selected", self._on_setting_changed)
        group.add(self._accent_mode_row)

        self._accent_color_row = Adw.ActionRow(
            title="Custom Accent Color",
            subtitle="Used for the progress bar, equalizer bars, and subtle card glow",
        )
        color_dialog = Gtk.ColorDialog(with_alpha=False)
        self._color_btn = Gtk.ColorDialogButton(dialog=color_dialog)
        self._color_btn.set_valign(Gtk.Align.CENTER)
        self._color_btn.connect("notify::rgba", self._on_setting_changed)
        self._accent_color_row.add_suffix(self._color_btn)
        group.add(self._accent_color_row)

        self._opacity_row = Adw.SpinRow(
            title="Background Opacity (%)",
            adjustment=Gtk.Adjustment(value=78, lower=0, upper=100, step_increment=5, page_increment=10),
        )
        self._opacity_row.connect("notify::value", self._on_setting_changed)
        group.add(self._opacity_row)

        self._radius_row = Adw.SpinRow(
            title="Corner Radius (px)",
            adjustment=Gtk.Adjustment(value=18, lower=0, upper=32, step_increment=2, page_increment=4),
        )
        self._radius_row.connect("notify::value", self._on_setting_changed)
        group.add(self._radius_row)

        self._scale_row = Adw.SpinRow(
            title="Text Scale (%)",
            adjustment=Gtk.Adjustment(value=100, lower=80, upper=140, step_increment=5, page_increment=10),
        )
        self._scale_row.connect("notify::value", self._on_setting_changed)
        group.add(self._scale_row)

        self._align_row = Adw.ComboRow(
            title="Horizontal Alignment",
            subtitle="Alignment inside the OBS Browser Source frame",
            model=Gtk.StringList.new(ALIGN_LABELS),
        )
        self._align_row.connect("notify::selected", self._on_setting_changed)
        group.add(self._align_row)

        return group

    def _build_toggles_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title="Display Elements &amp; Behavior")

        self._show_art_row = Adw.SwitchRow(title="Show Album Art")
        self._show_progress_row = Adw.SwitchRow(title="Show Progress Bar &amp; Timestamps")
        self._show_album_row = Adw.SwitchRow(title="Show Album Name")
        self._show_badge_row = Adw.SwitchRow(title="Show Player Badge")
        self._marquee_row = Adw.SwitchRow(
            title="Scroll Long Titles",
            subtitle="Smooth marquee animation when track titles exceed card width",
        )
        self._autohide_row = Adw.SwitchRow(
            title="Auto-Hide When Paused or Stopped",
            subtitle="Fades the overlay out cleanly in OBS when playback stops",
        )

        for row in (
            self._show_art_row,
            self._show_progress_row,
            self._show_album_row,
            self._show_badge_row,
            self._marquee_row,
            self._autohide_row,
        ):
            row.connect("notify::active", self._on_setting_changed)
            group.add(row)

        return group

    def _sync_ui_from_config(self) -> None:
        self._updating_ui = True
        try:
            c = self._config
            self._port_row.set_value(c["port"])
            self._ignore_browsers_row.set_active(c["ignore_browsers_in_auto"])
            self._style_row.set_selected(STYLE_KEYS.index(c["style"]) if c["style"] in STYLE_KEYS else 0)
            self._surface_row.set_selected(
                SURFACE_KEYS.index(c["theme_surface"]) if c["theme_surface"] in SURFACE_KEYS else 0
            )
            self._accent_mode_row.set_selected(
                ACCENT_MODE_KEYS.index(c["accent_mode"]) if c["accent_mode"] in ACCENT_MODE_KEYS else 0
            )
            self._color_btn.set_rgba(_hex_to_rgba(c["accent_color"]))
            self._accent_color_row.set_visible(c["accent_mode"] == "custom")
            self._opacity_row.set_value(c["bg_opacity"])
            self._radius_row.set_value(c["corner_radius"])
            self._scale_row.set_value(c["text_scale"])
            self._align_row.set_selected(ALIGN_KEYS.index(c["align"]) if c["align"] in ALIGN_KEYS else 0)

            self._show_art_row.set_active(c["show_art"])
            self._show_progress_row.set_active(c["show_progress"])
            self._show_album_row.set_active(c["show_album"])
            self._show_badge_row.set_active(c["show_player_badge"])
            self._marquee_row.set_active(c["marquee"])
            self._autohide_row.set_active(c["autohide"])

            self._ignore_browsers_row.set_sensitive(c["selected_player"] == "auto")
            self._update_url_row()
        finally:
            self._updating_ui = False

    def _update_url_row(self) -> None:
        port = self._server.port if self._server.running else int(self._config["port"])
        url = f"http://127.0.0.1:{port}/"
        w, h = STYLE_RECOMMENDED_SIZES.get(self._config["style"], (520, 156))
        self._url_label.set_text(url)
        self._url_row.set_subtitle(f"Recommended OBS size for this preset: {w} × {h} px")

    def _update_server_widgets(self) -> None:
        running = self._server.running
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        icon = Gtk.Image.new_from_icon_name(
            "media-playback-stop-symbolic" if running else "media-playback-start-symbolic"
        )
        lbl = Gtk.Label(label="Stop Server" if running else "Start Server")
        btn_box.append(icon)
        btn_box.append(lbl)
        self._server_btn.set_child(btn_box)

        self._server_btn.remove_css_class("suggested-action")
        self._server_btn.remove_css_class("destructive-action")
        self._server_btn.add_css_class("destructive-action" if running else "suggested-action")

        self._port_row.set_sensitive(not running)
        self._port_row.set_subtitle(
            "Stop server to change port" if running else "Bound strictly to 127.0.0.1 (localhost only)"
        )

        if running:
            clients_txt = (
                f"{self._client_count} OBS/browser client{'s' if self._client_count != 1 else ''}"
                if self._client_count > 0
                else "Waiting for OBS Browser Source"
            )
            self._win_title.set_subtitle(f"Running on 127.0.0.1:{self._server.port} · {clients_txt}")
        else:
            self._win_title.set_subtitle("Server Stopped")
        self._update_url_row()

    def _show_toast(self, message: str) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(2)
        self._toast_overlay.add_toast(toast)

    def _on_toggle_server(self, _btn: Gtk.Button) -> None:
        if self._server.running:
            self._server.stop()
            self._update_server_widgets()
            self._show_toast("Overlay server stopped")
        else:
            try:
                port = int(self._config["port"])
                self._server.start(port=port)
                self._update_server_widgets()
                self._show_toast(f"Overlay server running on port {self._server.port}")
            except OSError as exc:
                self._show_toast(f"Could not bind port {self._config['port']}: {exc.strerror or exc}")

    def _on_copy_url(self, _btn: Gtk.Button) -> None:
        port = self._server.port if self._server.running else int(self._config["port"])
        url = f"http://127.0.0.1:{port}/"
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(url)
            self._show_toast("Copied OBS Browser Source URL")

    def _on_open_preview(self, _btn: Gtk.Button) -> None:
        if not self._server.running:
            self._show_toast("Start the server first to open the live preview")
            return
        url = f"http://127.0.0.1:{self._server.port}/?preview=1"
        launcher = Gtk.UriLauncher.new(url)
        launcher.launch(self, None, None, None)

    def _on_port_changed(self, row: Adw.SpinRow, _pspec: Any) -> None:
        if self._updating_ui:
            return
        self._config["port"] = int(row.get_value())
        save_config(self._config)
        self._server.update_config(self._config)
        self._update_url_row()

    def _on_refresh_players(self, _btn: Gtk.Button) -> None:
        self._monitor.trigger_refresh()
        self._show_toast("Scanning active MPRIS players…")

    def _on_player_selected(self, row: Adw.ComboRow, _pspec: Any) -> None:
        if self._updating_ui:
            return
        idx = row.get_selected()
        if 0 <= idx < len(self._player_bus_ids):
            self._config["selected_player"] = self._player_bus_ids[idx]
            self._ignore_browsers_row.set_sensitive(self._config["selected_player"] == "auto")
            save_config(self._config)
            self._server.update_config(self._config)
            self._refresh_now_playing_ui()

    def _on_setting_changed(self, *_args: Any) -> None:
        if self._updating_ui:
            return
        self._config["ignore_browsers_in_auto"] = self._ignore_browsers_row.get_active()
        self._config["style"] = STYLE_KEYS[min(self._style_row.get_selected(), len(STYLE_KEYS) - 1)]
        self._config["theme_surface"] = SURFACE_KEYS[min(self._surface_row.get_selected(), len(SURFACE_KEYS) - 1)]
        self._config["accent_mode"] = ACCENT_MODE_KEYS[
            min(self._accent_mode_row.get_selected(), len(ACCENT_MODE_KEYS) - 1)
        ]
        self._config["accent_color"] = _rgba_to_hex(self._color_btn.get_rgba())
        self._config["bg_opacity"] = int(self._opacity_row.get_value())
        self._config["corner_radius"] = int(self._radius_row.get_value())
        self._config["text_scale"] = int(self._scale_row.get_value())
        self._config["align"] = ALIGN_KEYS[min(self._align_row.get_selected(), len(ALIGN_KEYS) - 1)]

        self._config["show_art"] = self._show_art_row.get_active()
        self._config["show_progress"] = self._show_progress_row.get_active()
        self._config["show_album"] = self._show_album_row.get_active()
        self._config["show_player_badge"] = self._show_badge_row.get_active()
        self._config["marquee"] = self._marquee_row.get_active()
        self._config["autohide"] = self._autohide_row.get_active()

        self._accent_color_row.set_visible(self._config["accent_mode"] == "custom")
        self._update_url_row()

        save_config(self._config)
        self._server.update_config(self._config)
        self._refresh_now_playing_ui()

    def _on_reset_appearance(self, _btn: Gtk.Button) -> None:
        preserved_port = self._config["port"]
        preserved_player = self._config["selected_player"]
        preserved_ignore = self._config["ignore_browsers_in_auto"]
        self._config = copy.deepcopy(DEFAULT_CONFIG)
        self._config["port"] = preserved_port
        self._config["selected_player"] = preserved_player
        self._config["ignore_browsers_in_auto"] = preserved_ignore
        save_config(self._config)
        self._sync_ui_from_config()
        self._server.update_config(self._config)
        self._show_toast("Overlay appearance reset to defaults")

    def _on_clients_changed_bg(self, count: int) -> None:
        GLib.idle_add(self._apply_client_count, count)

    def _apply_client_count(self, count: int) -> bool:
        self._client_count = count
        self._update_server_widgets()
        return False

    def _on_mpris_changed_bg(self) -> None:
        GLib.idle_add(self._refresh_players_and_track)

    def _refresh_players_and_track(self) -> bool:
        players = self._monitor.get_players()
        saved_sel = self._config.get("selected_player", "auto")

        new_ids = ["auto"]
        new_labels = ["Auto (Active Playing)"]
        for p in players:
            new_ids.append(p.bus_name)
            new_labels.append(f"{p.identity} ({p.status})")

        if saved_sel != "auto" and saved_sel not in new_ids:
            new_ids.append(saved_sel)
            new_labels.append(f"{friendly_name_from_bus(saved_sel)} (Offline)")

        if new_ids != self._player_bus_ids or [
            self._player_model.get_string(i) for i in range(self._player_model.get_n_items())
        ] != new_labels:
            self._updating_ui = True
            try:
                self._player_bus_ids = new_ids
                self._player_model.splice(0, self._player_model.get_n_items(), new_labels)
                target_idx = new_ids.index(saved_sel) if saved_sel in new_ids else 0
                self._player_row.set_selected(target_idx)
            finally:
                self._updating_ui = False

        self._refresh_now_playing_ui()
        return False

    def _refresh_now_playing_ui(self) -> None:
        track = self._monitor.get_active(
            self._config.get("selected_player", "auto"),
            bool(self._config.get("ignore_browsers_in_auto", True)),
        )
        self._current_track = track

        if not track or (not track.title and not track.artist):
            self._np_badge.set_text("No Active Player")
            self._np_badge.remove_css_class("np-badge")
            self._np_badge.add_css_class("np-badge-idle")
            self._np_title.set_text("Nothing Playing")
            self._np_sub.set_text("Start Spotify, Music Assistant, or any MPRIS player")
            self._np_progress.set_fraction(0.0)
            self._np_elapsed.set_text("0:00")
            self._np_total.set_text("0:00")
            if self._last_art_hash:
                self._last_art_hash = ""
                self._art_stack.set_visible_child_name("fallback")
            return

        self._np_badge.set_text(f"{track.identity} · {track.status}")
        if track.status == "Playing":
            self._np_badge.remove_css_class("np-badge-idle")
            self._np_badge.add_css_class("np-badge")
        else:
            self._np_badge.remove_css_class("np-badge")
            self._np_badge.add_css_class("np-badge-idle")

        self._np_title.set_text(track.title or "Unknown Title")
        sub = track.artist or track.identity
        if track.album and track.album != track.title:
            sub = f"{sub} — {track.album}" if sub else track.album
        self._np_sub.set_text(sub)

        if track.art_hash != self._last_art_hash:
            self._last_art_hash = track.art_hash
            if not track.art_hash:
                self._art_stack.set_visible_child_name("fallback")
            else:
                art_hash = track.art_hash
                threading.Thread(
                    target=self._load_preview_art_bg,
                    args=(art_hash,),
                    daemon=True,
                ).start()

        self._tick_now_playing_progress()

    def _load_preview_art_bg(self, art_hash: str) -> None:
        fetched = self._server.fetch_art(art_hash)
        if not fetched:
            GLib.idle_add(self._apply_preview_art, art_hash, None)
            return
        raw, _mime = fetched
        GLib.idle_add(self._apply_preview_art, art_hash, raw)

    def _apply_preview_art(self, art_hash: str, raw: bytes | None) -> bool:
        if art_hash != self._last_art_hash:
            return False
        if not raw:
            self._art_stack.set_visible_child_name("fallback")
            return False
        try:
            tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(raw))
            self._art_picture.set_paintable(tex)
            self._art_stack.set_visible_child_name("art")
        except Exception:
            self._art_stack.set_visible_child_name("fallback")
        return False

    def _tick_now_playing_progress(self) -> bool:
        track = self._current_track
        if track and track.duration_ms > 0:
            elapsed_extra = int((time.time() - track.updated_at) * 1000) if track.status == "Playing" else 0
            pos = max(0, min(track.duration_ms, track.position_ms + elapsed_extra))
            self._np_progress.set_fraction(pos / track.duration_ms)
            self._np_elapsed.set_text(_format_ms(pos))
            self._np_total.set_text(_format_ms(track.duration_ms))
        else:
            self._np_progress.set_fraction(0.0)
            self._np_elapsed.set_text("0:00")
            self._np_total.set_text("0:00")
        return True

    def _on_close_request(self, _win: Gtk.Window) -> bool:
        if self._tick_source:
            GLib.source_remove(self._tick_source)
            self._tick_source = 0
        self._server.stop()
        self._monitor.stop()
        return False


class MprisObsApp(Adw.Application):
    def __init__(self, web_dir: Path) -> None:
        super().__init__(application_id="io.github.oparada1988.MprisObsOverlay")
        self._web_dir = web_dir

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = MainWindow(self, self._web_dir)
        win.present()
