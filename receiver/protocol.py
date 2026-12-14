"""Strict, version-bound messages shared by the receiver and its integration tests."""

import base64
import json
import re
import secrets
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, get_args
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker
from jwcrypto import jwe, jwk
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

SCHEMA = json.loads((Path(__file__).parents[1] / "protocol/device-sync-v1.schema.json").read_text())
DELIVERY = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
ID = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
BROWSER_KID = "browser.1"
Channel = Literal["messages", "notifications", "wechat", "qq", "chat", "browser"]
Capture = Literal["notifications", "wechat", "qq", "chat"]


def canonical(obj):
    return json.dumps(
        obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate key")
    return obj


def decode(segment):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", segment):
        raise ValueError("invalid base64url")
    value = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    if base64.urlsafe_b64encode(value).rstrip(b"=").decode() != segment:
        raise ValueError("noncanonical base64url")
    return value


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _device_label(value: str) -> str:
    if value and (not value.isprintable() or not value.strip()):
        raise ValueError("invalid device label")
    return value.strip()


DeviceLabel = Annotated[str, Field(max_length=24), AfterValidator(_device_label)]


class DeviceKeys(Strict):
    device_id: ID
    label: DeviceLabel = ""
    revision: int = Field(default=1, ge=1)
    up_key: str
    down_key: str
    receive: list[Channel] = Field(default_factory=lambda: ["messages"])
    mail_allowed: bool = False

    @property
    def kid(self):
        return f"{self.device_id}.{self.revision}"


class NotificationPolicy(Strict):
    paused: bool = False
    display: Literal["hidden", "inbox", "home", "alert"] = "inbox"


class Settings(DeviceKeys):
    url: str
    scope_id: ID
    devices: list[DeviceKeys] = Field(default_factory=list, max_length=15)
    retired: list[ID] = Field(default_factory=list)
    collectors: dict[Capture, ID] = Field(default_factory=dict)
    extra_collectors: dict[Capture, Annotated[list[ID], Field(max_length=15)]] = Field(
        default_factory=dict
    )
    notification_policy: NotificationPolicy = Field(default_factory=NotificationPolicy)
    context_sources: list[Channel] = Field(default_factory=list)
    plugin_token: str = Field(min_length=40, pattern=r"^[a-zA-Z0-9_-]+$")
    browser_key: str | None = None
    allow_drop: bool = False
    alert_minutes: int = Field(default=30, ge=1, le=1440)

    @model_validator(mode="after")
    def check(self):
        u = urlsplit(self.url)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username is not None
            or u.path not in ("", "/")
            or u.query
            or u.fragment
            or u.port == 0
        ):
            raise ValueError("expected HTTPS origin")
        peers = self.members()
        if (
            len(peers) != len(self.devices) + 1
            or set(peers).intersection(self.retired)
            or not set(self.collectors.values()).issubset(peers)
            or any(
                len(set(others)) != len(others)
                or not set(others).issubset(peers)
                or self.collectors.get(source, self.device_id) in others
                for source, others in self.extra_collectors.items()
            )
            or ("browser" in peers and self.browser_key is not None)
        ):
            raise ValueError("invalid device registry")
        keys = [k for d in peers.values() for k in (d.up_key, d.down_key)]
        if self.browser_key is not None:
            keys.append(self.browser_key)
        if len({*keys, self.plugin_token}) != len(keys) + 1:
            raise ValueError("keys must be independent")
        if any(len(decode(k)) != 32 for k in keys):
            raise ValueError("invalid key length")
        return self

    def members(self):
        return {d.device_id: d for d in (self, *self.devices)}

    def collects(self, source: Capture, device: str) -> bool:
        """Assignment survives a pause, which only stops new uploads."""
        return source in get_args(Capture) and (
            self.collectors.get(source, self.device_id) == device
            or device in self.extra_collectors.get(source, ())
        )

    def notification_sources(self, device):
        if self.notification_policy.paused:
            return []
        return [key for key in get_args(Capture) if self.collects(key, device)]

    def pairing(self, device=None):
        d = self.members()[device or self.device_id]
        return d.model_dump(include={"device_id", "up_key", "down_key"}) | {
            "url": self.url,
            "scope_id": self.scope_id,
            "kid": d.kid,
        }

    def browser_pairing(self):
        if self.browser_key is None:
            raise ValueError("browser disabled")
        return {"url": self.url, "kid": BROWSER_KID, "key": self.browser_key}

    @classmethod
    def generate(cls, url, device_id="phone_1", scope_id="project_chat"):
        return cls(
            url=url,
            device_id=device_id,
            scope_id=scope_id,
            up_key=secrets.token_urlsafe(32),
            down_key=secrets.token_urlsafe(32),
            plugin_token=secrets.token_urlsafe(32),
        )


class ContextSearch(Strict):
    query: str = Field(min_length=1, max_length=120)
    days: int = Field(default=7, ge=1, le=30)
    limit: int = Field(default=10, ge=1, le=20)
    sources: list[Channel] = Field(default_factory=list, max_length=6)

    @field_validator("query")
    @classmethod
    def nonempty(cls, value):
        if not value.strip() or not value.isprintable():
            raise ValueError("invalid query")
        return value


class ContextCompare(Strict):
    source: Literal["wechat", "qq", "chat"]
    day: Literal["yesterday", "today"]
    utc_offset_minutes: int = Field(ge=-720, le=840)


