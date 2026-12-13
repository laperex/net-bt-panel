# net-bt-panel

A GTK4 floating Network, LAN Discovery, Wi-Fi Hotspot, and Bluetooth control panel designed for Niri + Catppuccin-Black + `theme-switch`.

## Features
- **Theme-Switch Synced:** Watches `~/.local/state/theme-switch/palette.json` (with fallback to `~/.config/gtk-4.0/theme-colors.css`) via `Gio.FileMonitor` so theme changes apply live.
- **Network Tab:**
  - Local device IPv4/IPv6 addresses, default gateway, copy-to-clipboard, and interface status.
  - LAN host discovery (`nmap -sn -oX -` merged with `ip -j neigh show`) with IP, hostname, MAC, vendor, and copy-IP action.
  - Collapsible Wi-Fi Hotspot creator (SSID, WPA2 password, 2.4/5 GHz band, active AP IP, and QR code via `qrencode`).
  - Expandable Wi-Fi network drawers with security/band/bitrate/BSSID details, Connect/Disconnect, Auto-Connect toggle, Metered toggle, Show Saved Password, Forget, and Edit in `nm-connection-editor`.
- **Bluetooth Tab:**
  - Highlighted MAC badges + live RSSI (dBm) for devices seen/in-range during discovery.
  - Expandable device drawers with Pair/Unpair, Connect/Disconnect, Trust/Untrust, Block/Unblock, and battery percentage.
  - ANSI-clean log/status line (`bluetoothctl` color escape sequences stripped).

## Packaging & Install

```bash
cd ~/Programming/net-bt-panel
makepkg -si
```
