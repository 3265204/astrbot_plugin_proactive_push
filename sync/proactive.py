"""Owner-only proactive notifications, independent of conversations and agent tools."""

import asyncio
import hashlib
import json
import math
import time
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from astrbot.api import logger

from ..mail.oauth import MailError
from .discovery import Discovery
from .settings import _SCHEMA
from .suggestions import Suggestions, private_persona
from .triage import model_safe, triage

_STATE = "proactive_delivery_v1"
_MAX_PENDING = 128
_RETENTION = 48 * 3600


def _key(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def _mailbox(account):
    return _key(account.get("email"), account.get("imap_server"), account.get("oauth_id"))


def _line(text, length=320):
    return " ".join(str(text or "").split())[:length]


def _occurrences(events, email, now, lead, digest):
    """A daily agenda and a just-in-time reminder are different deliveries."""
    for event in events:
        start, end = event["start"], event["end"]
        remaining = start.timestamp() - now.timestamp()
        near = not event["all_day"] and 0 < remaining <= lead * 60
        if not near and not (digest and start.date() <= now.date() and end > now):
            continue
        if not event["all_day"] and remaining <= 0:
            continue
        when = f"{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M}"
        stamp = f"{start:%H:%M}" if start.date() == now.date() else f"{start:%m-%d %H:%M}"
        if event["all_day"]:
            stamp, when = "全天", f"{now:%Y-%m-%d} 全天"
        # Don't send a title with apparent credentials to the provider.
        title = event["title"]
        yield {
            "key": _key(
                "calendar",
                email,
                event["id"],
                start.timestamp(),
                "due" if near else now.date().isoformat(),
            ),
            "source": "calendar",
            "text": _line(title) if model_safe(title) else "私人日程",
            "when": when,
            "stamp": stamp,
            "minutes": math.ceil(remaining / 60) if near else None,
            "start": start,
        }


def _local_calendar(row):
    if row["minutes"]:
        return f"还有 {row['minutes']} 分钟，{row['stamp']} 的「{row['text']}」就要开始了。"
    return f"• {row['stamp']}  {row['text']}"


def _render(members, summary, natural):
    """A model may suggest preparation. Never let it remove a due item's actual time or title."""
    times = dict.fromkeys(m["stamp"] for m in members if m.get("stamp"))
    summary = " ".join([t for t in times if t not in summary] + [summary])
    if not natural:
        summary = f"• {summary}"
    titles = [m["text"] for m in members if m.get("minutes") and m["text"] not in summary]
    if titles:
        summary += "（" + "、".join(titles) + "）"
    return summary


class Proactive:
    """Persist handoffs before acknowledging mail UIDs or receiver alerts.

    One worker handles short model batches. The fixed-text worker has a separate
    clock and never passes a scheduled task, its prompt or its text to a model.
    """

    def __init__(self, sync, calendar, schedules):
        self.sync = sync
        self.star = sync.star
        self.config = sync.config
        self.calendar = calendar
        self.schedules = schedules
        self.suggestions = Suggestions(sync)
        self.discovery = Discovery(self)
        self._workers = {}
        self._lock = asyncio.Lock()
        self._pending = 0
        self._uncertain = set()
        self._status = ""
        self.last_check = ""

    def _setting(self, name):
        field = "proactive_" + name
        return self.config.get(field, _SCHEMA[field]["default"])

    def _bound(self):
        return bool(self.sync.bound and self.sync.binding and self.sync.umo)

    def _enabled(self, kind):
        if kind == "discovery" and self._setting("discover") is not True:
            return False
        key = "sync_tasks" if kind == "tasks" else "proactive_enabled"
        return self._bound() and self.config.get(key) is True

    def _mail_ready(self):
        return bool(
            self.config.get("mail_accounts")
            and self.config.get("notify_umo") == self.sync.umo
            and self.sync.umo
        )

    def _device_ready(self):
        return self.sync.client is not None and self.config.get("sync_alerts") is True

    def accepts(self, source):
        if not self._enabled("ai") or self._setting(source) is not True:
            return False
        if source == "mail":
            return self._mail_ready()
        if source == "device":
            return self._device_ready()
        return source == "calendar"

    def status(self, calendar_connected, predict_sources=()):
        enabled = self._setting("enabled") is True
        search_ready, search_label = self.discovery.provider
        if self._uncertain:
            status = "发送结果未知，请核对本人私聊"
        elif not enabled:
            status = "未开启"
        elif not self._bound():
            status = "等待绑定本人私聊"
        elif not (
            self.accepts("device")
            or self.accepts("mail")
            or (self.accepts("calendar") and calendar_connected)
            or (self.discovery.enabled and search_ready)
            or (
                self.suggestions.enabled
                and (
                    self._setting("chat_history") is True
                    or set(predict_sources).intersection(self._setting("predict_sources"))
                )
            )
        ):
            status = "等待连接已选来源"
        else:
            status = self._status or "等待首次检查"
        return {
            "enabled": enabled,
            "status": status,
            "pending": self._pending,
            "last_check": self.last_check,
            "calendar_connected": calendar_connected,
            "mail_ready": self._mail_ready(),
            "device_ready": self._device_ready(),
            "search_ready": search_ready,
            "search_status": search_label,
            "discovery_status": self.discovery.status
            or (
                ("等待今天抽中的时刻" if search_ready else search_label)
                if self.discovery.enabled
                else ""
            ),
            "predict_sources": list(predict_sources),
            "prediction_status": self.suggestions.status
            or ("等待近期活动" if self.suggestions.enabled else ""),
        }

    def start(self):
        for kind in ("ai", "tasks"):
            if self._enabled(kind) and (kind not in self._workers or self._workers[kind].done()):
                self._workers[kind] = asyncio.create_task(self._run(kind), name="proactive-" + kind)

    async def stop(self):
        workers = list(self._workers.values())
        self._workers.clear()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        self.suggestions.reset()
        self.discovery.reset()

    async def _run(self, kind):
        while self._enabled(kind):
            try:
                if kind == "tasks":
                    await self.fixed(datetime.now(UTC))
                else:
                    await self.cycle(datetime.now(UTC))
            except Exception:  # noqa: BLE001 - No upstream errors, prompts or private text in host logs.
                if kind == "ai":
                    self._status = "检查失败，稍后重试"
                logger.warning("主动提醒检查暂不可用，稍后重试。")
            await asyncio.sleep(15 if kind == "tasks" else 30)

    async def _read(self):
        state = deepcopy(await self.star.get_kv_data(_STATE, {}) or {})
        if state.get("binding") != self.sync.binding or not self._bound():
            state = {}
        state.setdefault("binding", self.sync.binding)
        state.setdefault("seen", {})
        state.setdefault("queue", [])
        state.setdefault("sending", {})
        self._track(state)
        return state

    def _track(self, state):
        self._pending = len(state["queue"])
        self._uncertain = set(state["sending"])

    async def _write(self, state):
        await self.star.put_kv_data(_STATE, state)
        self._track(state)

    def _prune(self, state):
        cutoff = time.time() - _RETENTION
        accounts = {_mailbox(a) for a in self.config.get("mail_accounts", [])}
        state["queue"] = [
            row
            for row in state["queue"]
            if row["at"] > cutoff
            and self.accepts(row["source"])
            and (row["source"] != "mail" or row["mailbox"] in accounts)
        ]
        article_cutoff = time.time() - 14 * 86400
        seen = [
            (k, ts)
            for k, ts in state["seen"].items()
            if ts > cutoff or (k.startswith(("article:", "headline:")) and ts > article_cutoff)
        ]
        state["seen"] = dict(seen[-2048:])
        for kind in list(state["sending"]):
            if not self._enabled(kind):
                del state["sending"][kind]
        return self.discovery.prune(state)

    async def reconfigure(self):
        """Called with workers stopped, after a permission, identity or account edit."""
        self._status = self.last_check = ""
        async with self._lock:
            if not await self.star.get_kv_data(_STATE, {}):
                return
            state = await self._read()
            self._prune(state)
            await self._write(state)

    async def _offer(self, item):
        binding = self.sync.binding
        target = self.sync.umo

        def require_access():
            if (
                binding != self.sync.binding
                or target != self.sync.umo
                or not self.accepts(item["source"])
                or (
                    item["source"] == "mail"
                    and not any(
                        _mailbox(a) == item["mailbox"] for a in self.config.get("mail_accounts", [])
                    )
                )
            ):
                # Never acknowledge, advance the mailbox cursor or fall back to
                # another delivery route after an in-flight permission change.
                raise RuntimeError("提醒授权已变更，请重新检查。")

        async with self._lock:
            state = await self._read()
            require_access()
            self._prune(state)
            if item["key"] in state["seen"] or any(
                row["key"] == item["key"] for row in state["queue"]
            ):
                return True
            if len(state["queue"]) >= _MAX_PENDING:
                return False
            state["queue"].append(dict(item, at=time.time()))
            await self._write(state)
            require_access()
            return True

    async def device(self, alert):
        if not self.accepts("device") or not model_safe(alert["text"]):
            return False
        return await self._offer(
            {
                "source": "device",
                "key": _key("device", alert["alert_id"]),
                "text": _line(alert["text"]),
                "when": alert.get("time", ""),
            }
        )

    async def mail(self, account, header, target):
        if target != self.sync.umo or not self.accepts("mail"):
            return False
        sender = header.get("from_addr") or header.get("from_name") or ""
        title = header.get("subject", "")
        uid = header.get("uid")
        if (
            not model_safe(title)
            or not model_safe(f"{sender} {title}")
            or type(uid) is not int
            or uid <= 0
            or account not in self.config.get("mail_accounts", [])
        ):
            return False
        return await self._offer(
            {
                "source": "mail",
                "key": _key("mail", _mailbox(account), uid),
                "mailbox": _mailbox(account),
                "text": (f"收到{_line(sender, 128)}的邮件" if sender else "收到邮件")
                + f"《{_line(title, 256)}》",
                "when": header.get("date_raw", ""),
            }
        )

    @staticmethod
    def _finish(state, keys):
        done = set(keys)
        state["queue"] = [item for item in state["queue"] if item["key"] not in done]
        state["seen"].update(dict.fromkeys(keys, time.time()))

    async def _deliver(self, kind, binding, keys, message, hold=(), *, guard=None):
        # Serialize short KV updates with the send result. A crash after the marker
        # leaves an explicit recovery choice instead of an automatic duplicate.
        async with self._lock:
            state = await self._read()
            if not self._enabled(kind) or self.sync.binding != binding:
                return False
            if kind in state["sending"] or any(k in state["seen"] for k in keys):
                return False
            self._prune(state)
            if kind == "discovery" and not self.discovery.quiet(state, time.time()):
                return False
            for row in state["queue"]:
                if row["key"] in hold:
                    row["hold"] = True
            if message:
                state["sending"][kind] = keys
                await self._write(state)
                if not self._enabled(kind) or self.sync.binding != binding:
                    return False
                if guard is not None and not guard():
                    del state["sending"][kind]
                    await self._write(state)
                    return False
                try:
                    sent = await asyncio.wait_for(
                        self.star._sync_send_text(self.sync.umo, message), 12
                    )
                except Exception:  # noqa: BLE001 - the transport may have accepted the send
                    return False
                if sent is not True and sent is not False:
                    return False
                del state["sending"][kind]
                if not sent:
                    await self._write(state)
                    return False
                if kind != "discovery" and self.discovery.enabled:
                    state["last_reminder"] = time.time()
            self._finish(state, keys)
            await self._write(state)
            return True

    async def reconcile(self, event, decision=""):
        async with self._lock:
            if not self.sync.owner_request(event):
                return None
            state = await self._read()
            kind = next(iter(state["sending"]), None)
            if decision:
                if not kind or decision not in ("已收到", "重发"):
                    return "当前没有需要核对的提醒，或参数无效。"
                keys = state["sending"].pop(kind)
                if decision == "已收到":
                    self._finish(state, keys)
                await self._write(state)
                return (
                    "已记录。重发仅适用于仍在有效期内的提醒。"
                    if decision == "重发"
                    else "已确认收到。"
                )
            if kind:
                label = {"tasks": "定时提醒", "discovery": "兴趣分享"}.get(kind, "AI 提醒")
                return f"{label}发送结果未知，请核对后发送 /提醒状态 已收到 或 /提醒状态 重发。"
            fixed = "开启" if self._enabled("tasks") else "关闭"
            ai = self._status or ("已开启" if self._enabled("ai") else "关闭")
            tip = f"下一步建议 {self.suggestions.status}。" if self.suggestions.status else ""
            if self.discovery.enabled:
                tip += f"兴趣分享 {self.discovery.status or self.discovery.provider[1]}。"
            return f"AI 主动提醒 {ai}，待整理 {self._pending} 条。{tip}定时提醒接管{fixed}。"

    async def fixed(self, now):
        if not self._enabled("tasks") or not await self.schedules.active():
            return
        binding = self.sync.binding
        async with self._lock:
            state = await self._read()
            if "tasks" in state["sending"]:
                return
        for row in await self.schedules.due(now):
            key = _key("tasks", row["key"])
            if key not in state["seen"] and not await self._deliver(
                "tasks", binding, [key], "【定时提醒】\n" + row["text"]
            ):
                return

    async def _agenda(self, now, digest):
        """Fetch a fresh window, so a moved/cancelled event isn't delivered from a stale timer."""
        lead = self._setting("lead")
        until = datetime.fromtimestamp(now.timestamp() + 60 * lead + 1, now.tzinfo)
        digest = digest and self._setting("calendar_digest") is True
        if digest:
            until = max(
                until, (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            )
        email = await self.calendar.connected_email()
        if not email:
            return []
        async with asyncio.timeout(20):
            events = await self.calendar.events(now, until, now.tzinfo)
        self.discovery.busy = any(
            not event["all_day"]
            and event["end"].timestamp() > now.timestamp()
            and event["start"].timestamp() <= now.timestamp() + 60 * lead
            for event in events
        )
        return list(_occurrences(events, email, now, lead, digest))

    async def _classify(self, batch, now, digest, persona, failures):
        # Project only the three public fields. Neither internal IDs nor the
        # local-only calendar rows are ever appended to this request.
        items = [{k: row[k] for k in ("source", "text", "when")} for row in batch]
        try:
            return await triage(
                self.star.context,
                self.sync.umo,
                self._setting("provider_id"),
                self._setting("prompt"),
                items,
                now,
                digest=digest,
                persona=persona,
                due_indices=[i for i, row in enumerate(batch) if row.get("minutes")],
            )
        except ValueError:
            failures.append("AI 不可用，已改用普通提醒")
            return [
                {"indices": [i], "summary": row["text"][:120], "action": "now"}
                for i, row in enumerate(batch)
            ]

    async def cycle(self, now):
        if not self._enabled("ai"):
            return
        binding = self.sync.binding
        zone = ZoneInfo(self._setting("timezone"))
        now = now.astimezone(zone)
        self.last_check = now.strftime("%Y-%m-%d %H:%M")
        async with self._lock:
            state = await self._read()
            previous = len(state["queue"]) + len(state["seen"])
            expired = self._prune(state)
            if expired or previous != len(state["queue"]) + len(state["seen"]):
                await self._write(state)
            if "ai" in state["sending"] or binding != self.sync.binding:
                return
        digest_time = datetime.strptime(self._setting("digest"), "%H:%M").time()
        scheduled = datetime.combine(now.date(), digest_time, zone)
        day_key = _key("digest", now.date().isoformat())
        digest = day_key not in state["seen"] and 0 <= (now - scheduled).total_seconds() < 3600
        failures = []
        agenda = []
        self.discovery.busy = False
        if self.accepts("calendar"):
            try:
                agenda = await self._agenda(now, digest)
            except (MailError, TimeoutError):
                self.discovery.busy = True
                failures.append("日历读取失败，稍后重试")
        agenda_failed = bool(failures)
        upcoming = [row for row in agenda if row["key"] not in state["seen"]]
        upcoming.sort(key=lambda row: (not row["minutes"], row["start"].timestamp()))
        share_calendar = self._setting("calendar_model") is True
        # Calendar reading, reminder delivery and permission to send titles to
        # a model are separate. Neither model gets a local-only calendar title.
        local = [] if share_calendar else upcoming
        rows = list(upcoming) if share_calendar else []
        for entry in state["queue"]:
            if entry.get("hold") and not digest:
                continue
            try:
                stamp = datetime.fromisoformat(entry["when"])
                if stamp.tzinfo is None:
                    raise ValueError
            except (TypeError, ValueError):
                stamp = datetime.fromtimestamp(entry["at"], UTC)
            rows.append(dict(entry, when=stamp.astimezone(zone).strftime("%Y-%m-%d %H:%M")))
        batch = rows[:20]
        if binding != self.sync.binding or not all(
            self.accepts(row["source"]) for row in batch + local
        ):
            return
        # A reminder-only batch keeps the conversational voice, including
        # when the digest window happens to be open.
        daily = digest and any(not row.get("minutes") for row in batch + local)
        lines, keys, hold, observed = [], [], [], set()
        for row in local:
            keys.append(row["key"])
            lines.append(_local_calendar(row))
        # Every AI batch may use the bound private chat's AstrBot persona.
        # Mail/device rows have no "stamp", so keying this on a stamp or on the
        # optional suggestions feature left reminder-only batches without any
        # persona.
        persona = None
        if batch:
            persona = (
                await private_persona(self.star.context, self.sync.umo)
                if self._setting("persona") is True
                else ""
            )
        calendar_lines, near = {}, []
        if batch:
            groups = await self._classify(batch, now, daily, persona or "", failures)
            for group in groups:
                members = [batch[i] for i in group["indices"]]
                if group["action"] != "skip":
                    observed.update(m["key"] for m in members if m["source"] != "calendar")
                if group["action"] == "digest":
                    # A due event can't be deferred past its start. Treat a
                    # non-urgent classification as silent and hold only mail/device.
                    for member in members:
                        target = keys if member["source"] == "calendar" else hold
                        target.append(member["key"])
                    continue
                keys.extend(m["key"] for m in members)
                if group["action"] == "skip":
                    # Remember the silent decision across restarts. Do not
                    # reintroduce the event as evidence for a suggestion.
                    continue
                near.extend(m for m in members if m.get("minutes"))
                if len(members) == 1 and members[0].get("minutes"):
                    calendar_lines[members[0]["key"]] = len(lines)
                lines.append(
                    _render(members, group["summary"], persona and not daily and not failures)
                )
        if digest and len(rows) <= 20 and not agenda_failed:
            keys.append(day_key)
        advice = None
        if self.suggestions.enabled and self.sync.binding == binding:
            observations = [q for q in state["queue"] if q["key"] in observed]
            try:
                advice = await self.suggestions.consider(
                    now, observations, near, state["seen"], persona
                )
            except Exception:  # noqa: BLE001 - never replace a failed prediction with private activity
                self.suggestions.status = "暂时无法生成建议"
        if advice:
            keys.append(advice.receipt)
            # Use one conversational suggestion for the same event. Keep the
            # real title and time instead of two model-written introductions.
            index = calendar_lines.get(advice.event_key)
            if index is not None:
                event = next(m for m in batch if m["key"] == advice.event_key)
                lines[index] = _render([event], advice.message, True)
            else:
                lines.append(advice.message)
        if daily and lines:
            lines.insert(0, "【今日简报】")
        elif batch and lines and (not persona or failures) and not advice:
            lines.insert(0, "【主动提醒】")
        if keys or hold:
            if not await self._deliver("ai", binding, keys, "\n".join(lines), hold):
                failures.append("投递未确认")
            elif advice:
                self.suggestions.delivered(advice.message)
        self._status = "，".join(failures) or "运行中"
        if not lines and not failures and binding == self.sync.binding:
            await self.discovery.schedule(now, state)
        if binding == self.sync.binding:
            self.discovery.memory.schedule(now)
