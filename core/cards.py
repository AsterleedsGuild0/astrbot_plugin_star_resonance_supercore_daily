"""状态、恭喜、帮助与登录知情同意卡片的 Jinja2 模板。

两套配色共用同一结构，与管理页面一致：晴空（浅色，默认）与黑曜（深色）。
卡片在 QQ 聊天里通常缩到约 300pt 宽显示，所以画布只有 540px，字号按缩小后仍可读来定。

模板源码是常量；所有用户数据只通过渲染数据传入，并在模板里逐个 `|e` 转义
（T2I 服务用 SandboxedEnvironment 渲染，默认不自动转义）。
"""

from __future__ import annotations

import base64
import math
from pathlib import Path

CARD_WIDTH = 540

# T2I 只有同时给出宽高才会调整 viewport，否则沿用 1280×720，右侧和底部会留白；
# 初始高度取小值，full_page 再按内容撑开。
RENDER_OPTIONS = {
    "full_page": True,
    "type": "png",
    "viewport_width": CARD_WIDTH,
    "viewport_height": 320,
    "device_scale_factor_level": "high",
}

_FONT_DIR = Path(__file__).resolve().parent.parent / "pages" / "manage" / "fonts"
_LOGO_PATH = Path(__file__).resolve().parent.parent / "pages" / "manage" / "logo.png"


def _emblem_tag() -> str:
    """把插件图标内嵌进卡片页头；读取失败时回退为几何徽标。"""
    try:
        data = base64.b64encode(_LOGO_PATH.read_bytes()).decode("ascii")
        return f'<img class="emblem" src="data:image/png;base64,{data}" alt="">'
    except OSError:
        return (
            '<svg class="emblem" viewBox="0 0 48 48"><path d="M24 3 42 13.5v21L24 45 6 34.5v-21Z"/>'
            '<path d="M24 11 35 17.5v13L24 37 13 30.5v-13Z"/>'
            '<path class="core" d="M24 19 28.5 21.6v5L24 29.2l-4.5-2.6v-5Z"/></svg>'
        )


def _font_face(family: str, filename: str, weight: int) -> str:
    """把数字字体内嵌进模板，T2I 服务不需要访问插件文件。"""
    try:
        data = base64.b64encode((_FONT_DIR / filename).read_bytes()).decode("ascii")
    except OSError:
        return ""
    return (
        f'@font-face{{font-family:"{family}";font-weight:{weight};'
        f'src:url(data:font/woff2;base64,{data}) format("woff2");}}'
    )


def _guilloche_paths(width: int = CARD_WIDTH, height: int = 140, lines: int = 14) -> str:
    """黑曜页头的波纹底纹，预先算成静态路径。"""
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


_PALETTES = {
    "light": """
:root {
  --card: #ffffff; --surface-2: #f4f8fd; --line: #e2eaf6;
  --ink: #0e2346; --ink-2: #3a5176; --ink-3: #566c8f;
  --band: linear-gradient(115deg, #1441a3 0%, #1a55c8 100%);
  --band-ink: #ffffff; --band-ink-2: #dfe9ff; --band-num: #ffd774;
  --accent: #1b5bd2; --accent-soft: #e4edfd;
  --num: #a87204; --gold: #c98a0d; --gold-soft: #fff3d6; --gold-line: #efd08a; --gold-ink: #8a5a00;
  --signed: #17734d; --signed-soft: #e3f5ec; --warn: #b0530d; --warn-soft: #fff0e1;
  --avatar-bg: #ffffff; --avatar-ink: #3a5176;
  --radius: 10px; --font-num: "Nunito"; --num-weight: 800;
}
.pattern { display: none; }
.card.is-all-done {
  --band: linear-gradient(115deg, #115e3e 0%, #177a52 100%);
  --band-ink: #ffffff; --band-ink-2: #d8f3e5; --band-num: #ffd97d;
  --surface-2: #f2faf5; --line: #d6ebe0;
}
""",
    "dark": """
:root {
  --card: #0a0d16; --surface-2: #161d33; --line: rgba(214, 180, 106, 0.16);
  --ink: #efe9dc; --ink-2: #c3bba9; --ink-3: #a59d8a;
  --band: #11172a;
  --band-ink: #efe9dc; --band-ink-2: #c3bba9; --band-num: #ecca82;
  --accent: #ecca82; --accent-soft: rgba(214, 180, 106, 0.14);
  --num: #ecca82; --gold: #e2c27b; --gold-soft: rgba(214, 180, 106, 0.18); --gold-line: rgba(214, 180, 106, 0.5); --gold-ink: #ecca82;
  --signed: #e2c27b; --signed-soft: rgba(214, 180, 106, 0.12); --warn: #f2a07a; --warn-soft: rgba(242, 160, 122, 0.12);
  --avatar-bg: #1c2541; --avatar-ink: #c3bba9;
  --radius: 4px; --font-num: "Barlow Condensed"; --num-weight: 600;
}
.band { border-bottom: 1px solid var(--line); }
.card.is-all-done {
  --band: linear-gradient(115deg, #0f241c 0%, #163529 100%);
  --band-ink: #eef6f0; --band-ink-2: #b8d4c3; --band-num: #7ce0a6;
  --surface-2: #12241d; --line: rgba(124, 224, 166, 0.2);
}
""",
}

