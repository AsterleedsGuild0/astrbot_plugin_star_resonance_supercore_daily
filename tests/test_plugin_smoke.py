"""用最小桩模块加载插件，验证指令与提醒主流程。"""

from __future__ import annotations

import asyncio
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from conftest import TEST_FLOW_MAP, apply_test_activity

TZ = ZoneInfo("Asia/Shanghai")
FIXED = datetime(2026, 11, 2, 10, 0, tzinfo=TZ)

AT_QQ = "1042"
LINK = (
    "https://act.supercore.qq.com/supercore/act/ab0922188bc984de4a956f78c6bcd7ce4/"
    "index.html"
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

    @staticmethod
    def fromBytes(data):
        return Image(data)


class _Group:
    def command(self, name, **kwargs):
        def decorator(func):
            return func

        return decorator


class CustomFilter:
    def __init__(self, raise_error=False):
        self.raise_error = raise_error


class _Filter:
    CustomFilter = CustomFilter

    @staticmethod
    def custom_filter(custom, raise_error=True):
        def decorator(func):
            return func
        return decorator

    class EventMessageType:
        GROUP_MESSAGE = "group"
        ALL = "all"
        PRIVATE_MESSAGE = "private"

    @staticmethod
    def command_group(name):
        def decorator(func):
            return _Group()

        return decorator


    @staticmethod
    def command(name, **kwargs):
        def decorator(func):
            return func

        return decorator
    @staticmethod
    def event_message_type(kind, **kwargs):
        def decorator(func):
            return func

        return decorator


class _Result:
    def __init__(self, payload):
        self.payload = payload


class FakeEvent:
    def __init__(self, *, sender="1001", group_id="123456", message=(), text="", admin=False, group=None, wake=True):
        self.unified_msg_origin = f"aiocqhttp:GroupMessage:{group_id}"
        self._sender = sender
        self._group_id = group_id
        self._admin = admin
        self._group = group
        self.message_obj = types.SimpleNamespace(message=list(message), group_id=group_id, self_id="42")
        self._text = text
        self.stopped = False
        self.sent = []
        self.is_at_or_wake_command = wake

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

    async def send(self, result):
        self.sent.append(result)


def install_stubs(tmp_path: Path) -> None:
    global FAKE_PLATFORM
    plugin_name = Path(__file__).resolve().parent.parent.name
    for name in list(sys.modules):
        if name == "astrbot" or name.startswith("astrbot.") or name == plugin_name or name.startswith(plugin_name + "."):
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
            self.platform_manager = types.SimpleNamespace(platform_insts=[FAKE_PLATFORM])

        def register_web_api(self, route, handler, methods, desc):
            self.routes[route] = (handler, methods)

        def get_config(self, umo=None):
            return self.config

        async def send_message(self, umo, chain):
            self.sent.append((umo, chain))

        def get_platform_inst(self, platform_id):
            return next(
                (platform for platform in self.platform_manager.platform_insts
                 if platform.meta().id == platform_id),
                None,
            )

    class Request:
        def __init__(self):
            self.username = "admin"
            self.query = {}
            self.path_params = {}
            self.body = {}

        async def json(self, default=None):
            return self.body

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
    module("astrbot.api.event", AstrMessageEvent=FakeEvent, MessageChain=types.SimpleNamespace, filter=_Filter, CustomFilter=CustomFilter)
    module("astrbot.core.star")
    module("astrbot.core.star.filter", CustomFilter=CustomFilter)
    module("astrbot.core.star.filter.custom_filter", CustomFilter=CustomFilter)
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
            self.members = [
                {"user_id": 42, "nickname": "签到机器人"},
                {"user_id": 1001, "nickname": "昵称甲", "card": "群名片甲"},
                {"user_id": 1002, "nickname": "昵称乙", "card": ""},
            ]
            self.groups = [{"group_id": 123456, "group_name": "测试群", "member_count": 3}]
            self.calls = []
            self.group_error = False
            self.friends = [{"user_id": 1001, "nickname": "昵称甲"}]
            self.friend_error = False

        async def call_action(self, action, **kwargs):
            self.calls.append((action, kwargs))
            if action == "get_group_member_list":
                return self.members
            if action == "get_login_info":
                return {"user_id": 42, "nickname": "签到机器人"}
            if action == "get_group_list":
                if self.group_error:
                    raise RuntimeError("group list unavailable")
                return self.groups
            if action == "get_group_info":
                if self.group_error:
                    raise RuntimeError("group info unavailable")
                return next(
                    (group for group in self.groups if group["group_id"] == kwargs.get("group_id")),
                    {},
                )
            if action == "get_friend_list":
                if self.friend_error:
                    raise RuntimeError("friend list unavailable")
                return self.friends
            raise AssertionError(action)

    FAKE_PLATFORM = types.SimpleNamespace(
        bot=Bot(),
        meta=lambda: types.SimpleNamespace(name="aiocqhttp", id="aiocqhttp"),
        status=types.SimpleNamespace(value="connected"),
    )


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
    from importlib import import_module

    store_module = import_module(f"{plugin_root.name}.core.store")
    binding_module = import_module(f"{plugin_root.name}.core.binding")
    plugin.store = store_module.Store(tmp_path / "data", clock=lambda: FIXED)
    plugin.store.update_settings({"bindings": [{"platform_id": "aiocqhttp", "group_id": "123456"}]})
    # 生产默认是「未配置」：这里显式写入一期编号，指令与登录流程才有多数请求可测。
    apply_test_activity(plugin.store)
    binding_module.store = plugin.store
    plugin.activity = module.ActivityService(
        plugin.store, plugin.credentials,
        on_credential_invalid=plugin._notify_invalid_credential,
        clock=lambda: FIXED,
    )
    module.avatars._download = lambda *_: _async(None)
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


def test_enable_and_disable_require_bot_admin(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    group = types.SimpleNamespace(group_owner="999", group_admins=["998"])
    for sender in ("1001", "998", "999"):
        event = FakeEvent(sender=sender, admin=False, group=group)
        en_res = consume(plugin.cmd_enable(event))
        assert en_res[0].payload == ("plain", "需要 Bot 管理员")
        dis_res = consume(plugin.cmd_disable(event))
        assert dis_res[0].payload == ("plain", "需要 Bot 管理员")
        assert plugin.store.is_bound("aiocqhttp", "123456") is True

    admin_event = FakeEvent(admin=True, group=group)
    already = consume(plugin.cmd_enable(admin_event))
    assert already[0].payload == ("plain", "本群已开启")

    disabled = consume(plugin.cmd_disable(admin_event))
    assert "已关闭本群超核功能" in disabled[0].payload[1]
    assert plugin.store.is_bound("aiocqhttp", "123456") is False

    enabled = consume(plugin.cmd_enable(admin_event))
    assert "已开启本群超核功能" in enabled[0].payload[1]
    assert plugin.store.is_bound("aiocqhttp", "123456") is True


def test_bot_admin_can_bind_unbound_group_and_non_bot_admin_neither_wakes_nor_logs(
    tmp_path, caplog
):
    import importlib

    module, plugin, _ = load_plugin(tmp_path)
    binding = importlib.import_module(module.__package__ + ".core.binding")
    group = types.SimpleNamespace(group_owner="999", group_admins=["998"])
    caplog.set_level(module.logger.info.__self__.level if hasattr(module.logger.info, "__self__") else 20)

    for sender in ("999", "998", "1001"):
        ev = FakeEvent(
            group_id="654321", group=group, admin=False, sender=sender, text="超核功能 开启"
        )
        assert binding.BoundGroupFilter(False).filter(ev, {}) is False
        assert consume(plugin.cmd_enable(ev)) == []
    assert not plugin.store.is_bound("aiocqhttp", "654321")

    bot_admin = FakeEvent(
        group_id="654321", group=group, admin=True, text="超核功能 开启"
    )
    assert binding.BoundGroupFilter(False).filter(bot_admin, {}) is True
    result = consume(plugin.cmd_enable(bot_admin))
    assert "已开启本群超核功能" in result[0].payload[1]
    assert plugin.store.is_bound("aiocqhttp", "654321")

def test_bot_admin_binding_respects_limit(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    plugin.store.update_settings({
        "bindings": [
            {"platform_id": "aiocqhttp", "group_id": str(index)}
            for index in range(50)
        ]
    })
    event = FakeEvent(group_id="654321", admin=True, text="超核功能 开启")
    result = consume(plugin.cmd_enable(event))
    assert result[0].payload[1] == "名额已满"
    assert not plugin.store.is_bound("aiocqhttp", "654321")


def test_legacy_team_join_mark_and_status(tmp_path):
    module, plugin, context = load_plugin(tmp_path)
    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin))

    creator = FakeEvent(sender="1001")
    make_team(plugin)

    joiner = FakeEvent(sender="1002")
    consume(plugin.cmd_join(joiner))
    teams = plugin.store.teams(creator.unified_msg_origin)
    assert teams[0]["members"] == ["1001", "1002"]

    consume(plugin.cmd_mark(joiner))
    data = plugin.store.day_record(teams[0]["team_id"], "2026-11-02")
    assert set(data["done"]) == {"1002"}

    results = consume(plugin.cmd_status(creator))
    assert results[0].payload[0] == "chain"


def test_unique_session_umo_still_shares_one_group_team(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    admin.unified_msg_origin = "aiocqhttp:GroupMessage:999_123456"
    consume(plugin.cmd_enable(admin))

    creator = FakeEvent(sender="1001")
    creator.unified_msg_origin = "aiocqhttp:GroupMessage:1001_123456"
    make_team(plugin)
    joiner = FakeEvent(sender="1002")
    joiner.unified_msg_origin = "aiocqhttp:GroupMessage:1002_123456"
    consume(plugin.cmd_join(joiner))
    consume(plugin.cmd_mark(joiner))

    teams = plugin.store.teams("aiocqhttp:GroupMessage:123456")
    assert len(teams) == 1
    assert teams[0]["members"] == ["1001", "1002"]
    assert set(plugin.store.day_record(teams[0]["team_id"], "2026-11-02")["done"]) == {"1002"}


def test_reply_marking_ignores_non_reminder(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin))
    make_team(plugin)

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
    # 提前执行后不能截断事件，其他插件仍要收到这条消息。
    assert reminder.stopped is False


def test_reminder_run_mentions_pending_then_sends_all_done_once(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    monkeypatch.setattr(module.timeutil, "now", lambda: FIXED)

    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin))
    make_team(plugin)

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
    assert "今日全员已签，今天不再催签。" in text
    assert "人次" not in text

    run(plugin._run_reminders())
    assert len(context.sent) == 2


