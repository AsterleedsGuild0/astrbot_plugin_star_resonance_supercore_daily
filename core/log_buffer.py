from __future__ import annotations

import logging
import re
from collections import deque
from datetime import datetime, timezone
from threading import RLock
from typing import Any

from .http_logging import sanitize

_PLUGIN_PREFIX = "[超核签到]"
_SECRET_PATTERN = re.compile(
    r"(T-(?:OPENID|APPID|ACCESS-TOKEN|ACCOUNT-TYPE)\s*[:=]\s*)[^\s,;]+",
    re.IGNORECASE,
)
_CONTROL_PATTERN = re.compile(r"[\r\n\t]+")
_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


class PluginLogBuffer(logging.Handler):
    """Keep a bounded, in-memory view of this plugin's own log records."""

    def __init__(self, max_records: int = 500):
        super().__init__()
        self.max_records = max(1, int(max_records))
        self._records: deque[dict[str, str]] = deque(maxlen=self.max_records)
        self._lock = RLock()
        self._previous_logger_level: int | None = None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            if not message.startswith(_PLUGIN_PREFIX):
                return
            message = _CONTROL_PATTERN.sub(" ", message).strip()
            message = str(sanitize(message))
            message = _SECRET_PATTERN.sub(r"\1[REDACTED]", message)
            row = {
                "time": datetime.fromtimestamp(
                    record.created, tz=timezone.utc
                ).astimezone().isoformat(timespec="seconds"),
                "level": record.levelname.upper(),
                "message": message[:4000],
            }
            with self._lock:
                self._records.append(row)
        except Exception:
            self.handleError(record)

    def snapshot(self, *, level: str | None = None, limit: int = 200) -> list[dict[str, str]]:
        selected_level = str(level or "").upper()
        if selected_level and selected_level not in _LEVELS:
            selected_level = ""
        try:
            size = max(1, min(int(limit), self.max_records))
        except (TypeError, ValueError):
            size = min(200, self.max_records)
        with self._lock:
            rows = list(reversed(self._records))
        if selected_level:
            rows = [row for row in rows if row["level"] == selected_level]
        return rows[:size]


def attach_log_buffer(logger: Any, buffer: PluginLogBuffer) -> bool:
    """Attach to AstrBot's standard logger when its handler API is available."""
    add_handler = getattr(logger, "addHandler", None)
    if not callable(add_handler):
        return False
    # AstrBot normally runs at INFO. Lower the standard logger only while this
    # buffer is attached so DEBUG diagnostics also reach the WebUI, then restore it.
    if isinstance(logger, logging.Logger) and logger.getEffectiveLevel() > logging.DEBUG:
        buffer._previous_logger_level = logger.level
        logger.setLevel(logging.DEBUG)
    add_handler(buffer)
    return True


def detach_log_buffer(logger: Any, buffer: PluginLogBuffer) -> None:
    remove_handler = getattr(logger, "removeHandler", None)
    if callable(remove_handler):
        remove_handler(buffer)
    previous = buffer._previous_logger_level
    if (
        previous is not None
        and isinstance(logger, logging.Logger)
        and logger.level == logging.DEBUG
    ):
        logger.setLevel(previous)
        buffer._previous_logger_level = None
