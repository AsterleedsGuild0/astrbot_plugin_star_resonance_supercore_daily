"""Isolated, memory-only QQ QR authorization; never execute remote JavaScript."""

import asyncio
import html
import json
import re
import secrets
import time
from html.parser import HTMLParser
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit

import aiohttp
from yarl import URL

from astrbot.api import logger

from .credentials import CredentialError, verify_owner
from .http_logging import (
    add_session_secrets,
    clear_session_secrets,
    log_error,
    log_request,
    log_response,
    sanitize_log_message,
)
ACTIVITY_APP_ID = "101813972"
BASE_CALLBACK = "https://supercore.qq.com/comm-htdocs/login/qc_redirect.html"
LOGIN_COMPONENT_APP_ID = "716027609"
ACTIVITY_ORIGIN = "https://act.supercore.qq.com"
GRAPH = "https://graph.qq.com"
AUTHORIZE = GRAPH + "/oauth2.0/authorize"
SHOW = GRAPH + "/oauth2.0/show"
LOGIN_JUMP = GRAPH + "/oauth2.0/login_jump"
XLOGIN = "https://xui.ptlogin2.qq.com/cgi-bin/xlogin"
QR_SHOW = "https://xui.ptlogin2.qq.com/ssl/ptqrshow"
QR_POLL = "https://xui.ptlogin2.qq.com/ssl/ptqrlogin"
CHECK_SIG = "https://ssl.ptlogin2.graph.qq.com/check_sig"
EXCHANGE = "https://ams.game.qq.com/ams/userLoginSvr"
ME = GRAPH + "/oauth2.0/me"
CALLBACK_PARAMS = {"parent_domain": ACTIVITY_ORIGIN, "isMiloSDK": "1", "isPc": "1"}
FULL_CALLBACK = BASE_CALLBACK + "?" + urlencode(CALLBACK_PARAMS)
MAX_RESPONSE = 1024 * 1024
MAX_REDIRECTS = 5
MAX_POLLS = 200
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
_STRING = r"(?:\"(?:[^\"\\\r\n]|\\.)*\"|'(?:[^'\\\r\n]|\\.)*')"
_IDENTIFIER = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*"


def hash33(value: str, seed: int = 0) -> int:
    for character in value:
        seed = (seed * 33 + ord(character)) & 0x7FFFFFFF
    return seed


def _literal(value: str) -> str:
    """Decode a JavaScript string literal without evaluating expressions."""
    if not re.fullmatch(_STRING, value):
        raise ValueError
    result = []
    index = 1
    escapes = {
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "b": "\b",
        "f": "\f",
        "v": "\v",
        "\\": "\\",
        "'": "'",
        '"': '"',
        "/": "/",
    }
    while index < len(value) - 1:
        char = value[index]
        index += 1
        if char != "\\":
            result.append(char)
            continue
        char = value[index]
        index += 1
        if char in escapes:
            result.append(escapes[char])
        elif char in ("x", "u"):
            count = 2 if char == "x" else 4
            digits = value[index : index + count]
            if not re.fullmatch(r"[0-9a-fA-F]{" + str(count) + "}", digits):
                raise ValueError
            result.append(chr(int(digits, 16)))
            index += count
        else:
            raise ValueError
    return "".join(result)


def _expression(
    source: str, bindings: dict[str, str], page_query: dict[str, str] | None = None
) -> tuple[str, int]:
    """Decode literal concatenation and two allowlisted data transformations."""
    position = 0
    parts = []
    for _ in range(128):
        match = re.match(
            r"\s*(" + _STRING + r"|\d+|" + _IDENTIFIER + r")", source[position:]
        )
        if not match:
            raise ValueError
        token = match.group(1)
        position += match.end()
        if token == "encodeURIComponent":
            opening = re.match(
                r"\s*\(\s*(" + _STRING + "|" + _IDENTIFIER + r")\s*\)",
                source[position:],
            )
            if not opening:
                raise ValueError
            argument = opening.group(1)
            value = _literal(argument) if argument[0] in "\"'" else bindings[argument]
            parts.append(quote(value, safe="~()*!.'-"))
            position += opening.end()
        elif token == "Q.getParameter" and page_query is not None:
            opening = re.match(r"\s*\(\s*(" + _STRING + r")\s*\)", source[position:])
            if not opening:
                raise ValueError
            parts.append(page_query.get(_literal(opening.group(1)), ""))
            position += opening.end()
            empty_default = re.match(r"""\s*\|\|\s*(?:''|"")""", source[position:])
            if empty_default:
                position += empty_default.end()
        elif token[0] in "\"'":
            parts.append(_literal(token))
        elif token.isdecimal():
            parts.append(token)
        else:
            parts.append(bindings[token])
        operator = re.match(r"\s*\+", source[position:])
        if not operator:
            return "".join(parts), position
        position += operator.end()
    raise ValueError


class _Page(HTMLParser):
    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.sources: list[str] = []
        self.scripts: list[str] = []
        self._in_script = False
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag in ("iframe", "script") and attributes.get("src"):
            self.sources.append(attributes["src"])
        if tag == "script":
            self._in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.scripts.append(data)


