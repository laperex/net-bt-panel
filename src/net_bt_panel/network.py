"""NetworkManager backend for Wi-Fi, Ethernet, connection options, and Hotspot."""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .utils import clean_status_line, run_cmd, split_nmcli


@dataclass
class NetworkStatus:
    wifi_enabled: bool = True
    wifi_device: str = ""
    wifi_state: str = "disconnected"
    active_wifi_ssid: str = ""
    active_wifi_uuid: str = ""
    ethernet_device: str = ""
    ethernet_state: str = "unavailable"
    ethernet_conn: str = ""
    hotspot_active: bool = False
    hotspot_conn_name: str = "Hotspot"
    hotspot_uuid: str = ""
    hotspot_ssid: str = ""
    hotspot_ifname: str = ""
    hotspot_ip: str = ""
    hotspot_password: str = ""


@dataclass
class WifiNetwork:
    ssid: str
    bssid: str
    signal: int
    security: str
    in_use: bool
    chan: str = ""
    freq: str = ""
    rate: str = ""
    saved_uuid: str = ""
    saved_name: str = ""
    autoconnect: bool | None = None


@dataclass
class WifiProfileDetails:
    ssid: str
    uuid: str = ""
    conn_name: str = ""
    autoconnect: bool | None = None
    metered: str = "unknown"
    psk: str = ""
    ip4: str = ""
    gateway: str = ""
    dns: str = ""
    band: str = ""


def _read_active_hotspot(wifi_device: str) -> tuple[bool, str, str, str, str, str]:
    """Return (active, conn_name, uuid, ssid, ip, password)."""
    rc, out, _ = run_cmd(
        ["nmcli", "-t", "-f", "NAME,UUID,TYPE,DEVICE", "con", "show", "--active"],
        timeout=5.0,
    )
    if rc != 0:
        return False, "Hotspot", "", "", "", ""
    for line in out.splitlines():
        parts = split_nmcli(line)
        if len(parts) < 4:
            continue
        name, uuid, ctype, dev = parts[:4]
        if ctype != "802-11-wireless":
            continue
        rc_m, mode_out, _ = run_cmd(
            ["nmcli", "-g", "802-11-wireless.mode", "con", "show", "uuid", uuid],
            timeout=4.0,
        )
        if rc_m == 0 and mode_out.strip() == "ap":
            _, ssid_out, _ = run_cmd(
                ["nmcli", "-g", "802-11-wireless.ssid", "con", "show", "uuid", uuid],
                timeout=4.0,
            )
            _, psk_out, _ = run_cmd(
                [
                    "nmcli",
                    "-s",
                    "-g",
                    "802-11-wireless-security.psk",
                    "con",
                    "show",
                    "uuid",
                    uuid,
                ],
                timeout=4.0,
            )
            ip_val = ""
            target_dev = dev or wifi_device
            if target_dev:
                _, ip_out, _ = run_cmd(
                    ["nmcli", "-g", "IP4.ADDRESS", "dev", "show", target_dev],
                    timeout=4.0,
                )
                ip_val = ip_out.strip().splitlines()[0] if ip_out.strip() else ""
            return (
                True,
                name,
                uuid,
                ssid_out.strip() or name,
                ip_val,
                psk_out.strip(),
            )
    return False, "Hotspot", "", "", "", ""


