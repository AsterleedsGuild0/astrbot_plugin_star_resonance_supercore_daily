from __future__ import annotations

import logging
from collections import deque
from datetime import datetime, timezone
from threading import RLock
from typing import Any

from .http_logging import sanitize_log_message

_PLUGIN_PREFIX = "[超核签到]"
_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


class _PluginLogSanitizingFilter(logging.Filter):
    """Sanitize plugin log records in-place before any handler emits them."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            if message.startswith(_PLUGIN_PREFIX):
                record.msg = sanitize_log_message(message)
                record.args = ()
        except Exception:
            pass
        return True


class PluginLogBuffer(logging.Handler):
    """Keep a bounded, in-memory view of this plugin's own log records."""

    def __init__(self, max_records: int = 500):
        super().__init__()
        self.max_records = max(1, int(max_records))
        self._records: deque[dict[str, str]] = deque(maxlen=self.max_records)
        self._lock = RLock()
        self._filter = _PluginLogSanitizingFilter()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            if not message.startswith(_PLUGIN_PREFIX):
                return
            message = sanitize_log_message(message)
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
    """Attach to AstrBot's standard logger without modifying its log level."""
    add_handler = getattr(logger, "addHandler", None)
    if not callable(add_handler):
        return False
    add_filter = getattr(logger, "addFilter", None)
    if callable(add_filter):
        try:
            add_filter(buffer._filter)
        except Exception:
            pass
    add_handler(buffer)
    return True


def detach_log_buffer(logger: Any, buffer: PluginLogBuffer) -> None:
    remove_handler = getattr(logger, "removeHandler", None)
    if callable(remove_handler):
        remove_handler(buffer)
    remove_filter = getattr(logger, "removeFilter", None)
    if callable(remove_filter):
        try:
            remove_filter(buffer._filter)
        except Exception:
            pass
