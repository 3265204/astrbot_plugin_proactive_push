"""AstrBot 多入口 Webhook 接收插件。

本模块遵循以下规范，开发者进行二次开发时应满足下列规范：

- 使用 ``@register`` 声明插件元信息；
- 通过 ``Star`` 获取 ``Context`` 和插件配置；
- 使用 ``Context.register_web_api`` 注册扩展路由；
- 使用 ``json_response`` / ``error_response`` 返回统一的 Web API 响应；
- 使用 ``Context.send_message`` 按 UMO 主动向聊天会话发送消息。
"""

from __future__ import annotations

import re
from hmac import compare_digest
from uuid import uuid4

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import MessageChain
from astrbot.api.star import Context, Star, register
from astrbot.api.web import error_response, json_response, request

from .webhook_payload import (
    PayloadValidationError,
    validate_webhook_payload,
)

PLUGIN_NAME = "astrbot_plugin_webhook_receiver"
PLUGIN_VERSION = "1.0.0"

# AstrBot 当前生成的完整开发者 API Key 为 ``abk_`` 加一段较长的字符串
# URL-safe 随机字符；管理列表中的 12 位内容只是 key_prefix，不能用于鉴权
ASTRBOT_API_KEY_PATTERN = re.compile(r"abk_[A-Za-z0-9_-]{32,}")


