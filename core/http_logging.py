from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from astrbot.api import logger

_REDACTED = "[REDACTED]"
_MAX_TEXT = 16000
_SENSITIVE_KEY = re.compile(
    r"(?:access[_-]?token|authorization|cookie|password|secret|ticket|openid|"
    r"qrsig|ptqrtoken|login[_-]?sig|ptsigx|g[_-]?tk|(?:^|[_-])code$|"
    r"(?:^|[_-])state$|(?:^|[_-])sig$|(?:^|[_-])uin$)",
    re.IGNORECASE,
)
_SENSITIVE_TEXT = re.compile(
    r"(?P<key>t-(?:openid|appid|access-token|account-type)|access[_-]?token|"
    r"openid|qrsig|ptqrtoken|login[_-]?sig|ptsigx|g[_-]?tk|ticket|code|state|sig|uin)"
    r"(?P<separator>\s*[:=]\s*)(?P<quote>[\"']?)(?P<value>[^\s,&\"'`})]+)",
    re.IGNORECASE,
)


def _sensitive_key(key: object) -> bool:
    return bool(_SENSITIVE_KEY.search(str(key)))


def _redact_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if not parsed.scheme or not parsed.netloc:
            return _SENSITIVE_TEXT.sub(
                lambda match: f"{match.group('key')}{match.group('separator')}{match.group('quote')}{_REDACTED}",
                value,
            )
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        query = urlencode(
            [
                (key, _REDACTED if _sensitive_key(key) else _redact_value(item))
                for key, item in pairs
            ]
        )
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))
    except (TypeError, ValueError):
        return _SENSITIVE_TEXT.sub(
            lambda match: f"{match.group('key')}{match.group('separator')}{match.group('quote')}{_REDACTED}",
            value,
        )


def _redact_value(value: str) -> str:
    if value.startswith(("http://", "https://")):
        return _redact_url(value)
    return _SENSITIVE_TEXT.sub(
        lambda match: f"{match.group('key')}{match.group('separator')}{match.group('quote')}{_REDACTED}",
        value,
    )


def sanitize(value: Any, *, key: object | None = None) -> Any:
    """Return a bounded, JSON-friendly value with credentials removed."""
    if key is not None and _sensitive_key(key):
        return _REDACTED
    if isinstance(value, Mapping):
        return {str(item_key): sanitize(item, key=item_key) for item_key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [sanitize(item) for item in value]
    if isinstance(value, bytes):
        return f"<binary body bytes={len(value)}>"
    if isinstance(value, str):
        return _redact_value(value)
    return value


def _text(value: Any) -> str:
    safe = sanitize(value)
    if isinstance(safe, str):
        result = safe
    else:
        try:
            result = json.dumps(safe, ensure_ascii=False, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            result = repr(safe)
    return result[:_MAX_TEXT] + ("…" if len(result) > _MAX_TEXT else "")


def request_url(url: str, params: Mapping[str, Any] | None = None) -> str:
    if not params:
        return _redact_url(url)
    try:
        parsed = urlsplit(url)
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        for key, value in params.items():
            if isinstance(value, (list, tuple)):
                pairs.extend((str(key), str(item)) for item in value)
            else:
                pairs.append((str(key), str(value)))
        combined = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(pairs), ""))
        return _redact_url(combined)
    except (TypeError, ValueError):
        return _redact_url(url)


def log_request(
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    headers: Mapping[str, Any] | None = None,
    body: Any = None,
) -> tuple[str, float]:
    """Log a request at INFO and diagnostic inputs at DEBUG, without secrets."""
    visible_url = request_url(url, params)
    logger.info("[超核签到] http_request method=%s url=%s", method.upper(), visible_url)
    logger.debug(
        "[超核签到] http_request_debug method=%s url=%s params=%s headers=%s body=%s",
        method.upper(),
        visible_url,
        _text(params or {}),
        _text(headers or {}),
        _text(body) if body is not None else "<none>",
    )
    return visible_url, time.monotonic()


def log_response(
    method: str,
    url: str,
    status: object,
    started: float,
    *,
    body: Any = None,
    headers: Mapping[str, Any] | None = None,
) -> None:
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    logger.info(
        "[超核签到] http_response method=%s url=%s status=%s elapsed_ms=%s",
        method.upper(),
        url,
        status,
        elapsed_ms,
    )
    logger.debug(
        "[超核签到] http_response_debug method=%s url=%s status=%s headers=%s body=%s",
        method.upper(),
        url,
        status,
        _text(headers or {}),
        _text(body) if body is not None else "<none>",
    )


def log_error(method: str, url: str, started: float, error: BaseException) -> None:
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    logger.info(
        "[超核签到] http_response method=%s url=%s status=exception:%s elapsed_ms=%s",
        method.upper(),
        url,
        type(error).__name__,
        elapsed_ms,
    )
