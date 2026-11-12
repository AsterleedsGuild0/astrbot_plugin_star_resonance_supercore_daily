"""Dashboard-only credential renewal; never bind a different scanned account."""

from __future__ import annotations

import asyncio
import base64
import secrets
import time

from astrbot.api import logger

from . import timeutil
from .credentials import ActivityNotConfigured, CredentialError


class PanelLoginError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class PanelCredentialLogin:
    ACTIVE = {"starting", "waiting"}
    TTL = 600

    def __init__(self, credentials, store, *, scope, delete, mapping, refresh, factories):
        self.credentials = credentials
        self.store = store
        self.scope = scope
        self.delete = delete
        self.mapping = mapping
        self.refresh = refresh
        self.factories = factories
        self.sessions = {}
        self.closed = False

    def busy(self, member: str) -> bool:
        return any(
            session["status"] in self.ACTIVE
            and member in {session["owner"], session["record"]["initiator_qq"]}
            for session in self.sessions.values()
        )

    def prepare(self, username: str, owner: str, platform: str) -> dict:
        if self.closed:
            raise PanelLoginError("插件正在停止，请刷新管理页面")
        if len(self.sessions) >= 128:
            raise PanelLoginError("登录会话过多，请稍后重试", 429)
        record = self.credentials.get(owner)
        if record is None:
            raise PanelLoginError("凭证已不存在，请刷新列表")
        if self.busy(owner) or self.busy(record["initiator_qq"]):
            raise PanelLoginError("此账号已有进行中的重新登录")
        # 不保留旧 access_token / refresh_token；授权身份用于确认微信原账号。
        identity = {
            key: record["headers"][key]
            for key in ("T-OPENID", "T-APPID", "T-ACCOUNT-TYPE")
        }
        snapshot = {
            key: record.get(key)
            for key in ("initiator_qq", "origin_platform_id", "origin_group_id", "pending_identity")
        }
        session_id = secrets.token_urlsafe(32)
        session = {
            "id": session_id, "username": username, "owner": owner,
            "platform": platform, "record": snapshot, "identity": identity,
            "revision": record["revision"], "mapping": self.mapping(owner, platform),
            "scope": self.scope(), "status": "prepared", "message": "请选择原账号的登录方式",
            "cleared": False, "qr": "", "task": None, "timer": None, "generation": 0,
        }
        self.sessions[session_id] = session
        self._arm(session)
        return self.public(session)

    def _arm(self, session):
        if session["timer"] is not None:
            session["timer"].cancel()
        session["expires"] = time.monotonic() + self.TTL
        session["timer"] = asyncio.get_running_loop().call_later(
            self.TTL, self._expire, session["id"]
        )

    def _expire(self, session_id):
        session = self.sessions.get(session_id)
        if session is None:
            return
        session["timer"].cancel()
        session["generation"] += 1
        task = session["task"]
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()
        if session["status"] != "saved":
            session["status"] = "expired"
            session["message"] = "登录会话已过期"
        session["qr"] = ""
        session["timer"] = asyncio.get_running_loop().call_later(
            self.TTL, self.sessions.pop, session_id, None
        )

    def get(self, username: str, session_id: str) -> dict:
        session = self.sessions.get(session_id) if isinstance(session_id, str) else None
        if session is None or session["username"] != username:
            raise PanelLoginError("登录会话不存在或已过期", 404)
        if session["expires"] <= time.monotonic() and session["status"] in self.ACTIVE | {"prepared"}:
            self._expire(session_id)
        return session

    @staticmethod
    def public(session) -> dict:
        result = {
            "session_id": session["id"], "status": session["status"],
            "message": session["message"], "cleared": session["cleared"],
            "account_type": session["identity"]["T-ACCOUNT-TYPE"],
        }
        if session["qr"]:
            result["qr"] = session["qr"]
        return result

    def start(self, username: str, session_id: str, channel: str, confirmed) -> dict:
        session = self.get(username, session_id)
        if confirmed is not True:
            raise PanelLoginError("请先阅读说明并确认重新登录", 400)
        if session["status"] != "prepared":
            raise PanelLoginError("此确认已使用或过期，请重新发起")
        if not isinstance(channel, str) or channel not in {"qq", "wx"}:
            raise PanelLoginError("登录方式只能是 QQ 或微信", 400)
        expected = "wx" if channel == "wx" else "qc"
        if session["identity"]["T-ACCOUNT-TYPE"] != expected:
            raise PanelLoginError("重新登录只支持原账号的登录方式，不能切换 QQ／微信账号")
        owner = session["owner"]
        if self.busy(owner) or self.busy(session["record"]["initiator_qq"]):
            raise PanelLoginError("此账号已有进行中的重新登录")
        self._check(session, before_delete=True)
        session["channel"] = channel
        session["consent_at"] = timeutil.now().isoformat()
        self._launch(session)
        return self.public(session)

    def _check(self, session, *, before_delete=False):
        if self.closed or self.scope() != session["scope"]:
            raise PanelLoginError("活动配置已变化，请重新发起登录")
        owner = session["owner"]
        if self.mapping(owner, session["platform"]) != session["mapping"]:
            raise PanelLoginError("账号绑定已变化，请刷新列表后重新发起")
        current = self.credentials.get(owner)
        if before_delete:
            if current is None or current["revision"] != session["revision"]:
                raise PanelLoginError("凭证已变化，请刷新列表后重新发起")
        elif current is not None:
            raise PanelLoginError("此账号已保存了新的凭证，本次扫码不会覆盖它")

    def _launch(self, session):
        session["status"] = "starting"
        session["message"] = "正在获取二维码…" if session["cleared"] else "正在清除旧凭证并获取二维码…"
        session["qr"] = ""
        self._arm(session)
        session["generation"] += 1
        session["task"] = asyncio.create_task(self._run(session, session["generation"]))

    async def _run(self, session, generation):
        headers = {}
        metadata = {}

        def check(*, before_delete=False):
            if session["generation"] != generation or session["status"] not in self.ACTIVE:
                raise PanelLoginError("登录已取消或二维码已刷新")
            self._check(session, before_delete=before_delete)

        try:
            if not session["cleared"]:
                check(before_delete=True)
                deleted = await self.delete(session["owner"], expected_revision=session["revision"])
                if not deleted:
                    raise PanelLoginError("未能确认清除旧凭证，请刷新列表后重试")
                session["cleared"] = True
            check()
            async with self.factories(session["channel"])() as login:
                image = await login.start()
                check()
                mime = "image/jpeg" if image.startswith(b"\xff\xd8") else "image/png"
                session["qr"] = f"data:{mime};base64," + base64.b64encode(image).decode("ascii")
                del image
                session["status"] = "waiting"
                session["message"] = "请使用原账号扫码并确认授权"
                headers, metadata = await login.finish(session["owner"], scope=session["scope"])
            check()
            target = self._original_owner(session, headers, metadata)
            if metadata.get("verified") is not True:
                raise PanelLoginError("无法核对扫码账号身份，凭证未保存")
            if target != session["owner"] and self.credentials.get(target) is not None:
                raise PanelLoginError("活动身份已有另一份凭证，本次扫码不会覆盖它")
            clean = {
                key: metadata[key]
                for key in ("verified", "team_id", "team_name", "role", "nickname", "avatar", "refresh_token", "pending_identity")
                if key in metadata
            }
            record = session["record"]
            self.credentials.save(
                target, headers, consent_at=session["consent_at"],
                initiator_qq=record["initiator_qq"],
                origin_platform_id=record["origin_platform_id"],
                origin_group_id=record["origin_group_id"],
                replace_related=False, **clean,
            )
            session["status"] = "saved"
            session["message"] = "原账号凭证已更新并加密保存"
            session["qr"] = ""
            headers.clear()
            metadata.clear()
            try:
                if target != session["owner"]:
                    self.store.migrate_owner_state(session["owner"], target)
                await self.refresh(target, session["platform"], initiator=record["initiator_qq"])
            except Exception as error:
                session["message"] = "凭证已保存，但关联状态刷新未完成，请刷新列表核实"
                logger.warning("[超核签到] panel_login_refresh_failed error=%s", type(error).__name__)
        except asyncio.CancelledError:
            raise
        except (PanelLoginError, ActivityNotConfigured, CredentialError) as error:
            if session["generation"] == generation and session["status"] in self.ACTIVE:
                session["status"] = "expired" if isinstance(error, CredentialError) and error.reason == "expired" else "failed"
                session["message"] = (
                    "二维码已过期，请刷新二维码"
                    if session["status"] == "expired" else str(error)
                )
        except Exception as error:
            if session["generation"] == generation and session["status"] in self.ACTIVE:
                session["status"] = "failed"
                session["message"] = "登录失败，请稍后重试"
            logger.warning("[超核签到] panel_login_failed error=%s", type(error).__name__)
        finally:
            headers.clear()
            metadata.clear()
            if session["generation"] == generation:
                session["qr"] = ""

    @staticmethod
    def _original_owner(session, headers, metadata):
        identity = session["identity"]
        owner = session["owner"]
        if headers.get("T-ACCOUNT-TYPE") != identity["T-ACCOUNT-TYPE"]:
            raise PanelLoginError("扫码账号与原账号不一致，凭证未保存")
        scanned = metadata.get("owner_qq") or owner
        if identity["T-ACCOUNT-TYPE"] == "qc":
            if scanned != owner:
                raise PanelLoginError("请使用原 QQ 账号扫码，凭证未保存")
            return owner
        if any(headers.get(key) != identity[key] for key in ("T-APPID", "T-OPENID")):
            raise PanelLoginError("请使用原微信账号扫码，凭证未保存")
        if metadata.get("pending_identity"):
            return owner
        if scanned != owner and not session["record"].get("pending_identity"):
            raise PanelLoginError("微信活动身份与原账号不一致，凭证未保存")
        return scanned

    async def _stop(self, session):
        session["generation"] += 1
        task = session["task"]
        if task is not None and not task.done():
            if not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        session["qr"] = ""

    async def cancel(self, username: str, session_id: str) -> dict:
        session = self.get(username, session_id)
        if session["status"] != "saved":
            session["status"] = "cancelled"
            session["message"] = "登录已取消；已清除的旧凭证不会恢复" if session["cleared"] else "登录已取消，旧凭证未清除"
        await self._stop(session)
        return self.public(session)

    async def restart(self, username: str, session_id: str) -> dict:
        session = self.get(username, session_id)
        if not session["cleared"] or session["status"] not in {"waiting", "failed", "expired"}:
            raise PanelLoginError("当前不能刷新二维码，请重新发起登录")
        # 先占用账号，再等待旧任务停止，避免刷新与取消／新会话交错。
        session["status"] = "starting"
        await self._stop(session)
        if session["status"] != "starting" or self.closed:
            raise PanelLoginError("登录已取消")
        try:
            self._check(session)
        except (PanelLoginError, ActivityNotConfigured, CredentialError) as error:
            session["status"] = "failed"
            session["message"] = str(error)
            raise
        self._launch(session)
        return self.public(session)

    async def cancel_owner(self, owner: str):
        for session in list(self.sessions.values()):
            if owner in {session["owner"], session["record"]["initiator_qq"]}:
                await self.cancel(session["username"], session["id"])

    async def close(self):
        self.closed = True
        for session in list(self.sessions.values()):
            await self._stop(session)
            session["timer"].cancel()
        self.sessions.clear()
