"""GTK4 floating UI for Network, LAN Discovery, Hotspot, and Bluetooth."""

from __future__ import annotations

import os
import socket
import sys
import threading
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from . import audio, bluetooth, config, hints, lan, log, network, notify
from .theme import ThemeWatcher, load_palette

_LOG = log.get_logger("net_bt_panel.app")

APP_ID = "org.laperex.netbtpanel"


def _clear_children(container: Gtk.Widget) -> None:
    child = container.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        container.remove(child)
        child = nxt


def _make_row_focusable(widget: Gtk.Widget, on_activate: Callable[[], None]) -> None:
    """Make a clickable row container keyboard-focusable and hint-activatable."""
    widget.set_focusable(True)
    widget.add_css_class("row-click-area")
    setattr(widget, "_hint_target", True)
    setattr(widget, "_hint_activate", on_activate)
    ctrl = Gtk.EventControllerKey()

    def _on_row_key(
        _c: Gtk.EventControllerKey,
        keyval: int,
        _kc: int,
        _st: Gdk.ModifierType,
    ) -> bool:
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            on_activate()
            return True
        return False

    ctrl.connect("key-pressed", _on_row_key)
    widget.add_controller(ctrl)


def _in_popover(widget: Gtk.Widget | None) -> bool:
    cur = widget
    while cur is not None:
        if isinstance(cur, Gtk.Popover):
            return True
        cur = cur.get_parent()
    return False


def _wifi_icon(signal: int, connected: bool) -> str:
    if connected or signal >= 75:
        return "󰤨"
    if signal >= 50:
        return "󰤥"
    if signal >= 25:
        return "󰤢"
    return "󰤟"


def _bt_icon(icon_name: str) -> str:
    low = icon_name.lower()
    if "head" in low or "audio" in low:
        return "󰋋"
    if "phone" in low:
        return "󰏲"
    if "mouse" in low:
        return "󰍽"
    if "keyboard" in low:
        return "󰌌"
    if "gaming" in low or "joystick" in low:
        return "󰊗"
    return "󰂯"


def _copy_text(text: str, on_done: Callable[[str], None]) -> None:
    display = Gdk.Display.get_default()
    if display is not None:
        display.get_clipboard().set(text)
        on_done(f"Copied: {text}")


