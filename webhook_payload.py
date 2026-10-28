"""Webhook 请求体的纯数据校验与规范化逻辑。

该模块不依赖 AstrBot 运行时，便于用单元测试覆盖不可信的外部输入；只有通过
这里校验的数据才会在 ``main.py`` 中转换为 AstrBot ``MessageChain``。
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

DEFAULT_MAX_BASE64_IMAGE_MIB = 20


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
    image_base64: tuple[str, ...] = ()


def validate_webhook_payload(
    payload: Any,
    *,
    default_umo: str,
    allow_dynamic_target: bool,
    max_message_length: int,
    max_images: int,
    max_base64_image_mib: int = DEFAULT_MAX_BASE64_IMAGE_MIB,
) -> ValidatedWebhook:
    """校验外部输入，并返回仅包含安全、规范化字段的消息对象。

    默认使用入口配置中的 UMO，禁止调用方动态改变聊天目标，从而避免一个入口
    获得向任意 AstrBot 会话发消息的权限。
    """
    if not isinstance(payload, dict):
        raise PayloadValidationError("请求体必须是 JSON 对象")

    message = _extract_message(payload)
    image_urls = _extract_image_urls(payload, max_images=max_images)
    image_base64 = _extract_base64_images(
        payload,
        max_images=max_images - len(image_urls),
        max_image_bytes=max_base64_image_mib * 1024 * 1024,
    )

    if not message and not image_urls and not image_base64:
        raise PayloadValidationError("message、image_urls 和 image_base64 不能同时为空")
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
        image_base64=image_base64,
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


def _extract_base64_images(
    payload: dict[str, Any],
    *,
    max_images: int,
    max_image_bytes: int,
) -> tuple[str, ...]:
    """接收纯 Base64 或图片 Data URL，校验后交给 AstrBot 原生图片接口。"""
    value = payload.get("image_base64", [])
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise PayloadValidationError("image_base64 必须是字符串或字符串数组")
    if len(value) > max_images:
        raise PayloadValidationError(
            "image_urls 和 image_base64 的图片总数超过 max_images 限制",
            status_code=413,
        )

    images = []
    max_encoded_length = 4 * ((max_image_bytes + 2) // 3)
    size_error = f"单张 Base64 图片解码后不能超过 {max_image_bytes // (1024 * 1024)} MiB"
    for item in value:
        if not isinstance(item, str):
            raise PayloadValidationError("image_base64 中的每一项都必须是字符串")
        encoded = item.strip()
        if encoded.startswith("data:"):
            header, separator, encoded = encoded.partition(",")
            if (
                not separator
                or not header.startswith("data:image/")
                or not header.endswith(";base64")
                or not header[len("data:image/") : -len(";base64")]
            ):
                raise PayloadValidationError("image_base64 的 Data URL 必须是图片 Base64")
        # 在解码前限制长度，避免对明显超限的数据分配解码缓冲区。
        if len(encoded) > max_encoded_length:
            raise PayloadValidationError(size_error, status_code=413)
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise PayloadValidationError("image_base64 必须是有效的 Base64 编码") from exc
        if not decoded:
            raise PayloadValidationError("image_base64 图片内容不能为空")
        if len(decoded) > max_image_bytes:
            raise PayloadValidationError(size_error, status_code=413)
        images.append(encoded)
    return tuple(images)
