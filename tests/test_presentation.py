import asyncio
import base64
import io
import re
import socket
from pathlib import Path

import pytest
from PIL import Image
from jinja2.sandbox import SandboxedEnvironment

from core import avatars, cards, rewards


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
    gifts = rewards.gift_metadata()
    assert [(row["name"], row["quantity"]) for row in gifts] == [
        ("超元气甜品", 2),
        ("绑定蔷薇宝石", 66),
        ("家园币袋子", 10),
    ]
    for row in gifts:
        assert (root / row["image"]).is_file()
    assert all(
        row["image"].startswith("data:image/jpeg;base64,")
        for row in rewards.gift_metadata(embedded=True)
    )


@pytest.mark.parametrize(
    ("points", "fills"),
    [
        (0, [0, 0, 0, 0, 0]),
        (5, [0.5, 0, 0, 0, 0]),
        (30, [1, 0.5, 0, 0, 0]),
        (75, [1, 1, 0.5, 0, 0]),
        (125, [1, 1, 1, 0.25, 0]),
        (250, [1, 1, 1, 1, 0.5]),
        (300, [1, 1, 1, 1, 1]),
        (400, [1, 1, 1, 1, 1]),
    ],
)
def test_milestone_progress_uses_current_threshold_interval(points, fills):
    assert [tier["fill"] for tier in rewards.tier_metadata(points)] == fills


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("summary", [False, True])
def test_cards_render_flat_milestones_without_personal_claim_details(theme, summary):
    member = {
        "label": "活动<昵称>",
        "group_label": "群内<昵称>",
        "mapped": True,
        "number": 1,
        "leader": True,
        "points": 31,
        "initial": "活",
        "group_initial": "群",
        "group_avatar_data": "data:image/jpeg;base64,YQ==",
        "activity_avatar_data": "data:image/jpeg;base64,Yg==",
        "done": True,
        "checkin_status": "done",
        "days": 3,
        "source": "server",
        "source_label": "官方记录",
        "gift_label": "CLAIM_DETAIL_SENTINEL",
        "claim_note": "CLAIM_NOTE_SENTINEL",
    }
    tiers = rewards.tier_metadata(125, embedded=True)
    tiers[0]["claimers"] = [
        {"name": "群内<昵称>", "initial": "群", "avatar_data": "data:image/jpeg;base64,YQ==", "state": "claimed"},
        {"name": "待领<昵称>", "initial": "待", "avatar_data": "data:image/jpeg;base64,Yg==", "state": "unclaimed"},
    ]
    data = {
        "team_name": "示例小队",
        "date_label": "11月8日",
        "day_index": 8,
        "done": 1,
        "total": 1,
        "roster_title": "队员",
        "members": [member],
        "server_mode": True,
        "points": 125,
        "goal_caption": "目标 100 分（已达标）",
        "caption": "下一档 200 分，还差 75 分",
        "projection": "",
        "source_note": "服务器",
        "monthly_checkins": 3,
        "goal_points": 100,
        "goal_reached": True,
        "top_tier": 100,
        "tiers_reached_label": "已达成 10 / 50 / 100 分档",
        "gifts": rewards.gift_metadata(embedded=True),
        "gift_claimers": [
            {"name": "群内<昵称>", "initial": "群", "avatar_data": "data:image/jpeg;base64,YQ==", "state": "claimed"},
            {"name": "待领<昵称>", "initial": "待", "avatar_data": "", "state": "unclaimed"},
        ],
        "tiers": tiers,
        "notes": ["GENERIC_CLAIM_ADVICE_SENTINEL"],
    }
    templates = cards.MONTHLY_SUMMARY_TEMPLATES if summary else cards.STATUS_TEMPLATES
    html = SandboxedEnvironment().from_string(templates[theme]).render(**data)
    body = html.split("<body>", 1)[1]
    rows = re.findall(r'<li class="milestone is-([^"]+)"[^>]*>(.*?)</li>', body, re.S)
    assert [state for state, _ in rows] == [
        "reached",
        "reached",
        "reached",
        "current",
        "locked",
    ]
    for idx, ((_, row), tier) in enumerate(zip(rows, data["tiers"])):
        assert row.count('class="reward-art"') == 1
        assert tier["name"] in row
        assert f"× {tier['quantity']}" in row
        assert f"{tier['value']} 分" in row
        if idx == 0:
            assert row.index('class="claimer is-claimed"') < row.index('class="claimer is-unclaimed"')
            assert row.index('class="reward-name"') < row.index('class="reward-claimers"') < row.index('class="tier-summary"')
    gift_rows = re.findall(r'<li class="gift-item">(.*?)</li>', body, re.S)
    assert len(gift_rows) == 3
    for gift_row, gift in zip(gift_rows, data["gifts"]):
        assert gift_row.count("<img ") == 1
        assert gift["name"] in gift_row
        assert f"× {gift['quantity']}" in gift_row
    assert (
        body.index('class="gift-items"')
        < body.index('class="milestones"')
    )
    assert (
        body.index('class="roster')
        < body.index('class="points"')
        < body.index('class="milestones"')
    )
    assert "CLAIM_DETAIL_SENTINEL" not in body
    assert "CLAIM_NOTE_SENTINEL" not in body
    assert "GENERIC_CLAIM_ADVICE_SENTINEL" not in body
    assert 'class="claim-table"' not in body
    assert "状态未知" not in body
    assert body.index('class="gift-items"') < body.index('class="reward-claimers gift-claimers"') < body.index('class="milestones"')
    assert "群内&lt;昵称&gt;" in body and "活动&lt;昵称&gt;" in body
    assert body.index('class="avatar group-avatar"') < body.index(
        'class="avatar activity-avatar"'
    )
    assert "本人资格" not in body
    assert ('class="member-days">3</span>' in body) is summary


@pytest.mark.parametrize("status", ["done", "pending", "unknown"])
def test_status_badge_uses_authoritative_state_even_when_reminders_disabled(status):
    member = {
        "label": "活动成员",
        "mapped": False,
        "number": 1,
        "points": 30,
        "initial": "活",
        "done": status == "done",
        "checkin_status": status,
        "reminder_enabled": False,
    }
    body = (
        SandboxedEnvironment()
        .from_string(cards.STATUS_TEMPLATES["light"])
        .render(members=[member], server_mode=True, tiers=[])
        .split("<body>", 1)[1]
    )
    assert f'class="daily-status is-{status}"' in body
    assert 'class="personal-points"' in body
    assert 'class="unmapped"' in body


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