def _bindings(
    page: _Page,
    script_index: int | None = None,
    position: int | None = None,
    page_query: dict[str, str] | None = None,
) -> dict[str, str]:
    """Resolve literal bindings visible at an expression, never execute page scripts."""
    inherited: dict[str, str] = {}
    token_pattern = (
        _STRING + r"|//[^\n]*|/\*[\s\S]*?\*/|[{}]|"
        r"(?<![\w$.])(?P<name>" + _IDENTIFIER + r")\s*=\s*(?![=>])"
    )
    for index, script in enumerate(page.scripts):
        if script_index is not None and index > script_index:
            break
        limit = position if index == script_index else None
        scope: list[int] = []
        statements = []
        for token in re.finditer(token_pattern, script):
            if limit is not None and token.start() >= limit:
                break
            if token.group() == "{":
                scope.append(token.start())
            elif token.group() == "}":
                if not scope:
                    raise ValueError
                scope.pop()
            elif token.group("name"):
                statements.append((tuple(scope), token.group("name"), token.end()))
        target_scope = tuple(scope) if limit is not None else ()
        scopes: dict[tuple[int, ...], dict[str, str | None]] = {(): dict(inherited)}
        for owner_scope, key, start in statements:
            if owner_scope != target_scope[: len(owner_scope)]:
                continue
            # The assignment containing the requested expression has not run yet.
            if limit is not None and start >= limit:
                continue
            visible = dict(inherited)
            for depth in range(len(owner_scope) + 1):
                for name, value in scopes.get(owner_scope[:depth], {}).items():
                    if value is None:
                        visible.pop(name, None)
                    else:
                        visible[name] = value
            try:
                value, end = _expression(script[start:], visible, page_query)
                if limit is not None and start + end > limit:
                    continue
                if not re.match(r"\s*[,;\n}]", script[start + end :] + ";"):
                    value = None
            except (ValueError, KeyError):
                value = None
            scopes.setdefault(owner_scope, {})[key] = value
        for depth in range(len(target_scope) + 1):
            for key, value in scopes.get(target_scope[:depth], {}).items():
                if value is None:
                    inherited.pop(key, None)
                else:
                    inherited[key] = value
    return inherited


def _query(url: str) -> dict[str, str]:
    pairs = parse_qsl(urlsplit(url).query, keep_blank_values=True, strict_parsing=True)
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError
    return dict(pairs)


def _endpoint(url: str, allowed: set[str]) -> str:
    if not isinstance(url, str) or re.search(r"[\x00-\x20\x7f\\]", url):
        raise ValueError
    parsed = urlsplit(url)
    endpoint = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    if parsed.fragment or endpoint not in allowed:
        raise ValueError
    return endpoint


def _oauth_component(text: str, page_url: str = SHOW) -> dict[str, str]:
    page = _Page(text)
    page_query = _query(page_url)
    candidates = list(page.sources)
    # Q.ptlogin2 commonly constructs the URL as literal concatenation in a function.
    for script_index, script in enumerate(page.scripts):
        for match in re.finditer(_STRING, script):
            if "xlogin" not in match.group():
                continue
            try:
                bindings = _bindings(page, script_index, match.start(), page_query)
                value, end = _expression(script[match.start() :], bindings, page_query)
                if re.match(r"\s*[,;)}\n]", script[match.start() + end :] + ";"):
                    candidates.append(value)
            except (ValueError, KeyError):
                continue
        # Q.ptlogin2 appends the response URL's client_id after creating its base URL.
        for match in re.finditer(
            r"(?P<target>" + _IDENTIFIER + r")\s*\+=\s*\(\s*"
            r"(?P<fragment>[\"']&pt_3rd_aid=[\"'])",
            script,
        ):
            try:
                bindings = _bindings(page, script_index, match.start(), page_query)
                base = bindings[match.group("target")]
                value, end = _expression(
                    script[match.start("fragment") :], bindings, page_query
                )
                if re.match(r"\s*\)", script[match.start("fragment") + end :]):
                    candidates.append(base + value)
            except (ValueError, KeyError):
                continue
    configurations = []
    for candidate in candidates:
        candidate = html.unescape(candidate)
        if candidate.startswith("//"):
            candidate = "https:" + candidate
        try:
            _endpoint(candidate, {XLOGIN})
            params = _query(candidate)
        except ValueError:
            continue
        if "pt_3rd_aid" in params and params not in configurations:
            configurations.append(params)
    if len(configurations) != 1:
        raise ValueError
    params = configurations[0]
    if (
        params.get("appid") != LOGIN_COMPONENT_APP_ID
        or params.get("pt_3rd_aid") != ACTIVITY_APP_ID
        or params.get("s_url") != LOGIN_JUMP
    ):
        raise ValueError
    if not re.fullmatch(r"\d+", params.get("daid", "")):
        raise ValueError
    allowed = {
        "appid",
        "daid",
        "pt_3rd_aid",
        "s_url",
        "style",
        "target",
        "login_text",
        "hide_title_bar",
        "hide_border",
        "theme",
        "verify_theme",
        "pt_feedback_link",
    }
    return {key: value for key, value in params.items() if key in allowed}


