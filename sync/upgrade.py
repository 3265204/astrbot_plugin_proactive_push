"""Preserve this plugin's AstrBot KV records across the author change."""

import asyncio

_NAME = "astrbot_plugin_webhook_receiver"
_OLD = f"3265204 & codex & gangcaiyoule/{_NAME}"
_NEW = f"3265204/{_NAME}"
_DONE = "sync_author_migrated_v1"
_LOCK = asyncio.Lock()


async def migrate_author(plugin) -> None:
    """Run before member initialization. Let persistence errors abort startup for retry."""
    if getattr(plugin, "plugin_id", None) != _NEW:
        return

    from astrbot.core import sp

    async with _LOCK:
        # range_get_async flushes pending writes and reads committed rows. A failed
        # put can still appear in AstrBot's in-memory get_kv_data overlay.
        if await sp.range_get_async("plugin", _NEW, _DONE):
            return

        source = await sp.range_get_async("plugin", _OLD)
        if source:
            existing = {row.key for row in await sp.range_get_async("plugin", _NEW)}
            for row in source:
                if row.scope != "plugin" or row.scope_id != _OLD:
                    raise ValueError("插件旧数据的来源不匹配。")
                if row.key == _DONE or row.key in existing:
                    continue
                await plugin.put_kv_data(row.key, row.value["val"])

        # Always seal the import, including fresh installs. Never restore a
        # subsequently revoked credential from the untouched legacy scope.
        await plugin.put_kv_data(_DONE, True)
