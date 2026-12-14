"""One personal event log, with an independent encrypted channel per device."""

import hashlib
import heapq
import json
import sqlite3
import time
import unicodedata
from bisect import bisect_left
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from itertools import islice
from typing import get_args
from uuid import uuid4

from .prediction import repeated_followups
from .protocol import DELIVERY, Capture, Channel, canonical

VISIT_RETENTION = 7 * 86400
SNIPPET_SIZE = 240
# Cap raw event decoding even if most rows belong to deselected sources.
_PREDICTION_SCAN = 4096
# Outside the device ID alphabet, so a real device can never impersonate DSH.
DSH_ORIGIN = "mcp:dsh"
BOT = "@astrbot"
PLATFORMS = {
    "android": "Android",
    "ios": "iOS",
    "windows": "Windows",
    "macos": "macOS",
    "linux": "Linux",
}


def _fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _snippet(text, needle):
    if not text.isprintable():
        text = "".join(
            c if c.isprintable() or c in "\n\r\t" else " " if c.isspace() else "" for c in text
        )
    if needle is None:
        return text[:SNIPPET_SIZE] if text[:SNIPPET_SIZE].strip() else None
    folded = _fold(text)
    match = folded.find(needle)
    if match < 0:
        return None
    if len(text) <= SNIPPET_SIZE:
        return text
    # Case folding and compatibility characters can shift the original offset.
    center = bisect_left(
        range(len(text) + 1), match + len(needle) // 2, key=lambda n: len(_fold(text[:n]))
    )
    start = min(max(0, center - SNIPPET_SIZE // 2), len(text) - SNIPPET_SIZE)
    snippet = text[start : start + SNIPPET_SIZE]
    return snippet if needle in _fold(snippet) else None


def _context_items(rows, needle=None):
    for stamp, source, device, text in rows:
        snippet = _snippet(text, needle)
        if snippet is not None:
            yield (
                stamp,
                {
                    "source": source,
                    "device": device,
                    "time": datetime.fromtimestamp(stamp, UTC).isoformat(),
                    "text": snippet,
                },
            )


class Conflict(Exception):
    pass


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def delivery_status(row):
    result = {"delivery_id": row["id"], "status": row["status"], "kind": row["kind"]}
    if row["revision"] is not None:
        result["revision"] = row["revision"]
    if row["reason"]:
        result["reason"] = row["reason"]
    return result


class Store:
    def __init__(self, path, config):
        self.path = path
        self.cfg = config
        self.device = config.device_id
        self.scope = config.scope_id
        self.members = config.members()
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS events (
                    device TEXT NOT NULL,scope TEXT NOT NULL,id TEXT NOT NULL,
                    payload TEXT NOT NULL, alert_id TEXT UNIQUE, expires REAL, ack INTEGER DEFAULT 0,
                    occurred REAL,
                    PRIMARY KEY (device,id)
                );
                CREATE INDEX IF NOT EXISTS alerts ON events(device,scope,ack,expires);
                CREATE TABLE IF NOT EXISTS deliveries (
                    id TEXT PRIMARY KEY, device TEXT NOT NULL, scope TEXT NOT NULL, kind TEXT NOT NULL,
                    request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL,
                    revision INTEGER, expires REAL,status TEXT NOT NULL DEFAULT 'pending',reason TEXT,
                    UNIQUE(device,scope,request_id),UNIQUE(device,scope,revision)
                );
                CREATE INDEX IF NOT EXISTS pending ON deliveries(device,scope,status);
                CREATE TABLE IF NOT EXISTS device_activity (
                    scope TEXT NOT NULL, device TEXT NOT NULL, last_sync INTEGER NOT NULL,
                    PRIMARY KEY (scope,device)
                );
                CREATE TABLE IF NOT EXISTS device_names (
                    scope TEXT NOT NULL, device TEXT NOT NULL, category TEXT NOT NULL,
                    number INTEGER NOT NULL, model TEXT,
                    PRIMARY KEY (scope,device), UNIQUE (scope,category,number)
                );
                CREATE TABLE IF NOT EXISTS browser_pages (
                    device TEXT NOT NULL, scope TEXT NOT NULL, host TEXT NOT NULL,
                    title TEXT NOT NULL, visited REAL NOT NULL,
                    id TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
                    PRIMARY KEY (device,scope,host,title)
                );
                CREATE INDEX IF NOT EXISTS recent_pages ON browser_pages(device,scope,visited);
                CREATE TABLE IF NOT EXISTS mcp_access (
                    scope TEXT PRIMARY KEY, token_hash BLOB NOT NULL,
                    sources TEXT NOT NULL, can_write INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mcp_progress (
                    scope TEXT NOT NULL, client_hash BLOB NOT NULL, seq INTEGER NOT NULL,
                    PRIMARY KEY (scope,client_hash)
                );
                CREATE TABLE IF NOT EXISTS mcp_changes (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL,
                    origin TEXT NOT NULL, ref TEXT NOT NULL, channel TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS mcp_order ON mcp_changes(scope,seq);
                CREATE INDEX IF NOT EXISTS mcp_pages ON mcp_changes(ref) WHERE channel='browser';
                CREATE TRIGGER IF NOT EXISTS mcp_forget_page AFTER DELETE ON browser_pages
                BEGIN
                    DELETE FROM mcp_changes WHERE channel='browser' AND ref=OLD.id;
                END;
            """)
            self._expire_pages(db)
            if "sender" not in {r["name"] for r in db.execute("PRAGMA table_info(deliveries)")}:
                db.execute("ALTER TABLE deliveries ADD COLUMN sender TEXT")
            # Directed messages never enter events, search, MCP or alerts. Keep only
            # their receipt and idempotency metadata once delivery is final.
            db.executescript("""
                CREATE INDEX IF NOT EXISTS delivery_requests ON deliveries(scope,request_id);
                CREATE TRIGGER IF NOT EXISTS forget_message AFTER UPDATE OF status ON deliveries
                WHEN NEW.sender IS NOT NULL AND NEW.status != 'pending'
                BEGIN
                    UPDATE deliveries SET payload='{}' WHERE id=NEW.id;
                END;
            """)
            # Older logs kept event time only inside the original CloudEvent.
            # Index the timestamp, never a second copy of the text or search terms.
            if "occurred" not in {row["name"] for row in db.execute("PRAGMA table_info(events)")}:
                db.execute("ALTER TABLE events ADD COLUMN occurred REAL")
            if set(config.context_sources) - {"browser"}:
                db.execute("CREATE INDEX IF NOT EXISTS context_times ON events(scope,occurred)")
                db.create_function(
                    "event_time",
                    1,
                    lambda s: datetime.fromisoformat(json.loads(s)["time"]).timestamp(),
                )
                db.execute(
                    """UPDATE events SET occurred=event_time(payload)
                       WHERE scope=? AND occurred IS NULL""",
                    (self.scope,),
                )

        # Only backfill devices with a successful sync. An unused invitation
        # or the first reserved key is not proof of an actual paired client.
        with self.db(write=True) as db:
            known = {
                r[0]
                for r in db.execute(
                    """SELECT a.device FROM device_activity a LEFT JOIN device_names n USING(scope,device)
                   WHERE a.scope=? AND n.device IS NULL""",
                    (self.scope,),
                )
            }
            for device in self.members:
                if device in known:
                    self.register_device(db, device)

    def registered(self, db, device):
        """A redeemed invitation or a successful sync establishes enrollment."""
        return (
            db.execute(
                """SELECT 1 FROM device_names WHERE scope=? AND device=?
               UNION ALL SELECT 1 FROM device_activity WHERE scope=? AND device=? LIMIT 1""",
                (self.scope, device, self.scope, device),
            ).fetchone()
            is not None
        )

    def register_device(self, db, device, platform=None, model=None):
        """Assign a stable number per package under the caller's write lock."""
        row = db.execute(
            "SELECT category,model FROM device_names WHERE scope=? AND device=?",
            (self.scope, device),
        ).fetchone()
        category = PLATFORMS.get(platform)
        if row:
            if not category:
                return
            if row["category"] == category:
                if model and model != row["model"]:
                    db.execute(
                        "UPDATE device_names SET model=? WHERE scope=? AND device=?",
                        (model, self.scope, device),
                    )
                return
            # A transport hint cannot keep renumbering an enrolled identity.
            if row["category"] in PLATFORMS.values():
                return
        if not category:
            # Old client or a redeemed QR awaiting its first normal sync.
            category = {
                "phone": "手机",
                "android": "手机",
                "iphone": "手机",
                "tablet": "平板",
                "desktop": "电脑",
                "laptop": "电脑",
                "pc": "电脑",
            }.get(device.lower().split("_", 1)[0], "设备")
        # Keep retired allocations for stable numbering across removals.
        db.execute(
            """INSERT INTO device_names(scope,device,category,number,model)
               VALUES(?,?,?, (SELECT COALESCE(MAX(number),0)+1 FROM device_names
                    WHERE scope=? AND category=?),?)
               ON CONFLICT(scope,device) DO UPDATE SET category=excluded.category,
                   number=excluded.number, model=excluded.model""",
            (self.scope, device, category, self.scope, category, model),
        )

    def _names(self, db):
        # Never project the model, admin note, or retired devices to another client.
        return {
            device: category + ("-" if category in PLATFORMS.values() else " ") + str(number)
            for device, category, number in db.execute(
                "SELECT device,category,number FROM device_names WHERE scope=?", (self.scope,)
            )
            if device in self.members
        }

    @contextmanager
    def db(self, write=False):
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                if write:
                    conn.execute("BEGIN IMMEDIATE")
                yield conn
        finally:
            conn.close()

    def _expire(self, db):
        db.execute(
            "UPDATE deliveries SET status='expired' WHERE status='pending' AND expires<=?",
            (time.time(),),
        )

    @staticmethod
    def _expire_pages(db):
        db.execute("DELETE FROM browser_pages WHERE visited<=?", (time.time() - VISIT_RETENTION,))

    def visit(self, page):
        # Keep just the most recent visit, including across restarts, retries and
        # out-of-order arrival. Browser input cannot produce phone events or alerts.
        args = (self.device, self.scope)
        uid = uuid4().hex
        with self.db(write=True) as db:
            self._expire_pages(db)
            result = db.execute(
                """INSERT INTO browser_pages(device,scope,host,title,visited,id) VALUES(?,?,?,?,?,?)
                   ON CONFLICT(device,scope,host,title) DO UPDATE SET visited=excluded.visited
                   WHERE excluded.visited>browser_pages.visited RETURNING id""",
                (*args, page.host, page.title, page.time.timestamp(), uid),
            ).fetchone()
            if result and result["id"] == uid:
                self._share(db, "browser", uid, "browser", page.time.timestamp() + VISIT_RETENTION)
            db.execute(
                """DELETE FROM browser_pages WHERE rowid IN (
                       SELECT rowid FROM browser_pages WHERE device=? AND scope=?
                       ORDER BY visited DESC,rowid DESC LIMIT -1 OFFSET 500)""",
                args,
            )

    def recent_pages(self):
        with self.db(write=True) as db:
            self._expire_pages(db)
            rows = db.execute(
                """SELECT host,title,visited FROM browser_pages WHERE device=? AND scope=?
                   ORDER BY visited DESC,rowid DESC LIMIT 10""",
                (self.device, self.scope),
            )
            return [
                {
                    "host": row["host"],
                    "title": row["title"],
                    "time": datetime.fromtimestamp(row["visited"], UTC).isoformat(),
                }
                for row in rows
            ]

    def clear_browser(self):
        with self.db(write=True) as db:
            db.execute(
                "DELETE FROM browser_pages WHERE device=? AND scope=?", (self.device, self.scope)
            )

    def _context_event(self, device, row, sources):
        if device not in self.members:
            return None
        event = json.loads(row["payload"])
        data = event["data"]
        if event["type"] == "personal.note":
            source = "messages"
        elif event["type"] == "personal.notification":
            source = data.get("channel") or "notifications"
            if not self.cfg.collects(source, device):
                return None
        else:
            return None
        if source in sources:
            return row["occurred"], source, device, data["text"]
        return None

    def _context_events(self, db, sources, since, now, scan_limit=None):
        if not sources - {"browser"}:
            return
        rows = db.execute(
            """SELECT device,occurred,payload FROM events
               WHERE scope=? AND occurred BETWEEN ? AND ? ORDER BY occurred DESC,rowid DESC""",
            (self.scope, since, now),
        )
        for row in islice(rows, scan_limit):
            if item := self._context_event(row["device"], row, sources):
                yield item

    def _context_pages(self, db, sources, since, now):
        if "browser" not in sources or self.cfg.browser_key is None:
            return
        rows = db.execute(
            """SELECT visited,host,title FROM browser_pages
               WHERE device=? AND scope=? AND visited BETWEEN ? AND ? AND visited>?
               ORDER BY visited DESC,rowid DESC""",
            (self.device, self.scope, since, now, now - VISIT_RETENTION),
        )
        for row in rows:
            yield row["visited"], "browser", "browser", row["host"] + "\n" + row["title"]

    def context_rows(self, db, sources, since, now, *, scan_limit=None):
        return heapq.merge(
            self._context_events(db, sources, since, now, scan_limit),
            self._context_pages(db, sources, since, now),
            key=lambda row: row[0],
            reverse=True,
        )

    def prediction_context(self, sources, now, habits=False, tz=None):
        allowed = set(self.cfg.context_sources).intersection(get_args(Channel))
        if self.cfg.notification_policy.paused:
            allowed.difference_update(get_args(Capture))
        if self.cfg.browser_key is None:
            allowed.discard("browser")
        requested = sources if isinstance(sources, list) else []
        selected = list(dict.fromkeys(s for s in requested if isinstance(s, str) and s in allowed))
        result = {"sources": selected, "recent": [], "habits": []}
        if not selected:
            return result
        with self.db() as db:
            db.execute("BEGIN")
            active = set(selected)
            rows = self.context_rows(db, active, now - 3600, now, scan_limit=_PREDICTION_SCAN)
            for _, item in islice(_context_items(rows), 12):
                del item["device"]
                result["recent"].append(item)
            if habits is True and result["recent"]:
                zone = tz or UTC
                today = datetime.fromtimestamp(now, zone).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                # Do not let this session count as its own historical precedent.
                stop = min(now - 3600, today.timestamp())
                since = now - 7 * 86400
                rows = self.context_rows(db, active, since, stop, scan_limit=_PREDICTION_SCAN)
                earlier = (row for row in rows if since < row[0] < stop)
                result["habits"] = repeated_followups(
                    result["recent"], _context_items(earlier), zone
                )
        return result

    def search_context(self, body):
        sources = set(self.cfg.context_sources)
        if "sources" in body.model_fields_set:
            sources.intersection_update(body.sources)
        if not sources:
            return []
        needle = _fold(body.query)
        now = time.time()
        since = now - body.days * 86400
        with self.db() as db:
            db.execute("BEGIN")
            rows = self.context_rows(db, sources, since, now)
            return [item for _, item in islice(_context_items(rows, needle), body.limit)]

    def compare_context(self, body):
        sources = {"browser", body.source}.intersection(self.cfg.context_sources)
        if len(sources) != 2:
            return []
        now = time.time()
        zone = timezone(timedelta(minutes=body.utc_offset_minutes))
        midnight = datetime.fromtimestamp(now, zone).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start = midnight.timestamp() - (86400 if body.day == "yesterday" else 0)
        with self.db() as db:
            db.execute("BEGIN")
            # Both cursors are newest first. Only the selected local day can anchor a comparison.
            pages = self._context_pages(db, sources, start, now)
            day_pages = (row for row in pages if row[0] < start + 86400)
            selected = list(islice(_context_items(day_pages), 5))
            if not selected:
                return []
            earliest = selected[-1][0]
            messages = self._context_events(db, {body.source}, earliest, now)
            later = (row for row in messages if row[0] > earliest)
            selected.extend(islice(_context_items(later), 5))
        selected.sort(key=lambda row: row[0])
        return [item for _, item in selected]

    def _share(self, db, origin, ref, channel, expires, request_id=None):
        # Only first insertions reach this point. A shared sequence across devices
        # and browsers handles late uploads without copying personal text.
        if not request_id and origin != DSH_ORIGIN and channel in self.cfg.context_sources:
            grant = db.execute(
                "SELECT sources FROM mcp_access WHERE scope=?", (self.scope,)
            ).fetchone()
            if grant and channel in json.loads(grant["sources"]):
                db.execute(
                    "INSERT INTO mcp_changes(scope,origin,ref,channel) VALUES(?,?,?,?)",
                    (self.scope, origin, ref, channel),
                )
        # A reference per recipient, never a second copy of the personal text.
        # The ref is server-generated and resolved only after checking the recipient.
        link = canonical({"origin": origin, "ref": ref, "channel": channel}).decode()
        for device, member in self.members.items():
            if device == origin or channel not in member.receive:
                continue
            uid = uuid4().hex
            db.execute(
                """INSERT INTO deliveries(id,device,scope,kind,request_id,fingerprint,payload,expires)
                   VALUES(?,?,?,'notice',?,?,?,?)""",
                (
                    uid,
                    device,
                    self.scope,
                    request_id or "share_" + uid,
                    digest(link),
                    link,
                    expires,
                ),
            )

    def _resolve(self, db, row):
        if row["sender"] is not None and (
            "messages" not in self.members[row["device"]].receive
            or (row["sender"] != BOT and row["sender"] not in self.members)
        ):
            return None
        body = json.loads(row["payload"])
        if "ref" not in body:
            return body
        channel, origin, ref = body["channel"], body["origin"], body["ref"]
        target = row["device"]
        if origin == target or channel not in self.members[target].receive:
            return None
        # A queued reference can outlive a change of capture permissions,
        # including edits made by the standalone CLI while the server was off.
        if channel in get_args(Capture) and not self.cfg.collects(channel, origin):
            return None
        if channel == "browser":
            if self.cfg.browser_key is None:
                return None
            page = db.execute(
                "SELECT host,title FROM browser_pages WHERE device=? AND scope=? AND id=?",
                (self.device, self.scope, ref),
            ).fetchone()
            if not page:
                return None
            text = page["host"] + "\n" + page["title"]
        elif not row["request_id"].startswith("share_"):
            parent = db.execute(
                "SELECT payload FROM deliveries WHERE device=? AND scope=? AND id=?",
                (self.device, self.scope, ref),
            ).fetchone()
            if not parent:
                return None
            return json.loads(parent["payload"]) | {"device_id": target, "delivery_id": row["id"]}
        else:
            event = db.execute(
                "SELECT payload FROM events WHERE device=? AND scope=? AND id=?",
                (origin, self.scope, ref),
            ).fetchone()
            if not event:
                return None
            text = json.loads(event["payload"])["data"]["text"]
            if origin == DSH_ORIGIN:
                # Downstream clients require an ID-shaped label distinct from any device.
                origin = "dsh"
                while origin in self.members:
                    origin += "_"
        return {
            "version": 1,
            "kind": "notice",
            "device_id": target,
            "delivery_id": row["id"],
            "expires_at": datetime.fromtimestamp(row["expires"], UTC).isoformat(),
            "origin_device": origin,
            "channel": channel,
            "text": text,
        }

    def _pending(self, db, device):
        result = []
        while len(result) < 21:
            limit = 21 - len(result)
            rows = db.execute(
                """SELECT * FROM deliveries WHERE device=? AND scope=? AND status='pending'
                   ORDER BY revision IS NULL, rowid LIMIT ? OFFSET ?""",
                (device, self.scope, limit, len(result)),
            ).fetchall()
            for row in rows:
                body = self._resolve(db, row)
                if body is None:
                    db.execute("UPDATE deliveries SET status='expired' WHERE id=?", (row["id"],))
                else:
                    result.append(body)
            if len(rows) < limit:
                break
        return result

    def _status(self, db, row):
        result = delivery_status(row)
        if row["sender"] is not None:
            return {**result, "targets": {row["device"]: row["status"]}}
        if row["kind"] == "notice" and not row["request_id"].startswith("share_"):
            states = {
                item["device"]: item["status"]
                for item in db.execute(
                    "SELECT device,status FROM deliveries WHERE scope=? AND request_id=?",
                    (self.scope, row["request_id"]),
                )
            }
            if row["reason"] == "unpaired":
                # This row holds the shared body and request ID only. Use its
                # original marker even if the slot has since been paired.
                del states[row["device"]]
                del result["reason"]
                result["targets"] = states
                result["status"] = min(
                    states.values(), key=("pending", "rejected", "expired", "stored").index
                )
            elif len(states) > 1:
                # Unpairing moves the parent row to the replacement mailbox.
                # Keep reporting the actual recipient of an earlier broadcast.
                if self.cfg.retired:
                    original = json.loads(row["payload"])["device_id"]
                    if original != row["device"]:
                        states[original] = states.pop(row["device"])
                result["targets"] = states
        return result

    def peer_request(self, request):
        origin = request.device_id
        result = {"version": 1, "device_id": origin, "request_id": request.request_id}
        if request.kind == "peers":
            # Check that this registry is still active, just as for writes.
            with self.db() as db:
                # Legacy clients also support pre-provisioned offline peers.
                categories = dict(
                    db.execute(
                        "SELECT device,category FROM device_names WHERE scope=?", (self.scope,)
                    )
                )
                connected_only = categories.get(origin) in PLATFORMS.values()
                return {
                    **result,
                    "kind": "peers_result",
                    "peers": [
                        name
                        for name, peer in self.members.items()
                        if name != origin
                        and "messages" in peer.receive
                        and (not connected_only or name in categories)
                    ],
                }
        params = {"target": request.target, "text": request.text, "ttl_seconds": 7 * 86400}
        status = self.publish("notice", params, request.request_id, sender=origin)
        return {
            **result,
            "kind": "send_result",
            "delivery_id": status["delivery_id"],
            "status": status["status"],
        }

    def publish(
        self, kind, params, request_id, *, expected_revision=None, sender=BOT, filter_device=None
    ):
        fingerprint = digest([kind, params])
        targeted = "target" in params
        recipient = params.get("target", self.device)
        # Filter sets have no message sender. Their payload must remain available
        # after a receipt, independently of the device's messages subscription.
        if filter_device is not None:
            if kind != "filter_set" or targeted or filter_device not in self.members:
                raise ValueError("invalid filter recipient")
            recipient = filter_device
        if sender != BOT:
            if not targeted or sender not in self.members:
                raise ValueError("missing sender or recipient")
            request_id = f"dm:{sender}:{request_id}"
        with self.db(write=True) as db:
            self._expire(db)
            prev = db.execute(
                """SELECT * FROM deliveries WHERE scope=? AND request_id=?
                     AND (sender IS NOT NULL OR device=? OR kind='filter_set')""",
                (self.scope, request_id, self.device),
            ).fetchone()
            if prev:
                if fingerprint != prev["fingerprint"] or recipient != prev["device"]:
                    raise Conflict
                return self._status(db, prev)
            if targeted and (
                kind != "notice"
                or recipient == sender
                or recipient not in self.members
                or "messages" not in self.members[recipient].receive
            ):
                raise ValueError("recipient unavailable")
            uid = uuid4().hex
            body = {"version": 1, "kind": kind, "device_id": recipient, "delivery_id": uid}
            rev = expires = None
            if kind == "notice":
                if sender != BOT:
                    body.update(origin_device=sender, channel="messages")
                expires = time.time() + params["ttl_seconds"]
                body.update(
                    text=params["text"],
                    expires_at=datetime.fromtimestamp(expires, UTC).isoformat(),
                )
            else:
                args = (recipient, self.scope)
                rev = db.execute(
                    "SELECT COALESCE(MAX(revision),0)+1 FROM deliveries WHERE device=? AND scope=?",
                    args,
                ).fetchone()[0]
                if expected_revision is not None and expected_revision != rev - 1:
                    raise Conflict
                body.update(scope_id=self.scope, revision=rev, rules=params["rules"])
                db.execute(
                    """UPDATE deliveries SET status='superseded'
                              WHERE device=? AND scope=? AND kind='filter_set' AND status='pending'""",
                    args,
                )
            if not DELIVERY.is_valid(body):
                raise ValueError("invalid delivery")
            db.execute(
                """INSERT INTO deliveries(id,device,scope,kind,request_id,fingerprint,payload,revision,expires,sender)
                          VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    uid,
                    recipient,
                    self.scope,
                    kind,
                    request_id,
                    fingerprint,
                    canonical(body).decode(),
                    rev,
                    expires,
                    sender if targeted else None,
                ),
            )
            if kind == "notice" and not targeted:
                # A replacement key must not inherit the broadcast backlog from
                # before enrollment. Retain the body for other subscribers' refs.
                if (
                    self.cfg.retired
                    and not self.cfg.receive
                    and not self.registered(db, self.device)
                ):
                    if not any("messages" in peer.receive for peer in self.members.values()):
                        raise ValueError("recipient unavailable")
                    db.execute(
                        "UPDATE deliveries SET status='expired',reason='unpaired' WHERE id=?",
                        (uid,),
                    )
                self._share(db, self.device, uid, "messages", expires, request_id)
            return self._status(
                db, db.execute("SELECT * FROM deliveries WHERE id=?", (uid,)).fetchone()
            )

    def status(self, uid):
        with self.db(write=True) as db:
            self._expire(db)
            row = db.execute(
                """SELECT * FROM deliveries WHERE scope=? AND id=?
                   AND ((sender IS NULL AND device=?) OR sender=?)""",
                (self.scope, uid, self.device, BOT),
            ).fetchone()
            return self._status(db, row) if row else None

    def management_status(self):
        """Read counters and the latest rule set for each active device together."""
        with self.db() as db:
            db.execute("BEGIN")
            last = dict(
                db.execute(
                    "SELECT device,last_sync FROM device_activity WHERE scope=?", (self.scope,)
                )
            )
            pending = dict(
                db.execute(
                    """SELECT device,COUNT(*) FROM deliveries WHERE scope=? AND status='pending'
                   AND (expires IS NULL OR expires>?) GROUP BY device""",
                    (self.scope, time.time()),
                )
            )
            # One indexed lookup per registered device (at most 16). Exclude
            # NULL revisions so a device with only notices needs no history scan.
            filters_by_device = {}
            names = self._names(db)
            models = dict(
                db.execute(
                    "SELECT device,model FROM device_names WHERE scope=? AND model IS NOT NULL",
                    (self.scope,),
                )
            )
            for device in self.members:
                latest = db.execute(
                    """SELECT payload,revision,status FROM deliveries
                       WHERE device=? AND scope=? AND kind='filter_set' AND revision IS NOT NULL
                       ORDER BY revision DESC LIMIT 1""",
                    (device, self.scope),
                ).fetchone()
                filters_by_device[device] = (
                    {
                        "rules": json.loads(latest["payload"])["rules"],
                        "revision": latest["revision"],
                        "status": latest["status"],
                    }
                    if latest
                    else {"rules": [], "revision": 0, "status": "none"}
                )
        return last, pending, filters_by_device, names, models

    def sync(self, batch, *, preferences=False, platform=None, model=None):
        device = batch.device_id
        accepted, confirmed = [], []
        with self.db(write=True) as db:
            collect = self.cfg.notification_sources(device)
            self._expire(db)
            for event in batch.events:
                channel = None
                if event.type == "personal.notification":
                    channel = event.data.channel or "notifications"
                    if channel not in collect:
                        # Acknowledge paused and mirrored notifications without
                        # storing, sharing or alerting, including on old clients.
                        accepted.append(event.id)
                        continue
                elif event.type == "personal.note":
                    channel = "messages"
                encoded = canonical(event.model_dump(mode="json", exclude_none=True)).decode()
                current = db.execute(
                    "SELECT payload FROM events WHERE device=? AND id=?", (device, event.id)
                ).fetchone()
                if current is not None:
                    if encoded != current["payload"]:
                        raise Conflict
                else:
                    expires = event.time.timestamp() + 60 * self.cfg.alert_minutes
                    urgent = (
                        event.data.expedite
                        and event.time.timestamp() <= time.time() + 120
                        and expires > time.time()
                    )
                    db.execute(
                        """INSERT INTO events(device,scope,id,payload,alert_id,expires,occurred)
                           VALUES(?,?,?,?,?,?,?)""",
                        (
                            device,
                            self.scope,
                            event.id,
                            encoded,
                            uuid4().hex if urgent else None,
                            expires,
                            event.time.timestamp(),
                        ),
                    )
                    if channel:
                        self._share(db, device, event.id, channel, time.time() + 7 * 86400)
                accepted.append(event.id)
            for receipt in batch.receipts:
                uid = receipt["delivery_id"]
                row = db.execute(
                    "SELECT * FROM deliveries WHERE device=? AND scope=? AND id=?",
                    (device, self.scope, uid),
                ).fetchone()
                status = receipt["status"]
                if not row or status not in (
                    "rejected",
                    "applied" if row["kind"] == "filter_set" else "stored",
                ):
                    raise Conflict
                reason = receipt.get("reason")
                # A receipt for an older in-flight version cannot restore it.
                if row["status"] == "pending":
                    db.execute(
                        "UPDATE deliveries SET status=?,reason=? WHERE id=?", (status, reason, uid)
                    )
                elif row["status"] not in ("expired", "superseded") and (
                    row["status"],
                    row["reason"],
                ) != (status, reason):
                    raise Conflict
                confirmed.append(uid)
            rows = self._pending(db, device)
            # A successful empty poll is activity too. Roll back with any failed batch.
            db.execute(
                """INSERT INTO device_activity(scope,device,last_sync) VALUES(?,?,?)
                   ON CONFLICT(scope,device) DO UPDATE SET last_sync=excluded.last_sync""",
                (self.scope, device, int(time.time())),
            )
            result = {
                "version": 1,
                "kind": "sync_result",
                "device_id": device,
                "request_id": batch.request_id,
                "accepted_ids": accepted,
                "receipt_ids": confirmed,
                "deliveries": rows[:20],
                "more": len(rows) > 20,
            }
            self.register_device(db, device, platform, model)
            if platform in PLATFORMS:
                result["device_names"] = {
                    key: name
                    for key, name in self._names(db).items()
                    if key == device or "messages" in self.members[key].receive
                }
            if preferences:
                result["notification_policy"] = self.cfg.notification_policy.model_dump() | {
                    "collect": collect
                }
            return result

    def alerts(self):
        with self.db() as db:
            ids = ",".join("?" for _ in self.members)
            rows = db.execute(
                f"""SELECT device,alert_id,payload FROM events WHERE device IN ({ids}) AND scope=? AND ack=0
                         AND expires>? AND alert_id IS NOT NULL ORDER BY rowid""",
                (*self.members, self.scope, time.time()),
            )
            result = []
            for row in rows:
                ev = json.loads(row["payload"])
                if ev["type"] == "personal.notification" and not self.cfg.collects(
                    ev["data"].get("channel") or "notifications", row["device"]
                ):
                    continue
                result.append(
                    {
                        "alert_id": row["alert_id"],
                        "time": ev["time"],
                        "text": ev["data"]["text"],
                        "scope_id": self.scope,
                    }
                )
                if len(result) == 20:
                    break
            return result

    def ack(self, uid):
        with self.db(write=True) as db:
            ids = ",".join("?" for _ in self.members)
            return (
                db.execute(
                    f"UPDATE events SET ack=1 WHERE device IN ({ids}) AND scope=? AND alert_id=?",
                    (*self.members, self.scope, uid),
                ).rowcount
                == 1
            )
