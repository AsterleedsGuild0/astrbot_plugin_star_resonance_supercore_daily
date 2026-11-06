#!/usr/bin/env python3
"""从超核活动页地址解析 actId、pageId 与各语义流程编号。

只读：仅 GET 活动页静态资源（index.html、js/app.<hash>.js），不带 Cookie、token、
openid 或任何凭证，不登录、不调用任何 WPEIndex 流程。

用法：

    python scripts/parse_activity_flows.py <活动页地址>
    python scripts/parse_activity_flows.py <活动页地址> --json
    python scripts/parse_activity_flows.py --html-file page.html --js-file app.js

输出（`--json` 时为 JSON 对象）：
    act_id / activity_name / page_id / via_source / api_host / route
    activity_start / activity_end
    flows：语义名 → flowId（缺项为 null，并在 missing 中列出）
    extras：其余可对齐的流程（组队写操作、地址、抽奖等）

语义锚点按可靠性排序：组件 `id` → 组件 `name` → `originName`+`top`+`left`。
组件被增删或改名时该项进入 missing，不会静默复用旧编号。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

# 活动页静态资源被 EdgeOne 拦截时返回 567；带浏览器 UA 才会落到 tencent-cos。
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0"
)

# 锚点按可靠性排序：组件实例 id（跨月最稳定）→ 组件类型（id 变了才用）。
# 每个语义名可以给多个字段名候选，因为同一个组件 id 跨月可能换过字段名：
# 10 月旧组队组件 c-supercore-group-team 用 queryTeamFlowId，11 月新组件
# c-group-team-new 用 queryFlowIdTeamInfo，两者 id 相同但字段名不同。
_TEAM_ANCHORS: tuple[dict[str, Any], ...] = (
    {"id": "5AcWmil9c07eMfk5Gek6v"},
    {"component": "c-group-team-new"},
    {"component": "c-supercore-group-team"},
)
_TAB_ANCHORS: tuple[dict[str, Any], ...] = (
    {"id": "vrpRStZ1cJ_RldjHQyZs5"},
    {"component": "c-tabs"},
)


def _team(key: str, label: str, *fields: str) -> dict[str, Any]:
    return {"key": key, "label": label, "anchors": _TEAM_ANCHORS, "fields": fields}


def _tab(key: str, label: str, slot: str) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "anchors": _TAB_ANCHORS,
        "fields": ("flowID",),
        "slot": slot,
    }


# 插件实际调用、换期必须核对到位的语义流程。
SEMANTIC_FLOWS: tuple[dict[str, Any], ...] = (
    # —— 只读查询 ——
    {"key": "quota", "label": "本人资格", "canvas": "quaFlowId"},
    _team("team_info", "小队信息", "queryFlowIdTeamInfo", "queryTeamFlowId"),
    {
        "key": "team_points", "label": "小队积分",
        "anchors": ({"id": "FjnRbiRy3k3_2QyEaOphj"},), "fields": ("flowID",),
    },
    # —— 每日签到积分 ——
    {
        "key": "daily_checkin", "label": "每日签到积分",
        "anchors": ({"id": "ScDgu9kBsWHcVjMBI2He-"},), "fields": ("flowID",),
    },
    {
        "key": "paid_checkin", "label": "消费签到积分",
        "anchors": ({"id": "Mz4znRYfCXuPt4GQQBnyc"},), "fields": ("flowID",),
    },
    # —— 每日分享礼 ——
    {
        "key": "share_daily_task", "label": "每日分享前置",
        "anchors": ({"id": "Ph8sqSsC5xY6wbGxpaxhg"},), "fields": ("preConditionFlowId",),
    },
    {
        "key": "claim_daily_task", "label": "每日分享礼领取",
        "anchors": ({"id": "U6ZxTOSrr-ys_FqqkIkUL"},), "fields": ("flowID",),
    },
    # —— 每日登录礼 ——
    {
        "key": "daily_login_reward", "label": "每日登录礼",
        "anchors": ({"id": "VxXibGNqaWa6R5KDApwvX"},), "fields": ("flowID",),
    },
    # —— 累登礼 7 / 15 / 28 天 ——
    {
        "key": "login_streak_7", "label": "累登礼 7 天",
        "anchors": ({"id": "VesI58T2UR6Aur0yy6OQo"},), "fields": ("flowID",),
    },
    {
        "key": "login_streak_15", "label": "累登礼 15 天",
        "anchors": ({"id": "KIbkAiFVqzRIjJqT9EKwK"},), "fields": ("flowID",),
    },
    {
        "key": "login_streak_28", "label": "累登礼 28 天",
        "anchors": ({"id": "Sl4rMD7ZLTNmOpKDIt4Y9"},), "fields": ("flowID",),
    },
    # —— 每日消费礼 ——
    {
        "key": "daily_spend_reward", "label": "每日消费礼",
        "anchors": ({"id": "A7_r0BridD730YP5XdW0v"},), "fields": ("flowID",),
    },
    # —— 累充档位：Tab 六个 slot，slot 顺序即档位顺序 ——
    _tab("spend_198", "累充 198 元", "0"),
    _tab("spend_328", "累充 328 元", "1"),
    _tab("spend_648", "累充 648 元", "2"),
    _tab("spend_1280", "累充 1280 元", "3"),
    _tab("spend_1980", "累充 1980 元", "4"),
    _tab("spend_3280", "累充 3280 元", "5"),
)

# 插件当前不调用、但换期核对时需要一并确认的流程。
EXTRA_FLOWS: tuple[dict[str, Any], ...] = (
    _team("team_create", "创建小队", "queryFlowIdCreateTeam", "createTeamFlowId"),
    _team("team_join", "加入小队", "queryFlowIdJoinTeam", "joinTeamFlowId"),
    _team("team_confirm", "确认成团", "queryFlowIdConfirmTeam", "confirmTeamFlowId"),
    _team("team_quit", "退出小队", "queryFlowIdQuitTeam", "quitTeamFlowId"),
    _team("team_config", "小队配置", "queryFlowIdGetTeamConfig"),
    _team("team_invite_code", "邀请码", "queryFlowIdGetInviteCode", "queryInviteCodeFlowId"),
    _team("team_invite_info", "邀请信息", "queryFlowIdInviteInfo", "queryInviteInfoFlowId"),
    {"key": "address_check", "anchors": ({"id": "pk_hYKPARcjl0JmMtYVrj"},), "fields": ("checkFlowID",)},
    {"key": "address_bind", "anchors": ({"id": "pk_hYKPARcjl0JmMtYVrj"},), "fields": ("bindFlowID",)},
    {"key": "lottery", "anchors": ({"id": "dVKVTr1jV_nGYBICPTcPO"},), "fields": ("flowID",)},
    {"key": "team_gift", "anchors": ({"id": "5aCgq2lHZonBlGCihZYRZ"},), "fields": ("flowID",)},
    {"key": "team_points_10", "anchors": ({"id": "TW6Fniu8kjcUD9cBkdwio"},), "fields": ("flowID",)},
    {"key": "team_points_50", "anchors": ({"id": "RT00JjROx-NpXs8jRhife"},), "fields": ("flowID",)},
    {"key": "team_points_100", "anchors": ({"id": "CUatYKA083tf0yGGe5ne8"},), "fields": ("flowID",)},
    {"key": "team_points_200", "anchors": ({"id": "Hb2UUCGb3gN39QYi0z_Te"},), "fields": ("flowID",)},
    {"key": "team_points_300", "anchors": ({"id": "4w89MsyLuinUecktwxNj-"},), "fields": ("flowID",)},
    {"key": "login_days", "anchors": ({"id": "PT-qtEQTksh7YzxkW6OWY"},), "fields": ("flowID",)},
    {"key": "lottery_remain", "anchors": ({"id": "Ly3cf8_-cBYbDXw2aBhH8"},), "fields": ("flowID",)},
    {"key": "pool_left_a", "anchors": ({"id": "hANtnPdsDnzCMsnKRZmJq"},), "fields": ("flowID",)},
    {"key": "pool_left_b", "anchors": ({"id": "dmXV_czU4owpsqCzvpYvj"},), "fields": ("flowID",)},
    {"key": "monthly_spend", "anchors": ({"id": "RdWW3VW_veXyg-eXx_0kd"},), "fields": ("flowID",)},
)


class ParseError(RuntimeError):
    """活动页结构不符合预期：判定为本期协议已变，而不是静默复用旧值。"""


def fetch_text(url: str, *, timeout: float = 20.0) -> str:
    """GET 静态资源。只用浏览器 UA，不带任何凭证。"""
    request = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def find_script_urls(index_html: str, page_url: str) -> tuple[str, str]:
    """从 index.html 找 app.<hash>.js 与 chunk-vendors.<hash>.js，返回绝对地址。"""
    app = re.search(r'src="([^"]*js/app\.[0-9a-f]+\.js)"', index_html)
    vendors = re.search(r'src="([^"]*js/chunk-vendors\.[0-9a-f]+\.js)"', index_html)
    if not app:
        raise ParseError("index.html 中找不到 js/app.<hash>.js 引用")
    app_url = urljoin(page_url, app.group(1))
    vendors_url = urljoin(page_url, vendors.group(1)) if vendors else ""
    return app_url, vendors_url


def _unescape_js_string(raw: str) -> str:
    """还原 webpack 里 JSON.parse('...') 的单引号字符串字面量。

    活动配置里只有 `\\\\`（反斜杠转义）与 `\\'` 两类转义；其余字符原样保留。
    不用 unicode_escape，避免把非 ASCII 文本当字节处理。
    """
    out: list[str] = []
    index = 0
    while index < len(raw):
        char = raw[index]
        if char != "\\" or index + 1 >= len(raw):
            out.append(char)
            index += 1
            continue
        nxt = raw[index + 1]
        if nxt == "\\":
            out.append("\\")
        elif nxt == "'":
            out.append("'")
        elif nxt == "n":
            out.append("\n")
        elif nxt == "t":
            out.append("\t")
        elif nxt == "r":
            out.append("\r")
        else:
            # 其他转义（\\u、\\x 等）本活动未出现；保留原样以便 json 解析失败时暴露问题。
            out.append("\\" + nxt)
        index += 2
    return "".join(out)


def extract_activity_config(app_js: str) -> dict[str, Any]:
    """从 app.<hash>.js 取出内嵌的活动配置 JSON。

    不写死模块号：扫描所有 `JSON.parse('{...}')`，选顶层含 activity_id 与
    config.configs 的那一个。
    """
    candidates: list[dict[str, Any]] = []
    for match in re.finditer(r"JSON\.parse\('", app_js):
        start = match.end()
        end = app_js.find("')", start)
        if end < 0:
            continue
        raw = app_js[start:end]
        if '"activity_id"' not in raw:
            continue
        try:
            data = json.loads(_unescape_js_string(raw))
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("activity_id"):
            candidates.append(data)
    if not candidates:
        raise ParseError("app.js 中找不到内嵌的活动配置 JSON（含 activity_id）")
    for data in candidates:
        config = data.get("config")
        if isinstance(config, dict) and isinstance(config.get("configs"), dict) and config["configs"]:
            return data
    raise ParseError("活动配置中缺少 config.configs 页面定义")


def iter_components(page: dict[str, Any]):
    """深度遍历 componentConfig，产出 (组件, slot, 父组件 id)。

    c-tabs 的 slot 子组件放在 childrenSlots 里，需要一并遍历，否则累充六个档位
    永远找不到。
    """

    def walk(node: dict[str, Any], slot: str | None = None, parent: str | None = None):
        if node.get("component"):
            yield node, slot, parent
        for key, value in node.items():
            if key == "childrenSlots" and isinstance(value, dict):
                for slot_name, items in value.items():
                    for item in items or []:
                        if isinstance(item, dict):
                            yield from walk(item, str(slot_name), node.get("id"))
            elif key == "componentConfig" and isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        yield from walk(item, None, None)

    yield from walk(page)


def _style(component: dict[str, Any], name: str) -> str:
    return str(((component.get("styles") or {}).get("base") or {}).get(name) or "")


def resolve_anchor(
    spec: dict[str, Any],
    page: dict[str, Any],
    index: dict[str, dict[str, Any]],
    by_component: dict[str, dict[str, Any]],
) -> tuple[int | None, str]:
    """按锚点逐级降级取 flowId，返回 (flowId, 命中说明)。

    降级顺序：canvas → 组件 id → 组件类型；每级再按字段名候选顺序尝试。
    全部落空时返回 (None, 失败原因)，调用方据此判定本期协议已变。
    """
    if "canvas" in spec:
        key = spec["canvas"]
        flow_id = _as_flow((page.get("canvasConfig") or {}).get(key))
        return flow_id, f"canvasConfig.{key}"

    slot = spec.get("slot")
    attempts: list[str] = []
    for anchor in spec.get("anchors") or ():
        if "id" in anchor:
            component = index.get(anchor["id"])
            label = f"id={anchor['id']}"
        else:
            component = by_component.get(anchor["component"])
            label = f"component={anchor['component']}"
        if component is None:
            attempts.append(f"{label} 不存在")
            continue
        if slot is not None:
            children = (component.get("childrenSlots") or {}).get(slot) or []
            if not children or not isinstance(children[0], dict):
                attempts.append(f"{label} 的 slot {slot} 为空")
                continue
            component = children[0]
        data = component.get("configurationData") or {}
        for field in spec.get("fields") or ():
            flow_id = _as_flow(data.get(field))
            if flow_id is not None:
                where = f"{component.get('component')} name={component.get('name')!r}"
                if slot is not None:
                    where += f" slot={slot}"
                where += f" top={_style(component, 'top')} left={_style(component, 'left')}"
                return flow_id, f"{where}.{field}"
            attempts.append(f"{label}.{field} 未配置")
    return None, "；".join(attempts) or "无可用锚点"


def _as_flow(value: Any) -> int | None:
    """flowId 归一化：0、空串、非数字一律视为未配置。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value or None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number or None
    return None


