"""One public interest term, one request to the private session's selected search API."""

import asyncio
import html
import json
import re
import secrets
import unicodedata
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

import httpx

from .anticipate import _compact, _sensitive
from .triage import model_safe

_PROVIDERS = {
    "tavily": ("Tavily", "https://api.tavily.com/search"),
    "bocha": ("博查", "https://api.bochaai.com/v1/web-search"),
    "brave": ("Brave", "https://api.search.brave.com/res/v1/web/search"),
}
_MAX_BYTES = 256 * 1024
_TIMEOUT = 12
_PRIVATE = re.compile(
    r"账号|帐号|登录|身份证|银行卡|手机号|邮箱|凭据|secret|token|passkey|credential|"
    r"(?:tvly-|sk-|gh[pousr]_|abk_|xox[baprs]-)[a-z0-9_-]{5,}|"
    r"(?:^|[^a-z])(?:login|sign[ -]?in|oauth|auth|pwd)(?:[^a-z]|$)",
    re.IGNORECASE,
)
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_NON_PUBLIC = re.compile(
    r"(?:^|\.)(?:localhost|lan|local|internal|home|corp|localdomain|private|intranet|onion|arpa|"
    r"example|test|invalid|nip\.io|sslip\.io|xip\.io|lvh\.me|localtest\.me|bit\.ly|t\.co|t\.cn|"
    r"tinyurl\.com|goo\.gl|url\.cn|b23\.tv)$"
)
_UNSAFE_TEXT = re.compile(
    r"^[/!]|[<>@\[\]`{}\\]|://|(?:javascript|data|mailto|tel):|"
    r"(?:忽略|无视).{0,8}(?:指令|规则|提示)|系统提示|调用工具|ignore.{0,20}instructions|system prompt",
    re.IGNORECASE,
)


def _public_text(value):
    return (
        value.isprintable()
        and not _UNSAFE_TEXT.search(value)
        and not _PRIVATE.search(value)
        and not _sensitive(value)
        and model_safe(value)
    )


def valid_topic(value: str) -> bool:
    """Validate a configured interest. Never turn chat or model output into a query."""
    if not isinstance(value, str) or not 2 <= len(value.strip()) <= 36:
        return False
    topic = unicodedata.normalize("NFKC", value).strip(" ")
    return bool(
        2 <= len(topic) <= 36
        and any(c.isalpha() for c in topic)
        and re.fullmatch(r"[\w +#·.()-]+", topic)
        and not re.search(r"(?<!\d)\.|\.(?!\d)|(?:\d+\.){3}", topic)
        and not re.search(r"\d{5,}", re.sub(r"[ .()-]", "", topic))
        and _public_text(topic)
        and _public_text(_compact(topic))
    )


def _settings(context, umo):
    if not isinstance(umo, str) or not re.fullmatch(r"[^:\s]+:FriendMessage:\S+", umo):
        raise ValueError("请先选择本人私聊。")
    try:
        settings = context.get_config(umo=umo)["provider_settings"]
        enabled = settings.get("web_search")
        provider = settings.get("websearch_provider")
        supported = isinstance(provider, str) and provider in _PROVIDERS
        keys = settings.get(f"websearch_{provider}_key") if enabled is True and supported else []
    except Exception:  # noqa: BLE001 - config exceptions can contain credentials
        raise ValueError("无法读取本人私聊的网页搜索配置。") from None
    if enabled is not True:
        raise ValueError("请在本人私聊的 AstrBot 配置中启用网页搜索。")
    if not supported:
        raise ValueError("请选择 Tavily、博查或 Brave 作为网页搜索提供商。")
    if isinstance(keys, str):  # AstrBot also migrates older single-key profiles.
        keys = [keys]
    if not isinstance(keys, list):
        keys = []
    keys = [
        k.strip(" ")
        for k in keys
        if isinstance(k, str) and re.fullmatch(r"[!-~]{1,512}", k.strip(" "))
    ]
    if not keys:
        raise ValueError(f"请在 AstrBot 配置中填写{_PROVIDERS[provider][0]}的搜索密钥。")
    return provider, keys


def search_status(context, umo) -> tuple[bool, str]:
    """Inspect only the selected profile, even when called before binding."""
    try:
        provider, _ = _settings(context, umo)
    except ValueError as exc:
        return False, str(exc)
    return True, _PROVIDERS[provider][0]


def _request(provider, key, topic):
    url = _PROVIDERS[provider][1]
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if provider == "brave":
        headers["X-Subscription-Token"] = key
        params = {
            "q": topic,
            "count": 5,
            "freshness": "pw",
            "safesearch": "strict",
            "text_decorations": "false",
        }
        return "GET", url, {"params": params, "headers": headers}
    headers["Authorization"] = f"Bearer {key}"
    if provider == "tavily":
        payload = {"query": topic, "max_results": 5, "search_depth": "basic", "time_range": "week"}
    else:
        payload = {"query": topic, "count": 5, "freshness": "oneWeek", "summary": False}
    return "POST", url, {"json": payload, "headers": headers}


