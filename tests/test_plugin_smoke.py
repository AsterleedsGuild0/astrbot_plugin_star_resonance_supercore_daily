"""用最小桩模块加载插件，验证指令与提醒主流程。"""

from __future__ import annotations

import asyncio
import sys
import types
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

TZ = ZoneInfo("Asia/Shanghai")
FIXED = datetime(2026, 11, 2, 10, 0, tzinfo=TZ)

AT_QQ = "1042"
LINK = (
    "https://act.supercore.qq.com/supercore/act/ab0922188bc984de4a956f78c6bcd7ce4/"
    "index.html?team_inv_code=team1"
)


# ---------------------------------------------------------------- 桩模块


class At:
    def __init__(self, qq=None, name=""):
        self.qq = qq
        self.name = name


class Reply:
    def __init__(self, sender_id=0, message_str=""):
        self.sender_id = sender_id
        self.message_str = message_str


class Plain:
    def __init__(self, text=""):
        self.text = text


class Image:
    def __init__(self, value):
        self.value = value

    @staticmethod
    def fromURL(url):
        return Image(url)

    @staticmethod
    def fromFileSystem(path):
        return Image(path)


class _Group:
    def command(self, name):
        def decorator(func):
            return func

        return decorator


class _Filter:
    class EventMessageType:
        GROUP_MESSAGE = "group"

    @staticmethod
    def command_group(name):
        def decorator(func):
            return _Group()

        return decorator

    @staticmethod
    def event_message_type(kind):
        def decorator(func):
            return func

        return decorator


class _Result:
    def __init__(self, payload):
        self.payload = payload


class FakeEvent:
    def __init__(self, *, sender="1001", group_id="123456", message=(), text="", admin=False, group=None):
        self.unified_msg_origin = f"aiocqhttp:GroupMessage:{group_id}"
        self._sender = sender
        self._group_id = group_id
        self._admin = admin
        self._group = group
        self.message_obj = types.SimpleNamespace(message=list(message), group_id=group_id, self_id="42")
        self._text = text
        self.stopped = False

    def get_platform_id(self):
        return "aiocqhttp"

    def get_group_id(self):
        return self._group_id

    def get_sender_id(self):
        return self._sender

    def get_self_id(self):
        return "42"

    def get_sender_name(self):
        return f"用户{self._sender}"

    def is_admin(self):
        return self._admin

    async def get_group(self):
        return self._group

    def get_message_str(self):
        return self._text

    def stop_event(self):
        self.stopped = True

    def plain_result(self, text):
        return _Result(("plain", text))

    def chain_result(self, chain):
        return _Result(("chain", chain))


def install_stubs(tmp_path: Path) -> None:
    global FAKE_PLATFORM
    for name in list(sys.modules):
        if name == "astrbot" or name.startswith("astrbot."):
            del sys.modules[name]

    def module(name, **attrs):
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        sys.modules[name] = mod
        return mod

    class Star:
        def __init__(self, context):
            self.context = context

        async def html_render(self, *args, **kwargs):  # pragma: no cover - 被测试覆盖
            return "http://example.com/card.png"

        async def initialize(self):
            return None

        async def terminate(self):
            return None

    def register(*args, **kwargs):
        def decorator(cls):
            return cls

        return decorator

    class Context:
        def __init__(self):
            self.routes = {}
            self.sent = []
            self.config = {"wake_prefix": ["/"]}

        def register_web_api(self, route, handler, methods, desc):
            self.routes[route] = (handler, methods)

        def get_config(self, umo=None):
            return self.config

        async def send_message(self, umo, chain):
            self.sent.append((umo, chain))

        def get_platform_inst(self, platform_id):
            return FAKE_PLATFORM

    class Request:
        username = "admin"
        query = types.SimpleNamespace(get=lambda *a, **k: None)
        path_params = {}

    def json_response(data):
        return ("json", data)

    def error_response(message, status_code=400):
        return ("error", message, status_code)

    module("astrbot")
    module("astrbot.api", logger=types.SimpleNamespace(
        info=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        exception=lambda *a, **k: None,
    ))
    module("astrbot.api.event", AstrMessageEvent=FakeEvent, MessageChain=types.SimpleNamespace, filter=_Filter)
    module("astrbot.api.star", Context=Context, Star=Star, register=register)
    module("astrbot.api.web", json_response=json_response, error_response=error_response, request=Request())
    module("astrbot.api.message_components", At=At, Reply=Reply, Plain=Plain, Image=Image)
    module("astrbot.core")
    module("astrbot.core.utils")
    module(
        "astrbot.core.utils.astrbot_path",
        get_astrbot_plugin_data_path=lambda: str(tmp_path),
    )

    class Bot:
        def __init__(self):
            self.members = [{"user_id": 42}, {"user_id": 1001}, {"user_id": 1002}]

        async def call_action(self, action, **kwargs):
            if action == "get_group_member_list":
                return self.members
            if action == "get_login_info":
                return {"user_id": 42}
            raise AssertionError(action)

    FAKE_PLATFORM = types.SimpleNamespace(bot=Bot())


FAKE_PLATFORM = None


# ---------------------------------------------------------------- 测试


