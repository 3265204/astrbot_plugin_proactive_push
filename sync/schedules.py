"""Read AstrBot's schedules. Only explicitly saved plain text can become a reminder."""

import asyncio
import hashlib
import json
import re
import time
from datetime import UTC, datetime, timedelta

from ..mail.oauth import MailError

_GRACE = 300
_STALE = "任务或提醒已变更，请刷新后重新确认。"


def _digest(*parts):
    data = json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def _signature(job):
    # enabled, last_run_at and other mutable scheduler state are intentionally separate.
    return _digest(
        job.job_id,
        str(getattr(job, "created_at", "")),
        job.name,
        job.description,
        job.cron_expression,
        job.timezone,
        job.run_once,
        job.payload,
    )


def _revision(binding, job_id, job, rule):
    # If the job was deleted or moved, preserve the last approved revision for removal.
    signature = _signature(job) if job else rule["signature"]
    return _digest(binding, job_id, signature, rule)


def _view(binding, job_id, job, rule):
    schedule, note = "", ""
    if job:
        schedule = (job.payload.get("run_at") if job.run_once else "") or job.cron_expression
        note = job.payload.get("note") or job.description or job.name
    return {
        "id": job_id,
        "name": job.name if job else "原任务不可用",
        "schedule": schedule if isinstance(schedule, str) else "",
        "timezone": (job.timezone or "") if job else "",
        "note": note[:1000] if isinstance(note, str) else "",
        "enabled": bool(job and job.enabled),
        "selected": bool(rule),
        "text": rule["text"] if rule else "",
        "revision": _revision(binding, job_id, job, rule),
        "changed": bool(rule and (not job or _signature(job) != rule["signature"])),
    }


def _latest_fire(manager, job, now, since):
    # The SQLite SDK writes UTC timestamps without tzinfo. Do not catch up a run that
    # pre-dates confirmation or was still the original scheduler's responsibility.
    updated = getattr(job, "updated_at", None)
    if isinstance(updated, datetime):
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=UTC)
        since = max(since, updated.timestamp())
    lower = max(now.timestamp() - _GRACE, since)
    if lower > now.timestamp():
        return None
    trigger = manager._build_trigger(job)
    cursor = datetime.fromtimestamp(lower, UTC)
    latest = None
    # AstrBot uses five-field crontabs and one-shot DateTrigger. Match the scheduler's
    # coalescing behavior, including across a repeated local hour during DST fallback.
    for _ in range(_GRACE // 60 + 1):
        fire = trigger.get_next_fire_time(latest, cursor)
        if fire is None or not cursor.timestamp() <= fire.timestamp() <= now.timestamp():
            break
        latest = fire
        cursor = fire.astimezone(UTC) + timedelta(microseconds=1)
    return latest


class Schedules:
    def __init__(self, sync):
        self.sync = sync
        self._lock = asyncio.Lock()

    def _binding(self):
        if self.sync.bound and re.fullmatch(r"[^:]+:FriendMessage:.+", self.sync.umo):
            return self.sync.binding
        return None

    async def _rules(self, binding):
        if not binding:
            return {}
        saved = await self.sync.star.get_kv_data("sync_tasks_" + binding, {}) or {}
        return dict(saved)

    async def active(self):
        binding = self._binding()
        return bool(await self._rules(binding)) and self._binding() == binding

    async def _jobs(self, binding):
        if not binding or self._binding() != binding:
            return None, {}
        manager = getattr(self.sync.star.context, "cron_manager", None)
        if not callable(getattr(manager, "_build_trigger", None)):
            return None, {}
        try:
            rows = await asyncio.wait_for(manager.list_jobs("active_agent"), timeout=5)
        except Exception:  # noqa: BLE001 - do not expose scheduler or database diagnostics
            return None, {}
        return manager, {
            job.job_id: job
            for job in rows
            if job.job_type == "active_agent"
            and isinstance(job.payload, dict)
            and job.payload.get("session") == self.sync.umo
        }

    async def action(self, op, data):
        if not isinstance(data, dict) or not (
            (op == "tasks_get" and not data)
            or (op == "tasks_set" and set(data) == {"id", "revision", "text"})
        ):
            raise MailError("请检查定时提醒操作。")
        async with self._lock:
            binding = self._binding()
            rules = await self._rules(binding)
            manager, jobs = await self._jobs(binding)
            if not binding or self._binding() != binding:
                if op == "tasks_get":
                    return {"available": False, "tasks": []}
                raise MailError("请先绑定本人私聊。")
            if op == "tasks_get":
                return {
                    "available": manager is not None,
                    "tasks": [
                        _view(binding, key, jobs.get(key), rules.get(key))
                        for key in dict.fromkeys([*jobs, *rules])
                    ],
                }

            job_id, text = data["id"], data["text"]
            if not isinstance(job_id, str) or not isinstance(text, str):
                raise MailError("请检查定时提醒内容。")
            job, rule = jobs.get(job_id), rules.get(job_id)
            if (not job and not rule) or data["revision"] != _revision(binding, job_id, job, rule):
                raise MailError(_STALE)
            if text == "":
                rules.pop(job_id, None)
            else:
                if not job:
                    raise MailError("原任务不可用，只能取消接管。")
                if (
                    not text.strip()
                    or len(text) > 1000
                    or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", text)
                ):
                    raise MailError("请填写 1 至 1000 字的提醒内容。")
                try:
                    manager._build_trigger(job)
                except Exception:  # noqa: BLE001 - malformed schedules must be fixed in AstrBot
                    raise MailError("原任务时间无效，请先在 AstrBot 中修改。") from None
                rules[job_id] = {"signature": _signature(job), "text": text, "since": time.time()}
            await self.sync.star.put_kv_data("sync_tasks_" + binding, rules)
            return {"ok": True}

    async def due(self, now: datetime):
        async with self._lock:
            binding = self._binding()
            rules = await self._rules(binding)
            if not rules:
                return []
            manager, jobs = await self._jobs(binding)
            if not manager or self._binding() != binding:
                return []
            result = []
            for job_id, rule in rules.items():
                job = jobs.get(job_id)
                if job is None or job.enabled is not False:
                    continue
                try:
                    if _signature(job) != rule["signature"]:
                        continue
                    fire = _latest_fire(manager, job, now, rule["since"])
                    if fire is not None:
                        key = _digest(
                            binding, job_id, rule["signature"], rule["text"], fire.timestamp()
                        )
                        result.append({"key": key, "text": rule["text"]})
                except Exception:  # noqa: BLE001, S112 - isolate malformed jobs without logging payloads
                    continue
            return result
