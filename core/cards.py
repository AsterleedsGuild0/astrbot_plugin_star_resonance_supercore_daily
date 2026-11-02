"""状态卡片与恭喜卡片的 Jinja2 模板，视觉与管理页面的黑曜主题一致。

模板源码是常量；所有用户数据只通过渲染数据传入，并在模板里逐个 `|e` 转义
（T2I 服务用 SandboxedEnvironment 渲染，默认不自动转义）。
"""

from __future__ import annotations

import base64
import math
from pathlib import Path

TIER_VALUES = [10, 50, 100, 200, 300]

# 卡片宽 750px。T2I 只有同时给出宽高才会调整 viewport，否则沿用 1280×720，
# 右侧和底部会留白；初始高度取小值，full_page 再按内容撑开。
RENDER_OPTIONS = {"full_page": True, "type": "png", "viewport_width": 750, "viewport_height": 320}

_FONT_FILE = Path(__file__).resolve().parent.parent / "pages" / "manage" / "fonts" / "BarlowCondensed-600-latin.woff2"


def _font_face() -> str:
    """把数字字体内嵌进模板，T2I 服务不需要访问插件文件。"""
    try:
        data = base64.b64encode(_FONT_FILE.read_bytes()).decode("ascii")
    except OSError:
        return ""
    return (
        '@font-face{font-family:"Barlow Condensed";font-weight:600;'
        'src:url(data:font/woff2;base64,' + data + ') format("woff2");}'
    )


def _guilloche_paths(width: int = 750, height: int = 120, lines: int = 14) -> str:
    """与管理页面页头相同的波纹底纹，预先算成静态路径。"""
    paths = []
    for line in range(lines):
        amplitude = 16 + 6 * math.sin(line * 0.6)
        phase = line * 0.42
        points = []
        for x in range(0, width + 1, 10):
            k = 2 * math.pi * x / 260
            y = height / 2 + amplitude * math.sin(k + phase) + amplitude * 0.38 * math.sin(k * 2.5 - phase * 1.7)
            points.append(f"{'M' if x == 0 else 'L'}{x} {y:.1f}")
        paths.append('<path d="' + "".join(points) + '"/>')
    return "".join(paths)