def test_reminder_skips_when_bot_missing_from_group(tmp_path, monkeypatch):
    module, plugin, context = load_plugin(tmp_path)
    monkeypatch.setattr(module.timeutil, "now", lambda: FIXED)
    admin = FakeEvent(admin=True, group=types.SimpleNamespace(group_owner="999", group_admins=[]))
    consume(plugin.cmd_enable(admin))
    make_team(plugin)

    FAKE_PLATFORM.bot.members = [{"user_id": 1001}]
    run(plugin._run_reminders())
    assert context.sent == []


def make_team(plugin, points=0):
    consume(plugin.cmd_enable(FakeEvent(admin=True)))
    return plugin.store.create_team(
        umo="aiocqhttp:GroupMessage:123456",
        platform_id="aiocqhttp",
        group_id="123456",
        registrant="1001",
        name="示例小队",
        points=points,
    )


def panel_call(module, plugin, method, *, body=None, query=None, username="admin", args=()):
    module.request.username = username
    module.request.body = {} if body is None else body
    module.request.query = {} if query is None else query
    return run(getattr(plugin, method)(*args))


@pytest.mark.parametrize("group_id", ["654321", ""])
def test_every_command_and_reply_are_silent_outside_binding(tmp_path, group_id):
    import copy

    _, plugin, context = load_plugin(tmp_path)
    make_team(plugin)
    before = copy.deepcopy(plugin.store.snapshot())
    private_allowed = {"cmd_login", "cmd_delete_credential", "cmd_help", "cmd_bare_supercore"}
    commands = sorted(
        name for name in dir(plugin)
        if name.startswith("cmd_") and (group_id or name not in private_allowed)
    )
    for name in commands + ["on_group_message"]:
        event = FakeEvent(
            group_id=group_id, admin=False, text="已签",
            message=[Reply(sender_id="42", message_str="【超核签到】小队 今天还没签到：")],
        )
        if not group_id:
            event.unified_msg_origin = "aiocqhttp:FriendMessage:1001"
        assert consume(getattr(plugin, name)(event)) == [], name
        assert not event.stopped, name
    assert plugin.store.snapshot() == before
    assert context.sent == []


@pytest.mark.parametrize("group_id,accepted", [("123456", True), ("654321", False), ("", False)])
def test_bound_group_filter(tmp_path, group_id, accepted):
    import importlib
    import inspect

    module, plugin, _ = load_plugin(tmp_path)
    binding = importlib.import_module(module.__package__ + ".core.binding")
    event = FakeEvent(group_id=group_id)
    result = binding.BoundGroupFilter(False).filter(event, {})
    if inspect.isawaitable(result):
        result = run(result)
    assert result is accepted


def test_status_fetches_group_member_labels(tmp_path, monkeypatch):
    module, plugin, _ = load_plugin(tmp_path)
    monkeypatch.setattr(module.timeutil, "now", lambda: FIXED)
    make_team(plugin)
    consume(plugin.cmd_join(FakeEvent(sender="1002")))
    rendered = []

    async def capture(html, *args, **kwargs):
        from jinja2 import Template

        rendered.append(Template(html).render(args[0] if args else {}))
        return "http://example.com/card.png"

    plugin.html_render = capture
    FAKE_PLATFORM.bot.calls.clear()
    consume(plugin.cmd_status(FakeEvent()))
    assert any(action == "get_group_member_list" for action, _ in FAKE_PLATFORM.bot.calls)
    assert "群名片甲" in rendered[0]
    assert "昵称乙" in rendered[0]


@pytest.mark.parametrize("prefix,expected", [
    (["/"], "/"), (["!"], "!"), ([], ""), ([""], ""),
    (None, "<唤醒词>"), ("/", "<唤醒词>"),
    ([None], "<唤醒词>"), ([7], "<唤醒词>"),
    (["\n"], "<唤醒词>"), (["\x00"], "<唤醒词>"),
])
def test_wake_prefix_contract(tmp_path, prefix, expected):
    _, plugin, context = load_plugin(tmp_path)
    context.config["wake_prefix"] = prefix
    assert plugin._wake_prefix("aiocqhttp:GroupMessage:123456") == expected


