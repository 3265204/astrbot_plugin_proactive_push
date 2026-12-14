"""Append-only mailbox access for an authenticated, individually authorized device."""

import asyncio
import re

from ..mail.imap_client import verify_login
from ..mail.oauth import MailError
from ..mail.providers import PROVIDERS

# Do not let a device choose a server, TLS mode or port, even for future polling.
_PRESETS = {
    "qq.com": ("qq", "qq.com"),
    "foxmail.com": ("qq", "qq.com"),
    "vip.qq.com": ("qq", "qq.com"),
    "163.com": ("netease", "163.com"),
    "126.com": ("netease", "126.com"),
    "yeah.net": ("netease", "yeah.net"),
    "icloud.com": ("icloud", "mail.me.com"),
    "me.com": ("icloud", "mail.me.com"),
    "mac.com": ("icloud", "mail.me.com"),
}
_DENIED = "此设备没有邮箱配置权限。"
_INVALID = "请检查邮箱配置请求。"


class _Rejected(Exception):
    """Only fixed messages from this module may be returned to a device."""


def _provider(row):
    provider = row.get("oauth_provider")
    if provider in PROVIDERS:
        return provider
    preset = _PRESETS.get(row["email"].rpartition("@")[2].lower())
    if preset and row.get("imap_server", "").lower() == "imap." + preset[1]:
        return preset[0]
    return "imap"


def _account(data):
    if data.get("provider") == "imap":
        raise _Rejected("请在 Web 管理中心添加自定义 IMAP 邮箱。")
    if set(data) != {"op", "provider", "email", "password"}:
        raise _Rejected(_INVALID)
    email, password = data["email"], data["password"]
    if not isinstance(email, str) or not re.fullmatch(
        r"[a-zA-Z0-9._+-]{1,64}@[a-zA-Z0-9.-]{1,253}", email
    ):
        raise _Rejected("请检查邮箱地址。")
    if not isinstance(password, str) or not re.fullmatch(r"[!-~]{1,512}", password):
        raise _Rejected("请检查授权码或 App 专用密码。")
    preset = _PRESETS.get(email.rpartition("@")[2].lower())
    if not preset or preset[0] != data["provider"]:
        raise _Rejected("请检查邮箱地址和服务商是否匹配。")
    provider, host = preset
    return {
        "__template_key": "imap_account",
        "email": email,
        "name": "",
        "password": password,
        "imap_server": "imap." + host,
        "imap_port": 993,
        "use_ssl": True,
        "smtp_server": "smtp." + host,
        "smtp_port": 587 if provider == "icloud" else 465,
        "smtp_use_ssl": provider != "icloud",
        "smtp_password": "",
    }


def _permission(manager, device_id):
    if manager.mail_allowed(device_id):
        epoch = manager.mail_epoch(device_id)
        if isinstance(epoch, str) and epoch:
            return device_id, epoch
    raise _Rejected(_DENIED)


class DeviceMail:
    def __init__(self, center):
        self.center = center
        self._checking = {}

    async def _owner(self, device_id):
        center = self.center
        runtime = center.runtime
        if (
            center._closed
            or center.external
            or not center.mail
            or not runtime
            or not runtime.listening
        ):
            raise _Rejected(_DENIED)
        return await asyncio.to_thread(_permission, runtime.manager, device_id)

    def _accounts(self):
        return self.center.config.get("mail_accounts", [])

    def _require_new(self, email):
        if any(r.get("email", "").strip().casefold() == email.casefold() for r in self._accounts()):
            raise _Rejected("此邮箱已添加。")

    async def _append(self, owner, row):
        # Called under the center lock, even after a login or OAuth KV write.
        if await self._owner(owner[0]) != owner:
            raise _Rejected(_DENIED)
        self._require_new(row["email"])
        await self.center._save("mail", {"mail_accounts": [*self._accounts(), row]})
        return {"email": row["email"]}

    async def _oauth(self, owner, data):
        oauth = self.center.oauth
        op = data["op"]
        if op == "list" and set(data) == {"op"}:
            apps = await oauth.apps("")
            return {
                "accounts": [
                    {"email": row["email"], "provider": _provider(row)}
                    for row in self._accounts()
                    if row.get("email")
                ],
                "providers": [p["id"] for p in apps["providers"] if p["configured"]],
            }
        if op == "start" and set(data) == {"op", "provider"} and data["provider"] in PROVIDERS:
            origin, _ = await asyncio.to_thread(self.center.runtime.manager.credentials)
            result = await oauth.start(owner, data["provider"], origin.rstrip("/"))
            return {"url": result["url"], "ticket": result["ticket"]}
        if op not in ("status", "confirm") or set(data) != {"op", "ticket"}:
            raise _Rejected(_INVALID)
        ticket = data["ticket"]
        state = oauth.status(owner, ticket)
        if op == "status":
            if state["status"] == "ready":
                return {"status": "ready", "email": state["email"]}
            return {"status": "pending" if state["status"] == "waiting" else "failed"}
        if state["status"] != "ready":
            raise _Rejected("请重新授权邮箱。")

        async def save(group, updates):
            # Only the newly verified row crosses this boundary. Never write an older snapshot.
            await self._append(owner, updates["mail_accounts"][-1])

        await oauth.confirm(owner, ticket, save, append_only=True)
        return {"email": state["email"]}

    async def handle(self, device_id, data, epoch):
        try:
            async with self.center._lock:
                owner = await self._owner(device_id)
                if epoch is not None and epoch != owner[1]:
                    raise _Rejected(_DENIED)
                if not isinstance(data, dict) or not isinstance(data.get("op"), str):
                    raise _Rejected(_INVALID)
                if data["op"] != "add":
                    return await self._oauth(owner, data)
                row = _account(data)
                self._require_new(row["email"])
                address = row["email"].casefold()
                if device_id in self._checking or address in self._checking.values():
                    raise _Rejected("正在验证邮箱，请稍后再试。")
                self._checking[device_id] = address
                runtime = self.center.runtime
            try:
                # Keep the event loop and the Dashboard free to revoke access during IMAP I/O.
                try:
                    await asyncio.wait_for(asyncio.to_thread(verify_login, row), 25)
                except Exception:  # noqa: BLE001 - provider diagnostics may include credentials
                    raise _Rejected("邮箱验证失败，请检查 IMAP 服务和授权码。") from None
                async with self.center._lock:
                    if runtime is not self.center.runtime:
                        raise _Rejected(_DENIED)
                    return await self._append(owner, row)
            finally:
                self._checking.pop(device_id, None)
        except _Rejected as exc:
            return {"error": str(exc)}
        except MailError:
            return {"error": "邮箱授权失败，请检查授权应用后重试。"}
        except Exception:  # noqa: BLE001 - never expose SDK, database or provider errors
            return {"error": "邮箱配置未完成，请稍后重试。"}