def parse_activity_period(page: dict[str, Any]) -> tuple[str, str]:
    """从 c-text 的 textContent 取活动起止时间，返回 "YYYY-MM-DD HH:MM"。"""
    pattern = re.compile(
        r"活动时间[:：]\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2}):(\d{2})"
        r"\s*[-~至]\s*"
        r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2}):(\d{2})"
    )
    for component, _slot, _parent in iter_components(page):
        if component.get("component") != "c-text":
            continue
        text = (component.get("configurationData") or {}).get("textContent") or ""
        if not isinstance(text, str):
            continue
        found = pattern.search(text)
        if not found:
            continue
        groups = [int(item) for item in found.groups()]
        start = f"{groups[0]:04d}-{groups[1]:02d}-{groups[2]:02d} {groups[3]:02d}:{groups[4]:02d}"
        end = f"{groups[6]:04d}-{groups[7]:02d}-{groups[8]:02d} {groups[9]:02d}:{groups[10]:02d}"
        return start, end
    return "", ""


def parse_api_host(index_html: str) -> str:
    """读取 index.html 里的 window.CEIBA_API_HOST（请求域名）。"""
    match = re.search(r'CEIBA_API_HOST\s*=\s*"([^"]+)"', index_html)
    return match.group(1) if match else ""


