"""Rolling private interests. Only catalog digests and bounded metadata survive a restart."""

import asyncio
import hashlib
import time
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from .chat_history import recent_dialogue, selected_chat
from .chat_interests import summarize_interests

_INTERVAL = 6 * 3600
_BURST = 12
_DAY = 86400
_LIFETIME = 30 * _DAY
_ANGLES = {"news", "guide", "ideas", "review", "general"}


def _digest(scope, value):
    return hashlib.sha256(f"{scope}\0{value}".encode()).hexdigest()


def _delta(scope, cursor, turns):
    """Locate the last processed user turn even after the SDK trims the front."""
    # Responses can be edited or appended later. Neither should renew a preference.
    owners = [
        (index, _digest(scope, "message:" + turn["text"]))
        for index, turn in enumerate(turns)
        if turn["role"] == "user"
    ]
    tokens = [tag for _, tag in owners]
    start = 0
    for size in range(min(len(cursor), len(tokens)), 0, -1):
        for end in range(len(tokens), size - 1, -1):
            if tokens[end - size : end] == cursor[-size:]:
                start = owners[end - 1][0] + 1
                break
        if start:
            break
    recent = turns[start:]
    if not any(t["role"] == "user" for t in recent):
        recent = []
    return recent, tokens[-8:]


def _kept(profile, clock):
    items = profile.get("items", {})
    return {k: v for k, v in items.items() if 0 <= clock - v["at"] < _LIFETIME}


