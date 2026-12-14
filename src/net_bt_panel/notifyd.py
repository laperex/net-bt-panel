"""Background D-Bus daemon sending SwayNC notifications on BlueZ/NetworkManager changes."""

from __future__ import annotations

import argparse
import signal
import sys

from gi.repository import Gio, GLib

from . import bluetooth, config, log, network
from .notify import notify_event
from .utils import run_cmd, split_nmcli

_LOG = log.get_logger("net_bt_panel.notifyd")

_NM_STATE_ACTIVATED = 100
_NM_STATE_DISCONNECTED = 30
_NM_STATE_UNAVAILABLE = 20


class NetBtNotifyDaemon:
    def __init__(self) -> None:
        self.loop = GLib.MainLoop()
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)

        self._bt_powered: bool | None = None
        self._bt_devices: dict[str, dict] = {}
        self._nm_wifi_enabled: bool | None = None
        self._nm_dev_info: dict[str, tuple[str, str]] = {}  # obj_path -> (iface, dev_type)
        self._nm_dev_activated: dict[str, tuple[bool, str, bool]] = {}  # obj_path -> (active, ssid, is_ap)

        self._seed_initial_state()
        self._subscribe_signals()

    def _seed_initial_state(self) -> None:
        adapter, devices = bluetooth.get_bluetooth_state()
        self._bt_powered = adapter.powered
        for d in devices:
            self._bt_devices[d.path] = {
                "mac": d.mac,
                "name": d.name,
                "connected": d.connected,
                "paired": d.paired,
                "trusted": d.trusted,
                "blocked": d.blocked,
            }

        st = network.get_network_status()
        self._nm_wifi_enabled = st.wifi_enabled

        # Map NetworkManager device paths to interface names & types
        try:
            res = self.bus.call_sync(
                "org.freedesktop.NetworkManager",
                "/org/freedesktop/NetworkManager",
                "org.freedesktop.NetworkManager",
                "GetAllDevices",
                None,
                GLib.VariantType("(ao)"),
                Gio.DBusCallFlags.NONE,
                2500,
                None,
            )
            dev_paths = res.unpack()[0]
        except Exception:
            dev_paths = []

        rc, dev_out, _ = run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev", "status"], timeout=4.0)
        nm_rows: dict[str, tuple[str, str, str]] = {}
        if rc == 0:
            for line in dev_out.splitlines():
                parts = split_nmcli(line)
                if len(parts) >= 4:
                    nm_rows[parts[0]] = (parts[1], parts[2], parts[3])

        for path in dev_paths:
            try:
                props = self.bus.call_sync(
                    "org.freedesktop.NetworkManager",
                    path,
                    "org.freedesktop.DBus.Properties",
                    "GetAll",
                    GLib.Variant("(s)", ("org.freedesktop.NetworkManager.Device",)),
                    GLib.VariantType("(a{sv})"),
                    Gio.DBusCallFlags.NONE,
                    2000,
                    None,
                ).unpack()[0]
            except Exception:
                continue
            ifname = str(props.get("Interface", ""))
            state = int(props.get("State", 0))
            dtype, _, conn = nm_rows.get(ifname, ("", "", ""))
            if dtype in ("wifi", "ethernet") and not ifname.startswith("p2p"):
                self._nm_dev_info[path] = (ifname, dtype)
                is_active = state == _NM_STATE_ACTIVATED
                is_ap = bool(st.hotspot_active and ifname == st.wifi_device)
                label = st.hotspot_ssid if is_ap else (conn if conn and conn != "--" else "")
                self._nm_dev_activated[path] = (is_active, label, is_ap)

    def _subscribe_signals(self) -> None:
        self.bus.signal_subscribe(
            "org.bluez",
            "org.freedesktop.DBus.Properties",
            "PropertiesChanged",
            None,
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_bluez_props_changed,
        )
        self.bus.signal_subscribe(
            "org.bluez",
            "org.freedesktop.DBus.ObjectManager",
            "InterfacesAdded",
            None,
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_bluez_ifaces_added,
        )
        self.bus.signal_subscribe(
            "org.bluez",
            "org.freedesktop.DBus.ObjectManager",
            "InterfacesRemoved",
            None,
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_bluez_ifaces_removed,
        )
        self.bus.signal_subscribe(
            "org.freedesktop.NetworkManager",
            "org.freedesktop.NetworkManager.Device",
            "StateChanged",
            None,
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_nm_device_state_changed,
        )
        self.bus.signal_subscribe(
            "org.freedesktop.NetworkManager",
            "org.freedesktop.DBus.Properties",
            "PropertiesChanged",
            "/org/freedesktop/NetworkManager",
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_nm_props_changed,
        )

    def _on_bluez_ifaces_added(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        obj_path, ifaces = params.unpack()
        if "org.bluez.Device1" not in ifaces:
            return
        props = ifaces["org.bluez.Device1"]
        mac = str(props.get("Address", "")).upper()
        name = str(props.get("Alias") or props.get("Name") or mac)
        connected = bool(props.get("Connected", False))
        paired = bool(props.get("Paired", False))
        trusted = bool(props.get("Trusted", False))
        blocked = bool(props.get("Blocked", False))
        prev = self._bt_devices.get(obj_path)
        self._bt_devices[obj_path] = {
            "mac": mac,
            "name": name,
            "connected": connected,
            "paired": paired,
            "trusted": trusted,
            "blocked": blocked,
        }
        if prev is None:
            if paired:
                self._notify("Bluetooth Paired", f"{name} ({mac})", icon="bluetooth", sync_key=f"bt-pair-{mac}")
            if connected:
                self._notify("Bluetooth Connected", f"{name} ({mac})", icon="bluetooth-active", sync_key=f"bt-conn-{mac}")

    def _on_bluez_ifaces_removed(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        obj_path, ifaces = params.unpack()
        if "org.bluez.Device1" not in ifaces:
            return
        prev = self._bt_devices.pop(obj_path, None)
        if prev and prev.get("paired"):
            self._notify(
                "Bluetooth Unpaired",
                f"{prev['name']} ({prev['mac']})",
                icon="bluetooth-disabled",
                sync_key=f"bt-pair-{prev['mac']}",
            )

    def _on_bluez_props_changed(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        obj_path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        iface_name, changed, _invalidated = params.unpack()
        if iface_name == "org.bluez.Adapter1" and "Powered" in changed:
            powered = bool(changed["Powered"])
            if self._bt_powered is not None and powered != self._bt_powered:
                self._notify(
                    "Bluetooth Enabled" if powered else "Bluetooth Disabled",
                    "Bluetooth adapter turned on." if powered else "Bluetooth adapter turned off.",
                    icon="bluetooth-active" if powered else "bluetooth-disabled",
                    urgency="low",
                    sync_key="bt-adapter",
                )
            self._bt_powered = powered
            return

        if iface_name != "org.bluez.Device1":
            return

        rec = self._bt_devices.get(obj_path)
        if rec is None:
            # Fetch initial snapshot for this device
            try:
                all_props = self.bus.call_sync(
                    "org.bluez",
                    obj_path,
                    "org.freedesktop.DBus.Properties",
                    "GetAll",
                    GLib.Variant("(s)", ("org.bluez.Device1",)),
                    GLib.VariantType("(a{sv})"),
                    Gio.DBusCallFlags.NONE,
                    1500,
                    None,
                ).unpack()[0]
                rec = {
                    "mac": str(all_props.get("Address", "")).upper(),
                    "name": str(all_props.get("Alias") or all_props.get("Name") or "Bluetooth Device"),
                    "connected": bool(all_props.get("Connected", False)),
                    "paired": bool(all_props.get("Paired", False)),
                    "trusted": bool(all_props.get("Trusted", False)),
                    "blocked": bool(all_props.get("Blocked", False)),
                }
                self._bt_devices[obj_path] = rec
            except Exception:
                return

        if "Alias" in changed:
            rec["name"] = str(changed["Alias"])
        mac = rec["mac"]
        name = rec["name"]

        if "Connected" in changed:
            val = bool(changed["Connected"])
            if val != rec["connected"]:
                rec["connected"] = val
                self._notify(
                    "Bluetooth Connected" if val else "Bluetooth Disconnected",
                    f"{name} ({mac})",
                    icon="bluetooth-active" if val else "bluetooth-disabled",
                    sync_key=f"bt-conn-{mac}",
                )

        if "Paired" in changed:
            val = bool(changed["Paired"])
            if val != rec["paired"]:
                rec["paired"] = val
                self._notify(
                    "Bluetooth Paired" if val else "Bluetooth Unpaired",
                    f"{name} ({mac})",
                    icon="bluetooth" if val else "bluetooth-disabled",
                    sync_key=f"bt-pair-{mac}",
                )

        if "Trusted" in changed:
            val = bool(changed["Trusted"])
            if val != rec["trusted"]:
                rec["trusted"] = val
                self._notify(
                    "Bluetooth Trust Updated",
                    f"{name}: {'Trusted' if val else 'Untrusted'}",
                    icon="bluetooth",
                    urgency="low",
                    sync_key=f"bt-trust-{mac}",
                )

        if "Blocked" in changed:
            val = bool(changed["Blocked"])
            if val != rec["blocked"]:
                rec["blocked"] = val
                self._notify(
                    "Bluetooth Block Updated",
                    f"{name}: {'Blocked' if val else 'Unblocked'}",
                    icon="bluetooth-disabled" if val else "bluetooth",
                    urgency="low",
                    sync_key=f"bt-block-{mac}",
                )

    def _on_nm_props_changed(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _obj_path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        iface_name, changed, _ = params.unpack()
        if iface_name == "org.freedesktop.NetworkManager" and "WirelessEnabled" in changed:
            val = bool(changed["WirelessEnabled"])
            if self._nm_wifi_enabled is not None and val != self._nm_wifi_enabled:
                self._notify(
                    "Wi-Fi Enabled" if val else "Wi-Fi Disabled",
                    "Wi-Fi radio turned on." if val else "Wi-Fi radio turned off.",
                    icon="network-wireless" if val else "network-wireless-offline",
                    urgency="low",
                    sync_key="nm-wifi-radio",
                )
            self._nm_wifi_enabled = val

    def _on_nm_device_state_changed(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        obj_path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        new_state, _old_state, _reason = params.unpack()
        info = self._nm_dev_info.get(obj_path)
        if info is None:
            return
        ifname, dtype = info
        prev_active, prev_label, prev_ap = self._nm_dev_activated.get(obj_path, (False, "", False))

        if new_state == _NM_STATE_ACTIVATED and not prev_active:
            st = network.get_network_status()
            if dtype == "wifi" and st.hotspot_active:
                self._nm_dev_activated[obj_path] = (True, st.hotspot_ssid, True)
                self._notify(
                    "Hotspot Started",
                    f"{st.hotspot_ssid} ({st.hotspot_ip or ifname})",
                    icon="network-wireless-hotspot",
                    sync_key=f"nm-dev-{ifname}",
                )
            elif dtype == "wifi":
                label = st.active_wifi_ssid or ifname
                self._nm_dev_activated[obj_path] = (True, label, False)
                self._notify(
                    "Wi-Fi Connected",
                    f"{label} ({ifname})",
                    icon="network-wireless-connected",
                    sync_key=f"nm-dev-{ifname}",
                )
            elif dtype == "ethernet":
                label = st.ethernet_conn or ifname
                self._nm_dev_activated[obj_path] = (True, label, False)
                self._notify(
                    "Ethernet Connected",
                    f"{label} ({ifname})",
                    icon="network-wired",
                    sync_key=f"nm-dev-{ifname}",
                )
        elif new_state in (_NM_STATE_DISCONNECTED, _NM_STATE_UNAVAILABLE) and prev_active:
            self._nm_dev_activated[obj_path] = (False, "", False)
            if prev_ap:
                self._notify(
                    "Hotspot Stopped",
                    prev_label or ifname,
                    icon="network-wireless-offline",
                    sync_key=f"nm-dev-{ifname}",
                )
            elif dtype == "wifi":
                self._notify(
                    "Wi-Fi Disconnected",
                    prev_label or ifname,
                    icon="network-wireless-offline",
                    sync_key=f"nm-dev-{ifname}",
                )
            elif dtype == "ethernet":
                self._notify(
                    "Ethernet Disconnected",
                    prev_label or ifname,
                    icon="network-wired-disconnected",
                    sync_key=f"nm-dev-{ifname}",
                )

    def _notify(self, title: str, body: str, icon: str, urgency: str = "normal", sync_key: str | None = None) -> None:
        _LOG.info("event: %s — %s", title, body)
        cfg = config.load_config(ensure_exists=False)
        if cfg.general.notifications:
            notify_event(title, body, icon=icon, urgency=urgency, sync_key=sync_key)

    def run(self) -> int:
        _LOG.info("net-bt-notifyd listening on system D-Bus (%d BT devices, %d NM ifaces)", len(self._bt_devices), len(self._nm_dev_info))
        signal.signal(signal.SIGINT, lambda *_: self.loop.quit())
        signal.signal(signal.SIGTERM, lambda *_: self.loop.quit())
        self.loop.run()
        _LOG.info("net-bt-notifyd exiting")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="net-bt-notifyd")
    parser.add_argument("--debug", action="store_true", help="Enable DEBUG logging to stderr and file")
    parser.add_argument("--log-level", default=None, help="Override log level (DEBUG, INFO, WARNING, ERROR)")
    args = parser.parse_args(argv)

    cfg = config.load_config()
    cli_level = "DEBUG" if args.debug else args.log_level
    log.configure_logging(cfg.logging, component="net-bt-notifyd", cli_level=cli_level, to_stderr=args.debug)
    daemon = NetBtNotifyDaemon()
    return daemon.run()


if __name__ == "__main__":
    raise SystemExit(main())