def _login_config(text: str) -> dict[str, str]:
    page = _Page(text)
    result = {}
    for key in (
        "appid",
        "daid",
        "pt_3rd_aid",
        "lang",
        "style",
        "s_url",
        "ptui_version",
        "login_sig",
        "pt_js_version",
    ):
        values = set()
        pattern = r"(?<![\w$])(?:pt\.|g_)?[\"']?" + re.escape(key) + r"[\"']?\s*[:=]\s*"
        for script_index, script in enumerate(page.scripts):
            for match in re.finditer(pattern, script):
                bindings = _bindings(page, script_index, match.start())
                value, end = _expression(script[match.end() :], bindings)
                if not re.match(r"\s*[,;}\n]", script[match.end() + end :] + ";"):
                    raise ValueError
                values.add(value)
        if len(values) > 1:
            raise ValueError
        if values:
            result[key] = values.pop()
    builds = set()
    sources = list(page.sources)
    for script in page.scripts:
        for literal in re.finditer(_STRING, script):
            if not any(
                marker in literal.group()
                for marker in ("c_login_2.js", "qq-web.cdn-go.cn/monorepo/")
            ):
                continue
            try:
                decoded = _literal(literal.group())
            except ValueError:
                continue
            # The loader can provide a literal script tag or a versioned JS base URL.
            sources.append(decoded)
            sources.extend(_Page(decoded).sources)
    for source in sources:
        match = re.fullmatch(
            r"(?:https:)?//qq-web\.cdn-go\.cn/monorepo/([A-Za-z0-9_-]+)/ptlogin/js/(?:c_login_2\.js(?:\?[^#]*)?)?",
            source,
        )
        if match and (not source.endswith("/") or "c_login_2.js" in text):
            builds.add(match.group(1))
    if result.get("pt_js_version"):
        builds.add(result["pt_js_version"])
    if len(builds) != 1:
        raise ValueError
    result["pt_js_version"] = builds.pop()
    if (
        result.get("appid") != LOGIN_COMPONENT_APP_ID
        or result.get("pt_3rd_aid") != ACTIVITY_APP_ID
        or result.get("s_url") != LOGIN_JUMP
    ):
        raise ValueError
    for key in ("appid", "daid", "pt_3rd_aid", "lang", "style", "ptui_version"):
        if not re.fullmatch(r"\d+", result.get(key, "")):
            raise ValueError
    return result


def _scan_callback(text: str) -> list[str]:
    match = re.fullmatch(r"\s*ptuiCB\(\s*(.*?)\s*\)\s*;?\s*", text, re.DOTALL)
    if not match:
        raise ValueError
    rest = match.group(1)
    values = []
    while rest:
        literal = re.match(_STRING, rest)
        if not literal:
            raise ValueError
        values.append(_literal(literal.group()))
        rest = rest[literal.end() :].lstrip()
        if not rest:
            break
        if not rest.startswith(","):
            raise ValueError
        rest = rest[1:].lstrip()
        if not rest:
            raise ValueError
    if len(values) not in (6, 7):
        raise ValueError
    # The official callback accepts an optional extension; it is not login proof.
    return values[:6]


def _json(text: str) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    value = json.loads(text, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError
    return value


def _exchange_json(text: str, callback: str) -> dict:
    """Read JSONP or its empty try/catch wrapper; never execute either form."""
    call = re.escape(callback) + r"\(\s*(.*?)\s*\)\s*;?"
    patterns = (
        r"\s*" + call + r"\s*",
        r"\s*try\s*\{\s*"
        + call
        + r"\s*\}\s*catch\s*\(\s*[A-Za-z_$][\w$]*\s*\)\s*\{\s*\}\s*;?\s*",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, text, re.DOTALL)
        if match:
            try:
                return _json(match.group(1))
            except (ValueError, TypeError):
                break
    raise CredentialError("exchange", stage="exchange_callback")


def _secret(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9._~-]{1,2048}", value
    ):
        raise ValueError
    return value


