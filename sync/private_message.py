"""Normalize AstrBot private messages independently of the platform adapter."""


def _id(value):
    # Never infer a sender from the conversation ID or a display name.
    return str(value) if type(value) is int else value


def identity_issue(event, umo, owner):
    """Check the authenticated event envelope only, regardless of its content."""
    if getattr(event, "event_kind", None) != "message":
        return "不是用户发来的消息"
    if event.get_extra("_api_key_allow_admin_role") is not None:
        return "来自接口调用"
    if not event.is_private_chat() or event.get_group_id():
        return "需要使用私聊"
    if not umo or event.unified_msg_origin != umo:
        return "会话与绑定不一致"
    sender = _id(event.get_sender_id())
    if not sender:
        return "未收到发送者 ID"
    if not owner or sender != owner:
        return "发送者与绑定不一致"
    if _id(event.get_self_id()) == sender:
        return "机器人发出的消息"
    return ""


def direct_text(event) -> str:
    """Only this user's top-level text, without mentions, reply chains or attachment text."""
    get_parts = getattr(event, "get_messages", None)
    parts = get_parts() if callable(get_parts) else None
    if parts:
        # Don't fall back to a rendered transcript for a non-text chain. It may
        # include a quoted command, a forwarded message or a file name.
        return "".join(
            part.text
            for part in parts
            if getattr(part, "type", None) == "Plain"
            and isinstance(getattr(part, "text", None), str)
        ).strip()
    # Some adapters only populate the SDK's plain message field.
    read = getattr(event, "get_message_str", None)
    text = read() if callable(read) else getattr(event, "message_str", "")
    return text.strip() if isinstance(text, str) else ""
