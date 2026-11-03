"""Encrypted activity credentials and read-only owner verification."""

import copy
import json
import os
import re
import shlex
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
from cryptography.fernet import Fernet


HEADER_NAMES = ("T-OPENID", "T-APPID", "T-ACCESS-TOKEN", "T-ACCOUNT-TYPE")
ACTIVITY_URL = "https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex"
ACTIVITY_REFERER = (
    "https://act.supercore.qq.com/supercore/act/ab0922188bc984de4a956f78c6bcd7ce4/"
)
CONSENT_SECTIONS = (
    ("这次会做什么", "核对你的小队身份，保存用于超核活动的凭证。"),
    (
        "泄露会有什么风险",
        "活动凭证不能用于登录 QQ 或读取聊天。若泄露，他人可能在活动中代领奖、抽奖、"
        "进退小队，查看或修改收货地址及手机号。",
    ),
    (
        "凭证交给谁保管",
        "凭证加密保存在此 Bot 的服务器，请只在信任维护者时提交。"
        "扫码时的临时登录信息仅用于换取活动凭证，完成后立即丢弃。",
    ),
    (
        "怎么删除和撤销",
        "私聊发送「超核 删除凭证」可删除 Bot 保存的副本。"
        "撤销授权：手机 QQ 头像 → 设置 → 账号与安全 → 账号绑定与授权管理 → "
        "移动应用与网络应用 → 右上角「管理」→ 勾选「腾讯游戏超核玩家」→「解除」。",
    ),
)
CONSENT_TEXT = "\n\n".join(f"{title}\n{text}" for title, text in CONSENT_SECTIONS)


# #region agent log
_DEBUG_LOG = Path(__file__).resolve().parent.parent / "debug-agent.log"


def _debug_log(log_id: str, location: str, data: dict) -> None:
    try:
        with _DEBUG_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"id": log_id, "loc": location, "data": data}, ensure_ascii=False) + "\n")
    except Exception:
        pass


# #endregion