def parse_route(vendors_js: str, act_info: dict[str, Any]) -> str:
    """按 chunk-vendors 的规则推断请求路径。

    规则：ast != "bb" 且 flow == 2 走 /ceiba.ActivitySrv/Run，否则 /amp2.WPESrv/WPEIndex。
    """
    ast = str(act_info.get("ast") or "")
    flow = act_info.get("flow")
    if ast != "bb" and flow == 2:
        return "/ceiba.ActivitySrv/Run"
    return "/amp2.WPESrv/WPEIndex"


def resolve(url: str, *, index_html: str | None = None, app_js: str | None = None,
            vendors_js: str | None = None) -> dict[str, Any]:
    """解析活动页地址，返回 actId、pageId、语义 flowId 与校验信息。"""
    if index_html is None:
        index_html = fetch_text(url)
    app_url, vendors_url = find_script_urls(index_html, url)
    if app_js is None:
        app_js = fetch_text(app_url)
    if vendors_js is None and vendors_url:
        try:
            vendors_js = fetch_text(vendors_url)
        except (urllib.error.URLError, OSError):
            vendors_js = ""

    config = extract_activity_config(app_js)
    pages = config["config"]["configs"]
    if len(pages) != 1:
        raise ParseError(f"活动配置含 {len(pages)} 个页面，无法确定主页面")
    page_id, page = next(iter(pages.items()))

    index: dict[str, dict[str, Any]] = {}
    by_component: dict[str, dict[str, Any]] = {}
    for component, _slot, _parent in iter_components(page):
        component_id = component.get("id")
        if isinstance(component_id, str) and component_id not in index:
            index[component_id] = component
        kind = component.get("component")
        if isinstance(kind, str):
            by_component.setdefault(kind, component)

    flows: dict[str, int | None] = {}
    sources: dict[str, str] = {}
    missing: list[str] = []
    for item in SEMANTIC_FLOWS:
        flow_id, where = resolve_anchor(item, page, index, by_component)
        flows[item["key"]] = flow_id
        sources[item["key"]] = where
        if flow_id is None:
            missing.append(item["key"])

    extras: dict[str, int | None] = {}
    for item in EXTRA_FLOWS:
        flow_id, _where = resolve_anchor(item, page, index, by_component)
        extras[item["key"]] = flow_id

    start, end = parse_activity_period(page)
    act_id = int(config["activity_id"])
    duplicated = _duplicate_flow_ids(flows)

    return {
        "activity_url": url,
        "act_id": act_id,
        "activity_name": config.get("activity_name") or "",
        "uo_id": str(config.get("uo_id") or ""),
        "gid": str(config.get("gid") or ""),
        "game_code": str(config.get("game_code") or ""),
        "ast": str(config.get("ast") or ""),
        "page_id": page_id,
        "via_source": f"C{act_id}",
        "api_host": parse_api_host(index_html),
        "route": parse_route(vendors_js or "", config),
        "app_js": app_url,
        "activity_start": start,
        "activity_end": end,
        "flows": flows,
        "flow_sources": sources,
        "missing": missing,
        "duplicate_flow_ids": duplicated,
        "extras": extras,
        "component_count": len(index),
    }


