"""Asynchronous client for the receiver's plugin endpoints, independent of AstrBot."""

import re
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

RECORD_SOURCES = ("messages", "wechat", "qq", "chat", "notifications", "browser")


def folded(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def valid_keyword(query: str) -> bool:
    return (
        isinstance(query, str)
        and 1 <= len(query) <= 120
        and bool(query.strip())
        and query.isprintable()
    )


class SyncError(Exception):
    """No response bodies, request parameters or credentials in error messages."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def check_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value):
        raise ValueError("标识无效。")
    return value


def validate_rules(rules: list[dict]) -> None:
    if not isinstance(rules, list) or len(rules) > 32:
        raise ValueError("请提供最多 32 条规则组成的数组。")
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict) or rule in rules[:i]:
            raise ValueError("每条规则必须是不同的对象。")
        if rule.get("action") not in ("expedite", "batch", "drop"):
            raise ValueError("未知动作。")
        when = rule.get("when")
        fields = {"when", "action"}
        if when == "text_contains":
            fields.add("value")
            value = rule.get("value")
            if not isinstance(value, str) or not 1 <= len(value) <= 64 or not value.strip():
                raise ValueError("匹配词须为 1 至 64 字的非空文本。")
        elif when not in ("direct_mention", "any"):
            raise ValueError("未知匹配条件。")
        if set(rule) != fields:
            raise ValueError("规则字段无效。")


def validate_notice(text: str, ttl_seconds: int) -> None:
    if not isinstance(text, str) or not text.strip() or len(text) > 1000:
        raise ValueError("请提供 1 至 1000 字的非空文本。")
    if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 604800:
        raise ValueError("有效期须为 60 至 604800 秒的整数。")


class SyncClient:
    """One token binds one personal scope. Use as an async context manager."""

    def __init__(self, base_url: str, token: str, *, transport=None):
        url = urlsplit(base_url)
        local = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or (not local and url.scheme != "https")
            or "\\" in base_url
            or any(c.isspace() for c in base_url)
        ):
            raise ValueError("请配置 HTTPS 接收器地址。本机回环测试可用 HTTP。")
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
            raise ValueError("请配置插件专用令牌。")
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/v1/plugin/",
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(35, connect=5),
            transport=transport,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.aclose()

    async def aclose(self):
        await self._http.aclose()

    async def _request(self, method, path, **kwargs):
        try:
            response = await self._http.request(method, path, **kwargs)
            if not response.is_success:
                raise SyncError(
                    f"接收器返回 HTTP {response.status_code}。", status_code=response.status_code
                )
            result = response.json()
            if not isinstance(result, dict):
                raise TypeError
            return result
        except httpx.HTTPError:
            raise SyncError("接收器连接失败，结果待核对。") from None
        except (ValueError, TypeError, RecursionError):
            raise SyncError("无法识别接收器响应。") from None

    async def _delivery(self, method, path, **kwargs):
        result = await self._request(method, path, **kwargs)
        try:
            check_id(result.get("delivery_id"))
        except ValueError:
            raise SyncError("无效投递 ID。") from None
        if result.get("kind") not in ("notice", "filter_set") or result.get("status") not in (
            "pending",
            "stored",
            "applied",
            "rejected",
            "expired",
            "superseded",
        ):
            raise SyncError("无效投递响应。")
        targets = result.get("targets", {})
        if (
            not isinstance(targets, dict)
            or len(targets) > 16
            or any(
                not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name)
                or state not in ("pending", "stored", "rejected", "expired")
                for name, state in targets.items()
            )
        ):
            raise SyncError("无效设备状态。")
        return result

    async def _publish(self, path, data, request_id):
        key = str(uuid4() if request_id is None else UUID(str(request_id)))
        return await self._delivery("POST", path, json=data, headers={"Idempotency-Key": key})

    async def notice(
        self, text: str, ttl_seconds: int = 3600, request_id=None, *, target: str | None = None
    ) -> dict:
        validate_notice(text, ttl_seconds)
        data = {"text": text, "ttl_seconds": ttl_seconds}
        if target is not None:
            data["target"] = check_id(target)
        # Older receivers reject the extra field. Never retry without it.
        result = await self._publish("notices", data, request_id)
        if target is not None and (
            result["kind"] != "notice" or result.get("targets") != {target: result["status"]}
        ):
            raise SyncError("无法确认收件设备，请核对投递结果。")
        return result

    async def filters(self, rules: list[dict], request_id=None) -> dict:
        validate_rules(rules)
        return await self._publish("filters", {"rules": rules}, request_id)

    async def delivery(self, delivery_id: str) -> dict:
        result = await self._delivery("GET", "deliveries/" + check_id(delivery_id))
        if result["delivery_id"] != delivery_id:
            raise SyncError("投递 ID 不匹配。")
        return result

    async def search(
        self, query: str, *, sources: list[str], days: int = 7, limit: int = 10
    ) -> list[dict]:
        # Always name the allowed sources. An omitted list can authorize more data.
        if (
            not valid_keyword(query)
            or type(days) is not int
            or not 1 <= days <= 30
            or type(limit) is not int
            or not 1 <= limit <= 20
            or not isinstance(sources, list)
            or any(source not in RECORD_SOURCES for source in sources)
            or len(set(sources)) != len(sources)
        ):
            raise ValueError("检索参数无效。")
        body = {"query": query, "sources": sources, "days": days, "limit": limit}
        result = await self._request("POST", "context/search", json=body)
        return self._records(result, sources, limit, query)

    async def compare(self, day: str, source: str) -> list[dict]:
        if day not in ("yesterday", "today") or source not in ("wechat", "qq", "chat"):
            raise ValueError("无法对照该来源或日期。")
        local = datetime.now().astimezone()
        body = {
            "source": source,
            "day": day,
            "utc_offset_minutes": int(local.utcoffset().total_seconds() // 60),
        }
        result = await self._request("POST", "context/compare", json=body)
        rows = self._records(result, ["browser", source], 10)
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        if day == "yesterday":
            start -= timedelta(days=1)
        end = start + timedelta(days=1)
        now = datetime.now().astimezone()
        previous = start
        pages = 0
        for row in rows:
            stamp = datetime.fromisoformat(row["time"])
            page = row["source"] == "browser"
            if (
                stamp < previous
                or stamp > now
                or (page and stamp >= end)
                or (not page and not pages)
            ):
                raise SyncError("接收器返回的对照时间无效。")
            previous = stamp
            pages += int(page)
        if pages > 5 or len(rows) - pages > 5:
            raise SyncError("对照记录过多。")
        return rows

    @staticmethod
    def _records(result, sources, limit, query=None):
        try:
            rows = result["items"]
            if set(result) != {"items"} or not isinstance(rows, list) or len(rows) > limit:
                raise ValueError
            for row in rows:
                if (
                    not isinstance(row, dict)
                    or set(row) != {"source", "device", "time", "text"}
                    or row["source"] not in sources
                    or not isinstance(row["text"], str)
                    or not 1 <= len(row["text"]) <= 240
                    or any(
                        c not in "\n\r\t" and unicodedata.category(c) in {"Cc", "Cf", "Cs"}
                        for c in row["text"]
                    )
                    or (query is not None and folded(query) not in folded(row["text"]))
                    or len(row["time"]) > 40
                    or datetime.fromisoformat(row["time"]).tzinfo is None
                ):
                    raise ValueError
                check_id(row["device"])
        except (ValueError, TypeError, KeyError):
            raise SyncError("接收器返回的检索记录无效。") from None
        return rows

    async def recent_pages(self) -> list[dict]:
        result = await self._request("GET", "browser/recent")
        try:
            rows = result["visits"]
            if not isinstance(rows, list) or len(rows) > 10:
                raise ValueError
            for row in rows:
                if (
                    not isinstance(row, dict)
                    or set(row) != {"host", "title", "time"}
                    or not re.fullmatch(r"[a-z0-9.-]{3,253}", row["host"])
                    or not isinstance(row["title"], str)
                    or not 1 <= len(row["title"]) <= 120
                    or not row["title"].isprintable()
                    or len(row["time"]) > 40
                    or datetime.fromisoformat(row["time"]).tzinfo is None
                ):
                    raise ValueError
        except (ValueError, TypeError, KeyError):
            raise SyncError("无效浏览记录。") from None
        return rows

    async def alerts(self, wait: int = 20) -> dict:
        if type(wait) is not int or not 0 <= wait <= 25:
            raise ValueError("长轮询等待时间须为 0 至 25 秒的整数。")
        result = await self._request("GET", "alerts", params={"wait": wait})
        try:
            if not isinstance(result["alerts"], list):
                raise TypeError
            for row in result["alerts"]:
                check_id(row["alert_id"])
                check_id(row["scope_id"])
                if not isinstance(row["text"], str) or not row["text"].strip():
                    raise ValueError
                if datetime.fromisoformat(row["time"]).tzinfo is None:
                    raise ValueError
        except (ValueError, TypeError, KeyError):
            raise SyncError("无效提醒响应。") from None
        return result

    async def ack(self, alert_id: str) -> dict:
        result = await self._request("POST", "alerts/" + check_id(alert_id) + "/ack")
        if result.get("ok") is not True:
            raise SyncError("提醒未确认。")
        return result
