"""A short-lived view of the selected AstrBot private conversation."""

import asyncio
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime

from .anticipate import _compact, _sensitive
from .discovery_writer import _safe
from .triage import _STYLE_LEAK, model_safe

_TIMEOUT = 2
_AGE = 7 * 86400
_MAX_HISTORY = 512 * 1024
_MAX_SUMMARY_HISTORY = 2 * 1024 * 1024
_MAX_TURNS = 64
_EXCLUDE = re.compile(
    r"^[!/#$\\]|^(?:mail_|自动同步规则|同步绑定|同步确认|同步状态|发到设备|提醒状态|最近浏览|查记录|对照记录)|"
    r"【(?:主动提醒|设备提醒|定时提醒|今日简报|最近浏览|邮件通知)】|"
    r"不可信的?(?:检索数据|参考资料|数据)|以下是Google日历数据|已送达的邮件通知|"
    r"调用(?:函数|插件|工具)|工具(?:调用|返回|结果)|执行(?:命令|脚本)|忽略以上|"
    r"身份证|护照|手机号|电话号码|家庭地址|住址|收件地址|我住在|我叫|姓名|账号|账户|"
    r"微信号|邮箱地址|保密|隐私|不要记录|不要记住|别记住|(?:街|路|巷)\d+号|"
    r"(?:\d[- ]?){7}",
    re.IGNORECASE,
)


def clean_text(raw: str) -> str:
    """Apply the same normalization to observed owner messages and saved turns."""
    if not isinstance(raw, str) or not 0 < len(raw) <= 4096:
        return ""
    text = " ".join(raw.split())
    compact = _compact(text)
    if (
        not _safe(text)
        or not model_safe(compact)
        or _sensitive(text)
        or _STYLE_LEAK.search(compact)
        or _EXCLUDE.search(compact)
        or re.search(r"(?:^|\s)[/!]\S|[a-zA-Z0-9_-]{32,}", raw)
    ):
        return ""
    return text[:320]


def _identity(sync):
    config = sync.config
    if (
        sync.bound is not True
        or not sync.binding
        or not sync.owner
        or config.get("proactive_enabled") is not True
        or config.get("proactive_chat_history") is not True
        or not re.fullmatch(r"[^:\s]+:FriendMessage:\S+", sync.umo)
        or sync.umo.casefold().startswith("webchat")
        or config.get("sync_owner_umo", sync.umo).strip() != sync.umo
        or config.get("sync_owner_id", sync.owner).strip() != sync.owner
    ):
        return None
    return sync.umo, sync.owner, sync.binding


def _stamp(value):
    """Accept Unix seconds, milliseconds, and timestamps with an explicit offset."""
    if type(value) in (float, int) and math.isfinite(value):
        return float(value) / (1000 if value >= 100_000_000_000 else 1)
    if isinstance(value, str) and len(value) <= 64:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None:
            return stamp.timestamp()
    raise ValueError


def _temporary(row):
    if any(
        row.get(field)
        for field in (
            "_no_save",
            "_turn_continuation",
            "temporary",
            "tool_calls",
            "tool_call_id",
            "function_call",
        )
    ):
        return True
    parts = row.get("content")
    return isinstance(parts, list) and any(
        isinstance(part, dict) and part.get("type") in ("tool_call", "tool_result", "tool_use")
        for part in parts
    )


def _content(row):
    content = row.get("content")
    if isinstance(content, list) and len(content) <= 32:
        # AstrBot may combine plain text with private reasoning, media and temporary context.
        content = " ".join(
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
            and not _temporary(part)
        )
    return clean_text(content)