@register(
    PLUGIN_NAME,
    "3265204 & Codex",
    "提供多个独立 Webhook 入口并向 AstrBot 会话主动推送消息",
    PLUGIN_VERSION,
)
class WebhookReceiverPlugin(Star):
    """接收外部 Webhook，并按入口配置推送到指定 AstrBot 会话。"""

    def __init__(self, context: Context, config: AstrBotConfig):
        """保存 AstrBot 注入的上下文与配置，并注册插件扩展路由。"""
        super().__init__(context)
        self.config = config

        # 扩展路由最终由 AstrBot 挂载到：
        # /api/v1/plugins/extensions/<插件名>/<下方路径>
        context.register_web_api(
            f"/{PLUGIN_NAME}/push/<source_id>",
            self.push,
            ["POST"],
            "通过指定来源入口接收 Webhook 并推送消息",
        )
        context.register_web_api(
            f"/{PLUGIN_NAME}/health",
            self.health,
            ["GET"],
            "检查 Webhook 插件状态",
        )
        context.register_web_api(
            f"/{PLUGIN_NAME}/endpoints",
            self.endpoints,
            ["GET"],
            "列出已配置的 Webhook 入口",
        )

    async def health(self):
        """返回非敏感状态；不暴露 API Key、Token 或聊天 UMO。"""
        sources = self._sources()
        enabled_sources = [source for source in sources if source["enabled"]]
        return json_response(
            {
                "ok": True,
                "plugin": PLUGIN_NAME,
                "source_count": len(sources),
                "enabled_source_count": len(enabled_sources),
            }
        )

    async def endpoints(self):
        """向插件管理 Page 返回管理员可复制的调用参数。

        AstrBot 会为扩展 API 设置 ``request.username``。这里只允许 Dashboard
        登录用户查看，防止持有任意 API Key 的调用方枚举其他入口的 Token。
        """
        username = request.username or ""
        if not username or username.startswith("api_key:"):
            return error_response(
                "该接口仅允许已登录的 AstrBot 管理员访问",
                status_code=403,
            )

        base_url = self._config_text("callback_base_url").rstrip("/")
        astrbot_api_key = self._config_text("astrbot_api_key")
        api_key_ready = self._is_complete_astrbot_api_key(astrbot_api_key)
        endpoint_items = []

        for source in self._sources():
            source_id = source["source_id"]
            path = f"/api/v1/plugins/extensions/{PLUGIN_NAME}/push/{source_id}"
            endpoint_items.append(
                {
                    "source_id": source_id,
                    "enabled": source["enabled"],
                    "target_umo": source["target_umo"],
                    "url": f"{base_url}{path}" if base_url else path,
                    "headers": {
                        "Content-Type": "application/json",
                        "X-API-Key": (
                            astrbot_api_key
                            if api_key_ready
                            else "<请填写创建时显示的完整 AstrBot API Key>"
                        ),
                        "X-Webhook-Token": (
                            source["webhook_token"]
                            or "<请先配置该入口的 Webhook Token>"
                        ),
                    },
                    "header_lines": "\n".join(
                        (
                            "X-API-Key: "
                            + (
                                astrbot_api_key
                                if api_key_ready
                                else "<请填写创建时显示的完整 AstrBot API Key>"
                            ),
                            "X-Webhook-Token: "
                            + (
                                source["webhook_token"]
                                or "<请先配置该入口的 Webhook Token>"
                            ),
                        )
                    ),
                    "body_template": ('{"message":"{title}\\n{content}\\n{time}"}'),
                    "plain_body_template": "{title}\n{content}\n{time}",
                    "configured": bool(
                        source_id
                        and source["target_umo"]
                        and source["webhook_token"]
                        and api_key_ready
                        and base_url
                    ),
                }
            )

        return json_response(
            {
                "ok": True,
                "base_url_configured": bool(base_url),
                "api_key_configured": api_key_ready,
                "api_key_invalid": bool(astrbot_api_key and not api_key_ready),
                "endpoints": endpoint_items,
            }
        )

    async def push(self, source_id: str):
        """校验入口 Token 和消息体，再主动推送到 AstrBot 会话。

        ``X-API-Key`` 及其 ``plugin`` scope 由 AstrBot 在进入本处理器前校验；
        本处理器继续校验每个来源独立的 ``X-Webhook-Token``，形成两层鉴权。
        """
        request_id = uuid4().hex
        source = self._find_source(source_id)

        if source is None:
            return error_response("Webhook 入口不存在", status_code=404)
        if not source["enabled"]:
            return error_response("Webhook 入口已停用", status_code=403)

        configured_token = source["webhook_token"]

        if not configured_token or not source["target_umo"]:
            return error_response(
                "Webhook 入口尚未完整配置",
                status_code=503,
            )

        provided_token = (request.headers.get("x-webhook-token") or "").strip()

        # 使用恒定时间比较，降低通过响应耗时推测 Token 的风险。
        if not provided_token or not compare_digest(
            provided_token,
            configured_token,
        ):
            logger.warning(
                "Webhook rejected: invalid token (request_id=%s, source=%s, client=%s)",
                request_id,
                source_id,
                request.client_host,
            )
            return error_response("Webhook token 无效", status_code=401)

        try:
            payload = await self._read_payload()
        except UnicodeDecodeError:
            return error_response("请求体必须使用 UTF-8 编码", status_code=400)

        try:
            webhook = validate_webhook_payload(
                payload,
                default_umo=source["target_umo"],
                allow_dynamic_target=False,
                max_message_length=self._config_int(
                    "max_message_length",
                    default=4000,
                    minimum=1,
                    maximum=100_000,
                ),
                max_images=self._config_int(
                    "max_images",
                    default=5,
                    minimum=0,
                    maximum=20,
                ),
            )
        except PayloadValidationError as exc:
            return error_response(exc.message, status_code=exc.status_code)

        chain = MessageChain()

        # MessageChain 是 AstrBot 的标准消息容器；按“文本、图片、渲染模式”
        # 组装后，统一交给 Context.send_message 主动发送。
        if webhook.message:
            chain.message(f"{source['message_prefix']}{webhook.message}")
        for image_url in webhook.image_urls:
            chain.url_image(image_url)
        chain.use_markdown(source["use_markdown"])

        try:
            sent = await self.context.send_message(webhook.target_umo, chain)
        except ValueError:
            logger.warning(
                "Webhook target UMO is invalid (request_id=%s, source=%s, umo=%s)",
                request_id,
                source_id,
                webhook.target_umo,
            )
            return error_response("target_umo 格式无效", status_code=400)
        # 不同 AstrBot 平台适配器可能抛出各自的异常类型。扩展 API 边界统一
        # 捕获、记录并转换为 HTTP 502，避免单次推送导致插件处理器崩溃。
        except Exception:  # noqa: BLE001
            logger.exception(
                "Webhook message delivery failed (request_id=%s, source=%s, umo=%s)",
                request_id,
                source_id,
                webhook.target_umo,
            )
            return error_response(
                "消息推送失败，请检查 AstrBot 日志",
                status_code=502,
            )

        if not sent:
            logger.warning(
                "Webhook target platform was not found "
                "(request_id=%s, source=%s, umo=%s)",
                request_id,
                source_id,
                webhook.target_umo,
            )
            return error_response(
                "找不到 target_umo 对应的平台实例",
                status_code=404,
            )

        logger.info(
            "Webhook message delivered (request_id=%s, source=%s, umo=%s, images=%d)",
            request_id,
            source_id,
            webhook.target_umo,
            len(webhook.image_urls),
        )
        return json_response(
            {
                "ok": True,
                "request_id": request_id,
                "source_id": source_id,
                "target_umo": webhook.target_umo,
            }
        )

    async def _read_payload(self):
        """兼容 JSON 对象、JSON 字符串和 UTF-8 纯文本请求体，以满足一些特殊的客户端诸如MAA的项目规范。"""
        payload = await request.json(default=None)
        if isinstance(payload, str):
            return {"message": payload}
        if payload is not None:
            return payload

        raw_body = await request.body()
        text = raw_body.decode("utf-8").strip()
        return {"message": text} if text else None

    def _sources(self) -> list[dict]:
        """读取并规范化 template_list，只保留 ID 合法且不重复的入口。"""
        value = self.config.get("sources", [])
        if not isinstance(value, list):
            return []

        sources = []
        seen_ids = set()
        for item in value:
            if not isinstance(item, dict):
                continue

            source_id = self._dict_text(item, "source_id")
            if (
                not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source_id)
                or source_id in seen_ids
            ):
                continue
            seen_ids.add(source_id)

            prefix_value = item.get("message_prefix", "")
            sources.append(
                {
                    "source_id": source_id,
                    "enabled": bool(item.get("enabled", True)),
                    "target_umo": self._dict_text(item, "target_umo"),
                    "webhook_token": self._dict_text(
                        item,
                        "webhook_token",
                    ),
                    "message_prefix": (
                        prefix_value if isinstance(prefix_value, str) else ""
                    ),
                    "use_markdown": bool(item.get("use_markdown", False)),
                }
            )
        return sources

    def _find_source(self, source_id: str) -> dict | None:
        """按 URL 中的来源 ID 查找已规范化的入口配置。"""
        for source in self._sources():
            if source["source_id"] == source_id:
                return source
        return None

    @staticmethod
    def _dict_text(value: dict, key: str) -> str:
        """安全读取 template_list 字典中的字符串字段。"""
        item = value.get(key, "")
        return item.strip() if isinstance(item, str) else ""

    def _config_text(self, key: str) -> str:
        """安全读取 AstrBotConfig 中的字符串字段。"""
        value = self.config.get(key, "")
        return value.strip() if isinstance(value, str) else ""

    @staticmethod
    def _is_complete_astrbot_api_key(value: str) -> bool:
        """判断配置值是否像完整 Key，而不是管理列表显示的 12 位前缀。"""
        return bool(ASTRBOT_API_KEY_PATTERN.fullmatch(value))

    def _config_int(
        self,
        key: str,
        *,
        default: int,
        minimum: int,
        maximum: int,
    ) -> int:
        """读取整数配置，并限制在插件声明的安全范围内。"""
        value = self.config.get(key, default)
        if isinstance(value, bool):
            return default
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(minimum, min(parsed, maximum))