def get_network_status() -> NetworkStatus:
    """Query current Wi-Fi, Ethernet, and Hotspot state from NetworkManager."""
    status = NetworkStatus()
    _, radio_out, _ = run_cmd(["nmcli", "radio", "wifi"], timeout=4.0)
    status.wifi_enabled = radio_out.strip().lower() == "enabled"

    rc, dev_out, _ = run_cmd(
        ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev", "status"],
        timeout=5.0,
    )
    if rc == 0:
        for line in dev_out.splitlines():
            parts = split_nmcli(line)
            if len(parts) < 4:
                continue
            dev, dtype, state, conn = parts[:4]
            if dtype == "wifi" and not status.wifi_device and not dev.startswith("p2p"):
                status.wifi_device = dev
                status.wifi_state = state
                if state == "connected" and conn != "--":
                    status.active_wifi_ssid = conn
            elif dtype == "ethernet" and not status.ethernet_device:
                status.ethernet_device = dev
                status.ethernet_state = state
                status.ethernet_conn = "" if conn == "--" else conn

    hs = _read_active_hotspot(status.wifi_device)
    (
        status.hotspot_active,
        status.hotspot_conn_name,
        status.hotspot_uuid,
        status.hotspot_ssid,
        status.hotspot_ip,
        status.hotspot_password,
    ) = hs
    if status.hotspot_active:
        status.hotspot_ifname = status.wifi_device

    if status.active_wifi_ssid:
        rc_a, act_out, _ = run_cmd(
            ["nmcli", "-t", "-f", "NAME,UUID,TYPE", "con", "show", "--active"],
            timeout=4.0,
        )
        if rc_a == 0:
            for line in act_out.splitlines():
                parts = split_nmcli(line)
                if len(parts) >= 3 and parts[2] == "802-11-wireless":
                    if parts[0] == status.active_wifi_ssid and parts[1] != status.hotspot_uuid:
                        status.active_wifi_uuid = parts[1]
                        break
    return status


def _get_saved_wifi_profiles() -> dict[str, tuple[str, str, bool]]:
    """Return mapping of ssid/name -> (conn_name, uuid, autoconnect)."""
    rc, out, _ = run_cmd(
        ["nmcli", "-t", "-f", "NAME,UUID,TYPE,AUTOCONNECT", "con", "show"],
        timeout=5.0,
    )
    profiles: dict[str, tuple[str, str, bool]] = {}
    if rc != 0:
        return profiles
    for line in out.splitlines():
        parts = split_nmcli(line)
        if len(parts) < 4:
            continue
        name, uuid, ctype, auto = parts[:4]
        if ctype == "802-11-wireless":
            profiles[name] = (name, uuid, auto.lower() == "yes")
    return profiles


def list_wifi_networks(rescan: bool = False) -> list[WifiNetwork]:
    """List scanned Wi-Fi networks merged with saved NetworkManager profile info."""
    saved = _get_saved_wifi_profiles()
    cmd = [
        "nmcli",
        "-t",
        "-f",
        "IN-USE,SSID,BSSID,SIGNAL,SECURITY,CHAN,FREQ,RATE",
        "dev",
        "wifi",
        "list",
    ]
    if rescan:
        cmd.extend(["--rescan", "yes"])

    rc, out, _ = run_cmd(cmd, timeout=18.0 if rescan else 8.0)
    if rc != 0:
        return []

    by_ssid: dict[str, WifiNetwork] = {}
    for line in out.splitlines():
        parts = split_nmcli(line)
        if len(parts) < 5:
            continue
        in_use_raw = parts[0].strip()
        ssid = parts[1].strip()
        bssid = parts[2].strip().upper()
        sig_raw = parts[3].strip()
        sec = parts[4].strip() or "Open"
        chan = parts[5].strip() if len(parts) > 5 else ""
        freq = parts[6].strip() if len(parts) > 6 else ""
        rate = parts[7].strip() if len(parts) > 7 else ""

        if not ssid:
            continue
        try:
            signal = int(sig_raw)
        except ValueError:
            signal = 0
        in_use = in_use_raw == "*"

        saved_info = saved.get(ssid)
        net = WifiNetwork(
            ssid=ssid,
            bssid=bssid,
            signal=signal,
            security=sec,
            in_use=in_use,
            chan=chan,
            freq=freq,
            rate=rate,
            saved_name=saved_info[0] if saved_info else "",
            saved_uuid=saved_info[1] if saved_info else "",
            autoconnect=saved_info[2] if saved_info else None,
        )

        existing = by_ssid.get(ssid)
        if existing is None or (net.in_use and not existing.in_use) or (
            net.in_use == existing.in_use and net.signal > existing.signal
        ):
            by_ssid[ssid] = net

    return sorted(by_ssid.values(), key=lambda n: (not n.in_use, -n.signal, n.ssid.lower()))


