from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from threading import RLock
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from astrbot.api import logger

_REDACTED = "[REDACTED]"
_MAX_TEXT = 16000
_SENSITIVE_KEY = re.compile(
    r"(?:"
    r"^t-access-token$"
    r"|access[_-]?token"
    r"|refresh[_-]?token"
    r"|^authorization$"
    r"|(?:^|[_-])cookie$"
    r"|password"
    r"|secret"
    r"|ticket"
    r"|qrsig"
    r"|ptqrtoken"
    r"|login[_-]?sig"
    r"|pt_login_sig"
    r"|ptsigx"
    r"|g[_-]?tk"
    r"|qc[_-]?code"
    r"|wx[_-]?code"
    r"|(?:^|[_-])uuid$"
    r"|p_skey"
    r"|p_skey_forbid"
    r"|(?<![A-Za-z0-9_])skey"
    r"|pt4_token"
    r"|supertoken"
    r"|superkey"
    r"|pt_oauth_token"
    r"|airkey"
    r"|pt_local_token"
    r"|pt_guid_sig"
    r"|ptcz"
    r"|uikey"
    r"|^etk$"
    r"|^rk$"
    r"|(?:^|[_-])code$"
    r"|(?:^|[_-])state$"
    r"|(?:^|[_-])sig$"
    r")",
    re.IGNORECASE,
)
_SENSITIVE_TEXT = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"(?P<key_quote>(?:\\?[\"'])?)"
    r"(?P<key>"
    r"(?:window\.)?wx_code|wxcode|uuid|refresh[_-]?token|"
    r"t-access-token|access[_-]?token|authorization|set-cookie|cookie|password|secret|ticket|"
    r"qrsig|ptqrtoken|login[_-]?sig|pt_login_sig|ptsigx|g[_-]?tk|qc[_-]?code|"
    r"p_skey_forbid|p_skey|skey|pt4_token|supertoken|superkey|pt_oauth_token|airkey|"
    r"pt_local_token|pt_guid_sig|ptcz|uikey|etk|rk|code|state|sig"
    r")"
    r"(?P=key_quote)"
    r"(?P<separator>\s*[:=]\s*)"
    r"(?P<quote>(?:\\?[\"'])?)"
    r"(?P<value>[^\s,&\"'\\`});]+)",
    re.IGNORECASE,
)
_EMBEDDED_URL = re.compile(r"https?://[^\s\"'<>`\\),;]+", re.IGNORECASE)
_WX_QRCODE_PATH = re.compile(
    r"(/connect/qrcode/)(?!\[REDACTED\])([A-Za-z0-9_-]{4,64})",
    re.IGNORECASE,
)
_JSONP_CALL = re.compile(
    r"^(?P<prefix>\s*(?:try\s*\{\s*)?[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*\(\s*)"
    r"(?P<payload>\{[\s\S]*\}|\[[\s\S]*\])"
    r"(?P<suffix>\s*\)\s*;?(?:\s*\}\s*catch\s*\(\s*[A-Za-z_$][\w$]*\s*\)\s*\{\s*\}\s*;?)?\s*)$"
)
_PTUICB_CALL = re.compile(r"^\s*ptuiCB\((?P<args>[\s\S]*)\)\s*;?\s*$")
_COOKIE_PAIR = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*=\s*(.*)\s*$")
_CONTROL_CHARS = re.compile(r"[\r\n\t]+")
_VALUE_LOCK = RLock()
_CREDENTIAL_SOURCES: list[Callable[[], Iterable[str]]] = []
_SESSION_SECRETS: dict[int, set[str]] = {}


def register_secret_source(source: Callable[[], Iterable[str]]) -> None:
    with _VALUE_LOCK:
        if source not in _CREDENTIAL_SOURCES:
            _CREDENTIAL_SOURCES.append(source)


def unregister_secret_source(source: Callable[[], Iterable[str]]) -> None:
    with _VALUE_LOCK:
        if source in _CREDENTIAL_SOURCES:
            _CREDENTIAL_SOURCES.remove(source)


def add_session_secrets(session_id: int, values: Iterable[object]) -> None:
    cleaned = {
        str(item)
        for item in values
        if isinstance(item, (str, int)) and len(str(item).strip()) >= 4
    }
    if not cleaned:
        return
    with _VALUE_LOCK:
        bucket = _SESSION_SECRETS.setdefault(session_id, set())
        bucket.update(cleaned)


