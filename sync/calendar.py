"""Google Calendar grants and primary calendar reads for background reminders."""

import time
from datetime import UTC, date, datetime, timedelta
from fnmatch import fnmatchcase
from typing import ClassVar
from urllib.parse import urlsplit
from urllib.request import proxy_bypass_environment
from zoneinfo import ZoneInfo

import httpx

from ..mail import providers
from ..mail.oauth import CALENDAR_GRANT, AuthorizationFlows, MailError

CALLBACK = "/v1/calendar/oauth/google"
_API = "https://www.googleapis.com/calendar/v3/"
_EVENTS = _API + "calendars/primary/events"
_CALENDARS = _API + "users/me/calendarList"
_OPS = {
    "calendar_get": set(),
    "calendar_start": set(),
    "calendar_status": {"ticket"},
    "calendar_confirm": {"ticket"},
    "calendar_remove": set(),
}


def _proxy(star, url):
    # Use only the host application's explicit outbound policy. The three Google
    # endpoints can have different bypass rules, independent of the inbound proxy.
    get_config = getattr(getattr(star, "context", None), "get_config", None)
    if not callable(get_config):
        return None
    config = get_config()
    proxy = (config.get("http_proxy") or "").strip()
    if not proxy:
        return None
    host = urlsplit(url).hostname
    bypass = config.get("no_proxy") or []
    if isinstance(bypass, str):
        bypass = bypass.split(",")
    rules = [s.strip().lower() for s in bypass if isinstance(s, str) and s.strip()]
    if proxy_bypass_environment(host, {"no": ",".join(rules)}) or any(
        fnmatchcase(host, rule) for rule in rules
    ):
        return None
    return proxy


def _api_failure(response):
    # Google reports both legacy errors[].reason and ErrorInfo in details[].
    try:
        data = response.json()
    except ValueError:
        data = None
    error = data.get("error") if isinstance(data, dict) else None
    reasons = set()
    if isinstance(error, dict):
        for key in ("errors", "details"):
            rows = error.get(key)
            if isinstance(rows, list):
                reasons.update(
                    row["reason"]
                    for row in rows
                    if isinstance(row, dict) and isinstance(row.get("reason"), str)
                )
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED"}:
        return "api_disabled"
    if reasons & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        return "api_permission"
    if response.status_code == 429 or reasons & {
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "quotaExceeded",
        "RATE_LIMIT_EXCEEDED",
    }:
        return "api_rate_limit"
    if response.status_code == 403:
        return "api_denied"
    return "api_error"


async def _page(client, token, params, url=_EVENTS):
    if not url.startswith(_API):
        raise ValueError
    response = await client.get(url, headers={"Authorization": f"Bearer {token}"}, params=params)
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict) or "error" in result:
        raise ValueError
    return result


def _instant(value, tz, all_day):
    if all_day:
        return datetime.combine(date.fromisoformat(value["date"]), datetime.min.time(), tz)
    instant = datetime.fromisoformat(value["dateTime"])
    if instant.tzinfo is None:
        instant = instant.replace(
            tzinfo=ZoneInfo(value["timeZone"]) if value.get("timeZone") else tz
        )
    return instant.astimezone(tz)


def _event(row, lower, upper, tz):
    all_day = "date" in row["start"]
    start = _instant(row["start"], tz, all_day)
    end = _instant(row["end"], tz, all_day)
    # Use instants for comparisons, even across the repeated hour at the end of DST.
    if (
        start.timestamp() >= upper
        or end.timestamp() <= lower
        or end.timestamp() <= start.timestamp()
    ):
        return None
    title = " ".join((row.get("summary") or "").split())
    title = "".join(c for c in title if c.isprintable())
    return {
        "id": row["id"],
        "title": title or "（无标题）",
        "start": start,
        "end": end,
        "all_day": all_day,
    }


