"""状态卡片与恭喜卡片的 HTML 模板。"""

from __future__ import annotations

from html import escape
from typing import Any

TIER_VALUES = [10, 50, 100, 200, 300]

_STYLE = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body { width: 750px; font-family: "PingFang SC", "Microsoft YaHei", sans-serif; }
.card {
  width: 750px; padding: 28px 32px 32px; color: #eaf2ff;
  background: linear-gradient(160deg, #0d1b3d 0%, #16305f 45%, #1b3f7a 100%);
  border-radius: 20px;
}
.title { font-size: 30px; font-weight: 700; letter-spacing: 1px; }
.subtitle { margin-top: 8px; font-size: 18px; color: #9db6dc; }
.section { margin-top: 22px; }
.section-title { font-size: 20px; color: #9db6dc; margin-bottom: 10px; }
.member {
  display: flex; align-items: center; justify-content: space-between;
  padding: 10px 14px; margin-bottom: 8px; border-radius: 12px;
  background: rgba(255, 255, 255, 0.06); font-size: 20px;
}
.member.pending { border-left: 4px solid #ff9f43; }
.member.done { border-left: 4px solid #2ecc71; }
.badge { font-size: 16px; padding: 3px 10px; border-radius: 999px; background: rgba(255,255,255,0.12); }
.badge.ok { background: rgba(46, 204, 113, 0.25); color: #7df3b1; }
.badge.wait { background: rgba(255, 159, 67, 0.25); color: #ffc078; }
.points { display: flex; align-items: baseline; gap: 10px; }
.points .value { font-size: 44px; font-weight: 700; color: #ffd75e; }
.points .unit { font-size: 20px; color: #9db6dc; }
.tiers { display: flex; gap: 10px; margin-top: 12px; }
.tier {
  flex: 1; text-align: center; padding: 10px 0; border-radius: 12px;
  background: rgba(255, 255, 255, 0.06); font-size: 18px; color: #9db6dc;
}
.tier.reached { background: rgba(255, 215, 94, 0.18); color: #ffd75e; font-weight: 700; }
.note { margin-top: 16px; font-size: 16px; color: #9db6dc; line-height: 1.6; }
.footer { margin-top: 20px; font-size: 15px; color: #7c93b8; }
"""


def _tier_rows(points: int) -> str:
    cells = []
    for value in TIER_VALUES:
        state = "reached" if points >= value else ""
        mark = "已达成" if points >= value else f"差 {value - points} 分"
        cells.append(f'<div class="tier {state}">{value} 分<br><span>{mark}</span></div>')
    return "".join(cells)


def _member_rows(members: list[dict[str, Any]]) -> str:
    rows = []
    for member in members:
        done = bool(member.get("done"))
        label = escape(str(member.get("label") or member.get("qq") or ""))
        source = member.get("source_label") or ("服务器" if member.get("source") == "server" else "手动")
        if done:
            badge = f'<span class="badge ok">已签到 · {escape(source)}</span>'
        else:
            badge = '<span class="badge wait">未签到</span>'
        rows.append(
            f'<div class="member {"done" if done else "pending"}">'
            f"<span>{label}</span>{badge}</div>"
        )
    return "".join(rows) or '<div class="note">小队暂无队员</div>'


def render_status_card(context: dict[str, Any]) -> str:
    members = context.get("members") or []
    points = int(context.get("points") or 0)
    notes = "".join(f"<div>{escape(str(note))}</div>" for note in context.get("notes", []))
    notes_html = f'<div class="note">{notes}</div>' if notes else ""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>{_STYLE}</style></head>
<body><div class="card">
  <div class="title">{escape(str(context.get("team_name") or "超核小队"))}</div>
  <div class="subtitle">{escape(str(context.get("date") or ""))}
    · 成行第 {int(context.get("day_index") or 1)} 天</div>
  <div class="section">
    <div class="section-title">今日签到</div>
    {_member_rows(members)}
  </div>
  <div class="section">
    <div class="section-title">小队积分</div>
    <div class="points"><span class="value">{points}</span><span class="unit">分</span></div>
    <div class="tiers">{_tier_rows(points)}</div>
  </div>
  {notes_html}
  <div class="footer">数据来源：{escape(str(context.get("source_label") or "手动记录"))}
    · 剩余 {int(context.get("days_left") or 0)} 天全勤预计可达 {int(context.get("projected") or 0)} 分</div>
</div></body></html>"""


def render_congrats_card(context: dict[str, Any]) -> str:
    points = int(context.get("points") or 0)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>{_STYLE}</style></head>
<body><div class="card">
  <div class="title">{escape(str(context.get("team_name") or "超核小队"))} 达标</div>
  <div class="subtitle">{escape(str(context.get("date") or ""))} · 本月集结助力收官</div>
  <div class="section">
    <div class="points"><span class="value">{points}</span><span class="unit">分</span></div>
    <div class="tiers">{_tier_rows(points)}</div>
  </div>
  <div class="section">
    <div class="section-title">本月签到</div>
    <div class="note">小队累计 {int(context.get("checkins") or 0)} 人次签到</div>
  </div>
  <div class="note">档位礼包需要每名队员在活动页手动领取，领取资格仅限活动期间有效。</div>
</div></body></html>"""