_FONTS = {
    "light": ("Nunito", "Nunito-800-latin.woff2", 800),
    "dark": ("Barlow Condensed", "BarlowCondensed-600-latin.woff2", 600),
}

_STYLE = """
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { width: 540px; background: var(--card); }
body {
  color: var(--ink);
  font-family: "PingFang SC", "Noto Sans SC", "Noto Sans CJK SC", "Source Han Sans SC", "Microsoft YaHei", sans-serif;
  -webkit-font-smoothing: antialiased;
}
.card { width: 540px; background: var(--card); }
.band { position: relative; display: flex; align-items: center; gap: 16px; padding: 26px 28px; background: var(--band); color: var(--band-ink); overflow: hidden; }
.pattern { position: absolute; inset: 0; width: 540px; height: 100%; fill: none; stroke: var(--band-num); stroke-width: 0.6; opacity: 0.14; }
.emblem { position: relative; flex: none; display: block; width: 48px; height: 48px; border-radius: 10px; object-fit: cover; box-shadow: 0 2px 8px rgba(0, 0, 0, 0.18); }
.emblem path { fill: none; stroke: var(--band-ink); stroke-width: 1.6; stroke-linejoin: round; }
.emblem .core { fill: var(--band-num); stroke: none; }
.title { position: relative; flex: 1; min-width: 0; }
.title h1 { font-size: 30px; font-weight: 700; line-height: 1.25; overflow-wrap: anywhere; }
.title p { margin-top: 6px; font-size: 20px; color: var(--band-ink-2); }
.today { position: relative; flex: none; text-align: right; }
.today-num { display: block; font-family: var(--font-num), sans-serif; font-weight: var(--num-weight); font-size: 60px; line-height: 0.95; color: var(--band-num); }
.today-total { font-size: 34px; }
.today-label { display: block; margin-top: 6px; font-size: 18px; color: var(--band-ink-2); }
.today-done-mark { display: inline-flex; align-items: center; justify-content: center; width: 54px; height: 54px; border-radius: 50%; background: rgba(255, 255, 255, 0.16); border: 2px solid var(--band-num); color: var(--band-num); }
.today-done-mark svg { width: 32px; height: 32px; fill: none; stroke: currentColor; stroke-width: 3; stroke-linecap: round; stroke-linejoin: round; }
.card.is-all-done .section:first-of-type .section-title { color: var(--signed); }
.section { padding: 24px 28px 0; }
.section-title { margin-bottom: 12px; font-size: 22px; font-weight: 600; color: var(--ink-2); }
.roster { list-style: none; display: grid; grid-template-columns: 1fr; }
.member {
  display: grid; grid-template-columns: 52px minmax(0, 1fr); grid-template-areas: "avatar name" "avatar state";
  gap: 8px 16px; align-items: center; padding: 20px 0; border-bottom: 1px solid var(--line);
}
.avatar {
  grid-area: avatar; display: inline-flex; align-items: center; justify-content: center; width: 52px; height: 52px;
  border-radius: 50%; background: var(--avatar-bg); color: var(--avatar-ink); font-size: 22px; font-weight: 600;
}
.member-name { grid-area: name; min-width: 0; font-size: 23px; font-weight: 600; line-height: 1.4; overflow-wrap: anywhere; }
.member-state { grid-area: state; display: inline-flex; align-items: center; gap: 4px; font-size: 19px; line-height: 1.3; color: var(--ink-2); }
.member-state svg { width: 18px; height: 18px; fill: none; stroke: currentColor; stroke-width: 2.2; stroke-linecap: round; stroke-linejoin: round; }
.member.is-signed .member-state { color: var(--signed); }
.member.is-pending .member-state { color: var(--warn); }
.member-days { font-family: var(--font-num), sans-serif; font-weight: var(--num-weight); font-size: 24px; color: var(--num); }
.member.empty { grid-column: 1 / -1; display: block; font-size: 21px; color: var(--ink-3); }
.points { display: flex; align-items: baseline; gap: 6px; }
.points-value { font-family: var(--font-num), sans-serif; font-weight: var(--num-weight); font-size: 64px; line-height: 0.95; color: var(--num); }
.points-unit { font-size: 22px; color: var(--ink-2); }
.points-note { margin-left: auto; font-size: 19px; color: var(--ink-3); }
.headline { font-size: 23px; font-weight: 600; line-height: 1.45; color: var(--ink); }
.milestones { list-style: none; margin-top: 12px; padding-left: 20px; }
.reward-row { margin-top: 16px; }
.tier-row { margin-top: 20px; padding-top: 16px; border-top: 1px solid var(--line); }
.reward-row-head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
.reward-row-title { font-size: 19px; font-weight: 600; color: var(--ink-2); }
.reward-row-note { font-size: 17px; color: var(--ink-3); }
.gift-items { list-style: none; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-top: 12px; }
.gift-item { display: flex; flex-direction: column; align-items: center; text-align: center; padding: 12px 8px; border-radius: var(--radius); background: var(--surface-2); border: 1px solid var(--line); }
.gift-item .reward-well { width: 88px; margin-bottom: 8px; }
.gift-item .reward-name { font-size: 18px; line-height: 1.3; }
.gift-item .reward-quantity { margin-top: 2px; font-size: 17px; }
.milestone { position: relative; display: grid; grid-template-columns: 88px minmax(0, 1fr) 84px; gap: 16px; align-items: center; min-height: 112px; padding: 12px 0 12px 24px; }
.milestone-axis { position: absolute; left: 0; top: -50%; width: 3px; height: 100%; background: var(--line); }
.milestone:first-child .milestone-axis { top: 0; height: 50%; }
.milestone-axis::before { content: ""; display: block; width: 100%; height: calc(var(--fill) * 100%); background: var(--accent); }
.milestone-axis::after { content: ""; position: absolute; left: -4px; bottom: -5px; width: 11px; height: 11px; border: 2px solid var(--ink-3); border-radius: 50%; background: var(--card); }
.milestone.is-reached .milestone-axis::after { background: var(--accent); border-color: var(--accent); }
.reward-well { display: flex; align-items: center; justify-content: center; height: 80px; padding: 4px; background: #f6efe2; border-radius: var(--radius); }
.reward-art { display: block; width: 80px; height: auto; mix-blend-mode: multiply; }
.reward-name { font-size: 21px; font-weight: 600; line-height: 1.4; }
.tier-value { font-size: 21px; font-weight: 600; color: var(--ink-2); white-space: nowrap; }
.tier-note { display: block; margin-top: 4px; font-size: 17px; color: var(--ink-3); white-space: nowrap; }
.tier-summary { text-align: right; }
.reward-quantity { display: block; margin-top: 4px; font-size: 19px; color: var(--ink-2); white-space: nowrap; }
.milestone.is-reached .tier-note { color: var(--signed); }
.milestone.is-current .tier-note { color: var(--accent); }
.caption { margin-top: 12px; font-size: 21px; line-height: 1.45; color: var(--ink-2); }
.caption + .caption { margin-top: 2px; }
.note { margin-top: 12px; padding: 10px 14px; border-radius: var(--radius); background: var(--gold-soft); font-size: 20px; line-height: 1.45; color: var(--gold-ink); }
.foot { margin-top: 24px; padding: 14px 28px 18px; border-top: 1px solid var(--line); background: var(--surface-2); font-size: 17px; line-height: 1.5; color: var(--ink-3); }
.consent-section { padding-top: 20px; }
.consent-section h2 { margin-bottom: 7px; font-size: 22px; font-weight: 700; }
.consent-section p { font-size: 21px; line-height: 1.55; overflow-wrap: anywhere; }
.consent-section.is-risk { margin-top: 20px; padding-top: 16px; padding-bottom: 16px; background: var(--warn-soft); }
.consent-section.is-risk h2 { color: var(--warn); }
.consent-foot { font-size: 19px; }
.help-section { padding-top: 20px; }
.help-list { list-style: none; display: grid; grid-template-columns: 1fr; }
.help-item { padding: 11px 0; border-bottom: 1px solid var(--line); }
.help-item:first-child { padding-top: 2px; }
.help-item:last-child { padding-bottom: 2px; border-bottom: none; }
.help-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.help-usage { font-size: 20px; font-weight: 600; line-height: 1.35; color: var(--ink); }
.help-badge { flex: none; padding: 2px 8px; border-radius: var(--radius); background: var(--gold-soft); border: 1px solid var(--gold-line); font-size: 15px; font-weight: 600; line-height: 1.35; color: var(--gold-ink); white-space: nowrap; }
.help-summary { margin-top: 4px; font-size: 18px; line-height: 1.4; color: var(--ink-2); }
.server-roster .member { grid-template-columns: 78px minmax(0, 1fr) 88px; grid-template-areas: none; gap: 6px 16px; }
.identity-avatar { position: relative; align-self: start; grid-row: span 2; width: 78px; height: 56px; margin-top: 4px; }
.identity-avatar .avatar { position: relative; }
.identity-avatar .group-avatar { z-index: 2; border: 2px solid var(--card); }
.identity-avatar .activity-avatar { position: absolute; top: 16px; left: 42px; z-index: 1; width: 36px; height: 36px; font-size: 17px; }
.avatar.is-supercore, .identity-avatar .avatar.is-supercore { border: 2px solid var(--gold); box-shadow: 0 0 0 2px var(--card), 0 0 0 4px var(--gold); }
.avatar img { display: block; width: 100%; height: 100%; object-fit: cover; border-radius: 50%; }
.crown { position: absolute; z-index: 3; width: 25px; height: 19px; left: 13px; top: -13px; fill: var(--num); stroke: var(--card); stroke-width: 1.3; }
.server-roster .member-name, .server-roster .member-state { grid-area: auto; }
.server-roster .member-name { font-size: 23px; }
.member-number { color: var(--ink-3); font-size: 18px; font-weight: 400; }
.leader-label { color: var(--gold-ink); font-size: 17px; margin-left: 6px; white-space: nowrap; }
.personal-points { grid-column: 3; grid-row: 1 / 3; align-self: start; text-align: right; font-size: 24px; font-weight: 600; font-variant-numeric: tabular-nums; }
.personal-points small { display: block; margin-top: 4px; font-size: 16px; font-weight: 400; color: var(--ink-3); }
.server-roster .member-state { grid-column: 2; display: block; font-size: 18px; }
.daily-status { display: inline-block; padding: 1px 8px; border-radius: 5px; background: var(--surface-2); border: 1px solid var(--line); font-size: 17px; font-weight: 500; line-height: 1.35; white-space: nowrap; color: var(--ink-3); }
.daily-status.is-done { color: var(--signed); background: var(--signed-soft); border-color: var(--signed); }
.daily-status.is-pending { color: var(--warn); background: var(--warn-soft); border-color: var(--warn); }
.skip-reason { display: inline-block; margin-left: 6px; padding: 1px 7px; border-radius: 5px; background: var(--surface-2); border: 1px solid var(--line); color: var(--ink-3); font-size: 14px; font-weight: 500; line-height: 1.35; vertical-align: 1px; white-space: nowrap; }
.supercore-claimed { color: var(--signed); font-weight: 500; white-space: nowrap; }
.daily-roster .member-name { display: flex; align-items: baseline; gap: 8px; }
.daily-roster .member-label { min-width: 0; }
.daily-roster .leader-label { flex: none; margin-left: 0; padding: 1px 6px; border-radius: 5px; background: var(--gold-soft); border: 1px solid var(--gold-line); font-weight: 500; }
.daily-roster .member-state { display: flex; flex-direction: column; align-items: stretch; gap: 8px; min-width: 0; line-height: 1.4; }
.daily-roster .activity-name { color: var(--ink-3); overflow-wrap: anywhere; }
.daily-checkin { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; }
.daily-source { font-size: 17px; color: var(--ink-3); white-space: nowrap; }
.daily-checkin .skip-reason { margin-left: 0; }
.supercore-rewards { display: flex; flex-wrap: wrap; gap: 6px 12px; }
.reward-claimers { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.gift-claimers { margin-top: 12px; }
.claimer { display: inline-flex; align-items: center; justify-content: center; width: 28px; height: 28px; border-radius: 50%; background: var(--avatar-bg); color: var(--avatar-ink); font-size: 14px; font-weight: 600; border: 1.5px solid var(--card); box-shadow: 0 0 0 1px var(--line); overflow: hidden; }
.claimer img { display: block; width: 100%; height: 100%; object-fit: cover; border-radius: 50%; }
.claimer.is-unclaimed { filter: grayscale(1); opacity: 0.45; }
.unmapped { margin-left: 8px; font-size: 17px; font-weight: 400; color: var(--warn); white-space: nowrap; }
"""

