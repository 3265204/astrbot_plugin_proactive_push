"""Admin-managed private profiles. Preserve all original data in the default profile."""

import asyncio
import re
import secrets
from copy import deepcopy
from types import SimpleNamespace

from ..mail.service import MailService
from .bridge import PersonalSync
from .calendar_tools import CalendarTools
from .center import CenterError, ManagementCenter, _data_dir, _finish_write
from .choices import choices
from .gateway import SharedGateway
from .search import ContextSearch

DEFAULT = "default"
_DIRECTORY = "sync_members_v1"


class MemberStore:
    """Keep OAuth credentials, deliveries and assistant context in one member's namespace."""

    def __init__(self, plugin, uid):
        self.plugin = plugin
        self.context = plugin.context
        self.prefix = f"member_{uid}_"
        self.sync = None

    async def get_kv_data(self, key, default=None):
        return deepcopy(await self.plugin.get_kv_data(self.prefix + key, default))

    async def put_kv_data(self, key, value):
        await self.plugin.put_kv_data(self.prefix + key, deepcopy(value))

    async def _sync_send_text(self, umo, text):
        if not self.sync.bound or self.sync.umo != umo:
            return False
        return await self.plugin._sync_send_text(umo, text)


class MemberConfig(dict):
    def __init__(self, store, values):
        super().__init__(values)
        self.store = store

    async def save_config_async(self, updates):
        await self.store.put_kv_data("settings", dict(self) | updates)
        self.update(updates)
        return True


