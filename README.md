# net-bt-panel

A Catppuccin-styled, square-edged GTK4 control panel for **Network**, **LAN Host Discovery**, **Wi-Fi Hotspot**, and **Bluetooth**, built for Niri and synced live with `theme-switch`.

## Features

- **Theme-Switch Sync (`theme.py`):** Reads `~/.local/state/theme-switch/palette.json` (with fallback to `~/.config/gtk-4.0/theme-colors.css`) and watches config directories via `Gio.FileMonitor` so theme changes apply live without restarting.
- **Strict 50/50 Invisible Adjustable Split + Revertable Vertical Mode:** Uses an adjustable `Gtk.Paned` centered 50/50 with an invisible `4px` divider (`background-color: transparent`) and top-right common Refresh button (`󰑐`, no close `✕` button; `Esc` / toggle keybind closes). The left pane shows status, local IPs, adapter/audio status, and LAN host discovery, while the right pane holds main controls (`Switch`, `Scan`, `Hotspot`) and wrapped non-truncating Wi-Fi / Bluetooth lists. Pass `--vertical` (or `NET_BT_LAYOUT=vertical`) for single-column mode.
- **Network Tab (`network.py`, `lan.py`):**
  - Displays all active local interfaces (`IPv4`, `IPv6`, default gateway) with one-click **Copy IP** and Ethernet `Connect`/`Disconnect`.
  - **LAN Hosts Discovery:** Unprivileged `nmap -sn -oX -` merged with `ip -j neigh show` showing IP, hostname, MAC, vendor, latency, `[THIS DEVICE]` / `[GATEWAY]`, and IP copy.
  - **Wi-Fi Hotspot (AP):** Create WPA2 `2.4 GHz` or `5 GHz` hotspots with gateway IP copy and QR code generation via `qrencode`.
  - **Expandable Wi-Fi Drawers:** Click any Wi-Fi row or `▸` for BSSID/channel/bitrate/IP/DNS details, **Auto-Connect** toggle, **Metered** cycle, **Show Password**, **Show QR** (scan-to-join Wi-Fi QR code via `qrencode`), **Edit Profile** (`nm-connection-editor`), and **Forget**.
- **Bluetooth & Audio Controls (`bluetooth.py`, `audio.py`):**
  - Reads BlueZ over System D-Bus, highlights MAC addresses (`IN RANGE` + RSSI dBm) for devices detected during scans, and hides `nm-connection-editor` automatically.
  - Inline `Connect`/`Disconnect`/`Pair`/`Remove` actions plus expandable **Trust/Untrust**, **Block/Unblock**, and **Copy MAC** options.
  - **Bluetooth Audio (`pactl` / PipeWire):** For connected audio devices, switch available card profiles/codecs (`HQ SBC-XQ`, `HQ SBC`, `AAC`, `LDAC`, `Headset`, `Off`), set/revert the **Default Output Sink** (automatically moving active playback streams), and control mute / `-10%` / `+10%` volume.
  - Strips ANSI/control sequences (`utils.py`) from CLI output so status logs stay clean.
- **SwayNC Notifications (`notify.py`, `notifyd.py`):**
  - Emits synchronous SwayNC notifications on connect/disconnect/pair/unpair/hotspot/audio switches. Includes `net-bt-notifyd.service` for background BlueZ & NetworkManager D-Bus notifications even when the UI is closed.

## Dependencies

