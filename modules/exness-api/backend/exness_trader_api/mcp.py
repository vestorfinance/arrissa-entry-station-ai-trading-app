"""
A minimal client for Exness MCP (Streamable HTTP), for reading what the sign-in allows.

Exness MCP is a JSON-RPC server at `https://api.exness.com/mcp` behind the OAuth in
`oauth`. It answers `initialize`, `tools/list` and `tools/call`, either as JSON or
as a short Server-Sent Events stream; both are handled. A session id, when the
server issues one, is carried on every later request.

Its trading tools are read-only by Exness's design. This client is used to list
the accounts a person authorised and to read them; it never trades.

`find_accounts()` reads accounts out of a tool result without depending on one
exact field layout: Exness has not published its MCP tool schemas, and an
integration that breaks on a renamed field is worse than one that looks for the
account number wherever it is.
"""
from __future__ import annotations

import itertools
import json
import re

import requests

from . import errors as E
from .oauth import MCP_RESOURCE

PROTOCOL = "2025-06-18"
_ids = itertools.count(1)


class McpClient:
    def __init__(self, access_token: str, *, url: str = MCP_RESOURCE, session=None,
                 timeout: float = 30.0, client_name: str = "exness-trader-api",
                 client_version: str = "1.0"):
        self.url = url
        self._token = access_token
        self._http = session or requests.Session()
        self.timeout = timeout
        self._session_id = None
        self._info = {"name": client_name, "version": client_version}
        self.server = None

    def _post(self, payload: dict, notify: bool = False):
        headers = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": PROTOCOL}
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        try:
            r = self._http.post(self.url, data=json.dumps(payload), headers=headers,
                                timeout=self.timeout, stream=True)
        except requests.exceptions.RequestException as e:
            raise E.Unavailable(f"Could not reach Exness MCP: {e}") from None
        sid = r.headers.get("Mcp-Session-Id")
        if sid:
            self._session_id = sid
        if r.status_code == 401:
            raise E.AuthError("The Exness sign-in has expired or was revoked.", status=401)
        if r.status_code == 403:
            raise E.PermissionDenied("Exness MCP refused this request: the sign-in does not "
                                     "cover it.", status=403)
        if r.status_code >= 400:
            raise E.ExnessApiError(f"Exness MCP answered HTTP {r.status_code}.",
                                   status=r.status_code, description=r.text[:300])
        if notify or r.status_code == 202:
            return None
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/event-stream" in ctype:
            return self._from_sse(r, payload.get("id"))
        try:
            msg = r.json()
        except ValueError:
            raise E.ExnessApiError("Exness MCP sent something that is not JSON.") from None
        return self._unwrap(msg)

    def _from_sse(self, r, want_id):
        data = []
        for line in r.iter_lines(decode_unicode=True):
            if line is None:
                continue
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif line == "" and data:
                try:
                    msg = json.loads("\n".join(data))
                except ValueError:
                    data = []
                    continue
                data = []
                if isinstance(msg, dict) and msg.get("id") == want_id:
                    r.close()
                    return self._unwrap(msg)
        if data:
            return self._unwrap(json.loads("\n".join(data)))
        raise E.ExnessApiError("Exness MCP closed the stream without an answer.")

    @staticmethod
    def _unwrap(msg):
        if isinstance(msg, dict) and msg.get("error"):
            err = msg["error"]
            raise E.ExnessApiError(f"Exness MCP: {err.get('message') or err}",
                                   code=err.get("code"))
        return (msg or {}).get("result") if isinstance(msg, dict) else msg

    def _rpc(self, method: str, params: dict | None = None):
        return self._post({"jsonrpc": "2.0", "id": next(_ids), "method": method,
                           "params": params or {}})

    def initialize(self) -> dict:
        res = self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                       "clientInfo": self._info}) or {}
        self.server = res.get("serverInfo")
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, notify=True)
        return res

    def tools(self) -> list:
        out, cursor = [], None
        for _ in range(10):
            res = self._rpc("tools/list", {"cursor": cursor} if cursor else {}) or {}
            out.extend(res.get("tools") or [])
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return out

    def call(self, name: str, arguments: dict | None = None) -> dict:
        res = self._rpc("tools/call", {"name": name, "arguments": arguments or {}}) or {}
        if res.get("isError"):
            raise E.ExnessApiError(f"Exness MCP tool {name} failed: {text_of(res)[:300]}")
        return res


