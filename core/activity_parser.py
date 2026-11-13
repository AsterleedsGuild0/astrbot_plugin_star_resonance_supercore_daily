"""从超核活动页静态资源解析 actId 与各语义 flowId。

换月时官方只换活动页 URL，页内接口编号随之变化。解析链固定为：

    活动页 URL → index.html → js/app.<hash>.js → 内嵌活动配置 JSON

这里只做只读 GET，不带任何凭证、Cookie 或 openid，也不调用活动接口。
解析结果供设置自动填充；锚点全部落空时抛 ActivityParseError，由调用方
决定是否保留旧配置，绝不静默回填旧值。
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import aiohttp

# 静态资源落在 EdgeOne 后面，默认 urllib/aiohttp 的 UA 会被判为爬虫
# 返回 567，必须带浏览器 UA 才能拿到 tencent-cos 的 200。
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 累充档位：slot 顺序即档位顺序，金额只能靠页面文案核对。
# 配置里没有金额字段——六个 slot 的 rewardImg、top、left 全同，name 后缀随机。
TIER_AMOUNTS: tuple[int, ...] = (198, 328, 648, 1280, 1980, 3280)
TIER_TEXT_ID = "2FakHJRCUavH-Y_TTNViZ"

WPE_ROUTE = "/amp2.WPESrv/WPEIndex"
CEIBA_ROUTE = "/ceiba.ActivitySrv/Run"

# 语义流程锚点。换期时组件 id 可能变化，所以每项给多级候选：
# 先按组件 id 找，落空再按组件类型找，仍落空则该项缺失。
# 组队组件在 10→11 月被替换过：旧 c-supercore-group-team 用 queryTeamFlowId，
# 新 c-group-team-new 用 queryFlowIdTeamInfo，两者组件 id 相同但字段名不同。
_TEAM_ANCHORS: tuple[dict[str, Any], ...] = (
    {"id": "5AcWmil9c07eMfk5Gek6v"},
    {"component": "c-group-team-new"},
    {"component": "c-supercore-group-team"},
)
_TAB_ANCHORS: tuple[dict[str, Any], ...] = (
    {"id": "vrpRStZ1cJ_RldjHQyZs5"},
    {"component": "c-tabs"},
)


def _team(key: str, *fields: str) -> dict[str, Any]:
    return {"key": key, "anchors": _TEAM_ANCHORS, "fields": fields}


def _slot(key: str, slot: str) -> dict[str, Any]:
    return {"key": key, "anchors": _TAB_ANCHORS, "fields": ("flowID",), "slot": slot}


# 插件实际调用的语义流程，顺序即写回 activity_flow_map 的顺序。
SEMANTIC_FLOWS: tuple[dict[str, Any], ...] = (
    {"key": "quota", "canvas": "quaFlowId"},
    _team("team_info", "queryFlowIdTeamInfo", "queryTeamFlowId"),
    {"key": "team_points", "anchors": ({"id": "FjnRbiRy3k3_2QyEaOphj"},), "fields": ("flowID",)},
    {"key": "daily_checkin", "anchors": ({"id": "ScDgu9kBsWHcVjMBI2He-"},), "fields": ("flowID",)},
    {"key": "paid_checkin", "anchors": ({"id": "Mz4znRYfCXuPt4GQQBnyc"},), "fields": ("flowID",)},
    {
        "key": "share_daily_task",
        "anchors": ({"id": "Ph8sqSsC5xY6wbGxpaxhg"},),
        "fields": ("preConditionFlowId",),
    },
    {"key": "claim_daily_task", "anchors": ({"id": "U6ZxTOSrr-ys_FqqkIkUL"},), "fields": ("flowID",)},
    {"key": "daily_login_reward", "anchors": ({"id": "VxXibGNqaWa6R5KDApwvX"},), "fields": ("flowID",)},
    {"key": "login_streak_7", "anchors": ({"id": "VesI58T2UR6Aur0yy6OQo"},), "fields": ("flowID",)},
    {"key": "login_streak_15", "anchors": ({"id": "KIbkAiFVqzRIjJqT9EKwK"},), "fields": ("flowID",)},
    {"key": "login_streak_28", "anchors": ({"id": "Sl4rMD7ZLTNmOpKDIt4Y9"},), "fields": ("flowID",)},
    {"key": "daily_spend_reward", "anchors": ({"id": "A7_r0BridD730YP5XdW0v"},), "fields": ("flowID",)},
    # 成行礼：个人状态判断要读它在 holdList 里的 remain，自动领取也用它发
    # 写请求，所以必须一并解析，不能靠硬编码。
    {"key": "team_gift", "anchors": ({"id": "5aCgq2lHZonBlGCihZYRZ"},), "fields": ("flowID",)},
    # 小队积分档位礼包：状态展示与自动领取都要用，同样必须解析。
    {"key": "team_points_10", "anchors": ({"id": "TW6Fniu8kjcUD9cBkdwio"},), "fields": ("flowID",)},
    {"key": "team_points_50", "anchors": ({"id": "RT00JjROx-NpXs8jRhife"},), "fields": ("flowID",)},
    {"key": "team_points_100", "anchors": ({"id": "CUatYKA083tf0yGGe5ne8"},), "fields": ("flowID",)},
    {"key": "team_points_200", "anchors": ({"id": "Hb2UUCGb3gN39QYi0z_Te"},), "fields": ("flowID",)},
    {"key": "team_points_300", "anchors": ({"id": "4w89MsyLuinUecktwxNj-"},), "fields": ("flowID",)},
    _slot("spend_198", "0"),
    _slot("spend_328", "1"),
    _slot("spend_648", "2"),
    _slot("spend_1280", "3"),
    _slot("spend_1980", "4"),
    _slot("spend_3280", "5"),
)

FLOW_KEYS: tuple[str, ...] = tuple(item["key"] for item in SEMANTIC_FLOWS)

# 附加流程：解析不到时只跳过对应展示，不影响整期解析成功。
# 新增「可选」语义键时把名字加进这里即可，老页面缺锚点也不会解析失败。
# 未列出的流程视为必需项，缺失即判定本期协议已变并整体报错。
OPTIONAL_FLOW_KEYS: frozenset[str] = frozenset({
    "team_gift",
    "team_points_10",
    "team_points_50",
    "team_points_100",
    "team_points_200",
    "team_points_300",
})

# 与 plugins 页面里的「活动时间」文本框同格式。
_PERIOD = re.compile(
    r"活动时间[:：]\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2}):(\d{2})"
    r"\s*[-~至]\s*"
    r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2}):(\d{2})"
)
_TIER_LIST = re.compile(r"每消费满\s*([0-9]{2,5}(?:\s*元\s*[、，,]\s*[0-9]{2,5})+\s*元)")
_TIER_ITEM = re.compile(r"[0-9]{2,5}")
_SCRIPT_SRC = re.compile(r'<script[^>]+src="([^"]+)"')
_CONFIG_JSON = re.compile(r"JSON\.parse\('((?:[^'\\]|\\.)*)'\)")
_HTML_ACT_ID = re.compile(r"ext1:\s*(\d{3,8})\s*,\s*ext2:\s*'([^']*)'")


class ActivityParseError(RuntimeError):
    """活动页结构不符合预期，判定为本期协议已变。"""


def normalize_url(url: str) -> str:
    """只保留 scheme/host/path，丢弃查询串与片段。"""
    raw = (url or "").strip()
    if not raw.lower().startswith(("http://", "https://")):
        raise ActivityParseError("活动链接必须以 http:// 或 https:// 开头")
    parts = urlsplit(raw)
    if not parts.netloc:
        raise ActivityParseError("活动链接必须以 http:// 或 https:// 开头")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


async def fetch_text(session: aiohttp.ClientSession, url: str, *, timeout: float = 20.0) -> str:
    async with session.get(
        url,
        headers={"User-Agent": BROWSER_UA},
        allow_redirects=False,
        timeout=aiohttp.ClientTimeout(total=timeout),
    ) as response:
        if response.status != 200:
            raise ActivityParseError(f"静态资源返回 HTTP {response.status}")
        return await response.text()


def find_script_urls(index_html: str, page_url: str) -> tuple[str, str]:
    """从 index.html 找 app.<hash>.js 与 chunk-vendors.<hash>.js。"""
    app_url = vendors_url = ""
    for src in _SCRIPT_SRC.findall(index_html):
        absolute = urljoin(page_url, src)
        name = urlsplit(absolute).path.rsplit("/", 1)[-1]
        if name.startswith("app.") and name.endswith(".js"):
            app_url = absolute
        elif name.startswith("chunk-vendors") and name.endswith(".js"):
            vendors_url = absolute
    if not app_url:
        raise ActivityParseError("index.html 中未找到 app 脚本")
    return app_url, vendors_url


def _unescape(raw: str) -> str:
    return raw.replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")


def extract_activity_config(app_js: str) -> dict[str, Any]:
    """从 app.js 里挑出含 activity_id 且 config.configs 非空的配置对象。"""
    for match in _CONFIG_JSON.finditer(app_js):
        try:
            data = json.loads(_unescape(match.group(1)))
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(data, dict) or "activity_id" not in data:
            continue
        configs = (data.get("config") or {}).get("configs")
        if isinstance(configs, dict) and configs:
            return data
    raise ActivityParseError("app.js 中未找到含 activity_id 的活动配置")


def iter_components(page: dict[str, Any]):
    """深度遍历 componentConfig，产出 (组件, slot, 父组件 id)。

    c-tabs 的 slot 子组件放在 childrenSlots 里，必须一并遍历，
    否则累充六个档位永远找不到。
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


