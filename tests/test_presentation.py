import asyncio
import base64
import io
import socket
from pathlib import Path

import pytest
from PIL import Image

from core import avatars, rewards


def image_bytes(fmt="PNG", size=(16, 16)):
    output = io.BytesIO()
    Image.new("RGB", size, "#5384b5").save(output, format=fmt)
    return output.getvalue()


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/avatar",
        "https://q1.qlogo.cn.example.org/g",
        "file:///etc/passwd",
        "data:image/png;base64,AA==",
        "https://q1.qlogo.cn:8443/g",
        "https://user:password@q1.qlogo.cn/g",
        "https://q1.qlogo.cn/g?nk=not-a-number",
    ],
)
def test_avatar_rejects_non_allowlisted_urls(url):
    assert avatars._safe_url(url) is None


def test_avatar_query_is_bounded_to_known_qq_endpoint():
    assert (
        avatars._safe_url("http://q1.qlogo.cn/g?nk=1001&token=secret#private")
        == "https://q1.qlogo.cn/g?b=qq&nk=1001&s=100"
    )
    assert (
        avatars._safe_url("https://thirdqq.qlogo.cn/qqapp/sample/100?token=secret")
        == "https://thirdqq.qlogo.cn/qqapp/sample/100"
    )


def test_avatar_decodes_reencodes_and_rejects_invalid_images():
    payload = image_bytes()
    embedded = avatars._image_data(payload, "image/png")
    assert embedded.startswith("data:image/jpeg;base64,")
    with Image.open(io.BytesIO(base64.b64decode(embedded.split(",", 1)[1]))) as image:
        assert image.format == "JPEG" and image.size == (16, 16)
    assert avatars._image_data(payload, "image/jpeg") is None
    assert avatars._image_data(payload[:20], "image/png") is None
    assert avatars._image_data(b"<svg></svg>", "image/svg+xml") is None
    assert avatars._image_data(image_bytes(size=(2049, 2049)), "image/png") is None


def test_avatar_embedding_copies_data_and_deduplicates(monkeypatch):
    calls = []

    async def download(session, url):
        calls.append(url)
        return "data:image/jpeg;base64,test"

    monkeypatch.setattr(avatars, "_download", download)
    url = "https://thirdqq.qlogo.cn/qqapp/sample/100"
    data = {"members": [{"label": "青岚", "activity_avatar": url, "group_avatar": url}]}
    result = asyncio.run(avatars.embed_card_avatars(data))
    assert len(calls) == 1
    assert result["members"][0]["activity_avatar_data"] == "data:image/jpeg;base64,test"
    assert result["members"][0]["group_avatar_data"] == "data:image/jpeg;base64,test"
    assert "activity_avatar" not in result["members"][0]
    assert data["members"][0]["activity_avatar"] == url


def test_avatar_embedding_rejects_existing_data_uri_and_bounds_members(monkeypatch):
    calls = []

    async def download(session, url):
        calls.append(url)
        return None

    monkeypatch.setattr(avatars, "_download", download)
    data = {
        "members": [
            {
                "activity_avatar": f"https://thirdqq.qlogo.cn/qqapp/sample-{n}/100",
                "group_avatar": "file:///private",
                "activity_avatar_data": "data:image/svg+xml,bad",
            }
            for n in range(8)
        ]
    }
    result = asyncio.run(avatars.embed_card_avatars(data))
    assert len(calls) == 5
    assert all(
        row["activity_avatar_data"] == row["group_avatar_data"] == ""
        for row in result["members"]
    )


def test_avatar_resolver_rejects_private_dns_answers():
    async def scenario():
        resolver = avatars._PublicResolver()
        await resolver.resolver.close()

        class PrivateResolver:
            async def resolve(self, host, port, family):
                return [
                    {
                        "hostname": host,
                        "host": "127.0.0.1",
                        "port": port,
                        "family": socket.AF_INET,
                        "proto": 0,
                        "flags": 0,
                    }
                ]

            async def close(self):
                pass

        resolver.resolver = PrivateResolver()
        with pytest.raises(OSError):
            await resolver.resolve("q1.qlogo.cn", 443)
        await resolver.close()

    asyncio.run(scenario())


