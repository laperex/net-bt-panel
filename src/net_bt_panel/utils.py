"""Shared subprocess, ANSI-cleaning, and nmcli parsing utilities."""

from __future__ import annotations

import os
import re
import subprocess
from typing import Sequence

_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"  # CSI sequences like \x1b[0;93m
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC sequences
    r"|\x1b[@-_]"
    r"|\r"
)
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_NMCLI_SPLIT_RE = re.compile(r"(?<!\\):")


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences and non-printable control characters."""
    if not text:
        return ""
    cleaned = _ANSI_RE.sub("", text)
    cleaned = _CTRL_RE.sub("", cleaned)
    return cleaned


def clean_status_line(text: str, fallback: str = "") -> str:
    """Pick the most informative clean line from CLI output for the status bar."""
    cleaned = strip_ansi(text).strip()
    if not cleaned:
        return fallback
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return fallback
    # Drop noisy prompt/echo prefixes such as "[CHG] ..." when a summary line exists.
    preferred = [
        line
        for line in lines
        if not line.startswith(("[CHG]", "[NEW]", "[DEL]", "Attempting to "))
    ]
    return preferred[-1] if preferred else lines[-1]


def split_nmcli(line: str) -> list[str]:
    """Split an `nmcli -t` line on unescaped colons and unescape values."""
    parts = _NMCLI_SPLIT_RE.split(line)
    return [part.replace(r"\:", ":").replace(r"\\", "\\") for part in parts]


def run_cmd(
    args: Sequence[str],
    timeout: float = 15.0,
) -> tuple[int, str, str]:
    """Execute a subprocess with color output disabled and ANSI codes stripped."""
    env = os.environ.copy()
    env["TERM"] = "dumb"
    env["NO_COLOR"] = "1"
    env["LC_ALL"] = "C"
    try:
        proc = subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        return proc.returncode, strip_ansi(proc.stdout), strip_ansi(proc.stderr)
    except subprocess.TimeoutExpired:
        return 124, "", f"Timed out after {timeout:.0f}s: {' '.join(args)}"
    except FileNotFoundError:
        return 127, "", f"Command not found: {args[0]}"
    except Exception as exc:
        return 1, "", str(exc)
