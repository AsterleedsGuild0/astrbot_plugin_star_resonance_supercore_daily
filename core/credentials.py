"""Encrypted activity credentials, identity verification and allowlisted flows."""

import copy
import json
import os
import re
import shlex
import threading
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from astrbot.api import logger
from cryptography.fernet import Fernet

from . import timeutil
from .activity_parser import FLOW_KEYS
from .http_logging import (
    add_session_secrets,
    log_error,
    log_request,
    log_response,
    register_secret_source,
    unregister_secret_source,
)


HEADER_NAMES = ("T-OPENID", "T-APPID", "T-ACCESS-TOKEN", "T-ACCOUNT-TYPE")
ROLE_FIELDS = (
    "partition_name",
    "partition_id",
    "role_name",
    "role_id",
    "game_open_id",
    "game_app_id",
    "device",
    "area_id",
    "plat_id",
    "flag",
)
_ROLE_SOURCES = {
    "partition_name": ("partition_name", "partitionName"),
    "partition_id": ("partition_id", "partitionId"),
    "role_name": ("role_name", "roleName"),
    "role_id": ("role_id", "roleId"),
    "game_open_id": ("game_open_id", "gameOpenid"),
    "game_app_id": ("game_app_id", "gameGopenid"),
    "device": ("device",),
    "area_id": ("area_id", "areaId"),
    "plat_id": ("plat_id", "platId"),
    "flag": ("flag",),
}
ACTIVITY_URL = "https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex"
# 团队级流程（不携带角色）；其余流程按个人请求处理。
TEAM_FLOW_KEYS = frozenset({"team_info", "team_points"})
# 每日签到积分不携带 via_source，这是该流程自身的约定。
VIA_SOURCE_EXEMPT_KEYS = frozenset({"daily_checkin"})


class ActivityNotConfigured(RuntimeError):
    """尚未设置活动地址或解析编号，本期无法发起任何活动请求。"""


def activity_scope(settings: dict | None = None, *, now: datetime | None = None) -> dict:
    """由设置推导本期请求作用域：actId、白名单、Referer 与 via_source。

    编号全部来自设置里的 activity_flow_map，代码里不保留任何期的硬编码。
    未设置活动地址时抛 ActivityNotConfigured，由调用方提示用户先去设置，
    而不是拿上一期的编号去请求。
    """
    settings = settings or {}
    flow_map = settings.get("activity_flow_map") or {}
    allowed: dict[str, int] = {}
    for key, value in flow_map.items():
        if key in FLOW_KEYS and type(value) is int and value > 0:
            allowed[key] = value
    try:
        act_id = int(settings.get("act_id") or 0)
    except (TypeError, ValueError):
        act_id = 0
    url = str(settings.get("activity_url") or "")
    if not allowed or act_id <= 0 or not url:
        raise ActivityNotConfigured("尚未设置活动链接，请先设置本期超核活动链接")
    start_text = str(settings.get("activity_start") or "")
    end_text = str(settings.get("activity_end") or "")
    if timeutil.parse_datetime(start_text) is None or timeutil.parse_datetime(end_text) is None:
        raise ActivityNotConfigured("活动起止时间未完整解析，请重新保存并解析活动链接")
    if not timeutil.is_active(now or timeutil.now(), start_text, end_text):
        raise ActivityNotConfigured("活动尚未开始或已经过期，请设置当前有效的活动链接")

    referer = _referer_from_url(url)
    origin = _origin_from_url(url)
    if not referer or not origin:
        raise ActivityNotConfigured("活动链接无效，请重新设置本期超核活动链接")
    return {
        "act_id": act_id,
        "via_source": f"C{act_id}",
        "referer": referer,
        "origin": origin,
        "activity_start": start_text,
        "activity_end": end_text,
        "allowed": allowed,
        "allowed_ids": frozenset(allowed.values()),
        "team_ids": frozenset(
            allowed[key] for key in TEAM_FLOW_KEYS if key in allowed
        ),
        "exempt_ids": frozenset(
            allowed[key] for key in VIA_SOURCE_EXEMPT_KEYS if key in allowed
        ),
    }


def _origin_from_url(url: str) -> str:
    parts = urlsplit(url.strip()) if isinstance(url, str) else None
    if parts is None or parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return f"{parts.scheme}://{parts.netloc}"