class QRLogin:
    def __init__(self):
        self._session = None
        self._state = ""
        self._ui = ""
        self._config: dict[str, str] = {}
        self._oauth_url = ""
        self._xlogin_url = ""
        self._started = False
        self._finishing = False
        self._closed = False
        self._session_id = id(self)

    def _track_secrets(self, *values: object) -> None:
        add_session_secrets(self._session_id, values)

    def _track_cookies(self) -> None:
        if self._session is None:
            return
        for cookie in self._session.cookie_jar:
            name = str(cookie.key or "").lower()
            if name not in {"p_uin", "pt2gguin", "superuin"} and not name.startswith("ptnick_"):
                self._track_secrets(cookie.value)

    async def __aenter__(self):
        self._ensure_session()
        return self

    async def __aexit__(self, *args):
        await self.close()

    def _ensure_session(self):
        if self._closed:
            raise CredentialError("scan")
        if self._session is None:
            self._session = aiohttp.ClientSession(
                cookie_jar=aiohttp.CookieJar(),
                timeout=aiohttp.ClientTimeout(total=20),
                headers={"User-Agent": USER_AGENT},
                trust_env=False,
            )

    def _discard(self):
        if self._session is not None:
            self._session.cookie_jar.clear()
        self._config.clear()
        self._state = self._ui = self._oauth_url = self._xlogin_url = ""
        self._started = False

    async def close(self):
        self._closed = True
        self._discard()
        clear_session_secrets(self._session_id)
        if self._session is not None:
            session, self._session = self._session, None
            await session.close()

    def _cookie(self, name: str, url: str) -> str:
        cookie = self._session.cookie_jar.filter_cookies(URL(url)).get(name)
        if cookie is None or not cookie.value:
            raise ValueError
        return cookie.value

    async def _request(
        self,
        method,
        url,
        *,
        category,
        suppress_log_request: bool = False,
        suppress_log_response: bool = False,
        **kwargs,
    ):
        try:
            _endpoint(
                url,
                {
                    AUTHORIZE,
                    SHOW,
                    XLOGIN,
                    QR_SHOW,
                    QR_POLL,
                    CHECK_SIG,
                    LOGIN_JUMP,
                    EXCHANGE,
                    ME,
                },
            )
            visible_url, started = log_request(
                method,
                url,
                params=kwargs.get("params"),
                headers=kwargs.get("headers"),
                body=kwargs.get("json", kwargs.get("data")),
                suppress_debug=suppress_log_request,
            )
            async with self._session.request(
                method, url, allow_redirects=False, **kwargs
            ) as response:
                self._track_cookies()
                if response.status not in {200, 301, 302, 303, 307, 308}:
                    log_response(
                        method,
                        visible_url,
                        response.status,
                        started,
                        headers={"Location": response.headers.get("Location", "")},
                        failed=True,
                    )
                    raise CredentialError("network")
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE:
                        log_response(
                            method,
                            visible_url,
                            response.status,
                            started,
                            headers={"Location": response.headers.get("Location", "")},
                            body=f"<qr auth response bytes>{MAX_RESPONSE}+",
                            failed=True,
                        )
                        raise CredentialError(category, "fallback")
                payload = bytes(body)
                if not suppress_log_response:
                    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
                        body_for_log: object = payload
                    else:
                        try:
                            body_for_log = payload.decode("utf-8")
                        except UnicodeError:
                            body_for_log = payload
                    log_response(
                        method,
                        visible_url,
                        response.status,
                        started,
                        headers={"Location": response.headers.get("Location", "")},
                        body=body_for_log,
                    )
                return (
                    response.status,
                    response.headers.get("Location", ""),
                    payload,
                )
        except CredentialError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as error:
            if "started" in locals():
                log_error(method, visible_url, started, error)
            raise CredentialError("network") from None
        except (ValueError, TypeError, UnicodeError) as error:
            if "started" in locals():
                log_error(method, visible_url, started, error)
            raise CredentialError(category, "fallback") from None
    async def _page(self, url, allowed, final, *, referer=None):
        for _ in range(MAX_REDIRECTS + 1):
            try:
                endpoint = _endpoint(url, allowed)
            except ValueError:
                raise CredentialError("authorization", "fallback") from None
            headers = {"Referer": referer} if referer else {}
            status, location, body = await self._request(
                "GET", url, category="authorization", headers=headers
            )
            if status == 200:
                if endpoint != final:
                    raise CredentialError("authorization", "fallback")
                return url, body.decode("utf-8")
            if not location:
                raise CredentialError("authorization", "fallback")
            url = urljoin(url, location)
        raise CredentialError("authorization", "fallback")

    async def start(self) -> bytes:
        if self._started or self._finishing:
            raise CredentialError("scan")
        try:
            self._ensure_session()
            self._state = secrets.token_urlsafe(32)
            self._ui = secrets.token_urlsafe(16)
            self._track_secrets(self._state)
            url = (
                AUTHORIZE
                + "?"
                + urlencode(
                    {
                        "response_type": "code",
                        "client_id": ACTIVITY_APP_ID,
                        "redirect_uri": FULL_CALLBACK,
                        "state": self._state,
                    }
                )
            )
            self._oauth_url, text = await self._page(url, {AUTHORIZE, SHOW}, SHOW)
            params = _oauth_component(text, self._oauth_url)
            text = ""
            self._xlogin_url = XLOGIN + "?" + urlencode(params)
            status, _, body = await self._request(
                "GET",
                self._xlogin_url,
                category="authorization",
                headers={"Referer": self._oauth_url},
            )
            if status != 200:
                raise CredentialError("authorization", "fallback")
            self._config = _login_config(body.decode("utf-8"))
            body = b""
            if not self._config.get("login_sig"):
                self._config["login_sig"] = self._cookie("pt_login_sig", QR_POLL)
            self._track_secrets(self._config.get("login_sig"))
            config = self._config
            params = {key: config[key] for key in ("appid", "daid", "pt_3rd_aid")}
            params.update(
                {
                    "u1": config["s_url"],
                    "e": "2",
                    "l": "M",
                    "s": "3",
                    "d": "72",
                    "v": "4",
                    "t": str(time.time()),
                }
            )
            status, _, image = await self._request(
                "GET",
                QR_SHOW,
                category="scan",
                params=params,
                headers={"Referer": self._xlogin_url},
            )
            if status != 200 or not image.startswith(b"\x89PNG\r\n\x1a\n"):
                raise CredentialError("scan", "fallback")
            qrsig = self._cookie("qrsig", QR_POLL)
            self._track_secrets(qrsig, str(hash33(qrsig)))
            self._started = True
            return image
        except asyncio.CancelledError:
            await self.close()
            raise
        except CredentialError:
            await self.close()
            raise
        except (ValueError, KeyError, TypeError, UnicodeError):
            await self.close()
            raise CredentialError("authorization", "fallback") from None

    async def _poll(self) -> str:
        config = self._config
        qrsig = self._cookie("qrsig", QR_POLL)
        ptqrtoken = str(hash33(qrsig))
        self._track_secrets(qrsig, ptqrtoken, config.get("login_sig"))
        params = {
            "u1": config["s_url"],
            "aid": config["appid"],
            "daid": config["daid"],
            "pt_3rd_aid": config["pt_3rd_aid"],
            "ptlang": config["lang"],
            "pt_uistyle": config["style"],
            "ptqrtoken": ptqrtoken,
            "login_sig": config["login_sig"],
            "ptredirect": "0",
            "h": "1",
            "t": "1",
            "g": "1",
            "from_ui": "1",
            "js_type": "1",
            "js_ver": config["ptui_version"],
            "pt_js_version": config["pt_js_version"],
            "o1vId": "",
        }
        last_poll_state: str | None = None
        try:
            for _ in range(MAX_POLLS):
                await asyncio.sleep(3)
                params["action"] = "0-0-" + str(int(time.time() * 1000))
                poll_headers = {"Referer": self._xlogin_url}
                visible_url, started = log_request(
                    "GET",
                    QR_POLL,
                    params=params,
                    headers=poll_headers,
                    suppress_debug=True,
                )
                status, _, body = await self._request(
                    "GET",
                    QR_POLL,
                    category="scan",
                    params=params,
                    headers=poll_headers,
                    suppress_log_request=True,
                    suppress_log_response=True,
                )
                if status != 200:
                    raise CredentialError(
                        "scan", "fallback", stage="poll_http", status=status
                    )
                try:
                    text = body.decode("utf-8")
                except UnicodeError:
                    log_response("GET", visible_url, status, started, body=body, failed=True)
                    raise CredentialError(
                        "scan", "fallback", stage="poll_encoding"
                    ) from None
                try:
                    values = _scan_callback(text)
                except ValueError:
                    log_response("GET", visible_url, status, started, body="<invalid ptuiCB>", failed=True)
                    raise CredentialError(
                        "scan", "fallback", stage="poll_callback"
                    ) from None
                if values[2]:
                    try:
                        sig_query = _query(values[2])
                        if sig_query.get("ptsigx"):
                            self._track_secrets(sig_query["ptsigx"])
                    except ValueError:
                        pass
                state_changed = values[0] != last_poll_state
                last_poll_state = values[0]
                if state_changed:
                    log_request("GET", QR_POLL, params=params, headers=poll_headers)
                    log_response("GET", visible_url, status, started, body=text)
                    if values[0] in {"0", "65", "66", "67", "68"}:
                        logger.debug(
                            sanitize_log_message(
                                f"[超核签到] qr_poll status={values[0]}"
                            )
                        )
                if values[0] in {"66", "67"}:
                    continue
                if values[0] == "65":
                    raise CredentialError(
                        "scan", "expired", stage="poll_state", status=values[0]
                    )
                if values[0] != "0":
                    raise CredentialError(
                        "scan", "fallback", stage="poll_state", status=values[0]
                    )
                if not values[2]:
                    raise CredentialError(
                        "scan", "fallback", stage="poll_redirect", status="0"
                    )
                return values[2]
            raise CredentialError("scan", "expired")
        finally:
            params.clear()
    async def _exchange(
        self, owner_qq: str | None = None, *, scope: dict
    ) -> tuple[dict, str]:
        """Keep tickets/response bodies out of the post-exchange coroutine frame."""
        category = "authorization"
        try:
            success = await self._poll()
            _endpoint(success, {CHECK_SIG})
            query = _query(success)
            scanned = query.get("uin", "")
            self._track_secrets(query.get("ptsigx"))
            if not re.fullmatch(r"[1-9]\d{4,11}", scanned) or not query.get("ptsigx"):
                raise CredentialError("identity")
            await self._page(
                success, {CHECK_SIG, LOGIN_JUMP}, LOGIN_JUMP, referer=self._xlogin_url
            )
            identity = self._cookie("p_uin", AUTHORIZE)
            if (
                not re.fullmatch(r"o?\d+", identity)
                or str(int(identity.removeprefix("o"))) != scanned
            ):
                raise CredentialError("identity")
            form = {
                "response_type": "code",
                "client_id": ACTIVITY_APP_ID,
                "redirect_uri": FULL_CALLBACK,
                "state": self._state,
                "scope": "",
                "switch": "",
                "from_ptlogin": "1",
                "src": "1",
                "update_auth": "1",
                "openapi": "1010",
                "auth_time": str(int(time.time() * 1000)),
                "ui": self._ui,
                "g_tk": str(hash33(self._cookie("p_skey", AUTHORIZE), 5381)),
            }
            self._track_secrets(self._cookie("p_skey", AUTHORIZE), form["g_tk"])
            status, callback, _ = await self._request(
                "POST",
                AUTHORIZE,
                category="authorization",
                data=form,
                headers={"Origin": GRAPH, "Referer": self._oauth_url},
            )
            if status != 302:
                raise CredentialError("authorization", "fallback")
            _endpoint(callback, {BASE_CALLBACK})
            callback_query = _query(callback)
            expected = dict(CALLBACK_PARAMS, state=self._state)
            if set(callback_query) != set(expected) | {"code"} or any(
                callback_query.get(key) != value for key, value in expected.items()
            ):
                raise CredentialError("authorization")
            code = _secret(callback_query["code"])
            self._track_secrets(code)
            category = "exchange"
            jsonp_name = "qc_" + secrets.token_hex(12)
            status, _, body = await self._request(
                "GET",
                EXCHANGE,
                category="exchange",
                params={
                    "a": "qcCodeToOpenId",
                    "qc_code": code,
                    "appid": ACTIVITY_APP_ID,
                    "redirect_uri": BASE_CALLBACK,
                    "callback": jsonp_name,
                    "_": str(int(time.time() * 1000)),
                },
                # Referer 必须指向本期活动页，否则换期后会被判定为跨站。
                headers={"Referer": scope["referer"]},
            )
            # Disposal precedes parsing even an unsuccessful exchange response.
            self._discard()
            form.clear()
            query.clear()
            callback_query.clear()
            success = callback = code = identity = ""
            if status != 200:
                raise CredentialError("exchange", stage="exchange_http", status=status)
            result = _exchange_json(body.decode("utf-8"), jsonp_name)
            if type(result.get("iRet")) not in (str, int) or result["iRet"] not in (
                "0",
                0,
            ):
                raise CredentialError(
                    "exchange", stage="exchange_business", status=result.get("iRet")
                )
            token_val = _secret(result.get("access_token"))
            self._track_secrets(token_val)
            return {
                "T-OPENID": _secret(result.get("openid")),
                "T-ACCESS-TOKEN": token_val,
                "T-APPID": ACTIVITY_APP_ID,
                "T-ACCOUNT-TYPE": "qc",
            }, scanned
        except (ValueError, KeyError, TypeError, UnicodeError):
            raise CredentialError(category, "fallback") from None
        finally:
            self._discard()

    async def finish(
        self, owner_qq: str | None = None, *, scope: dict
    ) -> tuple[dict, dict]:
        if not self._started or self._finishing or self._closed:
            raise CredentialError("scan")
        self._finishing = True
        try:
            headers, scanned = await self._exchange(owner_qq, scope=scope)
            status, _, body = await self._request(
                "GET",
                ME,
                category="authorization",
                params={"access_token": headers["T-ACCESS-TOKEN"], "fmt": "json"},
            )
            if status != 200:
                raise CredentialError("authorization")
            result = _json(body.decode("utf-8"))
            if (
                type(result.get("client_id")) not in (str, int)
                or str(result["client_id"]) != ACTIVITY_APP_ID
                or result.get("openid") != headers["T-OPENID"]
            ):
                raise CredentialError("authorization")
            metadata = await verify_owner(
                headers, None, scanned_qq=scanned, client=self._session, scope=scope
            )
            if owner_qq is None or metadata.get("owner_qq") == owner_qq:
                metadata.pop("owner_qq", None)
            return headers, metadata
        except (ValueError, KeyError, TypeError, UnicodeError):
            raise CredentialError("authorization", "fallback") from None
        finally:
            await self.close()


