"""Expose the device, browser and invitation routes via TLS. Keep /v1/plugin private."""

import asyncio
import re
import secrets
import time
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from jwcrypto.common import JWException
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from . import pairing
from .protocol import (
    BROWSER_KID,
    ID,
    ContextCompare,
    ContextSearch,
    MailRequest,
    PeerRequest,
    Strict,
    Visit,
    decode,
    identify,
    pack,
    unpack,
    validate_upload,
)
from .store import PLATFORMS, Conflict, Store


def _model(headers):
    """An optional product label, never an identity or permission."""
    values = headers.getlist("X-PSync-Model")
    if len(values) != 1 or not 1 <= len(values[0]) <= 342:
        return None
    try:
        label = decode(values[0]).decode("utf8").strip()
    except ValueError:
        return None
    if (
        not 1 <= len(label) <= 64
        or not any(c.isalpha() for c in label)
        or not all(c.isalnum() or c in " .,()+/_-" for c in label)
        or label.casefold()
        in {
            "unknown",
            "default",
            "oem",
            "none",
            "n/a",
            "null",
            "system product name",
            "default string",
            "to be filled by o.e.m.",
            "not applicable",
        }
        or re.search(
            r"[0-9]{10}|(?i:[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}|(?:[a-f0-9]{2}-){5}[a-f0-9]{2})",
            label,
        )
    ):
        return None
    return label


class Notice(Strict):
    text: str = Field(min_length=1, max_length=1000)
    ttl_seconds: int = Field(default=3600, ge=60, le=604800)
    target: ID | None = None


class Filters(Strict):
    rules: list[dict] = Field(max_length=32)


