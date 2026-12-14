"""One local DSH grant per personal scope. Manager serializes access with revocation."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from contextlib import nullcontext
from datetime import UTC, datetime
from itertools import islice

from .protocol import ContextSearch, canonical
from .store import DSH_ORIGIN, VISIT_RETENTION, _context_items, digest

MAX_CLIENTS = 64


class ManagementError(ValueError):
    """Only fixed, administrator-facing messages may cross the plugin boundary."""


def _hash(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def configure(store, grant=None):
    with store.db(write=True) as db:
        db.execute("DELETE FROM mcp_progress WHERE scope=?", (store.scope,))
        db.execute("DELETE FROM mcp_changes WHERE scope=?", (store.scope,))
        db.execute("DELETE FROM mcp_access WHERE scope=?", (store.scope,))
        if grant is None:
            return {}
        token = "psync_" + secrets.token_urlsafe(32)
        db.execute(
            "INSERT INTO mcp_access(scope,token_hash,sources,can_write) VALUES(?,?,?,?)",
            (store.scope, _hash(token), json.dumps(grant.sources), grant.write),
        )
    return {"token": token, "url": store.cfg.url.rstrip("/") + "/mcp"}


def _grant(store, db=None):
    with store.db() if db is None else nullcontext(db) as conn:
        return conn.execute("SELECT * FROM mcp_access WHERE scope=?", (store.scope,)).fetchone()


def snapshot(store):
    row = _grant(store)
    return {
        "enabled": bool(row),
        "sources": json.loads(row["sources"]) if row else [],
        "write": bool(row and row["can_write"]),
    }


def access(store, token, *, db=None):
    if not isinstance(token, str) or not re.fullmatch(r"psync_[a-zA-Z0-9_-]{43}", token):
        return None
    row = _grant(store, db)
    if not row or not hmac.compare_digest(row["token_hash"], _hash(token)):
        return None
    allowed = set(store.cfg.context_sources)
    if store.cfg.browser_key is None:
        allowed.discard("browser")
    sources = [name for name in json.loads(row["sources"]) if name in allowed]
    return {"sources": sources, "write": bool(row["can_write"])}


def _readable(store, token, db=None):
    grant = access(store, token, db=db)
    if not grant or not grant["sources"]:
        raise ManagementError("未授权读取同步记录")
    return grant["sources"]


def read(store, token, query, days, limit):
    sources = _readable(store, token)
    try:
        body = ContextSearch(query=query, days=days, limit=limit, sources=sources)
    except ValueError:
        raise ManagementError("请检查关键词、查询天数和返回条数") from None
    return {"items": store.search_context(body)}


def _cursor(store, token, seq):
    # Bind the checkpoint to this grant. A client cannot forge an older starting point.
    data = seq.to_bytes(8, "big")
    signed = b"dsh-sync-v1" + _hash(token) + data
    tag = hmac.digest(store.cfg.plugin_token.encode(), signed, "sha256")[:16]
    return base64.urlsafe_b64encode(data + tag).decode("ascii")


def _position(store, token, cursor):
    if isinstance(cursor, str) and re.fullmatch(r"[a-zA-Z0-9_-]{32}", cursor):
        seq = int.from_bytes(base64.urlsafe_b64decode(cursor)[:8], "big")
        if seq < 2**63 and hmac.compare_digest(cursor, _cursor(store, token, seq)):
            return seq
    raise ManagementError("同步游标无效，请重新开始同步")


def _changes(db, store, sources, seq, now):
    rows = db.execute(
        """SELECT c.seq,c.channel,c.origin,e.payload,e.occurred,p.host,p.title,p.visited
           FROM mcp_changes c
           LEFT JOIN events e ON c.channel!='browser' AND e.scope=c.scope
                AND e.device=c.origin AND e.id=c.ref
           LEFT JOIN browser_pages p ON c.channel='browser' AND p.scope=c.scope
                AND p.id=c.ref AND p.device=?
           WHERE c.scope=? AND c.seq>? ORDER BY c.seq""",
        (store.device, store.scope, seq),
    )
    for row in rows:
        if row["channel"] not in sources:
            continue
        if row["channel"] == "browser":
            if row["visited"] and row["visited"] > now - VISIT_RETENTION:
                item = row["visited"], "browser", "browser", row["host"] + "\n" + row["title"]
                yield row["seq"], item
        elif row["payload"] and (item := store._context_event(row["origin"], row, sources)):
            yield row["seq"], item


def _page(db, store, sources, seq, limit):
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ManagementError("每次可同步 1 至 20 条记录")
    now = time.time()
    # Read the checkpoint and latest records in the same SQLite snapshot.
    head = db.execute(
        "SELECT COALESCE(MAX(seq),0) FROM mcp_changes WHERE scope=?", (store.scope,)
    ).fetchone()[0]
    if seq is None:
        rows = store.context_rows(db, sources, 0, now)
        latest = list(islice(_context_items(rows), limit))
        return [item for _, item in latest], head, False
    items = []
    for pos, record in _changes(db, store, sources, seq, now):
        result = next(_context_items([record]), None)
        if result is None:
            continue
        if len(items) == limit:
            return items, seq, True
        items.append(result[1])
        seq = pos
    return items, max(seq, head), False


def sync(store, token, cursor, limit):
    with store.db() as db:
        db.execute("BEGIN")
        sources = set(_readable(store, token, db))
        seq = None if cursor is None else _position(store, token, cursor)
        items, seq, more = _page(db, store, sources, seq, limit)
    return {"items": items, "cursor": _cursor(store, token, seq), "more": more}


def updates(store, token, client_id, limit):
    if not isinstance(client_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", client_id):
        raise ManagementError("客户端 ID 须为 8 至 64 个英文字母、数字、下划线或短横线")
    key = (store.scope, _hash(client_id))
    # BEGIN IMMEDIATE serializes the grant check, read, and checkpoint even across
    # separate SQLite connections. An empty first page still establishes a position.
    with store.db(write=True) as db:
        sources = set(_readable(store, token, db))
        row = db.execute(
            "SELECT seq FROM mcp_progress WHERE scope=? AND client_hash=?", key
        ).fetchone()
        if row is None:
            count = db.execute(
                "SELECT count(*) FROM mcp_progress WHERE scope=?", (store.scope,)
            ).fetchone()[0]
            if count >= MAX_CLIENTS:
                raise ManagementError(f"本次授权最多支持 {MAX_CLIENTS} 个客户端")
        previous = row["seq"] if row else None
        items, seq, more = _page(db, store, sources, previous, limit)
        if seq != previous:
            db.execute(
                """INSERT INTO mcp_progress(scope,client_hash,seq) VALUES(?,?,?)
                   ON CONFLICT(scope,client_hash) DO UPDATE SET seq=excluded.seq""",
                (*key, seq),
            )
    return {"items": items, "more": more}


def note(store, token, text, request_id):
    grant = access(store, token)
    if not grant or not grant["write"]:
        raise ManagementError("未授权写入手动记录")
    if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", request_id):
        raise ManagementError("请提供有效的请求 ID")
    if (
        not isinstance(text, str)
        or not 1 <= len(text) <= 2000
        or not text.strip()
        or re.search(r"psync_[a-zA-Z0-9_-]{43}", text)
        or any(not c.isprintable() and c not in "\r\n\t" for c in text)
    ):
        raise ManagementError("请检查记录内容，限 1 至 2000 字")
    # Keep identity independent of bearer rotation, timestamps and message text.
    uid = digest([DSH_ORIGIN, store.scope, request_id])
    key = (DSH_ORIGIN, store.scope, uid)
    with store.db(write=True) as db:
        prior = db.execute(
            "SELECT payload FROM events WHERE device=? AND scope=? AND id=?", key
        ).fetchone()
        if prior:
            if json.loads(prior["payload"])["data"]["text"] != text:
                raise ManagementError("该请求 ID 已用于其他内容")
        else:
            now = time.time()
            event = {
                "specversion": "1.0",
                "id": uid,
                "source": "urn:mcp:dsh",
                "type": "personal.note",
                "time": datetime.fromtimestamp(now, UTC).isoformat(),
                "data": {"scope_id": store.scope, "text": text, "expedite": False},
            }
            db.execute(
                "INSERT INTO events(device,scope,id,payload,occurred) VALUES(?,?,?,?,?)",
                (*key, canonical(event).decode(), now),
            )
            store._share(db, DSH_ORIGIN, uid, "messages", now + 7 * 86400)
    return {"id": request_id}
