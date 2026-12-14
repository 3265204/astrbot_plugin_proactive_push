"""Local administration for the Dashboard page. Never send management requests to sync_url."""

import asyncio
import hashlib
import hmac
import json
import re
import secrets
from pathlib import Path

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request

from ..mail.oauth import MailError, MailOAuth
from ..mail.providers import PROVIDERS
from . import settings
from .calendar import CalendarService
from .calendar_route import DashboardCalendarRoute
from .choices import choices
from .device_mail import DeviceMail
from .proactive import Proactive
from .runtime import ReceiverRuntime
from .schedules import Schedules
from .suggestions import available_sources

NO_STORE = {"Cache-Control": "no-store"}
_ORIGIN = re.compile(r"https://(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]{1,5})?/?")
_CHAT = ("sync_alerts", "sync_notices", "sync_filters", "sync_context", "sync_browser")
_CALENDAR_CHAT = ("sync_calendar_query", "sync_calendar_write")
_SETTINGS = ("settings_get", "settings_save")
_OAUTH = {
    "mail_apps": set(),
    "mail_app_save": {"provider", "client_id", "client_secret"},
    "mail_start": {"provider"},
    "mail_status": {"ticket"},
    "mail_confirm": {"ticket"},
}
_IDENTITY = {"sync_owner_umo", "sync_owner_id", "sync_url", "sync_token"}
_SETUP_KEY = "proactive_setup_complete"
_PROACTIVE_DEFAULTS = {
    name: settings._SCHEMA[name]["default"] for name in settings._GROUPS["proactive"].split()
}
_MISSING = object()


class CenterError(ValueError):
    """An intentionally public error without payloads, URLs or credentials."""


async def _finish_write(operation):
    # A cancelled HTTP request cannot stop a disk writer. Keep the caller's
    # locks until the live permissions agree with the persisted configuration.
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


def _qr(link):
    import segno

    return segno.make_qr(link, error="m").png_data_uri(scale=8, border=4, light="#fff")


def _data_dir():
    from astrbot.api.star import StarTools

    return StarTools.get_data_dir("astrbot_plugin_webhook_receiver") / "receiver"


def _agent_prompt(manager):
    from .mcp import instructions

    state = manager.snapshot()
    grant = state["mcp"]
    if not grant["enabled"]:
        raise CenterError("请先生成连接配置。")
    available = set(state["context_sources"])
    if not state["browser_enabled"]:
        available.discard("browser")
    policy = instructions(
        {"sources": available.intersection(grant["sources"]), "write": grant["write"]},
        incremental=True,
    )
    if not policy:
        raise CenterError("请先在数据来源中授权读取，或开启保存手动记录。")
    try:
        template = (Path(__file__).resolve().parents[1] / "docs" / "AGENT_SETUP.md").read_text(
            encoding="utf-8"
        )
    except (OSError, UnicodeError) as exc:
        raise CenterError("接入模板不可用，请检查插件安装包。") from exc
    if not _ORIGIN.fullmatch(state["url"]):
        raise CenterError("请检查接收器的 HTTPS 地址。")
    endpoint = state["url"].rstrip("/") + "/mcp"
    return (
        template.replace("https://sync.example.invalid/mcp", endpoint)
        + "\n## 同步规则\n\n"
        + policy
    )


def dashboard_user():
    name = (request.username or "").strip()
    return name if name and not name.lower().startswith("api_key:") else ""