def test_panel_overview_contract(tmp_path, monkeypatch):
    module, plugin, _ = load_plugin(tmp_path)
    monkeypatch.setattr(module.timeutil, "now", lambda: FIXED)
    team = make_team(plugin, 20)
    consume(plugin.cmd_mark(FakeEvent()))
    kind, data = panel_call(module, plugin, "panel_overview")
    assert kind == "json"
    assert set(data) == {
        "version", "now", "activity", "schedule", "settings", "bindings", "teams",
        "silent_claims", "fallback_claims", "claim_tasks",
    }
    # 静默群当天还没有领取记录时返回空映射，前端据此显示“今日未尝试”。
    assert data["silent_claims"] == {}
    # 面板任务清单与定时任务共用同一份映射；默认只勾每日签到。
    assert [task["id"] for task in data["claim_tasks"]][0] == "daily_checkin"
    assert [task["id"] for task in data["claim_tasks"] if task["default"]] == ["daily_checkin"]
    assert {task["id"] for task in data["claim_tasks"]} == {
        "daily_checkin", "paid_checkin", "daily_login_reward", "daily_task",
        "login_streak_reward", "daily_spend_reward", "spend_streak_reward",
        "team_gift", "team_point_tiers",
    }
    for item in (
        "每日签到积分", "消费签到积分", "每日登录礼", "累登礼", "每日消费礼",
        "累充礼", "每日分享礼", "小队成行礼", "积分档位奖励",
    ):
        assert item in module.CONSENT_TEXT
    assert "建队或加入小队" in module.CONSENT_TEXT
    assert "进退小队" not in module.CONSENT_TEXT
    # 管理页面显示的版本必须与 WebUI 读取的 metadata.yaml 一致。
    metadata = (Path(__file__).resolve().parent.parent / "metadata.yaml").read_text(encoding="utf-8")
    assert f"version: {data['version']}" in metadata.splitlines()
    assert set(data["activity"]) == {"start", "end", "active", "days_left"}
    assert set(data["schedule"]) == {
        "reminder_times", "next_reminder", "claim_times", "next_claim", "next_supercore_reward", "next_fallback_claim"
    }
    assert "bindings" not in data["settings"]
    assert data["bindings"] == [{
        "platform_id": "aiocqhttp", "group_id": "123456", "team_count": 1,
        "group_name": "测试群", "personal_members": [],
    }]
    row = data["teams"][0]
    assert row["group_name"] == "测试群"
    assert row["team_id"] == team["team_id"]
    assert row["bound"] is True and "enabled" not in row
    assert row["members"][0]["qq"] == "1001"
    assert row["members"][0]["done"] is True
    assert "verified_checkin_days" not in row["members"][0]
    assert row["points"] == 21
    assert row["done_today"] == row["member_count"] == 1
    assert all(isinstance(tier, int) for tier in row["tiers_reached"])
    assert row["next_tier"] is None or isinstance(row["next_tier"], int)


def test_panel_overview_survives_onebot_failures(tmp_path, monkeypatch):
    module, plugin, _ = load_plugin(tmp_path)
    monkeypatch.setattr(module.timeutil, "now", lambda: FIXED)
    make_team(plugin, 20)
    FAKE_PLATFORM.bot.group_error = True

    async def failing_members(*args, **kwargs):
        return None

    monkeypatch.setattr(module, "group_members", failing_members)
    kind, data = panel_call(module, plugin, "panel_overview")
    assert kind == "json"
    assert data["bindings"][0]["group_name"] is None
    assert data["teams"][0]["group_name"] is None
    assert data["teams"][0]["members"][0]["label"] != "1001"
    FAKE_PLATFORM.bot.group_error = False
    FAKE_PLATFORM.bot.groups = [{"group_id": 123456, "group_name": "", "member_count": 3}]
    monkeypatch.setattr(
        FAKE_PLATFORM.bot,
        "call_action",
        lambda action, **kw: asyncio.sleep(
            0,
            result={"group_name": "回退群名"}
            if action == "get_group_info"
            else [{"group_id": 123456, "group_name": ""}],
        ),
    )
    _, fallback = panel_call(module, plugin, "panel_overview", query={"refresh": "true"})
    assert fallback["bindings"][0]["group_name"] == "回退群名"
    assert fallback["teams"][0]["group_name"] == "回退群名"


