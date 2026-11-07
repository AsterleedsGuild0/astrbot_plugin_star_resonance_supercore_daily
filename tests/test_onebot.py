from core.onebot import membership_check


TEAM = {"members": ["1001", "1002", "1003"]}


def members(*ids):
    return [{"user_id": int(item)} for item in ids]


def test_missing_group_data_is_unknown():
    assert membership_check(None, "1", TEAM) == (False, [], "target_existence_unknown")
    assert membership_check(members("1"), None, TEAM) == (False, [], "target_existence_unknown")


def test_bot_not_in_group():
    ok, present, reason = membership_check(members("1001", "1002"), "1", TEAM)
    assert (ok, present, reason) == (False, [], "group_membership_missing")


def test_filters_members_not_in_group():
    ok, present, reason = membership_check(members("1", "1001", "1003"), "1", TEAM)
    assert ok is True
    assert present == ["1001", "1003"]
    assert reason is None


def test_no_team_member_left_in_group_still_sends_card():
    """#25：队员可以只在其他已绑定群被 @，登记群仍要发卡片与名单。"""
    ok, present, reason = membership_check(members("1", "9999"), "1", TEAM)
    assert ok is True
    assert present == []
    assert reason is None
