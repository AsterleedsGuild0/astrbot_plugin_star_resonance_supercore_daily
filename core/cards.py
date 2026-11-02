"""状态卡片与恭喜卡片的 HTML 模板。"""

from __future__ import annotations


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


_TIERS = """
{% for tier in tiers %}
<div class="tier {% if points >= tier %}reached{% endif %}">
  {{ tier|e }} 分<br><span>{% if points >= tier %}已达成{% else %}差 {{ (tier - points)|e }} 分{% endif %}</span>
</div>
{% endfor %}
"""

STATUS_TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>""" + _STYLE + """</style></head>
<body><div class="card">
  <div class="title">{{ team_name|e }}</div>
  <div class="subtitle">{{ date|e }} · 成行第 {{ day_index|e }} 天</div>
  <div class="section">
    <div class="section-title">今日签到</div>
    {% for member in members %}
    <div class="member {% if member.done %}done{% else %}pending{% endif %}">
      <span>{{ member.label|e }}</span>
      {% if member.done %}
      <span class="badge ok">已签到 · {{ member.source_label|e }}</span>
      {% else %}
      <span class="badge wait">未签到</span>
      {% endif %}
    </div>
    {% else %}
    <div class="note">小队暂无队员</div>
    {% endfor %}
  </div>
  <div class="section">
    <div class="section-title">小队积分</div>
    <div class="points"><span class="value">{{ points|e }}</span><span class="unit">分</span></div>
    <div class="tiers">""" + _TIERS + """</div>
  </div>
  {% if notes %}<div class="note">{% for note in notes %}<div>{{ note|e }}</div>{% endfor %}</div>{% endif %}
  <div class="footer">数据来源：{{ source_label|e }}
    · 剩余 {{ days_left|e }} 天全勤预计可达 {{ projected|e }} 分</div>
</div></body></html>"""

CONGRATS_TEMPLATE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>""" + _STYLE + """</style></head>
<body><div class="card">
  <div class="title">{{ team_name|e }} 达标</div>
  <div class="subtitle">{{ date|e }} · 本月集结助力收官</div>
  <div class="section">
    <div class="points"><span class="value">{{ points|e }}</span><span class="unit">分</span></div>
    <div class="tiers">""" + _TIERS + """</div>
  </div>
  <div class="section">
    <div class="section-title">本月签到</div>
    <div class="note">小队累计 {{ monthly_checkins|e }} 人次签到</div>
  </div>
  <div class="note">档位礼包需要每名队员在活动页手动领取，领取资格仅限活动期间有效。</div>
</div></body></html>"""
