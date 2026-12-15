"""Redacted dashboard views and validated updates to the existing AstrBot config."""

import hmac
import json
import re
from copy import deepcopy
from ipaddress import ip_address
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .discovery_search import valid_topic

_SCHEMA = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text(encoding="utf-8"))
PREDICTION_SOURCES = ("messages", "notifications", "wechat", "qq", "chat", "browser")
_GROUPS = {
    "webhook": "callback_base_url astrbot_api_key sources max_message_length max_images max_base64_image_mib",
    "mail": (
        "mail_accounts check_interval display_timezone display_timezone_custom admin_uids "
        "notify_umo mail_ai_filter mail_filter_prompt ai_summary ai_summary_provider_id "
        "inject_to_context blacklist_settings whitelist_settings max_body_length "
        "filter_body_length mail_context mail_context_accounts"
    ),
    "receiver": "sync_listen_host sync_listen_port sync_url sync_token",
    "proactive": (
        "proactive_enabled proactive_calendar proactive_mail proactive_device "
        "proactive_calendar_model proactive_calendar_digest "
        "proactive_provider_id proactive_prompt proactive_persona "
        "proactive_timezone proactive_lead proactive_digest "
        "proactive_chat_history proactive_predict proactive_predict_sources proactive_habits proactive_followup "
        "proactive_discover proactive_topics proactive_discover_chat "
        "proactive_discover_start proactive_discover_end proactive_discover_count"
    ),
    "chat": (
        "sync_owner_umo sync_owner_id sync_alerts sync_tasks sync_browser sync_context sync_search_tool "
        "sync_skip_confirmation sync_notices sync_filters sync_auto_filters sync_allow_drop "
        "sync_calendar_query sync_calendar_write"
    ),
}
_LIMITS = {
    "max_message_length": (1, 100000),
    "max_images": (0, 20),
    "max_base64_image_mib": (1, 100),
    "check_interval": (1, 525600),
    "max_body_length": (1, 1000000),
    "filter_body_length": (1, 1000000),
    "proactive_lead": (1, 180),
    "proactive_discover_count": (1, 1440),
}


class SettingsError(ValueError):
    """Only static administrator-facing messages may cross this boundary."""


def _require(ok, message="请检查设置字段和数据类型。"):
    if not ok:
        raise SettingsError(message)


def _default(spec):
    return spec.get("default", [] if spec["type"] == "template_list" else {})


def _template(spec):
    name, template = next(iter(spec["templates"].items()))
    return name, {k: v for k, v in template["items"].items() if k != "oauth_id"}


def _scalar(name, spec, value):
    kind = spec["type"]
    if kind == "bool":
        _require(type(value) is bool)
    elif kind == "int":
        _require(type(value) is int, "请填写整数。")
    elif kind == "list":
        _require(isinstance(value, list))
        for text in value:
            if name == "admin_uids" and type(text) is int:
                continue
            _require(isinstance(text, str) and text.isprintable(), "列表每项须为单行文本。")
    else:
        _require(kind in ("string", "text") and isinstance(value, str))
        _require(not re.search(r"[\x00\ud800-\udfff]", value), "文本包含无效字符。")


def _public(raw, fields):
    _require(isinstance(raw, dict))
    out = {}
    for name, spec in fields.items():
        value = raw.get(name, _default(spec))
        if spec.get("secret"):
            out[name] = bool(value)
        elif spec["type"] == "object":
            out[name] = _public(value, spec["items"])
        elif spec["type"] == "template_list":
            _require(isinstance(value, list))
            _, items = _template(spec)
            out[name] = [_public(row, items) | {"_index": i} for i, row in enumerate(value)]
        else:
            _scalar(name, spec, value)
            out[name] = deepcopy(value)
    return out


def _state(config, key, group):
    _require(isinstance(group, str) and group in _GROUPS, "未知的设置分组。")
    fields = {name: _SCHEMA[name] for name in _GROUPS[group].split()}
    raw = {name: config.get(name, _default(spec)) for name, spec in fields.items()}
    # Sign the private state too. A rotated secret must invalidate an open form.
    data = json.dumps([group, raw], sort_keys=True, separators=(",", ":")).encode()
    return fields, raw, hmac.digest(key, data, "sha256").hex()


def snapshot(config, key: bytes, group: str) -> dict:
    fields, raw, revision = _state(config, key, group)
    return {"revision": revision, "values": _public(raw, fields)}


def _umo(text, *, private=False):
    match = re.fullmatch(r"[^:\s]+:(FriendMessage|GroupMessage|OtherMessage):\S+", text)
    _require(match and (not private or match[1] == "FriendMessage"), "请填写完整的会话 UMO。")


def _host(name):
    if not name.isprintable() or re.search(r"\s", name):
        return False
    try:
        ip_address(name)
        return True
    except ValueError:
        try:
            ascii_name = name.encode("idna").decode()
        except UnicodeError:
            return False
        return len(ascii_name) <= 253 and all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
            for part in ascii_name.removesuffix(".").split(".")
        )