class Members:
    def __init__(self, plugin):
        self.plugin = plugin
        self.primary = plugin._center
        self.active = {DEFAULT: plugin}
        self.rows = {DEFAULT: {"name": "默认成员", "enabled": True}}
        self.gateway = SharedGateway(lambda: [m._center for m in self.active.values()])
        self._admin = asyncio.Lock()
        self._wire(self.primary, DEFAULT)

    def _wire(self, center, uid):
        center.members = self
        center.member_id = uid
        center._calendar_route = self.primary._calendar_route
        center._calendar_route.gateway = self.gateway
        center.mail.member_access = lambda event: self.allows(center, event)
        center.mail.member_delivery = lambda target: (
            (uid == DEFAULT and len(self.rows) == 1)
            or (not center._closed and center.sync.bound and center.sync.umo == target)
        )

    def allows(self, center, event):
        # Keep legacy mailbox-only installations usable until the first additional profile.
        return not center._closed and (
            (center is self.primary and len(self.rows) == 1) or center.sync.owner_request(event)
        )

    async def start(self):
        saved = await self.plugin.get_kv_data(_DIRECTORY, {}) or {}
        if saved:
            if (
                not isinstance(saved, dict)
                or DEFAULT not in saved
                or any(uid != DEFAULT and not re.fullmatch("[0-9a-f]{16}", uid) for uid in saved)
            ):
                raise ValueError("无法读取成员列表。")
            self.rows = deepcopy(saved)
        await self.primary.start()
        try:
            for uid, row in self.rows.items():
                if uid != DEFAULT and row["enabled"]:
                    self.active[uid] = await self._build(uid)
        except BaseException:
            await self.stop()
            raise

    async def stop(self):
        async with self._admin:
            for member in reversed(list(self.active.values())):
                await member._center.stop()
            self.active = {DEFAULT: self.plugin}

    async def _build(self, uid, pair=None):
        store = MemberStore(self.plugin, uid)
        config = MemberConfig(store, await store.get_kv_data("settings", {}))
        if config.get("sync_owner_umo") in self._reserved(uid):
            raise CenterError("成员私聊重复，请检查成员配置。")
        sync = store.sync = PersonalSync(store, config)
        mail = MailService(store, config)
        center = ManagementCenter(
            sync, config, folder=(self.primary.folder or _data_dir()) / "members" / uid, mail=mail
        )
        self._wire(center, uid)
        member = SimpleNamespace(
            _sync=sync,
            _center=center,
            _mail=mail,
            _calendar_tools=CalendarTools(center),
            _search=ContextSearch(sync, mail),
        )
        try:
            await center.start()
            await self._connect(center)
            if pair:
                await center._save(
                    "chat",
                    {"sync_owner_umo": pair[0], "sync_owner_id": pair[1]},
                    approved_owner=pair,
                )
        except BaseException:
            await center.stop()
            raise
        return member

    async def _connect(self, center):
        """Share only the listener. Each manager owns a separate database and pairing keys."""
        url = self.primary._origin()
        if center.external or center._origin() == url:
            return
        async with center._lock:
            if not url:
                await center.proactive.stop()
                await center.sync.terminate()
                await center._configure_receiver()
                await center._init_chat()
                center.proactive.start()
                return
            if not center._origin() and (center.folder / "secrets.json").is_file():
                await center._change({"op": "retry"}, "")
            if center._origin() == url:
                return
            if center._origin():
                await center._change(
                    {"op": "address", "previous": center._origin(), "url": url}, ""
                )
            else:
                await center._change({"op": "setup", "url": url}, "")

    def for_event(self, event):
        # A page selection must never redirect incoming messages or jobs.
        umo = getattr(event, "unified_msg_origin", "")
        if umo:
            for member in self.active.values():
                if member._sync.umo == umo:
                    member._sync.check_incoming(event)
                    return member
        # Existing tools independently verify the sender and binding, even on the default.
        return self.plugin

    def _reserved(self, uid):
        occupied = set()
        for other, row in self.rows.items():
            if other == uid:
                continue
            member = self.active.get(other)
            if member:
                occupied.update([member._sync.umo, member._center.config.get("notify_umo")])
            else:
                occupied.add(row.get("reserved"))
        return occupied - {"", None}

    def validate(self, center, group, updates):
        uid = center.member_id
        if group == "chat" and updates.get("sync_owner_umo") in self._reserved(uid):
            raise CenterError("这条私聊已属于其他成员，请选择另一条。")
        if group == "mail" and "notify_umo" in updates:
            target = updates["notify_umo"]
            if target in self._reserved(uid):
                raise CenterError("不能将邮件通知发给其他成员。")
            if (
                (uid != DEFAULT or len(self.rows) > 1)
                and target
                and (target != center.sync.umo or not center.sync.bound)
            ):
                raise CenterError("请先绑定该成员的私聊，再将邮件通知发到这条私聊。")
        if (
            (uid != DEFAULT or len(self.rows) > 1)
            and group == "chat"
            and center.config.get("notify_umo")
        ) and any(
            k in updates and updates[k] != center.config.get(k, "")
            for k in ("sync_owner_umo", "sync_owner_id")
        ):
            updates["notify_umo"] = ""

    def _name(self, value, uid=None):
        if (
            not isinstance(value, str)
            or not 1 <= len(value.strip()) <= 32
            or not value.isprintable()
        ):
            raise CenterError("请填写一到三十二个字的成员名称。")
        if any(
            k != uid and value.strip().casefold() == r["name"].casefold()
            for k, r in self.rows.items()
        ):
            raise CenterError("已有同名成员，请换一个名称。")
        return value.strip()

    async def _update(self, uid, row):
        updated = {**self.rows, uid: row}
        await self.plugin.put_kv_data(_DIRECTORY, deepcopy(updated))
        self.rows = updated

    async def _create(self, data):
        name = self._name(data["name"])
        pair = (data["umo"], data["sender"])
        if pair == ("", ""):
            pair = None
        else:
            options = await choices(self.primary.sync, self.primary.config, "chat")
            if not any((p["umo"], p["id"]) == pair for p in options["owners"]):
                raise CenterError("未能核对成员私聊，请刷新后重新选择。")
            if pair[0] in self._reserved(None):
                raise CenterError("这条私聊已属于其他成员，请选择另一条。")
        uid = secrets.token_hex(8)
        member = await self._build(uid, pair)
        try:
            await self._update(uid, {"name": name, "enabled": True})
        except BaseException:
            await member._center.stop()
            raise
        self.active[uid] = member
        return uid

    async def _toggle(self, uid, enabled):
        if (
            uid == DEFAULT
            or not isinstance(uid, str)
            or uid not in self.rows
            or type(enabled) is not bool
        ):
            raise CenterError("请检查成员选择。")
        row = self.rows[uid]
        if row["enabled"] == enabled:
            raise CenterError("成员状态已变化，请刷新。")
        if not enabled:
            member = self.active[uid]
            await self._update(uid, {**row, "enabled": False, "reserved": member._sync.umo})
            del self.active[uid]
            await member._center.stop()
            return DEFAULT
        # Persist resumption before starting any scheduled work. A failed
        # directory write must leave every worker and device paused.
        await self._update(uid, {"name": row["name"], "enabled": True})
        try:
            self.active[uid] = await self._build(uid)
        except BaseException:
            await self._update(uid, row)
            raise
        return uid

    async def _status(self, uid, user):
        if not isinstance(uid, str) or uid not in self.active:
            raise CenterError("成员已停用，请刷新页面。")
        center = self.active[uid]._center
        async with center._lock:
            result = await center._status(user)
        result.update(
            member_id=uid,
            members=[
                {"id": k, "name": row["name"], "enabled": row["enabled"]}
                for k, row in self.rows.items()
            ],
        )
        return result

    async def dispatch(self, center, data, user):
        async with self._admin:
            uid = center.member_id
            if (
                self.primary._closed
                or uid not in self.active
                or self.active[uid]._center is not center
            ):
                raise CenterError("成员状态已变化，请刷新。")
            if data is None:
                return await self._status(uid, user)
            op = data.get("op")
            if op == "member_open" and set(data) == {"op", "id"}:
                return await self._status(data["id"], user)
            if op == "member_choices" and set(data) == {"op"}:
                options = await choices(self.primary.sync, self.primary.config, "chat")
                occupied = self._reserved(None)
                return {"owners": [p for p in options["owners"] if p["umo"] not in occupied]}
            if op == "member_create" and set(data) == {"op", "name", "umo", "sender"}:
                uid = await _finish_write(self._create(data))
                return await self._status(uid, user)
            if op == "member_rename" and set(data) == {"op", "name"}:
                name = self._name(data["name"], uid)
                await _finish_write(self._update(uid, {**self.rows[uid], "name": name}))
                return await self._status(uid, user)
            if op == "member_toggle" and set(data) == {"op", "id", "enabled"}:
                uid = await _finish_write(self._toggle(data["id"], data["enabled"]))
                return await self._status(uid, user)
            if uid != DEFAULT:
                if op == "address" or (
                    op in ("settings_get", "settings_save")
                    and data.get("group") in ("webhook", "receiver")
                ):
                    raise CenterError("请切换到默认成员管理公共接收地址和 Webhook。")
                if op in ("setup", "retry"):
                    if self.primary.external:
                        raise CenterError("请先在默认成员启用内置接收器。")
                    if not self.primary._origin():
                        center = self.primary
                    elif op == "setup" and (
                        not isinstance(data.get("url"), str)
                        or data["url"].rstrip("/") != self.primary._origin()
                    ):
                        raise CenterError("请使用默认成员的接收地址。")
            async with center._lock:
                result = await center._change(data, user)
            if op == "settings_get" and data.get("group") in ("chat", "mail"):
                options = result["choices"]
                if data["group"] == "chat":
                    if center.sync.last_check:
                        options["private_check"] = center.sync.last_check
                    occupied = self._reserved(uid)
                    for key in ("owners", "sessions"):
                        options[key] = [p for p in options[key] if p["umo"] not in occupied]
                elif len(self.rows) > 1:
                    options["sessions"] = [
                        p for p in options["sessions"] if p["umo"] == center.sync.umo
                    ]
                    options["users"] = [p for p in options["users"] if p["id"] == center.sync.owner]
            if center is self.primary and (
                op in ("setup", "retry", "address")
                or (op == "settings_save" and data.get("group") == "receiver")
            ):
                for k, member in self.active.items():
                    if k != DEFAULT:
                        await self._connect(member._center)
            return result
