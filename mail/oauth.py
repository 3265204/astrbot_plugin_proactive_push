"""One-use authorization bound to the initiating administrator or device."""

import asyncio
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

from starlette.responses import PlainTextResponse

from . import providers
from .imap_client import verify_login

CALLBACK = "/v1/mail/oauth/"
_APP = "mail_client_"
_GRANT = "mail_grant_"
CALENDAR_GRANT = "calendar_grant_google"
_TTL = 300


class MailError(ValueError):
    """Static messages safe to return to a Dashboard user."""


@dataclass(repr=False)
class _Flow:
    # Dashboard usernames cannot collide with an authenticated device and its grant.
    owner: str | tuple[str, str]
    provider: str
    client_id: str
    uri: str
    deadline: float
    state: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    nonce: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    status: str = "waiting"
    grant: dict | None = None
    reason: str = ""


def _endpoint(provider, email):
    spec = providers.mail_settings(provider, email)
    return {
        "email": email,
        "imap_server": spec["imap_server"],
        "imap_port": 993,
        "use_ssl": True,
        "smtp_server": spec["smtp_server"],
        "smtp_port": spec["smtp_port"],
        "smtp_use_ssl": spec["smtp_use_ssl"],
    }


def _login(provider, email, token):
    # Never forward a bearer token to a hostname supplied by an editable form.
    return {
        **_endpoint(provider, email),
        "oauth_provider": provider,
        "_sasl": providers.PROVIDERS[provider]["sasl"],
        "_access_token": token,
    }


class AuthorizationFlows:
    """Each service has an independent set of state, confirmation tickets and tokens."""

    _oauth_client = None
    _messages: ClassVar[dict[str, str]] = {}

    def __init__(self, star):
        self.star = star
        self.pending = {}
        self._tokens = {}
        self._lock = asyncio.Lock()

    def reset(self):
        self.pending.clear()
        self._tokens.clear()

    def _expire(self):
        for ticket, flow in list(self.pending.items()):
            if flow.deadline <= time.monotonic():
                del self.pending[ticket]

    async def _app(self, provider):
        if provider in providers.CALENDAR_SCOPES:
            provider = "google"
        return await self.star.get_kv_data(_APP + provider, {}) or {}

    def _begin(self, user, provider, client_id, uri):
        self._expire()
        if len(self.pending) >= 16:
            raise MailError("待处理的授权过多，请稍后再试。")
        flow = _Flow(user, provider, client_id, uri, time.monotonic() + _TTL)
        url = providers.authorization_url(
            provider, client_id, flow.uri, flow.state, flow.verifier, flow.nonce
        )
        ticket = secrets.token_urlsafe(32)
        self.pending[ticket] = flow
        asyncio.get_running_loop().call_later(_TTL, self.pending.pop, ticket, None)
        return {"ticket": ticket, "url": url, "expires": int(time.time()) + _TTL}

    def status(self, user, ticket):
        self._expire()
        flow = self.pending.get(ticket) if isinstance(ticket, str) else None
        if not flow or flow.owner != user:
            return {"status": "expired"}
        if flow.status == "ready":
            result = {"status": "ready", "email": flow.grant["email"]}
            if flow.provider == providers.CALENDAR_MANAGE:
                result["manage"] = True
            return result
        if flow.status == "failed" and flow.reason in self._messages:
            return {
                "status": "failed",
                "reason": flow.reason,
                "message": self._messages[flow.reason],
            }
        return {"status": flow.status}

    async def callback(self, scope, receive, send):
        """Public receiver route. State and the manager's approval are separate capabilities."""
        headers = {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff",
        }

        async def reply(text, status):
            await PlainTextResponse(text, status_code=status, headers=headers)(scope, receive, send)

        self._expire()
        try:
            args = parse_qs(
                scope["query_string"].decode("ascii"), keep_blank_values=True, max_num_fields=32
            )
            [state] = args["state"]
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}", state):
                raise ValueError
        except (KeyError, ValueError):
            return await reply("授权链接无效。", 400)
        flow = next(
            (
                f
                for f in self.pending.values()
                if f.state == state and scope["path"] == urlsplit(f.uri).path
            ),
            None,
        )
        if not flow:
            return await reply("授权链接无效或已过期。", 400)
        # Consume synchronously before exchanging the code, even if the provider denied access.
        flow.state = ""
        try:
            codes = args.get("code", [])
            code = codes[0] if len(codes) == 1 else ""
            if not code or "error" in args or len(code) > 8192:
                if flow.provider in providers.CALENDAR_SCOPES:
                    if args.get("error") == ["access_denied"]:
                        raise providers.CalendarAuthError("access_denied")
                    raise providers.CalendarAuthError("callback")
                raise ValueError
            app = await self._app(flow.provider)
            if app.get("client_id") != flow.client_id:
                if flow.provider in providers.CALENDAR_SCOPES:
                    raise providers.CalendarAuthError("app_changed")
                raise ValueError
            grant = await providers.exchange(
                flow.provider,
                app["client_id"],
                app["client_secret"],
                flow.uri,
                code,
                flow.verifier,
                flow.nonce,
                client_for=self._oauth_client,
            )
            email = grant["email"]
            if (
                not grant.get("refresh_token")
                or not re.fullmatch(r"[^@\s\x00-\x1f]+@[^@\s\x00-\x1f]+", email)
                or not email.isprintable()
                or len(email) > 320
            ):
                raise ValueError
            await self._verify(flow.provider, email, grant["access_token"])
        except Exception as exc:  # noqa: BLE001 - only return our own allowlisted messages
            if isinstance(exc, providers.CalendarAuthError) and exc.reason in self._messages:
                flow.reason = exc.reason
            elif flow.provider in providers.CALENDAR_SCOPES:
                flow.reason = "unknown"
            flow.status = "failed"
            return await reply(self._messages.get(flow.reason, self._failure), 400)
        if flow.deadline <= time.monotonic() or not any(f is flow for f in self.pending.values()):
            return await reply("授权已过期。", 400)
        flow.grant = grant
        flow.status = "ready"
        destination = "原设备" if isinstance(flow.owner, tuple) else "主动推送中心"
        return await reply(f"{self._label}验证成功。请回到{destination}确认添加。", 200)

    def _remember(self, key, grant):
        self._tokens[key] = (
            time.monotonic() + int(grant["expires_in"]) - 90,
            grant["access_token"],
        )