class ManagementCenter:
    def __init__(self, sync, config, *, folder: Path | None = None, mail=None):
        self.members = None
        self.member_id = "default"
        self.sync = sync
        self.config = config
        self.mail = mail
        self.oauth = MailOAuth(sync.star, config)
        self.calendar = CalendarService(sync.star)
        self._calendar_route = DashboardCalendarRoute(self.calendar)
        self.schedules = Schedules(sync)
        self.proactive = Proactive(sync, self.calendar, self.schedules)
        sync.proactive = self.proactive
        self._device_mail = DeviceMail(self)
        if self.mail:
            self.mail.oauth = self.oauth
            self.mail.proactive = self.proactive
        self.folder = folder
        self.external = any(config.get(k, "").strip() for k in ("sync_url", "sync_token"))
        self.runtime = None
        self._key = secrets.token_bytes(32)
        self._lock = asyncio.Lock()
        self._closed = False
        self._error = ""
        self._setup_complete = False

    def _nonce(self, user):
        return hmac.new(self._key, user.encode(), hashlib.sha256).hexdigest()

    async def _start(self, url=None):
        try:
            if self.runtime is None:
                self.runtime = await asyncio.to_thread(
                    ReceiverRuntime,
                    self.folder,
                    self.config.get("sync_listen_host", "127.0.0.1"),
                    self.config.get("sync_listen_port", 8787),
                )
                if self.members:
                    self.runtime.gateway = self.members.gateway
                    self.runtime.shared = self.member_id != "default"
                self.runtime.mail_callback = self.oauth.callback
                self.runtime.calendar_callback = self.calendar.callback
                self.runtime.manager.mail_handler = self.device_mail
            if url is None:
                await self.runtime.start()
            else:
                await self.runtime.setup(url)
            self._error = ""
        except OSError as exc:
            self._error = "接收器启动失败，请检查监听地址、端口和数据目录权限。"
            raise CenterError(self._error) from exc
        except ImportError as exc:
            self._error = "内置接收器组件不完整，请用完整安装包重装并检查依赖。"
            raise CenterError(self._error) from exc
        except ValueError as exc:
            if url is None:
                self._error = "请检查接收器配置和监听端口。"
                raise CenterError(self._error) from exc
            raise CenterError("请检查 HTTPS 地址，已设置的接收器不能直接覆盖。") from exc

    async def _init_chat(self, approved_owner=None):
        self.sync.owner = self.config.get("sync_owner_id", "").strip()
        self.sync.umo = self.config.get("sync_owner_umo", "").strip()
        embedded = None
        if self.runtime and self.runtime.listening:
            embedded = self.runtime.manager
        self.proactive.suggestions.manager = embedded
        await self.sync.initialize(embedded=embedded, approved_owner=approved_owner)

    async def _configure_receiver(self):
        self.oauth.reset()
        self.calendar.reset()
        if self.runtime:
            await self.runtime.stop()
            self.runtime = None
        self._error = ""
        self.external = any(self.config.get(k, "").strip() for k in ("sync_url", "sync_token"))
        if self.external:
            return
        self.folder = self.folder or _data_dir()
        if self.member_id != "default" and not self.members.primary._origin():
            if self.members.primary.external or self.members.primary._error:
                self._error = "请先在默认成员启用内置接收器。"
            return
        # Installing a mail or webhook plugin must not bind a socket.
        if (self.folder / "secrets.json").is_file():
            await self._start()

    async def start(self):
        async with self._lock:
            try:
                await self._configure_receiver()
            except CenterError:
                logger.warning(self._error)
            except Exception as exc:  # noqa: BLE001 - keep mail and webhook available
                self._error = "接收器启动失败，请检查数据目录和依赖。"
                logger.warning("内置接收器无法启动 (%s)", type(exc).__name__)
            await self._init_chat()
            self.proactive.start()
            if self.mail:
                await self.mail.initialize()

    async def stop(self):
        async with self._lock:
            self._closed = True
            if self.member_id == "default":
                self._calendar_route.detach()
            self.oauth.reset()
            self.calendar.reset()
            await self.proactive.stop()
            try:
                if self.mail:
                    await self.mail.terminate()
            finally:
                try:
                    await self.sync.terminate()
                finally:
                    if self.runtime:
                        await self.runtime.stop()

    async def bind_chat(self, event):
        async with self._lock:
            if not self._closed:
                result = await self.sync.bind(event)
                self.proactive.start()
                return result

    async def bind_mail(self, event):
        # Serialize /mail_bind's config write with page changes, not message delivery.
        async with self._lock:
            if not self._closed and self.mail:
                try:
                    return await self.mail.mail_bind(event, self._save)
                except CenterError:
                    return event.plain_result("未能保存邮箱通知目标，请检查配置后重试。")

    async def device_mail(self, device_id: str, data: dict, *, epoch: str | None = None) -> dict:
        """Authenticated device requests use an append-only subset of mail settings."""
        return await self._device_mail.handle(device_id, data, epoch)

    async def _needs_setup(self):
        # AstrBot may populate the entire schema on install. A non-default choice
        # also identifies older installations, even with reminders now off.
        if self._setup_complete or any(
            self.config.get(name, default) != default
            for name, default in _PROACTIVE_DEFAULTS.items()
        ):
            return False
        try:
            self._setup_complete = await self.sync.star.get_kv_data(_SETUP_KEY, False) is True
        except Exception:  # noqa: BLE001 - skip the prompt until the store is available
            return False
        return not self._setup_complete

    async def _finish_setup(self):
        self._setup_complete = True
        try:
            await self.sync.star.put_kv_data(_SETUP_KEY, True)
        except Exception:  # noqa: BLE001 - the user's settings have already been saved
            logger.warning("主动提醒引导状态暂时无法保存，重启后可能再次显示。")

    async def _status(self, user):
        active = self.runtime and self.runtime.listening
        state = {"configured": False}
        if self.runtime:
            state = await asyncio.to_thread(self.runtime.manager.snapshot)
        if self.external:
            mode = "external"
        elif state["configured"] or self._error:
            mode = "embedded"
        else:
            mode = "unconfigured"
        try:
            connected = bool(await self.calendar.connected_email())
            manage = connected and await self.calendar.can_manage()
        except Exception:  # noqa: BLE001 - a KV outage must not take down the dashboard
            connected = manage = False
        proactive = self.proactive.status(connected, available_sources(state) if active else ())
        proactive["calendar_manage"] = manage
        proactive["needs_setup"] = await self._needs_setup()
        if self.proactive.discovery.memory.enabled:
            proactive["interest_summary"] = await self.proactive.discovery.memory.view()
        listener = self.members.primary.config if self.members else self.config
        return {
            **state,
            "mode": mode,
            "listening": bool(active),
            "port": listener.get("sync_listen_port", 8787),
            "unix_socket": listener.get("sync_listen_host", "").startswith("unix:"),
            "nonce": self._nonce(user),
            "problem": self._error,
            "chat": {
                "bound": self.sync.bound,
                "identified": bool(self.sync.owner and self.sync.umo),
                "sync_skip_confirmation": self.config.get("sync_skip_confirmation") is True,
                **{k: self.config.get(k) is True for k in (*_CHAT, *_CALENDAR_CHAT)},
            },
            "mail_count": len(self.config.get("mail_accounts") or []),
            "proactive": proactive,
        }

    async def _persist(self, updates):
        # AstrBot merges *before* writing its isolated snapshot. On I/O failure
        # restore only our keys, including keys absent in older configurations.
        before = {k: self.config.get(k, _MISSING) for k in updates}
        for key, value in updates.items():
            if value is _MISSING:
                self.config.pop(key, None)
        try:
            return await self.config.save_config_async(
                {k: v for k, v in updates.items() if v is not _MISSING}
            )
        except Exception as exc:
            for key, value in before.items():
                if self.config.get(key, _MISSING) != updates[key]:
                    continue
                if value is _MISSING:
                    self.config.pop(key, None)
                else:
                    self.config[key] = value
            raise CenterError("无法保存设置，请检查配置文件权限。") from exc

    async def _restore_settings(self, previous, receiver):
        try:
            restored = await self._persist(previous)
            if receiver:
                await self._configure_receiver()
        except Exception as exc:
            raise CenterError("无法恢复原设置，请刷新并检查接收器状态。") from exc
        if not restored:
            raise CenterError("设置已变更，请刷新后重试。")

    async def _apply_settings(self, group, updates, approved_owner=None):
        if (self.sync.owner or self.sync.umo) and any(
            self.config.get(k, "") != updates[k] for k in _IDENTITY.intersection(updates)
        ):
            # Don't carry a previous owner's context grants across a rebind.
            if any(
                self.config.get("proactive_" + name)
                for name in (
                    "predict",
                    "predict_sources",
                    "chat_history",
                    "discover",
                    "discover_chat",
                    "topics",
                )
            ):
                updates = {
                    **updates,
                    "proactive_chat_history": False,
                    "proactive_predict": False,
                    "proactive_predict_sources": [],
                    "proactive_habits": False,
                    "proactive_followup": False,
                    "proactive_discover": False,
                    "proactive_discover_chat": False,
                    "proactive_topics": [],
                }
                if not any(
                    self.config.get("proactive_" + k) for k in ("mail", "device", "calendar")
                ):
                    updates["proactive_enabled"] = False
            if self.config.get("proactive_calendar_model"):
                updates = {**updates, "proactive_calendar_model": False}
            if any(self.config.get(k) or updates.get(k) for k in _CALENDAR_CHAT):
                updates = {**updates, **dict.fromkeys(_CALENDAR_CHAT, False)}
            if self.config.get("sync_skip_confirmation") or updates.get("sync_skip_confirmation"):
                updates = {**updates, "sync_skip_confirmation": False}
        previous = {k: self.config.get(k, _MISSING) for k in updates}
        changed = {k for k, value in updates.items() if value != previous[k]}
        identity = bool(changed & _IDENTITY)
        receiver = group == "receiver" and bool(changed)
        standalone_chat = (
            bool(
                changed & {"mail_context", "sync_tasks", "proactive_enabled", "sync_calendar_query"}
            )
            and self.sync.client is None
        )
        chat = (
            identity
            or receiver
            or "sync_alerts" in changed
            or standalone_chat
            or approved_owner is not None
        )
        refresh = (
            chat
            or "sync_tasks" in changed
            or group == "proactive"
            or bool(changed & {"mail_accounts", "notify_umo"})
        ) and (
            self.config.get("sync_tasks")
            or self.config.get("proactive_enabled")
            or updates.get("sync_tasks")
            or updates.get("proactive_enabled")
        )
        poll = self.mail and bool(changed & {"mail_accounts", "check_interval", "notify_umo"})
        if refresh:
            await self.proactive.stop()
        if chat:
            async with self.sync._lock:
                await self.sync.terminate()
        if poll:
            await self.mail.pause_polling()
        initialized = False
        try:
            if group == "chat" and not chat:
                # The SDK updates the in-memory permission before it commits.
                # Keep chat writes out until persistence or rollback completes.
                async with self.sync._lock:
                    self.sync._draft = None
                    committed = await self._persist(updates)
            else:
                committed = not updates or await self._persist(updates)
            if not committed:
                # Another SDK writer superseded this snapshot. Reconcile its
                # current values without overwriting them or its binding.
                changed = {k for k, v in previous.items() if self.config.get(k, _MISSING) != v}
            try:
                if receiver and changed:
                    await self._configure_receiver()
                if approved_owner is not None and committed:
                    # Write the new binding only after the SDK commits the selected
                    # identity. Replacing the old grant is one KV write, even on rebind.
                    await self._init_chat(approved_owner)
                    initialized = True
                elif identity and committed:
                    # Switching back must not revive a previously verified identity.
                    await self.sync.star.put_kv_data("sync_binding", "")
            except Exception as exc:
                if not committed:
                    raise CenterError("设置已变更，请刷新后检查接收器状态。") from exc
                if approved_owner is not None:
                    await self.sync.terminate()
                if previous:
                    await self._restore_settings(previous, receiver)
                raise CenterError("新设置无法生效，已恢复原设置。") from exc
            if self.mail and (group == "mail" or "notify_umo" in changed):
                self.mail.settings_changed(changed)
                if "mail_accounts" in changed:
                    old = previous["mail_accounts"]
                    await self.oauth.forget_removed(old if isinstance(old, list) else [])
            if not committed:
                raise CenterError("配置已变更，请刷新后重试。")
        finally:
            if poll:
                await self.mail.initialize()
            if chat and not initialized:
                await self._init_chat()
            if refresh:
                try:
                    await self.proactive.reconfigure()
                finally:
                    self.proactive.start()
        # A successful identity change can reset the last pre-upgrade choice.
        if changed.intersection(_PROACTIVE_DEFAULTS):
            await self._finish_setup()

    async def _save(self, group, updates, *, approved_owner=None):
        if self.members:
            self.members.validate(self, group, updates)
        if not updates and approved_owner is None:
            if group == "proactive":
                await self._finish_setup()
            return
        await _finish_write(self._apply_settings(group, updates, approved_owner))

    async def _mail_auth(self, user, op, data):
        fields = _OAUTH[op]
        if set(data) != {"op", *fields}:
            raise CenterError("请检查授权请求。")
        provider = data.get("provider")
        if "provider" in fields and (not isinstance(provider, str) or provider not in PROVIDERS):
            raise CenterError("请选择邮箱服务。")
        if op == "mail_app_save":
            result = await self.oauth.app_save(provider, data["client_id"], data["client_secret"])
            if provider == "google":
                self.calendar.reset()
            return result
        if op == "mail_confirm":
            return await self.oauth.confirm(user, data["ticket"], self._save)
        if op == "mail_status":
            return self.oauth.status(user, data["ticket"])
        origin = self._origin()
        if op == "mail_apps":
            return await self.oauth.apps(origin)
        result = await self.oauth.start(user, provider, origin)
        return {**result, "qr": await asyncio.to_thread(_qr, result["url"])}

    def _origin(self):
        if self.runtime and self.runtime.listening:
            url = self.runtime.manager.credentials()[0]
            if _ORIGIN.fullmatch(url):
                return url.rstrip("/")
        return ""

    async def _reminders(self, user, op, fields):
        changing = op in ("calendar_confirm", "calendar_remove", "tasks_set")
        if changing:
            await self.proactive.stop()
        try:
            if op in ("tasks_get", "tasks_set"):
                allowed = self.config.get("sync_tasks") is True
                if not allowed or not self.sync.bound:
                    if op == "tasks_get" and not fields:
                        return {
                            "allowed": allowed,
                            "bound": self.sync.bound,
                            "available": False,
                            "tasks": [],
                        }
                    raise CenterError("请先允许接管定时提醒并绑定本人私聊。")
                result = await self.schedules.action(op, fields)
                if op == "tasks_get":
                    result.update(allowed=True, bound=True)
                return result
            # Revoke before replacing the grant so a failed config write cannot
            # send the new calendar to the old provider.
            revoke = op == "calendar_remove" and not fields
            scope_changed = False
            if op == "calendar_confirm" and set(fields) == {"ticket"}:
                flow = self.calendar.status(user, fields["ticket"])
                if flow.get("status") == "ready":
                    revoke = (
                        flow["email"].casefold()
                        != (await self.calendar.connected_email()).casefold()
                    )
                    scope_changed = bool(flow.get("manage")) != await self.calendar.can_manage()
            grants = {}
            if revoke and self.config.get("proactive_calendar_model"):
                grants["proactive_calendar_model"] = False
            if revoke or scope_changed:
                grants.update({k: False for k in _CALENDAR_CHAT if self.config.get(k)})
            if grants and not await self._persist(grants):
                raise CenterError("设置已变更，请刷新后重试。")
            origin = self._origin()
            if op in ("calendar_get", "calendar_start", "calendar_confirm"):
                # Called only after checking Dashboard identity and the page nonce.
                # Keep the registered HTTPS redirect, including when an existing
                # proxy delivers it to the Dashboard instead of the receiver.
                attached = self._calendar_route.attach(request)
                if not origin and attached:
                    browser = request.headers.get("origin", "")
                    if _ORIGIN.fullmatch(browser):
                        origin = browser.rstrip("/")
            result = await self.calendar.action(user, op, fields, origin)
            if op == "calendar_start":
                result["qr"] = await asyncio.to_thread(_qr, result["url"])
            return result
        finally:
            if changing:
                self.proactive.start()

    async def _change(self, data, user):
        op = data.get("op")
        if isinstance(op, str) and op in _OAUTH:
            return await self._mail_auth(user, op, data)
        if isinstance(op, str) and (op.startswith("calendar_") or op in ("tasks_get", "tasks_set")):
            return await self._reminders(user, op, {k: v for k, v in data.items() if k != "op"})
        if op == "interest_clear":
            memory = self.proactive.discovery.memory
            if set(data) != {"op"} or not memory.enabled:
                raise CenterError("请先开启兴趣分享和参考 AstrBot 当前私聊。")
            if not await _finish_write(memory.clear()):
                raise CenterError("当前私聊已变化，请刷新后重试。")
            return {"ok": True}
        if op in _SETTINGS:
            group = data.get("group")
            if group not in ("mail", "chat", "receiver", "webhook", "proactive"):
                raise CenterError("请选择有效的设置。")
            key = self._key
            if group in ("proactive", "chat"):
                address = await self.calendar.connected_email()
                scope = [address.casefold(), *(self.config.get(k, "") for k in sorted(_IDENTITY))]
                if group == "chat":
                    manage = bool(address) and await self.calendar.can_manage()
                    scope.extend([manage, self.calendar._epoch])
                key = hmac.digest(key, json.dumps(scope).encode(), "sha256")
            if op == "settings_get" and set(data) == {"op", "group"}:
                result = settings.snapshot(self.config, key, group)
                if group != "receiver":
                    result["choices"] = await choices(self.sync, self.config, group)
                return result
            fields = {"op", "group", "revision", "values"}
            bind = group == "chat" and data.get("bind_owner") is True
            if bind:
                fields.add("bind_owner")
            if op != "settings_save" or set(data) != fields:
                raise CenterError("请检查设置。")
            approved_owner = None
            if bind:
                values = data["values"]
                if not isinstance(values, dict):
                    raise CenterError("请检查私聊设置。")
                pair = (values.get("sync_owner_umo"), values.get("sync_owner_id"))
                if not (self.sync.bound and pair == (self.sync.umo, self.sync.owner)):
                    # Re-read the SDK mapping on save. Never use a display name,
                    # conversation ID alone, or a pair supplied by the browser as proof.
                    options = await choices(self.sync, self.config, "chat")
                    if not any(pair == (p["umo"], p["id"]) for p in options["owners"]):
                        raise CenterError("无法核对这条私聊的发送者，请刷新后重新选择本人私聊。")
                    approved_owner = pair
            updates = settings.prepare(self.config, key, group, data["revision"], data["values"])
            if group == "chat":
                if updates.get("sync_calendar_query") and not address:
                    raise CenterError("请先连接 Google 日历。")
                if updates.get("sync_calendar_write") and not manage:
                    raise CenterError("请先在 Google 日历中授权日程读写。")
            if group == "proactive":
                if updates.get("proactive_calendar_model") and not address:
                    raise CenterError("请先连接 Google 日历。")
                selected = updates.get(
                    "proactive_predict_sources", self.config.get("proactive_predict_sources", [])
                )
                if selected and (
                    "proactive_predict_sources" in updates
                    or updates.get("proactive_predict")
                    or updates.get("proactive_enabled")
                ):
                    allowed = []
                    if self.runtime and self.runtime.listening:
                        allowed = available_sources(
                            await asyncio.to_thread(self.runtime.manager.snapshot)
                        )
                    if set(selected).difference(allowed):
                        raise CenterError("请先在数据来源中授权检索所选记录。")
            await self._save(group, updates, approved_owner=approved_owner)
            return {"ok": True}
        if op == "chat":
            updates = {k: data.get(k) for k in _CHAT}
            if set(data) != {"op", *_CHAT} or not all(type(v) is bool for v in updates.values()):
                raise CenterError("请检查私聊权限。")
            await self._save("chat", updates)
            return {"ok": True}
        if self.external:
            raise CenterError("当前使用独立接收器，请在接收器上管理设备。")
        if op in ("setup", "retry"):
            if self.runtime and self.runtime.listening:
                raise CenterError("接收器已启动，请刷新页面。")
            approved_owner = None
            if op == "setup":
                # An admin provisioning the first local database for an already
                # verified chat is not switching between different receivers.
                if self.sync.bound and not (self.folder / "secrets.json").is_file():
                    approved_owner = (self.sync.umo, self.sync.owner)
                url = data.get("url")
                if (
                    set(data) != {"op", "url"}
                    or not isinstance(url, str)
                    or not _ORIGIN.fullmatch(url)
                    or len(url) > 320
                ):
                    raise CenterError("请输入完整的 HTTPS 地址，不含路径。")
                await self._start(url.rstrip("/"))
            else:
                await self._start()
            await self.proactive.stop()
            await self.sync.terminate()
            await self._init_chat(approved_owner)
            self.proactive.start()
            return {"ok": True}
        if not (self.runtime and self.runtime.listening):
            raise CenterError("请先启动接收器。")
        if op == "mcp_prompt" and set(data) == {"op"}:
            return {"prompt": await asyncio.to_thread(_agent_prompt, self.runtime.manager)}
        if op not in (
            "add",
            "receive",
            "remove",
            "unpair",
            "pair",
            "browser_key",
            "sources",
            "filters",
            "address",
            "mcp_create",
            "mcp_revoke",
        ):
            raise CenterError("不支持的操作。")
        reset = op == "address" or (
            self.proactive.suggestions.enabled
            and op in ("sources", "remove", "unpair", "receive", "browser_key")
        )
        if reset:
            await self.proactive.stop()
        try:
            if op == "unpair":
                # A confirmation in chat must not race the change of recipient.
                async with self.sync._lock:
                    return await _finish_write(self._managed_change(op, data))
            return await self._managed_change(op, data)
        finally:
            if reset:
                self.proactive.start()

    async def _managed_change(self, op, data):
        try:
            result = await asyncio.to_thread(self.runtime.manager.action, data)
        except ValueError as exc:
            # Only explicitly public validation errors may be shown in the page.
            if type(exc).__name__ == "ManagementError":
                raise CenterError(str(exc)) from exc
            raise CenterError("请检查输入的内容。") from exc
        if op == "sources" and self.config.get("proactive_predict_sources"):
            allowed = available_sources(await asyncio.to_thread(self.runtime.manager.snapshot))
            previous = self.config["proactive_predict_sources"]
            remaining = [name for name in previous if name in allowed]
            if remaining != previous:
                changes = {"proactive_predict_sources": remaining}
                if not remaining:
                    changes["proactive_habits"] = False
                    if not (
                        self.config.get("proactive_mail")
                        or self.config.get("proactive_device")
                        or self.config.get("proactive_chat_history")
                    ):
                        changes["proactive_predict"] = False
                        if not self.config.get("proactive_discover"):
                            changes["proactive_followup"] = False
                            if not self.config.get("proactive_calendar"):
                                changes["proactive_enabled"] = False
                if not await self._persist(changes):
                    raise CenterError("设置已变更，请刷新后检查下一步建议权限。")
        # A draft in private chat can only publish rules to the legacy default.
        if op == "unpair" or (
            op == "filters"
            and (
                "device" not in data
                or data["device"] == await asyncio.to_thread(self.runtime.manager.default_device)
            )
        ):
            self.sync._draft = None
        if op in ("receive", "remove", "unpair"):
            epoch = await asyncio.to_thread(self.runtime.manager.mail_epoch, data["device"])
            self.oauth.expire_device_flows(data["device"], keep_epoch=epoch)
        if op == "address":
            self.oauth.reset()
            self.calendar.reset()
            await self.sync.terminate()
            await self._init_chat()
        if op == "pair":
            result["qr"] = await asyncio.to_thread(_qr, result["link"])
        return {"ok": True, **result}

    async def handle(self, *, write=False):
        user = dashboard_user()
        if not user:
            return error_response("仅允许管理台登录用户访问。", status_code=403, headers=NO_STORE)
        try:
            center = self
            data = None
            if write:
                mime = (request.content_type or "").split(";")[0].strip().lower()
                size = len(await request.body())
                if mime != "application/json" or size > 256 * 1024:
                    raise CenterError("请提交有效的管理操作。")
                data = await request.json()
                if size > 16384 and (not isinstance(data, dict) or data.get("op") not in _SETTINGS):
                    raise CenterError("请提交有效的管理操作。")
                nonce = data.pop("nonce", None) if isinstance(data, dict) else None
                if self.members and isinstance(data, dict):
                    uid = data.pop("member_id", "default")
                    target = self.members.active.get(uid) if isinstance(uid, str) else None
                    center = target._center if target else None
                if (
                    center is None
                    or not isinstance(nonce, str)
                    or not hmac.compare_digest(nonce.encode(), center._nonce(user).encode())
                ):
                    return error_response(
                        "请刷新管理中心后重试。", status_code=403, headers=NO_STORE
                    )
            if self.members:
                result = await self.members.dispatch(center, data, user)
                return json_response(result, headers=NO_STORE)
            async with self._lock:
                if self._closed:
                    raise CenterError("插件已停止，请刷新。")
                result = await self._change(data, user) if write else await self._status(user)
            return json_response(result, headers=NO_STORE)
        except (CenterError, settings.SettingsError, MailError) as exc:
            return error_response(str(exc), status_code=400, headers=NO_STORE)
        except Exception as exc:  # noqa: BLE001 - never expose SDK or database errors to the page
            logger.warning("管理中心操作失败 (%s)", type(exc).__name__)
            return error_response(
                "管理中心暂不可用，请检查插件状态。", status_code=503, headers=NO_STORE
            )
