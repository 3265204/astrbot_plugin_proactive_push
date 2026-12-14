"""Fixed endpoints and confidential-client OAuth. No account storage or logging."""

import hashlib
import hmac
import json
import re
import time
from urllib.parse import unquote_plus, urlencode, urlsplit
from uuid import UUID

import httpx
from jwcrypto import jwk, jwt
from jwcrypto.common import base64url_encode


def _mail(label, imap, smtp, sasl, port=465):
    return {
        "label": label,
        "imap_server": imap,
        "smtp_server": smtp,
        "smtp_port": port,
        "smtp_use_ssl": port == 465,
        "sasl": sasl,
    }


PROVIDERS = {
    "google": _mail("Gmail", "imap.gmail.com", "smtp.gmail.com", "XOAUTH2"),
    "microsoft": _mail(
        "Outlook / Microsoft 365", "outlook.office365.com", "smtp.office365.com", "XOAUTH2", 587
    ),
    "yahoo": _mail("Yahoo Mail", "imap.mail.yahoo.com", "smtp.mail.yahoo.com", "OAUTHBEARER"),
    "aol": _mail("AOL Mail", "imap.aol.com", "smtp.aol.com", "OAUTHBEARER"),
}

# Pinned from the providers' OIDC discovery documents. Never follow a URL from a token.
_MS = "https://login.microsoftonline.com"
_GMAIL = "https://mail.google.com/"
CALENDAR = "google_calendar"
CALENDAR_MANAGE = "google_calendar_manage"
CALENDAR_SCOPES = {
    CALENDAR: ("https://www.googleapis.com/auth/calendar.events.readonly",),
    CALENDAR_MANAGE: (
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    ),
}
_GOOGLE = ("google", *CALENDAR_SCOPES)
_EXCHANGE = "https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send"
_ENDPOINTS = {
    "google": (
        "https://accounts.google.com/o/oauth2/v2/auth",
        "https://oauth2.googleapis.com/token",
        "https://www.googleapis.com/oauth2/v3/certs",
        "openid email " + _GMAIL,
    ),
    "microsoft": (
        _MS + "/common/oauth2/v2.0/authorize",
        _MS + "/common/oauth2/v2.0/token",
        _MS + "/common/discovery/v2.0/keys",
        _EXCHANGE + " openid email profile offline_access",
    ),
}
# Keep Calendar out of PROVIDERS, the list of supported IMAP accounts.
for _name, _scopes in CALENDAR_SCOPES.items():
    _ENDPOINTS[_name] = (*_ENDPOINTS["google"][:3], "openid email " + " ".join(_scopes))
for _name in ("yahoo", "aol"):
    _base = f"https://api.login.{_name}.com"
    _ENDPOINTS[_name] = (
        _base + "/oauth2/request_auth",
        _base + "/oauth2/get_token",
        _base + "/openid/v1/certs",
        "openid email mail-r mail-w",
    )


class OAuthError(ValueError):
    """Only static, safe messages may be exposed to the dashboard."""


class CalendarAuthError(OAuthError):
    """A local failure category. Never include Google's response or exception text."""

    def __init__(self, reason):
        super().__init__("Google 日历授权失败。")
        self.reason = reason


def _require(ok, message="邮箱授权信息无效，请重新授权。"):
    if not ok:
        raise OAuthError(message)


def _check(provider, *values):
    _require(isinstance(provider, str) and provider in _ENDPOINTS, "不支持此邮箱服务。")
    _require(all(isinstance(v, str) and re.fullmatch(r"[!-~]{1,32768}", v) for v in values))


def mail_settings(provider, email) -> dict:
    """Personal Outlook mailboxes use a different SMTP submission endpoint."""
    _check(provider, email)
    _require(provider in PROVIDERS, "不支持此邮箱服务。")
    settings = PROVIDERS[provider].copy()
    domain = email.rpartition("@")[2].lower()
    if provider == "microsoft" and re.fullmatch(
        r"(?:outlook|hotmail|live)\.(?:com|[a-z]{2}|(?:co|com)\.[a-z]{2})|msn\.com", domain
    ):
        settings["smtp_server"] = "smtp-mail.outlook.com"
    return settings