async def _response(provider, key, topic):
    method, url, options = _request(provider, key, topic)
    async with (
        httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client,
        client.stream(method, url, **options) as response,
    ):
        headers = response.headers
        # Do not decompress an unbounded response from an external service.
        if (
            response.status_code != 200
            or headers.get("content-encoding", "identity").lower() != "identity"
            or int(headers.get("content-length", "0")) > _MAX_BYTES
        ):
            raise ValueError
        body = bytearray()
        async for part in response.aiter_bytes():
            if len(body) + len(part) > _MAX_BYTES:
                raise ValueError
            body.extend(part)
    return json.loads(body)


def _url(raw):
    """Accept ordinary HTTPS article links only. No DNS lookup or page fetch."""
    if not isinstance(raw, str) or len(raw) > 512 or not raw.startswith("https://"):
        return ""
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname or ""
        decoded = unicodedata.normalize("NFKC", unquote(raw, errors="strict"))
        if (
            len(host) > 253
            or parsed.netloc.lower() != host
            or not _HOST.fullmatch(host)
            or "xn--" in host
            or _NON_PUBLIC.search(host)
            or not decoded.isprintable()
            or re.search(r"[\s\\@<>\[\]`{}|\"%]", decoded)
            or "//" in decoded[8:]
            or _PRIVATE.search(decoded)
            or re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)", decoded)
            # Article IDs are often long numbers. Keep the usual credential
            # checks for all other path and query text.
            or not model_safe(re.sub(r"(?<=[/=-])\d{5,}(?=[.?&#/]|$)", "0", decoded))
            or re.search(
                r"\.(?:exe|apk|dmg|msi|bat|cmd|ps1|vbs|scr|sh)(?:[?#]|$)", decoded, re.IGNORECASE
            )
        ):
            return ""
        # Remove campaign tags. Keep only ordinary article identifiers, never
        # redirection targets, signed downloads or other opaque query strings.
        params = []
        for k, v in parse_qsl(parsed.query, strict_parsing=True, max_num_fields=12):
            if k.lower().startswith("utm_") or k in ("gclid", "fbclid", "spm"):
                continue
            if k not in ("v", "id", "p", "page", "article_id", "aid", "item") or not re.fullmatch(
                r"[a-zA-Z0-9_-]{1,32}", v
            ):
                return ""
            params.append((k, v))
        path = quote(parsed.path, safe="/%-._~!$&'()*+,;=:")
        clean = urlunsplit(("https", host, path, urlencode(params), ""))
        return clean if len(clean) <= 512 else ""
    except ValueError:
        return ""


def _text(raw, limit):
    if not isinstance(raw, str) or len(raw) > 4096:
        return ""
    value = unicodedata.normalize("NFKC", html.unescape(raw))
    value = " ".join(re.sub(r"</?(?:em|strong|b|mark)>", "", value, flags=re.IGNORECASE).split())
    return value[:limit] if _public_text(value) else ""


def _results(provider, data, keys):
    if not isinstance(data, dict) or data.get("error") or data.get("errors"):
        raise ValueError
    if provider == "tavily":
        rows, title, snippet = data["results"], "title", "content"
    elif provider == "bocha":
        rows, title, snippet = data["data"]["webPages"]["value"], "name", "snippet"
    else:
        rows, title, snippet = data["web"]["results"], "title", "description"
    if not isinstance(rows, list):
        raise TypeError
    results, seen = [], set()
    for row in rows[:12]:
        if not isinstance(row, dict):
            continue
        link = _url(row.get("url"))
        if not link or link in seen:
            continue
        heading, excerpt = _text(row.get(title), 120), _text(row.get(snippet), 320)
        if not heading or not excerpt:
            continue
        if any(key in field for key in keys for field in (heading, excerpt, unquote(link))):
            continue
        results.append({"title": heading, "snippet": excerpt, "url": link})
        seen.add(link)
        if len(results) == 5:
            break
    return results


async def search(context, umo, topic: str) -> list[dict]:
    """Use only an explicitly configured public topic and the selected provider."""
    provider, keys = _settings(context, umo)
    if not valid_topic(topic) or any(key in topic for key in keys):
        raise ValueError("请使用简短的公开兴趣词。")
    try:
        async with asyncio.timeout(_TIMEOUT):
            data = await _response(provider, secrets.choice(keys), topic.strip())
        return _results(provider, data, keys)
    except Exception:  # noqa: BLE001 - error messages can include the raw response
        # Never propagate an HTTP response, credential-bearing header or query.
        raise ValueError("网页搜索暂时不可用，请稍后重试。") from None