WX_APP_ID = "wxfa0c35392d06b82f"
WX_QRCONNECT = "https://open.weixin.qq.com/connect/qrconnect"
WX_QRCODE_PREFIX = "https://open.weixin.qq.com/connect/qrcode/"
WX_POLL = "https://lp.open.weixin.qq.com/connect/l/qrconnect"
WX_CODE_EXCHANGE = "https://apps.game.qq.com/ams/ame/codeToOpenId.php"
WX_ORIGINAL_URL = "https://df.qq.com/cp/record202410ver/"
WX_REFERER = "https://df.qq.com/"
WX_REDIRECT_URI = (
    "https://iu.qq.com/comm-htdocs/login/milosdk/wx_pc_redirect.html?"
    + urlencode(
        {
            "appid": WX_APP_ID,
            "sServiceType": "undefined",
            "originalUrl": WX_ORIGINAL_URL,
            "oriOrigin": "https://df.qq.com",
        }
    )
)


def _wx_qr_uuid(text: str) -> str:
    match = re.search(r'/connect/qrcode/([A-Za-z0-9_-]{8,64})(?=[\s"\'<>])', text)
    if not match:
        raise ValueError
    return match.group(1)


def _wx_poll_callback(text: str) -> tuple[str, str]:
    err_match = re.search(r"window\.wx_errcode\s*=\s*(\d+)\s*;", text)
    code_match = re.search(
        r"window\.wx_code\s*=\s*['\"]([^'\"]*)['\"]\s*;", text
    )
    if not err_match or not code_match:
        raise ValueError
    return err_match.group(1), code_match.group(1)


