"""Share a public listener without exposing profile IDs or forwarding to multiple apps."""

import asyncio
import hashlib
import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

from jwcrypto.common import JWException
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect, Request
from starlette.responses import PlainTextResponse, Response

from . import mcp
from .runtime import _PUBLIC, _receiver

_CALENDAR = "/v1/calendar/oauth/google"
_MAIL = "/v1/mail/oauth/"
_PAIR = "/v1/pair"
_BROWSER = "/v1/browser/visits"
_LIMITS = {_PAIR: 32, _BROWSER: 4096, "/v1/sync": 2 * 1024 * 1024, "/mcp": mcp._MAX_BODY}
_PRIVATE = {"Cache-Control": "no-store"}


def _only(matches):
    first = next(matches, None)
    return first if next(matches, None) is None else None


def _has_ticket(manager, digest):
    # Read only the proof hash. pairing.redeem owns expiration, fingerprint checks
    # and atomic consumption in the selected receiver's transaction.
    with manager._lock:
        store = manager._store
        with store.db() as db:
            return (
                db.execute(
                    "SELECT 1 FROM pairing_tickets WHERE scope=? AND ticket=? AND expires>?",
                    (store.scope, digest, time.time()),
                ).fetchone()
                is not None
            )


def _matches(protocol, envelope, kid, key):
    try:
        protocol.unpack(envelope, kid, key)
        return True
    except (JWException, ValueError, TypeError, KeyError, RecursionError):
        return False


def _recipient(managers, path, body):
    """Read-only selection off the host loop. Never try a write to discover the owner."""
    if path == _PAIR:
        if len(body) != 32:
            return None
        digest = hashlib.sha256(body).digest()
        return _only(manager for manager in managers if _has_ticket(manager, digest))

    _, protocol = _receiver()
    candidates = {}
    for manager in managers:
        with manager._lock:
            store = manager._store
            if path == _BROWSER:
                key = store.cfg.browser_key
                if key:
                    candidates.setdefault(protocol.BROWSER_KID, []).append((manager, key))
            else:
                for peer in store.members.values():
                    candidates.setdefault(peer.kid, []).append((manager, peer.up_key))
    try:
        raw = body.decode("ascii")
        kid = protocol.identify(raw, {k: k for k in candidates})
    except (ValueError, TypeError, KeyError, RecursionError):
        return None
    # The kid can repeat across profiles, especially for legacy phone_1 devices.
    # Even a valid envelope must not be dispatched if two profiles share a key.
    return _only(manager for manager, key in candidates[kid] if _matches(protocol, raw, kid, key))


def _mcp_recipient(managers, token):
    return _only(m for m in managers if m.mcp_access(token) is not None)