def text_of(result: dict) -> str:
    parts = [c.get("text", "") for c in (result or {}).get("content") or []
             if isinstance(c, dict) and c.get("type") == "text"]
    return "\n".join(p for p in parts if p)


def json_of(result: dict):
    """A tool result's data: structuredContent, else the JSON inside its text."""
    if not isinstance(result, dict):
        return result
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    out = []
    for c in result.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text":
            try:
                out.append(json.loads(c.get("text") or ""))
            except ValueError:
                continue
    return out[0] if len(out) == 1 else (out or None)


# ── reading accounts out of whatever shape a tool returns ──────────────────────
_ID_KEYS = ("account_id", "accountId", "trading_account_id", "account_number",
            "accountNumber", "login", "account", "number", "id")
_DIGITS = re.compile(r"^[1-9][0-9]{4,19}$")


def _pick(d: dict, *names):
    for n in names:
        if n in d and d[n] not in (None, ""):
            return d[n]
    lower = {k.lower(): v for k, v in d.items()}
    for n in names:
        v = lower.get(n.lower())
        if v not in (None, ""):
            return v
    return None


def find_accounts(data) -> list:
    """Every {account_id, ...} in a tool result, whatever it nests them in."""
    found, seen = [], set()

    def visit(x, depth=0):
        if depth > 6:
            return
        if isinstance(x, list):
            for v in x:
                visit(v, depth + 1)
            return
        if not isinstance(x, dict):
            return
        acct = None
        for k in _ID_KEYS:
            v = x.get(k)
            if v is not None and _DIGITS.match(str(v)):
                if k in ("id", "number") and not any(
                        h in " ".join(map(str, x.keys())).lower()
                        for h in ("currency", "leverage", "balance", "platform", "server", "type")):
                    continue      # a bare `id` counts only on something that looks like an account
                acct = str(v)
                break
        if acct and acct not in seen:
            seen.add(acct)
            typ = _pick(x, "account_type", "type", "accountType", "kind")
            real = _pick(x, "is_real", "real", "isReal")
            demo = _pick(x, "is_demo", "demo", "isDemo")
            text = " ".join(str(v).lower() for v in (typ, _pick(x, "environment", "env")) if v)
            is_real = (bool(real) if real is not None else
                       (not bool(demo)) if demo is not None else
                       (False if ("demo" in text or "trial" in text) else
                        True if ("real" in text or "live" in text) else None))
            found.append({
                "account_id": acct,
                "name": _pick(x, "account_name", "name", "nickname", "title"),
                "currency": _pick(x, "currency", "account_currency", "currencyCode"),
                "leverage": _pick(x, "leverage"),
                "platform": _pick(x, "platform", "trading_platform"),
                "server": _pick(x, "server", "server_name", "trading_server"),
                "type": typ,
                "is_real": is_real,
                "balance": _pick(x, "balance"),
                "raw": {k: v for k, v in x.items() if not isinstance(v, (dict, list))},
            })
        for v in x.values():
            if isinstance(v, (dict, list)):
                visit(v, depth + 1)

    visit(data)
    return found


def accounts_tool(tools: list):
    """The tool that lists accounts with no arguments, if the sign-in offers one."""
    def required(t):
        return ((t.get("inputSchema") or {}).get("required") or [])

    cands = []
    for t in tools or []:
        name = str(t.get("name") or "")
        low = name.lower()
        if "account" not in low or "partner" in low or "client" in low or required(t):
            continue
        score = 0
        score += 3 if re.search(r"(^|_)(list|get)", low) else 0
        score += 2 if "trading" in low else 0
        score += 2 if low.endswith("accounts") or "accounts" in low else 0
        cands.append((score, name))
    cands.sort(reverse=True)
    return cands[0][1] if cands else None
