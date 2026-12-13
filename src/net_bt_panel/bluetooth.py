"""BlueZ D-Bus + ANSI-clean bluetoothctl backend."""

from __future__ import annotations

from dataclasses import dataclass

from gi.repository import Gio, GLib

from .utils import clean_status_line, run_cmd


@dataclass
class BluetoothAdapterState:
    path: str = "/org/bluez/hci0"
    powered: bool = False
    discovering: bool = False
    alias: str = ""
    address: str = ""


@dataclass
class BluetoothDevice:
    path: str
    mac: str
    name: str
    icon: str
    connected: bool
    paired: bool
    trusted: bool
    blocked: bool
    rssi: int | None
    battery: int | None
    in_range: bool


def _get_managed_objects() -> dict:
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        res = bus.call_sync(
            "org.bluez",
            "/",
            "org.freedesktop.DBus.ObjectManager",
            "GetManagedObjects",
            None,
            GLib.VariantType("(a{oa{sa{sv}}})"),
            Gio.DBusCallFlags.NONE,
            2500,
            None,
        )
        return res.unpack()[0]
    except Exception:
        return {}


def get_bluetooth_state(seen_rssi: dict[str, int | None] | None = None) -> tuple[BluetoothAdapterState, list[BluetoothDevice]]:
    """Read BlueZ adapter state and all known/discovered devices cleanly."""
    objects = _get_managed_objects()
    adapter = BluetoothAdapterState()
    devices: list[BluetoothDevice] = []

    for path, ifaces in objects.items():
        if "org.bluez.Adapter1" in ifaces and adapter.address == "":
            props = ifaces["org.bluez.Adapter1"]
            adapter = BluetoothAdapterState(
                path=path,
                powered=bool(props.get("Powered", False)),
                discovering=bool(props.get("Discovering", False)),
                alias=str(props.get("Alias", "")),
                address=str(props.get("Address", "")).upper(),
            )
        elif "org.bluez.Device1" in ifaces:
            props = ifaces["org.bluez.Device1"]
            mac = str(props.get("Address", "")).upper()
            if not mac:
                continue
            name = str(props.get("Alias") or props.get("Name") or mac)
            rssi_raw = props.get("RSSI")
            rssi = int(rssi_raw) if rssi_raw is not None else None
            if rssi is not None and seen_rssi is not None:
                seen_rssi[mac] = rssi
            elif seen_rssi is not None and mac in seen_rssi and rssi is None:
                # Retain recently seen RSSI during the current session when adapter stops briefly.
                pass

            batt_props = ifaces.get("org.bluez.Battery1")
            battery = int(batt_props["Percentage"]) if batt_props and "Percentage" in batt_props else None
            connected = bool(props.get("Connected", False))
            in_range = (rssi is not None) or (seen_rssi is not None and mac in seen_rssi)
            display_rssi = rssi if rssi is not None else (seen_rssi.get(mac) if seen_rssi else None)

            devices.append(
                BluetoothDevice(
                    path=path,
                    mac=mac,
                    name=name,
                    icon=str(props.get("Icon", "")),
                    connected=connected,
                    paired=bool(props.get("Paired", False)),
                    trusted=bool(props.get("Trusted", False)),
                    blocked=bool(props.get("Blocked", False)),
                    rssi=display_rssi,
                    battery=battery,
                    in_range=in_range,
                )
            )

    devices.sort(
        key=lambda d: (
            not d.connected,
            not (d.in_range and d.paired),
            not d.in_range,
            not d.paired,
            -(d.rssi if d.rssi is not None else -999),
            d.name.lower(),
        )
    )
    return adapter, devices


