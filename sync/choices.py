"""Bounded SDK metadata for the authenticated Dashboard. Suggestions grant no access."""

import asyncio
import inspect
import re

_LIMIT = 40
_TIMEOUT = 0.3
_KINDS = {"FriendMessage": "私聊", "GroupMessage": "群聊", "OtherMessage": "其他"}
_SENSITIVE = re.compile(
    r"abk_|psync_|sk-[a-z0-9_-]{12,}|bearer\s|api_key:|://|(?:token|password|secret)=",
    re.IGNORECASE,
)


def _text(value, limit=255):
    if (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and value.isprintable()
        and value == value.strip()
        and not _SENSITIVE.search(value)
        and "<" not in value
        and ">" not in value
    ):
        return value
    return ""


def _uid(value):
    value = _text(str(value) if type(value) is int and value > 0 else value)
    return value if re.fullmatch(r"[\w!@.+%:/~-]+", value) else ""


def _parse(value, private):
    parts = _text(value, 512).split(":", 2)
    if len(parts) != 3:
        return None
    platform, kind, session = parts
    if not _uid(platform) or kind not in _KINDS or not _uid(session):
        return None
    if private and kind != "FriendMessage":
        return None
    return platform, kind, session


def _list(value):
    return value[:_LIMIT] if isinstance(value, (list, tuple)) else ()


async def _recent(context, private):
    manager = getattr(context, "conversations", None) or context.conversation_manager
    read = manager.get_filtered_conversations
    params = inspect.signature(read).parameters
    # Do not fall back to older APIs that would load the full history.
    if not inspect.iscoroutinefunction(read) or "include_history" not in params:
        return []
    options = {}
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        options.update(sort_by="updated_at", sort_order="desc")
        if private:
            options["message_types"] = ["FriendMessage"]
    rows, _ = await read(page=1, page_size=_LIMIT, include_history=False, **options)
    return [row.user_id for row in _list(rows) if isinstance(getattr(row, "user_id", None), str)]


async def _senders(context, private):
    # UmoSender records come from inbound events, independently of LLM conversations.
    get_db = context.get_db
    db = await (get_db() if inspect.iscoroutinefunction(get_db) else asyncio.to_thread(get_db))
    read = db.get_umo_senders
    if not inspect.iscoroutinefunction(read):
        return []
    options = {"limit": _LIMIT}
    if private and "search" in inspect.signature(read).parameters:
        options["search"] = ":FriendMessage:"
    return _list(await read(**options))


def _models(context):
    result = {}
    read = context.get_all_providers
    if inspect.iscoroutinefunction(read):
        return result
    for provider in _list(read()):
        try:
            if inspect.iscoroutinefunction(provider.meta):
                continue
            meta = provider.meta()
            kind = getattr(meta, "provider_type", "chat_completion")
            if getattr(kind, "value", kind) != "chat_completion":
                continue
            key = _text(meta.id)
            model = _text(getattr(meta, "model", None))
            if key:
                result[key] = f"{model}（{key}）" if model and key != model else key
        except Exception:  # noqa: BLE001, S112 - provider errors may include credentials
            continue
    return result


async def _optional(task, default):
    try:
        return await asyncio.wait_for(task, _TIMEOUT)
    except Exception:  # noqa: BLE001 - unavailable or older SDK, use configured values
        return default


def _targets(config):
    for row in _list(config.get("sources")):
        if isinstance(row, dict):
            yield from _list(row.get("target_umos"))


async def choices(sync, config, group):
    context = getattr(sync.star, "context", None)
    private = group == "chat"
    tasks = [_optional(_recent(context, private), []), _optional(_senders(context, private), [])]
    if group in ("mail", "proactive"):
        tasks.append(_optional(asyncio.to_thread(_models, context), {}))
    recent, records, *providers = await asyncio.gather(*tasks)
    models = providers[0] if providers else {}
    current = _text(
        config.get("proactive_provider_id" if group == "proactive" else "ai_summary_provider_id")
    )
    if group in ("mail", "proactive") and current:
        models.setdefault(current, current)

    sessions, users, owners = {}, {}, {}
    names, identities = {}, {}
    for record in records:
        if not isinstance(record, (list, tuple)) or len(record) != 2:
            continue
        sender, alias = record
        umo = getattr(sender, "umo", None)
        parsed = _parse(umo, private)
        if not parsed:
            continue
        platform, kind, _ = parsed
        if getattr(alias, "umo", None) != umo:
            alias = None
        name = _text(getattr(alias, "user_alias", None), 64) or _text(
            getattr(alias, "auto_name", None), 64
        )
        names[umo] = name
        if kind != "FriendMessage" or platform.casefold().startswith("webchat"):
            continue
        names[umo] = name or _text(getattr(sender, "sender_name", None), 64)
        uid = _uid(getattr(sender, "sender_id", None))
        creator = getattr(alias, "creator_sender_id", "")
        # A session identifier is not a sender ID. Suppress ambiguous mappings.
        if creator and _uid(creator) != uid:
            uid = ""
        if identities.setdefault(umo, uid) != uid:
            identities[umo] = ""

    current_sessions = (config.get("sync_owner_umo"), config.get("notify_umo"))
    for umo in (*current_sessions, *names, *recent, *_targets(config)):
        parsed = _parse(umo, private)
        if not parsed or umo in sessions:
            continue
        platform, kind, session = parsed
        name = names.get(umo)
        description = f"{platform} {_KINDS[kind]} {session}"
        sessions[umo] = f"{name}（{description}）" if name else description
        if len(sessions) >= _LIMIT:
            break
    if group != "webhook":
        for raw in (config.get("sync_owner_id"), *_list(config.get("admin_uids"))):
            if uid := _uid(raw):
                users[uid] = uid
        if sync.bound and sync.umo in sessions and _parse(sync.umo, True):
            identities[sync.umo] = _uid(sync.owner)
        for umo, label in sessions.items():
            uid = identities.get(umo)
            if not uid:
                continue
            name = names.get(umo)
            users[uid] = f"{name}（{uid}）" if name and name != uid else uid
            if private:
                if umo.split(":", 2)[2] != uid:
                    label += f" 发送者 {uid}"
                owners[umo] = {"umo": umo, "id": uid, "label": label}

    return {
        "sessions": [{"umo": key, "label": label} for key, label in sessions.items()],
        "models": [{"id": key, "label": label} for key, label in models.items()][:_LIMIT],
        "users": [{"id": key, "label": label} for key, label in users.items()][:_LIMIT],
        **({"owners": list(owners.values())} if private else {}),
    }
