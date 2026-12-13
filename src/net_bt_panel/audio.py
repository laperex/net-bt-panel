"""PipeWire / PulseAudio Bluetooth card profile, default sink, and volume controls."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from .utils import clean_status_line, run_cmd


@dataclass
class AudioCardProfile:
    name: str
    label: str
    description: str
    dropdown_label: str
    priority: int
    available: bool
    active: bool


@dataclass
class BluetoothAudioState:
    mac: str
    card_name: str = ""
    active_profile: str = ""
    profiles: list[AudioCardProfile] = field(default_factory=list)
    sink_name: str = ""
    sink_description: str = ""
    is_default_sink: bool = False
    laptop_sink_name: str = ""
    laptop_sink_label: str = "Laptop Speakers"
    volume_pct: int | None = None
    muted: bool = False


def _pactl_env_cmd(args: list[str]) -> tuple[int, str, str]:
    # Ensure runtime dir / pulse socket stay intact even when invoked from minimal envs
    if "XDG_RUNTIME_DIR" not in os.environ:
        os.environ["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    return run_cmd(["pactl", *args], timeout=6.0)


def _friendly_profile_label(name: str, desc: str) -> str:
    low = name.lower()
    dlow = desc.lower()
    if low == "off":
        return "Off"
    if "sbc_xq" in low or "sbc-xq" in dlow:
        return "HQ SBC-XQ"
    if "ldac" in low or "ldac" in dlow:
        if "hq" in dlow:
            return "LDAC HQ"
        if "sq" in dlow:
            return "LDAC SQ"
        return "LDAC"
    if "aptx_hd" in low or "aptx-hd" in low or "aptx hd" in dlow:
        return "aptX HD"
    if "aptx_ll" in low or "aptx-ll" in low or "aptx ll" in dlow:
        return "aptX LL"
    if "aptx" in low or "aptx" in dlow:
        return "aptX"
    if "aac" in low or "aac" in dlow:
        return "HQ AAC"
    if "opus" in low or "opus" in dlow:
        return "Opus"
    if "headset" in low or "hfp" in low or "hsp" in low:
        if "msbc" in low or "msbc" in dlow:
            return "Headset mSBC"
        if "cvsd" in low or "cvsd" in dlow:
            return "Headset CVSD"
        return "Headset Mic"
    if "sbc" in low or "sbc" in dlow or low == "a2dp-sink":
        return "HQ SBC"
    return name


def _mac_card_suffix(mac: str) -> str:
    return mac.strip().upper().replace(":", "_")


def _load_json_cmd(args: list[str]) -> list[dict]:
    rc, out, _ = _pactl_env_cmd(["-f", "json", *args])
    if rc != 0 or not out.strip():
        return []
    try:
        data = json.loads(out)
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def get_bt_audio_state(mac: str) -> BluetoothAudioState | None:
    """Return live PipeWire card/sink state for a connected Bluetooth MAC, or None."""
    suffix = _mac_card_suffix(mac)
    if not suffix:
        return None
    expected_card = f"bluez_card.{suffix}"

    cards = _load_json_cmd(["list", "cards"])
    card_obj = None
    for c in cards:
        cname = str(c.get("name", ""))
        props = c.get("properties", {}) or {}
        if cname == expected_card or (
            cname.startswith("bluez_card.")
            and str(props.get("api.bluez5.address", "")).upper() == mac.upper()
        ):
            card_obj = c
            break

    if card_obj is None:
        return None

    card_name = str(card_obj.get("name", expected_card))
    active_profile = str(card_obj.get("active_profile", ""))
    raw_profiles = card_obj.get("profiles", {}) or {}
    profiles: list[AudioCardProfile] = []
    for pname, pinfo in raw_profiles.items():
        if not isinstance(pinfo, dict):
            continue
        raw_avail = pinfo.get("available", True)
        if isinstance(raw_avail, bool):
            avail = raw_avail
        else:
            avail = str(raw_avail).strip().lower() in ("true", "yes", "1")
        if not avail and pname != active_profile:
            continue
        desc = str(pinfo.get("description", pname))
        try:
            prio = int(pinfo.get("priority", 0))
        except (TypeError, ValueError):
            prio = 0
        short = _friendly_profile_label(pname, desc)
        if pname == "off":
            dd_label = "Off (Disable Audio)"
        elif "a2dp" in pname.lower():
            dd_label = f"{short} (A2DP Sink)"
        elif "headset" in pname.lower() or "hfp" in pname.lower() or "hsp" in pname.lower():
            dd_label = f"{short} (HSP/HFP)"
        else:
            dd_label = short
        profiles.append(
            AudioCardProfile(
                name=pname,
                label=short,
                description=desc,
                dropdown_label=dd_label,
                priority=prio,
                available=avail,
                active=(pname == active_profile),
            )
        )

    # Sort highest PipeWire priority first (AAC / SBC-XQ / SBC / HFP), with Off last.
    profiles.sort(key=lambda p: (1 if p.name == "off" else 0, -p.priority, p.label))

    # Guarantee unique dropdown labels if two PipeWire profile keys format similarly.
    counts: dict[str, int] = {}
    for p in profiles:
        counts[p.dropdown_label] = counts.get(p.dropdown_label, 0) + 1
    for p in profiles:
        if counts[p.dropdown_label] > 1:
            p.dropdown_label = f"{p.dropdown_label} [{p.name}]"

    rc_def, def_out, _ = _pactl_env_cmd(["get-default-sink"])
    default_sink = def_out.strip() if rc_def == 0 else ""

    sinks = _load_json_cmd(["list", "sinks"])
    bt_sink = None
    laptop_sink = None
    for s in sinks:
        sname = str(s.get("name", ""))
        sprops = s.get("properties", {}) or {}
        if (
            sname.startswith(f"bluez_output.{suffix}")
            or str(sprops.get("device.string", "")).upper() == mac.upper()
        ):
            bt_sink = s
        elif "alsa_output." in sname and laptop_sink is None:
            laptop_sink = s

    sink_name = str(bt_sink.get("name", "")) if bt_sink else ""
    sink_desc = str(bt_sink.get("description", "")) if bt_sink else ""
    muted = bool(bt_sink.get("mute", False)) if bt_sink else False
    vol_pct: int | None = None
    if bt_sink:
        vol_map = bt_sink.get("volume", {}) or {}
        for ch_info in vol_map.values():
            raw_pct = str(ch_info.get("value_percent", "")).rstrip("%").strip()
            if raw_pct.isdigit():
                vol_pct = int(raw_pct)
                break

    laptop_sink_name = str(laptop_sink.get("name", "")) if laptop_sink else ""
    laptop_sink_desc = str(laptop_sink.get("description", "Laptop Speakers")) if laptop_sink else "Laptop Speakers"
    if len(laptop_sink_desc) > 26:
        laptop_sink_desc = "Laptop Speakers"

    return BluetoothAudioState(
        mac=mac.upper(),
        card_name=card_name,
        active_profile=active_profile,
        profiles=profiles,
        sink_name=sink_name,
        sink_description=sink_desc,
        is_default_sink=bool(sink_name and sink_name == default_sink),
        laptop_sink_name=laptop_sink_name,
        laptop_sink_label=laptop_sink_desc,
        volume_pct=vol_pct,
        muted=muted,
    )


def set_card_profile(card_name: str, profile_name: str) -> tuple[bool, str]:
    rc, out, err = _pactl_env_cmd(["set-card-profile", card_name, profile_name])
    msg = clean_status_line(err or out, f"Audio profile set to {profile_name}.")
    return rc == 0, msg


def set_default_sink(sink_name: str, move_streams: bool = True) -> tuple[bool, str]:
    rc, out, err = _pactl_env_cmd(["set-default-sink", sink_name])
    if rc != 0:
        return False, clean_status_line(err or out, "Failed to switch default audio output.")

    if move_streams:
        inputs = _load_json_cmd(["list", "sink-inputs"])
        for inp in inputs:
            idx = inp.get("index")
            if idx is not None:
                _pactl_env_cmd(["move-sink-input", str(idx), sink_name])

    return True, f"Default audio output: {sink_name}"


def adjust_sink_volume(sink_name: str, delta_pct: int) -> tuple[bool, str]:
    sign = f"+{delta_pct}%" if delta_pct >= 0 else f"{delta_pct}%"
    rc, out, err = _pactl_env_cmd(["set-sink-volume", sink_name, sign])
    return rc == 0, clean_status_line(err or out, f"Volume adjusted ({sign}).")


def set_sink_mute(sink_name: str, mute: bool) -> tuple[bool, str]:
    rc, out, err = _pactl_env_cmd(["set-sink-mute", sink_name, "1" if mute else "0"])
    return rc == 0, clean_status_line(err or out, "Muted audio." if mute else "Unmuted audio.")
