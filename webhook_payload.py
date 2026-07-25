"""Webhook 请求体的纯数据校验与规范化逻辑。

该模块不依赖 AstrBot 运行时，便于用单元测试覆盖不可信的外部输入；只有通过
这里校验的数据才会在 ``main.py`` 中转换为 AstrBot ``MessageChain``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse


class PayloadValidationError(ValueError):
    """携带建议 HTTP 状态码的 Webhook 输入校验异常。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ValidatedWebhook:
    """经过校验、可安全交给 AstrBot 消息发送接口的数据。"""

    message: str
    image_urls: tuple[str, ...]
    target_umo: str


def validate_webhook_payload(
    payload: Any,
    *,
    default_umo: str,
    allow_dynamic_target: bool,
    max_message_length: int,
    max_images: int,
) -> ValidatedWebhook:
    """校验外部输入，并返回仅包含安全、规范化字段的消息对象。

    默认使用入口配置中的 UMO，禁止调用方动态改变聊天目标，从而避免一个入口
    获得向任意 AstrBot 会话发消息的权限。
    """
    if not isinstance(payload, dict):
        raise PayloadValidationError("请求体必须是 JSON 对象")

    message = _extract_message(payload)
    image_urls = _extract_image_urls(payload, max_images=max_images)

    if not message and not image_urls:
        raise PayloadValidationError("message 和 image_urls 不能同时为空")
    if len(message) > max_message_length:
        raise PayloadValidationError(
            f"message 超过最大长度 {max_message_length}",
            status_code=413,
        )

    requested_umo = payload.get("umo")
    if requested_umo is not None and not isinstance(requested_umo, str):
        raise PayloadValidationError("umo 必须是字符串")

    requested_umo = requested_umo.strip() if requested_umo else ""
    if requested_umo and not allow_dynamic_target:
        raise PayloadValidationError("当前配置不允许请求指定 umo", status_code=403)

    target_umo = default_umo.strip()
    if allow_dynamic_target and requested_umo:
        target_umo = requested_umo
    if not target_umo:
        raise PayloadValidationError(
            "未配置 target_umo，且请求中没有可用的 umo",
            status_code=503,
        )

    return ValidatedWebhook(
        message=message,
        image_urls=image_urls,
        target_umo=target_umo,
    )


def _extract_message(payload: dict[str, Any]) -> str:
    """按 message、text、content 的优先级提取常见文本字段。"""
    value = payload.get("message")
    if value is None:
        value = payload.get("text")
    if value is None:
        value = payload.get("content")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PayloadValidationError("message 必须是字符串")
    return value.strip()


def _extract_image_urls(
    payload: dict[str, Any],
    *,
    max_images: int,
) -> tuple[str, ...]:
    """校验图片数量与 URL 协议，拒绝本地文件等非网络资源。"""
    value = payload.get("image_urls", [])
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PayloadValidationError("image_urls 必须是字符串数组")
    if len(value) > max_images:
        raise PayloadValidationError(
            f"image_urls 最多允许 {max_images} 项",
            status_code=413,
        )

    image_urls: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise PayloadValidationError("image_urls 中的每一项都必须是字符串")
        url = item.strip()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise PayloadValidationError("image_urls 只允许有效的 http/https URL")
        image_urls.append(url)
    return tuple(image_urls)