Runtime:
- `python`, `python-gobject`, `gtk4`
- `networkmanager`, `bluez-utils`, `iproute2`, `nmap`, `qrencode`, `libnotify`, `libpulse`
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
net-bt-panel --debug            # Log DEBUG output to ~/.local/state/net-bt-panel/ and stderr
NET_BT_LAYOUT=vertical net-bt-panel
```

## Configuration & Logging

- **User config (`~/.config/net-bt-panel/config.toml`):** Created automatically on first run with commented defaults covering:
  - `[general]`: `layout`, `default_tab`, `notifications`, `hotspot_ssid`, `hotspot_band`.
  - `[keyboard]`: **`alt_hint_mode = "hold"`** or **`"toggle"`**, `hint_letters`, `enable_f5_refresh`, `enable_arrow_navigation`.
  - `[theme]`: `sync_theme_switch`, `font_family`, `font_size`, `transparency`, `border_radius`.
  - `[colors]`: Optional hex overrides (`primary`, `secondary`, `background`, `surface`, `foreground`, `muted`, `urgent`, `success`, `hint_bg`, `hint_fg`, `focus_ring`) taking priority over `theme-switch`.
  - `[logging]`: `enabled`, `level`, `file`, `max_bytes`, `backup_count`.
- **`theme-switch` target:** `theme-switch` writes `~/.config/net-bt-panel/theme.json` (`theme-switch --only net-bt-panel ...`), and `net-bt-panel` reloads changes to both `config.toml` and `theme.json` live via `Gio.FileMonitor`.
- **Logs:** Rotating logs are written to `~/.local/state/net-bt-panel/net-bt-panel.log` and `net-bt-notifyd.log`.

## Keyboard Controls

- **`Ctrl + Tab` / `Ctrl + Shift + Tab`**: Switch between Network and Bluetooth tabs.
- **`Tab` / `Shift + Tab` / Arrow Keys (`↑ ↓ ← →`)**: Move focus across controls and device rows (`Enter` / `Space` activates or expands row drawers).
- **Hold `Alt`**: Displays prefix-free home-row jump badges (`sadfjklewcmpgh`, styled after `foot` terminal URL hints) directly above all visible controls; pressing a control's letter triggers it immediately. Releasing `Alt` (or `Esc`) clears badges.
- **`F5`**: Refresh Network, Local IPs, Bluetooth devices, and PipeWire audio profiles.
- **`Esc`**: Collapse open drawers/panels, or close the window.

Re-running with the same active tab toggles/closes the panel cleanly.

## Configuration

Optional `~/.config/net-bt-panel/config.toml` (honours `$XDG_CONFIG_HOME`):

```toml
[theme]
border_width = 0           # 0 = borderless (default), 1+ = square window border
border_color = "#cba6f7"   # optional hex; default: palette primary
```

`NET_BT_BORDER_WIDTH=<n>` overrides `border_width`. Changes to the config apply live.
This controls only the GTK window border. A compositor border (e.g. niri `border` / `focus-ring`) is configured in the compositor.

## Repository Layout

```text
net-bt-panel/
├── PKGBUILD
├── pyproject.toml
├── LICENSE
├── README.md
├── data/
│   ├── net-bt-notifyd.service
│   └── org.laperex.netbtpanel.desktop
└── src/net_bt_panel/
    ├── __init__.py
    ├── app.py          # GTK4 window, 50/50 horizontal & vertical layouts, drawers, QR
    ├── audio.py        # PipeWire/PulseAudio Bluetooth profile, sink & volume control
    ├── bluetooth.py    # BlueZ D-Bus + bluetoothctl actions
    ├── config.py       # User TOML config (~/.config/net-bt-panel/config.toml)
    ├── hints.py        # Foot-style prefix-free Hold-Alt jump badges & viewport scan
    ├── lan.py          # Local interface IPs + nmap/ARP LAN discovery
    ├── log.py          # Rotating file & stderr logging (~/.local/state/net-bt-panel/)
    ├── network.py      # NetworkManager Wi-Fi, Hotspot, and qrencode QR generation
    ├── notify.py       # SwayNC notify-send helper with synchronous deduplication
    ├── notifyd.py      # Background BlueZ + NetworkManager D-Bus notification daemon
    ├── theme.py        # Live theme-switch loader & GTK4 CssProvider
    └── utils.py        # Subprocess runner, ANSI stripper, nmcli escaping
```

## License

MIT — see [LICENSE](LICENSE).
