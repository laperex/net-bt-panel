"""User configuration loader and defaults under ~/.config/net-bt-panel/."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .hints import HINT_ALPHABET

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

COLOR_OVERRIDE_KEYS = (
    "primary",
    "on_primary",
    "secondary",
    "background",
    "surface",
    "foreground",
    "muted",
    "urgent",
    "success",
    "hint_bg",
    "hint_fg",
    "focus_ring",
)

DEFAULT_CONFIG_TOML = """# net-bt-panel user configuration
# Changes to this file and theme.json reload live while the panel is open.

[general]
# "horizontal" (50/50 side-by-side) or "vertical" (compact single column)
layout = "horizontal"
# Initial tab when launched without --wifi / --bluetooth: "wifi" or "bluetooth"
default_tab = "wifi"
# Send SwayNC desktop notifications on connection/profile changes
notifications = true
# Default Wi-Fi Hotspot SSID (empty = "<hostname>-Hotspot") and band ("bg" = 2.4 GHz, "a" = 5 GHz)
hotspot_ssid = ""
hotspot_band = "bg"

[keyboard]
# Alt jump-hint behavior: "hold" (visible while holding Alt) or "toggle" (tap Alt to toggle on/off)
alt_hint_mode = "hold"
# Home-row hint alphabet (same scheme as foot terminal URL hints)
hint_letters = "sadfjklewcmpgh"
enable_f5_refresh = true
enable_arrow_navigation = true

[theme]
# Sync base colors from theme-switch (~/.config/net-bt-panel/theme.json / palette.json)
sync_theme_switch = true
font_family = "JetBrainsMono Nerd Font"
font_size = 14
# Window opacity (0.55 - 1.00) and square-edge corner radius in px
transparency = 0.93
border_radius = 0

[colors]
# Optional explicit hex overrides (take priority over theme-switch).
# Uncomment any line to override that token:
# primary = "#d59298"
# on_primary = "#000000"
# secondary = "#8abeb7"
# background = "#000000"
# surface = "#0e0e14"
# foreground = "#cdd6f4"
# muted = "#7f849c"
# urgent = "#f38ba8"
# success = "#a6e3a1"
# hint_bg = "#d59298"
# hint_fg = "#000000"
# focus_ring = "#8abeb7"

