from datetime import datetime
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

try:  # 优先使用真实的 AstrBot 安装
    import astrbot  # noqa: F401
except ImportError:
    sys.path.append(str(PLUGIN_ROOT / "tests" / "stubs"))


# 测试专用的一期活动编号。生产代码里没有任何硬编码编号：默认必须为空，
# 由用户设置活动地址后解析得到。测试用例需要一组具体编号才能覆盖请求逻辑，
# 所以在这里显式提供，由各测试模块在构造 Store 后调用 apply_test_activity。
# 不做自动注入：部分用例要断言「非法输入不落盘」，自动写入会破坏该断言。
TEST_ACTIVITY_URL = (
    "https://act.supercore.qq.com/supercore/act/ab0922188bc984de4a956f78c6bcd7ce4/index.html"
)
TEST_FLOW_MAP = {
    "quota": 521971,
    "team_info": 522109,
    "team_points": 522121,
    "daily_checkin": 522114,
    "paid_checkin": 522115,
    "share_daily_task": 521989,
    "claim_daily_task": 521972,
    "daily_login_reward": 521975,
    "login_streak_7": 521976,
    "login_streak_15": 521979,
    "login_streak_28": 521980,
    "daily_spend_reward": 521973,
    "team_gift": 522113,
    "team_points_10": 522116,
    "team_points_50": 522117,
    "team_points_100": 522118,
    "team_points_200": 522119,
    "team_points_300": 522120,
    "spend_198": 521990,
    "spend_328": 521991,
    "spend_648": 521974,
    "spend_1280": 521981,
    "spend_1980": 521982,
    "spend_3280": 521983,
}
TEST_ACT_ID = 31015
TEST_NOW = datetime(2026, 11, 2, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


@pytest.fixture(autouse=True)
def freeze_activity_test_clock(monkeypatch):
    """默认时钟与活动夹具同期；各用例可覆盖，结束后由 monkeypatch 还原。"""
    from core import timeutil

    monkeypatch.setattr(timeutil, "now", lambda: TEST_NOW)


def apply_test_activity(store) -> None:
    """把测试用编号写进 Store，模拟「已设置活动地址并解析完成」。

    只由各测试模块的 make_store 显式调用，不做自动注入：部分用例要断言
    「非法输入不落盘」，自动写入 settings.json 会破坏这些断言。
    """
    store.update_settings(
        {
            "activity_url": TEST_ACTIVITY_URL,
            "act_id": TEST_ACT_ID,
            "activity_flow_map": dict(TEST_FLOW_MAP),
            "flow_team_info": TEST_FLOW_MAP["team_info"],
            "flow_team_points": TEST_FLOW_MAP["team_points"],
            "flow_quota": TEST_FLOW_MAP["quota"],
            "activity_start": "2026-11-01 00:00",
            "activity_end": "2026-11-30 23:59",
        }
    )


def ready_team(team: dict) -> dict:
    """现有角色/领取夹具明确表示已开队；容量按夹具人数设置。"""
    count = len(team["team_mates"])
    team.setdefault("confirm", 1)
    team.setdefault("current_mate", count)
    team.setdefault("limit_mate", count)
    return team