_EMBLEM = _emblem_tag()

_CHECK = '<svg viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>'
_RING = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="7"/></svg>'

_CLAIMERS = """{% for claimer in claimers %}<span class="claimer is-{{ claimer.state|e }}" title="{{ claimer.name|e }} {% if claimer.state == 'claimed' %}已领取{% else %}可领未领{% endif %}">{% if claimer.avatar_data %}<img src="{{ claimer.avatar_data|e }}" alt="">{% else %}{{ claimer.initial|e }}{% endif %}</span>{% endfor %}"""
_SUPERCORE_CLAIMED = """{% for item in member.supercore_rewards_text.split() %}{% if not loop.first %} {% endif %}<span class="supercore-claimed">{{ item|e }}</span>{% endfor %}"""

_TIERS = (
    """
  {% if gifts %}
  <div class="reward-row gift-row">
    <div class="reward-row-head"><h3 class="reward-row-title">小队成行礼</h3><span class="reward-row-note">每月 8 日开放领取</span></div>
    <ul class="gift-items" aria-label="小队成行礼">
    {% for gift in gifts %}
      <li class="gift-item">
        <div class="reward-well"><img class="reward-art" src="{{ gift.image|e }}" alt=""></div>
        <div><h4 class="reward-name">{{ gift.name|e }}</h4><span class="reward-quantity">× {{ gift.quantity|e }}</span></div>
      </li>
    {% endfor %}
    </ul>
    {% if server_mode and gift_claimers %}<div class="reward-claimers gift-claimers">{% set claimers = gift_claimers %}"""
    + _CLAIMERS
    + """</div>{% endif %}
  </div>
  {% endif %}
  <div class="reward-row tier-row">
    <div class="reward-row-head"><h3 class="reward-row-title">小队积分档位奖励</h3></div>
  <ol class="milestones">
  {% for tier in tiers %}
    <li class="milestone is-{{ tier.state|e }}" style="--fill:{{ tier.fill|e }}">
      <span class="milestone-axis" aria-hidden="true"></span>
      <div class="reward-well"><img class="reward-art" src="{{ tier.image|e }}" alt=""></div>
      <div><h3 class="reward-name">{{ tier.name|e }}</h3><span class="reward-quantity">× {{ tier.quantity|e }}</span>{% if server_mode and tier.claimers %}<div class="reward-claimers">{% set claimers = tier.claimers %}"""
    + _CLAIMERS
    + """</div>{% endif %}</div>
      <div class="tier-summary"><span class="tier-value">{{ tier.value|e }} 分</span><span class="tier-note">{{ tier.note|e }}</span></div>
    </li>
  {% endfor %}
  </ol>
  </div>
"""
)