class Visit(Strict):
    version: Literal[1]
    kind: Literal["visit"]
    host: str = Field(min_length=3, max_length=253)
    title: str = Field(min_length=1, max_length=120)
    time: AwareDatetime

    @field_validator("host")
    @classmethod
    def hostname(cls, value):
        labels = value.split(".")
        if (
            len(labels) < 2
            or labels[-1] in {"localhost", "local", "internal", "lan", "home"}
            or labels[-1].isdigit()
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels)
        ):
            raise ValueError("expected DNS name")
        return value

    @field_validator("title")
    @classmethod
    def page_title(cls, value):
        if any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value):
            raise ValueError("invalid title")
        title = " ".join(unicodedata.normalize("NFKC", value).split())
        if not 1 <= len(title) <= 120 or re.search(
            r"[\\/@=]|www\.|[?#&][\w.-]+|验证码|校验码|密码|密钥|口令|支付|登录|"
            r"登入|令牌|邮箱|收件箱|password|passcode|sign[- ]?in|login|bearer|otp|token|\d{4,}",
            re.sub(r"[\s-]", "", title),
            re.IGNORECASE,
        ):
            raise ValueError("invalid title")
        return title

    @field_validator("time", mode="before")
    @classmethod
    def utc_timestamp(cls, value):
        if not isinstance(value, str) or not value.endswith("Z"):
            raise ValueError("expected UTC timestamp")
        return datetime.fromisoformat(value)


class EventData(Strict):
    scope_id: ID
    text: str = Field(min_length=1, max_length=2000)
    expedite: bool
    channel: Literal["wechat", "qq", "chat"] | None = None


class Event(Strict):
    specversion: Literal["1.0"]
    id: ID
    source: str
    type: Literal["personal.notification", "personal.test", "personal.sms", "personal.note"]
    time: AwareDatetime
    data: EventData


class Upload(Strict):
    version: Literal[1]
    kind: Literal["sync"]
    device_id: ID
    request_id: ID
    events: list[Event] = Field(max_length=50)
    receipts: list[dict] = Field(max_length=50)


class PeerRequest(Strict):
    version: Literal[1]
    device_id: ID
    request_id: str = Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
    )


class Peers(PeerRequest):
    kind: Literal["peers"]


class MailRequest(PeerRequest):
    kind: Literal["mail"]
    data: dict = Field(max_length=8, repr=False)


class Send(PeerRequest):
    kind: Literal["send"]
    target: ID
    text: str = Field(min_length=1, max_length=1000)

    @field_validator("text")
    @classmethod
    def message(cls, value):
        if not value.strip() or any(
            unicodedata.category(c) == "Cc" and c not in "\r\n\t" for c in value
        ):
            raise ValueError("invalid message")
        return value


def pack(obj, kid, key):
    token = jwe.JWE(
        plaintext=canonical(obj),
        protected={"alg": "dir", "enc": "A256GCM", "kid": kid},
        algs=["dir", "A256GCM"],
    )
    token.add_recipient(jwk.JWK(kty="oct", k=key))
    return token.serialize(compact=True)


def unpack(raw, kid, key):
    header, cek, iv, ciphertext, tag = raw.split(".")
    if (
        len(header) > 1024
        or cek
        or len(decode(iv)) != 12
        or len(decode(tag)) != 16
        or not decode(ciphertext)
    ):
        raise ValueError("bad compact JWE")
    if json.loads(decode(header), object_pairs_hook=_unique) != {
        "alg": "dir",
        "enc": "A256GCM",
        "kid": kid,
    }:
        raise ValueError("bad header")
    token = jwe.JWE(algs=["dir", "A256GCM"])
    token.deserialize(raw, key=jwk.JWK(kty="oct", k=key))
    obj = json.loads(token.payload.decode(), object_pairs_hook=_unique)
    return obj


def identify(raw, devices):
    # A key selector only. unpack() still authenticates the entire protected header.
    header, sep, _ = raw.partition(".")
    if not sep or len(header) > 1024:
        raise ValueError("invalid header")
    obj = json.loads(decode(header), object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise TypeError("invalid header")
    return devices[obj["kid"]]


def validate_upload(obj, cfg, device=None):
    if not isinstance(obj, dict) or type(obj.get("version")) is not int:
        raise ValueError("bad packet")
    device = device or cfg.device_id
    commands = {"peers": Peers, "send": Send, "mail": MailRequest}
    if obj.get("kind") in commands:
        request = commands[obj["kind"]].model_validate_json(canonical(obj))
        if request.device_id != device:
            raise ValueError("device mismatch")
        return request
    batch = Upload.model_validate_json(canonical(obj))
    if batch.device_id != device or any(
        e.source != "urn:device:" + device
        or e.data.scope_id != cfg.scope_id
        or (e.data.channel is not None and e.type != "personal.notification")
        or not e.data.text.strip()
        for e in batch.events
    ):
        raise ValueError("device or scope mismatch")
    for r in batch.receipts:
        if (
            r.get("kind") != "receipt"
            or r.get("device_id") != device
            or type(r.get("version")) is not int
            or not DELIVERY.is_valid(r)
        ):
            raise ValueError("invalid receipt")
    for keys in ([e.id for e in batch.events], [r["delivery_id"] for r in batch.receipts]):
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate batch item")
    return batch