def _redirect(uri):
    try:
        target = urlsplit(uri)
        local = target.hostname in {"127.0.0.1", "::1", "localhost"}
        valid = (
            target.hostname
            and target.port != 0
            and target.username is None
            and (target.scheme == "https" or local and target.scheme == "http")
            and not target.fragment
            and "\\" not in uri
        )
    except ValueError:
        valid = False
    _require(valid, "请检查邮箱授权回调地址。")


def authorization_url(provider, client_id, redirect_uri, state, verifier, nonce) -> str:
    _check(provider, client_id, redirect_uri, state, verifier, nonce)
    _redirect(redirect_uri)
    _require(re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier))
    authorize, _, _, scope = _ENDPOINTS[provider]
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "state": state,
        "nonce": nonce,
        "code_challenge": base64url_encode(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256",
    }
    if provider in _GOOGLE:
        params.update(access_type="offline", prompt="consent")
        if provider in CALENDAR_SCOPES:
            params["include_granted_scopes"] = "false"
    elif provider == "microsoft":
        params.update(prompt="select_account", response_mode="query")
    return authorize + "?" + urlencode(params)


def _identity(provider, client_id, nonce, data, keys):
    # An Exchange access token is not a Microsoft Graph token. Verify the ID
    # token locally for every provider instead of forwarding access tokens.
    algorithms = ["RS256", "ES256"] if provider in ("yahoo", "aol") else ["RS256"]
    now = int(time.time())
    token = jwt.JWT(
        jwt=data["id_token"],
        expected_type="JWS",
        algs=algorithms,
        check_claims={
            "iss": None,
            "sub": None,
            "iat": None,
            "exp": now,
            "aud": client_id,
            "nonce": nonce,
        },
    )
    header = token.token.jose_header
    kid = header.get("kid")
    _require(isinstance(kid, str) and kid and header["alg"] in algorithms)
    [key] = [k for k in keys["keys"] if k.get("kid") == kid and k.get("use", "sig") == "sig"]
    _require(key.get("alg", header["alg"]) == header["alg"])
    token.validate(jwk.JWK(**key))
    claims = json.loads(token.claims)
    _require(claims["sub"] and claims["exp"] > now and claims["iat"] <= now + 60)
    _require(claims.get("nbf", 0) <= now + 60 and claims.get("azp", client_id) == client_id)
    _require(claims["aud"] in (client_id, [client_id]))
    if "at_hash" in claims:
        digest = hashlib.sha256(data["access_token"].encode()).digest()
        _require(hmac.compare_digest(claims["at_hash"], base64url_encode(digest[:16])))
    address = claims.get("email")
    if provider == "microsoft":
        # Common keys can be tenant-specific. Bind the key, tenant and issuer.
        tid = str(UUID(claims["tid"]))
        issuer = f"{_MS}/{tid}/v2.0"
        _require(claims["iss"] == issuer and key["issuer"].replace("{tenantid}", tid) == issuer)
        _require(claims.get("email_verified", True) is True)
        # This is a mailbox login hint. The caller must still verify IMAP access.
        address = address or claims.get("preferred_username")
    else:
        if provider in _GOOGLE:
            _require(claims["iss"] in ("accounts.google.com", "https://accounts.google.com"))
        else:
            _require(claims["iss"] == f"https://api.login.{provider}.com")
        verified = claims.get("email_verified")
        # Google's signed ID token examples also use the literal string "true".
        _require(verified is True or (provider in _GOOGLE and verified == "true"))
    _require(
        isinstance(address, str)
        and len(address) <= 254
        and address.isascii()
        and re.fullmatch(r"[^@\s<>\x00-\x1f\x7f]+@[A-Za-z0-9.-]+", address),
        "未取得有效的邮箱地址，请检查所选账号。",
    )
    return address