def _index_components(
    page: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """分别按组件 id 与组件类型建索引，供锚点逐级降级。

    类型索引只保留首个命中：同一类型的组件可能有多个，锚点声明的顺序
    本身就是优先级。
    """
    by_id: dict[str, dict[str, Any]] = {}
    by_component: dict[str, dict[str, Any]] = {}
    for component, _slot, _parent in iter_components(page):
        component_id = component.get("id")
        if isinstance(component_id, str) and component_id not in by_id:
            by_id[component_id] = component
        kind = component.get("component")
        if isinstance(kind, str) and kind not in by_component:
            by_component[kind] = component
    return by_id, by_component


def _style(component: dict[str, Any], name: str) -> str:
    styles = component.get("styles") or {}
    base = styles.get("base") if isinstance(styles, dict) else None
    if isinstance(base, dict):
        value = base.get(name)
        if isinstance(value, str):
            return value
    return ""


def _as_flow(value: Any) -> int | None:
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        parsed = int(value)
        return parsed if parsed > 0 else None
    return None


def resolve_anchor(
    item: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    by_component: dict[str, dict[str, Any]],
) -> int | None:
    """按锚点逐级降级取 flowId：组件 id → 组件类型 → 字段名候选。

    累充档位挂在 c-tabs 的 childrenSlots 上，锚点命中父组件后还要下钻到
    对应 slot，否则取到的是父组件而不是档位按钮。
    """
    slot = item.get("slot")
    for anchor in item.get("anchors") or ():
        if "id" in anchor:
            component = by_id.get(anchor["id"])
        else:
            component = by_component.get(anchor.get("component"))
        if component is None:
            continue
        if slot is not None:
            children = (component.get("childrenSlots") or {}).get(slot) or []
            if not children or not isinstance(children[0], dict):
                continue
            component = children[0]
        data = component.get("configurationData") or {}
        if not isinstance(data, dict):
            continue
        for field in item.get("fields") or ():
            value = _as_flow(data.get(field))
            if value is not None:
                return value
    return None


def parse_flows(page: dict[str, Any]) -> dict[str, int | None]:
    """解析全部语义流程；缺失项保留 None，由调用方判断。"""
    by_id, by_component = _index_components(page)
    canvas = page.get("canvasConfig") or {}
    flows: dict[str, int | None] = {}
    for item in SEMANTIC_FLOWS:
        if item.get("canvas"):
            flows[item["key"]] = _as_flow(canvas.get(item["canvas"]))
        else:
            flows[item["key"]] = resolve_anchor(item, by_id, by_component)
    return flows


def parse_period(page: dict[str, Any]) -> tuple[str, str]:
    """解析活动起止时间，找不到返回两个空串。"""
    for component, _slot, _parent in iter_components(page):
        if component.get("component") != "c-text":
            continue
        text = (component.get("configurationData") or {}).get("textContent")
        if not isinstance(text, str):
            continue
        found = _PERIOD.search(text)
        if not found:
            continue
        parts = [int(item) for item in found.groups()]
        start = f"{parts[0]:04d}-{parts[1]:02d}-{parts[2]:02d} {parts[3]:02d}:{parts[4]:02d}"
        end = f"{parts[6]:04d}-{parts[7]:02d}-{parts[8]:02d} {parts[9]:02d}:{parts[10]:02d}"
        return start, end
    return "", ""


def _tier_texts(page: dict[str, Any]) -> list[str]:
    anchored: list[str] = []
    fallback: list[str] = []
    for component, _slot, _parent in iter_components(page):
        if component.get("component") != "c-text":
            continue
        text = (component.get("configurationData") or {}).get("textContent")
        if not isinstance(text, str) or not text:
            continue
        if component.get("id") == TIER_TEXT_ID:
            anchored.append(text)
        fallback.append(text)
    return anchored + fallback


def parse_tier_amounts(page: dict[str, Any]) -> list[int]:
    """从档位说明文案取金额序列，取不到返回空列表。"""
    for text in _tier_texts(page):
        found = _TIER_LIST.search(text)
        if found:
            return [int(item) for item in _TIER_ITEM.findall(found.group(1))]
    return []


def parse_html_act_id(index_html: str) -> tuple[int | None, str]:
    """index.html 的 Aegis extField 里有 actId 与活动名，用于交叉校验。"""
    found = _HTML_ACT_ID.search(index_html)
    if not found:
        return None, ""
    return int(found.group(1)), found.group(2)


def parse_api_host(index_html: str) -> str:
    found = re.search(r'CEIBA_API_HOST\s*=\s*"([^"]+)"', index_html)
    return found.group(1) if found else ""


def parse_route(config: dict[str, Any]) -> str:
    """ast 与 flow 同时满足才走 ceiba，只看 ast 会判错。"""
    ast = str(config.get("ast") or "")
    try:
        flow = int(config.get("flow") or 0)
    except (TypeError, ValueError):
        flow = 0
    return CEIBA_ROUTE if ast != "bb" and flow == 2 else WPE_ROUTE


def route_verified(vendors_js: str) -> bool:
    if not vendors_js:
        return False
    return WPE_ROUTE in vendors_js and CEIBA_ROUTE in vendors_js and '"bb"' in vendors_js


def build_result(
    url: str,
    index_html: str,
    app_js: str,
    vendors_js: str = "",
) -> dict[str, Any]:
    """纯函数：把已取到的静态资源解析成结构化结果，便于离线测试。"""
    config = extract_activity_config(app_js)
    configs = config["config"]["configs"]
    if len(configs) != 1:
        raise ActivityParseError(f"活动配置页面数异常：{len(configs)}")
    page_id, page = next(iter(configs.items()))
    if not isinstance(page, dict):
        raise ActivityParseError("活动配置页面结构异常")

    flows = parse_flows(page)
    # 必需流程缺失说明本期协议变了，整体报错；附加流程缺失只跳过。
    missing = [
        key
        for key, value in flows.items()
        if value is None and key not in OPTIONAL_FLOW_KEYS
    ]
    if missing:
        raise ActivityParseError(f"以下流程未解析到：{', '.join(missing)}")
    skipped = sorted(
        key
        for key, value in flows.items()
        if value is None and key in OPTIONAL_FLOW_KEYS
    )

    act_id = int(config["activity_id"])
    html_act_id, html_act_name = parse_html_act_id(index_html)
    if html_act_id is not None and html_act_id != act_id:
        raise ActivityParseError(
            f"actId 不一致：index.html={html_act_id}，app.js={act_id}"
        )

    amounts = parse_tier_amounts(page)
    if tuple(amounts) != TIER_AMOUNTS:
        raise ActivityParseError(
            f"累充档位金额与预期不一致：页面={amounts}，预期={list(TIER_AMOUNTS)}"
        )

    start, end = parse_period(page)
    if not start or not end:
        raise ActivityParseError("活动页未包含完整起止时间，不能确定本期有效期")
    return {
        "activity_url": url,
        "act_id": act_id,
        "activity_name": str(config.get("activity_name") or html_act_name),
        "uo_id": str(config.get("uo_id") or ""),
        "page_id": page_id,
        "via_source": f"C{act_id}",
        "api_host": parse_api_host(index_html),
        "route": parse_route(config),
        "route_verified": route_verified(vendors_js),
        "activity_start": start,
        "activity_end": end,
        # 只保留解析到的编号；附加项缺失时不出现在映射里，由调用方跳过。
        "flows": {
            key: int(value) for key, value in flows.items() if value is not None
        },
        "skipped_flows": skipped,
        "tier_amounts": amounts,
    }


async def parse_activity_page(
    url: str, *, session: aiohttp.ClientSession | None = None
) -> dict[str, Any]:
    """抓取活动页静态资源并解析。只读，不带凭证。"""
    page_url = normalize_url(url)
    owned = session is None
    if owned:
        session = aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=20),
        )
    try:
        index_html = await fetch_text(session, page_url)
        app_url, vendors_url = find_script_urls(index_html, page_url)
        app_js = await fetch_text(session, app_url)
        vendors_js = ""
        if vendors_url:
            try:
                vendors_js = await fetch_text(session, vendors_url)
            except (ActivityParseError, aiohttp.ClientError, TimeoutError):
                # 只影响 route 的交叉验证，不阻断主流程。
                vendors_js = ""
        return build_result(page_url, index_html, app_js, vendors_js)
    finally:
        if owned and session is not None:
            await session.close()