def get_wifi_details(ssid: str, wifi_device: str = "", saved_uuid: str = "") -> WifiProfileDetails:
    """Fetch extended saved profile & live interface info for a Wi-Fi SSID."""
    details = WifiProfileDetails(ssid=ssid, uuid=saved_uuid)
    target = saved_uuid or ssid
    if target:
        args = (
            ["nmcli", "-s", "-g", "connection.id,connection.uuid,connection.autoconnect,connection.metered,802-11-wireless-security.psk,802-11-wireless.band", "con", "show", "uuid", saved_uuid]
            if saved_uuid
            else ["nmcli", "-s", "-g", "connection.id,connection.uuid,connection.autoconnect,connection.metered,802-11-wireless-security.psk,802-11-wireless.band", "con", "show", ssid]
        )
        rc, out, _ = run_cmd(args, timeout=5.0)
        if rc == 0:
            lines = out.splitlines()
            if len(lines) >= 6:
                details.conn_name = lines[0].strip()
                details.uuid = lines[1].strip()
                details.autoconnect = lines[2].strip().lower() == "yes"
                met = lines[3].strip().lower()
                if "yes" in met:
                    details.metered = "yes"
                elif "no" in met:
                    details.metered = "no"
                else:
                    details.metered = "unknown"
                details.psk = lines[4].strip()
                details.band = lines[5].strip()

    if wifi_device:
        rc_d, dev_out, _ = run_cmd(
            ["nmcli", "-g", "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS", "dev", "show", wifi_device],
            timeout=4.0,
        )
        if rc_d == 0:
            dlines = dev_out.splitlines()
            if len(dlines) >= 1:
                details.ip4 = dlines[0].strip()
            if len(dlines) >= 2:
                details.gateway = dlines[1].strip()
            if len(dlines) >= 3:
                details.dns = dlines[2].strip()
    return details


def set_wifi_enabled(enabled: bool) -> tuple[bool, str]:
    state = "on" if enabled else "off"
    rc, out, err = run_cmd(["nmcli", "radio", "wifi", state], timeout=8.0)
    return rc == 0, clean_status_line(err or out, f"Wi-Fi turned {state}.")


def connect_wifi(ssid: str, password: str | None = None) -> tuple[bool, str]:
    cmd = ["nmcli", "dev", "wifi", "connect", ssid]
    if password:
        cmd.extend(["password", password])
    rc, out, err = run_cmd(cmd, timeout=25.0)
    return rc == 0, clean_status_line(err or out, f"Connected to {ssid}." if rc == 0 else "Connection failed.")


def disconnect_device(device: str) -> tuple[bool, str]:
    rc, out, err = run_cmd(["nmcli", "dev", "disconnect", device], timeout=10.0)
    return rc == 0, clean_status_line(err or out, f"Disconnected {device}.")


def connect_ethernet(device: str) -> tuple[bool, str]:
    rc, out, err = run_cmd(["nmcli", "dev", "connect", device], timeout=15.0)
    return rc == 0, clean_status_line(err or out, f"Connected {device}.")


def forget_connection(conn_ref: str, is_uuid: bool = False) -> tuple[bool, str]:
    cmd = ["nmcli", "con", "delete"]
    if is_uuid:
        cmd.extend(["uuid", conn_ref])
    else:
        cmd.append(conn_ref)
    rc, out, err = run_cmd(cmd, timeout=8.0)
    return rc == 0, clean_status_line(err or out, "Saved connection forgotten.")


def set_autoconnect(conn_ref: str, enabled: bool, is_uuid: bool = False) -> tuple[bool, str]:
    cmd = ["nmcli", "con", "modify"]
    if is_uuid:
        cmd.extend(["uuid", conn_ref])
    else:
        cmd.append(conn_ref)
    cmd.extend(["connection.autoconnect", "yes" if enabled else "no"])
    rc, out, err = run_cmd(cmd, timeout=6.0)
    return rc == 0, clean_status_line(
        err or out,
        f"Auto-connect {'enabled' if enabled else 'disabled'}.",
    )


def set_metered(conn_ref: str, metered: str, is_uuid: bool = False) -> tuple[bool, str]:
    cmd = ["nmcli", "con", "modify"]
    if is_uuid:
        cmd.extend(["uuid", conn_ref])
    else:
        cmd.append(conn_ref)
    cmd.extend(["connection.metered", metered])
    rc, out, err = run_cmd(cmd, timeout=6.0)
    return rc == 0, clean_status_line(err or out, f"Metered set to {metered}.")