def _tokens(provider, data, initial):
    _require(data.get("token_type", "").lower() == "bearer" and not data.get("error"))
    expires = data["expires_in"]
    _require(type(expires) is int and expires > 0)
    if provider in CALENDAR_SCOPES:
        # Require exactly the Calendar permissions requested by this particular flow.
        # A refresh response may omit scope when the original grant is unchanged.
        if initial or "scope" in data:
            scope = data.get("scope")
            granted = set(scope.split()) if isinstance(scope, str) else set()
            required = set(CALENDAR_SCOPES[provider])
            identity = {"openid", "email", "https://www.googleapis.com/auth/userinfo.email"}
            if not required <= granted:
                raise CalendarAuthError("missing_scope")
            if not granted <= required | identity:
                raise CalendarAuthError("extra_scope")
    elif "scope" in data:
        granted = set(unquote_plus(data["scope"]).replace(",", " ").split())
        if provider == "microsoft":
            granted = {
                s.replace("https://outlook.office365.com/", "https://outlook.office.com/")
                for s in granted
            }
            required = set(_EXCHANGE.split())
        else:
            required = {_GMAIL} if provider == "google" else {"mail-r", "mail-w"}
        _require(required <= granted, "尚未取得邮箱收发权限，请检查应用权限并重新授权。")
    _check(provider, data["access_token"])
    result = {"access_token": data["access_token"], "expires_in": expires}
    if initial:
        if provider in CALENDAR_SCOPES and not data.get("refresh_token"):
            raise CalendarAuthError("no_refresh_token")
        _require(data.get("refresh_token"), "未取得离线访问权限，请重新授权。")
    if "refresh_token" in data:
        _check(provider, data["refresh_token"])
        result["refresh_token"] = data["refresh_token"]
    return result


def _client(_url):
    return httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False)


def _calendar_rejection(response):
    try:
        data = response.json()
    except ValueError:
        data = None
    reason = data.get("error") if isinstance(data, dict) else None
    if reason in ("invalid_client", "invalid_grant", "access_denied", "redirect_uri_mismatch"):
        return reason
    if response.status_code >= 500 or response.status_code == 429:
        return "service"
    return "token"


async def _request(provider, client_id, client_secret, form, nonce=None, client_for=None):
    _, token_url, jwks_url, scope = _ENDPOINTS[provider]
    if provider == "microsoft":
        # Explicitly target Exchange on both redemption and renewal.
        form["scope"] = scope
    client_for = client_for or _client
    stage = "token"
    try:
        async with client_for(token_url) as client:
            response = await client.post(
                token_url, data={**form, "client_id": client_id, "client_secret": client_secret}
            )
            if provider in CALENDAR_SCOPES and response.status_code != 200:
                raise CalendarAuthError(_calendar_rejection(response))
            _require(response.status_code == 200, "邮箱服务拒绝授权，请检查应用配置或重新授权。")
            data = response.json()
            result = _tokens(provider, data, nonce is not None)
        if nonce is not None:
            stage = "identity"
            async with client_for(jwks_url) as client:
                keys = await client.get(jwks_url)
                keys.raise_for_status()
                result["email"] = _identity(provider, client_id, nonce, data, keys.json())
        return result
    except CalendarAuthError:
        raise
    except OAuthError:
        if provider in CALENDAR_SCOPES:
            raise CalendarAuthError(stage) from None
        raise
    except httpx.HTTPError:
        if provider in CALENDAR_SCOPES:
            raise CalendarAuthError("network") from None
        raise OAuthError("暂时无法连接邮箱授权服务，请稍后重试。") from None
    except Exception:  # noqa: BLE001 - JOSE and parsing errors can contain raw claims
        if provider in CALENDAR_SCOPES:
            raise CalendarAuthError(stage) from None
        raise OAuthError("邮箱授权响应校验失败，请重新授权。") from None


async def exchange(
    provider, client_id, client_secret, redirect_uri, code, verifier, nonce, *, client_for=None
) -> dict:
    _check(provider, client_id, client_secret, redirect_uri, code, verifier, nonce)
    _redirect(redirect_uri)
    _require(re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier))
    form = {
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
        "code": code,
        "code_verifier": verifier,
    }
    return await _request(provider, client_id, client_secret, form, nonce, client_for)


async def refresh(
    provider, client_id, client_secret, refresh_token, redirect_uri=None, *, client_for=None
) -> dict:
    _check(provider, client_id, client_secret, refresh_token)
    form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
    if provider in ("yahoo", "aol") and redirect_uri is not None:
        _check(provider, redirect_uri)
        _redirect(redirect_uri)
        form["redirect_uri"] = redirect_uri
    return await _request(provider, client_id, client_secret, form, client_for=client_for)
