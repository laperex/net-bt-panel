"""Live theme loader and GTK4 CSS provider synced with theme-switch."""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from . import config, log

_LOG = log.get_logger("net_bt_panel.theme")

DEFAULT_PALETTE: dict[str, str | float] = {
    "primary": "#d59298",
    "on_primary": "#000000",
    "secondary": "#8abeb7",
    "background": "#000000",
    "surface": "#0e0e14",
    "foreground": "#cdd6f4",
    "muted": "#7f849c",
    "urgent": "#f38ba8",
    "alert": "#ff4d4d",
    "warn": "#fab387",
    "success": "#a6e3a1",
    "alpha": 0.93,
}

_DEFINE_COLOR_RE = re.compile(r"@define-color\s+([A-Za-z0-9_-]+)\s+([^;]+);")


def _palette_path() -> Path:
    return Path.home() / ".local" / "state" / "theme-switch" / "palette.json"


def _gtk_colors_path() -> Path:
    return Path.home() / ".config" / "gtk-4.0" / "theme-colors.css"


def _config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "net-bt-panel" / "config.toml"


_HEX_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")


def load_border() -> tuple[int, str]:
    """Window border (width_px, css_color). Width 0 = borderless.

    ~/.config/net-bt-panel/config.toml:
        [theme]
        border_width = 0          # 0 = none, 1+ = square border
        border_color = "#cba6f7"  # optional hex, default: palette primary
    NET_BT_BORDER_WIDTH overrides border_width.
    """
    width, color = 0, "@primary"
    try:
        with _config_path().open("rb") as f:
            theme = tomllib.load(f).get("theme", {})
        width = int(theme.get("border_width", width))
        c = theme.get("border_color")
        if isinstance(c, str) and _HEX_RE.match(c):
            color = c
    except (OSError, tomllib.TOMLDecodeError, ValueError, TypeError):
        pass
    env = os.environ.get("NET_BT_BORDER_WIDTH")
    if env:
        try:
            width = int(env)
        except ValueError:
            pass
    return max(width, 0), color


def _hex_to_rgb(color: str) -> tuple[int, int, int] | None:
    s = color.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return None
    try:
        return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    except ValueError:
        return None


def rgba(color: str, alpha: float) -> str:
    """Convert `#rrggbb` to `rgba(r, g, b, a)`, falling back safely."""
    rgb = _hex_to_rgb(color)
    if rgb is None:
        return color
    r, g, b = rgb
    return f"rgba({r}, {g}, {b}, {alpha:.2f})"