_IDENTITY = """
      <span class="identity-avatar{% if member.supercore_status == 'supercore' %} is-supercore{% endif %}">
        {% if member.leader %}<svg class="crown" viewBox="0 0 28 22" aria-hidden="true"><path d="M3 6 9 10 14 2 19 10 25 6 22 19H6Z"/></svg>{% endif %}
        {% if member.mapped %}
        <span class="avatar group-avatar{% if member.supercore_status == 'supercore' %} is-supercore{% endif %}">{% if member.group_avatar_data %}<img src="{{ member.group_avatar_data|e }}" alt="">{% else %}{{ member.group_initial|e }}{% endif %}</span>
        <span class="avatar activity-avatar{% if member.supercore_status == 'supercore' %} is-supercore{% endif %}" title="活动昵称：{{ member.label|e }}">{% if member.activity_avatar_data %}<img src="{{ member.activity_avatar_data|e }}" alt="">{% else %}{{ member.initial|e }}{% endif %}</span>
        {% else %}
        <span class="avatar{% if member.supercore_status == 'supercore' %} is-supercore{% endif %}">{% if member.activity_avatar_data %}<img src="{{ member.activity_avatar_data|e }}" alt="">{% else %}{{ member.initial|e }}{% endif %}</span>
        {% endif %}
      </span>
      <span class="member-name"><span class="member-label"><span class="member-number">{{ member.number|e }}.</span> {% if member.mapped %}{{ member.group_label|e }}{% else %}{{ member.label|e }}<span class="unmapped">未对应</span>{% endif %}</span>{% if member.leader %}<span class="leader-label">队长</span>{% endif %}</span>
      <span class="personal-points">{% if member.points is not none %}{{ member.points|e }} 分{% else %}未知{% endif %}<small>累计积分</small></span>
"""