_STYLE = """
* { box-sizing: border-box; margin: 0; padding: 0; }
:root {
  --bg: #0a0d16; --surface: #11172a; --line: rgba(214, 180, 106, 0.16); --line-strong: rgba(214, 180, 106, 0.38);
  --line-neutral: rgba(239, 233, 220, 0.09); --ink: #efe9dc; --ink-2: #c3bba9; --ink-3: #928b79;
  --accent: #d6b46a; --accent-strong: #ecca82; --signed: #e2c27b; --warn: #f2a07a; --avatar: #1c2541;
}
body {
  width: 750px; background: var(--bg); color: var(--ink);
  font-family: "PingFang SC", "Noto Sans SC", "Noto Sans CJK SC", "Source Han Sans SC", "Microsoft YaHei", sans-serif;
  -webkit-font-smoothing: antialiased;
}
.card { width: 750px; padding-bottom: 28px; }
.head {
  position: relative; display: flex; align-items: center; gap: 18px; padding: 34px 40px 28px; overflow: hidden;
  border-bottom: 1px solid var(--line);
}
.pattern {
  position: absolute; inset: 0; width: 750px; height: 100%; fill: none; stroke: var(--accent); stroke-width: 0.6; opacity: 0.16;
  -webkit-mask-image: linear-gradient(90deg, transparent 0%, #000 30%, #000 60%, transparent 82%);
  mask-image: linear-gradient(90deg, transparent 0%, #000 30%, #000 60%, transparent 82%);
}
.emblem { position: relative; width: 52px; height: 52px; flex: none; }
.emblem path { fill: none; stroke: var(--accent); stroke-width: 1.4; stroke-linejoin: round; }
.emblem .core { fill: var(--accent); stroke: none; }
.title { position: relative; flex: 1; min-width: 0; }
.title h1 { font-size: 30px; font-weight: 600; letter-spacing: 0.03em; line-height: 1.25; }
.title p { margin-top: 4px; font-size: 17px; color: var(--ink-3); }
.today { position: relative; text-align: right; }
.today-num { display: block; font-family: "Barlow Condensed", sans-serif; font-weight: 600; font-size: 54px; line-height: 0.95; color: var(--accent-strong); }
.today-label { font-size: 15px; color: var(--ink-3); }
.body { padding: 26px 40px 0; }
.label { font-size: 15px; letter-spacing: 0.06em; color: var(--ink-3); margin-bottom: 6px; }
.roster { list-style: none; }
.member { display: flex; align-items: center; gap: 14px; padding: 11px 0; border-bottom: 1px solid var(--line-neutral); font-size: 21px; }
.member:last-child { border-bottom: 0; }
.member.empty { color: var(--ink-3); font-size: 19px; }
.avatar {
  display: inline-flex; align-items: center; justify-content: center; width: 38px; height: 38px; border-radius: 50%;
  background: var(--avatar); color: var(--ink-2); font-size: 17px; flex: none;
}
.name { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.state { display: inline-flex; align-items: center; gap: 6px; font-size: 19px; }
.state svg { width: 20px; height: 20px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
.member.signed .state { color: var(--signed); }
.member.pending .state { color: var(--warn); }
.progress { margin-top: 22px; padding-top: 22px; border-top: 1px solid var(--line-neutral); }
.points { display: flex; align-items: baseline; gap: 8px; }
.points-value { font-family: "Barlow Condensed", sans-serif; font-weight: 600; font-size: 76px; line-height: 0.9; color: var(--accent-strong); }
.points-unit { font-size: 20px; color: var(--ink-2); }
.points-note { margin-left: auto; font-size: 15px; color: var(--ink-3); }
.scale { display: block; width: 670px; height: 72px; margin-top: 16px; overflow: visible; }
.scale .track, .scale .minor { stroke: var(--line-strong); stroke-width: 1; }
.scale .major { stroke: var(--ink-3); stroke-width: 1; }
.scale .major.reached { stroke: var(--accent); }
.scale .fill { stroke: var(--accent); stroke-width: 4; }
.scale .projection { stroke: var(--accent); stroke-width: 2.5; stroke-linecap: round; stroke-dasharray: 0.1 7; opacity: 0.85; }
.scale .projection-end { stroke: var(--accent); stroke-width: 1; stroke-dasharray: 2 2; }
.scale .marker { fill: var(--accent-strong); }
.scale text { font-family: "Barlow Condensed", sans-serif; font-weight: 600; font-size: 18px; fill: var(--ink-3); }
.scale text.reached { fill: var(--accent-strong); }
.scale .projection-label { font-family: inherit; font-size: 13px; font-weight: 400; letter-spacing: 0.08em; }
.caption { margin-top: 10px; font-size: 18px; color: var(--ink-2); }
.note { margin-top: 8px; font-size: 18px; color: var(--accent-strong); }
.source { margin-left: 2px; font-size: 15px; color: var(--ink-3); }
.scale + .label { margin-top: 26px; }
.roster + .note { margin-top: 18px; }
.days { font-size: 18px; color: var(--ink-2); }
.days-num { font-family: "Barlow Condensed", sans-serif; font-weight: 600; font-size: 28px; color: var(--accent-strong); }
.foot { margin: 22px 40px 0; padding-top: 16px; border-top: 1px solid var(--line-neutral); font-size: 14px; color: var(--ink-3); }
.headline { padding: 30px 40px 0; font-size: 24px; color: var(--ink-2); }
"""

_EMBLEM = (
    '<svg class="emblem" viewBox="0 0 48 48"><path d="M24 3 42 13.5v21L24 45 6 34.5v-21Z"/>'
    '<path d="M24 11 35 17.5v13L24 37 13 30.5v-13Z"/>'
    '<path class="core" d="M24 19 28.5 21.6v5L24 29.2l-4.5-2.6v-5Z"/></svg>'
)

_CHECK = '<svg viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>'
_RING = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="7"/></svg>'