def clear_session_secrets(session_id: int) -> None:
    with _VALUE_LOCK:
        _SESSION_SECRETS.pop(session_id, None)


def _active_secret_values() -> list[str]:
    values: set[str] = set()
    with _VALUE_LOCK:
        sources = list(_CREDENTIAL_SOURCES)
        for bucket in _SESSION_SECRETS.values():
            values.update(bucket)
    for source in sources:
        try:
            for item in source():
                if isinstance(item, str) and len(item.strip()) >= 4:
                    values.add(item)
        except Exception:
            continue
    return sorted(values, key=len, reverse=True)


def _replace_known_secret_values(text: str) -> str:
    if not text:
        return text
    for secret in _active_secret_values():
        if secret and secret in text:
            text = text.replace(secret, _REDACTED)
            encoded = urlencode([("k", secret)])[2:]
            if encoded and encoded != secret and encoded in text:
                text = text.replace(encoded, _REDACTED)
    return text


def _sensitive_key(key: object) -> bool:
    text = str(key).strip()
    if not text:
        return False
    lower = text.lower()
    if lower in {
        "t-openid",
        "t-appid",
        "t-account-type",
        "openid",
        "gameopenid",
        "game_open_id",
        "gamegopenid",
        "game_gopen_id",
        "game_app_id",
        "role_id",
        "roleid",
        "rolename",
        "role_name",
        "uid",
        "uin",
        "p_uin",
        "pt2gguin",
        "superuin",
        "game_code",
        "errcode",
        "err_code",
        "status_code",
    }:
        return False
    return bool(_SENSITIVE_KEY.search(text))


def _redact_cookie_string(value: str) -> str | None:
    if ";" not in value and not _COOKIE_PAIR.match(value):
        return None
    parts = value.split(";")
    parsed_pairs: list[str] = []
    matched_cookie = False
    for part in parts:
        stripped = part.strip()
        if not stripped:
            continue
        match = _COOKIE_PAIR.match(stripped)
        if not match:
            if stripped.lower() in {"httponly", "secure"} or stripped.lower().startswith(
                ("path=", "domain=", "samesite=", "max-age=", "expires=")
            ):
                parsed_pairs.append(stripped)
                continue
            return None
        ck_name, ck_val = match.group(1), match.group(2)
        if _sensitive_key(ck_name):
            matched_cookie = True
            parsed_pairs.append(f"{ck_name}={_REDACTED}")
        else:
            redacted_val = _redact_value(ck_val) if ck_val else ck_val
            if redacted_val != ck_val:
                matched_cookie = True
            parsed_pairs.append(f"{ck_name}={redacted_val}")
    if not matched_cookie and len(parts) < 2:
        return None
    return "; ".join(parsed_pairs)


def _redact_regex(value: str) -> str:
    redacted = _WX_QRCODE_PATH.sub(rf"\1{_REDACTED}", value)
    return _SENSITIVE_TEXT.sub(
        lambda match: (
            f"{match.group('key_quote')}{match.group('key')}{match.group('key_quote')}"
            f"{match.group('separator')}{match.group('quote')}{_REDACTED}"
        ),
        redacted,
    )


def _redact_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if not parsed.scheme or not parsed.netloc:
            return _redact_regex(value)
        path = _WX_QRCODE_PATH.sub(rf"\1{_REDACTED}", parsed.path)
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        query = urlencode(
            [
                (
                    key,
                    _REDACTED
                    if _sensitive_key(key)
                    else _replace_known_secret_values(str(sanitize(item, key=key))),
                )
                for key, item in pairs
            ]
        )
        return urlunsplit((parsed.scheme, parsed.netloc, path, query, ""))
    except (TypeError, ValueError):
        return _redact_regex(value)

def _redact_embedded_urls(value: str) -> str:
    return _EMBEDDED_URL.sub(lambda match: _redact_url(match.group(0)), value)