def load_plugin(tmp_path: Path):
    install_stubs(tmp_path)
    plugin_root = Path(__file__).resolve().parent.parent
    for path in (str(plugin_root), str(plugin_root.parent)):
        if path not in sys.path:
            sys.path.insert(0, path)
    import importlib

    module = importlib.import_module(f"{plugin_root.name}.main")
    context = sys.modules["astrbot.api.star"].Context()
    plugin = module.SupercoreCheckin(context)
    from core.store import Store

    plugin.store = Store(tmp_path / "data", clock=lambda: FIXED)
    plugin.html_render = lambda *a, **k: _async("http://example.com/card.png")
    return module, plugin, context


async def _async(value):
    return value


def run(coro):
    return asyncio.run(coro)


def consume(async_gen):
    async def _collect():
        return [item async for item in async_gen]

    return run(_collect())


def test_routes_registered(tmp_path):
    _, plugin, context = load_plugin(tmp_path)
    routes = sorted(context.routes)
    assert any(route.endswith("/panel/state") for route in routes)
    assert any(route.endswith("/panel/settings") for route in routes)
    assert any(route.endswith("/delete") for route in routes)


def test_enable_requires_group_admin(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    event = FakeEvent(admin=False, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    results = consume(plugin.cmd_enable(event))
    assert results[0].payload[0] == "plain"
    assert "需要群主" in results[0].payload[1]
    assert plugin.store.is_group_enabled(event.unified_msg_origin) is False

    admin_event = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin_event))
    assert plugin.store.is_group_enabled(admin_event.unified_msg_origin) is True


def test_create_team_join_mark_and_status(tmp_path):
    module, plugin, context = load_plugin(tmp_path)
    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin))

    creator = FakeEvent(sender="1001")
    results = consume(
        plugin.cmd_create_team(
            creator, link=LINK
        )
    )
    assert "已建队" in results[0].payload[1]

    joiner = FakeEvent(sender="1002")
    consume(plugin.cmd_join(joiner))
    teams = plugin.store.teams(creator.unified_msg_origin)
    assert teams[0]["members"] == ["1001", "1002"]

    consume(plugin.cmd_mark(joiner))
    data = plugin.store.day_record(teams[0]["team_id"], "2026-11-02")
    assert set(data["done"]) == {"1002"}

    results = consume(plugin.cmd_status(creator))
    assert results[0].payload[0] == "chain"


def test_reply_marking_ignores_non_reminder(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin))
    consume(
        plugin.cmd_create_team(
            FakeEvent(sender="1001"),
            link=LINK,
        )
    )

    not_reminder = FakeEvent(sender="1001", message=[Reply(sender_id="42", message_str="别的消息")], text="已签")
    assert consume(plugin.on_group_message(not_reminder)) == []
    assert not not_reminder.stopped

    reminder = FakeEvent(
        sender="1001",
        message=[Reply(sender_id="42", message_str="【超核签到】小队 今天还没签到：")],
        text="已签",
    )
    results = consume(plugin.on_group_message(reminder))
    assert results
    assert reminder.stopped is True


def test_reminder_run_mentions_pending_then_sends_all_done_once(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    import core.timeutil as timeutil

    monkeypatch.setattr(timeutil, "now", lambda: FIXED)

    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin))
    consume(
        plugin.cmd_create_team(
            FakeEvent(sender="1001"),
            link=LINK,
        )
    )

    run(plugin._run_reminders())
    assert len(context.sent) == 1
    umo, chain = context.sent[0]
    mentions = [component.qq for component in chain.chain if isinstance(component, At)]
    assert mentions == ["1001"]

    consume(plugin.cmd_mark(FakeEvent(sender="1001")))
    run(plugin._run_reminders())
    assert len(context.sent) == 2
    text = "".join(
        component.text for component in context.sent[1][1].chain if isinstance(component, Plain)
    )
    assert "全员已签到" in text

    run(plugin._run_reminders())
    assert len(context.sent) == 2


def test_reminder_skips_when_bot_missing_from_group(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    import core.timeutil as timeutil

    monkeypatch.setattr(timeutil, "now", lambda: FIXED)
    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin))
    consume(
        plugin.cmd_create_team(
            FakeEvent(sender="1001"),
            link=LINK,
        )
    )

    FAKE_PLATFORM.bot.members = [{"user_id": 1001}]
    run(plugin._run_reminders())
    assert context.sent == []


def test_reminder_run_keeps_previous_days_for_points(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    import core.timeutil as timeutil

    monkeypatch.setattr(timeutil, "now", lambda: FIXED)
    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin))
    consume(plugin.cmd_create_team(FakeEvent(sender="1001"), link=LINK))
    team = plugin.store.teams("aiocqhttp:GroupMessage:123456")[0]
    plugin.store.update_team(team["team_id"], calibrate={"points": 0, "date": "2026-11-01"})
    plugin.store.state["days"]["2026-11-01"] = {
        team["team_id"]: {
            "done": {"1001": {"source": "manual"}},
            "all_done_sent": False,
            "tiers_notified": [],
        }
    }

    run(plugin._run_reminders())

    assert "2026-11-01" in plugin.store.state["days"]
    assert plugin.store.manual_points(plugin.store.get_team(team["team_id"])) == 1