def _read_json_palette(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def load_palette(cfg: config.AppConfig | None = None) -> dict[str, str | float]:
    """Load effective theme palette: defaults -> theme-switch -> config [colors]."""
    cfg = cfg or config.load_config(ensure_exists=False)
    palette = dict(DEFAULT_PALETTE)

    if cfg.theme.sync_theme_switch:
        loaded = False
        for candidate in (config.theme_json_path(), _palette_path()):
            data = _read_json_palette(candidate)
            if data is not None:
                for key in DEFAULT_PALETTE:
                    if key in data and data[key] is not None:
                        palette[key] = data[key]
                loaded = True
                break

        if not loaded:
            css_path = _gtk_colors_path()
            if css_path.is_file():
                try:
                    text = css_path.read_text(encoding="utf-8")
                    found = {m.group(1): m.group(2).strip() for m in _DEFINE_COLOR_RE.finditer(text)}
                    mapping = {
                        "primary": "primary",
                        "on_primary": "on_primary",
                        "secondary": "secondary",
                        "background": "bg-solid",
                        "surface": "surface",
                        "foreground": "foreground",
                        "muted": "fg-muted",
                        "urgent": "urgent",
                        "alert": "alert",
                        "warn": "warn",
                    }
                    for pkey, ckey in mapping.items():
                        if ckey in found and found[ckey].startswith("#"):
                            palette[pkey] = found[ckey]
                except OSError:
                    pass

    # Explicit user overrides in config.toml always take highest priority.
    for key, hex_val in cfg.colors.items():
        palette[key] = hex_val

    palette.setdefault("hint_bg", palette["primary"])
    palette.setdefault("hint_fg", palette["on_primary"])
    palette.setdefault("focus_ring", palette["secondary"])
    return palette


def build_css(
    palette: dict[str, str | float] | None = None,
    cfg: config.AppConfig | None = None,
) -> str:
    """Render square-edge Catppuccin CSS from resolved palette and user config."""
    cfg = cfg or config.load_config(ensure_exists=False)
    p = palette or load_palette(cfg)
    primary = str(p["primary"])
    on_primary = str(p["on_primary"])
    secondary = str(p["secondary"])
    bg_hex = str(p["background"])
    surface_hex = str(p["surface"])
    fg = str(p["foreground"])
    urgent = str(p["urgent"])
    success = str(p["success"])
    hint_bg = str(p.get("hint_bg", primary))
    hint_fg = str(p.get("hint_fg", on_primary))
    focus_ring = str(p.get("focus_ring", secondary))

    font_family = cfg.theme.font_family.replace('"', '\\"')
    fs = cfg.theme.font_size
    fs_sub = max(10, fs - 1)
    fs_hint = max(10, fs - 3)
    radius = cfg.theme.border_radius
    win_alpha = cfg.theme.transparency

    # Keep dark obsidian card contrast even when background is #000000.
    bg_rgb = _hex_to_rgb(bg_hex)
    if bg_rgb == (0, 0, 0) and "surface" not in cfg.colors:
        card_bg = "rgba(14, 14, 20, 0.92)"
        row_bg = "rgba(8, 8, 12, 0.85)"
        drawer_bg = "rgba(20, 12, 18, 0.95)"
        entry_bg = "#050508"
    else:
        card_bg = rgba(surface_hex, 0.92)
        row_bg = rgba(surface_hex, 0.82)
        drawer_bg = rgba(bg_hex, 0.94)
        entry_bg = bg_hex

    fg_muted = cfg.colors.get("muted") or rgba(fg, 0.65)
    win_bg = rgba(bg_hex, win_alpha)
    hdr_bg = rgba(bg_hex, min(0.99, win_alpha + 0.05))
    hover_bg = rgba(primary, 0.14)

    bw, bcol = load_border()
    win_border = "border: none;" if bw == 0 else f"border: {bw}px solid {bcol};"

    return f"""
@define-color primary {primary};
@define-color on_primary {on_primary};
@define-color secondary {secondary};
@define-color bg {win_bg};
@define-color bg-card {card_bg};
@define-color bg-hover {hover_bg};
@define-color fg {fg};
@define-color fg-muted {fg_muted};
@define-color urgent {urgent};
@define-color ok {success};

* {{
    font-family: "{font_family}", "Cantarell", sans-serif;
    font-size: {fs}px;
    border-radius: {radius}px;
}}

window.netbt-window {{
    background-color: @bg;
    color: @fg;
    {win_border}
}}

.panel-header {{
    background-color: {hdr_bg};
    border-bottom: 1px solid alpha(@primary, 0.45);
    padding: 8px 12px;
}}

button.tab-btn {{
    background-image: none;
    background-color: transparent;
    color: @fg-muted;
    border: 1px solid alpha(@primary, 0.35);
    padding: 5px 14px;
    font-weight: 600;
    box-shadow: none;
}}

button.tab-btn:hover {{
    background-color: @bg-hover;
    color: @fg;
}}

button.tab-btn.active-tab {{
    background-color: @primary;
    color: @on_primary;
    border-color: @primary;
}}

.section-card {{
    background-color: @bg-card;
    border: 1px solid alpha(@primary, 0.35);
    padding: 8px 10px;
    margin-bottom: 6px;
}}

.section-title {{
    color: @primary;
    font-weight: 700;
    font-size: {fs}px;
}}

.dim-label {{
    color: @fg-muted;
    font-size: {fs_sub}px;
}}

.ok-label {{
    color: @ok;
    font-size: {fs_sub}px;
    font-weight: 600;
}}

.accent-label {{
    color: @primary;
    font-size: {fs_sub}px;
    font-weight: 600;
}}

.mac-in-range {{
    background-color: @secondary;
    color: @on_primary;
    font-size: {fs_sub}px;
    font-weight: 700;
    padding: 1px 6px;
}}

list.item-list {{
    background-color: transparent;
}}

list.item-list > row {{
    background-color: {row_bg};
    border: 1px solid alpha(@primary, 0.20);
    margin: 2px 0px;
    padding: 6px 8px;
}}

list.item-list > row:hover {{
    background-color: @bg-hover;
    border-color: alpha(@primary, 0.55);
}}

list.item-list > row.active-row {{
    border-color: @primary;
}}

button.action-btn {{
    background-image: none;
    background-color: rgba(0, 0, 0, 0.70);
    color: @fg;
    border: 1px solid alpha(@primary, 0.50);
    padding: 3px 10px;
    min-height: 24px;
    box-shadow: none;
}}

button.action-btn:hover {{
    background-color: @primary;
    color: @on_primary;
    border-color: @primary;
}}

button.action-btn.active-toggle {{
    background-color: alpha(@secondary, 0.20);
    color: @secondary;
    border-color: @secondary;
}}

button.action-btn.active-toggle:hover {{
    background-color: @secondary;
    color: @on_primary;
}}

button.danger-btn {{
    background-image: none;
    background-color: rgba(0, 0, 0, 0.70);
    color: @urgent;
    border: 1px solid alpha(@urgent, 0.55);
    padding: 3px 10px;
    min-height: 24px;
    box-shadow: none;
}}

button.danger-btn:hover {{
    background-color: @urgent;
    color: @on_primary;
    border-color: @urgent;
}}

entry {{
    background-color: {entry_bg};
    color: @fg;
    border: 1px solid @primary;
    padding: 4px 8px;
}}

dropdown > button {{
    background-image: none;
    background-color: {entry_bg};
    color: @fg;
    border: 1px solid alpha(@primary, 0.55);
    padding: 3px 10px;
    min-height: 24px;
    box-shadow: none;
}}

dropdown > button:hover {{
    border-color: @primary;
    background-color: @bg-hover;
}}

popover > contents {{
    background-color: {card_bg};
    color: @fg;
    border: 1px solid @primary;
    padding: 4px;
}}

popover listview {{
    background-color: transparent;
}}

popover listview > row {{
    padding: 5px 8px;
    color: @fg;
}}

popover listview > row:hover,
popover listview > row:selected {{
    background-color: @primary;
    color: @on_primary;
}}

paned > separator {{
    background-color: transparent;
    background-image: none;
    min-width: 4px;
    margin: 0px;
    padding: 0px;
}}

switch {{
    background-color: alpha(@primary, 0.20);
    border: 1px solid alpha(@primary, 0.65);
    min-width: 40px;
    min-height: 20px;
}}

switch:checked {{
    background-color: @primary;
}}

switch slider {{
    background-color: @fg;
    border-radius: 0px;
    margin: 2px;
    min-width: 14px;
    min-height: 14px;
}}

switch:checked slider {{
    background-color: @on_primary;
}}

.drawer-box {{
    background-color: {drawer_bg};
    border-top: 1px solid alpha(@primary, 0.30);
    margin-top: 6px;
    padding: 7px 6px 4px 6px;
}}

.status-bar {{
    border-top: 1px solid alpha(@primary, 0.35);
    padding: 5px 10px;
    color: @fg-muted;
    font-size: {fs_sub}px;
}}

.qr-frame {{
    background-color: #ffffff;
    padding: 6px;
    border: 1px solid @primary;
}}

button.action-btn:focus-visible,
button.danger-btn:focus-visible,
button.tab-btn:focus-visible,
dropdown > button:focus-visible,
switch:focus-visible,
.row-click-area:focus-visible {{
    outline: 2px solid {focus_ring};
    outline-offset: 1px;
    background-color: @bg-hover;
}}

.hint-badge {{
    background-color: {hint_bg};
    color: {hint_fg};
    border: 1px solid #000000;
    padding: 0px 5px;
    font-size: {fs_hint}px;
    font-weight: 800;
}}

.hint-badge.matched {{
    background-color: @secondary;
    color: @on_primary;
}}

.hint-badge.dim {{
    opacity: 0.25;
}}
"""


class ThemeWatcher:
    """Manage a GTK4 CssProvider that updates automatically on theme-switch."""

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self.provider = Gtk.CssProvider()
        self._on_change = on_change
        self._monitors: list[Gio.FileMonitor] = []
        self._debounce_id: int = 0
        self.apply()
        self._attach_display()
        self._watch_files()

    def _attach_display(self) -> None:
        display = Gdk.Display.get_default()
        if display is not None:
            # Must beat ~/.config/gtk-4.0/gtk.css (PRIORITY_USER = 800).
            Gtk.StyleContext.add_provider_for_display(
                display,
                self.provider,
                Gtk.STYLE_PROVIDER_PRIORITY_USER + 10,
            )

    def apply(self, cfg: config.AppConfig | None = None) -> config.AppConfig:
        loaded_cfg = cfg or config.load_config(ensure_exists=True)
        css = build_css(load_palette(loaded_cfg), loaded_cfg)
        self.provider.load_from_string(css)
        return loaded_cfg

    def _schedule_reload(self) -> None:
        if self._debounce_id:
            GLib.source_remove(self._debounce_id)

        def _do_reload() -> bool:
            self._debounce_id = 0
            new_cfg = self.apply()
            _LOG.info("reloaded config/theme (alt_hint_mode=%s)", new_cfg.keyboard.alt_hint_mode)
            if self._on_change is not None:
                self._on_change()
            return False

        self._debounce_id = GLib.timeout_add(90, _do_reload)

    def _watch_files(self) -> None:
        watch_targets = [
            config.config_dir(),
            _palette_path().parent,
            _gtk_colors_path().parent,
        ]
        for target in watch_targets:
            if not target.exists():
                continue
            try:
                gfile = Gio.File.new_for_path(str(target))
                monitor = gfile.monitor_directory(Gio.FileMonitorFlags.NONE, None)
                monitor.connect("changed", self._on_dir_changed)
                self._monitors.append(monitor)
            except GLib.Error:
                pass

    def _on_dir_changed(
        self,
        _monitor: Gio.FileMonitor,
        file_obj: Gio.File,
        _other: Gio.File | None,
        event_type: Gio.FileMonitorEvent,
    ) -> None:
        if event_type not in (
            Gio.FileMonitorEvent.CHANGED,
            Gio.FileMonitorEvent.CREATED,
            Gio.FileMonitorEvent.CHANGES_DONE_HINT,
            Gio.FileMonitorEvent.MOVED_IN,
        ):
            return
        name = file_obj.get_basename() or ""
        if name in {"config.toml", "theme.json", "palette.json", "theme-colors.css"}:
            self._schedule_reload()
