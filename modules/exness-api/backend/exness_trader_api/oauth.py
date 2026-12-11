"""
"Sign in with Exness": OAuth 2.1 against Exness's authorization server.

Exness's OAuth is the one Exness MCP uses (`https://api.exness.com/mcp`). It is
standard and public, discoverable at `/.well-known/oauth-authorization-server`,
and supports exactly what a third-party app needs:

* dynamic client registration (RFC 7591): an app registers itself, per redirect
  URI, with no prior arrangement;
* the authorization-code grant with PKCE S256, for public clients (no secret);
* refresh tokens and revocation.

What the grant gives is READ-ONLY trading access through Exness MCP (account
information, positions, orders): Exness's own documentation says "Trading tools
are read-only". Trading itself needs an API key with Trading Full access, see
`client.TraderClient`. So this module is how an app learns WHICH accounts a
person has, and notices new ones, without asking them to type numbers.

Nothing here stores anything: it returns plain dicts, and the caller keeps them
wherever it keeps secrets.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode

import requests

from . import errors as E

ISSUER = "https://api.exness.com"
MCP_RESOURCE = "https://api.exness.com/mcp"
_META_CACHE = {}


def _http(session):
    return session or requests


def metadata(issuer: str = ISSUER, *, session=None, timeout: float = 15.0) -> dict:
    """The authorization server's metadata (cached for an hour)."""
    hit = _META_CACHE.get(issuer)
    if hit and time.time() - hit[1] < 3600:
        return hit[0]
    try:
        r = _http(session).get(issuer.rstrip("/") + "/.well-known/oauth-authorization-server",
                               timeout=timeout)
    except requests.exceptions.RequestException as e:
        raise E.Unavailable(f"Could not reach Exness's sign-in service: {e}") from None
    if r.status_code != 200:
        raise E.Unavailable(f"Exness's sign-in service answered HTTP {r.status_code}.",
                            status=r.status_code)
    meta = r.json()
    _META_CACHE[issuer] = (meta, time.time())
    return meta


def pkce_pair() -> tuple:
    """(verifier, S256 challenge)."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def register_client(redirect_uri: str, client_name: str, *, issuer: str = ISSUER,
                    client_uri: str | None = None, session=None, timeout: float = 15.0) -> dict:
    """Register this app for one redirect URI. Returns {client_id, client_secret?, ...}."""
    meta = metadata(issuer, session=session)
    url = meta.get("registration_endpoint")
    if not url:
        raise E.ExnessApiError("Exness's sign-in service does not offer app registration.")
    body = {"client_name": client_name, "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"}
    if client_uri:
        body["client_uri"] = client_uri
    try:
        r = _http(session).post(url, json=body, timeout=timeout)
    except requests.exceptions.RequestException as e:
        raise E.Unavailable(f"Could not reach Exness's sign-in service: {e}") from None
    if r.status_code not in (200, 201):
        raise E.ExnessApiError(f"Exness refused to register this app for sign-in "
                               f"(HTTP {r.status_code}): {r.text[:200]}", status=r.status_code)
    return r.json()


def authorize_url(client_id: str, redirect_uri: str, state: str, challenge: str, *,
                  issuer: str = ISSUER, resource: str = MCP_RESOURCE, scope: str | None = None,
                  session=None) -> str:
    meta = metadata(issuer, session=session)
    q = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
         "resource": resource}
    if scope:
        q["scope"] = scope
    return meta["authorization_endpoint"] + "?" + urlencode(q)


def _token(body: dict, *, issuer: str, client_secret: str | None, session, timeout) -> dict:
    meta = metadata(issuer, session=session)
    auth = None
    if client_secret:
        auth = (body["client_id"], client_secret)
    try:
        r = _http(session).post(meta["token_endpoint"], data=body, auth=auth, timeout=timeout,
                                headers={"Accept": "application/json"})
    except requests.exceptions.RequestException as e:
        raise E.Unavailable(f"Could not reach Exness's sign-in service: {e}") from None
    try:
        data = r.json()
    except ValueError:
        data = {"error": r.text[:200]}
    if r.status_code != 200 or "access_token" not in data:
        err = data.get("error_description") or data.get("error") or f"HTTP {r.status_code}"
        cls = E.AuthError if r.status_code in (400, 401) else E.ExnessApiError
        raise cls(f"Exness did not complete the sign-in: {err}", status=r.status_code)
    if data.get("expires_in"):
        data["expires_at"] = time.time() + float(data["expires_in"])
    return data


def exchange_code(client_id: str, code: str, redirect_uri: str, verifier: str, *,
                  issuer: str = ISSUER, resource: str = MCP_RESOURCE,
                  client_secret: str | None = None, session=None, timeout: float = 15.0) -> dict:
    """The authorization code for tokens: {access_token, refresh_token?, expires_at?, scope?}."""
    return _token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                   "client_id": client_id, "code_verifier": verifier, "resource": resource},
                  issuer=issuer, client_secret=client_secret, session=session, timeout=timeout)


def refresh(client_id: str, refresh_token: str, *, issuer: str = ISSUER,
            resource: str = MCP_RESOURCE, client_secret: str | None = None, session=None,
            timeout: float = 15.0) -> dict:
    return _token({"grant_type": "refresh_token", "refresh_token": refresh_token,
                   "client_id": client_id, "resource": resource},
                  issuer=issuer, client_secret=client_secret, session=session, timeout=timeout)


def revoke(client_id: str, token: str, *, issuer: str = ISSUER, client_secret: str | None = None,
           session=None, timeout: float = 10.0) -> bool:
    meta = metadata(issuer, session=session)
    url = meta.get("revocation_endpoint")
    if not url:
        return False
    auth = (client_id, client_secret) if client_secret else None
    body = {"token": token, "client_id": client_id}
    try:
        r = _http(session).post(url, data=body, auth=auth, timeout=timeout)
    except requests.exceptions.RequestException:
        return False
    return r.status_code in (200, 204)