def _url(value, external):
    try:
        url = urlsplit(value)
        valid = (
            url.hostname
            and _host(url.hostname)
            and not url.netloc.endswith(":")
            and url.port != 0
            and url.username is None
            and not re.search(r"[\\?#\s]", value)
            and value.isprintable()
            and (
                url.scheme == "https"
                or (
                    url.scheme == "http"
                    and (not external or url.hostname in ("localhost", "127.0.0.1", "::1"))
                )
            )
            and (external or url.path in ("", "/"))
        )
    except ValueError:
        valid = False
    _require(valid, "请检查地址、端口和协议，远程接收器须使用 HTTPS。")


def _validate(name, spec, value):
    if spec["type"] == "int":
        low, high = _LIMITS.get(name, (1, 65535))
        _require(low <= value <= high, f"{spec['description']}须在 {low} 至 {high} 之间。")
    elif name == "sync_listen_host":
        if value.startswith("unix:"):
            path = PurePosixPath(value[5:])
            _require(
                path.is_absolute()
                and path.name
                and not value.startswith("unix://")
                and ".." not in path.parts
                and str(path) == value[5:]
                and value.isprintable(),
                "Unix 套接字须使用绝对路径。",
            )
        elif value.lower() != "localhost":
            _require(value.isprintable() and not re.search(r"\s", value), "请检查监听地址。")
            try:
                ip_address(value)
            except ValueError:
                raise SettingsError("监听地址须为 IP、localhost 或 unix:绝对路径。") from None
    elif name in ("callback_base_url", "sync_url") and value:
        _url(value, name == "sync_url")
    elif name in ("display_timezone", "display_timezone_custom") and value:
        _require(re.fullmatch(r"[\w+-]+(?:/[\w+-]+)*", value, re.ASCII), "请填写有效的时区名称。")
    elif name == "proactive_timezone":
        _require(re.fullmatch(r"[\w+-]+(?:/[\w+-]+)*", value, re.ASCII), "请填写有效的时区。")
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError, OSError):
            raise SettingsError("请填写有效的时区，例如 Asia/Shanghai。") from None
    elif name in ("proactive_digest", "proactive_discover_start", "proactive_discover_end"):
        _require(
            re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value), "请用 24 小时制填写时间。"
        )
    elif name == "proactive_topics":
        _require(
            len(value) <= 12
            and len({t.strip().casefold() for t in value}) == len(value)
            and all(valid_topic(t) for t in value),
            "最多填写 12 个不重复的公开话题，每个 2 至 36 字。请去掉链接、账号和私密信息。",
        )
    elif name == "proactive_prompt":
        _require(len(value) <= 1000, "提醒偏好最多 1000 字。")
    elif name == "proactive_predict_sources":
        _require(
            len(set(value)) == len(value) and set(value).issubset(PREDICTION_SOURCES),
            "请核对下一步建议的数据来源。",
        )
    elif name == "proactive_provider_id":
        _require(len(value) <= 256 and (not value or value.isprintable()), "请检查模型 ID。")
    elif name == "astrbot_api_key" and value:
        _require(re.fullmatch(r"abk_[A-Za-z0-9_-]{32,}", value), "请填写完整的 AstrBot API Key。")
    elif name in ("sync_token", "webhook_token") and value:
        _require(re.fullmatch(r"[!-~]+", value), "令牌不能包含空白或非英文符号。")
    elif name in ("sync_owner_umo", "notify_umo") and value:
        _umo(value, private=name == "sync_owner_umo")
    elif name == "sync_owner_id" and value:
        _require(value.isprintable() and not re.search(r"\s", value), "请检查发送者 ID。")
    elif name == "target_umos":
        for umo in value:
            _umo(umo)


def _mail_auth(old, row, submitted):
    # SMTP falls back to the IMAP password. Clearing a separate SMTP password
    # must not silently send a previously private password to a different host.
    def moved(*keys):
        return any(old.get(k) != row.get(k) for k in keys)

    if row.get("password") and moved("email", "imap_server", "imap_port", "use_ssl"):
        _require(
            isinstance(submitted.get("password"), str), "邮箱或 IMAP 连接已更改，请重新填写密码。"
        )
    smtp = "smtp_password" if row.get("smtp_password") else "password"
    fallback = smtp == "password" and old.get("smtp_password")
    if (
        row.get("smtp_server")
        and row.get(smtp)
        and (fallback or moved("email", "smtp_server", "smtp_port", "smtp_use_ssl"))
    ):
        _require(
            isinstance(submitted.get(smtp), str),
            "SMTP 登录信息已更改，请重填发信密码或要复用的邮箱密码。",
        )