def _referer_from_url(url: str) -> str:
    """活动页 URL 去掉文件名即目录形式，与官方页面发出的 Referer 一致。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    path = parts.path
    if not path.endswith("/"):
        path = path.rsplit("/", 1)[0] + "/"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))
CONSENT_SECTIONS = (
    (
        "这次会做什么",
        "核对你的游戏角色（已在活动小队时一并核对小队身份），保存用于超核活动的凭证；"
        "拿到凭证后会立即用累登礼 7 天档检测一次是否为超核玩家；"
        "自动或由管理员在管理页面代领每日签到积分、消费签到积分、小队成行礼与已达成的积分档位奖励；"
        "确认是超核玩家后，独立按生效时刻（默认跟随全局，可自定义或关闭）自动领取每日登录礼、每日分享礼和累登礼"
        "（每日消费礼、累充礼默认关闭，可用「超核专属 领取时间」或管理页面修改或关闭）；"
        "管理员也可在管理页面手动代领上述超核专属奖励。",
    ),
    (
        "泄露会有什么风险",
        "活动凭证不能用于登录 QQ 或读取聊天。若泄露，他人可能在活动中代领奖、抽奖、"
        "建队或加入小队，查看或修改收货地址及手机号。",
    ),
    (
        "凭证交给谁保管",
        "凭证加密保存在此 Bot 的服务器，请只在信任维护者时提交。"
        "扫码时的临时登录信息仅用于换取活动凭证，完成后立即丢弃。",
    ),
    (
        "怎么删除和撤销",
        "在设置允许的私聊或已绑定群聊中发送「超核凭证 删除」，二次确认后可删除 Bot 保存的副本；也可联系管理员在管理页面删除。"
        "撤销 QQ 授权：手机 QQ 头像 → 设置 → 账号与安全 → 账号绑定与授权管理 → "
        "移动应用与网络应用 → 右上角「管理」→ 勾选「腾讯游戏超核玩家」→「解除」。"
        "撤销微信授权：微信 → 设置 → 隐私 → 授权管理。",
    ),
)
CONSENT_TEXT = "\n\n".join(f"{title}\n{text}" for title, text in CONSENT_SECTIONS)


_MESSAGES = {
    "network": "网络或 HTTP 请求失败，请稍后重试。",
    "scan": "扫码状态异常，请重新登录或改用管理页面录入。",
    "authorization": "登录授权校验失败，请重新登录。",
    "exchange": "活动凭证兑换失败，请重新登录。",
    "activity": "活动凭证无效或业务校验失败，请重新提交。",
    "identity": "无法确认扫码账号的身份，请重新扫码。",
}
_REASONS = {
    "expired": "二维码已过期，可回复「刷新二维码」重新生成，或重新发送「超核凭证 登录」。",
    "fallback": "登录暂时不可用，请重试或改用管理页面录入凭证。",
    "storage": "凭证存储不可用，请联系管理员检查加密文件与密钥。",
    "headers": "请提供完整且有效的四项活动请求头。",
    "no_team": "这个账号还没有加入活动小队。",
    "missing_self": "无法确认扫码账号的身份，请重新扫码。",
    "multiple_self": "小队中存在多条本人记录，无法确认扫码账号的身份，请重新扫码。",
    "malformed_identity": "小队身份信息格式异常，无法确认扫码账号的身份，请重新扫码。",
    "mismatch": "扫码账号与活动小队中的本人身份不一致，请重新扫码。",
    "missing_role": "小队中未返回本人角色，请先进入游戏创建角色后再登录。",
    "invalid_credential": "活动凭证已失效，请重新登录。",
    "recent_role_unavailable": "角色服务未返回绑定或最近登录的游戏角色，本次未发出领取请求。",
}

IDENTITY_ROLE_FIELDS = (
    "role_id",
    "game_open_id",
    "partition_id",
    "area_id",
    "plat_id",
    "device",
)

# 星痕共鸣（game_code="bpm"、活动 gid="1488"）各游戏渠道在 amp2.RoleSrv/GetRecentRoleList
# 正常返回（ret=0）时携带的规范 game_app_id 常量：
# - "qq": QQ 渠道（1112123139，多份 QQ 凭证安卓/iOS 角色列表及成功领取写请求反复观测）；
# - "wx": 微信渠道（wx5f5e2ad064dcdefc，维护者本人微信绑定角色列表实测返回）。
# 仅用于本游戏 QQ / 微信两个渠道在 GetRecentRoleList 返回 300015、522109 本人项唯一且六项身份字段
# 与已存角色一致、但缺少已核验规范 game_app_id 时的临时组包回退；不得混用登录授权服务 appid、
# 活动 gid=1488 或个人 gameGopenid，也不得将常量回退值标记为 role_app_id_verified=True 或写回凭证。
GAME_CHANNEL_APP_IDS: dict[str, str] = {
    "qq": "1112123139",
    "wx": "wx5f5e2ad064dcdefc",
}
_QQ_GAME_OPENID_RE = re.compile(r"^[0-9A-F]{32}$")
_WX_GAME_OPENID_RE = re.compile(r"^o[A-Za-z0-9_-]{27}$")
_HEADER_ACCOUNT_CHANNELS: dict[str, str] = {
    "qc": "qq",
    "wx": "wx",
}


def same_role_identity(first: dict, second: dict) -> bool:
    if not first or not second:
        return False
    return all(
        field in first
        and field in second
        and type(first[field]) is type(second[field])
        and first[field] == second[field]
        for field in IDENTITY_ROLE_FIELDS
    )


def infer_game_channel(
    role: dict | None, headers: dict | None = None
) -> str | None:
    """Determine the game role channel ('qq' or 'wx'), or None when unsupported.

    Priority:
    1. Game role's own game_open_id SDK OpenID format when unambiguous
       (QQ Connect 32-char uppercase hex vs WeChat Open Platform 28-char 'o'-prefixed ID),
       provided headers (when supplied) belong to a supported login type ('qc' / 'wx').
    2. Credential login header T-ACCOUNT-TYPE ('qc' -> 'qq', 'wx' -> 'wx').
    Any other channel returns None.
    """
    header_channel: str | None = None
    if headers is not None:
        if not isinstance(headers, dict):
            return None
        if "T-ACCOUNT-TYPE" in headers:
            raw_type = headers.get("T-ACCOUNT-TYPE")
            if not isinstance(raw_type, str) or raw_type not in _HEADER_ACCOUNT_CHANNELS:
                return None
            header_channel = _HEADER_ACCOUNT_CHANNELS[raw_type]
    if isinstance(role, dict):
        game_open_id = role.get("game_open_id")
        if isinstance(game_open_id, str) and game_open_id:
            if _QQ_GAME_OPENID_RE.fullmatch(game_open_id):
                return "qq"
            if _WX_GAME_OPENID_RE.fullmatch(game_open_id):
                return "wx"
    return header_channel


def channel_fallback_role(
    record: dict | None, member_role: dict | None
) -> tuple[dict, str] | None:
    """Assemble an unverified claim role from 522109 self_mate + channel constant app ID.

    Requires all six identity fields of member_role to match record['role'], and
    supports only QQ ('qq') and WeChat ('wx') channels.
    """
    if not isinstance(record, dict) or not isinstance(member_role, dict):
        return None
    try:
        live_role = _role(member_role)
        saved_role = _role(record.get("role") or {})
    except CredentialError:
        return None
    if not live_role or not saved_role or not same_role_identity(live_role, saved_role):
        return None
    headers = record.get("headers")
    if not isinstance(headers, dict):
        return None
    channel = infer_game_channel(live_role, headers)
    if channel not in GAME_CHANNEL_APP_IDS:
        return None
    return {**live_role, "game_app_id": GAME_CHANNEL_APP_IDS[channel]}, channel


def verified_fallback_role(
    record: dict | None, member_role: dict | None
) -> dict | None:
    """Return a fallback claim role only when member_role matches a stored role
    whose canonical game_app_id is confirmed to come from GetRecentRoleList."""
    if not isinstance(record, dict) or not isinstance(member_role, dict):
        return None
    try:
        live_role = _role(member_role)
        saved_role = _role(record.get("role") or {})
    except CredentialError:
        return None
    if not live_role or not saved_role or not same_role_identity(live_role, saved_role):
        return None
    canonical_app_id = saved_role.get("game_app_id")
    if not isinstance(canonical_app_id, str) or not canonical_app_id:
        return None
    explicit = record.get("role_app_id_verified")
    if explicit is False:
        return None
    if explicit is None:
        # 历史数据无显式标记时，仅当已存 game_app_id 与本次 522109 的 gameGopenid
        # 不同且不是活动 gid 1488 时才能确认其来自 GetRecentRoleList；无法确认时不回退。
        if canonical_app_id == live_role.get("game_app_id") or canonical_app_id == "1488":
            return None
    elif explicit is not True:
        return None
    return {**live_role, "game_app_id": canonical_app_id}


def _merge_verified_role(
    current: dict | None,
    clean_role: dict,
    role_app_id_verified: bool | None,
) -> tuple[dict, bool]:
    if not clean_role:
        if role_app_id_verified is True:
            raise CredentialError("identity")
        return clean_role, False
    if role_app_id_verified is True:
        return clean_role, True
    if role_app_id_verified is False:
        return clean_role, False
    preserved = verified_fallback_role(current, clean_role)
    if preserved is not None:
        return preserved, True
    return clean_role, False


class CredentialError(Exception):
    def __init__(
        self,
        category: str,
        reason: str | None = None,
        *,
        stage: str | None = None,
        status: object = None,
    ) -> None:
        self.category = category if category in _MESSAGES else "activity"
        self.reason = reason if reason in _REASONS else None
        self.stage = (
            stage
            if stage
            in (
                "poll_http",
                "poll_encoding",
                "poll_callback",
                "poll_state",
                "poll_redirect",
                "exchange_http",
                "exchange_callback",
                "exchange_business",
            )
            else self.category
        )
        # Only protocol codes may reach logs; never echo an arbitrary response field.
        self.status = "unknown"
        if (
            self.stage in ("poll_http", "exchange_http")
            and type(status) is int
            and 100 <= status <= 599
        ):
            self.status = str(status)
        elif self.stage in ("poll_state", "poll_redirect") and type(status) is str:
            if status in {
                "-1",
                "0",
                "65",
                "66",
                "67",
                "68",
                "98",
                "316",
                "317",
                "402",
                "403",
                "404",
                "405",
                "408",
                "22005",
            }:
                self.status = status
        elif self.stage == "exchange_business" and type(status) in (str, int):
            if str(status) in {"-1", "0", "1"}:
                self.status = str(status)
        super().__init__(_REASONS.get(self.reason, _MESSAGES[self.category]))


def _qq(value: object) -> bool:
    return (
        isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{4,19}", value) is not None
    )


def _wx_uid(value: object) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9_-]{28}", value) is not None
        and not value.isdigit()
    )


def _owner_id(value: object) -> bool:
    return _qq(value) or _wx_uid(value)


def _wx_appid(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"wx[0-9a-f]{16}", value) is not None


def _refresh_token_value(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and len(value) <= 4096
        and all(33 <= ord(c) < 127 for c in value)
    )


def _team_id(value: object) -> bool:
    return (type(value) is int and value >= 0) or (
        type(value) is str and re.fullmatch(r"[0-9]{1,40}", value) is not None
    )


def _headers(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != set(HEADER_NAMES):
        raise CredentialError("activity", "headers")
    if any(
        not isinstance(v, str)
        or not v
        or len(v) > 4096
        or any(ord(c) < 33 or ord(c) == 127 for c in v)
        for v in value.values()
    ):
        raise CredentialError("activity", "headers")
    account_type = value["T-ACCOUNT-TYPE"]
    appid = value["T-APPID"]
    if account_type == "qc":
        if not appid.isascii() or not appid.isdigit():
            raise CredentialError("activity", "headers")
    elif account_type == "wx":
        if not (appid.isascii() and appid.isdigit()) and not _wx_appid(appid):
            raise CredentialError("activity", "headers")
    else:
        raise CredentialError("activity", "headers")
    return {name: value[name] for name in HEADER_NAMES}


def is_unbound_team_member_role(member: dict) -> bool:
    """Return True when a team_mates entry is an official unbound-role snapshot."""
    return (
        isinstance(member, dict)
        and member.get("roleId") == ""
        and member.get("roleName") == ""
        and member.get("partitionName") == ""
        and type(member.get("areaId")) is int
        and member.get("areaId") == 0
        and type(member.get("partitionId")) is int
        and member.get("partitionId") == 0
        and type(member.get("platId")) is int
        and member.get("platId") == 0
        and isinstance(member.get("gameOpenid"), str)
        and bool(member.get("gameOpenid"))
    )


def role_from_member(member: dict) -> dict:
    """Map the self member of the team_info flow to the SDK role schema."""
    if not isinstance(member, dict):
        raise CredentialError("identity", "malformed_identity")
    role = {}
    for field, sources in _ROLE_SOURCES.items():
        present = [name for name in sources if name in member]
        if not present:
            if field in {"device", "flag"}:
                continue
            raise CredentialError("identity", "missing_role")
        if len(present) > 1 and any(member[name] != member[present[0]] for name in present[1:]):
            raise CredentialError("identity", "malformed_identity")
        value = member[present[0]]
        if field in {"partition_id", "area_id", "plat_id", "flag"}:
            if type(value) is not int or value < 0:
                raise CredentialError("identity", "malformed_identity")
        elif (
            not isinstance(value, str)
            or len(value) > 2048
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise CredentialError("identity", "malformed_identity")
        role[field] = value
    if not role["role_id"] or not role["role_name"]:
        raise CredentialError("identity", "missing_role")
    device = role.get("device") or {1: "android", 0: "ios"}.get(role["plat_id"], "")
    if device not in {"android", "ios"}:
        raise CredentialError("identity", "malformed_identity")
    role["device"] = device
    role.setdefault("flag", 0)
    return {field: role[field] for field in ROLE_FIELDS}


def _role(value: object) -> dict:
    if value is None or value == {}:
        return {}
    if not isinstance(value, dict) or set(value) != set(ROLE_FIELDS):
        raise CredentialError("identity", "malformed_identity")
    # Reuse the exact same validation through the canonical field names.
    return role_from_member(value)


def parse_headers(text: str) -> dict[str, str]:
    """Parse header text or shell-quoted cURL, without executing any input."""
    if not isinstance(text, str) or len(text) > 131072:
        raise CredentialError("activity", "headers")
    candidates = []
    try:
        if re.match(r"^\s*curl(?:\s|$)", text):
            words = shlex.split(text.replace("\\\r\n", "").replace("\\\n", ""))
            index = 1
            while index < len(words):
                word = words[index]
                if word in {"-H", "--header"}:
                    index += 1
                    if index >= len(words):
                        raise ValueError
                    candidates.append(words[index])
                elif word.startswith("--header="):
                    candidates.append(word[len("--header=") :])
                elif word.startswith("-H") and len(word) > 2:
                    candidates.append(word[2:])
                index += 1
        else:
            candidates = text.splitlines()
        result = {}
        for item in candidates:
            name, separator, value = item.partition(":")
            name = name.strip().upper()
            if name not in HEADER_NAMES:
                continue
            if not separator or name in result:
                raise ValueError
            result[name] = value.strip()
        return _headers(result)
    except (ValueError, TypeError):
        raise CredentialError("activity", "headers") from None


def _set_private_mode(path: str | Path, descriptor: int | None = None) -> None:
    """Apply the private-file mode on both POSIX and Windows Python."""
    if descriptor is not None and hasattr(os, "fchmod"):
        os.fchmod(descriptor, 0o600)
    else:
        # Windows does not expose fchmod; keep the same best-effort mode request
        # through chmod rather than failing plugin installation.
        os.chmod(path, 0o600)


def _atomic_write(path: Path, content: bytes) -> None:
    """The temporary file contains only ciphertext (or a standalone key)."""
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            _set_private_mode(temporary, handle.fileno())
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class CredentialStore:
    def __init__(self, data_dir: str | Path, *, on_verified_save=None) -> None:
        self.key_path = Path(data_dir) / "credentials.key"
        self.data_path = Path(data_dir) / "credentials.enc"
        self._records = {}
        self._lock = threading.RLock()
        self._closed = False
        self._on_verified_save = on_verified_save
        try:
            self.key_path.parent.mkdir(parents=True, exist_ok=True)
            if self.key_path.is_symlink() or self.data_path.is_symlink():
                raise ValueError
            if self.data_path.exists() and not self.key_path.exists():
                raise ValueError
            if not self.key_path.exists():
                _atomic_write(self.key_path, Fernet.generate_key())
            os.chmod(self.key_path, 0o600)
            self._fernet = Fernet(self.key_path.read_bytes())
            if self.data_path.exists():
                os.chmod(self.data_path, 0o600)
                records = json.loads(self._fernet.decrypt(self.data_path.read_bytes()))
                if not isinstance(records, dict):
                    raise ValueError
                migrated = False
                for owner, record in records.items():
                    if "role" not in record:
                        record["role"] = {}
                        migrated = True
                    for field in ("nickname", "avatar"):
                        if field not in record:
                            record[field] = ""
                            migrated = True
                    self._validate_record(owner, record)
                    if "revision" not in record:
                        record["revision"] = uuid.uuid4().hex
                        migrated = True
                    if "authorization_id" not in record:
                        record["authorization_id"] = uuid.uuid4().hex
                        migrated = True
                    if "initiator_qq" not in record:
                        record["initiator_qq"] = owner
                        migrated = True
                    # 群聊扫码记录来源群；私聊或旧凭证留空，按已绑定群成员名单核对。
                    for field in ("origin_platform_id", "origin_group_id"):
                        if field not in record:
                            record[field] = None
                            migrated = True
                    if not record.get("origin_platform_id") or not record.get("origin_group_id"):
                        if (
                            record.get("origin_platform_id") is not None
                            or record.get("origin_group_id") is not None
                        ):
                            record["origin_platform_id"] = None
                            record["origin_group_id"] = None
                            migrated = True
                self._records = records
                if migrated:
                    self._persist(records)
                register_secret_source(self._secret_tokens)
            else:
                register_secret_source(self._secret_tokens)
        except Exception as error:
            logger.warning(
                "[超核签到] 凭证存储初始化失败 "
                f"error={type(error).__name__} os={os.name} "
                f"fchmod={hasattr(os, 'fchmod')} "
                f"key_exists={self.key_path.exists()} "
                f"data_exists={self.data_path.exists()} "
                f"key_symlink={self.key_path.is_symlink()} "
                f"data_symlink={self.data_path.is_symlink()}"
            )
            raise CredentialError("activity", "storage") from None

    @staticmethod
    def _validate_record(owner: str, record: dict) -> None:
        fields = {
            "owner_qq",
            "headers",
            "team_id",
            "team_name",
            "role",
            "nickname",
            "avatar",
            "verified",
            "consent_at",
            "last_used_at",
            "invalid",
        }
        optional = {
            "revision",
            "authorization_id",
            "initiator_qq",
            "origin_platform_id",
            "origin_group_id",
            "refresh_token",
            "pending_identity",
            "role_app_id_verified",
        }
        if (
            not _owner_id(owner)
            or not isinstance(record, dict)
            or not fields.issubset(set(record))
            or not set(record).issubset(fields | optional)
            or record["owner_qq"] != owner
        ):
            raise CredentialError("identity")
        if "initiator_qq" in record and not _qq(record["initiator_qq"]):
            raise CredentialError("identity")
        if (
            "pending_identity" in record
            and record["pending_identity"] is not None
            and type(record["pending_identity"]) is not bool
        ):
            raise CredentialError("identity")
        if (
            "role_app_id_verified" in record
            and record["role_app_id_verified"] is not None
            and type(record["role_app_id_verified"]) is not bool
        ):
            raise CredentialError("identity")
        if (
            "refresh_token" in record
            and record["refresh_token"] is not None
            and not _refresh_token_value(record["refresh_token"])
        ):
            raise CredentialError("identity")
        for field in ("origin_platform_id", "origin_group_id"):
            if field in record and record[field] is not None and (
                not isinstance(record[field], str)
                or not record[field]
                or len(record[field]) > 128
            ):
                raise CredentialError("identity")
        if (record.get("origin_platform_id") is None) != (
            record.get("origin_group_id") is None
        ):
            raise CredentialError("identity")
        for field in ("revision", "authorization_id"):
            if field in record and (
                not isinstance(record[field], str)
                or re.fullmatch(r"[0-9a-f]{32}", record[field]) is None
            ):
                raise CredentialError("identity")
        _headers(record["headers"])
        _role(record["role"])
        if record.get("role_app_id_verified") is True and not record["role"]:
            raise CredentialError("identity")
        for field in ("nickname", "avatar"):
            if (
                not isinstance(record[field], str)
                or len(record[field]) > 4096
                or any(ord(char) < 32 or ord(char) == 127 for char in record[field])
            ):
                raise CredentialError("identity")
        if type(record["verified"]) is not bool or type(record["invalid"]) is not bool:
            raise CredentialError("identity")
        for field in ("consent_at", "last_used_at"):
            if not isinstance(record[field], str) or not record[field]:
                raise CredentialError("identity")
            try:
                stamp = datetime.fromisoformat(record[field])
                if stamp.tzinfo is None:
                    raise ValueError
            except ValueError:
                raise CredentialError("identity") from None
        if record["team_id"] is not None and not _team_id(record["team_id"]):
            raise CredentialError("identity")
        if record["team_name"] is not None and (
            not isinstance(record["team_name"], str) or len(record["team_name"]) > 512
        ):
            raise CredentialError("identity")
        is_wx_pending = (
            record["headers"].get("T-ACCOUNT-TYPE") == "wx"
            and bool(record.get("pending_identity"))
        )
        for value in (
            record["team_id"],
            record["team_name"],
            record["nickname"],
            record["avatar"],
            record.get("origin_platform_id"),
            record.get("origin_group_id"),
            *record["role"].values(),
        ):
            if value is not None and any(
                secret in str(value)
                for secret in (
                    *(
                        ()
                        if is_wx_pending
                        else (record["headers"]["T-OPENID"],)
                    ),
                    record["headers"]["T-ACCESS-TOKEN"],
                    *(
                        (record["refresh_token"],)
                        if record.get("refresh_token")
                        else ()
                    ),
                )
            ):
                raise CredentialError("identity")

    def _persist(self, records: dict) -> None:
        with self._lock:
            if self._closed:
                raise CredentialError("activity", "storage")
            try:
                # Do not recreate a deleted/replaced key while an instance is alive.
                if self.key_path.is_symlink() or self.data_path.is_symlink():
                    raise ValueError
                key = self.key_path.read_bytes()
                if Fernet(key).decrypt(self._fernet.encrypt(b"key-check")) != b"key-check":
                    raise ValueError
                os.chmod(self.key_path, 0o600)
                encrypted = self._fernet.encrypt(
                    json.dumps(records, ensure_ascii=False).encode("utf-8")
                )
                _atomic_write(self.data_path, encrypted)
            except Exception:
                raise CredentialError("activity", "storage") from None
            self._records = records

    def save(
        self,
        owner_qq: str,
        headers: dict,
        *,
        verified: bool,
        consent_at: str,
        team_id=None,
        team_name=None,
        initiator_qq: str | None = None,
        role=None,
        nickname=None,
        avatar=None,
        origin_platform_id: str | None = None,
        origin_group_id: str | None = None,
        refresh_token: str | None = None,
        pending_identity: bool = False,
        replace_related: bool = True,
        role_app_id_verified: bool | None = None,
    ) -> None:
        with self._lock:
            previous = self._records.get(owner_qq, {})
            role = role if role is not None else previous.get("role", {})
            clean_role, verified_app_id = _merge_verified_role(
                previous, _role(role), role_app_id_verified
            )
            nickname = nickname if nickname is not None else previous.get("nickname", "")
            avatar = avatar if avatar is not None else previous.get("avatar", "")
            clean_origin_platform = (
                origin_platform_id if origin_platform_id and origin_group_id else None
            )
            clean_origin_group = (
                origin_group_id if origin_platform_id and origin_group_id else None
            )
            record = {
                "owner_qq": owner_qq,
                "initiator_qq": owner_qq if initiator_qq is None else initiator_qq,
                "headers": _headers(headers),
                "verified": verified,
                "consent_at": consent_at,
                "team_id": team_id,
                "team_name": team_name,
                "role": clean_role,
                "role_app_id_verified": verified_app_id,
                "nickname": nickname,
                "avatar": avatar,
                "origin_platform_id": clean_origin_platform,
                "origin_group_id": clean_origin_group,
                "last_used_at": datetime.now(timezone.utc).isoformat(),
                "invalid": False,
                "revision": uuid.uuid4().hex,
                "authorization_id": uuid.uuid4().hex,
            }
            if refresh_token is not None:
                record["refresh_token"] = refresh_token
            if pending_identity:
                record["pending_identity"] = True
            self._validate_record(owner_qq, record)
            records = dict(self._records)
            for existing_owner, existing in list(records.items()):
                if (
                    replace_related
                    and existing_owner != owner_qq
                    and existing.get("initiator_qq", existing_owner)
                    == record["initiator_qq"]
                    and existing.get("initiator_qq") != existing_owner
                ):
                    del records[existing_owner]
            records[owner_qq] = record
            self._persist(records)
            if verified and callable(self._on_verified_save):
                self._on_verified_save(owner_qq)

    def update_tokens(
        self,
        owner_qq: str,
        *,
        expected_headers: dict,
        expected_authorization_id: str | None = None,
        access_token: str,
        refresh_token: str | None = None,
    ) -> bool:
        """Update a credential's access_token (and optional refresh_token) in place after OAuth refresh."""
        with self._lock:
            current = self._records.get(owner_qq)
            if (
                self._closed or not current or current["headers"] != expected_headers
                or expected_authorization_id is not None
                and current["authorization_id"] != expected_authorization_id
            ):
                return False
            new_headers = {**current["headers"], "T-ACCESS-TOKEN": access_token}
            updated = {
                **copy.deepcopy(current),
                "headers": _headers(new_headers),
                "last_used_at": datetime.now(timezone.utc).isoformat(),
                "invalid": False,
                "revision": uuid.uuid4().hex,
            }
            if refresh_token is not None:
                updated["refresh_token"] = refresh_token
            self._validate_record(owner_qq, updated)
            records = dict(self._records)
            records[owner_qq] = updated
            self._persist(records)
            if updated.get("verified") and callable(self._on_verified_save):
                self._on_verified_save(owner_qq)
            return True

    def update_identity(
        self,
        owner_qq: str,
        *,
        expected_headers: dict,
        expected_authorization_id: str | None = None,
        team_id,
        team_name,
        role: dict,
        nickname: str,
        avatar: str,
        new_owner_qq: str | None = None,
        role_app_id_verified: bool | None = None,
    ) -> bool:
        """Refresh the credential owner's team_info identity (and migrate owner_qq if confirmed)."""
        with self._lock:
            current = self._records.get(owner_qq)
            if (
                self._closed or not current or current["headers"] != expected_headers
                or expected_authorization_id is not None
                and current["authorization_id"] != expected_authorization_id
            ):
                return False
            target_owner = str(new_owner_qq or owner_qq).strip()
            if not _owner_id(target_owner):
                raise CredentialError("identity")
            target = self._records.get(target_owner)
            if target_owner != owner_qq and target is not None and target["authorization_id"] != current["authorization_id"]:
                return False
            clean_role, verified_app_id = _merge_verified_role(
                current, _role(role), role_app_id_verified
            )
            updated = {
                **copy.deepcopy(current),
                "owner_qq": target_owner,
                "team_id": team_id,
                "team_name": team_name,
                "role": clean_role,
                "role_app_id_verified": verified_app_id,
                "nickname": nickname,
                "avatar": avatar,
            }
            if team_id is not None:
                updated.pop("pending_identity", None)
            self._validate_record(target_owner, updated)
            changed = (
                target_owner != owner_qq
                or bool(current.get("pending_identity")) != bool(updated.get("pending_identity"))
                or current.get("role_app_id_verified") is not updated["role_app_id_verified"]
                or any(
                    updated[key] != current[key]
                    for key in ("team_id", "team_name", "role", "nickname", "avatar")
                )
            )
            if not changed:
                return True
            updated["revision"] = uuid.uuid4().hex
            records = dict(self._records)
            if target_owner != owner_qq:
                records.pop(owner_qq, None)
            for existing_owner, existing in list(records.items()):
                if (
                    existing_owner != target_owner
                    and existing.get("initiator_qq", existing_owner)
                    == updated.get("initiator_qq", target_owner)
                    and existing.get("initiator_qq", existing_owner) != existing_owner
                ):
                    del records[existing_owner]
            records[target_owner] = updated
            self._persist(records)
            if updated.get("verified") and callable(self._on_verified_save):
                self._on_verified_save(target_owner)
            return True

    def delete(self, owner_qq: str) -> bool:
        with self._lock:
            if not _owner_id(owner_qq):
                raise CredentialError("identity")
            removed = [
                key
                for key, record in self._records.items()
                if key == owner_qq or record.get("initiator_qq") == owner_qq
            ]
            if not removed:
                return False
            records = dict(self._records)
            for key in removed:
                del records[key]
            self._persist(records)
            return True

    def delete_exact(self, owner_qq: str, *, expected_revision: str | None = None) -> bool:
        """Delete only the specified record, optionally checking its revision."""
        with self._lock:
            if not _owner_id(owner_qq):
                raise CredentialError("identity")
            record = self._records.get(owner_qq)
            if not record or (
                expected_revision is not None and record.get("revision") != expected_revision
            ):
                return False
            records = dict(self._records)
            del records[owner_qq]
            self._persist(records)
            return True

    def rows(self) -> list[dict]:
        return [
            {
                **{
                    key: copy.deepcopy(value)
                    for key, value in record.items()
                    if key
                    not in {
                        "headers",
                        "role",
                        "revision",
                        "authorization_id",
                        "refresh_token",
                        "role_app_id_verified",
                    }
                },
                "account_type": record["headers"].get("T-ACCOUNT-TYPE", ""),
            }
            for record in self._records.values()
        ]

    def _secret_tokens(self) -> list[str]:
        tokens: list[str] = []
        for record in self._records.values():
            if not isinstance(record, dict):
                continue
            headers = record.get("headers")
            if isinstance(headers, dict) and headers.get("T-ACCESS-TOKEN"):
                tokens.append(str(headers["T-ACCESS-TOKEN"]))
            if record.get("refresh_token"):
                tokens.append(str(record["refresh_token"]))
        return tokens


    def authorization_id(self, owner_qq: str) -> str | None:
        record = self._records.get(owner_qq)
        if self._closed or not record or not record["verified"] or record["invalid"]:
            return None
        return record["authorization_id"]

    def authorization_matches(self, record: dict) -> bool:
        current = self._records.get(record.get("owner_qq"))
        return bool(
            not self._closed and current and record.get("authorization_id")
            and current["authorization_id"] == record["authorization_id"]
        )

    def is_current(self, record: dict) -> bool:
        current = self._records.get(record.get("owner_qq"))
        return bool(
            not self._closed and current and current["verified"] and not current["invalid"]
            and record.get("authorization_id") == current["authorization_id"]
            and record.get("headers") == current["headers"]
        )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            unregister_secret_source(self._secret_tokens)
            self._records = {}
            self._on_verified_save = None

    def get(self, owner_qq: str) -> dict | None:
        record = self._records.get(owner_qq)
        return copy.deepcopy(record) if record else None

    def usable(self, owner_qq: str) -> dict | None:
        """Only the verified owner identity can authorize activity reads."""
        record = self.get(owner_qq)
        if not record or not record["verified"] or record["invalid"]:
            return None
        return record

    def usable_for_initiator(self, initiator_qq: str) -> dict | None:
        """Find a usable verified credential belonging to or initiated by initiator_qq."""
        direct = self.usable(initiator_qq)
        if direct is not None:
            return direct
        matches = [
            copy.deepcopy(record)
            for record in self._records.values()
            if record.get("initiator_qq") == initiator_qq
            and record.get("verified")
            and not record.get("invalid")
        ]
        if not matches:
            return None
        matches.sort(key=lambda item: item.get("last_used_at", ""))
        return matches[-1]

    def origin_of(self, owner_qq: str) -> tuple[str | None, str | None]:
        record = self._records.get(owner_qq) or {}
        return (
            record.get("origin_platform_id"),
            record.get("origin_group_id"),
        )

    def mark_invalid(
        self, owner_qq: str, *, expected_headers: dict | None = None,
        expected_authorization_id: str | None = None
    ) -> bool:
        with self._lock:
            record = self._records.get(owner_qq)
            if (
                self._closed or not record
                or expected_headers is not None
                and record["headers"] != expected_headers
                or expected_authorization_id is not None
                and record["authorization_id"] != expected_authorization_id
            ):
                return False
            records = copy.deepcopy(self._records)
            records[owner_qq]["invalid"] = True
            self._persist(records)
            return True

    def mark_used(
        self, owner_qq: str, *, expected_headers: dict | None = None,
        expected_authorization_id: str | None = None,
    ) -> None:
        with self._lock:
            record = self._records.get(owner_qq)
            if (
                self._closed or not record
                or expected_headers is not None
                and record["headers"] != expected_headers
                or expected_authorization_id is not None
                and record["authorization_id"] != expected_authorization_id
            ):
                return
            records = copy.deepcopy(self._records)
            records[owner_qq]["last_used_at"] = datetime.now(timezone.utc).isoformat()
            self._persist(records)


