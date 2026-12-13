"""SwayNC / libnotify notification helper with synchronous deduplication."""

from __future__ import annotations

import shutil
import subprocess


def notify_event(
    title: str,
    body: str = "",
    icon: str = "network-wireless",
    urgency: str = "normal",
    sync_key: str | None = None,
    timeout_ms: int = 3500,
) -> bool:
    """Send a desktop notification to SwayNC via notify-send."""
    if not shutil.which("notify-send"):
        return False
    cmd = [
        "notify-send",
        "-a",
        "Network & Bluetooth",
        "-u",
        urgency,
        "-t",
        str(timeout_ms),
        "-i",
        icon,
    ]
    if sync_key:
        cmd.extend(["-h", f"string:x-canonical-private-synchronous:{sync_key}"])
    cmd.append(title)
    if body:
        cmd.append(body)
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except Exception:
        return False