def _rows(old, values, spec):
    _require(isinstance(old, list) and isinstance(values, list))
    template, fields = _template(spec)
    seen, names, result = set(), set(), []
    for entry in values:
        _require(isinstance(entry, dict))
        data = entry.copy()
        if "_index" in data:
            i = data.pop("_index")
            _require(
                type(i) is int and 0 <= i < len(old) and i not in seen,
                "条目索引无效，请刷新后重试。",
            )
            seen.add(i)
            base = old[i]
            _require(isinstance(base, dict))
        else:
            base = {k: deepcopy(_default(v)) for k, v in fields.items()}
            base["__template_key"] = template
        updates = _changes(base, fields, data)
        _require("oauth_provider" not in updates, "请通过邮箱服务商授权。")
        if base.get("oauth_provider") or base.get("oauth_id"):
            _require(updates.keys() <= {"name"}, "已授权邮箱仅可更改备注。")
        row = base | updates
        if template == "imap_account":
            _mail_auth(base, row, data)
        result.append(row)
    # Incomplete legacy entries must not block changes to unrelated settings.
    if result == old:
        return result
    for row in result:
        if template == "webhook_source":
            name = row.get("source_id", "")
            _require(
                re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) and name not in names,
                "入口 ID 需唯一，由 1 至 64 位字母、数字、下划线或短横线组成。",
            )
        else:
            name = row.get("email", "").casefold()
            _require(
                re.fullmatch(r"[^@\s]+@[^@\s]+", name) and name not in names,
                "请填写完整且不重复的邮箱地址。",
            )
            _require(
                _host(row.get("imap_server", ""))
                and (not row.get("smtp_server") or _host(row["smtp_server"])),
                "请填写有效的邮件服务器主机名或 IP 地址。",
            )
        names.add(name)
    return result


def _changes(old, fields, submitted):
    _require(isinstance(submitted, dict) and submitted.keys() <= fields.keys())
    updates = {}
    for name, value in submitted.items():
        spec = fields[name]
        original = old.get(name, _default(spec))
        if spec.get("secret") and type(value) is bool:
            continue
        if spec["type"] == "object":
            _require(isinstance(original, dict))
            value = original | _changes(original, spec["items"], value)
        elif spec["type"] == "template_list":
            value = _rows(original, value, spec)
        else:
            _scalar(name, spec, value)
        if original != value:
            _validate(name, spec, value)
            updates[name] = deepcopy(value)
    return updates


def minute_of_day(clock):
    hour, minute = map(int, clock.split(":"))
    return hour * 60 + minute


def discover_span(start, end):
    return (minute_of_day(end) - minute_of_day(start)) % 1440 or 1440


def prepare(config, key: bytes, group: str, revision: str, values: dict) -> dict:
    fields, raw, current = _state(config, key, group)
    _require(
        isinstance(revision, str) and revision.isascii() and hmac.compare_digest(revision, current),
        "设置已变更，请刷新后重试。",
    )
    changes = _changes(raw, fields, values)
    merged = raw | changes
    if group == "chat" and merged["sync_calendar_write"] and not merged["sync_calendar_query"]:
        _require(not changes.get("sync_calendar_write"), "请先允许模型按需查日历。")
        changes["sync_calendar_write"] = False
    if group == "proactive":
        span = discover_span(merged["proactive_discover_start"], merged["proactive_discover_end"])
        _require(merged["proactive_discover_count"] <= span, "抽奖次数不能超过分享时段内的分钟数。")
    if group == "proactive" and merged["proactive_enabled"]:
        if merged["proactive_discover"]:
            _require(
                merged["proactive_topics"]
                or merged["proactive_discover_chat"]
                or merged["proactive_chat_history"],
                "请填写公开话题、启用本地匹配或允许参考 AstrBot 当前私聊。",
            )
        predicting = merged["proactive_predict"]
        selected = merged["proactive_predict_sources"]
        if predicting:
            _require(
                selected
                or merged["proactive_mail"]
                or merged["proactive_device"]
                or merged["proactive_chat_history"],
                "下一步建议需要近期活动，请选择当前私聊、设备记录、邮件或设备加急提醒。",
            )
            _require(not merged["proactive_habits"] or selected, "分析习惯需选择至少一种记录来源。")
        _require(
            predicting
            or merged["proactive_discover"]
            or any(merged[k] for k in ("proactive_calendar", "proactive_mail", "proactive_device")),
            "请至少选择一个提醒来源。",
        )
    if group == "receiver" and ("sync_url" in changes or "sync_token" in changes):
        _require(
            bool(merged["sync_url"]) == bool(merged["sync_token"]),
            "独立接收器地址和令牌须同时填写或清空。",
        )
        _require(
            not merged["sync_token"]
            or "sync_url" not in changes
            or isinstance(values.get("sync_token"), str),
            "接收器地址已更改，请重新填写插件令牌。",
        )
    if group == "mail" and (
        changes.get("mail_context") or {"mail_context_accounts", "mail_accounts"} & changes.keys()
    ):
        selected = merged["mail_context_accounts"]
        accounts = [row.get("email") for row in merged["mail_accounts"] if row.get("imap_server")]
        _require(
            len(selected) <= 3
            and len(set(selected)) == len(selected)
            and all(accounts.count(email) == 1 for email in selected),
            "邮件检索最多选择 3 个已配置且不重复的邮箱。",
        )
    return changes