class WeChatQRLogin:
    def __init__(self):
        self._session = None
        self._uuid = ""
        self._qr_page_url = ""
        self._started = False
        self._finishing = False
        self._closed = False
        self._session_id = id(self)

    def _track_secrets(self, *values: object) -> None:
        add_session_secrets(self._session_id, values)

    async def __aenter__(self):
        self._ensure_session()
        return self

    async def __aexit__(self, *args):
        await self.close()

    def _ensure_session(self):
        if self._closed:
            raise CredentialError("scan")
        if self._session is None:
            self._session = aiohttp.ClientSession(
                cookie_jar=aiohttp.DummyCookieJar(),
                timeout=aiohttp.ClientTimeout(total=25),
                headers={"User-Agent": USER_AGENT},
                trust_env=False,
            )

    def _discard(self):
        self._uuid = ""
        self._qr_page_url = ""
        self._started = False

    async def close(self):
        self._closed = True
        self._discard()
        clear_session_secrets(self._session_id)
        if self._session is not None:
            session, self._session = self._session, None
            await session.close()

    async def _request(
        self,
        method: str,
        url: str,
        *,
        category: str,
        allowed_endpoints: set[str],
        suppress_log_request: bool = False,
        suppress_log_response: bool = False,
        **kwargs,
    ) -> tuple[int, bytes]:
        try:
            _endpoint(url, allowed_endpoints)
            visible_url, started = log_request(
                method,
                url,
                params=kwargs.get("params"),
                headers=kwargs.get("headers"),
                body=kwargs.get("json", kwargs.get("data")),
                suppress_debug=suppress_log_request,
            )
            async with self._session.request(
                method, url, allow_redirects=False, **kwargs
            ) as response:
                if response.status != 200:
                    log_response(
                        method,
                        visible_url,
                        response.status,
                        started,
                        failed=True,
                    )
                    raise CredentialError("network")
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE:
                        log_response(
                            method,
                            visible_url,
                            response.status,
                            started,
                            body=f"<wx qr response bytes>{MAX_RESPONSE}+",
                            failed=True,
                        )
                        raise CredentialError(category, "fallback")
                payload = bytes(body)
                if not suppress_log_response:
                    if payload.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                        body_for_log: object = payload
                    else:
                        try:
                            body_for_log = payload.decode("utf-8")
                        except UnicodeError:
                            body_for_log = payload
                    log_response(
                        method,
                        visible_url,
                        response.status,
                        started,
                        body=body_for_log,
                    )
                return response.status, payload
        except CredentialError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as error:
            if "started" in locals():
                log_error(method, visible_url, started, error)
            raise CredentialError("network") from None
        except (ValueError, TypeError, UnicodeError) as error:
            if "started" in locals():
                log_error(method, visible_url, started, error)
            raise CredentialError(category, "fallback") from None

    async def start(self) -> bytes:
        if self._started or self._finishing:
            raise CredentialError("scan")
        try:
            self._ensure_session()
            state = secrets.token_hex(8)
            self._track_secrets(state)
            params = {
                "appid": WX_APP_ID,
                "scope": "snsapi_login",
                "redirect_uri": WX_REDIRECT_URI,
                "state": state,
                "login_type": "jssdk",
                "self_redirect": "true",
                "ts": str(int(time.time() * 1000)),
                "style": "black",
            }
            self._qr_page_url = WX_QRCONNECT + "?" + urlencode(params)
            _, body = await self._request(
                "GET",
                WX_QRCONNECT,
                category="authorization",
                allowed_endpoints={WX_QRCONNECT},
                params=params,
                headers={"Referer": WX_REFERER},
                suppress_log_response=True,
            )
            uuid_val = _wx_qr_uuid(body.decode("utf-8"))
            body = b""
            self._uuid = uuid_val
            self._track_secrets(uuid_val)
            qr_url = WX_QRCODE_PREFIX + uuid_val
            _, image = await self._request(
                "GET",
                qr_url,
                category="scan",
                allowed_endpoints={qr_url},
                headers={"Referer": self._qr_page_url},
            )
            if not image.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                raise CredentialError("scan", "fallback")
            self._started = True
            return image
        except asyncio.CancelledError:
            await self.close()
            raise
        except CredentialError:
            await self.close()
            raise
        except (ValueError, KeyError, TypeError, UnicodeError):
            await self.close()
            raise CredentialError("authorization", "fallback") from None

    async def _poll(self) -> str:
        uuid_val = self._uuid
        if not uuid_val:
            raise CredentialError("scan")
        self._track_secrets(uuid_val)
        params = {"uuid": uuid_val}
        last_poll_state: str | None = None
        try:
            for _ in range(MAX_POLLS):
                await asyncio.sleep(2)
                params["_"] = str(int(time.time() * 1000))
                poll_headers = {"Referer": self._qr_page_url}
                visible_url, started = log_request(
                    "GET",
                    WX_POLL,
                    params=params,
                    headers=poll_headers,
                    suppress_debug=True,
                )
                status, body = await self._request(
                    "GET",
                    WX_POLL,
                    category="scan",
                    allowed_endpoints={WX_POLL},
                    params=params,
                    headers=poll_headers,
                    suppress_log_request=True,
                    suppress_log_response=True,
                )
                try:
                    text = body.decode("utf-8")
                except UnicodeError:
                    log_response("GET", visible_url, status, started, body=body, failed=True)
                    raise CredentialError(
                        "scan", "fallback", stage="poll_encoding"
                    ) from None
                try:
                    errcode, wx_code = _wx_poll_callback(text)
                except ValueError:
                    log_response(
                        "GET", visible_url, status, started, body="<invalid wx_poll>", failed=True
                    )
                    raise CredentialError(
                        "scan", "fallback", stage="poll_callback"
                    ) from None
                if wx_code:
                    self._track_secrets(wx_code)
                state_changed = errcode != last_poll_state
                last_poll_state = errcode
                if state_changed:
                    log_request("GET", WX_POLL, params=params, headers=poll_headers)
                    log_response("GET", visible_url, status, started, body=text)
                    if errcode in {"402", "403", "404", "405", "408"}:
                        logger.debug(
                            sanitize_log_message(
                                f"[超核签到] wx_qr_poll status={errcode}"
                            )
                        )
                if errcode in {"408", "404"}:
                    continue
                if errcode == "402":
                    raise CredentialError(
                        "scan", "expired", stage="poll_state", status=errcode
                    )
                if errcode != "405":
                    raise CredentialError(
                        "scan", "fallback", stage="poll_state", status=errcode
                    )
                if not wx_code:
                    raise CredentialError(
                        "scan", "fallback", stage="poll_redirect", status="405"
                    )
                return _secret(wx_code)
            raise CredentialError("scan", "expired")
        finally:
            params.clear()

    async def _exchange(self) -> tuple[dict, str, str]:
        category = "authorization"
        try:
            code = await self._poll()
            self._track_secrets(code)
            category = "exchange"
            params = {
                "callback": "",
                "appid": WX_APP_ID,
                "wxcode": code,
                "originalUrl": WX_ORIGINAL_URL,
                "wxcodedomain": "iu.qq.com",
                "acctype": "wx",
                "sServiceType": "undefined",
                "_": str(int(time.time() * 1000)),
            }
            status, body = await self._request(
                "GET",
                WX_CODE_EXCHANGE,
                category="exchange",
                allowed_endpoints={WX_CODE_EXCHANGE},
                params=params,
                headers={"Referer": WX_REFERER},
                suppress_log_response=True,
            )
            self._discard()
            params.clear()
            code = ""
            if status != 200:
                raise CredentialError("exchange", stage="exchange_http", status=status)
            outer = _json(body.decode("utf-8"))
            if type(outer.get("iRet")) not in (str, int) or outer["iRet"] not in (
                "0",
                0,
            ):
                raise CredentialError(
                    "exchange", stage="exchange_business", status=outer.get("iRet")
                )
            raw_msg = outer.get("sMsg")
            inner = _json(raw_msg) if isinstance(raw_msg, str) else raw_msg
            if not isinstance(inner, dict):
                raise CredentialError("exchange", stage="exchange_callback")
            access_token = _secret(inner.get("access_token"))
            refresh_token = _secret(inner.get("refresh_token"))
            openid = _secret(inner.get("openid"))
            if not re.fullmatch(r"[A-Za-z0-9_-]{28}", openid) or openid.isdigit():
                raise CredentialError("identity")
            self._track_secrets(access_token, refresh_token)
            return (
                {
                    "T-OPENID": openid,
                    "T-ACCESS-TOKEN": access_token,
                    "T-APPID": WX_APP_ID,
                    "T-ACCOUNT-TYPE": "wx",
                },
                openid,
                refresh_token,
            )
        except (ValueError, KeyError, TypeError, UnicodeError):
            raise CredentialError(category, "fallback") from None
        finally:
            self._discard()

    async def finish(
        self, owner_qq: str | None = None, *, scope: dict
    ) -> tuple[dict, dict]:
        if not self._started or self._finishing or self._closed:
            raise CredentialError("scan")
        self._finishing = True
        try:
            headers, scanned_openid, refresh_token = await self._exchange()
            metadata = await verify_owner(
                headers,
                None,
                scanned_qq=scanned_openid,
                client=self._session,
                scope=scope,
            )
            metadata["refresh_token"] = refresh_token
            if owner_qq is not None and metadata.get("owner_qq") == owner_qq:
                metadata.pop("owner_qq", None)
            return headers, metadata
        except (ValueError, KeyError, TypeError, UnicodeError):
            raise CredentialError("authorization", "fallback") from None
        finally:
            await self.close()