def _zero(value: object) -> bool:
    return type(value) is int and value == 0 or type(value) is str and value == "0"


def _verify_payload(
    payload: object, owner_qq: str, scanned_qq: str | None, headers: dict
) -> dict:
    if not isinstance(payload, dict) or not _zero(payload.get("ret")):
        raise CredentialError("activity")
    business = payload.get("data")
    if isinstance(business, str):
        try:
            business = json.loads(business)
        except (ValueError, TypeError):
            raise CredentialError("activity") from None
    if (
        not isinstance(business, dict)
        or not _zero(business.get("ret"))
        or not _zero(business.get("status"))
    ):
        raise CredentialError("activity")
    team = business.get("data")
    if (
        not isinstance(team, dict)
        or type(team.get("exist")) is not int
        or team["exist"] not in (0, 1)
    ):
        raise CredentialError("identity", "malformed_identity")
    if team["exist"] == 0:
        if headers["T-ACCOUNT-TYPE"] == "wx":
            if scanned_qq is not None:
                if not _wx_uid(scanned_qq) or (
                    owner_qq and not _qq(owner_qq) and scanned_qq != owner_qq
                ):
                    raise CredentialError("identity", "mismatch")
                return {
                    "verified": True,
                    "team_id": None,
                    "team_name": None,
                    "role": {},
                    "nickname": "",
                    "avatar": "",
                    "owner_qq": scanned_qq,
                    "pending_identity": True,
                }
            raise CredentialError("identity", "no_team")
        target_qq = scanned_qq if scanned_qq is not None else owner_qq
        if not _qq(target_qq) or (
            scanned_qq is not None and owner_qq and scanned_qq != owner_qq
        ):
            raise CredentialError("identity", "mismatch")
        result = {
            "verified": True,
            "team_id": None,
            "team_name": None,
            "role": {},
            "nickname": "",
            "avatar": "",
        }
        if scanned_qq is not None and not owner_qq:
            result["owner_qq"] = scanned_qq
        return result
    mates = team.get("team_mates")
    if not isinstance(mates, list):
        raise CredentialError("identity", "malformed_identity")
    selves = []
    for mate in mates:
        if (
            not isinstance(mate, dict)
            or type(mate.get("self")) is not int
            or mate["self"] not in (0, 1)
            or not isinstance(mate.get("uid"), str)
            or not mate["uid"]
        ):
            raise CredentialError("identity", "malformed_identity")
        if mate["self"] == 1:
            selves.append(mate)
    if not selves:
        raise CredentialError("identity", "missing_self")
    if len(selves) > 1:
        raise CredentialError("identity", "multiple_self")
    self_mate = selves[0]
    uid = self_mate["uid"]
    verified = False
    if _qq(uid):
        if scanned_qq is not None:
            if uid != scanned_qq or (owner_qq and uid != owner_qq):
                raise CredentialError("identity", "mismatch")
        elif uid != owner_qq:
            raise CredentialError("identity", "mismatch")
        verified = True
    elif _wx_uid(uid) and headers["T-ACCOUNT-TYPE"] == "wx":
        if scanned_qq is not None:
            if not _wx_uid(scanned_qq) or (owner_qq and uid != owner_qq):
                raise CredentialError("identity", "mismatch")
            verified = True
        elif owner_qq and not _qq(owner_qq) and uid != owner_qq:
            raise CredentialError("identity", "mismatch")
    else:
        raise CredentialError("identity", "malformed_identity")
    team_id, team_name = team.get("team_id"), team.get("team_name")
    if not _team_id(team_id) or not isinstance(team_name, str) or len(team_name) > 512:
        raise CredentialError("identity", "malformed_identity")
    self_name = self_mate.get("name")
    if self_name is not None and (
        not isinstance(self_name, str) or len(self_name) > 512
    ):
        raise CredentialError("identity", "malformed_identity")
    self_member_id = self_mate.get("Member_id")
    if self_member_id is not None and not _team_id(self_member_id):
        raise CredentialError("identity", "malformed_identity")
    # Remote display metadata must not echo credentials into dashboard responses.
    if any(
        secret in str(value)
        for value in (team_id, team_name, self_name, self_member_id)
        if value is not None
        for secret in (headers["T-OPENID"], headers["T-ACCESS-TOKEN"])
    ):
        raise CredentialError("identity", "malformed_identity")
    try:
        member_role = role_from_member(self_mate)
    except CredentialError as error:
        if error.reason == "missing_role" and is_unbound_team_member_role(self_mate):
            member_role = {}
        else:
            raise
    result = {
        "verified": verified,
        "team_id": team_id,
        "team_name": team_name,
        "role": member_role,
        "nickname": self_mate.get("name", ""),
        "avatar": self_mate.get("avatar", ""),
    }
    if scanned_qq is not None and not owner_qq:
        result["owner_qq"] = uid
        if self_name:
            result["self_name"] = self_name.strip()
        if self_member_id is not None:
            result["self_member_id"] = str(self_member_id)
    elif scanned_qq is not None and self_name:
        result["self_name"] = self_name.strip()
    return result


