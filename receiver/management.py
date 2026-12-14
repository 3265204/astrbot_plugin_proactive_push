"""Process-local management of one receiver. No administrative HTTP routes."""

import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from ipaddress import ip_address
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal, get_args
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import AfterValidator, Field, TypeAdapter, ValidationError, field_validator
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from . import connectors, pairing
from .api import create_app
from .connectors import ManagementError
from .protocol import (
    ID,
    Capture,
    Channel,
    DeviceKeys,
    DeviceLabel,
    NotificationPolicy,
    Settings,
    Strict,
    canonical,
)
from .store import Conflict, Store


def _new_device_id():
    return "device_" + secrets.token_hex(4)


def _origin(url):
    """Accept only HTTPS origins that the pairing URI and native clients can parse."""
    try:
        if not isinstance(url, str) or len(url) > 320 or not url.isprintable():
            raise ValueError
        origin = "https://" + pairing.authority(url)
        parsed = urlsplit(origin)
        host = parsed.hostname
        if url not in (origin, origin + "/") or parsed.port == 0 or not host or len(host) > 253:
            raise ValueError
        # Avoid ambiguous abbreviated, octal or hexadecimal IPv4 spellings.
        labels = host.split(".")
        if ":" in host or re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", labels[-1]):
            ip_address(host)
        elif (len(labels) > 1 and not labels[-1][:1].isalpha()) or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels
        ):
            raise ValueError
        return origin
    except ValueError:
        raise ManagementError("请填写有效的 HTTPS 接收器地址，不带路径") from None