def create_app(cfg, path, *, store=None, mail=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    if store is None:
        store = Store(path, cfg)
    pairing.prepare(store)
    devices = {device.kid: device for device in cfg.members().values()}

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": "conflict"}, 409)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse(
            {"detail": "invalid request"}, 422, headers={"Cache-Control": "no-store"}
        )

    @app.get("/health")
    def health():
        return {"ok": True}

    def decrypt(raw, kid, key):
        try:
            return unpack(raw.decode("ascii"), kid, key)
        except (JWException, ValueError, TypeError, KeyError, RecursionError):
            raise HTTPException(401, "invalid envelope") from None

    def parse_request(raw):
        try:
            peer = identify(raw.decode("ascii"), devices)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise HTTPException(401, "invalid envelope") from None
        obj = decrypt(raw, peer.kid, peer.up_key)
        try:
            return peer, validate_upload(obj, cfg, peer.device_id)
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(422, "invalid upload") from None

    def sync(peer, batch, preferences, platform, model):
        try:
            result = (
                store.peer_request(batch)
                if isinstance(batch, PeerRequest)
                else store.sync(batch, preferences=preferences, platform=platform, model=model)
            )
        except ValueError:
            raise HTTPException(422, "invalid request") from None
        return sealed_response(peer, result)

    def sealed_response(peer, result):
        reply = pack(result, peer.kid, peer.down_key)
        return Response(reply, media_type="application/jose", headers={"Cache-Control": "no-store"})

    async def envelope(request, limit, mime="application/jose"):
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != mime:
            raise HTTPException(415)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise HTTPException(413)
            data.extend(chunk)
        return data

    @app.post("/v1/pair")
    async def redeem(request: Request):
        proof = await envelope(request, 32, "application/octet-stream")
        sealed = await run_in_threadpool(pairing.redeem, store, proof)
        return Response(
            sealed,
            status_code=200 if sealed else 410,
            media_type="application/jose",
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/v1/sync")
    async def device(request: Request):
        peer, batch = await run_in_threadpool(
            parse_request, await envelope(request, 2 * 1024 * 1024)
        )
        if isinstance(batch, MailRequest):
            data = {"error": "请使用 AstrBot 内置接收器。"}
            if mail:
                data = await mail(store, batch)
            return await run_in_threadpool(
                sealed_response,
                peer,
                {
                    "version": 1,
                    "kind": "mail_result",
                    "device_id": peer.device_id,
                    "request_id": batch.request_id,
                    "data": data,
                },
            )
        # Legacy clients require the original exact sync_result field set.
        preferences = request.headers.getlist("X-PSync-Preferences") == ["1"]
        platforms = request.headers.getlist("X-PSync-Platform")
        platform = platforms[0] if len(platforms) == 1 else None
        model = _model(request.headers) if platform in PLATFORMS else None
        return await run_in_threadpool(sync, peer, batch, preferences, platform, model)

    def visit(raw):
        obj = decrypt(raw, BROWSER_KID, cfg.browser_key)
        try:
            if not isinstance(obj, dict) or type(obj.get("version")) is not int:
                raise ValueError
            page = Visit.model_validate(obj)
            if not -120 <= time.time() - page.time.timestamp() <= 600:
                raise ValueError
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise HTTPException(422, "invalid visit") from None
        store.visit(page)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.post("/v1/browser/visits")
    async def browser(request: Request):
        if cfg.browser_key is None:
            raise HTTPException(404)
        return await run_in_threadpool(visit, await envelope(request, 4096))

    def authorize(authorization: Annotated[str, Header()] = ""):
        if not secrets.compare_digest(
            authorization.encode(), ("Bearer " + cfg.plugin_token).encode()
        ):
            raise HTTPException(401, headers={"Cache-Control": "no-store"})

    api = APIRouter(prefix="/v1/plugin", dependencies=[Depends(authorize)])

    @api.post("/context/search")
    def context_search(body: ContextSearch):
        headers = {"Cache-Control": "no-store"}
        if not cfg.context_sources:
            raise HTTPException(403, headers=headers)
        return JSONResponse({"items": store.search_context(body)}, headers=headers)

    @api.post("/context/compare")
    def context_compare(body: ContextCompare):
        headers = {"Cache-Control": "no-store"}
        if cfg.browser_key is None or not {"browser", body.source}.issubset(cfg.context_sources):
            raise HTTPException(403, headers=headers)
        return JSONResponse({"items": store.compare_context(body)}, headers=headers)

    @api.get("/browser/recent")
    def recent():
        if cfg.browser_key is None:
            raise HTTPException(404)
        return JSONResponse({"visits": store.recent_pages()}, headers={"Cache-Control": "no-store"})

    def publish(kind, payload, key):
        try:
            return store.publish(kind, payload.model_dump(exclude_none=True), str(key or uuid4()))
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(422, "invalid delivery") from None

    @api.post("/notices")
    def notice(body: Notice, idempotency_key: Annotated[UUID | None, Header()] = None):
        # Explicit null or an empty target must never turn into a broadcast.
        if not body.text.strip() or ("target" in body.model_fields_set and not body.target):
            raise HTTPException(422)
        return publish("notice", body, idempotency_key)

    @api.post("/filters")
    def filters(body: Filters, idempotency_key: Annotated[UUID | None, Header()] = None):
        for rule in body.rules:
            if not cfg.allow_drop and rule.get("action") == "drop":
                raise HTTPException(403)
            if "value" in rule and (
                not isinstance(rule["value"], str) or not rule["value"].strip()
            ):
                raise HTTPException(422)
        return publish("filter_set", body, idempotency_key)

    @api.get("/deliveries/{delivery_id}")
    def status(delivery_id: str):
        result = store.status(delivery_id)
        if result is None:
            raise HTTPException(404)
        return result

    @api.get("/alerts")
    async def alerts(request: Request, wait: Annotated[int, Query(ge=0, le=25)] = 0):
        deadline = time.monotonic() + wait
        while True:
            items = await run_in_threadpool(store.alerts)
            remaining = deadline - time.monotonic()
            if items or remaining <= 0 or await request.is_disconnected():
                return {"alerts": items}
            await asyncio.sleep(min(1, remaining))

    @api.post("/alerts/{alert_id}/ack")
    def ack(alert_id: str):
        if not store.ack(alert_id):
            raise HTTPException(404)
        return {"ok": True}

    app.include_router(api)
    return app
