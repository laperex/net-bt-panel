# net-bt-panel

A Catppuccin-styled, square-edged GTK4 control panel for **Network**, **LAN Host Discovery**, **Wi-Fi Hotspot**, and **Bluetooth**, built for Niri and synced live with `theme-switch`.

## Features

- **Theme-Switch Sync (`theme.py`):** Reads `~/.local/state/theme-switch/palette.json` (with fallback to `~/.config/gtk-4.0/theme-colors.css`) and watches config directories via `Gio.FileMonitor` so theme changes apply live without restarting.
- **Horizontal Two-Column Default + Revertable Vertical Mode:** Designed for Niri's `0.47 × 0.42` floating proportions (`1160×620` fallback). The left pane shows interface status, local IPs, adapter summary, and LAN host discovery, while the wider right pane holds main controls (`Switch`, `Scan`, `Hotspot`) and the full-height scrollable Wi-Fi / Bluetooth lists. Pass `--vertical` (or `NET_BT_LAYOUT=vertical`) to switch back to single-column vertical mode anytime.
- **Network Tab (`network.py`, `lan.py`):**
  - Displays all active local interfaces (`IPv4`, `IPv6`, default gateway) with one-click **Copy IP** and Ethernet `Connect`/`Disconnect`.
  - **LAN Hosts Discovery:** Unprivileged `nmap -sn -oX -` merged with `ip -j neigh show` showing IP, hostname, MAC, vendor, latency, `[THIS DEVICE]` / `[GATEWAY]`, and IP copy.
  - **Wi-Fi Hotspot (AP):** Create WPA2 `2.4 GHz` or `5 GHz` hotspots with gateway IP copy and QR code generation via `qrencode`.
  - **Expandable Wi-Fi Drawers:** Click any Wi-Fi row or `▸` for BSSID/channel/bitrate/IP/DNS details, **Auto-Connect** toggle, **Metered** cycle, **Show Password**, **Show QR** (scan-to-join Wi-Fi QR code via `qrencode`), **Edit Profile** (`nm-connection-editor`), and **Forget**.
- **Bluetooth Tab (`bluetooth.py`):**
  - Reads BlueZ over System D-Bus, highlights MAC addresses (`IN RANGE` + RSSI dBm) for devices detected during scans, and hides `nm-connection-editor` automatically.
  - Inline `Connect`/`Disconnect`/`Pair`/`Remove` actions plus expandable per-device **Trust/Untrust**, **Block/Unblock**, and **Copy MAC** options.
  - Strips ANSI/control sequences (`utils.py`) from CLI output so status logs stay clean.

## Dependencies

Runtime:
- `python`, `python-gobject`, `gtk4`
- `networkmanager`, `bluez-utils`, `iproute2`, `nmap`, `qrencode`
- Optional: `nm-connection-editor`

Build:
- `python-build`, `python-installer`, `python-setuptools`, `python-wheel`

## Installation (Arch Linux)

```bash
git clone <repo-url> ~/Programming/net-bt-panel
cd ~/Programming/net-bt-panel
makepkg -si
```

## Usage & CLI Flags

```bash
net-bt-panel                    # Open Network tab (horizontal two-column layout)
net-bt-panel --bluetooth        # Open Bluetooth tab
net-bt-panel --vertical         # Open in revertable single-column vertical layout (510x610)
NET_BT_LAYOUT=vertical net-bt-panel
```

Re-running with the same active tab toggles/closes the panel; pressing `Esc` collapses expanded drawers first and then closes the window.

## Repository Layout

```text
net-bt-panel/
├── PKGBUILD
├── pyproject.toml
├── LICENSE
├── README.md
├── data/
│   └── org.laperex.netbtpanel.desktop
└── src/net_bt_panel/
    ├── __init__.py
    ├── app.py          # GTK4 window, horizontal/vertical layouts, drawers, QR view
    ├── bluetooth.py    # BlueZ D-Bus + bluetoothctl actions
    ├── lan.py          # Local interface IPs + nmap/ARP LAN discovery
    ├── network.py      # NetworkManager Wi-Fi, Hotspot, and qrencode QR generation
    ├── theme.py        # Live theme-switch loader & GTK4 CssProvider
    └── utils.py        # Subprocess runner, ANSI stripper, nmcli escaping
```

## License

MIT — see [LICENSE](LICENSE).