async def _list_events(client, token, now, until, tz, *, url=_EVENTS, with_etag=False):
    # Google tests date-only events against the calendar's own time zone, even when
    # timeZone is set. Cover UTC+14 through UTC-12, then filter in the selected zone.
    local_min, local_max = now.astimezone(tz), until.astimezone(tz)
    fields = "id,status,summary,start,end" + (",etag" if with_etag else "")
    params = {
        "timeMin": (local_min.replace(tzinfo=UTC) - timedelta(hours=14)).isoformat(),
        "timeMax": (local_max.replace(tzinfo=UTC) + timedelta(hours=12, seconds=1)).isoformat(),
        "timeZone": str(tz),
        "singleEvents": "true",
        "orderBy": "startTime",
        "showDeleted": "false",
        "maxResults": 500,
        "fields": f"nextPageToken,items({fields})",
    }
    lower, upper = now.timestamp(), until.timestamp()
    items, pages = {}, set()
    while True:
        page = await _page(client, token, params, url)
        rows = page.get("items", [])
        if not isinstance(rows, list):
            raise TypeError
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                continue
            # Each expanded occurrence has its own id. A cancelled instance can lack dates.
            key = row["id"]
            items.pop(key, None)
            if row.get("status") == "cancelled":
                continue
            try:
                item = _event(row, lower, upper, tz)
            except (AttributeError, ValueError, TypeError, KeyError, OverflowError):
                continue
            if item:
                if with_etag:
                    item["etag"] = row.get("etag", "")
                items[key] = item
        cursor = page.get("nextPageToken")
        if not cursor:
            return sorted(items.values(), key=lambda event: event["start"].timestamp())
        if not isinstance(cursor, str) or cursor in pages or len(pages) >= 100:
            raise MailError("Google 日历分页异常，请缩小查询范围后重试。")
        pages.add(cursor)
        params["pageToken"] = cursor


