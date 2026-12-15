"""One-shot model calls that follow the session's configured provider fallbacks."""

import asyncio


def _fallback_provider_ids(context, umo):
    getter = getattr(context, "get_config", None)
    if not callable(getter):
        return []
    try:
        config = getter(umo) or {}
    except Exception:  # noqa: BLE001 - missing configuration only disables fallback
        return []
    agent = config.get("agent") if isinstance(config, dict) else None
    conf = agent.get("config") if isinstance(agent, dict) else None
    model = conf.get("model") if isinstance(conf, dict) else None
    ids = model.get("fallback_provider_ids") if isinstance(model, dict) else None
    if not isinstance(ids, list):
        return []
    return [pid for pid in ids if isinstance(pid, str) and pid]


async def provider_ids(context, umo, provider_id=""):
    """Use an explicit provider alone, or the session provider then its configured fallbacks."""
    explicit = provider_id.strip() if isinstance(provider_id, str) else ""
    if explicit:
        return [explicit]
    primary = await context.get_current_chat_provider_id(umo=umo)
    if not primary:
        raise ValueError("未配置可用的对话模型。")
    candidates = [primary]
    for pid in _fallback_provider_ids(context, umo):
        if pid not in candidates:
            candidates.append(pid)
    return candidates


async def generate_with_fallback(context, umo, provider_id, timeout, **kwargs):
    """Try candidates in order on request errors, error responses or empty output."""
    last_error = None
    for candidate in await provider_ids(context, umo, provider_id):
        try:
            async with asyncio.timeout(timeout):
                response = await context.llm_generate(chat_provider_id=candidate, **kwargs)
            text = getattr(response, "completion_text", None)
            if (
                getattr(response, "role", "") == "err"
                or not isinstance(text, str)
                or not text.strip()
            ):
                raise ValueError("模型返回了空结果。")
            return response
        except Exception as exc:  # noqa: BLE001 - provider errors can include private inputs
            last_error = exc
            continue
    raise ValueError("所有候选模型均未返回结果。") from last_error