class Response:
    status = 200
    headers = {"Content-Type": "image/png"}

    def __init__(self, payload, length=None):
        self.payload = payload
        self.content_length = len(payload) if length is None else length
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def iter_chunked(self, size):
        for start in range(0, len(self.payload), 7):
            yield self.payload[start : start + 7]


class Session:
    def __init__(self, response):
        self.response = response

    def get(self, url, *, allow_redirects):
        assert allow_redirects is False
        return self.response


def test_avatar_download_reads_to_eof_and_rejects_truncation():
    async def scenario():
        payload = image_bytes()
        assert await avatars._download(
            Session(Response(payload)), "https://q1.qlogo.cn/g"
        )
        assert (
            await avatars._download(
                Session(Response(payload, len(payload) + 1)), "https://q1.qlogo.cn/g"
            )
            is None
        )
        assert (
            await avatars._download(
                Session(Response(payload, avatars._MAX_BYTES + 1)),
                "https://q1.qlogo.cn/g",
            )
            is None
        )
        redirect = Response(payload)
        redirect.status = 302
        assert (
            await avatars._download(Session(redirect), "https://q1.qlogo.cn/g") is None
        )

    asyncio.run(scenario())


def test_rewards_are_official_static_assets_and_not_claim_states():
    tiers = rewards.tier_metadata(100)
    assert [(row["value"], row["name"], row["quantity"]) for row in tiers] == [
        (10, "超元气甜品", 2),
        (50, "染色材料盒", 2),
        (100, "绑定蔷薇宝石", 150),
        (200, "绑定蔷薇宝石", 200),
        (300, "绑定蔷薇宝石", 250),
    ]
    root = Path(__file__).resolve().parents[1] / "pages" / "manage"
    for row in tiers:
        assert (root / row["image"]).is_file()
        assert "claimed" not in row
    assert [row["state"] for row in tiers] == [
        "reached",
        "reached",
        "reached",
        "current",
        "locked",
    ]
    assert all(
        row["image"].startswith("data:image/jpeg;base64,")
        for row in rewards.tier_metadata(0, embedded=True)
    )


def test_reward_groups_preserve_thresholds_quantities_and_progress():
    tiers = rewards.tier_metadata(125, embedded=True)
    groups = rewards.group_tiers(tiers)
    assert [group["name"] for group in groups] == [
        "超元气甜品",
        "染色材料盒",
        "绑定蔷薇宝石",
    ]
    assert [
        (tier["value"], tier["quantity"], tier["state"], tier["fill"])
        for tier in groups[2]["tiers"]
    ] == [
        (100, 150, "reached", 1),
        (200, 200, "current", 0.25),
        (300, 250, "locked", 0.0),
    ]


def test_avatar_deadline_cancels_pending_downloads(monkeypatch):
    cancelled = []
    real_wait_for = asyncio.wait_for

    async def download(session, url):
        try:
            await asyncio.sleep(60)
        finally:
            cancelled.append(url)

    async def short_deadline(awaitable, *, timeout):
        assert timeout == 4
        return await real_wait_for(awaitable, timeout=0.01)

    monkeypatch.setattr(avatars, "_download", download)
    monkeypatch.setattr(avatars.asyncio, "wait_for", short_deadline)
    result = asyncio.run(
        avatars.embed_card_avatars(
            {
                "members": [
                    {"activity_avatar": "https://thirdqq.qlogo.cn/qqapp/fictional/100"}
                ],
            }
        )
    )
    assert len(cancelled) == 1
    assert result["members"][0]["activity_avatar_data"] == ""