class CalendarService(AuthorizationFlows):
    _label = "Google 日历"
    _failure = "未能完成日历授权，请从管理中心重新登录 Google。"
    _messages: ClassVar[dict[str, str]] = {
        "unknown": _failure,
        "callback": "登录回调中没有有效的授权码。请从管理中心重新登录 Google。",
        "app_changed": "登录期间 Google 应用配置已变更。请重新登录。",
        "access_denied": "Google 未批准本次授权。请重新登录并确认所选日历权限。",
        "invalid_client": "Google 未接受应用凭据。请核对同一个 Web 应用的 Client ID 和 Client Secret。",
        "invalid_grant": "Google 未接受本次授权码。请从管理中心重新登录，不要刷新或复用授权链接。",
        "redirect_uri_mismatch": "回调地址不匹配。请将管理中心显示的地址完整登记到 Google Cloud。",
        "missing_scope": "未取得所需的日历权限。请重新登录，并勾选本次申请的全部日历权限。",
        "extra_scope": "Google 返回了额外的访问权限。请用单独的 Google Web 应用仅授予本次申请的权限。",
        "no_refresh_token": "未取得离线访问权限。请从管理中心重新登录并同意授权。",
        "identity": "Google 身份验证失败。请核对服务器时间并重新登录。",
        "service": "Google 授权服务暂时不可用，请稍后重新登录。",
        "token": "无法取得有效的 Google 访问令牌。请检查应用凭据并重新登录。",
        "network": "AstrBot 服务器无法连接 Google。请检查服务器的出站网络或 AstrBot HTTP 代理。",
        "proxy": "无法使用 AstrBot 的 HTTP 代理。请检查代理地址和协议。",
        "api_disabled": "Google 返回日历服务未启用。请在创建 OAuth 客户端的项目中启用 Google Calendar API，稍后重新登录。",
        "api_permission": "Google Calendar API 提示权限不足。请重新登录并确认所选日历权限。",
        "api_rate_limit": "Google Calendar API 已达到请求或配额限制。请稍后重试。",
        "api_denied": "Google 拒绝访问日历。请检查账号的日历访问权限及组织策略。",
        "api_error": "已取得 Google 授权，但未能验证日历访问权限。请稍后重试。",
    }

    def __init__(self, star):
        super().__init__(star)
        self._epoch = 0

    def reset(self):
        super().reset()
        self._epoch += 1

    def _oauth_client(self, url):
        try:
            return httpx.AsyncClient(
                timeout=15, trust_env=False, follow_redirects=False, proxy=_proxy(self.star, url)
            )
        except (ImportError, ValueError, httpx.InvalidURL):
            raise providers.CalendarAuthError("proxy") from None

    async def _verify(self, provider, email, token):
        # Check that Calendar API is enabled without downloading any event content.
        try:
            async with self._oauth_client(_EVENTS) as client:
                params = {"fields": "kind", "maxResults": 1}
                result = await _page(client, token, params)
                if result.get("kind") != "calendar#events":
                    raise ValueError
                if provider == providers.CALENDAR_MANAGE:
                    result = await _page(client, token, params, _CALENDARS)
                    if result.get("kind") != "calendar#calendarList":
                        raise ValueError
        except httpx.HTTPStatusError as exc:
            raise providers.CalendarAuthError(_api_failure(exc.response)) from None
        except httpx.RequestError:
            raise providers.CalendarAuthError("network") from None
        except providers.CalendarAuthError:
            raise
        except (TypeError, ValueError):
            raise providers.CalendarAuthError("api_error") from None

    async def _grant(self):
        return await self.star.get_kv_data(CALENDAR_GRANT, {}) or {}

    async def connected_email(self):
        return (await self._grant()).get("email", "")

    async def can_manage(self) -> bool:
        return (await self._grant()).get("manage") is True

    async def action(self, user, op, data, origin):
        manage = op == "calendar_start" and data == {"access": "manage"}
        if (
            not isinstance(user, str)
            or not user.strip()
            or user.lower().startswith("api_key:")
            or not isinstance(data, dict)
            or not isinstance(op, str)
            or (not manage and _OPS.get(op) != set(data))
        ):
            raise MailError("请检查日历授权请求。")
        try:
            async with self._lock:
                return await self._action(user, op, data.get("ticket"), origin, manage=manage)
        except MailError:
            raise
        except Exception:  # noqa: BLE001 - do not expose OAuth or storage diagnostics
            raise MailError("日历授权操作失败，请检查应用配置后重试。") from None

    async def _action(self, user, op, ticket, origin, *, manage=False):
        if op == "calendar_remove":
            await self.star.put_kv_data(CALENDAR_GRANT, {})
            self.reset()
            return {"ok": True}
        if op == "calendar_status":
            return self.status(user, ticket)

        app = await self._app(providers.CALENDAR)
        client_id = app.get("client_id", "")
        configured = bool(client_id and app.get("client_secret"))
        uri = origin.rstrip("/") + CALLBACK if origin and origin.startswith("https://") else ""
        if op == "calendar_get":
            stored = await self._grant()
            return {
                "email": stored.get("email", ""),
                "manage": stored.get("manage") is True,
                "configured": configured,
                "redirect_uri": uri,
                "client_id": client_id,
            }
        if not uri:
            raise MailError("请先启用带 HTTPS 地址的内置接收器。")
        if not configured:
            raise MailError("请先配置 Google 授权应用。")
        if op == "calendar_start":
            provider = providers.CALENDAR_MANAGE if manage else providers.CALENDAR
            return self._begin(user, provider, client_id, uri)
        if self.status(user, ticket)["status"] != "ready":
            raise MailError("请重新授权 Google 日历。")
        flow = self.pending.pop(ticket)
        if flow.client_id != client_id or flow.uri != uri:
            raise MailError("授权应用或回调地址已更改，请重新授权日历。")
        grant = flow.grant
        stored = {
            "client_id": client_id,
            "email": grant["email"],
            "refresh_token": grant["refresh_token"],
        }
        if flow.provider == providers.CALENDAR_MANAGE:
            stored["manage"] = True
        await self.star.put_kv_data(CALENDAR_GRANT, stored)
        self.reset()
        self._remember((client_id, grant["email"], flow.provider), grant)
        return {"ok": True}

    async def _token(self, epoch, rejected=None):
        async with self._lock:
            app = await self._app(providers.CALENDAR)
            stored = await self._grant()
            if not stored:
                raise MailError("请先连接 Google 日历。")
            if epoch != self._epoch or not app or stored["client_id"] != app["client_id"]:
                raise MailError("日历连接已变更，请检查授权。")
            provider = (
                providers.CALENDAR_MANAGE if stored.get("manage") is True else providers.CALENDAR
            )
            key = (stored["client_id"], stored["email"], provider)
            deadline, token = self._tokens.get(key, (0, None))
            if deadline > time.monotonic() and token != rejected:
                return token
            grant = await providers.refresh(
                provider,
                app["client_id"],
                app["client_secret"],
                stored["refresh_token"],
                client_for=self._oauth_client,
            )
            rotated = grant.get("refresh_token")
            if rotated and rotated != stored["refresh_token"]:
                await self.star.put_kv_data(CALENDAR_GRANT, {**stored, "refresh_token": rotated})
            if epoch != self._epoch:
                raise MailError("日历连接已变更，请重试。")
            self._remember(key, grant)
            return grant["access_token"]

    async def events(self, now: datetime, until: datetime, tz: ZoneInfo) -> list[dict]:
        """Return instances overlapping [now, until), with exclusive ends in tz."""
        if (
            now.utcoffset() is None
            or until.utcoffset() is None
            or now.timestamp() >= until.timestamp()
        ):
            raise MailError("请检查日历查询时间。")
        epoch = self._epoch
        try:
            token = await self._token(epoch)
            async with self._oauth_client(_EVENTS) as client:
                try:
                    items = await _list_events(client, token, now, until, tz)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code != 401:
                        raise
                    token = await self._token(epoch, rejected=token)
                    items = await _list_events(client, token, now, until, tz)
            if epoch != self._epoch:
                raise MailError("日历连接已变更，请重试。")
            return items
        except MailError:
            raise
        except providers.OAuthError:
            raise MailError("日历授权刷新失败，请检查应用或重新授权。") from None
        except Exception:  # noqa: BLE001 - upstream errors can contain raw tokens or events
            raise MailError("读取 Google 日历失败，请检查网络、API 和授权后重试。") from None