_SCALE = """
<svg class="scale" viewBox="0 0 {{ scale.width|e }} 72">
  <line class="track" x1="{{ scale.start|e }}" x2="{{ scale.end|e }}" y1="34" y2="34"/>
  {% for x in scale.minor %}<line class="minor" x1="{{ x|e }}" x2="{{ x|e }}" y1="30" y2="38"/>{% endfor %}
  {% if scale.projected is not none %}
  <line class="projection" x1="{{ (scale.current + 5)|e }}" x2="{{ scale.projected|e }}" y1="34" y2="34"/>
  <line class="projection-end" x1="{{ scale.projected|e }}" x2="{{ scale.projected|e }}" y1="27" y2="41"/>
  <text class="projection-label" x="{{ scale.projected|e }}" y="18" text-anchor="middle">预计</text>
  {% endif %}
  <line class="fill" x1="{{ scale.start|e }}" x2="{{ scale.current|e }}" y1="34" y2="34"/>
  {% for tick in scale.ticks %}
  <line class="major{% if tick.reached %} reached{% endif %}" x1="{{ tick.x|e }}" x2="{{ tick.x|e }}" y1="25" y2="43"/>
  <text class="{% if tick.reached %}reached{% endif %}" x="{{ tick.x|e }}" y="66" text-anchor="middle">{{ tick.label|e }}</text>
  {% endfor %}
  <path class="marker" d="M{{ (scale.current - 6)|e }} 14 L{{ (scale.current + 6)|e }} 14 L{{ scale.current|e }} 22 Z"/>
</svg>
"""

_HEAD_OPEN = (
    '<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8"><style>'
    + _font_face()
    + _STYLE
    + '</style></head>\n<body><div class="card">\n<header class="head">'
    + '<svg class="pattern" viewBox="0 0 750 120" preserveAspectRatio="none">'
    + _guilloche_paths()
    + "</svg>"
    + _EMBLEM
)

STATUS_TEMPLATE = (
    _HEAD_OPEN
    + """
  <div class="title"><h1>{{ team_name|e }}</h1><p>{{ date_label|e }} · 成行第 {{ day_index|e }} 天</p></div>
  <div class="today"><span class="today-num">{{ done|e }}/{{ total|e }}</span><span class="today-label">今日已签</span></div>
</header>
<div class="body">
  <p class="label">今日签到</p>
  <ul class="roster">
  {% for member in members %}
    <li class="member {% if member.done %}signed{% else %}pending{% endif %}">
      <span class="avatar">{{ member.initial|e }}</span>
      <span class="name">{{ member.label|e }}</span>
      {% if member.done %}<span class="state">"""
    + _CHECK
    + """已签<span class="source">{{ member.source_label|e }}</span></span>{% else %}<span class="state">"""
    + _RING
    + """未签</span>{% endif %}
    </li>
  {% else %}
    <li class="member empty">小队暂无队员</li>
  {% endfor %}
  </ul>
  <div class="progress">
    <div class="points"><span class="points-value">{{ points|e }}</span><span class="points-unit">分</span><span class="points-note">小队积分</span></div>
    """
    + _SCALE
    + """
    <p class="caption">{{ caption|e }}</p>
    {% for note in notes %}<p class="note">{{ note|e }}</p>{% endfor %}
  </div>
</div>
<p class="foot">星痕共鸣 · 集结助力 · 数据来源：{{ source_label|e }}</p>
</div></body></html>"""
)

CONGRATS_TEMPLATE = (
    _HEAD_OPEN
    + """
  <div class="title"><h1>{{ team_name|e }}</h1><p>{{ date_label|e }} · 本月集结助力收官</p></div>
  <div class="today"><span class="today-num">{{ points|e }}</span><span class="today-label">最终积分</span></div>
</header>
<p class="headline">小队达到 {{ top_tier|e }} 分档，本月累计签到 {{ monthly_checkins|e }} 人次。</p>
<div class="body">
  """
    + _SCALE
    + """
  <p class="label">本月每人签到天数</p>
  <ul class="roster">
  {% for member in members %}
    <li class="member">
      <span class="avatar">{{ member.initial|e }}</span>
      <span class="name">{{ member.label|e }}</span>
      <span class="days"><span class="days-num">{{ member.days|e }}</span> 天</span>
    </li>
  {% endfor %}
  </ul>
  <p class="note">档位礼包需要每名队员在活动页手动领取，领取资格仅限活动期间有效。</p>
</div>
<p class="foot">星痕共鸣 · 集结助力</p>
</div></body></html>"""
)