[logging]
enabled = true
# Levels: "DEBUG", "INFO", "WARNING", "ERROR"
level = "INFO"
# Leave empty to log under ~/.local/state/net-bt-panel/
file = ""
max_bytes = 1048576
backup_count = 3
"""


def config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "net-bt-panel"


def config_path() -> Path:
    return config_dir() / "config.toml"


def theme_json_path() -> Path:
    return config_dir() / "theme.json"


def _norm_hex(val: object) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not _HEX_COLOR_RE.fullmatch(s):
        return None
    if len(s) == 4:
        return "#" + "".join(ch * 2 for ch in s[1:])
    return s.lower()


@dataclass
class GeneralConfig:
    layout: str = "horizontal"
    default_tab: str = "wifi"
    notifications: bool = True
    hotspot_ssid: str = ""
    hotspot_band: str = "bg"


@dataclass
class KeyboardConfig:
    alt_hint_mode: str = "hold"
    hint_letters: str = HINT_ALPHABET
    enable_f5_refresh: bool = True
    enable_arrow_navigation: bool = True


@dataclass
class ThemeConfig:
    sync_theme_switch: bool = True
    font_family: str = "JetBrainsMono Nerd Font"
    font_size: int = 14
    transparency: float = 0.93
    border_radius: int = 0


@dataclass
class LoggingConfig:
    enabled: bool = True
    level: str = "INFO"
    file: str = ""
    max_bytes: int = 1_048_576
    backup_count: int = 3


@dataclass
class AppConfig:
    general: GeneralConfig = field(default_factory=GeneralConfig)
    keyboard: KeyboardConfig = field(default_factory=KeyboardConfig)
    theme: ThemeConfig = field(default_factory=ThemeConfig)
    colors: dict[str, str] = field(default_factory=dict)
    logging: LoggingConfig = field(default_factory=LoggingConfig)


def ensure_default_config() -> Path:
    """Create ~/.config/net-bt-panel/config.toml with defaults if it does not exist."""
    cfg_file = config_path()
    if not cfg_file.exists():
        try:
            cfg_file.parent.mkdir(parents=True, exist_ok=True)
            cfg_file.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
        except OSError:
            pass
    return cfg_file


def _dedupe_letters(raw: str) -> str:
    seen: set[str] = set()
    out: list[str] = []
    for ch in raw.lower():
        if ch.isalpha() and ch not in seen:
            seen.add(ch)
            out.append(ch)
    return "".join(out) if len(out) >= 2 else HINT_ALPHABET


def load_config(ensure_exists: bool = True) -> AppConfig:
    """Load AppConfig from ~/.config/net-bt-panel/config.toml safely."""
    cfg = AppConfig()
    cfg_file = ensure_default_config() if ensure_exists else config_path()
    if not cfg_file.is_file():
        return cfg

    try:
        data = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return cfg

    if not isinstance(data, dict):
        return cfg

    gen = data.get("general")
    if isinstance(gen, dict):
        layout = str(gen.get("layout", cfg.general.layout)).strip().lower()
        if layout in ("horizontal", "vertical"):
            cfg.general.layout = layout
        dtab = str(gen.get("default_tab", cfg.general.default_tab)).strip().lower()
        if dtab in ("wifi", "bluetooth"):
            cfg.general.default_tab = dtab
        if isinstance(gen.get("notifications"), bool):
            cfg.general.notifications = gen["notifications"]
        if isinstance(gen.get("hotspot_ssid"), str):
            cfg.general.hotspot_ssid = gen["hotspot_ssid"].strip()
        band = str(gen.get("hotspot_band", cfg.general.hotspot_band)).strip().lower()
        if band in ("bg", "a"):
            cfg.general.hotspot_band = band

    kb = data.get("keyboard")
    if isinstance(kb, dict):
        mode = str(kb.get("alt_hint_mode", cfg.keyboard.alt_hint_mode)).strip().lower()
        if mode in ("hold", "toggle"):
            cfg.keyboard.alt_hint_mode = mode
        if isinstance(kb.get("hint_letters"), str):
            cfg.keyboard.hint_letters = _dedupe_letters(kb["hint_letters"])
        if isinstance(kb.get("enable_f5_refresh"), bool):
            cfg.keyboard.enable_f5_refresh = kb["enable_f5_refresh"]
        if isinstance(kb.get("enable_arrow_navigation"), bool):
            cfg.keyboard.enable_arrow_navigation = kb["enable_arrow_navigation"]

    th = data.get("theme")
    if isinstance(th, dict):
        if isinstance(th.get("sync_theme_switch"), bool):
            cfg.theme.sync_theme_switch = th["sync_theme_switch"]
        if isinstance(th.get("font_family"), str) and th["font_family"].strip():
            cfg.theme.font_family = th["font_family"].strip()
        if isinstance(th.get("font_size"), int) and not isinstance(th["font_size"], bool):
            cfg.theme.font_size = max(9, min(28, th["font_size"]))
        if isinstance(th.get("transparency"), (int, float)) and not isinstance(th["transparency"], bool):
            cfg.theme.transparency = max(0.50, min(1.00, float(th["transparency"])))
        if isinstance(th.get("border_radius"), int) and not isinstance(th["border_radius"], bool):
            cfg.theme.border_radius = max(0, min(24, th["border_radius"]))

    cols = data.get("colors")
    if isinstance(cols, dict):
        for key in COLOR_OVERRIDE_KEYS:
            parsed = _norm_hex(cols.get(key))
            if parsed is not None:
                cfg.colors[key] = parsed

    lg = data.get("logging")
    if isinstance(lg, dict):
        if isinstance(lg.get("enabled"), bool):
            cfg.logging.enabled = lg["enabled"]
        lvl = str(lg.get("level", cfg.logging.level)).strip().upper()
        if lvl in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            cfg.logging.level = lvl
        if isinstance(lg.get("file"), str):
            cfg.logging.file = os.path.expanduser(lg["file"].strip())
        if isinstance(lg.get("max_bytes"), int) and not isinstance(lg["max_bytes"], bool):
            cfg.logging.max_bytes = max(32_768, lg["max_bytes"])
        if isinstance(lg.get("backup_count"), int) and not isinstance(lg["backup_count"], bool):
            cfg.logging.backup_count = max(0, min(20, lg["backup_count"]))

    return cfg