def _redact_json_string(value: str) -> str | None:
    stripped = value.strip()
    if len(stripped) >= 2 and (
        (stripped[0] == "{" and stripped[-1] == "}")
        or (stripped[0] == "[" and stripped[-1] == "]")
    ):
        try:
            parsed = json.loads(stripped)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, (Mapping, list)):
            sanitized = sanitize(parsed)
            return json.dumps(sanitized, ensure_ascii=False, separators=(",", ":"), default=str)
    jsonp = _JSONP_CALL.match(value)
    if jsonp:
        try:
            parsed = json.loads(jsonp.group("payload"))
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, (Mapping, list)):
            sanitized = sanitize(parsed)
            dumped = json.dumps(
                sanitized, ensure_ascii=False, separators=(",", ":"), default=str
            )
            return f"{jsonp.group('prefix')}{dumped}{jsonp.group('suffix')}"
    return None


def _redact_value(value: str) -> str:
    if not value:
        return value
    if value.startswith(("http://", "https://")):
        return _replace_known_secret_values(_redact_url(value))
    json_redacted = _redact_json_string(value)
    if json_redacted is not None:
        return _replace_known_secret_values(json_redacted)
    if _PTUICB_CALL.match(value):
        with_urls = _redact_embedded_urls(value)
        return _replace_known_secret_values(_redact_regex(with_urls))
    cookie_redacted = _redact_cookie_string(value)
    if cookie_redacted is not None:
        return _replace_known_secret_values(cookie_redacted)
    with_urls = _redact_embedded_urls(value)
    return _replace_known_secret_values(_redact_regex(with_urls))


def sanitize(value: Any, *, key: object | None = None) -> Any:
    """Return a bounded, JSON-friendly value with authentication secrets removed."""
    if key is not None:
        key_str = str(key).strip().lower()
        if key_str in {"cookie", "set-cookie"} and isinstance(value, str):
            cookie_redacted = _redact_cookie_string(value)
            if cookie_redacted is not None:
                return cookie_redacted
            return _REDACTED
        if _sensitive_key(key):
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


def sanitize_log_message(message: str) -> str:
    """Single exit sanitizer for both PluginLogBuffer and AstrBot logger records."""
    cleaned = _CONTROL_CHARS.sub(" ", str(message)).strip()
    cleaned = _redact_embedded_urls(cleaned)
    cleaned = _redact_regex(cleaned)
    return _replace_known_secret_values(cleaned)


def _text(value: Any) -> str:
    safe = sanitize(value)
    if isinstance(safe, str):
        result = _replace_known_secret_values(safe)
    else:
        try:
            result = json.dumps(safe, ensure_ascii=False, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            result = repr(safe)
        result = _replace_known_secret_values(result)
    return result[:_MAX_TEXT] + ("…" if len(result) > _MAX_TEXT else "")


def request_url(url: str, params: Mapping[str, Any] | None = None) -> str:
    if not params:
        return _replace_known_secret_values(_redact_url(url))
    try:
        parsed = urlsplit(url)
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        for key, value in params.items():
            if isinstance(value, (list, tuple)):
                pairs.extend((str(key), str(item)) for item in value)
            else:
                pairs.append((str(key), str(value)))
        combined = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(pairs), ""))
        return _replace_known_secret_values(_redact_url(combined))
    except (TypeError, ValueError):
        return _replace_known_secret_values(_redact_url(url))


def _host_and_path(url: str) -> str:
    try:
        parsed = urlsplit(url)
        if parsed.scheme and parsed.netloc:
            path = _WX_QRCODE_PATH.sub(rf"\1{_REDACTED}", parsed.path)
            return f"{parsed.scheme}://{parsed.netloc}{path}"
    except ValueError:
        pass
    return _WX_QRCODE_PATH.sub(rf"\1{_REDACTED}", url.split("?", 1)[0])


def _extract_flow_id(
    url: str,
    params: Mapping[str, Any] | None = None,
    body: Any = None,
) -> str | None:
    if isinstance(params, Mapping):
        for key in ("flowId", "flow_id"):
            if params.get(key) not in (None, ""):
                return str(params[key])
    if isinstance(body, Mapping):
        for key in ("flow_id", "flowId"):
            if body.get(key) not in (None, ""):
                return str(body[key])
    try:
        for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True):
            if key in ("flowId", "flow_id") and value:
                return value
    except ValueError:
        pass
    return None