def save_config(path, cfg):
    # A crash must not truncate existing credentials. The temporary file is private.
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(canonical(cfg.model_dump()) + b"\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def add_device(cfg, device, receive):
    members = cfg.members()
    if device in members or device in cfg.retired or device == "browser":
        raise ManagementError("设备 ID 已使用或保留，请为新设备选择新 ID")
    if len(members) >= 16:
        raise ManagementError("一个范围最多支持 16 台设备")
    cfg.devices.append(
        DeviceKeys(
            device_id=device,
            up_key=secrets.token_urlsafe(32),
            down_key=secrets.token_urlsafe(32),
            receive=receive,
        )
    )


def remove_device(cfg, device):
    if device == cfg.device_id or any(cfg.collects(key, device) for key in get_args(Capture)):
        raise ManagementError("不能移除默认接收设备或正在采集的设备，请先转移采集来源")
    cfg.devices.remove(cfg.members()[device])
    cfg.retired.append(device)


def _unpair_primary(store, cfg, device):
    if device != cfg.device_id:
        raise ManagementError("只能解除当前首台设备的配对，请刷新后重试")
    with store.db() as db:
        if not store.registered(db, device):
            raise ManagementError("该设备尚未配对")

    unavailable = set(store.members).union(cfg.retired)
    for _ in range(16):
        replacement = _new_device_id()
        if replacement not in unavailable:
            break
    else:
        raise ManagementError("无法分配新的设备 ID，请重试")
    reserved = DeviceKeys(
        device_id=replacement,
        up_key=secrets.token_urlsafe(32),
        down_key=secrets.token_urlsafe(32),
        receive=[],
    )
    cfg.retired.append(device)
    cfg.collectors = {
        key: replacement if value == device else value for key, value in cfg.collectors.items()
    }
    # The reserved slot retains primary assignments only. A new device must
    # never inherit the old terminal's optional collection permissions.
    cfg.extra_collectors = {
        key: remaining
        for key, others in cfg.extra_collectors.items()
        if (remaining := [name for name in others if name != device])
    }
    return cfg.model_copy(update=reserved.model_dump())


def _retire_primary(db, scope, old, new):
    db.execute("DELETE FROM pairing_tickets WHERE scope=? AND device=?", (scope, old))
    # Browser pages belong to the scope. Keep their IDs and MCP cursor entries intact.
    db.execute("UPDATE browser_pages SET device=? WHERE scope=? AND device=?", (new, scope, old))
    # Include the old device's shared events, whose sender is in the reference.
    db.execute(
        """UPDATE deliveries SET status='expired' WHERE scope=? AND status='pending'
           AND (device=? OR sender=? OR (request_id GLOB 'share_*'
               AND json_extract(payload,'$.channel')!='browser'
               AND json_extract(payload,'$.origin')=?))""",
        (scope, old, old, old),
    )
    # Other subscribers' AstrBot broadcasts resolve against the primary mailbox.
    # Move only those parent records after expiring the original recipient's copy.
    db.execute(
        """UPDATE deliveries SET device=? WHERE scope=? AND device=? AND sender IS NULL
           AND kind='notice' AND request_id NOT GLOB 'share_*'""",
        (new, scope, old),
    )


def _expire_revoked_captures(db, previous, current):
    """Re-enabling a collector must not revive outstanding alerts or copies."""
    revoked = {
        (device, source)
        for device in previous.members.keys() & current.members.keys()
        for source in get_args(Capture)
        if previous.cfg.collects(source, device) and not current.cfg.collects(source, device)
    }
    if not revoked:
        return
    db.create_function("revoked", 2, lambda device, source: (device, source) in revoked)
    db.execute(
        """UPDATE deliveries SET status='expired'
           WHERE scope=? AND status='pending' AND request_id GLOB 'share_*'
             AND revoked(json_extract(payload,'$.origin'), json_extract(payload,'$.channel'))""",
        (current.scope,),
    )
    db.execute(
        """UPDATE events SET expires=0
           WHERE scope=? AND ack=0 AND expires>? AND alert_id IS NOT NULL
             AND json_extract(payload,'$.type')='personal.notification'
             AND revoked(device, COALESCE(json_extract(payload,'$.data.channel'),'notifications'))""",
        (current.scope, time.time()),
    )


def _distinct(items):
    if len(set(items)) != len(items):
        raise ValueError("duplicate entry")
    return items


_Channels = Annotated[list[Channel], Field(max_length=6), AfterValidator(_distinct)]
_Targets = Annotated[list[ID], Field(max_length=16), AfterValidator(_distinct)]
_Routes = dict[Literal[Capture, "browser"], _Targets]


class _DeviceState(Strict):
    receive: _Channels
    mail_allowed: bool
    label: DeviceLabel


class _Receive(_DeviceState):
    op: Literal["add", "receive"]
    device: ID
    label: DeviceLabel = ""
    mail_allowed: bool = False
    previous: _DeviceState | None = None


class _Device(Strict):
    op: Literal["remove", "pair", "unpair"]
    device: ID


class _SourceState(Strict):
    collectors: dict[Capture, ID]
    extra_collectors: dict[Capture, _Targets] = Field(default_factory=dict)
    context_sources: _Channels
    browser_enabled: bool
    routes: _Routes
    notification_policy: NotificationPolicy | None = None

    @field_validator("notification_policy")
    @classmethod
    def complete_policy(cls, policy):
        # Old configuration files use defaults. Edits must explicitly compare
        # and replace both fields, even when changing only one of them.
        if policy is None or policy.model_fields_set != {"paused", "display"}:
            raise ValueError("incomplete notification policy")
        return policy


class _Sources(_SourceState):
    op: Literal["sources"]
    routes: _Routes = Field(default_factory=dict)
    previous: _SourceState | None = None


def _collectors(cfg):
    return {key: cfg.collectors.get(key, cfg.device_id) for key in get_args(Capture)}


def set_source(cfg, source, device, extras=None):
    """Legacy edits keep every extra grant, including one promoted to primary."""
    members = cfg.members()
    if extras is None:
        extras = [peer for peer in cfg.extra_collectors.get(source, ()) if peer != device]
    if device not in members or not set(extras).issubset(members):
        raise ManagementError("找不到采集设备")
    if device in extras or len(set(extras)) != len(extras):
        raise ManagementError("同一来源的采集设备不能重复")
    cfg.collectors[source] = device
    if extras:
        cfg.extra_collectors[source] = list(extras)
    else:
        cfg.extra_collectors.pop(source, None)


def _set_sources(cfg, action):
    members = cfg.members()
    if set(action.collectors) != set(get_args(Capture)):
        raise ManagementError("请为每类通知指定采集设备")
    if action.browser_enabled and "browser" in members:
        raise ManagementError("设备 ID browser 与浏览器来源冲突")

    # Legacy clients omit extra grants and the display policy. Only compare
    # and replace a setting when the client supplied both sides of the edit.
    edit_extras = "extra_collectors" in action.model_fields_set
    if edit_extras or {"routes", "previous", "notification_policy"} & action.model_fields_set:
        old = action.previous
        if (
            old is None
            or "routes" not in action.model_fields_set
            or old.routes.keys() != action.routes.keys()
            or (old.notification_policy is None) != (action.notification_policy is None)
            or ("extra_collectors" in old.model_fields_set) != edit_extras
        ):
            raise ManagementError("请提供本次修改前的同步设置")
        if (
            old.collectors != _collectors(cfg)
            or (
                edit_extras
                and any(
                    set(old.extra_collectors.get(source, ()))
                    != set(cfg.extra_collectors.get(source, ()))
                    for source in get_args(Capture)
                )
            )
            or set(old.context_sources) != set(cfg.context_sources)
            or old.browser_enabled != (cfg.browser_key is not None)
            or (
                old.notification_policy is not None
                and old.notification_policy != cfg.notification_policy
            )
            or any(
                set(targets) != {name for name, peer in members.items() if channel in peer.receive}
                for channel, targets in old.routes.items()
            )
        ):
            raise ManagementError("同步设置已变更，请刷新后重试")
        if any(not set(targets).issubset(members) for targets in action.routes.values()):
            raise ManagementError("找不到接收设备")
        if action.notification_policy is not None:
            cfg.notification_policy = action.notification_policy
        for channel, targets in action.routes.items():
            for name, peer in members.items():
                if name in targets and channel not in peer.receive:
                    peer.receive.append(channel)
                elif name not in targets and channel in peer.receive:
                    peer.receive = [item for item in peer.receive if item != channel]

    for source, device in action.collectors.items():
        extras = action.extra_collectors.get(source, ()) if edit_extras else None
        set_source(cfg, source, device, extras)
    cfg.context_sources = action.context_sources
    if action.browser_enabled:
        cfg.browser_key = cfg.browser_key or secrets.token_urlsafe(32)
    else:
        cfg.browser_key = None


class _BrowserKey(Strict):
    op: Literal["browser_key"]


class _Address(Strict):
    op: Literal["address"]
    url: str
    previous: str


class _McpCreate(Strict):
    op: Literal["mcp_create"]
    sources: _Channels
    write: bool = False


class _McpRevoke(Strict):
    op: Literal["mcp_revoke"]


class _Filters(Strict):
    op: Literal["filters"]
    device: ID | None = None
    revision: int = Field(ge=0, le=9007199254740991)
    rules: list[dict] = Field(max_length=32)


_ACTION = TypeAdapter(
    Annotated[
        _Receive | _Device | _Sources | _BrowserKey | _Filters | _Address | _McpCreate | _McpRevoke,
        Field(discriminator="op"),
    ]
)


class _ManagedStore(Store):
    """Serialize SQL transactions with configuration changes, never network I/O."""

    def __init__(self, path, cfg, lock):
        self.lock = lock
        self.retired = False
        super().__init__(path, cfg)

    @contextmanager
    def db(self, write=False):
        with self.lock:
            # A slow upload or long poll may still be attached to the previous app.
            # It must retry against the new permissions before reading or committing.
            if self.retired:
                raise HTTPException(503, headers={"Cache-Control": "no-store", "Retry-After": "1"})
            with super().db(write=write) as db:
                yield db


async def _unconfigured(request, exc):
    return JSONResponse({"detail": "not configured"}, 503, headers={"Cache-Control": "no-store"})


class Manager:
    def __init__(self, folder: Path):
        self._folder = Path(folder)
        self._config = self._folder / "secrets.json"
        self._database = self._folder / "sync.sqlite3"
        self._lock = threading.RLock()
        self._store = None
        self.mail_handler = None
        self._mail_epochs = {}
        self._mail_challenges = {}
        self._app = Starlette(exception_handlers={404: _unconfigured})
        if self._config.exists():
            self._load()

    async def app(self, scope, receive, send):
        # Resolve on every request, including subsequent uses of a keep-alive socket.
        await self._app(scope, receive, send)

    def _load(self):
        try:
            cfg = Settings.model_validate_json(self._config.read_bytes())
        except (OSError, ValueError):
            raise ManagementError("无法读取已有接收器配置，请检查数据目录") from None
        self._install(cfg)

    @contextmanager
    def _save_transaction(self, store):
        saved = False
        try:
            with store.db(write=True) as db:
                yield db
                save_config(self._config, store.cfg)
                saved = True
        except Exception:
            # SQLite may fail to commit after the atomic file replacement.
            if saved:
                save_config(self._config, self._store.cfg)
            raise

    def _install(self, cfg, *, persist=False):
        if not self._database.exists():
            self._database.touch(mode=0o600, exist_ok=False)
        store = _ManagedStore(self._database, cfg, self._lock)
        app = create_app(cfg, self._database, store=store, mail=self._device_mail)
        # Prepare everything first. A failed save leaves the live receiver unchanged.
        previous = self._store.members if self._store else {}
        if persist:
            # Cancelling queued messages and invalidating invitations must roll
            # back if the new configuration cannot be saved.
            with self._save_transaction(store) as db:
                if self._store is not None and cfg.url != self._store.cfg.url:
                    db.execute("DELETE FROM pairing_tickets WHERE scope=?", (store.scope,))
                if self._store is not None and self._store.device != store.device:
                    _retire_primary(db, store.scope, self._store.device, store.device)
                if self._store is not None:
                    _expire_revoked_captures(db, self._store, store)
                for name, peer in previous.items():
                    current = store.members.get(name)
                    if current is None:
                        # Reserve the display number without retaining a removed product model.
                        db.execute(
                            "UPDATE device_names SET model=NULL WHERE scope=? AND device=?",
                            (store.scope, name),
                        )
                    if current is None or (
                        "messages" in peer.receive and "messages" not in current.receive
                    ):
                        db.execute(
                            """UPDATE deliveries SET status='expired'
                               WHERE scope=? AND sender IS NOT NULL AND status='pending'
                                 AND (device=? OR sender=?)""",
                            (store.scope, name, name if current is None else None),
                        )
        # Settings embeds all other peers on the initial device. Compare just
        # the binding, or changing the laptop could invalidate a phone login.
        for device in list(self._mail_epochs):
            peer = store.members.get(device)
            if (
                not peer
                or not peer.mail_allowed
                or device not in previous
                or self._store.cfg.pairing(device) != cfg.pairing(device)
            ):
                self._mail_epochs.pop(device, None)
                self._mail_challenges.pop(device, None)
        if self._store is not None:
            self._store.retired = True
        self._store = store
        self._app = app

    def mail_allowed(self, device):
        with self._lock:
            peer = self._store and self._store.members.get(device)
            return bool(peer and peer.mail_allowed)

    def mail_epoch(self, device):
        with self._lock:
            if not self.mail_allowed(device):
                return ""
            return self._mail_epochs.setdefault(device, secrets.token_hex(16))

    async def _device_mail(self, store, request):
        """Only the embedded plugin can service mailbox requests. No settings API."""
        device = request.device_id
        data = dict(request.data)
        op = data.get("op")
        denied = {"error": "请在管理中心的设备设置中开启邮箱配置。"}
        with self._lock:
            if store is not self._store or not self.mail_allowed(device):
                return denied
            if not self.mail_handler:
                return {"error": "邮箱服务暂不可用。"}
            epoch = self.mail_epoch(device)
            if op in ("add", "start", "confirm"):
                token, deadline = self._mail_challenges.get(device, ("", 0))
                offered = data.pop("challenge", None)
                if (
                    time.monotonic() >= deadline
                    or not isinstance(offered, str)
                    or not offered.isascii()
                    or not secrets.compare_digest(offered, token)
                ):
                    return {"error": "操作已过期，请重试。"}
                del self._mail_challenges[device]
            elif op not in ("list", "status"):
                return {"error": "不支持此邮箱操作。"}
        # Never hold the management lock during provider I/O. The plugin checks
        # permission again under its own settings lock before accepting changes.
        try:
            result = await self.mail_handler(device, data, epoch=epoch)
        except Exception:  # noqa: BLE001 - never pass provider errors or secrets to a device
            return {"error": "邮箱操作未完成，请稍后重试。"}
        with self._lock:
            if epoch != self.mail_epoch(device):
                return denied
            if op == "list" and "error" not in result:
                token = secrets.token_urlsafe(32)
                self._mail_challenges[device] = token, time.monotonic() + 120
                return {**result, "challenge": token}
            return result

    def setup(self, url: str):
        with self._lock:
            url = _origin(url)
            if self._store is None and self._config.exists():
                self._load()
            if self._store is not None:
                if self._store.cfg.url.rstrip("/") != url:
                    raise ManagementError("接收器已配置，不能覆盖原地址")
                return
            self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if any(
                (self._folder / name).exists()
                for name in (
                    "sync.sqlite3",
                    "pairing.json",
                    "plugin-token.txt",
                    "browser-pairing.json",
                )
            ):
                raise ManagementError("数据目录已有同步数据，请先恢复原接收器配置")
            # Save first so an interrupted first run can always resume with the same keys.
            cfg = Settings.generate(url, device_id=_new_device_id())
            save_config(self._config, cfg)
            self._install(cfg)

    def _current(self):
        if self._store is None:
            raise ManagementError("请先配置接收器")
        return self._store

    def credentials(self):
        with self._lock:
            cfg = self._current().cfg
            return cfg.url, cfg.plugin_token

    def default_device(self):
        with self._lock:
            return self._current().device

    def prediction_context(
        self, sources: list[str], now: float, habits: bool = False, tz=None
    ) -> dict:
        """Local-only. Read one permission snapshot without advancing any subscriber."""
        with self._lock:
            if not self._store:
                return {"sources": [], "recent": [], "habits": []}
            return self._store.prediction_context(sources, now, habits, tz)

    def snapshot(self):
        with self._lock:
            if self._store is None:
                return {"configured": False}
            cfg = self._store.cfg
            last, pending, filters_by_device, names, models = self._store.management_status()
            return {
                "configured": True,
                "url": cfg.url,
                "primary": cfg.device_id,
                "devices": [
                    {
                        "id": device,
                        **({"default_name": names[device]} if device in names else {}),
                        **({"model": models[device]} if device in models else {}),
                        **({"label": peer.label} if peer.label else {}),
                        "receive": list(peer.receive),
                        **({"mail_allowed": True} if peer.mail_allowed else {}),
                        "last_sync": last.get(device),
                        "pending": pending.get(device, 0),
                    }
                    for device, peer in cfg.members().items()
                ],
                "collectors": _collectors(cfg),
                "extra_collectors": {
                    key: list(others) for key, others in cfg.extra_collectors.items() if others
                },
                "notification_policy": cfg.notification_policy.model_dump(),
                "context_sources": list(cfg.context_sources),
                "browser_enabled": cfg.browser_key is not None,
                "filters": filters_by_device[cfg.device_id],
                "filters_by_device": filters_by_device,
                "mcp": connectors.snapshot(self._store),
            }

    def mcp_access(self, token: str):
        with self._lock:
            return connectors.access(self._store, token) if self._store else None

    def mcp_read(self, token: str, query: str, days: int, limit: int):
        with self._lock:
            return connectors.read(self._current(), token, query, days, limit)

    def mcp_sync(self, token: str, cursor: str | None, limit: int):
        with self._lock:
            return connectors.sync(self._current(), token, cursor, limit)

    def mcp_updates(self, token: str, client_id: str, limit: int):
        with self._lock:
            return connectors.updates(self._current(), token, client_id, limit)

    def mcp_note(self, token: str, text: str, request_id: str):
        with self._lock:
            return connectors.note(self._current(), token, text, request_id)

    def action(self, payload: dict):
        try:
            action = _ACTION.validate_python(payload)
        except ValidationError:
            raise ManagementError("请检查操作类型、设备 ID 和设置内容") from None
        with self._lock:
            store = self._current()
            if action.op == "mcp_create":
                return connectors.configure(store, action)
            if action.op == "mcp_revoke":
                return connectors.configure(store)
            cfg = store.cfg.model_copy(deep=True)
            members = cfg.members()
            if (
                isinstance(action, (_Device, _Receive))
                and action.op != "add"
                and action.device not in members
            ):
                raise ManagementError("找不到该设备")
            if action.op == "pair":
                try:
                    link, expires = pairing.issue(store, action.device)
                except ValueError:
                    raise ManagementError("无法生成配对链接，请检查接收器地址") from None
                return {"link": link, "expires": expires}
            if action.op == "browser_key":
                if cfg.browser_key is None:
                    raise ManagementError("请先启用浏览器同步")
                return {"pairing": cfg.browser_pairing()}
            if action.op == "filters":
                self._publish_filters(store, action)
                return {}
            if action.op == "address":
                if action.previous != cfg.url:
                    raise ManagementError("接收器地址已变更，请刷新后重试")
                cfg.url = _origin(action.url)
            elif action.op == "add":
                if "previous" in action.model_fields_set:
                    raise ManagementError("添加设备时无需提供原设置")
                add_device(cfg, action.device, action.receive)
                peer = cfg.members()[action.device]
                peer.label = action.label
                peer.mail_allowed = action.mail_allowed
            elif action.op == "receive":
                peer = members[action.device]
                old = action.previous
                if "previous" in action.model_fields_set and (
                    old is None
                    or set(old.receive) != set(peer.receive)
                    or old.mail_allowed != peer.mail_allowed
                    or old.label != peer.label
                ):
                    raise ManagementError("设备设置已变更，请刷新后重试")
                peer.receive = action.receive
                if "label" in action.model_fields_set:
                    peer.label = action.label
                if "mail_allowed" in action.model_fields_set:
                    peer.mail_allowed = action.mail_allowed
            elif action.op == "remove":
                remove_device(cfg, action.device)
            elif action.op == "unpair":
                cfg = _unpair_primary(store, cfg, action.device)
            elif action.op == "sources":
                _set_sources(cfg, action)
            if cfg != store.cfg:
                self._install(Settings.model_validate(cfg.model_dump()), persist=True)
            return {}

    @staticmethod
    def _publish_filters(store, action):
        # Only clients that omit the field entirely use the legacy primary.
        device = action.device if "device" in action.model_fields_set else store.device
        if device not in store.members:
            raise ManagementError("找不到该设备，请刷新后重试")
        for i, rule in enumerate(action.rules):
            if rule.get("action") not in ("batch", "expedite"):
                raise ManagementError("仅支持合批和尽快上传")
            if rule.get("when") == "any" and i != len(action.rules) - 1:
                raise ManagementError("全部匹配规则应放在最后")
            if "value" in rule and (
                not isinstance(rule["value"], str) or not rule["value"].strip()
            ):
                raise ManagementError("匹配词不能为空")
        try:
            store.publish(
                "filter_set",
                {"rules": action.rules},
                str(uuid4()),
                expected_revision=action.revision,
                filter_device=device,
            )
        except Conflict:
            raise ManagementError("规则已有更新，请刷新后重新编辑") from None
        except (ValueError, TypeError, RecursionError):
            raise ManagementError("请检查匹配条件、匹配词长度和重复规则") from None