def default_hotspot_password() -> str:
    """Return existing saved Hotspot password if any, else a random 10-char password."""
    rc, out, _ = run_cmd(
        ["nmcli", "-s", "-g", "802-11-wireless-security.psk", "con", "show", "Hotspot"],
        timeout=4.0,
    )
    if rc == 0 and len(out.strip()) >= 8:
        return out.strip()
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(10))


def start_hotspot(
    ifname: str,
    ssid: str,
    password: str,
    band: str = "bg",
) -> tuple[bool, str]:
    """Start NetworkManager Wi-Fi hotspot on `ifname`."""
    if not ifname:
        return False, "No Wi-Fi interface available for Hotspot."
    if not ssid.strip():
        return False, "Hotspot SSID cannot be empty."
    if len(password) < 8:
        return False, "Hotspot WPA2 password must be at least 8 characters."

    cmd = [
        "nmcli",
        "dev",
        "wifi",
        "hotspot",
        "ifname",
        ifname,
        "ssid",
        ssid.strip(),
        "password",
        password,
    ]
    if band in ("bg", "a"):
        cmd.extend(["band", band])

    rc, out, err = run_cmd(cmd, timeout=20.0)
    msg = clean_status_line(err or out, f"Hotspot '{ssid.strip()}' started.")
    return rc == 0, msg


def stop_hotspot(uuid_or_name: str = "Hotspot") -> tuple[bool, str]:
    target = uuid_or_name or "Hotspot"
    cmd = ["nmcli", "con", "down", "uuid", target] if "-" in target and len(target) >= 32 else ["nmcli", "con", "down", target]
    rc, out, err = run_cmd(cmd, timeout=10.0)
    return rc == 0, clean_status_line(err or out, "Hotspot stopped.")


def _escape_wifi_qr(value: str) -> str:
    for ch in ("\\", ";", ",", ":", '"'):
        value = value.replace(ch, f"\\{ch}")
    return value


def generate_wifi_qr_png(
    ssid: str,
    password: str = "",
    security: str = "WPA",
    prefix: str = "wifi",
) -> Path | None:
    """Render a Wi-Fi credentials QR PNG via qrencode and return its Path."""
    if not shutil.which("qrencode") or not ssid:
        return None
    sec_norm = security.upper()
    if "WEP" in sec_norm:
        auth = "WEP"
    elif password:
        auth = "WPA"
    else:
        auth = "nopass"
    if auth == "nopass":
        payload = f"WIFI:T:nopass;S:{_escape_wifi_qr(ssid)};;"
    else:
        payload = f"WIFI:T:{auth};S:{_escape_wifi_qr(ssid)};P:{_escape_wifi_qr(password)};;"

    runtime_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp")
    digest = hashlib.sha256(f"{prefix}:{ssid}:{auth}".encode("utf-8")).hexdigest()[:12]
    out_path = runtime_dir / f"net-bt-panel-{prefix}-{digest}.png"
    rc, _, _ = run_cmd(
        ["qrencode", "-s", "6", "-m", "2", "-o", str(out_path), payload],
        timeout=5.0,
    )
    if rc == 0 and out_path.is_file():
        try:
            out_path.chmod(0o600)
        except OSError:
            pass
        return out_path
    return None


def generate_hotspot_qr_png(ssid: str, password: str) -> Path | None:
    """Render a Wi-Fi Hotspot QR PNG via qrencode and return its Path."""
    return generate_wifi_qr_png(ssid=ssid, password=password, security="WPA", prefix="hotspot")


def open_connection_editor(uuid: str | None = None) -> tuple[bool, str]:
    """Launch nm-connection-editor detached (optionally editing a connection UUID)."""
    if not shutil.which("nm-connection-editor"):
        return False, "nm-connection-editor is not installed."
    cmd = ["nm-connection-editor"]
    if uuid:
        cmd.extend(["--edit", uuid])
    try:
        subprocess.Popen(cmd, start_new_session=True)
        return True, "Opened Network Connections editor."
    except Exception as exc:
        return False, str(exc)