def _head(theme: str) -> str:
    family, filename, weight = _FONTS[theme]
    return (
        '<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8"><style>'
        + _font_face(family, filename, weight)
        + _PALETTES[theme]
        + _STYLE
        + '</style></head>\n<body><main class="card{% if all_done|default(false) %} is-all-done{% endif %}">\n<header class="band">'
        + f'<svg class="pattern" viewBox="0 0 {CARD_WIDTH} 140" preserveAspectRatio="none">'
        + _guilloche_paths()
        + "</svg>"
        + _EMBLEM
    )


_STATUS_BODY = (
    """
  <div class="title"><h1>{{ team_name|e }}</h1><p>{{ date_label|e }} · 成行第 {{ day_index|e }} 天</p></div>
  {% if all_done|default(false) %}<div class="today is-done"><span class="today-done-mark" aria-label="签到完成"><svg viewBox="0 0 24 24"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg></span><span class="today-label">今日全员已签</span></div>{% else %}<div class="today"><span class="today-num">{{ done|e }}<span class="today-total">/{{ total|e }}</span></span><span class="today-label">今日已签</span></div>{% endif %}
</header>
<section class="section">
  <h2 class="section-title">{{ roster_title|e }}</h2>
  <ul class="roster{% if server_mode %} server-roster daily-roster{% endif %}">
  {% for member in members %}
    <li class="member {% if member.done %}is-signed{% elif not server_mode or member.checkin_status == 'pending' %}is-pending{% endif %}">
      {% if server_mode %}
"""
    + _IDENTITY
    + """
      <span class="member-state">
        <span class="daily-checkin"><span class="daily-status is-{{ member.checkin_status|default('unknown')|e }}">{% if member.checkin_status == 'done' %}已签{% elif member.checkin_status == 'pending' %}未签{% else %}未知{% endif %}</span>{% if member.source_label %}<span class="daily-source">{{ member.source_label|e }}</span>{% endif %}{% if member.skip_reason %}<span class="skip-reason">{{ member.skip_reason|e }}</span>{% endif %}</span>
        {% if member.mapped %}<span class="activity-name">活动昵称：{{ member.label|e }}</span>{% endif %}
        {% if member.supercore_status == 'supercore' and member.supercore_rewards_text %}<span class="supercore-rewards">"""
    + _SUPERCORE_CLAIMED
    + """</span>{% endif %}
      </span>
      {% else %}
      <span class="avatar{% if member.supercore_status == 'supercore' %} is-supercore{% endif %}">{% if member.group_avatar_data %}<img src="{{ member.group_avatar_data|e }}" alt="">{% else %}{{ member.initial|e }}{% endif %}</span>
      <span class="member-name">{{ member.label|e }}</span>
      {% if member.done %}<span class="member-state">"""
    + _CHECK
    + """已签{% if member.supercore_status == 'supercore' and member.supercore_rewards_text %} · """
    + _SUPERCORE_CLAIMED
    + """{% endif %}</span>{% else %}<span class="member-state">"""
    + _RING
    + """未签{% if member.skip_reason %}<span class="skip-reason">{{ member.skip_reason|e }}</span>{% endif %}{% if member.supercore_status == 'supercore' and member.supercore_rewards_text %} · """
    + _SUPERCORE_CLAIMED
    + """{% endif %}</span>{% endif %}
      {% endif %}
    </li>
  {% else %}
    <li class="member empty">小队暂无队员</li>
  {% endfor %}
  </ul>
</section>
<section class="section">
  <div class="points"><span class="points-value">{{ points|e }}</span><span class="points-unit">分</span><span class="points-note">小队积分</span></div>
  <p class="caption">{{ goal_caption|e }}</p>
  <p class="caption">{{ caption|e }}</p>
  {% if projection %}<p class="caption">{{ projection|e }}</p>{% endif %}
</section>
<section class="section">
  <h2 class="section-title">活动奖品</h2>
"""
    + _TIERS
    + """
</section>
<footer class="foot">星痕共鸣 · 集结助力<br>{{ source_note|e }}</footer>
</main></body></html>"""
)