def _duplicate_flow_ids(flows: dict[str, int | None]) -> dict[str, list[str]]:
    """同一 flowId 被两个语义名占用说明锚点串了，需要人工核对。"""
    grouped: dict[int, list[str]] = {}
    for key, value in flows.items():
        if value:
            grouped.setdefault(value, []).append(key)
    return {str(flow): keys for flow, keys in grouped.items() if len(keys) > 1}


def build_settings_patch(result: dict[str, Any]) -> dict[str, Any]:
    """产出可直接并入插件 settings.json 的字段（只含解析成功的项）。"""
    flows = {k: v for k, v in result["flows"].items() if v}
    patch: dict[str, Any] = {
        "activity_url": result["activity_url"],
        "act_id": result["act_id"],
        "activity_flow_map": flows,
    }
    if flows.get("team_info"):
        patch["flow_team_info"] = flows["team_info"]
    if flows.get("team_points"):
        patch["flow_team_points"] = flows["team_points"]
    if flows.get("quota"):
        patch["flow_quota"] = flows["quota"]
    if result["activity_start"]:
        patch["activity_start"] = result["activity_start"]
    if result["activity_end"]:
        patch["activity_end"] = result["activity_end"]
    return patch


def format_report(result: dict[str, Any]) -> str:
    """人类可读报告。"""
    labels = {item["key"]: item["label"] for item in SEMANTIC_FLOWS}
    lines = [
        f"活动页  {result['activity_url']}",
        f"actId   {result['act_id']}    via_source {result['via_source']}",
        f"名称    {result['activity_name']}",
        f"页面    pageId={result['page_id']}  组件数={result['component_count']}",
        f"请求    {result['api_host']}{result['route']}",
        f"时间    {result['activity_start']} ~ {result['activity_end']}",
        "",
        "语义流程编号",
    ]
    width = max(len(labels[key]) for key in result["flows"])
    for key, value in result["flows"].items():
        shown = str(value) if value else "缺失"
        lines.append(f"  {key:<16} {labels[key]:<{width}}  {shown}")
    if result["missing"]:
        lines.append("")
        lines.append("缺失项（本期协议可能已变，勿沿用旧值）：" + ", ".join(result["missing"]))
    if result["duplicate_flow_ids"]:
        lines.append("")
        for flow, keys in result["duplicate_flow_ids"].items():
            lines.append(f"重复 flowId {flow}: {', '.join(keys)}")
    extras = {k: v for k, v in result["extras"].items() if v}
    if extras:
        lines.append("")
        lines.append("其他流程（插件当前不调用，换期核对用）")
        for key, value in extras.items():
            lines.append(f"  {key:<18} {value}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="只读解析超核活动页，输出 actId、pageId 与各语义 flowId。",
    )
    parser.add_argument("url", nargs="?", help="活动页 index.html 地址")
    parser.add_argument("--html-file", type=Path, help="离线 index.html（跳过网络）")
    parser.add_argument("--js-file", type=Path, help="离线 app.<hash>.js（跳过网络）")
    parser.add_argument("--vendors-file", type=Path, help="离线 chunk-vendors.<hash>.js")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument(
        "--patch", action="store_true",
        help="输出可并入 settings.json 的字段",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if not args.url and not (args.html_file and args.js_file):
        parser.error("需要活动页地址，或同时提供 --html-file 与 --js-file")

    index_html = args.html_file.read_text(encoding="utf-8") if args.html_file else None
    app_js = args.js_file.read_text(encoding="utf-8") if args.js_file else None
    vendors_js = args.vendors_file.read_text(encoding="utf-8") if args.vendors_file else None
    url = args.url or ""

    try:
        result = resolve(url, index_html=index_html, app_js=app_js, vendors_js=vendors_js)
    except (ParseError, urllib.error.URLError, OSError) as exc:
        print(f"解析失败：{exc}", file=sys.stderr)
        return 2

    if args.patch:
        print(json.dumps(build_settings_patch(result), ensure_ascii=False, indent=2))
    elif args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_report(result))
    return 1 if result["missing"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
