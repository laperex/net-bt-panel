"""Shared subprocess, ANSI-cleaning, and nmcli parsing utilities."""

from __future__ import annotations

import logging
import os
import re
import subprocess
from typing import Sequence

_LOG = logging.getLogger("net_bt_panel.utils")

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


def _redact_args(args: Sequence[str]) -> str:
    masked: list[str] = []
    redact_next = False
    for tok in args:
        if redact_next:
            masked.append("***")
            redact_next = False
        else:
            masked.append(tok)
            if tok == "password":
                redact_next = True
    return " ".join(masked)


def run_cmd(
    args: Sequence[str],
    timeout: float = 15.0,
) -> tuple[int, str, str]:
    """Execute a subprocess with color output disabled and ANSI codes stripped."""
    env = os.environ.copy()
    env["TERM"] = "dumb"
    env["NO_COLOR"] = "1"
    env["LC_ALL"] = "C"
    cmd_repr = _redact_args(args)
    _LOG.debug("exec: %s", cmd_repr)
    try:
        proc = subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        out = strip_ansi(proc.stdout)
        err = strip_ansi(proc.stderr)
        if proc.returncode != 0:
            _LOG.debug("exit=%d (%s): %s", proc.returncode, cmd_repr, clean_status_line(err or out))
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        _LOG.warning("timeout after %.0fs: %s", timeout, cmd_repr)
        return 124, "", f"Timed out after {timeout:.0f}s: {cmd_repr}"
    except FileNotFoundError:
        _LOG.warning("command not found: %s", args[0])
        return 127, "", f"Command not found: {args[0]}"
    except Exception as exc:
        _LOG.warning("exec failed (%s): %s", cmd_repr, exc)
        return 1, "", str(exc)