class SharedGateway:
    """Resolve enabled centers afresh for every request, including keep-alive traffic."""

    def __init__(self, centers):
        self._centers = centers

    def _managers(self):
        return tuple(
            center.runtime.manager
            for center in self._centers()
            if center.runtime and center.runtime.listening
        )

    async def calendar_callback(self, scope, receive, send):
        return await self._callback("calendar", scope, receive, send)

    async def mail_callback(self, scope, receive, send):
        return await self._callback("oauth", scope, receive, send)

    async def _callback(self, service, scope, receive, send):
        # The Dashboard's exact GET route passes only path and query_string.
        path = scope["path"]
        if scope.get("method", "GET") != "GET" or not (
            path == _CALENDAR if service == "calendar" else path.startswith(_MAIL)
        ):
            return await Response(status_code=404, headers=_PRIVATE)(scope, receive, send)
        try:
            query = scope["query_string"]
            if len(query) > 32768:
                raise ValueError
            args = parse_qs(query.decode("ascii"), keep_blank_values=True, max_num_fields=32)
            [state] = args["state"]
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}", state):
                raise ValueError
            now = time.monotonic()
            # Calendar can be authorized on the Dashboard without a listening receiver.
            services = (getattr(center, service) for center in self._centers())
            owner = _only(
                auth
                for auth in services
                for flow in auth.pending.values()
                if flow.deadline > now
                and secrets.compare_digest(flow.state, state)
                and urlsplit(flow.uri).path == path
            )
        except (KeyError, ValueError):
            owner = None
        if owner is None:
            return await PlainTextResponse(
                "授权链接无效。",
                status_code=400,
                headers={
                    **_PRIVATE,
                    "Referrer-Policy": "no-referrer",
                    "X-Content-Type-Options": "nosniff",
                },
            )(scope, receive, send)
        # No await between lookup and callback. The existing flow consumes its own
        # state synchronously and still requires the initiating owner's confirmation.
        return await owner.callback(scope, receive, send)

    async def _mcp(self, managers, scope):
        headers = Headers(scope=scope)
        if scope["query_string"] or len(headers.getlist("origin")) > 1:
            return Response(status_code=400, headers=_PRIVATE)
        if scope["method"] != "POST":
            return Response(status_code=405, headers={**_PRIVATE, "Allow": "POST"})
        values = headers.getlist("authorization")
        proof = mcp._BEARER.fullmatch(values[0]) if len(values) == 1 else None
        try:
            manager = await asyncio.to_thread(_mcp_recipient, managers, proof[1]) if proof else None
        except Exception:  # noqa: BLE001 - fail closed if any receiver cannot check this grant
            return Response(status_code=503, headers=_PRIVATE)
        if manager is None or manager not in self._managers():
            return Response(status_code=401, headers={**_PRIVATE, "WWW-Authenticate": "Bearer"})
        return manager

    async def __call__(self, scope, receive, send):
        method, path = scope["method"], scope["path"]
        if method == "GET" and path == _CALENDAR:
            return await self.calendar_callback(scope, receive, send)
        if method == "GET" and path.startswith(_MAIL):
            return await self.mail_callback(scope, receive, send)
        if path != "/mcp" and (method, path) not in _PUBLIC:
            return await Response(status_code=404, headers=_PRIVATE)(scope, receive, send)
        managers = self._managers()
        if not managers:
            return await Response(status_code=503, headers=_PRIVATE)(scope, receive, send)
        if path == "/health":
            return await managers[0].app(scope, receive, send)
        if path == _BROWSER and not any(m._store.cfg.browser_key for m in managers):
            return await Response(status_code=404, headers=_PRIVATE)(scope, receive, send)

        request = Request(scope, receive)
        if path == "/mcp":
            manager = await self._mcp(managers, scope)
            if isinstance(manager, Response):
                return await manager(scope, receive, send)
        else:
            mime = "application/octet-stream" if path == _PAIR else "application/jose"
            types = request.headers.getlist("content-type")
            if len(types) != 1 or types[0].split(";")[0].strip().lower() != mime:
                return await Response(status_code=415, headers=_PRIVATE)(scope, receive, send)
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > _LIMITS[path]:
                    return await Response(status_code=413, headers=_PRIVATE)(scope, receive, send)
                body.extend(chunk)
        except ClientDisconnect:
            return
        if path != "/mcp":
            try:
                manager = (
                    managers[0]
                    if len(managers) == 1
                    else await asyncio.to_thread(_recipient, managers, path, body)
                )
            except Exception:  # noqa: BLE001 - no credentials, DB details or plaintext in errors
                return await Response(status_code=503, headers=_PRIVATE)(scope, receive, send)
        # A profile could have been disabled or replaced during a slow upload.
        # Never reassign an in-flight request across that boundary.
        if managers != self._managers():
            return await Response(status_code=503, headers=_PRIVATE)(scope, receive, send)
        if manager is None:
            if path == _PAIR:
                return await Response(
                    status_code=410, media_type="application/jose", headers=_PRIVATE
                )(scope, receive, send)
            return await Response(status_code=401, headers=_PRIVATE)(scope, receive, send)

        async def replay():
            nonlocal body
            if body is not None:
                payload = bytes(body)
                body = None
                return {"type": "http.request", "body": payload, "more_body": False}
            return await receive()

        # The selected app performs full validation against the *current* config.
        if path == "/mcp":
            return await mcp.serve_mcp(manager, scope, replay, send)
        return await manager.app(scope, replay, send)