def _make_equal_paned(left: Gtk.Widget, right: Gtk.Widget) -> Gtk.Paned:
    """Create a draggable horizontal Gtk.Paned auto-centered 50/50 on realize."""
    paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
    paned.set_margin_top(10)
    paned.set_margin_bottom(8)
    paned.set_margin_start(10)
    paned.set_margin_end(10)
    paned.set_wide_handle(False)
    paned.set_resize_start_child(True)
    paned.set_shrink_start_child(True)
    paned.set_resize_end_child(True)
    paned.set_shrink_end_child(True)
    paned.set_start_child(left)
    paned.set_end_child(right)

    state = {"centered": False}

    def _center_once(_w: Gtk.Widget, _pspec: object = None) -> None:
        if state["centered"]:
            return
        max_pos = paned.get_property("max-position")
        if max_pos and max_pos > 120:
            paned.set_position(max_pos // 2)
            state["centered"] = True

    paned.connect("notify::max-position", _center_once)
    return paned


class NetBtWindow(Gtk.ApplicationWindow):
    def __init__(
        self,
        app: Gtk.Application,
        initial_tab: str | None = None,
        layout: str | None = None,
        cfg: config.AppConfig | None = None,
        cli_log_level: str | None = None,
        cli_debug: bool = False,
    ) -> None:
        super().__init__(application=app, title="Network & Bluetooth")
        self.cfg = cfg or config.load_config(ensure_exists=True)
        self._cli_log_level = cli_log_level
        self._cli_debug = cli_debug

        chosen_layout = layout or self.cfg.general.layout
        self.layout = chosen_layout if chosen_layout in ("horizontal", "vertical") else "horizontal"
        if self.layout == "horizontal":
            self.set_default_size(1160, 620)
        else:
            self.set_default_size(510, 610)
        self.set_resizable(True)
        self.add_css_class("netbt-window")

        self.theme_watcher = ThemeWatcher(on_change=self._on_config_reloaded)
        self.active_tab = (
            initial_tab
            if initial_tab in ("wifi", "bluetooth")
            else self.cfg.general.default_tab
        )

        # Network & LAN state
        self._net_status = network.NetworkStatus()
        self._local_ifaces: list[lan.LocalInterface] = []
        self._wifi_list: list[network.WifiNetwork] = []
        self._wifi_details_cache: dict[str, network.WifiProfileDetails] = {}
        self._expanded_ssid: str | None = None
        self._focus_pw_ssid: str | None = None
        self._revealed_psk_ssids: set[str] = set()
        self._revealed_qr_ssids: set[str] = set()
        self._wifi_qr_cache: dict[str, Path] = {}
        self._wifi_switch_sig = 0

        self._lan_hosts: list[lan.LanHost] = []
        self._lan_expanded = False
        self._lan_scanning = False

        self._hotspot_expanded = False
        self._hotspot_band = self.cfg.general.hotspot_band
        self._hotspot_qr_path: Path | None = None

        # Bluetooth state
        self._bt_adapter = bluetooth.BluetoothAdapterState()
        self._bt_devices: list[bluetooth.BluetoothDevice] = []
        self._bt_audio_cache: dict[str, audio.BluetoothAudioState | None] = {}
        self._bt_seen_rssi: dict[str, int | None] = {}
        self._expanded_bt_mac: str | None = None
        self._bt_switch_sig = 0
        self._bt_scan_timer_id = 0
        self._bt_we_started_scan = False

        # Alt hint overlay state ("hold" or "toggle")
        self._alt_held = False
        self._hint_close_on_release = True
        self._hints_active = False
        self._hint_prefix = ""
        self._hint_map: dict[str, Gtk.Widget] = {}
        self._hint_badges: list[tuple[str, Gtk.Widget]] = []

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        key_ctrl.connect("key-released", self._on_key_released)
        self.add_controller(key_ctrl)
        self.connect("notify::is-active", self._on_window_active_changed)

        self._build_ui()
        self.switch_tab(self.active_tab)
        self.connect("close-request", self._on_close_request)

    def _build_ui(self) -> None:
        self.root_overlay = Gtk.Overlay()
        self.set_child(self.root_overlay)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.root_overlay.set_child(root)

        self.hint_layer = Gtk.Fixed()
        self.hint_layer.set_can_target(False)
        self.hint_layer.set_can_focus(False)
        self.hint_layer.set_visible(False)
        self.root_overlay.add_overlay(self.hint_layer)

        # Header matching original UI
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("panel-header")
        root.append(header)
        self.header_box = header

        self.wifi_tab_btn = Gtk.Button(label="󰤨  Network")
        self.wifi_tab_btn.add_css_class("tab-btn")
        self.wifi_tab_btn.connect("clicked", lambda _b: self.switch_tab("wifi"))
        header.append(self.wifi_tab_btn)

        self.bt_tab_btn = Gtk.Button(label="󰂯  Bluetooth")
        self.bt_tab_btn.add_css_class("tab-btn")
        self.bt_tab_btn.connect("clicked", lambda _b: self.switch_tab("bluetooth"))
        header.append(self.bt_tab_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)

        self.adv_btn = Gtk.Button(label="󰒓")
        self.adv_btn.set_tooltip_text("Open nm-connection-editor")
        self.adv_btn.add_css_class("action-btn")
        self.adv_btn.connect("clicked", self._on_open_nm_editor)
        header.append(self.adv_btn)

        self.refresh_btn = Gtk.Button(label="󰑐")
        self.refresh_btn.set_tooltip_text("Refresh everything (F5)")
        self.refresh_btn.add_css_class("action-btn")
        self.refresh_btn.connect("clicked", lambda _b: self.refresh_all())
        header.append(self.refresh_btn)

        # Content Stack
        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        root.append(self.stack)

        self.stack.add_named(self._build_wifi_page(), "wifi")
        self.stack.add_named(self._build_bt_page(), "bluetooth")

        # Bottom status bar
        self.status_label = Gtk.Label(label="Ready")
        self.status_label.set_xalign(0.0)
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.status_label.add_css_class("status-bar")
        root.append(self.status_label)

    # ---------- Network Page ----------

    def _build_wifi_page(self) -> Gtk.Widget:
        # Card 1: Network Status & Local IPs + LAN Hosts Discovery trigger (left side in horizontal)
        net_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        net_card.add_css_class("section-card")

        top_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        net_card.append(top_hdr)

        net_title = Gtk.Label(label="󰈀  Status & Local IPs", xalign=0.0)
        net_title.add_css_class("section-title")
        net_title.set_hexpand(True)
        top_hdr.append(net_title)

        self.lan_toggle_btn = Gtk.Button(label="󰍉 LAN Hosts")
        self.lan_toggle_btn.add_css_class("action-btn")
        self.lan_toggle_btn.connect("clicked", self._on_toggle_lan_panel)
        top_hdr.append(self.lan_toggle_btn)

        self.eth_ip_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        net_card.append(self.eth_ip_box)

        # Collapsible LAN discovery card (hidden until toggled)
        self.lan_card_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.lan_card_wrap.set_visible(False)

        # Card 2: Wi-Fi Control Bar (with Hotspot button on the right side)
        wifi_ctrl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        wifi_ctrl.add_css_class("section-card")

        w_title = Gtk.Label(label="󰤨  Wi-Fi", xalign=0.0)
        w_title.add_css_class("section-title")
        w_title.set_hexpand(True)
        wifi_ctrl.append(w_title)

        self.hs_toggle_btn = Gtk.Button(label="󱜠 Hotspot")
        self.hs_toggle_btn.add_css_class("action-btn")
        self.hs_toggle_btn.connect("clicked", self._on_toggle_hotspot_panel)
        wifi_ctrl.append(self.hs_toggle_btn)

        self.wifi_scan_btn = Gtk.Button(label="󰑓 Scan")
        self.wifi_scan_btn.add_css_class("action-btn")
        self.wifi_scan_btn.connect("clicked", lambda _b: self.refresh_network(rescan=True))
        wifi_ctrl.append(self.wifi_scan_btn)

        self.wifi_switch = Gtk.Switch()
        self.wifi_switch.set_valign(Gtk.Align.CENTER)
        self._wifi_switch_sig = self.wifi_switch.connect("state-set", self._on_wifi_switch)
        wifi_ctrl.append(self.wifi_switch)

        # Collapsible Hotspot card (right side when toggled or active)
        self.hs_card_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.hs_card_wrap.set_visible(False)

        # Scrollable Wi-Fi ListBox
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.wifi_list_box = Gtk.ListBox()
        self.wifi_list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.wifi_list_box.add_css_class("item-list")
        scroll.set_child(self.wifi_list_box)

        if self.layout == "horizontal":
            left_scroll = Gtk.ScrolledWindow()
            left_scroll.set_propagate_natural_width(False)
            left_scroll.set_hexpand(True)
            left_scroll.set_vexpand(True)
            left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

            left_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            left_col.append(net_card)
            left_col.append(self.lan_card_wrap)
            left_scroll.set_child(left_col)

            right_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            right_col.set_hexpand(True)
            right_col.set_vexpand(True)
            right_col.append(wifi_ctrl)
            right_col.append(self.hs_card_wrap)
            right_col.append(scroll)
            return _make_equal_paned(left_scroll, right_col)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(10)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.append(net_card)
        box.append(self.lan_card_wrap)
        box.append(wifi_ctrl)
        box.append(self.hs_card_wrap)
        box.append(scroll)
        return box

    # ---------- Bluetooth Page ----------

    def _build_bt_page(self) -> Gtk.Widget:
        ctrl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ctrl.add_css_class("section-card")

        bt_title = Gtk.Label(label="󰂯  Bluetooth", xalign=0.0)
        bt_title.add_css_class("section-title")
        bt_title.set_hexpand(True)
        ctrl.append(bt_title)

        self.bt_scan_btn = Gtk.Button(label="󰂰 Scan")
        self.bt_scan_btn.add_css_class("action-btn")
        self.bt_scan_btn.connect("clicked", self._on_bt_scan_toggle)
        ctrl.append(self.bt_scan_btn)

        self.bt_switch = Gtk.Switch()
        self.bt_switch.set_valign(Gtk.Align.CENTER)
        self._bt_switch_sig = self.bt_switch.connect("state-set", self._on_bt_power_switch)
        ctrl.append(self.bt_switch)

        self.bt_summary_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.bt_list_box = Gtk.ListBox()
        self.bt_list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.bt_list_box.add_css_class("item-list")
        scroll.set_child(self.bt_list_box)

        if self.layout == "horizontal":
            left_scroll = Gtk.ScrolledWindow()
            left_scroll.set_propagate_natural_width(False)
            left_scroll.set_hexpand(True)
            left_scroll.set_vexpand(True)
            left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            left_scroll.set_child(self.bt_summary_box)

            right_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            right_col.set_hexpand(True)
            right_col.set_vexpand(True)
            right_col.append(ctrl)
            right_col.append(scroll)
            return _make_equal_paned(left_scroll, right_col)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(10)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.append(ctrl)
        box.append(scroll)
        return box

    # ---------- Shared Helpers ----------

    def _on_config_reloaded(self) -> None:
        self.cfg = config.load_config(ensure_exists=False)
        log.configure_logging(
            self.cfg.logging,
            component="net-bt-panel",
            cli_level=self._cli_log_level,
            to_stderr=self._cli_debug,
        )
        if not self._net_status.hotspot_active:
            self._hotspot_band = self.cfg.general.hotspot_band
        if self._hints_active:
            self._hide_hints()
        self._render_bt_devices()

    def _send_notify(
        self,
        title: str,
        body: str,
        icon: str = "network-wireless",
        urgency: str = "normal",
        sync_key: str | None = None,
    ) -> None:
        if self.cfg.general.notifications:
            notify.notify_event(title, body, icon=icon, urgency=urgency, sync_key=sync_key)

    def _on_window_active_changed(self, _win: Gtk.Window, _pspec: object = None) -> None:
        if not self.is_active():
            self._alt_held = False
            self._hint_close_on_release = True
            self._hide_hints()

    def _show_hints(self) -> None:
        self._hide_hints()
        visible_page = self.stack.get_visible_child()
        targets = hints.collect_visible_targets(
            self.root_overlay,
            [self.header_box, visible_page],
        )
        if not targets:
            return
        codes = hints.prefix_free_codes(len(targets), alphabet=self.cfg.keyboard.hint_letters)
        for (widget, x, y), code in zip(targets, codes):
            badge = Gtk.Label(label=code.upper())
            badge.add_css_class("hint-badge")
            badge.set_can_target(False)
            badge.set_can_focus(False)
            self.hint_layer.put(badge, max(2.0, x), max(2.0, y - 9.0))
            self._hint_map[code] = widget
            self._hint_badges.append((code, badge))
        self._hints_active = True
        self.hint_layer.set_visible(True)

    def _hide_hints(self) -> None:
        self._hints_active = False
        self._hint_prefix = ""
        self._hint_map.clear()
        self._hint_badges.clear()
        _clear_children(self.hint_layer)
        self.hint_layer.set_visible(False)

    def _update_hint_badge_styles(self) -> None:
        pref = self._hint_prefix
        for code, badge in self._hint_badges:
            badge.remove_css_class("dim")
            badge.remove_css_class("matched")
            if pref and not code.startswith(pref):
                badge.add_css_class("dim")
            elif pref and code.startswith(pref):
                badge.add_css_class("matched")

    def _finish_hint_activation(self) -> None:
        if self.cfg.keyboard.alt_hint_mode == "hold" and self._alt_held:
            GLib.timeout_add(75, lambda: (self._show_hints() if self._alt_held else None, False)[1])
        else:
            self._hide_hints()

    def _activate_hint_target(self, widget: Gtk.Widget) -> None:
        custom_cb = getattr(widget, "_hint_activate", None)
        if callable(custom_cb):
            widget.grab_focus()
            custom_cb()
            self._finish_hint_activation()
            return

        if isinstance(widget, Gtk.Entry):
            self._hide_hints()
            widget.grab_focus()
            return

        if isinstance(widget, Gtk.DropDown):
            self._hide_hints()
            widget.grab_focus()
            widget.activate()
            return

        if isinstance(widget, Gtk.Switch):
            widget.grab_focus()
            widget.set_active(not widget.get_active())
        elif isinstance(widget, Gtk.Button):
            widget.grab_focus()
            widget.emit("clicked")

        self._finish_hint_activation()

    def _on_key_released(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: Gdk.ModifierType,
    ) -> None:
        if keyval in (Gdk.KEY_Alt_L, Gdk.KEY_Alt_R):
            self._alt_held = False
            if self.cfg.keyboard.alt_hint_mode == "hold" or self._hint_close_on_release:
                self._hide_hints()
            self._hint_close_on_release = False

    def _on_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        ctrl_mod = bool(state & Gdk.ModifierType.CONTROL_MASK)
        alt_mod = bool(state & Gdk.ModifierType.ALT_MASK)
        super_mod = bool(state & Gdk.ModifierType.SUPER_MASK)

        # Ctrl+Tab / Ctrl+Shift+Tab switches between Network & Bluetooth tabs.
        if ctrl_mod and keyval in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
            self._hide_hints()
            nxt = "bluetooth" if self.active_tab == "wifi" else "wifi"
            self.switch_tab(nxt)
            (self.bt_tab_btn if nxt == "bluetooth" else self.wifi_tab_btn).grab_focus()
            return True

        if keyval == Gdk.KEY_F5 and self.cfg.keyboard.enable_f5_refresh:
            self._hide_hints()
            self.refresh_all()
            return True

        # Alt hint overlay ("hold" vs "toggle")
        if keyval in (Gdk.KEY_Alt_L, Gdk.KEY_Alt_R):
            if not (ctrl_mod or super_mod):
                if self._alt_held:
                    return True
                self._alt_held = True
                if self.cfg.keyboard.alt_hint_mode == "toggle":
                    if self._hints_active:
                        self._hint_close_on_release = True
                    else:
                        self._hint_close_on_release = False
                        self._show_hints()
                else:
                    self._hint_close_on_release = True
                    if not self._hints_active:
                        self._show_hints()
                return True
            return False

        if self._hints_active:
            if keyval == Gdk.KEY_Escape:
                self._hide_hints()
                return True
            if keyval == Gdk.KEY_BackSpace:
                self._hint_prefix = self._hint_prefix[:-1]
                self._update_hint_badge_styles()
                return True
            uc = Gdk.keyval_to_unicode(keyval)
            if uc > 0:
                ch = chr(uc).lower()
                if ch.isalpha():
                    cand = self._hint_prefix + ch
                    if cand in self._hint_map:
                        target = self._hint_map[cand]
                        self._hint_prefix = ""
                        self._activate_hint_target(target)
                    elif any(code.startswith(cand) for code in self._hint_map):
                        self._hint_prefix = cand
                        self._update_hint_badge_styles()
                    else:
                        self._hint_prefix = ""
                        self._update_hint_badge_styles()
                    return True

        if keyval == Gdk.KEY_Escape:
            if self._expanded_ssid or self._expanded_bt_mac or self._lan_expanded or self._hotspot_expanded:
                self._expanded_ssid = None
                self._expanded_bt_mac = None
                self._lan_expanded = False
                if not self._net_status.hotspot_active:
                    self._hotspot_expanded = False
                self._render_lan_panel()
                self._render_hotspot_panel()
                self._render_wifi_list()
                self._render_bt_devices()
                return True
            self.get_application().quit()
            return True

        # Spatial arrow-key focus movement outside text entries and dropdown popovers.
        arrow_dirs = {
            Gdk.KEY_Up: Gtk.DirectionType.UP,
            Gdk.KEY_Down: Gtk.DirectionType.DOWN,
            Gdk.KEY_Left: Gtk.DirectionType.LEFT,
            Gdk.KEY_Right: Gtk.DirectionType.RIGHT,
        }
        if (
            self.cfg.keyboard.enable_arrow_navigation
            and keyval in arrow_dirs
            and not (ctrl_mod or alt_mod or super_mod)
        ):
            focus_w = self.get_focus()
            if not (isinstance(focus_w, Gtk.Entry) or _in_popover(focus_w)):
                if self.child_focus(arrow_dirs[keyval]):
                    return True
        return False

    def _on_close_request(self, _win: Gtk.Window) -> bool:
        self._stop_bt_scan_timer()
        if self._bt_we_started_scan and self._bt_adapter.discovering:
            threading.Thread(
                target=bluetooth.stop_discovery,
                args=(self._bt_adapter.path,),
                daemon=True,
            ).start()
        return False

    def set_status(self, message: str) -> None:
        self.status_label.set_text(message or "Ready")

    def _run_bg(
        self,
        work: Callable[[], object],
        on_done: Callable[[object], None],
        status_msg: str | None = None,
    ) -> None:
        if status_msg:
            self.set_status(status_msg)

        def _worker() -> None:
            result = work()
            GLib.idle_add(lambda: (on_done(result), False)[1])

        threading.Thread(target=_worker, daemon=True).start()

    def switch_tab(self, tab: str) -> None:
        self.active_tab = tab if tab in ("wifi", "bluetooth") else "wifi"
        self.stack.set_visible_child_name(self.active_tab)
        self.wifi_tab_btn.remove_css_class("active-tab")
        self.bt_tab_btn.remove_css_class("active-tab")
        if self.active_tab == "wifi":
            self.wifi_tab_btn.add_css_class("active-tab")
            self.adv_btn.set_visible(True)
            self.refresh_network(rescan=False)
        else:
            self.bt_tab_btn.add_css_class("active-tab")
            self.adv_btn.set_visible(False)
            self.refresh_bluetooth()

    def _on_open_nm_editor(self, _btn: Gtk.Button) -> None:
        ok, msg = network.open_connection_editor()
        self.set_status(msg if ok else f"Error: {msg}")

    def refresh_all(self) -> None:
        """Refresh Network, Local IPs, Bluetooth devices, PipeWire audio, and open LAN view."""
        self._wifi_details_cache.clear()
        self._bt_audio_cache.clear()
        self.set_status("Refreshing Network, Bluetooth & Audio...")
        self.refresh_network(rescan=False)
        self.refresh_bluetooth()
        if self._lan_expanded and not self._lan_scanning:
            self._on_scan_lan()

    # =========================================================================
    # NETWORK TAB RENDERING & ACTIONS
    # =========================================================================

    def refresh_network(self, rescan: bool = False) -> None:
        def _work():
            st = network.get_network_status()
            ifaces = lan.get_local_interfaces()
            wifis = network.list_wifi_networks(rescan=rescan) if st.wifi_enabled else []
            return st, ifaces, wifis

        def _done(res) -> None:
            st, ifaces, wifis = res
            self._net_status = st
            self._local_ifaces = ifaces
            self._wifi_list = wifis
            if st.hotspot_active:
                self._hotspot_expanded = True
            self._render_eth_and_ips()
            self._render_lan_panel()
            self._render_hotspot_panel()
            self._render_wifi_list()

        self._run_bg(
            _work,
            _done,
            "Scanning Wi-Fi..." if rescan else "Refreshing network...",
        )

    def _render_eth_and_ips(self) -> None:
        st = self._net_status
        self.wifi_scan_btn.set_sensitive(st.wifi_enabled)
        self.wifi_switch.handler_block(self._wifi_switch_sig)
        self.wifi_switch.set_active(st.wifi_enabled)
        self.wifi_switch.set_state(st.wifi_enabled)
        self.wifi_switch.handler_unblock(self._wifi_switch_sig)

        if st.hotspot_active:
            self.hs_toggle_btn.set_label("󱜠 Hotspot: ON")
            self.hs_toggle_btn.add_css_class("active-toggle")
        else:
            self.hs_toggle_btn.set_label("󱜠 Hotspot")
            if self._hotspot_expanded:
                self.hs_toggle_btn.add_css_class("active-toggle")
            else:
                self.hs_toggle_btn.remove_css_class("active-toggle")

        if self._lan_expanded:
            self.lan_toggle_btn.add_css_class("active-toggle")
        else:
            self.lan_toggle_btn.remove_css_class("active-toggle")

        _clear_children(self.eth_ip_box)

        wifi_state_txt = (
            f"AP Hotspot active: {st.hotspot_ssid}"
            if st.hotspot_active
            else (
                f"Wi-Fi Connected: {st.active_wifi_ssid}"
                if st.active_wifi_ssid
                else ("Wi-Fi Disconnected" if st.wifi_enabled else "Wi-Fi Radio Off")
            )
        )
        wifi_st_lbl = Gtk.Label(label=wifi_state_txt, xalign=0.0)
        wifi_st_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        wifi_st_lbl.add_css_class(
            "ok-label" if (st.active_wifi_ssid or st.hotspot_active) else "dim-label"
        )
        self.eth_ip_box.append(wifi_st_lbl)

        if st.ethernet_device:
            eth_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.eth_ip_box.append(eth_row)
            eth_lbl = Gtk.Label(
                label=f"Ethernet {st.ethernet_device} ({st.ethernet_state})",
                xalign=0.0,
            )
            eth_lbl.set_hexpand(True)
            eth_lbl.add_css_class("ok-label" if st.ethernet_state == "connected" else "dim-label")
            eth_row.append(eth_lbl)

            if st.ethernet_state == "connected":
                btn = Gtk.Button(label="Disconnect")
                btn.add_css_class("danger-btn")
                btn.connect(
                    "clicked",
                    lambda _b, d=st.ethernet_device: self._run_net_action(
                        lambda: network.disconnect_device(d), "Disconnecting Ethernet..."
                    ),
                )
                eth_row.append(btn)
            elif st.ethernet_state == "disconnected":
                btn = Gtk.Button(label="Connect")
                btn.add_css_class("action-btn")
                btn.connect(
                    "clicked",
                    lambda _b, d=st.ethernet_device: self._run_net_action(
                        lambda: network.connect_ethernet(d), "Connecting Ethernet..."
                    ),
                )
                eth_row.append(btn)

        if not self._local_ifaces:
            lbl = Gtk.Label(label="No active local IP address", xalign=0.0)
            lbl.add_css_class("dim-label")
            self.eth_ip_box.append(lbl)
        else:
            for iface in self._local_ifaces:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                self.eth_ip_box.append(row)
                ip_part = ", ".join(iface.ipv4_cidrs) if iface.ipv4_cidrs else (
                    iface.ipv6_addrs[0] if iface.ipv6_addrs else "no IP"
                )
                gw_part = f" · GW {iface.gateway}" if iface.gateway else ""
                lbl = Gtk.Label(label=f"{iface.ifname} · {ip_part}{gw_part}", xalign=0.0)
                lbl.set_hexpand(True)
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                lbl.add_css_class("ok-label" if iface.ipv4_cidrs else "dim-label")
                row.append(lbl)

                copy_val = iface.primary_ipv4 or (
                    iface.ipv6_addrs[0].split("/", 1)[0] if iface.ipv6_addrs else ""
                )
                if copy_val:
                    cp = Gtk.Button(label="Copy IP")
                    cp.add_css_class("action-btn")
                    cp.connect("clicked", lambda _b, v=copy_val: _copy_text(v, self.set_status))
                    row.append(cp)

    def _on_wifi_switch(self, _sw: Gtk.Switch, state: bool) -> bool:
        self._run_net_action(
            lambda: network.set_wifi_enabled(state),
            f"Turning Wi-Fi {'on' if state else 'off'}...",
        )
        return False

    # --- Collapsible LAN Discovery Panel ---

    def _on_toggle_lan_panel(self, _btn: Gtk.Button) -> None:
        self._lan_expanded = not self._lan_expanded
        self._render_eth_and_ips()
        self._render_lan_panel()
        if self._lan_expanded and not self._lan_hosts and not self._lan_scanning:
            self._on_scan_lan()

    def _on_scan_lan(self) -> None:
        self._lan_scanning = True
        self._lan_expanded = True
        self._render_lan_panel()

        def _work():
            return lan.scan_lan_hosts()

        def _done(res) -> None:
            hosts, cidrs, err = res
            self._lan_scanning = False
            self._lan_hosts = hosts
            self._render_lan_panel()
            if err and not hosts:
                self.set_status(f"LAN scan error: {err}")
            else:
                self.set_status(f"LAN scan: {len(hosts)} host(s) on {', '.join(cidrs)}")

        self._run_bg(_work, _done, "Scanning LAN hosts with nmap...")

    def _render_lan_panel(self) -> None:
        self.lan_card_wrap.set_visible(self._lan_expanded)
        _clear_children(self.lan_card_wrap)
        if not self._lan_expanded:
            return

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("section-card")
        self.lan_card_wrap.append(card)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        card.append(hdr)

        subnets = ", ".join(s for _, s in lan.get_scannable_subnets(self._local_ifaces)) or "none"
        title = Gtk.Label(
            label=f"󰍉  LAN Hosts ({subnets})",
            xalign=0.0,
        )
        title.add_css_class("section-title")
        title.set_hexpand(True)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        hdr.append(title)

        scan_btn = Gtk.Button(label="Scanning..." if self._lan_scanning else "󰑓 Scan LAN")
        scan_btn.add_css_class("action-btn")
        scan_btn.set_sensitive(not self._lan_scanning)
        scan_btn.connect("clicked", lambda _b: self._on_scan_lan())
        hdr.append(scan_btn)

        hide_btn = Gtk.Button(label="✕")
        hide_btn.add_css_class("danger-btn")
        hide_btn.connect("clicked", self._on_toggle_lan_panel)
        hdr.append(hide_btn)

        if not self._lan_hosts:
            lbl = Gtk.Label(
                label="Scanning local subnet..." if self._lan_scanning else "No LAN hosts scanned yet",
                xalign=0.0,
            )
            lbl.add_css_class("dim-label")
            card.append(lbl)
            return

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc.set_max_content_height(180)
        sc.set_propagate_natural_height(True)
        card.append(sc)

        lb = Gtk.ListBox()
        lb.set_selection_mode(Gtk.SelectionMode.NONE)
        lb.add_css_class("item-list")
        sc.set_child(lb)

        for host in self._lan_hosts:
            row_w = Gtk.ListBoxRow()
            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row_w.set_child(hbox)

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            vbox.set_hexpand(True)
            role = " [THIS DEVICE]" if host.is_self else (" [GATEWAY]" if host.is_gateway else "")
            hn = f" · {host.hostname}" if host.hostname else ""
            top = Gtk.Label(label=f"{host.ip}{hn}{role}", xalign=0.0)
            top.set_ellipsize(Pango.EllipsizeMode.END)
            if host.is_self or host.is_gateway:
                top.add_css_class("ok-label" if host.is_self else "accent-label")
            vbox.append(top)

            parts = [p for p in (host.mac, host.vendor, f"{host.latency_ms}ms" if host.latency_ms is not None else "", host.iface) if p]
            sub = Gtk.Label(label=" · ".join(parts) or host.state, xalign=0.0)
            sub.add_css_class("dim-label")
            sub.set_ellipsize(Pango.EllipsizeMode.END)
            vbox.append(sub)
            hbox.append(vbox)

            cp = Gtk.Button(label="Copy")
            cp.add_css_class("action-btn")
            cp.set_valign(Gtk.Align.CENTER)
            cp.connect("clicked", lambda _b, ip=host.ip: _copy_text(ip, self.set_status))
            hbox.append(cp)

            lb.append(row_w)

    # --- Collapsible Hotspot Panel ---

    def _on_toggle_hotspot_panel(self, _btn: Gtk.Button) -> None:
        self._hotspot_expanded = not self._hotspot_expanded
        self._render_eth_and_ips()
        self._render_hotspot_panel()

    def _render_hotspot_panel(self) -> None:
        show = self._hotspot_expanded or self._net_status.hotspot_active
        self.hs_card_wrap.set_visible(show)
        _clear_children(self.hs_card_wrap)
        if not show:
            return

        st = self._net_status
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("section-card")
        self.hs_card_wrap.append(card)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        card.append(hdr)

        title = Gtk.Label(
            label=f"󱜠  Hotspot ({'Active' if st.hotspot_active else 'Off'})",
            xalign=0.0,
        )
        title.add_css_class("section-title")
        title.set_hexpand(True)
        hdr.append(title)

        if not st.hotspot_active:
            hide = Gtk.Button(label="✕")
            hide.add_css_class("danger-btn")
            hide.connect("clicked", self._on_toggle_hotspot_panel)
            hdr.append(hide)

        if st.hotspot_active:
            info = Gtk.Label(
                label=f"SSID: {st.hotspot_ssid}  ·  IP: {st.hotspot_ip or 'pending'}  ·  Key: {st.hotspot_password or '(hidden)'}",
                xalign=0.0,
            )
            info.add_css_class("ok-label")
            info.set_wrap(True)
            card.append(info)

            if self._hotspot_qr_path is None and st.hotspot_ssid and st.hotspot_password:
                self._hotspot_qr_path = network.generate_hotspot_qr_png(
                    st.hotspot_ssid, st.hotspot_password
                )

            if self._hotspot_qr_path and self._hotspot_qr_path.is_file():
                qr_wrap = Gtk.Box()
                qr_wrap.add_css_class("qr-frame")
                qr_wrap.set_halign(Gtk.Align.START)
                pic = Gtk.Picture.new_for_filename(str(self._hotspot_qr_path))
                pic.set_size_request(130, 130)
                pic.set_can_shrink(False)
                qr_wrap.append(pic)
                card.append(qr_wrap)

            btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            card.append(btns)
            if st.hotspot_password:
                cp_pw = Gtk.Button(label="Copy Key")
                cp_pw.add_css_class("action-btn")
                cp_pw.connect("clicked", lambda _b, p=st.hotspot_password: _copy_text(p, self.set_status))
                btns.append(cp_pw)
            if st.hotspot_ip:
                cp_ip = Gtk.Button(label="Copy IP")
                cp_ip.add_css_class("action-btn")
                cp_ip.connect("clicked", lambda _b, ip=st.hotspot_ip.split("/", 1)[0]: _copy_text(ip, self.set_status))
                btns.append(cp_ip)
            stop_btn = Gtk.Button(label="Stop Hotspot")
            stop_btn.add_css_class("danger-btn")
            stop_btn.connect(
                "clicked",
                lambda _b, ref=st.hotspot_uuid or st.hotspot_conn_name: self._on_stop_hotspot(ref),
            )
            btns.append(stop_btn)
            return

        note = Gtk.Label(
            label="Starting AP mode disconnects client Wi-Fi on single-radio cards.",
            xalign=0.0,
        )
        note.add_css_class("dim-label")
        note.set_wrap(True)
        card.append(note)

        ssid_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        card.append(ssid_row)
        ssid_lbl = Gtk.Label(label="SSID:", xalign=0.0)
        ssid_lbl.set_size_request(70, -1)
        ssid_entry = Gtk.Entry()
        ssid_entry.set_hexpand(True)
        ssid_entry.set_text(self.cfg.general.hotspot_ssid or f"{socket.gethostname()}-Hotspot")
        ssid_row.append(ssid_lbl)
        ssid_row.append(ssid_entry)

        pw_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        card.append(pw_row)
        pw_lbl = Gtk.Label(label="Key:", xalign=0.0)
        pw_lbl.set_size_request(70, -1)
        pw_entry = Gtk.Entry()
        pw_entry.set_hexpand(True)
        pw_entry.set_visibility(False)
        pw_entry.set_text(network.default_hotspot_password())
        eye = Gtk.Button(label="󰈈")
        eye.add_css_class("action-btn")
        eye.connect("clicked", lambda _b, e=pw_entry: e.set_visibility(not e.get_visibility()))
        pw_row.append(pw_lbl)
        pw_row.append(pw_entry)
        pw_row.append(eye)

        ctrl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        card.append(ctrl_row)

        b24 = Gtk.Button(label="2.4 GHz")
        b24.add_css_class("action-btn")
        b5 = Gtk.Button(label="5 GHz")
        b5.add_css_class("action-btn")
        if self._hotspot_band == "bg":
            b24.add_css_class("active-toggle")
        else:
            b5.add_css_class("active-toggle")
        b24.connect("clicked", lambda _b: self._set_hotspot_band("bg"))
        b5.connect("clicked", lambda _b: self._set_hotspot_band("a"))
        ctrl_row.append(b24)
        ctrl_row.append(b5)

        sp = Gtk.Box()
        sp.set_hexpand(True)
        ctrl_row.append(sp)

        start_btn = Gtk.Button(label="Start Hotspot")
        start_btn.add_css_class("action-btn")
        start_btn.set_sensitive(bool(st.wifi_device))
        start_btn.connect(
            "clicked",
            lambda _b: self._on_start_hotspot(
                st.wifi_device,
                ssid_entry.get_text(),
                pw_entry.get_text(),
                self._hotspot_band,
            ),
        )
        ctrl_row.append(start_btn)

    def _set_hotspot_band(self, band: str) -> None:
        self._hotspot_band = band
        self._render_hotspot_panel()

    def _on_start_hotspot(self, ifname: str, ssid: str, password: str, band: str) -> None:
        clean_ssid = ssid.strip()

        def _work():
            ok, msg = network.start_hotspot(ifname, ssid, password, band)
            if ok:
                self._hotspot_qr_path = network.generate_hotspot_qr_png(clean_ssid, password)
            return ok, msg

        def _done(res) -> None:
            ok, msg = res
            self.set_status(msg if ok else f"Error: {msg}")
            _LOG.info("hotspot start ok=%s msg=%s", ok, msg)
            if ok:
                self._send_notify(
                    "Hotspot Started",
                    clean_ssid,
                    icon="network-wireless-hotspot",
                    sync_key=f"nm-dev-{ifname}",
                )
            else:
                self._send_notify(
                    "Hotspot Failed",
                    msg,
                    icon="dialog-error",
                    sync_key=f"nm-dev-{ifname}",
                )
            self.refresh_network(rescan=False)

        self._run_bg(_work, _done, f"Starting Hotspot '{clean_ssid}'...")

    def _on_stop_hotspot(self, ref: str) -> None:
        self._hotspot_qr_path = None
        self._hotspot_expanded = False
        dev = self._net_status.wifi_device or "wifi"
        self._run_net_action(
            lambda: network.stop_hotspot(ref),
            "Stopping Hotspot...",
            notify_info=("Hotspot Stopped", self._net_status.hotspot_ssid or dev, "network-wireless-offline", f"nm-dev-{dev}"),
        )

    # --- Wi-Fi List & Expandable Options ---

    def _render_wifi_list(self) -> None:
        _clear_children(self.wifi_list_box)
        if not self._net_status.wifi_enabled:
            r = Gtk.ListBoxRow()
            lbl = Gtk.Label(label="Wi-Fi is turned off", xalign=0.0)
            lbl.add_css_class("dim-label")
            r.set_child(lbl)
            self.wifi_list_box.append(r)
            self.set_status("Wi-Fi disabled")
            return

        if not self._wifi_list:
            r = Gtk.ListBoxRow()
            lbl = Gtk.Label(label="No networks cached — click Scan", xalign=0.0)
            lbl.add_css_class("dim-label")
            r.set_child(lbl)
            self.wifi_list_box.append(r)
            self.set_status("Ready")
            return

        for net in self._wifi_list:
            is_expanded = self._expanded_ssid == net.ssid
            row_w = Gtk.ListBoxRow()
            if net.in_use:
                row_w.add_css_class("active-row")

            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            row_w.set_child(outer)

            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            outer.append(hbox)

            # Clickable left+middle summary box toggles drawer
            click_wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            click_wrap.set_hexpand(True)
            _make_row_focusable(click_wrap, lambda n=net: self._toggle_wifi_drawer(n))
            gesture = Gtk.GestureClick()
            gesture.connect("released", lambda _g, _n, _x, _y, n=net: self._toggle_wifi_drawer(n))
            click_wrap.add_controller(gesture)
            hbox.append(click_wrap)

            icon = Gtk.Label(label=_wifi_icon(net.signal, net.in_use))
            icon.add_css_class("ok-label" if net.in_use else "accent-label")
            click_wrap.append(icon)

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            vbox.set_hexpand(True)
            title_lbl = Gtk.Label(label=net.ssid, xalign=0.0)
            title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            vbox.append(title_lbl)

            lock = "Open" if net.security in ("Open", "--") else f"󰌾 {net.security}"
            bits = [f"{net.signal}%", lock]
            if net.freq:
                bits.append(net.freq)
            if net.in_use:
                bits.append("Connected")
            elif net.saved_uuid:
                bits.append("Saved")
            sub = Gtk.Label(label=" · ".join(bits), xalign=0.0)
            sub.set_wrap(True)
            sub.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            sub.add_css_class("ok-label" if net.in_use else "dim-label")
            vbox.append(sub)
            click_wrap.append(vbox)

            # Inline primary buttons (same quick ergonomics as original UI)
            if net.in_use:
                disc = Gtk.Button(label="Disconnect")
                disc.add_css_class("danger-btn")
                disc.set_valign(Gtk.Align.CENTER)
                disc.connect(
                    "clicked",
                    lambda _b, dev=self._net_status.wifi_device, s=net.ssid: self._run_net_action(
                        lambda: network.disconnect_device(dev),
                        "Disconnecting Wi-Fi...",
                        notify_info=("Wi-Fi Disconnected", f"{s} ({dev})", "network-wireless-offline", f"nm-dev-{dev}"),
                    ),
                )
                hbox.append(disc)
            else:
                conn = Gtk.Button(label="Connect")
                conn.add_css_class("action-btn")
                conn.set_valign(Gtk.Align.CENTER)
                conn.connect("clicked", lambda _b, n=net: self._on_wifi_quick_connect(n))
                hbox.append(conn)

            if net.saved_uuid:
                fgt = Gtk.Button(label="󰆴")
                fgt.set_tooltip_text(f"Forget {net.ssid}")
                fgt.add_css_class("danger-btn")
                fgt.set_valign(Gtk.Align.CENTER)
                fgt.connect(
                    "clicked",
                    lambda _b, s=net.ssid, ref=net.saved_uuid: self._on_forget_wifi(s, ref, True),
                )
                hbox.append(fgt)

            opt_btn = Gtk.Button(label="▾" if is_expanded else "▸")
            opt_btn.set_tooltip_text("More Wi-Fi options")
            opt_btn.add_css_class("action-btn")
            opt_btn.set_valign(Gtk.Align.CENTER)
            opt_btn.connect("clicked", lambda _b, n=net: self._toggle_wifi_drawer(n))
            hbox.append(opt_btn)

            if is_expanded:
                outer.append(self._build_wifi_drawer(net))

            self.wifi_list_box.append(row_w)

        self.set_status(f"Showing {len(self._wifi_list)} Wi-Fi network(s)")

    def _on_wifi_quick_connect(self, net: network.WifiNetwork) -> None:
        dev = self._net_status.wifi_device or "wifi"
        if net.saved_uuid or net.security in ("Open", "--"):
            self._run_net_action(
                lambda: network.connect_wifi(net.ssid),
                f"Connecting to {net.ssid}...",
                notify_info=("Wi-Fi Connected", f"{net.ssid} ({dev})", "network-wireless-connected", f"nm-dev-{dev}"),
            )
        else:
            self._expanded_ssid = net.ssid
            self._focus_pw_ssid = net.ssid
            self._render_wifi_list()

    def _toggle_wifi_drawer(self, net: network.WifiNetwork) -> None:
        if self._expanded_ssid == net.ssid:
            self._expanded_ssid = None
            self._focus_pw_ssid = None
            self._render_wifi_list()
            return
        self._expanded_ssid = net.ssid
        self._render_wifi_list()

        def _work():
            return network.get_wifi_details(
                net.ssid,
                self._net_status.wifi_device if net.in_use else "",
                net.saved_uuid,
            )

        def _done(details) -> None:
            self._wifi_details_cache[net.ssid] = details
            if self._expanded_ssid == net.ssid:
                self._render_wifi_list()

        self._run_bg(_work, _done)

    def _build_wifi_drawer(self, net: network.WifiNetwork) -> Gtk.Box:
        drawer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        drawer.add_css_class("drawer-box")
        details = self._wifi_details_cache.get(net.ssid)

        spec_lines = [f"BSSID: {net.bssid or 'unknown'} · Ch {net.chan or '?'} · {net.rate or '-'}"]
        if details and net.in_use and details.ip4:
            spec_lines.append(f"IP: {details.ip4} · GW: {details.gateway or '-'} · DNS: {details.dns or '-'}")
        info_lbl = Gtk.Label(label="\n".join(spec_lines), xalign=0.0)
        info_lbl.add_css_class("dim-label")
        info_lbl.set_wrap(True)
        drawer.append(info_lbl)

        is_saved = bool(net.saved_uuid or (details and details.uuid))
        conn_ref = (details.uuid if details and details.uuid else net.saved_uuid) or net.ssid
        is_uuid = bool((details and details.uuid) or net.saved_uuid)

        if not net.in_use and not is_saved and net.security not in ("Open", "--"):
            pw_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            drawer.append(pw_row)
            pw_entry = Gtk.Entry()
            pw_entry.set_hexpand(True)
            pw_entry.set_visibility(False)
            pw_entry.set_placeholder_text(f"Password for {net.ssid}...")
            eye = Gtk.Button(label="󰈈")
            eye.add_css_class("action-btn")
            eye.connect("clicked", lambda _b, e=pw_entry: e.set_visibility(not e.get_visibility()))
            conn_btn = Gtk.Button(label="Connect")
            conn_btn.add_css_class("action-btn")
            conn_btn.connect(
                "clicked",
                lambda _b, s=net.ssid, e=pw_entry: self._run_net_action(
                    lambda: network.connect_wifi(s, e.get_text()),
                    f"Connecting to {s}...",
                ),
            )
            pw_entry.connect(
                "activate",
                lambda e, s=net.ssid: self._run_net_action(
                    lambda: network.connect_wifi(s, e.get_text()),
                    f"Connecting to {s}...",
                ),
            )
            pw_row.append(pw_entry)
            pw_row.append(eye)
            pw_row.append(conn_btn)
            if self._focus_pw_ssid == net.ssid:
                self._focus_pw_ssid = None
                GLib.idle_add(lambda: (pw_entry.grab_focus(), False)[1])
            return drawer

        if is_saved:
            row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            drawer.append(row1)

            auto_val = details.autoconnect if details is not None else net.autoconnect
            auto_on = bool(auto_val)
            auto_btn = Gtk.Button(label=f"Auto: {'ON' if auto_on else 'OFF'}")
            auto_btn.add_css_class("action-btn")
            if auto_on:
                auto_btn.add_css_class("active-toggle")
            auto_btn.connect(
                "clicked",
                lambda _b, s=net.ssid, ref=conn_ref, u=is_uuid, nxt=not auto_on: self._on_wifi_autoconnect(
                    s, ref, u, nxt
                ),
            )
            row1.append(auto_btn)

            metered_cur = details.metered if details else "unknown"
            met_cycle = {"unknown": "yes", "yes": "no", "no": "unknown"}
            met_nxt = met_cycle.get(metered_cur, "yes")
            met_lbl = {"unknown": "Metered: Auto", "yes": "Metered: Yes", "no": "Metered: No"}.get(
                metered_cur, "Metered"
            )
            met_btn = Gtk.Button(label=met_lbl)
            met_btn.add_css_class("action-btn")
            if metered_cur == "yes":
                met_btn.add_css_class("active-toggle")
            met_btn.connect(
                "clicked",
                lambda _b, s=net.ssid, ref=conn_ref, u=is_uuid, nxt=met_nxt: self._on_wifi_metered(
                    s, ref, u, nxt
                ),
            )
            row1.append(met_btn)

            edit_btn = Gtk.Button(label="Edit Profile")
            edit_btn.add_css_class("action-btn")
            edit_btn.connect(
                "clicked",
                lambda _b, uuid=conn_ref if is_uuid else None: self.set_status(
                    network.open_connection_editor(uuid)[1]
                ),
            )
            row1.append(edit_btn)

            if details and details.psk:
                row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                drawer.append(row2)
                shown = net.ssid in self._revealed_psk_ssids
                pw_btn = Gtk.Button(label=f"Key: {details.psk}" if shown else "Show Password")
                pw_btn.add_css_class("action-btn")
                pw_btn.connect("clicked", lambda _b, s=net.ssid: self._toggle_psk_reveal(s))
                row2.append(pw_btn)
                if shown:
                    cp_psk = Gtk.Button(label="Copy Key")
                    cp_psk.add_css_class("action-btn")
                    cp_psk.connect("clicked", lambda _b, p=details.psk: _copy_text(p, self.set_status))
                    row2.append(cp_psk)

                qr_shown = net.ssid in self._revealed_qr_ssids
                qr_btn = Gtk.Button(label="Hide QR" if qr_shown else "󰐲 Show QR")
                qr_btn.add_css_class("action-btn")
                if qr_shown:
                    qr_btn.add_css_class("active-toggle")
                qr_btn.connect(
                    "clicked",
                    lambda _b, s=net.ssid, p=details.psk, sec=net.security: self._toggle_wifi_qr(
                        s, p, sec
                    ),
                )
                row2.append(qr_btn)

                if qr_shown:
                    qr_path = self._wifi_qr_cache.get(net.ssid)
                    if qr_path is None:
                        qr_path = network.generate_wifi_qr_png(
                            net.ssid, details.psk, net.security, prefix="wifi"
                        )
                        if qr_path is not None:
                            self._wifi_qr_cache[net.ssid] = qr_path
                    if qr_path is not None and qr_path.is_file():
                        qr_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                        drawer.append(qr_box)
                        qr_frame = Gtk.Box()
                        qr_frame.add_css_class("qr-frame")
                        qr_frame.set_halign(Gtk.Align.START)
                        pic = Gtk.Picture.new_for_filename(str(qr_path))
                        pic.set_size_request(130, 130)
                        pic.set_can_shrink(False)
                        qr_frame.append(pic)
                        qr_box.append(qr_frame)

                        hint = Gtk.Label(
                            label=f"Scan to join\nSSID: {net.ssid}",
                            xalign=0.0,
                        )
                        hint.add_css_class("dim-label")
                        hint.set_valign(Gtk.Align.CENTER)
                        qr_box.append(hint)

        return drawer

    def _toggle_psk_reveal(self, ssid: str) -> None:
        if ssid in self._revealed_psk_ssids:
            self._revealed_psk_ssids.remove(ssid)
        else:
            self._revealed_psk_ssids.add(ssid)
        self._render_wifi_list()

    def _toggle_wifi_qr(self, ssid: str, password: str, security: str) -> None:
        if ssid in self._revealed_qr_ssids:
            self._revealed_qr_ssids.remove(ssid)
        else:
            self._revealed_qr_ssids.add(ssid)
            if ssid not in self._wifi_qr_cache:
                path = network.generate_wifi_qr_png(ssid, password, security, prefix="wifi")
                if path is not None:
                    self._wifi_qr_cache[ssid] = path
        self._render_wifi_list()

    def _on_wifi_autoconnect(self, ssid: str, ref: str, is_uuid: bool, enabled: bool) -> None:
        self._wifi_details_cache.pop(ssid, None)
        self._run_net_action(
            lambda: network.set_autoconnect(ref, enabled, is_uuid=is_uuid),
            f"Updating auto-connect for {ssid}...",
            invalidate_ssid=ssid,
        )

    def _on_wifi_metered(self, ssid: str, ref: str, is_uuid: bool, val: str) -> None:
        self._wifi_details_cache.pop(ssid, None)
        self._run_net_action(
            lambda: network.set_metered(ref, val, is_uuid=is_uuid),
            f"Updating metered state for {ssid}...",
            invalidate_ssid=ssid,
        )

    def _on_forget_wifi(self, ssid: str, ref: str, is_uuid: bool) -> None:
        self._wifi_details_cache.pop(ssid, None)
        if self._expanded_ssid == ssid:
            self._expanded_ssid = None
        self._run_net_action(
            lambda: network.forget_connection(ref, is_uuid=is_uuid),
            f"Forgetting {ssid}...",
            notify_info=("Wi-Fi Profile Forgotten", ssid, "network-wireless-offline", f"nm-forget-{ssid}"),
        )

    def _run_net_action(
        self,
        fn: Callable[[], tuple[bool, str]],
        pending_msg: str,
        invalidate_ssid: str | None = None,
        notify_info: tuple[str, str, str, str] | None = None,
    ) -> None:
        def _done(res) -> None:
            ok, msg = res
            self.set_status(msg if ok else f"Error: {msg}")
            _LOG.info("net action ok=%s msg=%s", ok, msg)
            if notify_info is not None:
                title, body, icon, sync_key = notify_info
                if ok:
                    self._send_notify(title, body, icon=icon, sync_key=sync_key)
                else:
                    self._send_notify("Network Error", msg, icon="dialog-error", sync_key=sync_key)
            if invalidate_ssid:
                self._wifi_details_cache.pop(invalidate_ssid, None)
            self.refresh_network(rescan=False)
            if invalidate_ssid and self._expanded_ssid == invalidate_ssid:
                def _work():
                    return network.get_wifi_details(
                        invalidate_ssid,
                        self._net_status.wifi_device,
                        "",
                    )

                def _refetch(details) -> None:
                    self._wifi_details_cache[invalidate_ssid] = details
                    if self._expanded_ssid == invalidate_ssid:
                        self._render_wifi_list()

                self._run_bg(_work, _refetch)

        self._run_bg(fn, _done, pending_msg)

    # =========================================================================
    # BLUETOOTH TAB RENDERING & ACTIONS
    # =========================================================================

    def refresh_bluetooth(self) -> None:
        def _work():
            adapter, devices = bluetooth.get_bluetooth_state(self._bt_seen_rssi)
            audio_map: dict[str, audio.BluetoothAudioState | None] = {}
            for d in devices:
                if d.connected:
                    audio_map[d.mac] = audio.get_bt_audio_state(d.mac)
            return adapter, devices, audio_map

        def _done(res) -> None:
            adapter, devices, audio_map = res
            self._bt_adapter = adapter
            self._bt_devices = devices
            self._bt_audio_cache = audio_map
            self._render_bt_controls()
            self._render_bt_devices()

        self._run_bg(_work, _done)

    def _render_bt_controls(self) -> None:
        ad = self._bt_adapter
        self.bt_scan_btn.set_sensitive(ad.powered)
        if ad.discovering:
            self.bt_scan_btn.set_label("󰓛 Stop")
            self.bt_scan_btn.add_css_class("active-toggle")
        else:
            self.bt_scan_btn.set_label("󰂰 Scan")
            self.bt_scan_btn.remove_css_class("active-toggle")

        self.bt_switch.handler_block(self._bt_switch_sig)
        self.bt_switch.set_active(ad.powered)
        self.bt_switch.set_state(ad.powered)
        self.bt_switch.handler_unblock(self._bt_switch_sig)

        _clear_children(self.bt_summary_box)
        if self.layout != "horizontal":
            return

        adapter_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        adapter_card.add_css_class("section-card")
        self.bt_summary_box.append(adapter_card)

        hdr = Gtk.Label(label=f"Adapter: {ad.alias or 'hci0'}", xalign=0.0)
        hdr.add_css_class("section-title")
        hdr.set_ellipsize(Pango.EllipsizeMode.END)
        adapter_card.append(hdr)

        mac_lbl = Gtk.Label(label=ad.address or "Unknown MAC", xalign=0.0)
        mac_lbl.add_css_class("dim-label")
        adapter_card.append(mac_lbl)

        power_txt = "Powered: ON · Scanning" if (ad.powered and ad.discovering) else (
            "Powered: ON · Idle" if ad.powered else "Powered: OFF"
        )
        pwr_lbl = Gtk.Label(label=power_txt, xalign=0.0)
        pwr_lbl.add_css_class("ok-label" if ad.powered else "dim-label")
        adapter_card.append(pwr_lbl)

        status_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        status_card.add_css_class("section-card")
        self.bt_summary_box.append(status_card)

        st_hdr = Gtk.Label(label="Device Status", xalign=0.0)
        st_hdr.add_css_class("section-title")
        status_card.append(st_hdr)

        connected = [d for d in self._bt_devices if d.connected]
        in_range_cnt = sum(1 for d in self._bt_devices if d.in_range)
        paired_cnt = sum(1 for d in self._bt_devices if d.paired)
        blocked_cnt = sum(1 for d in self._bt_devices if d.blocked)

        stats = Gtk.Label(
            label=f"Paired: {paired_cnt} · In range: {in_range_cnt} · Blocked: {blocked_cnt}",
            xalign=0.0,
        )
        stats.add_css_class("dim-label")
        stats.set_wrap(True)
        status_card.append(stats)

        if connected:
            for d in connected:
                bat = f" · 󰁹 {d.battery}%" if d.battery is not None else ""
                clbl = Gtk.Label(label=f"● {d.name}{bat}", xalign=0.0)
                clbl.add_css_class("ok-label")
                clbl.set_ellipsize(Pango.EllipsizeMode.END)
                status_card.append(clbl)

                cmac = Gtk.Label(label=f"  {d.mac}", xalign=0.0)
                cmac.add_css_class("dim-label")
                status_card.append(cmac)

                astate = self._bt_audio_cache.get(d.mac)
                if astate is not None:
                    active_prof = next((p.label for p in astate.profiles if p.active), astate.active_profile)
                    sink_tag = "Default Sink ✓" if astate.is_default_sink else "Not Default Sink"
                    vol_tag = (
                        f"Muted"
                        if astate.muted
                        else (f"Vol {astate.volume_pct}%" if astate.volume_pct is not None else "")
                    )
                    abits = [x for x in (active_prof, sink_tag, vol_tag) if x]
                    albl = Gtk.Label(label=f"  󰋋 {' · '.join(abits)}", xalign=0.0)
                    albl.add_css_class("accent-label" if astate.is_default_sink else "dim-label")
                    albl.set_wrap(True)
                    status_card.append(albl)
        else:
            none_lbl = Gtk.Label(label="No active connection", xalign=0.0)
            none_lbl.add_css_class("dim-label")
            status_card.append(none_lbl)

        tip = Gtk.Label(
            label="Click any device row on the right for Trust / Block / Pair & MAC options.",
            xalign=0.0,
        )
        tip.add_css_class("dim-label")
        tip.set_wrap(True)
        status_card.append(tip)

    def _on_bt_power_switch(self, _sw: Gtk.Switch, state: bool) -> bool:
        if not state:
            self._stop_bt_scan_timer()
            self._bt_seen_rssi.clear()
        self._run_bt_action(
            lambda: bluetooth.set_power(state, self._bt_adapter.path),
            f"Turning Bluetooth {'on' if state else 'off'}...",
        )
        return False

    def _on_bt_scan_toggle(self, _btn: Gtk.Button) -> None:
        if self._bt_adapter.discovering:
            self._stop_bt_scan_timer()
            self._bt_we_started_scan = False
            self._run_bt_action(
                lambda: bluetooth.stop_discovery(self._bt_adapter.path),
                "Stopping Bluetooth scan...",
            )
            return

        self._bt_we_started_scan = True

        def _work():
            return bluetooth.start_discovery(self._bt_adapter.path)

        def _done(res) -> None:
            ok, msg = res
            self.set_status(msg if ok else f"Error: {msg}")
            if ok:
                self._start_bt_scan_timer()
            self.refresh_bluetooth()

        self._run_bg(_work, _done, "Scanning Bluetooth...")

    def _stop_bt_scan_timer(self) -> None:
        if self._bt_scan_timer_id:
            GLib.source_remove(self._bt_scan_timer_id)
            self._bt_scan_timer_id = 0

    def _start_bt_scan_timer(self) -> None:
        self._stop_bt_scan_timer()
        ticks = {"count": 0}

        def _tick() -> bool:
            ticks["count"] += 1
            self.refresh_bluetooth()
            if ticks["count"] >= 7:
                self._bt_scan_timer_id = 0
                if self._bt_we_started_scan:
                    self._bt_we_started_scan = False
                    self._run_bt_action(
                        lambda: bluetooth.stop_discovery(self._bt_adapter.path),
                        "Bluetooth scan finished",
                    )
                return False
            return True

        self._bt_scan_timer_id = GLib.timeout_add_seconds(2, _tick)

    def _render_bt_devices(self) -> None:
        _clear_children(self.bt_list_box)
        if not self._bt_adapter.powered:
            r = Gtk.ListBoxRow()
            lbl = Gtk.Label(label="Bluetooth is turned off", xalign=0.0)
            lbl.add_css_class("dim-label")
            r.set_child(lbl)
            self.bt_list_box.append(r)
            self.set_status("Bluetooth disabled")
            return

        if not self._bt_devices:
            r = Gtk.ListBoxRow()
            lbl = Gtk.Label(label="No devices found — click Scan", xalign=0.0)
            lbl.add_css_class("dim-label")
            r.set_child(lbl)
            self.bt_list_box.append(r)
            self.set_status("No Bluetooth devices")
            return

        for dev in self._bt_devices:
            is_expanded = self._expanded_bt_mac == dev.mac
            row_w = Gtk.ListBoxRow()
            if dev.connected:
                row_w.add_css_class("active-row")

            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            row_w.set_child(outer)

            hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            outer.append(hbox)

            click_wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            click_wrap.set_hexpand(True)
            _make_row_focusable(click_wrap, lambda mac=dev.mac: self._toggle_bt_drawer(mac))
            gesture = Gtk.GestureClick()
            gesture.connect("released", lambda _g, _n, _x, _y, mac=dev.mac: self._toggle_bt_drawer(mac))
            click_wrap.add_controller(gesture)
            hbox.append(click_wrap)

            ic = Gtk.Label(label=_bt_icon(dev.icon))
            ic.add_css_class("ok-label" if dev.connected else "accent-label")
            click_wrap.append(ic)

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            vbox.set_hexpand(True)
            name_lbl = Gtk.Label(label=dev.name, xalign=0.0)
            name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            vbox.append(name_lbl)

            pal = load_palette(self.cfg)
            sec_bg = str(pal.get("secondary", "#8abeb7"))
            on_pri = str(pal.get("on_primary", "#000000"))
            ok_fg = str(pal.get("success", "#a6e3a1"))
            mac_text = f"{dev.mac} ({dev.rssi} dBm)" if (dev.in_range and dev.rssi is not None) else dev.mac
            esc_mac = GLib.markup_escape_text(mac_text)
            if dev.in_range:
                mac_markup = (
                    f'<span background="{sec_bg}" foreground="{on_pri}" weight="bold">'
                    f" {esc_mac} </span>"
                )
            else:
                mac_markup = esc_mac

            bits: list[str] = []
            if dev.connected:
                bits.append(f'<span foreground="{ok_fg}" weight="bold">Connected</span>')
            elif dev.paired:
                bits.append("Paired")
            if dev.trusted:
                bits.append("Trusted")
            if dev.blocked:
                bits.append("Blocked")
            if dev.battery is not None:
                bits.append(f"󰁹 {dev.battery}%")

            meta_markup = mac_markup + (f" · {' · '.join(bits)}" if bits else "")
            meta_lbl = Gtk.Label(xalign=0.0)
            meta_lbl.set_markup(meta_markup)
            meta_lbl.set_wrap(True)
            meta_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            meta_lbl.add_css_class("dim-label")
            vbox.append(meta_lbl)

            click_wrap.append(vbox)

            # Direct 1-click inline actions matching original UI
            if dev.connected:
                btn = Gtk.Button(label="Disconnect")
                btn.add_css_class("danger-btn")
                btn.set_valign(Gtk.Align.CENTER)
                btn.connect(
                    "clicked",
                    lambda _b, d=dev: self._run_bt_action(
                        lambda: bluetooth.disconnect_device(d),
                        f"Disconnecting {d.name}...",
                        notify_info=("Bluetooth Disconnected", f"{d.name} ({d.mac})", "bluetooth-disabled", f"bt-conn-{d.mac}"),
                    ),
                )
                hbox.append(btn)
            elif dev.paired:
                btn = Gtk.Button(label="Connect")
                btn.add_css_class("action-btn")
                btn.set_valign(Gtk.Align.CENTER)
                btn.connect(
                    "clicked",
                    lambda _b, d=dev: self._run_bt_action(
                        lambda: bluetooth.connect_device(d),
                        f"Connecting to {d.name}...",
                        notify_info=("Bluetooth Connected", f"{d.name} ({d.mac})", "bluetooth-active", f"bt-conn-{d.mac}"),
                        delayed_audio_mac=d.mac,
                    ),
                )
                hbox.append(btn)
            else:
                btn = Gtk.Button(label="Pair")
                btn.add_css_class("action-btn")
                btn.set_valign(Gtk.Align.CENTER)
                btn.connect(
                    "clicked",
                    lambda _b, d=dev: self._run_bt_action(
                        lambda: bluetooth.pair_device(d),
                        f"Pairing {d.name}...",
                        notify_info=("Bluetooth Paired", f"{d.name} ({d.mac})", "bluetooth", f"bt-pair-{d.mac}"),
                    ),
                )
                hbox.append(btn)

            if dev.paired:
                rem = Gtk.Button(label="󰆴")
                rem.set_tooltip_text(f"Remove {dev.name}")
                rem.add_css_class("danger-btn")
                rem.set_valign(Gtk.Align.CENTER)
                rem.connect(
                    "clicked",
                    lambda _b, d=dev: self._run_bt_action(
                        lambda: bluetooth.remove_device(d),
                        f"Removing {d.name}...",
                        notify_info=("Bluetooth Unpaired", f"{d.name} ({d.mac})", "bluetooth-disabled", f"bt-pair-{d.mac}"),
                    ),
                )
                hbox.append(rem)

            opt_btn = Gtk.Button(label="▾" if is_expanded else "▸")
            opt_btn.set_tooltip_text("More Bluetooth options")
            opt_btn.add_css_class("action-btn")
            opt_btn.set_valign(Gtk.Align.CENTER)
            opt_btn.connect("clicked", lambda _b, mac=dev.mac: self._toggle_bt_drawer(mac))
            hbox.append(opt_btn)

            if is_expanded:
                outer.append(self._build_bt_drawer(dev))

            self.bt_list_box.append(row_w)

        if not self._bt_adapter.discovering:
            self.set_status(f"Found {len(self._bt_devices)} Bluetooth device(s)")

    def _toggle_bt_drawer(self, mac: str) -> None:
        self._expanded_bt_mac = None if self._expanded_bt_mac == mac else mac
        self._render_bt_devices()
        if self._expanded_bt_mac == mac:
            dev = next((d for d in self._bt_devices if d.mac == mac), None)
            if dev is not None and dev.connected:
                self._fetch_bt_audio_for_mac(mac)

    def _fetch_bt_audio_for_mac(self, mac: str) -> None:
        def _work():
            return audio.get_bt_audio_state(mac)

        def _done(astate) -> None:
            self._bt_audio_cache[mac] = astate
            self._render_bt_controls()
            if self._expanded_bt_mac == mac:
                self._render_bt_devices()

        self._run_bg(_work, _done)

    def _build_bt_drawer(self, dev: bluetooth.BluetoothDevice) -> Gtk.Box:
        drawer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        drawer.add_css_class("drawer-box")

        meta_parts = [f"Type: {dev.icon or 'generic'}", f"MAC: {dev.mac}"]
        if dev.rssi is not None:
            meta_parts.append(f"RSSI: {dev.rssi} dBm")
        info = Gtk.Label(label=" · ".join(meta_parts), xalign=0.0)
        info.add_css_class("dim-label")
        drawer.append(info)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        drawer.append(actions)

        if dev.paired and not dev.connected:
            pair_btn = Gtk.Button(label="Unpair")
            pair_btn.add_css_class("danger-btn")
            pair_btn.connect(
                "clicked",
                lambda _b, d=dev: self._run_bt_action(
                    lambda: bluetooth.remove_device(d), f"Unpairing {d.name}..."
                ),
            )
            actions.append(pair_btn)
        elif not dev.paired:
            conn_btn = Gtk.Button(label="Connect")
            conn_btn.add_css_class("action-btn")
            conn_btn.connect(
                "clicked",
                lambda _b, d=dev: self._run_bt_action(
                    lambda: bluetooth.connect_device(d), f"Connecting to {d.name}..."
                ),
            )
            actions.append(conn_btn)

        trust_btn = Gtk.Button(label="Untrust" if dev.trusted else "Trust")
        trust_btn.add_css_class("action-btn")
        if dev.trusted:
            trust_btn.add_css_class("active-toggle")
        trust_btn.connect(
            "clicked",
            lambda _b, d=dev: self._run_bt_action(
                lambda: bluetooth.set_trusted(d, not d.trusted),
                f"{'Untrusting' if d.trusted else 'Trusting'} {d.name}...",
            ),
        )
        actions.append(trust_btn)

        block_btn = Gtk.Button(label="Unblock" if dev.blocked else "Block")
        block_btn.add_css_class("danger-btn" if not dev.blocked else "action-btn")
        if dev.blocked:
            block_btn.add_css_class("active-toggle")
        block_btn.connect(
            "clicked",
            lambda _b, d=dev: self._run_bt_action(
                lambda: bluetooth.set_blocked(d, not d.blocked),
                f"{'Unblocking' if d.blocked else 'Blocking'} {d.name}...",
            ),
        )
        actions.append(block_btn)

        cp_btn = Gtk.Button(label="Copy MAC")
        cp_btn.add_css_class("action-btn")
        cp_btn.connect("clicked", lambda _b, mac=dev.mac: _copy_text(mac, self.set_status))
        actions.append(cp_btn)

        astate = self._bt_audio_cache.get(dev.mac) if dev.connected else None
        if astate is not None:
            audio_hdr = Gtk.Label(
                label=f"󰋋  Audio Output & Profiles ({astate.card_name})",
                xalign=0.0,
            )
            audio_hdr.add_css_class("accent-label")
            drawer.append(audio_hdr)

            if astate.sink_name:
                out_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                drawer.append(out_row)

                def_btn = Gtk.Button(
                    label="✓ Default Sink" if astate.is_default_sink else "Set Default Sink"
                )
                def_btn.add_css_class("action-btn")
                if astate.is_default_sink:
                    def_btn.add_css_class("active-toggle")
                def_btn.connect(
                    "clicked",
                    lambda _b, s=astate.sink_name, d=dev: self._run_bt_action(
                        lambda: audio.set_default_sink(s, move_streams=True),
                        f"Setting {d.name} as default audio sink...",
                        notify_info=("Default Audio Sink", f"Output switched to {d.name}", "audio-headphones", f"bt-audio-sink-{d.mac}"),
                    ),
                )
                out_row.append(def_btn)

                if astate.is_default_sink and astate.laptop_sink_name:
                    spk_btn = Gtk.Button(label=astate.laptop_sink_label)
                    spk_btn.add_css_class("action-btn")
                    spk_btn.connect(
                        "clicked",
                        lambda _b, ls=astate.laptop_sink_name, lbl=astate.laptop_sink_label, d=dev: self._run_bt_action(
                            lambda: audio.set_default_sink(ls, move_streams=True),
                            f"Switching output to {lbl}...",
                            notify_info=("Default Audio Sink", f"Output switched to {lbl}", "audio-speakers", f"bt-audio-sink-{d.mac}"),
                        ),
                    )
                    out_row.append(spk_btn)

                vol_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                drawer.append(vol_row)

                mute_btn = Gtk.Button(label="Unmute" if astate.muted else "Mute")
                mute_btn.add_css_class("danger-btn" if astate.muted else "action-btn")
                mute_btn.connect(
                    "clicked",
                    lambda _b, s=astate.sink_name, nxt=not astate.muted: self._run_bt_action(
                        lambda: audio.set_sink_mute(s, nxt),
                        f"{'Muting' if nxt else 'Unmuting'} {dev.name}...",
                    ),
                )
                vol_row.append(mute_btn)

                vdown = Gtk.Button(label="-10%")
                vdown.add_css_class("action-btn")
                vdown.connect(
                    "clicked",
                    lambda _b, s=astate.sink_name: self._run_bt_action(
                        lambda: audio.adjust_sink_volume(s, -10),
                        "Lowering volume...",
                    ),
                )
                vol_row.append(vdown)

                v_lbl = Gtk.Label(
                    label=f"{astate.volume_pct}%" if astate.volume_pct is not None else "?%",
                )
                v_lbl.add_css_class("dim-label")
                vol_row.append(v_lbl)

                vup = Gtk.Button(label="+10%")
                vup.add_css_class("action-btn")
                vup.connect(
                    "clicked",
                    lambda _b, s=astate.sink_name: self._run_bt_action(
                        lambda: audio.adjust_sink_volume(s, 10),
                        "Raising volume...",
                    ),
                )
                vol_row.append(vup)

            if astate.profiles:
                prof_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                drawer.append(prof_row)

                prof_lbl = Gtk.Label(label="Profile:", xalign=0.0)
                prof_lbl.add_css_class("dim-label")
                prof_row.append(prof_lbl)

                dd = Gtk.DropDown.new_from_strings([p.dropdown_label for p in astate.profiles])
                dd.set_hexpand(True)
                active_idx = next((idx for idx, p in enumerate(astate.profiles) if p.active), 0)
                dd.set_selected(active_idx)
                active_desc = astate.profiles[active_idx].description if astate.profiles else ""
                dd.set_tooltip_text(active_desc)

                guard = {"ready": True}

                def _on_profile_selected(
                    drop: Gtk.DropDown,
                    _pspec: object,
                    profs: list[audio.AudioCardProfile] = astate.profiles,
                    card_name: str = astate.card_name,
                    d: bluetooth.BluetoothDevice = dev,
                    cur_idx: int = active_idx,
                ) -> None:
                    if not guard["ready"]:
                        return
                    sel = int(drop.get_selected())
                    if sel == cur_idx or sel < 0 or sel >= len(profs):
                        return
                    chosen = profs[sel]
                    guard["ready"] = False
                    self._run_bt_action(
                        lambda: audio.set_card_profile(card_name, chosen.name),
                        f"Switching profile to {chosen.label}...",
                        notify_info=(
                            "Bluetooth Audio Profile",
                            f"{d.name}: {chosen.label}",
                            "audio-card",
                            f"bt-audio-prof-{d.mac}",
                        ),
                        delayed_audio_mac=d.mac,
                    )

                dd.connect("notify::selected", _on_profile_selected)
                prof_row.append(dd)

        return drawer

    def _run_bt_action(
        self,
        fn: Callable[[], tuple[bool, str]],
        pending_msg: str,
        notify_info: tuple[str, str, str, str] | None = None,
        delayed_audio_mac: str | None = None,
    ) -> None:
        def _done(res) -> None:
            ok, msg = res
            self.set_status(msg if ok else f"Error: {msg}")
            _LOG.info("bt action ok=%s msg=%s", ok, msg)
            if ok and notify_info is not None:
                title, body, icon, sync_key = notify_info
                self._send_notify(title, body, icon=icon, sync_key=sync_key)
            elif not ok and notify_info is not None:
                self._send_notify(
                    "Bluetooth Action Failed",
                    msg,
                    icon="dialog-error",
                    urgency="normal",
                    sync_key=notify_info[3],
                )
            self.refresh_bluetooth()
            if ok and delayed_audio_mac:
                GLib.timeout_add(
                    1200,
                    lambda m=delayed_audio_mac: (self._fetch_bt_audio_for_mac(m), False)[1],
                )

        self._run_bg(fn, _done, pending_msg)


class NetBtApp(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self.window: NetBtWindow | None = None

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        args = command_line.get_arguments()[1:]
        cfg = config.load_config(ensure_exists=True)
        cli_debug = "--debug" in args
        cli_log_level: str | None = "DEBUG" if cli_debug else None
        for idx, tok in enumerate(args):
            if tok.startswith("--log-level="):
                cli_log_level = tok.split("=", 1)[1].strip().upper()
            elif tok == "--log-level" and idx + 1 < len(args):
                cli_log_level = args[idx + 1].strip().upper()

        log.configure_logging(
            cfg.logging,
            component="net-bt-panel",
            cli_level=cli_log_level,
            to_stderr=cli_debug,
        )

        if "--bluetooth" in args or "--bt" in args or "-b" in args:
            tab = "bluetooth"
        elif "--wifi" in args or "--network" in args:
            tab = "wifi"
        else:
            tab = cfg.general.default_tab

        env_layout = os.environ.get("NET_BT_LAYOUT", "").strip().lower()
        if "--vertical" in args:
            layout = "vertical"
        elif "--horizontal" in args:
            layout = "horizontal"
        elif env_layout in ("horizontal", "vertical"):
            layout = env_layout
        else:
            layout = cfg.general.layout

        if self.window is None:
            _LOG.info("launching net-bt-panel tab=%s layout=%s alt_mode=%s", tab, layout, cfg.keyboard.alt_hint_mode)
            self.window = NetBtWindow(
                self,
                initial_tab=tab,
                layout=layout,
                cfg=cfg,
                cli_log_level=cli_log_level,
                cli_debug=cli_debug,
            )
            self.window.present()
        else:
            if self.window.is_visible() and self.window.active_tab == tab:
                self.quit()
            else:
                self.window.switch_tab(tab)
                self.window.present()
        return 0


def main(argv: list[str] | None = None) -> int:
    app = NetBtApp()
    return app.run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
