"""#25 通知群订阅的纯函数与 users.json 持久化。"""

import pytest

from core import notify
from core.store import SettingsError, Store

PLATFORM = "aiocqhttp"
GROUP = "123456"
OTHER = "654321"
ALICE = "990000101"
BOB = "990000102"


def make_store(tmp_path):
    return Store(tmp_path / "data")


def server_team(**overrides):
    team = {
        "platform_id": PLATFORM,
        "group_id": GROUP,
        "umo": f"{PLATFORM}:GroupMessage:{GROUP}",
        "server_team_id": "7001",
        "members": [ALICE],
        "activity_order": ["m1", "m2"],
        "activity_members": {
            "m1": {"member_id": "m1", "uid": ALICE, "reminder_qq": ALICE},
            "m2": {"member_id": "m2", "uid": "wx-sample", "reminder_qq": None},
        },
    }
    team.update(overrides)
    return team


# ---- 归一化与校验 ----


def test_clean_groups_keeps_none_distinct_from_empty_list():
    """None = 从未设置；[] = 显式不订阅。混为一谈会让「此处不通知」失效。"""
    assert notify.clean_groups(None) is None
    assert notify.clean_groups([]) == []
    assert notify.clean_groups("garbage") is None


def test_clean_groups_drops_invalid_items_and_duplicates():
    cleaned = notify.clean_groups(
        [
            {"platform_id": PLATFORM, "group_id": GROUP},
            {"platform_id": PLATFORM, "group_id": GROUP},
            {"platform_id": PLATFORM, "group_id": "abc"},
            {"platform_id": "", "group_id": GROUP},
            "not-a-dict",
            {"platform_id": PLATFORM, "group_id": OTHER},
        ]
    )
    assert cleaned == [
        {"platform_id": PLATFORM, "group_id": GROUP},
        {"platform_id": PLATFORM, "group_id": OTHER},
    ]


def test_parse_groups_rejects_invalid_input_instead_of_silently_dropping():
    assert notify.parse_groups([]) == []
    assert notify.parse_groups(None) is None
    for bad in ("x", [{"platform_id": PLATFORM, "group_id": "abc"}], [{}], ["x"]):
        with pytest.raises(notify.NotifyError):
            notify.parse_groups(bad)


def test_parse_groups_caps_subscription_count():
    too_many = [
        {"platform_id": PLATFORM, "group_id": str(100000 + index)}
        for index in range(notify.MAX_NOTIFY_GROUPS + 1)
    ]
    with pytest.raises(notify.NotifyError, match="最多订阅"):
        notify.parse_groups(too_many)


# ---- 默认值与订阅判定 ----


def test_member_in_registration_group_defaults_to_that_group_only():
    groups = notify.subscribed_groups(server_team(), ALICE, None)
    assert groups == [{"platform_id": PLATFORM, "group_id": GROUP}]


def test_member_outside_queue_defaults_to_no_subscription():
    """不在登记群提醒队列里的队员默认一个群都不订阅。"""
    assert notify.subscribed_groups(server_team(members=[]), ALICE, None) == []


def test_explicit_empty_list_overrides_default():
    team = server_team()
    assert notify.subscribes_to(team, ALICE, None, PLATFORM, GROUP) is True
    assert notify.subscribes_to(team, ALICE, [], PLATFORM, GROUP) is False


def test_explicit_groups_are_used_verbatim():
    team = server_team()
    stored = [
        {"platform_id": PLATFORM, "group_id": OTHER},
        {"platform_id": PLATFORM, "group_id": GROUP},
    ]
    assert notify.subscribes_to(team, ALICE, stored, PLATFORM, OTHER) is True
    assert notify.subscribes_to(team, ALICE, stored, PLATFORM, GROUP) is True
    assert notify.subscribes_to(team, ALICE, stored, "other-bot", GROUP) is False