_MESSAGES = {
    "network": "网络或 HTTP 请求失败，请稍后重试。",
    "scan": "扫码状态异常，请重新登录或改用管理面板录入。",
    "authorization": "登录授权校验失败，请重新登录。",
    "exchange": "活动凭证兑换失败，请重新登录。",
    "activity": "活动凭证无效或业务校验失败，请重新提交。",
    "identity": "身份核对失败，请确认所有者、扫码账号和小队本人一致。",
}
_REASONS = {
    "expired": "二维码已过期，请重新发送“登录”。",
    "fallback": "登录暂时不可用，请重试或改用管理面板录入凭证。",
    "storage": "凭证存储不可用，请联系管理员检查加密文件与密钥。",
    "headers": "请提供完整且有效的四项活动请求头。",
    "no_team": "凭证所属账号尚无小队，无法保存凭证。",
    "missing_self": "小队中未找到凭证所属的本人项，无法保存凭证。",
    "multiple_self": "小队中存在多个本人项，无法核对身份。",
    "malformed_identity": "小队或身份字段格式异常，无法核对身份。",
    "mismatch": "凭证本人、扫码账号或所有者不一致，无法保存凭证。",
}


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
    if (
        value["T-ACCOUNT-TYPE"] not in {"qc", "wx"}
        or not value["T-APPID"].isascii()
        or not value["T-APPID"].isdigit()
    ):
        raise CredentialError("activity", "headers")
    return {name: value[name] for name in HEADER_NAMES}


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
        _debug_log("A", "credentials.atomic_write.before_private_mode", {
            "target_name": path.name,
            "fchmod_available": hasattr(os, "fchmod"),
            "os_name": os.name,
        })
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
    def __init__(self, data_dir: str | Path) -> None:
        self.key_path = Path(data_dir) / "credentials.key"
        self.data_path = Path(data_dir) / "credentials.enc"
        self._records = {}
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
                    self._validate_record(owner, record)
                    if "revision" not in record:
                        record["revision"] = uuid.uuid4().hex
                        migrated = True
                self._records = records
                if migrated:
                    self._persist(records)
        except Exception as error:
            _debug_log("B", "credentials.store_init.exception", {
                "error_type": type(error).__name__,
                "fchmod_available": hasattr(os, "fchmod"),
                "os_name": os.name,
                "key_exists": self.key_path.exists(),
                "data_exists": self.data_path.exists(),
                "key_is_symlink": self.key_path.is_symlink(),
                "data_is_symlink": self.data_path.is_symlink(),
            })
            raise CredentialError("activity", "storage") from None

    @staticmethod
    def _validate_record(owner: str, record: dict) -> None:
        fields = {
            "owner_qq",
            "headers",
            "team_id",
            "team_name",
            "verified",
            "consent_at",
            "last_used_at",
            "invalid",
        }
        if (
            not _qq(owner)
            or not isinstance(record, dict)
            or set(record) not in (fields, fields | {"revision"})
            or record["owner_qq"] != owner
        ):
            raise CredentialError("identity")
        if "revision" in record and (
            not isinstance(record["revision"], str)
            or re.fullmatch(r"[0-9a-f]{32}", record["revision"]) is None
        ):
            raise CredentialError("identity")
        _headers(record["headers"])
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
        for value in (record["team_id"], record["team_name"]):
            if value is not None and any(
                secret in str(value)
                for secret in (
                    record["headers"]["T-OPENID"],
                    record["headers"]["T-ACCESS-TOKEN"],
                )
            ):
                raise CredentialError("identity")

    def _persist(self, records: dict) -> None:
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
    ) -> None:
        record = {
            "owner_qq": owner_qq,
            "headers": _headers(headers),
            "verified": verified,
            "consent_at": consent_at,
            "team_id": team_id,
            "team_name": team_name,
            "last_used_at": datetime.now(timezone.utc).isoformat(),
            "invalid": False,
            "revision": uuid.uuid4().hex,
        }
        self._validate_record(owner_qq, record)
        records = dict(self._records)
        records[owner_qq] = record
        self._persist(records)

    def delete(self, owner_qq: str) -> bool:
        if not _qq(owner_qq):
            raise CredentialError("identity")
        if owner_qq not in self._records:
            return False
        records = dict(self._records)
        del records[owner_qq]
        self._persist(records)
        return True

    def rows(self) -> list[dict]:
        return [
            {
                key: copy.deepcopy(value)
                for key, value in record.items()
                if key not in {"headers", "revision"}
            }
            for record in self._records.values()
        ]

    def get(self, owner_qq: str) -> dict | None:
        return copy.deepcopy(self._records.get(owner_qq))

    def usable(self, owner_qq: str) -> dict | None:
        """Only the verified owner identity can authorize activity reads."""
        record = self.get(owner_qq)
        if not record or not record["verified"] or record["invalid"]:
            return None
        return record

    def mark_invalid(
        self, owner_qq: str, *, expected_headers: dict | None = None
    ) -> bool:
        record = self._records.get(owner_qq)
        if (
            not record
            or expected_headers is not None
            and record["headers"] != expected_headers
        ):
            return False
        records = copy.deepcopy(self._records)
        records[owner_qq]["invalid"] = True
        self._persist(records)
        return True

    def mark_used(self, owner_qq: str, *, expected_headers: dict | None = None) -> None:
        record = self._records.get(owner_qq)
        if (
            not record
            or expected_headers is not None
            and record["headers"] != expected_headers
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
        raise CredentialError("identity", "no_team")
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
    uid = selves[0]["uid"]
    verified = False
    if _qq(uid):
        if uid != owner_qq or scanned_qq is not None and uid != scanned_qq:
            raise CredentialError("identity", "mismatch")
        verified = True
    elif (
        scanned_qq is not None
        or headers["T-ACCOUNT-TYPE"] != "wx"
        or re.fullmatch(r"[A-Za-z0-9_-]{28}", uid) is None
        or uid.isdigit()
    ):
        raise CredentialError("identity", "malformed_identity")
    team_id, team_name = team.get("team_id"), team.get("team_name")
    if not _team_id(team_id) or not isinstance(team_name, str) or len(team_name) > 512:
        raise CredentialError("identity", "malformed_identity")
    # Remote display metadata must not echo credentials into dashboard responses.
    if any(
        secret in str(value)
        for value in (team_id, team_name)
        for secret in (headers["T-OPENID"], headers["T-ACCESS-TOKEN"])
    ):
        raise CredentialError("identity", "malformed_identity")
    return {"verified": verified, "team_id": team_id, "team_name": team_name}


async def verify_owner(
    headers: dict, owner_qq: str, *, scanned_qq: str | None = None, client=None
) -> dict:
    headers = _headers(headers)
    if not _qq(owner_qq) or scanned_qq is not None and not _qq(scanned_qq):
        raise CredentialError("identity", "malformed_identity")
    if scanned_qq is not None and scanned_qq != owner_qq:
        raise CredentialError("identity", "mismatch")
    payload = await request_activity(headers, 522109, client=client)
    return _verify_payload(payload, owner_qq, scanned_qq, headers)


async def request_activity(headers: dict, flow_id: int, *, client=None) -> object:
    """Use only the three read-only business flows; never forward server errors."""
    if flow_id not in (522109, 522121, 521971):
        raise CredentialError("activity")
    headers = _headers(headers)
    if client is None:
        async with aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar(), timeout=aiohttp.ClientTimeout(total=20)
        ) as session:
            return await request_activity(headers, flow_id, client=session)
    request_headers = {
        **headers,
        "T-MODE": "true",
        "T-ACT-ENV": "production",
        "T-DEVICE-TYPE": "pc",
        "X-Request-Source": "ceiba",
        "Origin": "https://act.supercore.qq.com",
        "Referer": ACTIVITY_REFERER,
    }
    body = {
        "biz_id": "supercore",
        "act_id": 31015,
        "flow_id": flow_id,
        "role": {},
        "gid": "1488",
        "data": json.dumps(
            {
                "ceiba_plat_id": "ios",
                "gid": "1488",
                "c_bind_club_id": "",
                "user_attach": "{}",
                "c_frontend_context": json.dumps({"via": "", "via_source": "C31015"}),
                "cExtData": {},
            }
        ),
    }
    try:
        async with client.post(
            ACTIVITY_URL,
            params={"flowId": str(flow_id), "actId": "31015"},
            headers=request_headers,
            json=body,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=20),
        ) as response:
            if response.status != 200:
                raise CredentialError("network")
            try:
                payload = await response.json(content_type=None)
            except (ValueError, TypeError):
                raise CredentialError("activity") from None
    except CredentialError:
        raise
    except Exception:
        raise CredentialError("network") from None
    return payload