async def verify_owner(
    headers: dict,
    owner_qq: str | None = None,
    *,
    scanned_qq: str | None = None,
    client=None,
    scope: dict,
) -> dict:
    headers = _headers(headers)
    if scanned_qq is not None:
        if not _owner_id(scanned_qq) or (
            owner_qq is not None and not _owner_id(owner_qq)
        ):
            raise CredentialError("identity", "malformed_identity")
        if owner_qq is not None and scanned_qq != owner_qq:
            raise CredentialError("identity", "mismatch")
    elif not _owner_id(owner_qq):
        raise CredentialError("identity", "malformed_identity")
    team_info = scope["allowed"].get("team_info")
    if not team_info:
        raise ActivityNotConfigured("尚未解析到小队信息流程编号")
    payload = await request_activity(
        headers, team_info, client=client, scope=scope
    )
    result = _verify_payload(payload, owner_qq or "", scanned_qq, headers)
    if result.get("team_id") is not None and not result.get("role"):
        result["role"] = await resolve_claim_role(
            headers,
            role=None,
            client=client,
            scope=scope,
            require_unique_role=True,
        )
    return result


async def resolve_claim_role(
    headers: dict,
    role: dict | None = None,
    *,
    client=None,
    scope: dict,
    fallback_role: dict | None = None,
    on_fallback=None,
    require_unique_role: bool = False,
) -> dict:
    """Read the canonical role from GetRecentRoleList."""
    headers = _headers(headers)
    role = _role(role)
    clean_fallback = _role(fallback_role) if fallback_role is not None else {}
    if client is None:
        async with aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(), timeout=aiohttp.ClientTimeout(total=20)
        ) as session:
            return await resolve_claim_role(
                headers,
                role,
                client=session,
                scope=scope,
                fallback_role=clean_fallback or None,
                on_fallback=on_fallback,
                require_unique_role=require_unique_role,
            )
    url = "https://bgw.xinyue.qq.com/amp2.RoleSrv/GetRecentRoleList"
    request_headers = {
        **headers,
        "T-MODE": "true",
        "T-ACT-ENV": "production",
        "T-DEVICE-TYPE": "pc",
        "X-Request-Source": "ceiba",
        "Origin": scope["origin"],
        "Referer": scope["referer"],
    }
    body = {"game_code": "bpm", "device": "both", "num": 5, "scene": "ceiba"}
    visible_url, started = log_request(
        "POST", url, headers=request_headers, body=body
    )
    try:
        async with client.post(
            url,
            headers=request_headers,
            json=body,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=20),
        ) as response:
            if response.status != 200:
                log_response("POST", visible_url, response.status, started)
                raise CredentialError("network")
            try:
                payload = await response.json(content_type=None)
            except (ValueError, TypeError):
                log_response("POST", visible_url, response.status, started, failed=True)
                raise CredentialError("activity") from None
            log_response("POST", visible_url, response.status, started, body=payload)
    except CredentialError:
        raise
    except Exception as error:
        log_error("POST", visible_url, started, error)
        raise CredentialError("network") from None
    if isinstance(payload, dict) and str(payload.get("ret")) == "7001":
        raise CredentialError("activity", "invalid_credential")
    if isinstance(payload, dict) and str(payload.get("ret")) == "300015":
        if (
            role
            and clean_fallback
            and isinstance(clean_fallback.get("game_app_id"), str)
            and clean_fallback["game_app_id"]
            and same_role_identity(role, clean_fallback)
        ):
            if callable(on_fallback):
                on_fallback()
            return {**role, "game_app_id": clean_fallback["game_app_id"]}
        raise CredentialError("activity", "recent_role_unavailable")
    if not isinstance(payload, dict) or not _zero(payload.get("ret")):
        raise CredentialError("activity")
    roles = payload.get("roles")
    if not isinstance(roles, list):
        raise CredentialError("identity", "missing_role")
    if not role:
        deduped: dict[str, dict] = {}
        for candidate in roles:
            if not isinstance(candidate, dict):
                continue
            if not isinstance(candidate.get("game_app_id"), str) or not candidate["game_app_id"]:
                continue
            try:
                parsed = role_from_member(candidate)
            except CredentialError:
                continue
            if not require_unique_role:
                return parsed
            deduped.setdefault(parsed["role_id"], parsed)
        if require_unique_role and len(deduped) == 1:
            return next(iter(deduped.values()))
        raise CredentialError("identity", "missing_role")
    matches = [
        candidate for candidate in roles if isinstance(candidate, dict)
        and same_role_identity(candidate, role)
    ]
    if (
        len(matches) != 1
        or not isinstance(matches[0].get("game_app_id"), str)
        or not matches[0]["game_app_id"]
    ):
        raise CredentialError("identity", "missing_role")
    canonical = role_from_member(matches[0])
    # gameGopenid in team_info is not a reliable source of the game's app ID.
    return {**role, "game_app_id": canonical["game_app_id"]}


