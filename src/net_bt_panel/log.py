"""Rotating file + optional stderr logging configuration for net-bt-panel."""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from pathlib import Path

from .config import LoggingConfig

_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"


def default_log_path(component: str = "net-bt-panel") -> Path:
    state_home = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    return state_home / "net-bt-panel" / f"{component}.log"


def get_logger(name: str = "net_bt_panel") -> logging.Logger:
    return logging.getLogger(name)


def configure_logging(
    cfg: LoggingConfig | None = None,
    component: str = "net-bt-panel",
    cli_level: str | None = None,
    to_stderr: bool = False,
) -> Path | None:
    """Configure root package logger `net_bt_panel` with rotating log file."""
    root_logger = logging.getLogger("net_bt_panel")
    for h in list(root_logger.handlers):
        root_logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    cfg = cfg or LoggingConfig()
    if not cfg.enabled and not cli_level and not to_stderr:
        root_logger.setLevel(logging.CRITICAL + 1)
        root_logger.addHandler(logging.NullHandler())
        return None

    level_name = (cli_level or cfg.level or "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root_logger.setLevel(level)
    root_logger.propagate = False
    formatter = logging.Formatter(_FORMAT, datefmt=_DATEFMT)

    written_path: Path | None = None
    if cfg.enabled:
        target = Path(cfg.file) if cfg.file else default_log_path(component)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                target,
                maxBytes=cfg.max_bytes,
                backupCount=cfg.backup_count,
                encoding="utf-8",
            )
            fh.setFormatter(formatter)
            root_logger.addHandler(fh)
            written_path = target
        except OSError:
            pass

    if to_stderr or (cli_level is not None and level <= logging.DEBUG):
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(formatter)
        root_logger.addHandler(sh)

    if not root_logger.handlers:
        root_logger.addHandler(logging.NullHandler())

    return written_path