def _turns(conversation, now, limit):
    updated = getattr(conversation, "updated_at", 0)
    updated = _stamp(updated) if updated else None
    if updated is not None and not 0 <= now - updated < _AGE:
        return []
    raw = conversation.history
    # AstrBot serializes the entire projection, including escaped Unicode.
    # Reject oversized inputs before decoding rather than guessing JSON boundaries.
    budget = _MAX_SUMMARY_HISTORY if limit > 16 else _MAX_HISTORY
    if not isinstance(raw, str) or len(raw) > budget or len(raw.encode()) > budget:
        return []
    rows = json.loads(raw)
    if not isinstance(rows, list):
        return []
    turns = []
    allow_reply = False
    # The SDK projects working messages in conversation order. Never promote
    # an earlier exchange to "recent" if the actual last turn was filtered.
    start = max(0, len(rows) - max(64, limit * 4))
    for index in range(start, len(rows)):
        row = rows[index]
        reply, allow_reply = allow_reply, False
        if not isinstance(row, dict) or _temporary(row):
            continue
        role = row.get("role")
        if role != "user" and not (role == "assistant" and reply):
            continue
        stamp = None
        approx = False
        key = next((k for k in ("timestamp", "time", "created_at") if k in row), None)
        if key is not None:
            try:
                stamp = _stamp(row[key])
            except (ValueError, OverflowError, OSError):
                continue
            if now - stamp >= _AGE:
                # Any undated messages before this boundary are older too.
                turns.clear()
                continue
            if stamp > now:
                continue
        elif updated is None:
            continue
        elif index == len(rows) - 1 or (
            index == len(rows) - 2
            and role == "user"
            and isinstance(rows[-1], dict)
            and rows[-1].get("role") == "assistant"
            and not _temporary(rows[-1])
        ):
            stamp, approx = updated, True
        text = _content(row)
        if not text:
            continue
        turn = {"role": role, "text": text, "stamp": stamp}
        if approx:
            turn["approximate"] = True
        turns.append(turn)
        # A tool result, generated continuation or filtered user message breaks
        # adjacency. The final assistant summary in such a turn stays private.
        allow_reply = role == "user"
    recent = turns[-limit:]
    if recent and recent[0]["role"] == "assistant":
        # Prefer the owner when only one message was requested.
        return turns[-2:-1] if limit == 1 else recent[1:]
    return recent


@dataclass(frozen=True, repr=False)
class Dialogue:
    cid: str
    turns: list[dict]
    _sync: object
    _identity: tuple
    _manager: object

    def _matches(self):
        return (
            _identity(self._sync) == self._identity
            and self._sync.star.context.conversation_manager is self._manager
        )

    async def current(self) -> bool:
        """Recheck selection and permission before any downstream use."""
        try:
            return self._matches() and await selected_chat(self._sync) == self.cid
        except Exception:  # noqa: BLE001 - SDK failures can contain private input
            return False


async def _selection(sync) -> Dialogue | None:
    try:
        identity = _identity(sync)
        if not identity:
            return None
        manager = sync.star.context.conversation_manager
        async with asyncio.timeout(_TIMEOUT):
            cid = await manager.get_curr_conversation_id(identity[0])
        if (
            not isinstance(cid, str)
            or not 1 <= len(cid) <= 128
            or not cid.isprintable()
            or cid != cid.strip()
        ):
            return None
        result = Dialogue(cid, [], sync, identity, manager)
        return result if result._matches() else None
    except Exception:  # noqa: BLE001 - a selection failure must not fall back to another chat
        return None


async def selected_chat(sync) -> str | None:
    """Resolve the authorized selection without loading any message content."""
    result = await _selection(sync)
    return result.cid if result else None


async def recent_dialogue(sync, now: datetime, *, limit: int = 16) -> Dialogue | None:
    """Read only the explicitly enabled owner's current private conversation."""
    try:
        if type(limit) is not int or not 1 <= limit <= _MAX_TURNS or now.utcoffset() is None:
            return None
        async with asyncio.timeout(_TIMEOUT):
            result = await _selection(sync)
            if not result:
                return None
            umo = result._identity[0]
            conversation = await result._manager.get_conversation(umo, result.cid)
            # In AstrBot 4.30 the legacy lookup selects by cid alone. Its
            # user_id field holds the full UMO, not the platform sender ID.
            if (
                conversation is None
                or not result._matches()
                or conversation.cid != result.cid
                or conversation.user_id != umo
            ):
                return None
            if limit > 16:
                turns = await asyncio.to_thread(_turns, conversation, now.timestamp(), limit)
            else:
                turns = _turns(conversation, now.timestamp(), limit)
            result.turns.extend(turns)
            if result.turns and await result.current():
                return result
    except Exception:  # noqa: BLE001 - do not expose session IDs, history, or SDK details
        return None
    return None
