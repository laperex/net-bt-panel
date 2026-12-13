"""Foot-style prefix-free key hints and visible widget collection for GTK4."""

from __future__ import annotations

import math

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

# Home-row-first hint alphabet matching `foot` terminal's default `[url] label-letters`.
HINT_ALPHABET = "sadfjklewcmpgh"


def prefix_free_codes(count: int, alphabet: str = HINT_ALPHABET) -> list[str]:
    """Generate `count` strictly prefix-free lowercase hint strings.

    For `count <= len(alphabet)`, assigns single home-row letters. When more
    targets exist, expands the minimal number of trailing alphabet letters into
    2-character suffixes so high-priority targets keep 1-key codes and no code
    is ever a prefix of another.
    """
    if count <= 0:
        return []
    k = len(alphabet)
    if k < 2:
        raise ValueError("Hint alphabet needs at least 2 distinct characters.")
    if count <= k:
        return list(alphabet[:count])

    if count <= k * k:
        # Each letter converted from leaf -> subtree yields (k - 1) additional leaves.
        expand_count = math.ceil((count - k) / (k - 1))
        direct_count = k - expand_count
        codes = list(alphabet[:direct_count])
        for prefix_ch in alphabet[direct_count:]:
            for suffix_ch in alphabet:
                codes.append(f"{prefix_ch}{suffix_ch}")
                if len(codes) == count:
                    return codes
        return codes[:count]

    # Fallback recursive expansion if > k^2 targets exist.
    pool = list(alphabet)
    while len(pool) < count:
        head = pool.pop(0)
        for ch in alphabet:
            pool.append(f"{head}{ch}")
    return pool[:count]


def _within_scrolled_ancestors(
    widget: Gtk.Widget,
    overlay: Gtk.Overlay,
    cx: float,
    cy: float,
) -> bool:
    """Return True if point (cx, cy) falls inside all ancestor ScrolledWindows."""
    anc = widget.get_parent()
    while anc is not None and anc is not overlay:
        if isinstance(anc, Gtk.ScrolledWindow):
            ok, srect = anc.compute_bounds(overlay)
            if not ok:
                return False
            sx0 = srect.origin.x
            sy0 = srect.origin.y
            sx1 = sx0 + srect.size.width
            sy1 = sy0 + srect.size.height
            if cx < sx0 or cx > sx1 or cy < sy0 or cy > sy1:
                return False
        anc = anc.get_parent()
    return True


def collect_visible_targets(
    overlay: Gtk.Overlay,
    roots: list[Gtk.Widget],
) -> list[tuple[Gtk.Widget, float, float]]:
    """Collect visible, mapped interactive widgets and their (x, y) overlay coordinates."""
    ov_w = float(overlay.get_width())
    ov_h = float(overlay.get_height())
    if ov_w <= 0 or ov_h <= 0:
        return []

    raw_items: list[tuple[float, float, Gtk.Widget]] = []
    seen_ids: set[int] = set()

    def _visit(w: Gtk.Widget) -> None:
        if not (w.get_visible() and w.get_mapped() and w.get_sensitive()):
            return

        is_target = (
            isinstance(w, (Gtk.Button, Gtk.Switch, Gtk.DropDown, Gtk.Entry))
            or bool(getattr(w, "_hint_target", False))
        )
        if is_target and id(w) not in seen_ids:
            ok, rect = w.compute_bounds(overlay)
            if ok and rect.size.width > 4 and rect.size.height > 4:
                x = float(rect.origin.x)
                y = float(rect.origin.y)
                cx = x + float(rect.size.width) * 0.5
                cy = y + float(rect.size.height) * 0.5
                if (
                    0.0 <= cx <= ov_w
                    and 0.0 <= cy <= ov_h
                    and _within_scrolled_ancestors(w, overlay, cx, cy)
                ):
                    seen_ids.add(id(w))
                    raw_items.append((y, x, w))

        # Do not descend into DropDown internal ToggleButton / Popover children.
        if isinstance(w, Gtk.DropDown):
            return

        child = w.get_first_child()
        while child is not None:
            _visit(child)
            child = child.get_next_sibling()

    for root in roots:
        if root is not None:
            _visit(root)

    # Sort top-to-bottom in ~10px visual bands, then left-to-right.
    raw_items.sort(key=lambda item: (round(item[0] / 10.0), item[1]))
    return [(w, x, y) for y, x, w in raw_items]