def test_panel_bot_and_group_contract(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    assert panel_call(module, plugin, "panel_bots") == ("json", {"bots": [{
        "platform_id": "aiocqhttp", "status": "connected", "self_id": "42", "nickname": "签到机器人",
    }]})
    assert panel_call(module, plugin, "panel_groups", query={"platform_id": "aiocqhttp"}) == (
        "json", {"groups": [{"group_id": "123456", "group_name": "测试群", "member_count": 3}]},
    )


def test_panel_bindings_and_delete(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    team = make_team(plugin)
    pair = {"platform_id": "aiocqhttp", "group_id": "123456"}
    result = panel_call(module, plugin, "panel_bindings", body={"bindings": [pair, pair]})
    assert result == ("json", {"bindings": [{**pair, "team_count": 1}]})
    assert plugin.store.is_bound("aiocqhttp", "123456")
    panel_call(module, plugin, "panel_bindings", body={"bindings": []})
    assert not plugin.store.is_bound("aiocqhttp", "123456")
    assert panel_call(module, plugin, "panel_delete_team", args=(team["team_id"],)) == (
        "json", {"deleted": team["team_id"]},
    )
    assert plugin.store.get_team(team["team_id"]) is None
    assert panel_call(module, plugin, "panel_delete_team", args=(team["team_id"],)) == (
        "error", "小队不存在", 404,
    )
def test_panel_clear_activity_clears_url_and_flow_map(tmp_path):
    """清空地址走专用接口：地址与流程编号映射一起清空，不被 400 拒绝。"""
    module, plugin, _ = load_plugin(tmp_path)
    before = plugin.store.settings_snapshot()
    assert before["activity_url"]
    assert before["activity_flow_map"]

    result = panel_call(module, plugin, "panel_clear_activity", body={})
    assert result[0] == "json"
    saved = plugin.store.settings_snapshot()
    assert saved["activity_url"] == ""
    assert saved["activity_flow_map"] == {}
    # 其余设置不受影响。
    assert saved["reminder_times"] == before["reminder_times"]


def test_panel_save_settings_rejects_flow_map_writes(tmp_path):
    """流程编号只能由解析写入，设置接口必须拒绝，避免塞进任意 flowId。"""
    module, plugin, _ = load_plugin(tmp_path)
    before = plugin.store.settings_snapshot()

    for body in (
        {"activity_flow_map": {"quota": 99999}},
        {"act_id": 30512},
        {"activity_url": "https://act.supercore.qq.com/supercore/act/next/index.html"},
        {"flow_quota": 99999},
        {"activity_start": "2026-12-01 00:00"},
    ):
        status, message, code = panel_call(module, plugin, "panel_save_settings", body=body)
        assert (status, code) == ("error", 400)
        assert "解析" in message
    # 拒绝时设置保持原样，不会写进半套配置。
    assert plugin.store.settings_snapshot() == before


def test_panel_save_settings_is_single_field_realtime(tmp_path):
    """实时保存每次只提交一个字段，其它字段保持原值。"""
    module, plugin, _ = load_plugin(tmp_path)
    before = plugin.store.settings_snapshot()
    assert panel_call(module, plugin, "panel_save_settings", body={
        "month_end_reset_time": "23:45",
    })[0] == "json"
    saved = plugin.store.settings_snapshot()
    assert saved["month_end_reset_time"] == "23:45"
    for key in ("reminder_times", "claim_before_minutes", "activity_url", "private_login_enabled"):
        assert saved[key] == before[key]


def test_panel_claim_progress_reports_each_task(tmp_path):
    """代领进度接口在内存里记录逐项状态，结束后不再返回 running。"""
    module, plugin, _ = load_plugin(tmp_path)
    team = make_team(plugin)
    member_id = "m-1"
    key = f"{team['team_id']}:{member_id}"
    assert panel_call(
        module, plugin, "panel_claim_progress",
        query={"team_id": team["team_id"], "member_id": member_id},
    ) == ("json", {"running": False})

    plugin._claim_progress[key] = {
        "team_id": team["team_id"],
        "member_id": member_id,
        "tasks": ["daily_checkin", "daily_login_reward"],
        "current": "daily_login_reward",
        "results": [{"task": "daily_checkin", "status": "claimed", "message": "已领取"}],
        "finished": False,
    }
    kind, data = panel_call(
        module, plugin, "panel_claim_progress",
        query={"team_id": team["team_id"], "member_id": member_id},
    )
    assert kind == "json"
    assert data["running"] is True
    assert data["current"] == "daily_login_reward"
    assert data["tasks"] == ["daily_checkin", "daily_login_reward"]
    assert data["results"] == [{"task": "daily_checkin", "status": "claimed", "message": "已领取"}]
    kind, _, status = panel_call(module, plugin, "panel_claim_progress", query={})
    assert kind == "error" and status == 400


def test_panel_settings_cannot_replace_bindings(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    calls = []

    class Scheduler:
        def reschedule(self, names):
            calls.append(names)

    plugin._scheduler = Scheduler()
    result = panel_call(module, plugin, "panel_save_settings", body={
        "reminder_times": ["12:30"], "claim_times": ["12:35"], "bindings": [],
    })
    assert result[0] == "json"
    assert plugin.store.settings_snapshot()["reminder_times"] == ["12:30"]
    # derive 模式下不接受自定义领取时刻，仍按提醒时刻推算。
    assert plugin.store.settings_snapshot()["claim_times"] == []
    assert plugin.store.settings_snapshot()["claim_time_source"] == "derive"
    assert plugin._claim_times() == ["12:20"]
    assert plugin.store.is_bound("aiocqhttp", "123456")
    assert calls == [{"reminder", "daily_claim", "paid_checkin", "supercore_rewards"}]


@pytest.mark.parametrize("method,args", [
    ("panel_overview", ()), ("panel_bots", ()), ("panel_groups", ()),
    ("panel_bindings", ()), ("panel_save_settings", ()),
    ("panel_delete_team", ("missing",)), ("panel_sync_points", ("missing",)),
    ("panel_set_goal", ("missing",)), ("panel_claim_progress", ()),
])
@pytest.mark.parametrize("username", [None])
def test_every_panel_endpoint_requires_username(tmp_path, method, args, username):
    module, plugin, _ = load_plugin(tmp_path)
    assert panel_call(module, plugin, method, args=args, username=username) == (
        "error", "未登录 Dashboard", 401,
    )


@pytest.mark.parametrize("bindings", [
    "invalid", [{"platform_id": "missing", "group_id": "123456"}],
    [{"platform_id": "aiocqhttp", "group_id": "not-a-group"}],
    [{"platform_id": "aiocqhttp", "group_id": ""}], [{}],
    [{"platform_id": "aiocqhttp", "group_id": str(i + 1)} for i in range(51)],
])
def test_panel_rejects_invalid_bindings_atomically(tmp_path, bindings):
    module, plugin, _ = load_plugin(tmp_path)
    before = plugin.store.settings_snapshot()
    result = panel_call(module, plugin, "panel_bindings", body={"bindings": bindings})
    assert result[0] == "error" and result[2] == 400
    assert plugin.store.settings_snapshot() == before


def test_panel_rejects_non_onebot_and_group_fetch_failure(tmp_path):
    module, plugin, context = load_plugin(tmp_path)
    other = types.SimpleNamespace(
        meta=lambda: types.SimpleNamespace(name="telegram", id="telegram"),
        status=types.SimpleNamespace(value="connected"),
    )
    context.platform_manager.platform_insts.append(other)
    assert len(panel_call(module, plugin, "panel_bots")[1]["bots"]) == 1
    for platform_id in ("missing", "telegram"):
        assert panel_call(module, plugin, "panel_groups", query={"platform_id": platform_id}) == (
            "error", "Bot 不存在", 404,
        )
    result = panel_call(module, plugin, "panel_bindings", body={
        "bindings": [{"platform_id": "telegram", "group_id": "123456"}],
    })
    assert result[0] == "error" and result[2] == 400
    FAKE_PLATFORM.bot.group_error = True
    assert panel_call(module, plugin, "panel_groups", query={"platform_id": "aiocqhttp"}) == (
        "error", "无法获取群列表", 502,
    )


def test_panel_rejects_invalid_payloads(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    for method in ("panel_bindings", "panel_save_settings"):
        result = panel_call(module, plugin, method, body=[])
        assert result[0] == "error" and result[2] == 400

def test_panel_bots_login_failure_is_nullable(tmp_path, monkeypatch):
    module, plugin, _ = load_plugin(tmp_path)
    original = FAKE_PLATFORM.bot.call_action

    async def unavailable(action, **kwargs):
        if action == "get_login_info":
            raise RuntimeError("login info unavailable")
        return await original(action, **kwargs)

    monkeypatch.setattr(FAKE_PLATFORM.bot, "call_action", unavailable)
    kind, data = panel_call(module, plugin, "panel_bots")
    assert kind == "json"
    assert data["bots"][0]["self_id"] is None
    assert data["bots"][0]["nickname"] is None


def test_status_reply_is_card_only_with_text_fallback(tmp_path, monkeypatch):
    module, plugin, _ = load_plugin(tmp_path)
    monkeypatch.setattr(module.timeutil, "now", lambda: FIXED)
    make_team(plugin, 5)
    results = consume(plugin.cmd_status(FakeEvent()))
    kind, chain = results[0].payload
    assert kind == "chain" and [type(item).__name__ for item in chain] == ["Image"]

    async def failing(*args, **kwargs):
        raise RuntimeError("t2i down")

    plugin.html_render = failing
    results = consume(plugin.cmd_status(FakeEvent()))
    assert results[0].payload[0] == "plain"
    assert "5 分" in results[0].payload[1]


def test_legacy_sync_command_keeps_manual_calibration(tmp_path):
    _, plugin, _ = load_plugin(tmp_path)
    team = make_team(plugin)
    consume(plugin.cmd_sync(FakeEvent(), points=5))
    assert plugin.store.manual_points(plugin.store.get_team(team["team_id"])) == 5


def test_reload_removes_stale_owned_panel_routes_and_terminate_unregisters(tmp_path):
    module, plugin, context = load_plugin(tmp_path)
    prefix = f"/{module.PLUGIN_NAME}/panel/"
    other = ("/another_plugin/panel/overview", object(), ["GET"], "other")
    context.registered_web_apis = [
        other, (prefix + "retired", plugin.panel_overview, ["GET"], "old"),
    ]
    original_register = context.register_web_api

    def register(route, handler, methods, desc):
        original_register(route, handler, methods, desc)
        context.registered_web_apis.append((route, handler, methods, desc))

    context.register_web_api = register
    fresh = module.SupercoreCheckin(context)
    routes = [route[0] for route in context.registered_web_apis]
    assert prefix + "retired" not in routes
    assert routes.count(prefix + "overview") == 1
    assert other in context.registered_web_apis
    asyncio.run(fresh.terminate())
    assert context.registered_web_apis == [other]


def test_panel_sync_points(tmp_path, monkeypatch):
    module, plugin, _ = load_plugin(tmp_path)
    team = make_team(plugin)
    kind, data = panel_call(module, plugin, "panel_sync_points", body={"points": 12}, args=(team["team_id"],))
    assert kind == "json" and data["points"] == 12 and data["synced"]["points"] == 12
    for body in ({"points": -1}, {"points": "12"}, {"points": True}, {"points": 10001}, []):
        result = panel_call(module, plugin, "panel_sync_points", body=body, args=(team["team_id"],))
        assert result[0] == "error" and result[2] == 400
    assert panel_call(module, plugin, "panel_sync_points", body={"points": 1}, args=("missing",)) == (
        "error", "小队不存在", 404,
    )


def test_help_specs_match_ast_registered_subcommands_exactly(tmp_path):
    import ast

    module, plugin, _ = load_plugin(tmp_path)
    source = (Path(module.__file__).resolve()).read_text(encoding="utf-8")
    tree = ast.parse(source)
    ast_subcommands: dict[str, str] = {}
    group_prefixes = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr == "command_group":
                    arg = dec.args[0]
                    group_prefixes[node.name] = module.COMMAND_GROUP if isinstance(arg, ast.Name) else arg.value
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            if (
                isinstance(dec.func, ast.Name)
                and dec.func.id == "_register_supercore_subcommand"
                and len(dec.args) >= 2
                and isinstance(dec.args[0], ast.Name)
                and dec.args[0].id in group_prefixes
                and isinstance(dec.args[1], ast.Constant)
                and isinstance(dec.args[1].value, str)
            ):
                ast_subcommands[f"{group_prefixes[dec.args[0].id]} {dec.args[1].value}"] = node.name
            elif (
                isinstance(dec.func, ast.Attribute)
                and isinstance(dec.func.value, ast.Name)
                and dec.func.value.id == "supercore"
                and dec.func.attr == "command"
                and dec.args
                and isinstance(dec.args[0], ast.Constant)
                and isinstance(dec.args[0].value, str)
            ):
                ast_subcommands[dec.args[0].value] = node.name

    registered = plugin.registered_subcommands()
    spec_map = {f"{spec['group']} {spec['name']}": spec["handler"] for spec in module.SUPERCORE_COMMAND_SPECS}
    assert registered == ast_subcommands
    assert spec_map == ast_subcommands
    for method_name in registered.values():
        assert callable(getattr(plugin, method_name, None))

    group_groups = plugin._help_groups("aiocqhttp:GroupMessage:123456", is_private=False)
    private_groups = plugin._help_groups("aiocqhttp:FriendMessage:1001", is_private=True)
    group_names = {item["name"] for grp in group_groups for item in grp["commands"]}
    private_names = {item["name"] for grp in private_groups for item in grp["commands"]}
    assert group_names | private_names == {spec["name"] for spec in module.SUPERCORE_COMMAND_SPECS}
    assert private_names == {"登录", "删除", "设置链接", "帮助"}
    assert "删除" in group_names
    assert "设置链接" in group_names
    assert "签到" in group_names and "签到" not in private_names
    assert [grp["category"] for grp in group_groups] == [
        "登录与凭证",
        "小队",
        "签到",
        "个人提醒",
        "超核专属",
        "功能开关",
        "设置",
    ]
    personal_group = next(
        grp for grp in group_groups if grp["category"] == "个人提醒"
    )
    assert [item["name"] for item in personal_group["commands"]] == [
        "退出队列",
        "失败提醒",
        "领奖提醒",
        "代领回执",
        "签到成功",
        "超核失败提醒",
        "提醒时段",
        "工作免打扰",
        "本群开",
        "本群关",
        "小队卡片",
    ]
    dnd_on = consume(plugin.cmd_workday_dnd(FakeEvent(sender="1001"), "开"))
    assert "已开启工作时间免打扰" in dnd_on[0].payload[1]
    dnd_view = consume(plugin.cmd_workday_dnd(FakeEvent(sender="1001"), ""))
    assert "工作时间免打扰：已开启" in dnd_view[0].payload[1]
    dnd_off = consume(plugin.cmd_workday_dnd(FakeEvent(sender="1001"), "关"))
    assert "已关闭工作时间免打扰" in dnd_off[0].payload[1]


def test_help_command_and_bare_supercore_across_scopes_and_fallback(tmp_path):
    import importlib
    from jinja2.sandbox import SandboxedEnvironment

    module, plugin, context = load_plugin(tmp_path)
    binding = importlib.import_module(module.__package__ + ".core.binding")
    make_team(plugin)
    context.config["wake_prefix"] = ["&"]

    rendered_calls: list[tuple[str, dict]] = []

    async def capture_render(template, data, options=None):
        rendered_calls.append((template, data, options))
        html = SandboxedEnvironment().from_string(template).render(**data)
        assert "超核指令帮助" in html
        return "http://example.com/help.png"

    plugin.html_render = capture_render

    # 1. Bound group: `超核 帮助` and bare `超核`
    for handler_name, text in (("cmd_help", "超核 帮助"), ("cmd_bare_supercore", "超核")):
        ev = FakeEvent(group_id="123456", sender="1001", text=text)
        res = consume(getattr(plugin, handler_name)(ev))
        assert len(res) == 1 and res[0].payload[0] == "chain"
        assert ev.stopped is True
    _, group_data, group_opts = rendered_calls[-1]
    assert group_opts == dict(module.cards.RENDER_OPTIONS)
    group_html = SandboxedEnvironment().from_string(rendered_calls[-1][0]).render(**group_data)
    assert "&amp;超核 签到" in group_html
    assert "&amp;超核 状态" in group_html
    assert "仅 Bot 管理员" in group_html
    assert "群管 / Bot 管理员" in group_html
    assert "删除" in [
        item["name"] for grp in group_data["groups"] for item in grp["commands"]
    ]

    # 2. Private chat (member of bound group): `超核 帮助` and bare `超核`
    for handler_name, text in (("cmd_help", "超核 帮助"), ("cmd_bare_supercore", "超核")):
        priv_ev = FakeEvent(group_id="", sender="1001", text=text)
        priv_ev.unified_msg_origin = "aiocqhttp:FriendMessage:1001"
        res = consume(getattr(plugin, handler_name)(priv_ev))
        assert len(res) == 1 and res[0].payload[0] == "chain"
        assert priv_ev.stopped is True
    _, priv_data, _ = rendered_calls[-1]
    priv_items = [item["name"] for grp in priv_data["groups"] for item in grp["commands"]]
    assert priv_items == ["登录", "删除", "设置链接", "帮助"]

    # 3. Private chat (outsider not in bound group): silent
    for handler_name, text in (("cmd_help", "超核 帮助"), ("cmd_bare_supercore", "超核")):
        outsider_ev = FakeEvent(group_id="", sender="999999", text=text)
        outsider_ev.unified_msg_origin = "aiocqhttp:FriendMessage:999999"
        assert consume(getattr(plugin, handler_name)(outsider_ev)) == []
        assert outsider_ev.stopped is False

    # 4. Unbound group: silent (both filter and handler)
    gate = binding.BoundGroupFilter(False)
    for text in ("超核 帮助", "超核"):
        unbound_ev = FakeEvent(group_id="654321", sender="1001", admin=True, text=text)
        assert gate.filter(unbound_ev, {}) is False
        assert consume(plugin.cmd_help(unbound_ev)) == []
        assert consume(plugin.cmd_bare_supercore(unbound_ev)) == []
        assert unbound_ev.stopped is False

    # BoundGroupFilter intercepts bare `超核` so AstrBot never emits built-in command tree
    assert gate.filter(FakeEvent(group_id="123456", text="超核"), {}) is False
    assert gate.filter(FakeEvent(group_id="123456", text="超核 帮助"), {}) is True
    priv_help_ev = FakeEvent(group_id="", sender="1001", text="超核 帮助")
    assert gate.filter(priv_help_ev, {}) is True

    # 5. Render failure falls back to plain text in both group and private
    async def fail_render(*args, **kwargs):
        raise RuntimeError("render boom")

    plugin.html_render = fail_render
    fallback_group = consume(plugin.cmd_help(FakeEvent(group_id="123456", sender="1001", text="超核 帮助")))
    assert fallback_group[0].payload[0] == "plain"
    group_text = fallback_group[0].payload[1]
    assert "&超核 签到" in group_text
    assert "（仅 Bot 管理员）" in group_text
    assert "&超核凭证 删除" in group_text

    priv_ev2 = FakeEvent(group_id="", sender="1001", text="超核")
    priv_ev2.unified_msg_origin = "aiocqhttp:FriendMessage:1001"
    fallback_priv = consume(plugin.cmd_bare_supercore(priv_ev2))
    assert fallback_priv[0].payload[0] == "plain"
    priv_text = fallback_priv[0].payload[1]
    assert "&超核凭证 登录" in priv_text
    assert "&超核凭证 删除" in priv_text
    assert "&超核 签到" not in priv_text


def test_bare_supercore_is_not_registered_as_command_to_avoid_conflict(tmp_path):
    """裸「超核」处理器不能再注册成指令，否则与「超核」指令组同名冲突。"""
    import importlib

    module, plugin, _ = load_plugin(tmp_path)
    binding = importlib.import_module(module.__package__ + ".core.binding")

    assert module.COMMAND_GROUP == "超核"
    # 3) 过滤器行为：只认被唤醒的裸词
    gate = binding.BareGroupCommandFilter(False)
    assert gate.filter(FakeEvent(group_id="123456", text="超核"), {}) is True
    assert gate.filter(FakeEvent(group_id="123456", text="超核", wake=False), {}) is False
    assert gate.filter(FakeEvent(group_id="123456", text="超核 帮助"), {}) is False
    assert gate.filter(FakeEvent(group_id="123456", text="超核签到"), {}) is False
    assert gate.filter(FakeEvent(group_id="123456", text=" 超核   "), {}) is True
    assert gate.filter(FakeEvent(group_id="", text="超核"), {}) is True

    # 4) 门禁仍把裸「超核」交给该处理器，而不是指令组抛命令树
    assert binding.BoundGroupFilter(False).filter(
        FakeEvent(group_id="123456", text="超核"), {}
    ) is False


def test_set_activity_url_command_requires_bot_admin_and_valid_url(tmp_path, monkeypatch):
    module, plugin, _ = load_plugin(tmp_path)
    make_team(plugin)
    url = "https://act.supercore.qq.com/supercore/act/newcycle/index.html"

    # 1) 普通成员被拒，且不写设置
    before = plugin.store.settings_snapshot()["activity_url"]
    member = FakeEvent(sender="1001", admin=False, text=f"超核 设置链接 {url}")
    assert "需要 Bot 管理员" in consume(plugin.cmd_set_activity_url(member, url))[0].payload[1]
    assert plugin.store.settings_snapshot()["activity_url"] == before

    # 2) 群管也不行
    group = types.SimpleNamespace(group_owner="1001", group_admins=["1001"])
    admin_group = FakeEvent(sender="1001", admin=False, group=group, text=f"超核 设置链接 {url}")
    assert "需要 Bot 管理员" in consume(plugin.cmd_set_activity_url(admin_group, url))[0].payload[1]

    # 3) 解析失败时不写入：活动地址与编号都保持原样，并给出原因。
    async def failing_parse(target):
        raise module.ActivityParseError("静态资源返回 HTTP 404")

    monkeypatch.setattr(module, "parse_activity_page", failing_parse)
    bot_admin = FakeEvent(sender="1001", admin=True, text=f"超核 设置链接 {url}")
    failed = consume(plugin.cmd_set_activity_url(bot_admin, url))[0].payload[1]
    assert "活动页解析失败，请检查链接或稍后重试" in failed
    assert "HTTP 404" not in failed
    assert plugin.store.settings_snapshot()["activity_url"] == before

    # 4) 解析成功才写入，且回复里带 actId 与流程条数。
    async def ok_parse(target):
        return {
            "activity_url": target,
            "act_id": 31015,
            "activity_name": "虚构活动",
            "uo_id": "",
            "page_id": "P",
            "via_source": "C31015",
            "api_host": "",
            "route": "/amp2.WPESrv/WPEIndex",
            "route_verified": True,
            "activity_start": "2026-11-01 00:00",
            "activity_end": "2026-11-30 23:59",
            "flows": dict(TEST_FLOW_MAP),
            "tier_amounts": [198, 328, 648, 1280, 1980, 3280],
        }

    monkeypatch.setattr(module, "parse_activity_page", ok_parse)
    result = consume(plugin.cmd_set_activity_url(bot_admin, url))[0].payload[1]
    assert url in result and "31015" in result
    saved = plugin.store.settings_snapshot()
    assert saved["activity_url"] == url
    assert saved["act_id"] == 31015
    assert saved["activity_flow_map"]["quota"] == TEST_FLOW_MAP["quota"]

    # 5) 空参数给出用法提示，不写入
    plugin.store.clear_activity_url()
    usage = consume(plugin.cmd_set_activity_url(FakeEvent(admin=True), ""))[0].payload[1]
    assert "用法" in usage
    assert plugin.store.settings_snapshot()["activity_url"] == ""

    # 6) 非法 URL 在解析前就被拒，不写入
    for bad in (
        "https://act.supercore.qq.com/index.html?team_inv_code=abc",
        "https://act.supercore.qq.com/index.html#frag",
        "act.supercore.qq.com/index.html",
        "ftp://act.supercore.qq.com/index.html",
    ):
        ev = FakeEvent(admin=True, text=f"超核 设置链接 {bad}")
        reply = consume(plugin.cmd_set_activity_url(ev, bad))[0].payload[1]
        assert "http" in reply or "查询参数" in reply or "片段" in reply
        assert plugin.store.settings_snapshot()["activity_url"] == ""


def test_set_activity_url_command_works_in_private_and_unbound_group(tmp_path, monkeypatch):
    import importlib

    module, plugin, _ = load_plugin(tmp_path)
    binding = importlib.import_module(module.__package__ + ".core.binding")
    url = "https://act.supercore.qq.com/supercore/act/x/index.html"

    # 门禁：私聊放行带参数的设置链接
    gate = binding.BoundGroupFilter(False)
    priv = FakeEvent(group_id="", sender="1001", text=f"超核 设置链接 {url}")
    priv.unified_msg_origin = "aiocqhttp:FriendMessage:1001"
    assert gate.filter(priv, {}) is True
    assert gate.filter(FakeEvent(group_id="", text="超核 设置链接"), {}) is True
    assert gate.filter(FakeEvent(group_id="", text="超核 设置链接xx"), {}) is False

    # 未绑定群：静默，不写设置
    plugin.store.clear_activity_url()
    unbound = FakeEvent(group_id="654321", admin=True, text=f"超核 设置链接 {url}")
    assert consume(plugin.cmd_set_activity_url(unbound, url)) == []
    assert plugin.store.settings_snapshot()["activity_url"] == ""

    # 私聊：Bot 管理员可设置
    async def ok_parse(target):
        return {
            "activity_url": target,
            "act_id": 31015,
            "activity_name": "虚构活动",
            "uo_id": "",
            "page_id": "P",
            "via_source": "C31015",
            "api_host": "",
            "route": "/amp2.WPESrv/WPEIndex",
            "route_verified": True,
            "activity_start": "2026-11-01 00:00",
            "activity_end": "2026-11-30 23:59",
            "flows": dict(TEST_FLOW_MAP),
            "tier_amounts": [198, 328, 648, 1280, 1980, 3280],
        }

    monkeypatch.setattr(module, "parse_activity_page", ok_parse)
    admin_priv = FakeEvent(group_id="", admin=True, text=f"超核 设置链接 {url}")
    admin_priv.unified_msg_origin = "aiocqhttp:FriendMessage:1001"
    consume(plugin.cmd_set_activity_url(admin_priv, url))
    assert plugin.store.settings_snapshot()["activity_url"] == url


def test_month_end_reset_time_is_configurable_and_ordered_after_summary(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    settings = plugin.store.settings_snapshot()
    assert settings["month_end_reset_time"] == "23:59"

    # 关闭兜底后可提前解散时刻，并影响调度计算。
    plugin.store.update_settings({"fallback_claim_time": "", "month_end_reset_time": "20:30"})
    assert plugin.store.settings_snapshot()["month_end_reset_time"] == "20:30"
    fire = plugin._next_month_end_reset(
        datetime(2026, 11, 2, 10, 0, tzinfo=TZ)
    )
    assert fire is not None and (fire.hour, fire.minute) == (20, 30)
    assert fire.day == 30  # 11 月最后一天

    # 留空表示不重置
    plugin.store.update_settings({"month_end_reset_time": ""})
    assert plugin._next_month_end_reset(datetime(2026, 11, 2, 10, 0, tzinfo=TZ)) is None

    # 月末总结必须早于重置
    for summary, reset in (("23:59", "23:59"), ("23:00", "12:00")):
        with pytest.raises(module.SettingsError):
            plugin.store.update_settings(
                {"monthly_summary_time": summary, "month_end_reset_time": reset}
            )


def test_credential_check_schedule_defaults_and_interval(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    now = datetime(2026, 11, 2, 10, 0, tzinfo=TZ)
    # 默认关闭：未开启时调度器不排期。
    assert plugin._next_credential_check(now) is None

    # 波动设为 0 时是严格固定间隔。
    plugin.store.update_settings({
        "credential_check_enabled": True,
        "credential_check_jitter_minutes": 0,
    })
    assert plugin._next_credential_check(now) == datetime(2026, 11, 2, 11, 0, tzinfo=TZ)

    plugin.store.update_settings({"credential_check_interval_minutes": 45})
    assert plugin._next_credential_check(now) == datetime(2026, 11, 2, 10, 45, tzinfo=TZ)
    plugin.store.update_settings({"credential_check_enabled": False})
    assert plugin._next_credential_check(now) is None


def test_credential_check_jitter_stays_within_interval_bounds(tmp_path, monkeypatch):
    module, plugin, _ = load_plugin(tmp_path)
    now = datetime(2026, 11, 2, 10, 0, tzinfo=TZ)
    plugin.store.update_settings({
        "credential_check_enabled": True,
        "credential_check_interval_minutes": 60,
        "credential_check_jitter_minutes": 20,
    })
    # 固定随机值以断言边界：偏移量落在 [interval - jitter, interval + jitter]。
    for draw, expected_minutes in ((20, 80), (-20, 40), (0, 60)):
        monkeypatch.setattr(module.random, "randint", lambda a, b, _d=draw: _d)
        assert plugin._next_credential_check(now) == now + timedelta(
            minutes=expected_minutes
        )

    # 波动大于等于间隔会被设置校验拒绝，调度层仍保证结果为正。
    plugin.store.update_settings({"credential_check_jitter_minutes": 0})
    monkeypatch.setattr(module.random, "randint", lambda a, b: -60)
    assert plugin._next_credential_check(now) == now + timedelta(minutes=60)


def test_activity_link_check_times_default_and_validation(tmp_path):
    module, plugin, _ = load_plugin(tmp_path)
    assert plugin.store.settings_snapshot()["activity_link_check_times"] == ["12:00", "18:00"]
    assert plugin._link_check_times() == ["12:00", "18:00"]

    plugin.store.update_settings({"activity_link_check_times": ["09:00", "21:30"]})
    assert plugin._link_check_times() == ["09:00", "21:30"]

    # 留空则不巡检
    plugin.store.update_settings({"activity_link_check_times": []})
    assert plugin._link_check_times() == []

    # 单位数小时会被规范化，而不是报错
    plugin.store.update_settings({"activity_link_check_times": ["9:00"]})
    assert plugin._link_check_times() == ["09:00"]

    for bad in (["12:00", "12:00"], ["noon"], ["24:00"], "12:00"):
        with pytest.raises(module.SettingsError):
            plugin.store.update_settings({"activity_link_check_times": bad})


def test_activity_link_check_notifies_admins_only_when_url_missing(tmp_path):
    module, plugin, context = load_plugin(tmp_path)
    make_team(plugin)  # binds aiocqhttp:123456
    context.config["admins_id"] = ["1001", "1002", "astrbot"]
    FAKE_PLATFORM.bot.friends = [{"user_id": 1001}, {"user_id": 1002}]

    sent: list[tuple[str, object]] = []

    async def capture_send(umo, chain):
        sent.append((umo, chain))

    context.send_message = capture_send

    # 1) 链接已设置 -> 静默，也不查好友列表
    assert plugin.store.settings_snapshot()["activity_url"]
    run(plugin._run_activity_link_check())
    assert sent == []

    # 2) 链接为空 -> 私聊绑定 Bot 的好友管理员；非 QQ 号的占位 ID 不发送
    plugin.store.clear_activity_url()
    run(plugin._run_activity_link_check())
    assert [umo for umo, _ in sent] == [
        "aiocqhttp:FriendMessage:1001",
        "aiocqhttp:FriendMessage:1002",
    ]

    # 3) 不是该 Bot 好友的管理员跳过，不试发
    sent.clear()
    FAKE_PLATFORM.bot.friends = [{"user_id": 1002}]
    run(plugin._run_activity_link_check())
    assert [umo for umo, _ in sent] == ["aiocqhttp:FriendMessage:1002"]

    # 4) 好友列表读取失败 -> 整个实例跳过
    sent.clear()
    FAKE_PLATFORM.bot.friend_error = True
    run(plugin._run_activity_link_check())
    assert sent == []
    FAKE_PLATFORM.bot.friend_error = False

    # 5) 没有管理员时不发消息，也不抛异常
    context.config["admins_id"] = []
    run(plugin._run_activity_link_check())
    assert sent == []


def test_activity_link_check_only_uses_bots_with_bound_groups(tmp_path):
    module, plugin, context = load_plugin(tmp_path)
    context.config["admins_id"] = ["1001"]
    other_bot_calls = []

    class OtherBot:
        async def call_action(self, action, **kwargs):
            other_bot_calls.append(action)
            return [{"user_id": 1001}]

    context.platform_manager.platform_insts.append(types.SimpleNamespace(
        bot=OtherBot(),
        meta=lambda: types.SimpleNamespace(name="aiocqhttp", id="spare"),
        status=types.SimpleNamespace(value="connected"),
    ))
    sent: list[str] = []

    async def capture_send(umo, chain):
        sent.append(umo)

    context.send_message = capture_send
    plugin.store.clear_activity_url()

    # 没有任何绑定群：两个 Bot 都不发，也不查好友列表
    plugin.store.update_settings({"bindings": []})
    run(plugin._run_activity_link_check())
    assert sent == [] and other_bot_calls == []

    # 只绑定了 aiocqhttp 的群：只有它发，未绑定群的 spare 不发也不查
    plugin.store.update_settings({"bindings": [{"platform_id": "aiocqhttp", "group_id": "123456"}]})
    run(plugin._run_activity_link_check())
    assert sent == ["aiocqhttp:FriendMessage:1001"]
    assert other_bot_calls == []


def test_activity_link_check_ignores_activity_active_gate(tmp_path):
    """巡检任务本身用于处理链接缺失，不能被 _activity_active 拦掉。"""
    module, plugin, context = load_plugin(tmp_path)
    make_team(plugin)
    context.config["admins_id"] = ["1001"]
    sent: list[str] = []

    async def capture_send(umo, chain):
        sent.append(umo)

    context.send_message = capture_send
    plugin.store.clear_activity_url()
    # 活动周期之外也必须触发
    plugin.store.update_settings(
        {"activity_start": "2026-01-01 00:00", "activity_end": "2026-01-31 23:59"}
    )
    assert not plugin._activity_active(
        datetime(2026, 11, 2, 10, 0, tzinfo=TZ), plugin._activity_settings()
    )
    run(plugin._run_activity_link_check())
    assert sent == ["aiocqhttp:FriendMessage:1001"]


def test_activity_link_missing_card_renders_and_falls_back(tmp_path):
    from jinja2.sandbox import SandboxedEnvironment

    module, plugin, context = load_plugin(tmp_path)
    settings = plugin.store.settings_snapshot()
    template, data = module.reminder.compose_link_missing_card(
        settings=settings,
        command_hint="超核 设置链接 <活动页 URL>",
        reset_time=settings["month_end_reset_time"],
    )
    html = SandboxedEnvironment().from_string(template).render(**data)
    assert "本期活动链接为空" in html
    assert "超核 设置链接" in html
    assert "23:59" in html

    # 渲染失败时降级为纯文本，仍包含关键信息
    assert "23:59" in plugin._link_missing_text(settings)
    assert "设置链接" in plugin._link_missing_text(settings)


def test_logo_and_packaging_manifest_and_version_consistency(tmp_path):
    import tomllib
    import zipfile
    import yaml
    from PIL import Image
    from scripts import package_plugin

    root = Path(__file__).resolve().parent.parent
    logo_path = root / "logo.png"
    manage_logo_path = root / "pages" / "manage" / "logo.png"
    favicon_path = root / "pages" / "manage" / "favicon.png"
    svg_path = root / "docs" / "logo.svg"
    assert logo_path.is_file()
    assert manage_logo_path.is_file()
    assert favicon_path.is_file()
    assert svg_path.is_file()
    with Image.open(logo_path) as img:
        assert img.format == "PNG"
        assert img.size == (256, 256)
    with Image.open(manage_logo_path) as img:
        assert img.format == "PNG"
        assert img.size == (96, 96)
    with Image.open(favicon_path) as img:
        assert img.format == "PNG"
        assert img.size == (32, 32)
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    only_include = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["only-include"]
    assert "logo.png" in only_include
    assert "logo.png" in package_plugin.REQUIRED_ROOT_FILES
    assert "logo.png" in package_plugin.iter_package_files()
    assert "docs/logo.svg" not in package_plugin.iter_package_files()

    archive_path = package_plugin.build_archive(tmp_path / "plugin.zip")
    plugin_name = package_plugin.read_plugin_name()
    with zipfile.ZipFile(archive_path) as zf:
        names = set(zf.namelist())
        assert f"{plugin_name}/logo.png" in names
        assert f"{plugin_name}/pages/manage/logo.png" in names
        assert f"{plugin_name}/pages/manage/favicon.png" in names
        assert f"{plugin_name}/core/holidays/2026.json" in names
        assert f"{plugin_name}/core/holidays/2027.json" in names
        assert f"{plugin_name}/core/holidays/LICENSE" in names
        license_text = zf.read(f"{plugin_name}/core/holidays/LICENSE").decode("utf-8")
        assert "MIT License" in license_text and "NateScarlet" in license_text
        assert not any(name.endswith("logo.svg") or name.endswith("logo-source.png") for name in names)
        with zf.open(f"{plugin_name}/logo.png") as logo_in_zip:
            with Image.open(logo_in_zip) as zipped_img:
                assert zipped_img.format == "PNG"
                assert zipped_img.size == (256, 256)

    module, _, _ = load_plugin(tmp_path / "data")
    meta = yaml.safe_load((root / "metadata.yaml").read_text(encoding="utf-8"))
    uv_lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    lock_pkg = next(
        pkg for pkg in uv_lock["package"]
        if pkg["name"] == pyproject["project"]["name"]
    )
    assert meta["version"] == module.PLUGIN_VERSION
    assert meta["version"] == f"v{pyproject['project']['version']}"
    assert lock_pkg["version"] == pyproject["project"]["version"]


def test_readme_command_table_links_images_and_package_dependency_hint(tmp_path):
    import re
    import subprocess
    from PIL import Image

    root = Path(__file__).resolve().parent.parent
    readme_text = (root / "README.md").read_text(encoding="utf-8")

    # 2) README 中的本地相对链接与图片均存在且可读
    targets = set(re.findall(r"!\[[^\]]*\]\(([^)]+)\)|\[[^\]]+\]\(([^)]+)\)", readme_text))
    local_paths = {t[0] or t[1] for t in targets} | set(
        re.findall(r'<img\s+[^>]*src="([^"]+)"', readme_text)
    )
    for ref in sorted(local_paths):
        if ref.startswith(("http://", "https://", "#")):
            continue
        target_path = root / ref.split("#", 1)[0]
        assert target_path.is_file(), f"Missing README target: {ref}"
        if target_path.suffix.lower() == ".png":
            with Image.open(target_path) as im:
                assert im.size[0] > 0 and im.size[1] > 0

    for required_img in (
        "docs/images/status-light.png",
        "docs/images/status-dark.png",
        "docs/images/help-light.png",
        "docs/images/help-dark.png",
        "docs/images/manage-light.png",
        "docs/images/manage-dark.png",
    ):
        assert required_img in local_paths

    # 3) 打包脚本缺少 PyYAML 时打印可执行的安装与打包提示
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import builtins, runpy; real_import = builtins.__import__; "
            "builtins.__import__ = lambda name, *a, **k: (_ for _ in ()).throw(ImportError('no yaml')) if name == 'yaml' else real_import(name, *a, **k); "
            f"runpy.run_path({str(root / 'scripts/package_plugin.py')!r}, run_name='__main__')",
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "uv run --extra dev python scripts/package_plugin.py" in proc.stderr
    assert "PyYAML" in proc.stderr


def test_cmd_login_wechat_and_qq_channel_selection_and_validation(tmp_path):
    import importlib

    module, plugin, _ = load_plugin(tmp_path)
    binding = importlib.import_module(module.__package__ + ".core.binding")
    gate = binding.BoundGroupFilter(False)

    # Private chat filter accepts both bare `超核凭证 登录` and `超核凭证 登录 微信` / `超核凭证 登录 QQ`
    for text in ("超核凭证 登录", "超核凭证 登录 微信", "超核凭证 登录 wx", "超核凭证 登录 QQ"):
        priv = FakeEvent(group_id="", sender="1001", text=text)
        assert gate.filter(priv, {}) is True

    # Invalid channel argument returns usage error without starting a login session
    bad_ev = FakeEvent(group_id="123456", sender="1001", text="超核凭证 登录 微博")
    bad_res = consume(plugin.cmd_login(bad_ev, "微博"))
    assert len(bad_res) == 1
    assert "QQ 或 微信" in bad_res[0].payload[1]
    assert "1001" not in plugin._login_sessions

    # Valid WeChat channel creates a session with login_channel == "wx"
    wx_ev = FakeEvent(group_id="123456", sender="1001", text="超核凭证 登录 微信")
    consume(plugin.cmd_login(wx_ev, "微信"))
    assert plugin._login_sessions["1001"]["login_channel"] == "wx"
    asyncio.run(plugin._cancel_login("1001"))

    # Default channel creates a session with login_channel == "qq"
    qq_ev = FakeEvent(group_id="123456", sender="1001", text="超核凭证 登录")
    consume(plugin.cmd_login(qq_ev))
    assert plugin._login_sessions["1001"]["login_channel"] == "qq"
    asyncio.run(plugin._cancel_login("1001"))