def _extract_codes(body: Any) -> dict[str, Any]:
    payload: Any = body
    if isinstance(payload, str):
        stripped = payload.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                payload = json.loads(stripped)
            except (TypeError, ValueError):
                payload = None
        else:
            jsonp = _JSONP_CALL.match(payload)
            if jsonp:
                try:
                    payload = json.loads(jsonp.group("payload"))
                except (TypeError, ValueError):
                    payload = None
    if not isinstance(payload, Mapping):
        return {}
    codes: dict[str, Any] = {}
    if "ret" in payload:
        codes["ret"] = payload.get("ret")
    elif "iRet" in payload:
        codes["ret"] = payload.get("iRet")
    inner = payload.get("data")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except (TypeError, ValueError):
            inner = None
    if isinstance(inner, Mapping):
        for src, dst in (("ret", "biz_ret"), ("status", "biz_status"), ("errCode", "err_code")):
            if src in inner and inner.get(src) is not None:
                codes[dst] = inner.get(src)
    return codes


def _is_non_zero_code(value: Any) -> bool:
    if value is None:
        return False
    return str(value) != "0"


def _is_failure_response(status: object, codes: Mapping[str, Any], *, failed: bool = False) -> bool:
    if failed:
        return True
    if not isinstance(status, int) or not (200 <= status < 400):
        return True
    return any(_is_non_zero_code(codes.get(key)) for key in ("ret", "biz_ret", "biz_status", "err_code"))


def _format_summary(
    method: str,
    url: str,
    *,
    flow_id: str | None = None,
    status: object | None = None,
    codes: Mapping[str, Any] | None = None,
    elapsed_ms: float | None = None,
) -> str:
    parts = [f"method={method.upper()}", f"url={_host_and_path(url)}"]
    if flow_id is not None:
        parts.append(f"flow_id={flow_id}")
    if status is not None:
        parts.append(f"status={status}")
    if codes:
        for key in ("ret", "biz_ret", "biz_status", "err_code"):
            if key in codes and codes[key] is not None:
                parts.append(f"{key}={codes[key]}")
    if elapsed_ms is not None:
        parts.append(f"elapsed_ms={elapsed_ms}")
    return " ".join(parts)


def log_request(
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    headers: Mapping[str, Any] | None = None,
    body: Any = None,
    flow_id: int | str | None = None,
    suppress_debug: bool = False,
) -> tuple[str, float]:
    """Log diagnostic request inputs at DEBUG only, with secrets redacted."""
    visible_url = request_url(url, params)
    resolved_flow = str(flow_id) if flow_id is not None else _extract_flow_id(url, params, body)
    if not suppress_debug:
        summary = _format_summary(method, visible_url, flow_id=resolved_flow)
        logger.debug(
            sanitize_log_message(
                f"[超核签到] http_request_debug {summary} full_url={visible_url} "
                f"params={_text(params or {})} headers={_text(headers or {})} "
                f"body={_text(body) if body is not None else '<none>'}"
            )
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
    flow_id: int | str | None = None,
    failed: bool = False,
    suppress_debug: bool = False,
) -> None:
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    resolved_flow = str(flow_id) if flow_id is not None else _extract_flow_id(url, None, body)
    codes = _extract_codes(body)
    summary = _format_summary(
        method,
        url,
        flow_id=resolved_flow,
        status=status,
        codes=codes,
        elapsed_ms=elapsed_ms,
    )
    if _is_failure_response(status, codes, failed=failed):
        logger.info(sanitize_log_message(f"[超核签到] http_response {summary}"))
    if not suppress_debug:
        logger.debug(
            sanitize_log_message(
                f"[超核签到] http_response_debug {summary} full_url={url} "
                f"headers={_text(headers or {})} "
                f"body={_text(body) if body is not None else '<none>'}"
            )
        )


def log_error(
    method: str,
    url: str,
    started: float,
    error: BaseException,
    *,
    flow_id: int | str | None = None,
) -> None:
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    resolved_flow = str(flow_id) if flow_id is not None else _extract_flow_id(url)
    detail = sanitize_log_message(str(error))
    status = f"exception:{type(error).__name__}"
    summary = _format_summary(
        method,
        url,
        flow_id=resolved_flow,
        status=status,
        elapsed_ms=elapsed_ms,
    )
    if detail:
        logger.info(sanitize_log_message(f"[超核签到] http_response {summary} error={detail}"))
    else:
        logger.info(sanitize_log_message(f"[超核签到] http_response {summary}"))