class MailOAuth(AuthorizationFlows):
    _label = "邮箱"
    _failure = "邮箱授权未完成，请返回管理中心检查应用权限和邮箱设置。"

    def __init__(self, star, config):
        super().__init__(star)
        self.config = config

    def expire_device_flows(self, device, *, keep_epoch=None):
        """Expire outstanding callback links as well as device confirmation tickets."""
        for ticket, flow in list(self.pending.items()):
            owner = flow.owner
            if isinstance(owner, tuple) and owner[0] == device and owner[1] != keep_epoch:
                del self.pending[ticket]

    async def apps(self, origin):
        result = []
        for name, spec in providers.PROVIDERS.items():
            app = await self._app(name)
            result.append(
                {
                    "id": name,
                    "label": spec["label"],
                    "client_id": app.get("client_id", ""),
                    "configured": bool(app),
                    "redirect_uri": origin + CALLBACK + name if origin else "",
                }
            )
        return {"providers": result}

    async def app_save(self, provider, client_id, client_secret):
        if not all(
            isinstance(v, str) and len(v) <= 2048 and re.fullmatch(r"[!-~]*", v)
            for v in (client_id, client_secret)
        ):
            raise MailError("请检查应用 ID 和密钥。")
        async with self._lock:
            old = await self._app(provider)
            same = client_id == old.get("client_id")
            if not same and any(
                a.get("oauth_provider") == provider for a in self.config.get("mail_accounts", [])
            ):
                raise MailError("请先移除使用此应用的邮箱。")
            if (
                provider == "google"
                and not same
                and await self.star.get_kv_data(CALENDAR_GRANT, {})
            ):
                raise MailError("请先断开使用此应用的 Google 日历。")
            app = {}
            if client_id or client_secret:
                if not client_id or (not same and not client_secret):
                    raise MailError("请填写应用 ID 和密钥。")
                app = {
                    "client_id": client_id,
                    "client_secret": client_secret or old["client_secret"],
                }
            await self.star.put_kv_data(_APP + provider, app)
            for ticket, flow in list(self.pending.items()):
                if flow.provider == provider:
                    del self.pending[ticket]
        return {"ok": True}

    async def start(self, user, provider, origin):
        if not isinstance(provider, str) or provider not in providers.PROVIDERS:
            raise MailError("不支持此邮箱服务。")
        if not origin:
            raise MailError("请先启用带 HTTPS 地址的内置接收器。")
        app = await self._app(provider)
        if not app:
            raise MailError("请先配置邮箱授权应用。")
        if isinstance(user, tuple):
            # One pending authorization per device. A new login replaces its old link.
            self.expire_device_flows(user[0])
        return self._begin(user, provider, app["client_id"], origin + CALLBACK + provider)

    async def _verify(self, provider, email, token):
        await asyncio.wait_for(asyncio.to_thread(verify_login, _login(provider, email, token)), 25)

    async def confirm(self, user, ticket, save, *, append_only=False):
        if self.status(user, ticket)["status"] != "ready":
            raise MailError("请重新授权邮箱。")
        flow = self.pending.pop(ticket)
        grant = flow.grant
        email = grant["email"]
        rows = list(self.config.get("mail_accounts", []))
        matches = [
            i for i, row in enumerate(rows) if row.get("email", "").casefold() == email.casefold()
        ]
        if matches and append_only:
            raise MailError("此邮箱已添加。")
        if matches and (
            len(matches) != 1 or rows[matches[0]].get("oauth_provider") != flow.provider
        ):
            raise MailError("此邮箱已有其他登录方式，请先核对原账户。")
        key = secrets.token_hex(16)
        row = {
            "__template_key": "imap_account",
            **_endpoint(flow.provider, email),
            "name": "",
            "password": "",
            "smtp_password": "",
            "oauth_provider": flow.provider,
            "oauth_id": key,
        }
        if matches:
            i = matches[0]
            rows[i] = {**rows[i], **row, "name": rows[i].get("name", "")}
        else:
            rows.append(row)
        await self.star.put_kv_data(
            _GRANT + key,
            {
                "provider": flow.provider,
                "email": email,
                "refresh_token": grant["refresh_token"],
                "redirect_uri": flow.uri,
            },
        )
        try:
            await save("mail", {"mail_accounts": rows})
        except BaseException:
            if not any(r.get("oauth_id") == key for r in self.config.get("mail_accounts", [])):
                await self.star.put_kv_data(_GRANT + key, {})
            raise
        self._remember(key, grant)
        return {"ok": True}

    async def forget_removed(self, previous):
        active = {row.get("oauth_id") for row in self.config.get("mail_accounts", [])}
        removed = {row.get("oauth_id") for row in previous} - active - {None, ""}
        if removed:
            async with self._lock:
                for key in removed:
                    self._tokens.pop(key, None)
                    await self.star.put_kv_data(_GRANT + key, {})

    async def authorize(self, account):
        """Issue a temporary transport-only account. Serialize refresh token rotation."""
        provider, key = account.get("oauth_provider"), account.get("oauth_id")
        if provider not in providers.PROVIDERS or not re.fullmatch(r"[a-f0-9]{32}", key or ""):
            raise MailError("请重新授权邮箱。")
        async with self._lock:
            stored = await self.star.get_kv_data(_GRANT + key, {}) or {}
            if stored.get("provider") != provider or stored.get("email") != account.get("email"):
                raise MailError("邮箱授权已失效，请重新授权。")
            until, token = self._tokens.get(key, (0, None))
            if until <= time.monotonic():
                app = await self._app(provider)
                try:
                    grant = await providers.refresh(
                        provider,
                        app["client_id"],
                        app["client_secret"],
                        stored["refresh_token"],
                        redirect_uri=stored["redirect_uri"],
                    )
                    if (
                        grant.get("refresh_token")
                        and grant["refresh_token"] != stored["refresh_token"]
                    ):
                        await self.star.put_kv_data(
                            _GRANT + key, {**stored, "refresh_token": grant["refresh_token"]}
                        )
                    self._remember(key, grant)
                    token = grant["access_token"]
                except Exception:  # noqa: BLE001
                    raise MailError("邮箱授权刷新失败，请检查应用或重新授权。") from None
            return _login(provider, stored["email"], token)
