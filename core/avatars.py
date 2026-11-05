"""Bounded, allowlisted avatar embedding; renderers never fetch remote images."""

from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import socket
import warnings
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import aiohttp
from PIL import Image, UnidentifiedImageError

from .http_logging import log_error, log_request, log_response

_HOSTS = frozenset(
    {
        "q1.qlogo.cn",
        "q2.qlogo.cn",
        "q.qlogo.cn",
        "thirdqq.qlogo.cn",
        "p.qlogo.cn",
        "wx.qlogo.cn",
        "thirdwx.qlogo.cn",
    }
)
_MAX_BYTES = 512 * 1024
_MAX_PIXELS = 2048 * 2048


def _safe_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in _HOSTS:
            return None
        if parsed.username or parsed.password or parsed.port not in {None, 80, 443}:
            return None
        # Only the known QQ avatar endpoint needs query parameters. Never forward
        # arbitrary activity URLs, credentials, fragments, or application cookies.
        query = ""
        if parsed.path == "/g" and parsed.hostname in {
            "q1.qlogo.cn",
            "q2.qlogo.cn",
            "q.qlogo.cn",
        }:
            values = parse_qs(parsed.query)
            qq = values.get("nk", [""])[0]
            if not qq.isascii() or not qq.isdigit() or len(qq) > 20:
                return None
            query = urlencode({"b": "qq", "nk": qq, "s": "100"})
        return urlunsplit(("https", parsed.hostname, parsed.path, query, ""))
    except ValueError:
        return None


class _PublicResolver(aiohttp.abc.AbstractResolver):
    """Reject private DNS answers before aiohttp connects (including rebinding)."""

    def __init__(self):
        self.resolver = aiohttp.resolver.DefaultResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        if host not in _HOSTS:
            raise OSError("Avatar host rejected")
        answers = await self.resolver.resolve(host, port, family)
        if not answers or any(
            not ipaddress.ip_address(answer["host"]).is_global for answer in answers
        ):
            raise OSError("Avatar address rejected")
        return answers

    async def close(self):
        await self.resolver.close()


def _image_data(payload: bytes, mime: str) -> str | None:
    allowed = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
    if mime not in allowed or not payload:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(payload)) as image:
                if (
                    image.format != allowed[mime]
                    or image.width * image.height > _MAX_PIXELS
                ):
                    return None
                image.verify()
            with Image.open(io.BytesIO(payload)) as image:
                image.load()
                image.thumbnail((128, 128))
                output = io.BytesIO()
                image.convert("RGB").save(output, format="JPEG", quality=85)
        return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode(
            "ascii"
        )
    except (
        OSError,
        ValueError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        return None


async def _download(session: aiohttp.ClientSession, url: str) -> str | None:
    visible_url, started = log_request("GET", url)
    try:
        async with session.get(url, allow_redirects=False) as response:
            mime = (
                response.headers.get("Content-Type", "")
                .split(";", 1)[0]
                .strip()
                .lower()
            )
            if response.status != 200 or mime not in {
                "image/jpeg",
                "image/png",
                "image/webp",
            }:
                log_response("GET", visible_url, response.status, started, failed=True)
                return None
            if (
                response.content_length is not None
                and response.content_length > _MAX_BYTES
            ):
                log_response(
                    "GET", visible_url, response.status, started, body="<image too large>", failed=True
                )
                return None
            payload = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                if len(payload) + len(chunk) > _MAX_BYTES:
                    log_response(
                        "GET", visible_url, response.status, started, body="<image too large>", failed=True
                    )
                    return None
                payload.extend(chunk)
            if (
                response.content_length is not None
                and len(payload) != response.content_length
            ):
                log_response(
                    "GET", visible_url, response.status, started, body="<incomplete image>", failed=True
                )
                return None
            result = await asyncio.to_thread(_image_data, bytes(payload), mime)
            log_response(
                "GET",
                visible_url,
                response.status,
                started,
                body=bytes(payload),
                failed=result is None,
            )
            return result
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as error:
        log_error("GET", visible_url, started, error)
        return None


async def embed_card_avatars(data: dict) -> dict:
    """Copy data, embedding at most five members' activity/group avatars.

    Ten unique allowlisted requests maximum, no redirects/proxy/cookies, 3 seconds
    each and 4 seconds overall. Invalid images fall back to the name initial.
    Caller data is never mutated; preexisting data URIs are not trusted.
    """
    result = {
        **data,
        "members": [{**row} for row in data.get("members", [])],
        "gift_claimers": [{**row} for row in data.get("gift_claimers", [])],
        "tiers": [
            {
                **tier,
                "claimers": [{**row} for row in tier.get("claimers", [])],
            }
            for tier in data.get("tiers", [])
        ],
    }
    urls = {}
    for index, member in enumerate(result["members"]):
        for field in ("activity_avatar", "group_avatar"):
            url = _safe_url(member.pop(field, None)) if index < 5 else None
            member[field + "_data"] = ""
            if url:
                urls.setdefault(url, []).append((member, field + "_data"))
    claimer_lists = [
        result["gift_claimers"],
        *(tier["claimers"] for tier in result["tiers"]),
    ]
    for claimers in claimer_lists:
        for index, claimer in enumerate(claimers):
            url = _safe_url(claimer.pop("avatar", None)) if index < 5 else None
            claimer["avatar_data"] = ""
            if url:
                urls.setdefault(url, []).append((claimer, "avatar_data"))
    if not urls:
        return result
    connector = aiohttp.TCPConnector(resolver=_PublicResolver(), limit=5)
    async with aiohttp.ClientSession(
        connector=connector,
        timeout=aiohttp.ClientTimeout(total=3),
        trust_env=False,
        cookie_jar=aiohttp.DummyCookieJar(),
    ) as session:

        async def embed(url, targets):
            image = await _download(session, url)
            if image:
                for member, field in targets:
                    member[field] = image

        try:
            await asyncio.wait_for(
                asyncio.gather(*(embed(url, targets) for url, targets in urls.items())),
                timeout=4,
            )
        except asyncio.TimeoutError:
            pass
    return result