async def request_activity(
    headers: dict,
    flow_id: int,
    *,
    client=None,
    role: dict | None = None,
    nickname: str = "",
    avatar: str = "",
    scope: dict,
) -> object:
    """Allowlisted activity flows used by reads and scheduled reward jobs.

    scope 必须由调用方传入 activity_scope(settings)：白名单、actId、Referer
    与 via_source 全部来自本期设置，这里不保留任何兜底值。
    """
    if flow_id not in scope["allowed_ids"]:
        raise CredentialError("activity")
    headers = _headers(headers)
    if headers.get("T-ACCESS-TOKEN"):
        add_session_secrets(0, (headers["T-ACCESS-TOKEN"],))
    role = _role(role)
    # 团队级流程不要求角色；按本期编号判断，换期后仍成立。
    if flow_id not in scope["team_ids"] and not role:
        raise CredentialError("identity", "missing_role")
    if (
        not isinstance(nickname, str)
        or not isinstance(avatar, str)
        or len(nickname) > 512
        or len(avatar) > 4096
    ):
        raise CredentialError("identity", "malformed_identity")
    if client is None:
        async with aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(), timeout=aiohttp.ClientTimeout(total=20)
        ) as session:
            return await request_activity(
                headers,
                flow_id,
                client=session,
                role=role,
                nickname=nickname,
                avatar=avatar,
                scope=scope,
            )
    request_headers = {
        **headers,
        "T-MODE": "true",
        "T-ACT-ENV": "production",
        "T-DEVICE-TYPE": "pc",
        "X-Request-Source": "ceiba",
        "Origin": scope["origin"],
        "Referer": scope["referer"],
    }
    body = {
        "biz_id": "supercore",
        "act_id": scope["act_id"],
        "flow_id": flow_id,
        "role": role,
        "gid": "1488",
        "data": json.dumps(
            {
                "ceiba_plat_id": "ios",
                "gid": "1488",
                "c_bind_club_id": "",
                "user_attach": json.dumps(
                    {"nickName": nickname, "avatar": avatar, "avatarUrl": avatar},
                    ensure_ascii=False,
                )
                if flow_id not in scope["team_ids"]
                else "{}",
                "c_frontend_context": json.dumps(
                    {
                        "via": "",
                        "via_source": "" if flow_id in scope["exempt_ids"]
                        else scope["via_source"],
                    }
                ),
                "cExtData": {},
            },
            ensure_ascii=False,
        ),
    }
    params = {"flowId": str(flow_id), "actId": str(scope["act_id"])}
    visible_url, started = log_request(
        "POST",
        ACTIVITY_URL,
        params=params,
        headers=request_headers,
        body=body,
        flow_id=flow_id,
    )
    try:
        async with client.post(
            ACTIVITY_URL,
            params=params,
            headers=request_headers,
            json=body,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=20),
        ) as response:
            if response.status != 200:
                log_response("POST", visible_url, response.status, started, flow_id=flow_id)
                raise CredentialError("network")
            try:
                payload = await response.json(content_type=None)
            except (ValueError, TypeError):
                log_response(
                    "POST", visible_url, response.status, started, flow_id=flow_id, failed=True
                )
                raise CredentialError("activity") from None
            log_response(
                "POST", visible_url, response.status, started, body=payload, flow_id=flow_id
            )
    except CredentialError:
        raise
    except Exception as error:
        log_error("POST", visible_url, started, error, flow_id=flow_id)
        raise CredentialError("network") from None
    return payload