_TIER_CONGRATS_BODY = (
    """
  <div class="title"><h1>{{ team_name|e }}</h1><p>{{ date_label|e }} · 恭喜达成 {{ crossed_label|e }}</p></div>
  <div class="today"><span class="today-num">{{ top_crossed|e }}</span><span class="today-label">已跨过档位（分）</span></div>
</header>
<section class="section">
  <div class="points"><span class="points-value">{{ points|e }}</span><span class="points-unit">分</span><span class="points-note">小队积分 · 目标 {{ goal_points|e }} 分{% if goal_reached %}（已达标）{% endif %}</span></div>
  <p class="caption">{{ goal_caption|e }}</p>
  <p class="caption">{{ caption|e }}</p>
</section>
<section class="section">
  <h2 class="section-title">活动奖品</h2>
"""
    + _TIERS
    + """
</section>
<footer class="foot">星痕共鸣 · 集结助力<br>{{ source_note|e }}</footer>
</main></body></html>"""
)

_MONTHLY_SUMMARY_BODY = (
    """
  <div class="title"><h1>{{ team_name|e }}</h1><p>{{ date_label|e }} · 本月集结助力收官总结</p></div>
  <div class="today"><span class="today-num">{{ points|e }}</span><span class="today-label">本月小队总积分</span></div>
</header>
<section class="section">
  <h2 class="section-title">成员累计积分与签到</h2>
  <ul class="roster{% if server_mode %} server-roster{% endif %}">
  {% for member in members %}
    <li class="member">
      {% if server_mode %}
"""
    + _IDENTITY
    + """
      {% else %}
      <span class="avatar">{% if member.group_avatar_data %}<img src="{{ member.group_avatar_data|e }}" alt="">{% else %}{{ member.initial|e }}{% endif %}</span>
      <span class="member-name">{{ member.label|e }}</span>
      {% endif %}
      <span class="member-state">{% if server_mode %}{% if member.mapped %}活动昵称：{{ member.label|e }} · {% endif %}已核实签到 {% endif %}<span class="member-days">{{ member.days|e }}</span> 天</span>
    </li>
  {% else %}
    <li class="member empty">小队暂无队员</li>
  {% endfor %}
  </ul>
</section>
<section class="section">
  <div class="points"><span class="points-value">{{ points|e }}</span><span class="points-unit">分</span><span class="points-note">最终小队积分 · 目标 {{ goal_points|e }} 分</span></div>
  <p class="caption">{{ tiers_reached_label|e }} · {% if server_mode %}本月已核实签到{% else %}本月签到{% endif %} {{ monthly_checkins|e }} 人次</p>
</section>
<section class="section">
  <h2 class="section-title">活动奖品</h2>
"""
    + _TIERS
    + """
</section>
<footer class="foot">星痕共鸣 · 集结助力<br>{{ source_note|e }}</footer>
</main></body></html>"""
)

