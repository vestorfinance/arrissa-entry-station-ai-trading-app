"""
TraderClient: one Exness trading account over the official REST API.

Synchronous and thread-safe, built on `requests`. One client is one account: the
Trader API is account-scoped (every path carries the account id, every key is
bound to its accounts), so a client per account is the natural shape and costs
nothing.

The flow Exness prescribes, and what this does with each step:

1. **Discovery.** Ask the Gateway (found by itself: see `GATEWAYS`) where
   this account lives: `GET /v1/trading/access-point?account_id=…`. The answer,
   the Access Point, is cached on the client; pass `on_access_point` to persist it
   too, because discovery is rate-limited and must not run per request. A request
   that cannot reach a cached Access Point rediscovers once, then gives up.
2. **Limits.** `GET …/limits` once, lazily, and every request after that is
   metered against the account's global window and the operation's own window,
   so this client slows itself down instead of earning a 429.
3. **Writes are asynchronous.** A write returns 202 with an `operation_id`; the
   outcome arrives later on the events stream or from operation status. `wait()`
   resolves an ACK into a final answer (or `OutcomeUnknown`, never a guess).

Nothing here knows about any application. It raises the types in `errors`.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

import requests

from . import errors as E
from .decimals import D, plain
from .signing import Signer, new_idempotency_key

ACCOUNT_ID = re.compile(r"^[1-9][0-9]{0,19}$")
INSTRUMENT = re.compile(r"^[A-Za-z0-9._-]{1,11}$")
TIMEFRAMES = ("S1", "S5", "S15", "M1", "M3", "M5", "M10", "M15", "M30",
              "H1", "H2", "H4", "D1", "W1", "MN")
UNSET = object()          # "leave this field as it is" (None means "remove it")

USER_AGENT = "exness-trader-api-python/1.0"

# The Gateway hosts Exness publishes, Main then Alternative. Nobody should have to
# copy a host: the client asks each in turn until one answers as the Trader API,
# and keeps using that one. On 11 Dec 2026 both answered signed discovery (from a
# home line and a datacenter); an unsigned request to api.exness.com meets a
# Cloudflare page, which is why a blocked host is passed over, not fatal.
GATEWAYS = ("https://api.exness.com", "https://api.exness-api.com")


# ── small helpers ──────────────────────────────────────────────────────────────
def base_url(value: str) -> str:
    """An https origin, nothing else. Accepts a bare host for convenience."""
    v = (value or "").strip().rstrip("/")
    if v and "://" not in v:
        v = "https://" + v
    u = urlsplit(v)
    if (u.scheme != "https" or not u.hostname or u.username or u.password
            or u.path not in ("", "/") or u.query or u.fragment):
        raise ValueError("Expected an https:// host with no path, such as "
                         "https://api.exness-api.com.")
    return f"https://{u.netloc}"


def iso(t) -> str:
    """UTC ISO 8601 with an explicit offset, the form Exness documents."""
    if isinstance(t, str):
        return t
    if isinstance(t, datetime):
        dt = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    else:
        x = float(t)
        if x > 1e11:              # milliseconds
            x /= 1000.0
        dt = datetime.fromtimestamp(x, tz=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def epoch(s) -> float | None:
    """Epoch seconds from an Exness timestamp string (or None)."""
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _secs(t) -> float:
    """Epoch seconds from a datetime, an ISO string, epoch seconds or milliseconds."""
    if isinstance(t, datetime):
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()
    if isinstance(t, str):
        e = epoch(t)
        if e is None:
            raise ValueError(f"not a time: {t!r}")
        return e
    x = float(t)
    return x / 1000.0 if x > 1e11 else x


def _qs(query) -> str:
    """The query string, encoded once, here, and signed exactly as sent."""
    if not query:
        return ""
    items = query.items() if isinstance(query, dict) else query
    parts = []
    for k, v in items:
        if v is None:
            continue
        if isinstance(v, bool):
            v = "true" if v else "false"
        parts.append(f"{quote(str(k), safe='')}={quote(str(v), safe='')}")
    return "&".join(parts)


def _num(x) -> str:
    """A price or volume for the wire: a string is passed through, a number is
    written out in plain notation (never 1e-05)."""
    return x if isinstance(x, str) else plain(D(x))


def _net_kind(exc) -> str:
    """Name a network failure by its cause, so a message can say whose problem it is."""
    s = f"{type(exc).__name__} {exc}".lower()
    if "nameresolution" in s or "name or service" in s or "nodename" in s or "getaddrinfo" in s \
            or "failed to resolve" in s:
        return "dns"
    if "refused" in s:
        return "refused"
    if "timed out" in s or "timeout" in s:
        return "timeout"
    if "ssl" in s or "certificate" in s or "handshake" in s:
        return "tls"
    if "reset" in s or "aborted" in s or "remotedisconnected" in s or "eof" in s:
        return "reset"
    return "network"


_NET_TEXT = {
    "dns": "This machine could not look up {host}. That is this machine's DNS, not Exness "
           "and not your key.",
    "refused": "{host} refused the connection.",
    "timeout": "{host} did not answer in time.",
    "tls": "The secure connection to {host} failed during the handshake.",
    "reset": "{host} closed the connection.",
    "network": "Could not reach {host}.",
}


class _Window:
    """A sliding-window rate limit: at most `limit` calls per `window` seconds."""

    def __init__(self, limit: int, window: float):
        self.limit = max(1, int(limit))
        self.window = max(0.05, float(window))
        self._t = deque()
        self._lock = threading.Lock()

    def acquire(self, max_wait: float = 5.0) -> None:
        deadline = time.monotonic() + max_wait
        while True:
            with self._lock:
                now = time.monotonic()
                while self._t and now - self._t[0] >= self.window:
                    self._t.popleft()
                if len(self._t) < self.limit:
                    self._t.append(now)
                    return
                wait = self.window - (now - self._t[0]) + 0.01
            if time.monotonic() + wait > deadline:
                raise E.RateLimited(E.TEXT[3015], retry_after=wait)
            time.sleep(min(wait, 1.0))


# ── the client ─────────────────────────────────────────────────────────────────
class TraderClient:
    """One account. `private_key` is the 128-hex string or a PKCS#8 PEM.

    `gateway` may be left None (the published hosts are tried in turn), one host,
    or a list of hosts to try in that order."""

    def __init__(self, api_key: str, private_key, gateway, account_id, *,
                 access_point: str | None = None, session: requests.Session | None = None,
                 timeout: float = 15.0, on_access_point=None, user_agent: str | None = None,
                 meter: bool = True):
        self.signer = Signer(api_key, private_key)
        given = [gateway] if isinstance(gateway, str) else list(gateway or [])
        hosts = []
        for g in [*given, *GATEWAYS]:
            if g and base_url(g) not in hosts:
                hosts.append(base_url(g))
        self.gateways = hosts
        self.gateway = hosts[0]               # the one that last answered
        acct = str(account_id).strip()
        if not ACCOUNT_ID.match(acct):
            raise ValueError("The account id is the trading account number: digits only.")
        self.account_id = acct
        self.access_point = base_url(access_point) if access_point else None
        self._http = session or requests.Session()
        self.timeout = float(timeout)
        self._on_ap = on_access_point
        self._ua = user_agent or USER_AGENT
        self._meter = meter
        self._lock = threading.Lock()
        self._discovered_at = 0.0
        self._limits = None
        self._global = None                   # _Window
        self._ops = {}                        # operation id -> _Window
        self._op_limits = {}                  # operation id -> request-shape limits
        self.last_ok_at = 0.0                 # time.time() of the last good answer

    def __repr__(self):
        return f"TraderClient(account={self.account_id}, ap={self.access_point})"

    # ── transport ──────────────────────────────────────────────────────────────
    def _send(self, host: str, method: str, path: str, query=None, body=None,
              idempotency_key: str = ""):
        qs = _qs(query)
        pq = path + ("?" + qs if qs else "")
        raw = b"" if body is None else json.dumps(
            body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers = self.signer.headers(method, pq, raw, idempotency_key)
        headers["Accept"] = "application/json"
        headers["User-Agent"] = self._ua
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = requests.Request(method.upper(), host + pq, headers=headers,
                               data=raw if body is not None else None)
        prep = self._http.prepare_request(req)
        prep.url = host + pq                 # exactly the bytes that were signed
        try:
            r = self._http.send(prep, timeout=self.timeout, allow_redirects=False)
        except requests.exceptions.RequestException as e:
            kind = _net_kind(e)
            raise E.Unavailable(_NET_TEXT[kind].format(host=urlsplit(host).hostname),
                                kind=kind) from None
        if 300 <= r.status_code < 400:
            # Signed headers are never forwarded to wherever a redirect points.
            raise E.Blocked(f"{urlsplit(host).hostname} redirected the request "
                            f"(HTTP {r.status_code}); signed requests are not followed "
                            f"to another host.", status=r.status_code)
        ctype = (r.headers.get("Content-Type") or "").lower()
        data = None
        if r.content:
            if "json" in ctype:
                try:
                    data = r.json()
                except ValueError:
                    data = r.text
            else:
                data = r.text
        if r.status_code >= 400:
            raise E.from_response(r.status_code, data, r.headers)
        self.last_ok_at = time.time()
        return data

    # ── discovery ──────────────────────────────────────────────────────────────
    def discover(self, force: bool = False) -> str:
        """The Access Point for this account, from cache unless `force`."""
        with self._lock:
            if self.access_point and not force:
                return self.access_point
            data = self._discover_any()
            ap = (data or {}).get("access_point") if isinstance(data, dict) else None
            if not ap:
                raise E.ExnessApiError("Exness's discovery answer had no Access Point.")
            self.access_point = base_url(ap)
            self._discovered_at = time.monotonic()
        if self._on_ap:
            try:
                self._on_ap(self.access_point)
            except Exception:
                pass
        return self.access_point

    def _discover_any(self):
        """Ask the Gateway hosts in turn, the last one that answered first. A host
        that cannot be reached, or that something in front of it blocks, is passed
        over; a real answer from the API (an access point, or an error about the
        key or account) ends the search, since another host would say the same."""
        order = [self.gateway] + [g for g in self.gateways if g != self.gateway]
        last = None
        for host in order:
            try:
                data = self._send(host, "GET", "/v1/trading/access-point",
                                  [("account_id", self.account_id)])
            except E.ExnessApiError as e:
                # Not the API answering: unreachable, blocked, or a page that is
                # not the API's JSON (no public code). Try the next host.
                if isinstance(e, (E.Blocked, E.Unavailable)) or (
                        type(e) is E.ExnessApiError and e.code is None):
                    last = e
                    continue
                self.gateway = host
                raise
            self.gateway = host
            return data
        if len(order) == 1:
            raise last
        hosts = ", ".join(urlsplit(h).hostname for h in order)
        msg = f"No Exness gateway answered ({hosts}). Last: {last}"
        if isinstance(last, E.Unavailable):
            raise E.Unavailable(msg, kind=last.kind, status=last.status) from None
        if isinstance(last, E.Blocked):
            raise E.Blocked(msg, status=last.status) from None
        raise E.ExnessApiError(msg, status=last.status) from None

    def _ap(self, method: str, path: str, query=None, body=None, *, op: str = "",
            idempotency_key: str = ""):
        """A request to this account's Access Point, metered, rediscovering once if
        the cached Access Point has gone away."""
        host = self.discover()
        if self._meter and op != "getLimits":
            self._meter_for(op)
        try:
            return self._send(host, method, path, query, body, idempotency_key)
        except (E.Unavailable, E.Blocked) as e:
            moved = isinstance(e, E.Blocked) or getattr(e, "kind", None) in ("dns", "refused")
            if not moved or time.monotonic() - self._discovered_at < 60:
                raise
            host = self.discover(force=True)
            return self._send(host, method, path, query, body, idempotency_key)

    # ── metering ───────────────────────────────────────────────────────────────
    def _meter_for(self, op: str) -> None:
        if self._limits is None:
            try:
                self.limits()
            except E.ExnessApiError:
                self._limits = {}             # unknown limits: rely on 429 handling
        if self._global:
            self._global.acquire()
        w = self._ops.get(op)
        if w:
            w.acquire()

    def limits(self) -> dict:
        """Effective REST and WebSocket limits for this account (and arm the meter)."""
        data = self._ap("GET", f"/v1/configuration/accounts/{self.account_id}/limits",
                        op="getLimits") or {}
        lim = (data.get("limits") or {}) if isinstance(data, dict) else {}
        rest = lim.get("rest") or {}
        g = rest.get("global_account_rate") or {}
        if g.get("limit") and g.get("window_seconds"):
            self._global = _Window(g["limit"], g["window_seconds"])
        for m in rest.get("methods") or []:
            rl = m.get("rate_limit") or {}
            oid = m.get("api_operation_id")
            if oid and rl.get("limit") and rl.get("window_seconds"):
                self._ops[oid] = _Window(rl["limit"], rl["window_seconds"])
            if oid and m.get("limits"):
                self._op_limits[oid] = m["limits"]
        self._limits = lim
        return lim

    def op_limit(self, op: str, key: str, default=None):
        """A request-shape limit for one operation (max candles, history days)."""
        if self._limits is None:
            try:
                self.limits()
            except E.ExnessApiError:
                self._limits = {}
        return (self._op_limits.get(op) or {}).get(key, default)

    # ── configuration reads ────────────────────────────────────────────────────
    def account(self) -> dict:
        return self._ap("GET", f"/v1/configuration/accounts/{self.account_id}/account",
                        op="getAccountDetails") or {}

    def instruments(self) -> list:
        data = self._ap("GET", f"/v1/configuration/accounts/{self.account_id}/instruments",
                        op="getAvailableInstrumentList") or {}
        return list(data.get("instruments") or [])

    def conditions(self, instrument: str) -> dict:
        if not INSTRUMENT.match(instrument or ""):
            raise ValueError(f"{instrument!r} is not an instrument name")
        return self._ap("GET", f"/v1/configuration/accounts/{self.account_id}/instruments/"
                               f"{instrument}/conditions", op="getInstrumentCondition") or {}

    # ── trading state ──────────────────────────────────────────────────────────
    def snapshot(self) -> dict:
        """{orders, positions, account_state}: what is open right now."""
        return self._ap("GET", f"/v1/trading/accounts/{self.account_id}/snapshot",
                        op="getTradingStateSnapshot") or {}

    def operation(self, operation_id) -> dict:
        return self._ap("GET", f"/v1/trading/accounts/{self.account_id}/operations/"
                               f"{operation_id}", op="getOperationStatus") or {}

    # ── history ────────────────────────────────────────────────────────────────
    def _history(self, kind: str, op: str, frm, to, filters: dict, page: int,
                 max_pages: int) -> list:
        """Every item between `frm` and `to`, across pages and across range chunks.

        Exness caps both how far back a query may reach (`history_age_days`) and
        how long one range may be (`history_range_days`), so a long window is
        split into legal chunks here rather than refused there."""
        now = time.time()
        f = _secs(frm)
        t = min(now if to is None else _secs(to), now)
        age = self.op_limit(op, "history_age_days")
        if age:
            f = max(f, now - float(age) * 86400 + 60)
        span = float(self.op_limit(op, "history_range_days") or 30) * 86400 - 60
        out, pages = [], 0
        start = f
        while start < t and pages < max_pages:
            end = min(t, start + span)
            q = [("from", iso(start)), ("to", iso(end)), ("limit", page)]
            q += [(k, v) for k, v in filters.items() if v]
            data = self._ap("GET", f"/v1/history/accounts/{self.account_id}/{kind}", q, op=op) or {}
            pages += 1
            out.extend(data.get("items") or [])
            cur = data.get("next_cursor")
            while cur and data.get("has_more", True) and pages < max_pages:
                data = self._ap("GET", f"/v1/history/accounts/{self.account_id}/{kind}",
                                [("cursor", cur), ("limit", page)], op=op) or {}
                pages += 1
                out.extend(data.get("items") or [])
                cur = data.get("next_cursor")
            start = end
        return out

    def orders_history(self, frm, to=None, *, order_state=None, instrument=None,
                       page: int = 200, max_pages: int = 50) -> list:
        """Final-state orders (filled, cancelled, rejected), oldest first."""
        return self._history("orders", "getOrdersHistory", frm, to,
                             {"order_state": order_state, "instrument": instrument},
                             page, max_pages)

    def deals_history(self, frm, to=None, *, deal_type=None, instrument=None,
                      page: int = 200, max_pages: int = 50) -> list:
        """Deals (open, close, balance, swaps, fees), oldest first."""
        return self._history("deals", "getDealsHistory", frm, to,
                             {"deal_type": deal_type, "instrument": instrument},
                             page, max_pages)

    # ── market data ────────────────────────────────────────────────────────────
    def candles(self, instrument: str, timeframe: str, *, frm, to=None, count: int | None = None,
                price_type: str = "bid") -> list:
        """Candles, oldest first. Either `frm` + `to`, or `frm` + `count`
        (negative `count` reaches BACK from `frm`). One request; see `candles_back`."""
        if timeframe not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {', '.join(TIMEFRAMES)}")
        q = [("instrument", instrument), ("price_type", price_type),
             ("timeframe", timeframe), ("from", iso(frm))]
        if to is not None:
            q.append(("to", iso(to)))
        elif count:
            q.append(("count", int(count)))
        data = self._ap("GET", f"/v1/market-data/accounts/{self.account_id}/candles", q,
                        op="getCandleHistory") or {}
        return list(data.get("candles") or [])

    def candles_back(self, instrument: str, timeframe: str, n: int, *, end=None,
                     price_type: str = "bid") -> list:
        """The `n` candles before `end` (default now), paging past the per-request cap."""
        cap = int(self.op_limit("getCandleHistory", "max_candles_per_request", 1000) or 1000)
        cap = max(1, min(cap, 1000))
        end_s = time.time() if end is None else (float(end) / 1000 if float(end) > 1e11 else float(end))
        out, seen = [], set()
        cursor = end_s
        while len(out) < n:
            take = min(cap, n - len(out))
            batch = self.candles(instrument, timeframe, frm=cursor, count=-take,
                                 price_type=price_type)
            fresh = []
            for c in batch:
                ts = epoch(c.get("time"))
                if ts is None or ts in seen or ts >= end_s:
                    continue
                seen.add(ts)
                fresh.append(c)
            if not fresh:
                break
            out = fresh + out
            first = epoch(fresh[0].get("time"))
            if first is None or first >= cursor:
                break
            cursor = first
            if len(batch) < take:
                break
        return out[-n:]

    # ── writes: each returns the ACK plus the idempotency key it used ──────────
    def _write(self, method: str, path: str, *, body=None, query=None, op: str,
               idempotency_key: str | None = None, prefix: str = "es") -> dict:
        key = idempotency_key or new_idempotency_key(prefix)
        try:
            ack = self._ap(method, path, query, body, op=op, idempotency_key=key)
        except E.Unavailable as first:
            # The request may or may not have arrived. Sending it again with the
            # SAME key is safe: Exness answers a repeat with the original
            # operation instead of executing twice. A different key would not be.
            if getattr(first, "kind", None) in ("dns", "refused"):
                raise                     # never left this machine
            time.sleep(0.5)
            ack = self._ap(method, path, query, body, op=op, idempotency_key=key)
        ack = dict(ack or {})
        ack.setdefault("client_request_id", key)
        ack["idempotency_key"] = key
        return ack

    def open_position(self, instrument: str, side: str, volume, *, price=None, deviation=None,
                      stop_loss=None, take_profit=None, comment: str | None = None,
                      idempotency_key: str | None = None) -> dict:
        """A market position. `price` (and `deviation`, in points) only matter on
        instruments with instant execution; market execution ignores them."""
        if side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")
        body = {"instrument": instrument, "side": side, "volume": _num(volume)}
        if price is not None:
            body["price"] = _num(price)
            if deviation is not None:
                body["deviation"] = _num(deviation)
        if stop_loss:
            body["stop_loss_price"] = _num(stop_loss)
        if take_profit:
            body["take_profit_price"] = _num(take_profit)
        if comment:
            body["comment"] = str(comment)
        return self._write("POST", f"/v1/trading/accounts/{self.account_id}/positions",
                           body=body, op="openPosition", idempotency_key=idempotency_key,
                           prefix="open")

    def place_order(self, instrument: str, side: str, order_type: str, volume, price, *,
                    stop_loss=None, take_profit=None, comment: str | None = None,
                    idempotency_key: str | None = None) -> dict:
        """A pending `limit` or `stop` order. Market orders go to `open_position`."""
        if side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")
        if order_type not in ("limit", "stop"):
            raise ValueError("order_type must be 'limit' or 'stop'")
        body = {"instrument": instrument, "side": side, "type": order_type,
                "volume": _num(volume), "price": _num(price)}
        if stop_loss:
            body["stop_loss_price"] = _num(stop_loss)
        if take_profit:
            body["take_profit_price"] = _num(take_profit)
        if comment:
            body["comment"] = str(comment)
        return self._write("POST", f"/v1/trading/accounts/{self.account_id}/orders",
                           body=body, op="placePendingOrder", idempotency_key=idempotency_key,
                           prefix="order")

    def attach_sltp(self, position_id, *, stop_loss=None, take_profit=None,
                    comment: str | None = None, idempotency_key: str | None = None) -> dict:
        """An SL/TP order on an open position that has none yet."""
        if not stop_loss and not take_profit:
            raise ValueError("give a stop-loss, a take-profit or both")
        body = {"type": "sltp", "position_id": str(position_id)}
        if stop_loss:
            body["stop_loss_price"] = _num(stop_loss)
        if take_profit:
            body["take_profit_price"] = _num(take_profit)
        if comment:
            body["comment"] = str(comment)
        return self._write("POST", f"/v1/trading/accounts/{self.account_id}/orders",
                           body=body, op="placePendingOrder", idempotency_key=idempotency_key,
                           prefix="sltp")

    def modify_order(self, order_id, *, price=UNSET, stop_loss=UNSET, take_profit=UNSET,
                     comment: str | None = None, idempotency_key: str | None = None) -> dict:
        """Change a pending or SLTP order. UNSET leaves a field alone; None removes
        a stop-loss or take-profit."""
        body = {}
        if price is not UNSET and price is not None:
            body["price"] = _num(price)
        if stop_loss is not UNSET:
            body["stop_loss_price"] = None if not stop_loss else _num(stop_loss)
        if take_profit is not UNSET:
            body["take_profit_price"] = None if not take_profit else _num(take_profit)
        if not body:
            raise ValueError("nothing to change")
        if comment:
            body["comment"] = str(comment)
        return self._write("PATCH", f"/v1/trading/accounts/{self.account_id}/orders/{order_id}",
                           body=body, op="modifyOrder", idempotency_key=idempotency_key,
                           prefix="modify")

    def cancel_order(self, order_id, *, idempotency_key: str | None = None) -> dict:
        return self._write("DELETE", f"/v1/trading/accounts/{self.account_id}/orders/{order_id}",
                           op="cancelPendingOrder", idempotency_key=idempotency_key,
                           prefix="cancel")

    def close_position(self, position_id, *, volume=None, price=None, deviation=None,
                       close_by_position_id=None, idempotency_key: str | None = None) -> dict:
        """Close all of a position, or `volume` of it."""
        q = []
        if volume is not None:
            q.append(("volume", _num(volume)))
        if price is not None:
            q.append(("price", _num(price)))
            if deviation is not None:
                q.append(("deviation", _num(deviation)))
        if close_by_position_id is not None:
            q.append(("close_by_position_id", str(close_by_position_id)))
        return self._write("DELETE",
                           f"/v1/trading/accounts/{self.account_id}/positions/{position_id}",
                           query=q, op="closePosition", idempotency_key=idempotency_key,
                           prefix="close")

    # ── outcome ────────────────────────────────────────────────────────────────
    def wait(self, ack: dict, *, timeout: float = 20.0, events=None) -> dict:
        """Resolve an ACK into its final outcome.

        `events` is an optional `EventsStream` already subscribed to transactions:
        its `transaction_event` is the fastest answer and the only one that
        carries the changed position and order. Operation status is polled as
        well, more slowly, so a missed event cannot hang a trade.

        Returns {"ok": True, "status", "operation_id", "client_request_id",
        "event": <transaction_event or None>}. Raises TradeRejected, or
        OutcomeUnknown when nothing final arrived in time.
        """
        op = ack.get("operation_id")
        cid = ack.get("client_request_id") or ack.get("idempotency_key")
        deadline = time.monotonic() + timeout
        next_poll = time.monotonic() + (1.0 if events is not None else 0.25)
        delay = 0.4
        while True:
            if events is not None:
                ev = events.result_for(cid, op, wait=0.15)
                if ev is not None:
                    return self._final(ev.get("status"), ev.get("error_code"),
                                       ev.get("error_message"), op or ev.get("operation_id"),
                                       cid, ev)
            now = time.monotonic()
            if op and now >= next_poll:
                try:
                    st = self.operation(op)
                except E.NotFound:
                    st = None
                except (E.Unavailable, E.RateLimited):
                    st = None
                if st and st.get("status") not in (None, "pending"):
                    ev = events.result_for(cid, op, wait=0.5) if events is not None else None
                    return self._final(st.get("status"), st.get("error_code"),
                                       st.get("error_message"), op, cid, ev)
                next_poll = now + delay
                delay = min(delay * 1.6, 2.0)
            if now >= deadline:
                raise E.OutcomeUnknown(
                    "Exness accepted the request but sent no final answer in time. It may "
                    "have gone through: check the open positions before sending it again.",
                    operation_id=op, client_request_id=cid)
            if events is None:
                time.sleep(0.1)

    @staticmethod
    def _final(status, code, message, op, cid, event) -> dict:
        if status in ("rejected", "failed"):
            raise E.TradeRejected(E.explain(code, message), operation_id=op, status_text=status,
                                  code=code, name=message)
        return {"ok": True, "status": status, "operation_id": op, "client_request_id": cid,
                "event": event}


def parse_leverage(value) -> int:
    """'1:2000', '2000', 2000 -> 2000. 'Unlimited' and anything unreadable -> 0."""
    if value is None:
        return 0
    s = str(value).strip().lower()
    if ":" in s:
        s = s.split(":", 1)[1]
    m = re.match(r"^\d+", s)
    return int(m.group(0)) if m else 0


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def days_ago(n: float) -> datetime:
    return utc_now() - timedelta(days=n)