def test_group_subscribers_only_returns_people_subscribed_to_that_group():
    team = server_team(members=[ALICE, BOB])
    stored = {ALICE: None, BOB: [{"platform_id": PLATFORM, "group_id": OTHER}]}
    in_group_a = notify.group_subscribers(
        team,
        platform_id=PLATFORM,
        group_id=GROUP,
        people=[ALICE, BOB],
        stored_lookup=stored.get,
    )
    assert in_group_a == [ALICE]
    in_group_b = notify.group_subscribers(
        team,
        platform_id=PLATFORM,
        group_id=OTHER,
        people=[ALICE, BOB],
        stored_lookup=stored.get,
    )
    assert in_group_b == [BOB]


def test_team_people_covers_queue_and_mapped_members():
    team = server_team()
    team["activity_members"]["m2"]["reminder_qq"] = BOB
    assert notify.team_people(team) == [ALICE, BOB]


# ---- 身份识别 ----


def test_resolve_member_prefers_existing_mapping():
    team = server_team()
    assert notify.resolve_member(team, ALICE) == "m1"
    assert notify.resolve_member(team, BOB) is None


def test_resolve_member_falls_back_to_credential_owner():
    team = server_team()
    assert notify.resolve_member(team, BOB, credential_owner="wx-sample") == "m2"


def test_resolve_member_returns_none_for_stranger():
    assert notify.resolve_member(server_team(), "999", credential_owner="nobody") is None


def test_wants_card_defaults_to_false():
    assert notify.wants_card(qq=ALICE, stored_lookup={}.get) is False
    stored = {ALICE: {"notify_card": True}}
    assert notify.wants_card(qq=ALICE, stored_lookup=stored.get) is True


# ---- users.json 持久化 ----


def test_new_user_entry_starts_unset(tmp_path):
    store = make_store(tmp_path)
    assert store.notify_groups(PLATFORM, ALICE) is None
    assert store.notify_card_enabled(PLATFORM, ALICE) is False


def test_subscription_survives_reload(tmp_path):
    store = make_store(tmp_path)
    store.update_user_settings(
        PLATFORM,
        ALICE,
        notify_groups=[{"platform_id": PLATFORM, "group_id": OTHER}],
        notify_card=True,
    )
    restored = make_store(tmp_path)
    assert restored.notify_groups(PLATFORM, ALICE) == [
        {"platform_id": PLATFORM, "group_id": OTHER}
    ]
    assert restored.notify_card_enabled(PLATFORM, ALICE) is True


def test_clearing_subscription_writes_empty_list_not_none(tmp_path):
    store = make_store(tmp_path)
    store.update_user_settings(PLATFORM, ALICE, notify_groups=[])
    assert store.notify_groups(PLATFORM, ALICE) == []
    assert make_store(tmp_path).notify_groups(PLATFORM, ALICE) == []


def test_omitting_field_leaves_other_prefs_intact(tmp_path):
    store = make_store(tmp_path)
    store.update_user_settings(PLATFORM, ALICE, notify_card=True)
    store.update_user_settings(PLATFORM, ALICE, reminder_windows=["18:00-24:00"])
    prefs = store.user_settings(PLATFORM, ALICE)
    assert prefs["notify_card"] is True
    assert prefs["notify_groups"] is None
    assert prefs["reminder_windows"] == ["18:00-24:00"]


def test_invalid_subscription_is_rejected_without_writing(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(SettingsError):
        store.update_user_settings(PLATFORM, ALICE, notify_groups="nope")
    with pytest.raises(SettingsError):
        store.update_user_settings(PLATFORM, ALICE, notify_card="yes")
    assert store.notify_groups(PLATFORM, ALICE) is None
    assert store.notify_card_enabled(PLATFORM, ALICE) is False


def test_legacy_users_file_without_new_fields_loads_as_unset(tmp_path):
    import json

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "users.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "users": {PLATFORM: {ALICE: {"failure_notify": True}}},
            }
        ),
        encoding="utf-8",
    )
    store = Store(data_dir)
    assert store.notify_groups(PLATFORM, ALICE) is None
    assert store.notify_card_enabled(PLATFORM, ALICE) is False
    assert store.failure_notify_enabled(PLATFORM, ALICE) is True