_CONSENT_BODY = """
  <div class="title"><h1>扫码登录前，请确认</h1><p>星痕共鸣 · 超核小队</p></div>
</header>
{% for title, text in sections %}
<section class="section consent-section{% if loop.index == 2 %} is-risk{% endif %}">
  <h2>{{ title|e }}</h2>
  <p>{{ text|e }}</p>
</section>
{% endfor %}
<footer class="foot consent-foot">不回复就不会开始扫码 · 请勿在群里发送凭证</footer>
</main></body></html>"""

_HELP_BODY = """
  <div class="title"><h1>{{ title|e }}</h1><p>{{ subtitle|e }}</p></div>
</header>
{% for group in groups %}
<section class="section help-section">
  <h2 class="section-title">{{ group.category|e }}</h2>
  <ul class="help-list">
  {% for item in group.commands %}
    <li class="help-item">
      <div class="help-head">
        <span class="help-usage">{{ item.usage|e }}</span>
        {% if item.admin_badge %}<span class="help-badge">{{ item.admin_badge|e }}</span>{% endif %}
      </div>
      <p class="help-summary">{{ item.summary|e }}</p>
    </li>
  {% endfor %}
  </ul>
</section>
{% endfor %}
<footer class="foot">{{ foot_note|e }}</footer>
</main></body></html>"""