WX_REFRESH_URL = "https://api.weixin.qq.com/sns/oauth2/refresh_token"


async def refresh_wechat_token(
    headers: dict,
    refresh_token: str,
    *,
    client=None,
) -> tuple[str, str]:
    """Refresh a WeChat OAuth access_token via official sns/oauth2/refresh_token."""
    headers = _headers(headers)
    if (
        headers.get("T-ACCOUNT-TYPE") != "wx"
        or not _wx_appid(headers.get("T-APPID"))
        or not _refresh_token_value(refresh_token)
    ):
        raise CredentialError("activity", "invalid_credential")
    add_session_secrets(0, (headers["T-ACCESS-TOKEN"], refresh_token))
    if client is None:
        async with aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(), timeout=aiohttp.ClientTimeout(total=20)
        ) as session:
            return await refresh_wechat_token(headers, refresh_token, client=session)
    params = {
        "appid": headers["T-APPID"],
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }
    visible_url, started = log_request("GET", WX_REFRESH_URL, params=params)
    try:
        async with client.get(
            WX_REFRESH_URL,
            params=params,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=20),
        ) as response:
            if response.status != 200:
                log_response("GET", visible_url, response.status, started, failed=True)
                raise CredentialError("network")
            try:
                payload = await response.json(content_type=None)
            except (ValueError, TypeError):
                log_response("GET", visible_url, response.status, started, failed=True)
                raise CredentialError("network") from None
            if isinstance(payload, dict):
                for field in ("access_token", "refresh_token"):
                    if isinstance(payload.get(field), str) and payload[field]:
                        add_session_secrets(0, (payload[field],))
            log_response("GET", visible_url, response.status, started, body=payload)
    except CredentialError:
        raise
    except Exception as error:
        log_error("GET", visible_url, started, error)
        raise CredentialError("network") from None
    if not isinstance(payload, dict) or (
        "errcode" in payload and not _zero(payload.get("errcode"))
    ):
        raise CredentialError("activity", "invalid_credential")
    new_access = payload.get("access_token")
    new_refresh = payload.get("refresh_token")
    new_openid = payload.get("openid")
    if (
        not _refresh_token_value(new_access)
        or not _refresh_token_value(new_refresh)
        or new_openid != headers["T-OPENID"]
    ):
        raise CredentialError("activity", "invalid_credential")
    return str(new_access), str(new_refresh)