class InterestMemory:
    def __init__(self, discovery):
        self.discovery = discovery
        self.engine = discovery.engine
        self.sync = discovery.sync
        self._lock = asyncio.Lock()
        self.clearing = False
        self.reset()

    def reset(self):
        self.status = ""
        self._next = 0
        self._earliest = 0
        self._messages = 0

    @property
    def enabled(self):
        return self.discovery.enabled and self.engine._setting("chat_history") is True

    def observe(self):
        if self.enabled:
            self._messages += 1

    def prune(self, data):
        profile = data.get("interests")
        if not profile:
            return False
        if not self.enabled:
            del data["interests"]
            return True
        clock = time.time()
        kept = _kept(profile, clock)
        if not kept and clock - profile.get("updated", 0) >= _LIFETIME:
            del data["interests"]
            return True
        changed = kept != profile.get("items")
        profile["items"] = kept
        return changed

    def schedule(self, now):
        if not self.enabled or self.clearing:
            return
        clock = now.timestamp()
        if clock < self._earliest or (clock < self._next and self._messages < _BURST):
            return
        for name in ("interest", "discovery"):
            task = self.engine._workers.get(name)
            if task and not task.done():
                return
        self.engine._workers["interest"] = asyncio.create_task(
            self._periodic(now), name="proactive-interest-summary"
        )

    async def _periodic(self, now):
        try:
            await self.refresh(now)
        except Exception:  # noqa: BLE001 - never expose private data or provider errors
            self._next = now.timestamp() + 3600
            self.status = "暂时无法整理兴趣，稍后重试"

    async def _load(self, scope):
        async with self.engine._lock:
            state = await self.engine._read()
            profile = state.get("discovery", {}).get("interests", {})
            return profile if profile.get("scope") == scope else {"scope": scope, "items": {}}

    def _labels(self, profile, clock):
        # No model text, raw chat, calendar data, or private identifiers in the dashboard.
        kept = _kept(profile, clock)
        result = []
        for topic in self.discovery.catalog():
            record = kept.get(_digest(profile["scope"], "topic:" + topic))
            if (
                record
                and record["level"] in ("focus", "interest", "avoid")
                and record["angle"] in _ANGLES
            ):
                result.append({"topic": topic, **record})
        result.sort(key=lambda item: item["at"], reverse=True)
        return result

    async def view(self):
        if not self.enabled:
            return None
        try:
            cid = await selected_chat(self.sync)
            if not cid:
                return None
            profile = await self._load(_digest(self.sync.binding, cid))
            if not self.enabled or await selected_chat(self.sync) != cid:
                return None
            stamp = profile.get("updated")
            zone = ZoneInfo(self.engine._setting("timezone"))
            items = self._labels(profile, time.time())
            return {
                "items": [{k: row[k] for k in ("topic", "level", "angle")} for row in items],
                "updated": datetime.fromtimestamp(stamp, zone).strftime("%Y-%m-%d %H:%M")
                if stamp and not profile.get("cleared")
                else "",
                "status": self.status or ("已整理近期兴趣" if items else "等待新的私聊"),
            }
        except Exception:  # noqa: BLE001 - summary availability must not block other settings
            return None

    async def _save(self, profile, binding):
        async with self.engine._lock:
            state = await self.engine._read()
            if not self.enabled or binding != self.sync.binding:
                return False
            data = state.setdefault("discovery", {})
            data["interests"] = profile
            if profile.get("cleared"):
                data.pop("matches", None)
                data.pop("last_topic", None)
            await self.engine._write(state)
            return True

    async def clear(self):
        # Let an in-flight delivery finish. Cancel only the two workers that
        # can use a previous interest, leaving urgent and fixed reminders alone.
        self.clearing = True
        try:
            async with self.engine._lock:
                tasks = [
                    self.engine._workers.pop(name)
                    for name in ("interest", "discovery")
                    if name in self.engine._workers
                ]
                for task in tasks:
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.discovery.status = ""
            return await self._clear()
        finally:
            self.clearing = False

    async def _clear(self):
        """Checkpoint the current chat without submitting it again after a manual reset."""
        async with self._lock:
            if not self.enabled:
                return False
            binding = self.sync.binding
            cid = await selected_chat(self.sync)
            if not cid:
                return False
            scope = _digest(binding, cid)
            now = datetime.fromtimestamp(time.time(), UTC)
            dialogue = await recent_dialogue(self.sync, now, limit=64)
            if (dialogue and dialogue.cid != cid) or await selected_chat(self.sync) != cid:
                return False
            # An unavailable SDK must not cause a cleared conversation to be
            # imported again. With no checkpoint, baseline the next good read.
            _, cursor = _delta(scope, [], dialogue.turns) if dialogue else ([], [])
            profile = {
                "scope": scope,
                "items": {},
                "cursor": cursor,
                "cleared": True,
                "baseline": not dialogue,
                "updated": now.timestamp(),
            }
            if not await self._save(profile, binding):
                return False
            self.reset()
            self.status = "已清除，等待新的私聊"
            return True

    async def refresh(self, now, *, sharing=False):
        """Share the same cursor between the timer and a draw. Never hold the delivery lock over inference."""
        async with self._lock:
            if not self.enabled:
                return None
            binding = self.sync.binding
            clock = now.timestamp()
            self._next = clock + _INTERVAL
            self._earliest = clock + 120
            burst = self._messages >= _BURST
            cid = await selected_chat(self.sync)
            if not cid:
                self._next = clock + 900
                self.status = "等待当前私聊"
                return None
            scope = _digest(binding, cid)
            profile = await self._load(scope)
            if not sharing and not burst and clock < profile.get("updated", 0) + _INTERVAL:
                self._next = profile["updated"] + _INTERVAL
                return None
            if not self.enabled or self.sync.binding != binding:
                return None
            self._messages = 0
            dialogue = await recent_dialogue(self.sync, now, limit=64)
            items = self._labels(profile, clock)
            if not dialogue:
                return (cid, items) if await selected_chat(self.sync) == cid else None
            if dialogue.cid != cid or not self.enabled or self.sync.binding != binding:
                return None
            if sharing and any(
                row["stamp"] is not None and clock - row["stamp"] < 1200 for row in dialogue.turns
            ):
                self.discovery.status = "刚聊过天，这次先不打扰"
                return None
            turns, cursor = _delta(scope, profile.get("cursor", []), dialogue.turns)
            if profile.pop("baseline", False):
                profile["cursor"] = cursor
                if not await dialogue.current() or not await self._save(profile, binding):
                    return None
                return cid, []
            if not turns:
                return cid, items
            self.status = "正在整理近期兴趣"
            topics = self.discovery.catalog()
            known = [{k: row[k] for k in ("topic", "level", "angle")} for row in items]
            changes = await summarize_interests(
                self.sync.star.context,
                self.sync.umo,
                self.engine._setting("provider_id"),
                turns,
                topics,
                known,
            )
            if changes is None:
                self._next = clock + 3600
                self.status = "暂时无法整理兴趣，稍后重试"
                return None
            if not await dialogue.current() or not self.enabled or binding != self.sync.binding:
                self.status = ""
                return None
            kept = _kept(profile, clock)
            for change in changes:
                key = _digest(scope, "topic:" + change["topic"])
                stamp = turns[change["evidence"]]["stamp"] or clock
                kept[key] = {
                    "level": change["level"],
                    "angle": change["angle"],
                    "at": min(stamp, clock),
                }
            # An unrelated burst must not erase the owner's explicit exclusions.
            limited = {}
            for avoid in (True, False):
                group = [(k, v) for k, v in kept.items() if (v["level"] == "avoid") == avoid]
                group.sort(key=lambda kv: (kv[1]["at"], kv[1]["level"] == "focus"), reverse=True)
                limited.update(group[:8])
            profile = {"scope": scope, "cursor": cursor, "items": limited, "updated": clock}
            if not await self._save(profile, binding):
                return None
            self.status = "已整理近期兴趣" if limited else "暂未发现明确兴趣"
            return cid, self._labels(profile, clock)