_LINK_MISSING_BODY = """
  <div class="title"><h1>{{ title|e }}</h1><p>{{ subtitle|e }}</p></div>
</header>
<section class="section consent-section">
  <h2>{{ headline|e }}</h2>
  <p>{{ detail|e }}</p>
</section>
<section class="section">
  <h2 class="section-title">现在该做什么</h2>
  <ul class="help-list">
  {% for item in steps %}
    <li class="help-item">
      <div class="help-head"><span class="help-usage">{{ item.usage|e }}</span></div>
      <p class="help-summary">{{ item.summary|e }}</p>
    </li>
  {% endfor %}
  </ul>
</section>
<footer class="foot">{{ foot_note|e }}</footer>
</main></body></html>"""

STATUS_TEMPLATES = {theme: _head(theme) + _STATUS_BODY for theme in _PALETTES}
TIER_CONGRATS_TEMPLATES = {theme: _head(theme) + _TIER_CONGRATS_BODY for theme in _PALETTES}
MONTHLY_SUMMARY_TEMPLATES = {theme: _head(theme) + _MONTHLY_SUMMARY_BODY for theme in _PALETTES}
CONSENT_TEMPLATES = {theme: _head(theme) + _CONSENT_BODY for theme in _PALETTES}
HELP_TEMPLATES = {theme: _head(theme) + _HELP_BODY for theme in _PALETTES}
LINK_MISSING_TEMPLATES = {theme: _head(theme) + _LINK_MISSING_BODY for theme in _PALETTES}