def _set_dbus_prop(path: str, iface: str, prop: str, variant: GLib.Variant) -> tuple[bool, str]:
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        bus.call_sync(
            "org.bluez",
            path,
            "org.freedesktop.DBus.Properties",
            "Set",
            GLib.Variant("(ssv)", (iface, prop, variant)),
            None,
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        return True, ""
    except Exception as exc:
        return False, str(exc)


def set_power(enabled: bool, adapter_path: str = "/org/bluez/hci0") -> tuple[bool, str]:
    ok, err = _set_dbus_prop(adapter_path, "org.bluez.Adapter1", "Powered", GLib.Variant("b", enabled))
    if ok:
        return True, f"Bluetooth {'enabled' if enabled else 'disabled'}."
    state = "on" if enabled else "off"
    rc, out, berr = run_cmd(["bluetoothctl", "power", state], timeout=6.0)
    return rc == 0, clean_status_line(berr or out or err, f"Bluetooth turned {state}.")


def start_discovery(adapter_path: str = "/org/bluez/hci0") -> tuple[bool, str]:
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        bus.call_sync(
            "org.bluez",
            adapter_path,
            "org.bluez.Adapter1",
            "StartDiscovery",
            None,
            None,
            Gio.DBusCallFlags.NONE,
            4000,
            None,
        )
        return True, "Scanning for nearby Bluetooth devices..."
    except Exception as exc:
        msg = str(exc)
        if "InProgress" in msg:
            return True, "Bluetooth discovery already in progress."
        return False, clean_status_line(msg, "Failed to start Bluetooth scan.")


def stop_discovery(adapter_path: str = "/org/bluez/hci0") -> tuple[bool, str]:
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        bus.call_sync(
            "org.bluez",
            adapter_path,
            "org.bluez.Adapter1",
            "StopDiscovery",
            None,
            None,
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        return True, "Bluetooth scan finished."
    except Exception:
        return True, ""


def set_trusted(dev: BluetoothDevice, trusted: bool) -> tuple[bool, str]:
    ok, err = _set_dbus_prop(dev.path, "org.bluez.Device1", "Trusted", GLib.Variant("b", trusted))
    if ok:
        return True, f"{'Trusted' if trusted else 'Untrusted'} {dev.name}."
    cmd = "trust" if trusted else "untrust"
    rc, out, berr = run_cmd(["bluetoothctl", cmd, dev.mac], timeout=6.0)
    return rc == 0, clean_status_line(berr or out or err)


def set_blocked(dev: BluetoothDevice, blocked: bool) -> tuple[bool, str]:
    ok, err = _set_dbus_prop(dev.path, "org.bluez.Device1", "Blocked", GLib.Variant("b", blocked))
    if ok:
        return True, f"{'Blocked' if blocked else 'Unblocked'} {dev.name}."
    cmd = "block" if blocked else "unblock"
    rc, out, berr = run_cmd(["bluetoothctl", cmd, dev.mac], timeout=6.0)
    return rc == 0, clean_status_line(berr or out or err)


def connect_device(dev: BluetoothDevice) -> tuple[bool, str]:
    rc, out, err = run_cmd(["bluetoothctl", "connect", dev.mac], timeout=18.0)
    msg = clean_status_line(out + "\n" + err, f"Connected to {dev.name}." if rc == 0 else f"Failed to connect to {dev.name}.")
    return rc == 0, msg


def disconnect_device(dev: BluetoothDevice) -> tuple[bool, str]:
    rc, out, err = run_cmd(["bluetoothctl", "disconnect", dev.mac], timeout=10.0)
    msg = clean_status_line(out + "\n" + err, f"Disconnected {dev.name}.")
    return rc == 0, msg


def pair_device(dev: BluetoothDevice) -> tuple[bool, str]:
    rc, out, err = run_cmd(["bluetoothctl", "pair", dev.mac], timeout=22.0)
    if rc == 0:
        # Mark paired devices trusted by default unless user un-trusts later? Wait: let user choose, or return clean message!
        msg = clean_status_line(out + "\n" + err, f"Paired with {dev.name}.")
        return True, msg
    return False, clean_status_line(out + "\n" + err, f"Pairing with {dev.name} failed.")


def remove_device(dev: BluetoothDevice) -> tuple[bool, str]:
    rc, out, err = run_cmd(["bluetoothctl", "remove", dev.mac], timeout=8.0)
    msg = clean_status_line(out + "\n" + err, f"Removed {dev.name}.")
    return rc == 0, msg
