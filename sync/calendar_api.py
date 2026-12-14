"""Google event operations for chat. Account credentials and object IDs stay local."""

import asyncio
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from .calendar import _EVENTS, _list_events, _page

_BASE = "https://www.googleapis.com/calendar/v3"
_LIST = _BASE + "/users/me/calendarList"


@dataclass(frozen=True)
class Book:
    key: str
    name: str
    writable: bool
    primary: bool = False

    @property
    def url(self):
        return _BASE + "/calendars/" + _segment(self.key) + "/events"


def _segment(value):
    if not isinstance(value, str) or value in ("", ".", ".."):
        raise ValueError
    return quote(value, safe="")


async def _calendar_rows(client, token, *, details=False):
    # Calendar IDs can themselves be email addresses. Only agenda needs them.
    fields = "id,summary,summaryOverride,primary,accessRole" if details else "primary,accessRole"
    params = {
        "minAccessRole": "reader",
        "showHidden": "true",
        "maxResults": 250,
        "fields": f"nextPageToken,items({fields})",
    }
    seen = set()
    primary_seen = False
    while True:
        page = await _page(client, token, params, url=_LIST)
        rows = page.get("items", [])
        if not isinstance(rows, list) or len(rows) > params["maxResults"]:
            raise ValueError
        for row in rows:
            role = row.get("accessRole") if isinstance(row, dict) else None
            if not isinstance(role, str) or not role.strip():
                raise ValueError
            if role not in ("owner", "writer", "writerWithoutPrivateAccess", "reader"):
                continue
            primary = row.get("primary", False)
            if not isinstance(primary, bool) or (primary and primary_seen):
                raise ValueError
            primary_seen |= primary
            yield row, role != "reader", primary
        cursor = page.get("nextPageToken")
        if cursor is None or cursor == "":
            return
        if not isinstance(cursor, str) or cursor in seen or len(seen) >= 100:
            raise ValueError
        seen.add(cursor)
        params["pageToken"] = cursor


async def _books(client, token):
    books = {}
    async for row, writable, primary in _calendar_rows(client, token, details=True):
        key = row["id"]
        name = row.get("summaryOverride") or row.get("summary") or ""
        if not name or name == key or "@" in name:
            name = "主日历" if primary else "共享日历"
        books[key] = Book(key, name, writable, primary)
    if not books:
        raise ValueError
    return sorted(books.values(), key=lambda book: not book.primary)


async def _authenticated(service, operation, *, url=_LIST):
    epoch = service._epoch
    token = await service._token(epoch)
    async with service._oauth_client(url) as client:
        try:
            result = await operation(client, token)
        except httpx.HTTPStatusError as exc:
            # Retry only an explicit authentication rejection, never an ambiguous write.
            if exc.response.status_code != 401:
                raise
            token = await service._token(epoch, rejected=token)
            result = await operation(client, token)
    if epoch != service._epoch:
        raise ValueError
    return result


async def capabilities(service, manage: bool) -> dict:
    """Probe Google with GET only. Infer write access from roles, never a test edit."""
    if not isinstance(manage, bool) or (manage and not await service.can_manage()):
        raise ValueError

    async def probe(client, token):
        if not manage:
            # A legacy grant can read primary events but cannot list calendars.
            result = await _page(client, token, {"fields": "kind", "maxResults": 1})
            if result.get("kind") != "calendar#events":
                raise ValueError
            return {"readable": 1, "writable": 0, "primary_writable": False}

        readable = writable = 0
        primary_writable = False
        async for _, can_write, primary in _calendar_rows(client, token):
            readable += 1
            if can_write:
                writable += 1
                primary_writable |= primary
        return {"readable": readable, "writable": writable, "primary_writable": primary_writable}

    return await _authenticated(service, probe, url=_LIST if manage else _EVENTS)


async def agenda(service, start, end, zone, manage):
    """List expanded occurrences by instant. Flag any incomplete cross-calendar read."""
    if not manage:
        book = Book("primary", "主日历", False, True)
        rows = await service.events(start, end, zone)
        return [book], [(book, event) for event in rows], 0

    async def fetch(client, token):
        books = await _books(client, token)
        capacity = asyncio.Semaphore(4)

        async def one(book):
            async with capacity:
                return await _list_events(
                    client, token, start, end, zone, url=book.url, with_etag=True
                )

        batches = await asyncio.gather(*(one(b) for b in books), return_exceptions=True)
        events, failed = [], 0
        for book, rows in zip(books, batches):
            if isinstance(rows, httpx.HTTPStatusError) and rows.response.status_code == 401:
                raise rows
            if isinstance(rows, BaseException):
                if not isinstance(rows, Exception):
                    raise rows
                failed += 1
            else:
                events.extend((book, row) for row in rows)
        if failed == len(books):
            raise ValueError
        events.sort(key=lambda item: item[1]["start"].timestamp())
        return books, events, failed

    return await _authenticated(service, fetch)


async def change(service, action, book, body, *, target=None):
    """Change one event or one expanded occurrence, never a whole recurrence series."""
    if not book.writable or not await service.can_manage():
        raise ValueError
    method = {"create": "POST", "update": "PATCH", "delete": "DELETE"}[action]
    url = book.url
    headers = {}
    if method != "POST":
        event_id, version = target
        if not version or version == "*":
            raise ValueError
        url += "/" + _segment(event_id)
        headers["If-Match"] = version

    async def send(client, token):
        args = {} if method == "DELETE" else {"json": body, "params": {"fields": "id"}}
        response = await client.request(
            method, url, headers={**headers, "Authorization": "Bearer " + token}, **args
        )
        response.raise_for_status()

    await _authenticated(service, send)
