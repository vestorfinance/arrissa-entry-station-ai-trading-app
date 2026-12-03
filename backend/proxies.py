"""Routing the app's outside traffic through proxies the owner adds.

The owner adds any number of proxies and picks, per kind of traffic (brokers, news, the calendar,
AI providers and so on), which proxy it goes through, or none. A site that blocks this server's
address (FXStreet, Investing.com, an Exness trial server) can then be reached through another.

Applied where the traffic leaves, not in every fetcher: `install()` wraps the HTTP libraries the app
and its modules use (requests, curl_cffi, httpx), so each request is matched by its host to a kind
of traffic and sent through that kind's proxy. A module written tomorrow is covered the same way.
Broker gateways live on hosts nobody can list in advance, so their transport asks for the broker
route by name (`for_route("brokers")`).

Never proxied: this machine and private networks, our own domains, and payments. SMTP is not HTTP
and is not covered. Proxies are http:// or https://; SOCKS needs libraries this server lacks.
"""
from __future__ import annotations

import ipaddress
import re
import threading
import time
from urllib.parse import urlsplit

import db

# key, label, what it covers, hosts ("*.x.com" covers x.com and every subdomain)
ROUTES = (
    ("brokers", "Brokers", "Logging in, prices and trades on MetaTrader gateways, TradeLocker and Exness.",
     ("*.exwebterm.com", "*.exness.com", "*.exness.global", "*.tradelocker.com")),
    ("news", "Market news", "TradingView and FXStreet headlines.",
     ("news-headlines.tradingview.com", "*.fxstreet.com")),
    ("calendar", "Economic calendar", "The calendar of releases, forecasts and actuals.",
     ("*.forexprostools.com",)),
    ("bonds", "Bond yields", "Investing.com, Yahoo Finance, the US Treasury and TradingView's scanner.",
     ("*.investing.com", "*.yahoo.com", "home.treasury.gov", "www.tradingview.com", "scanner.tradingview.com")),
    ("sentiment", "Retail sentiment", "Myfxbook's retail positioning.", ("*.myfxbook.com",)),
    ("fedwatch", "Fed Watch", "CME FedWatch rate odds.", ("*.cmegroup.com", "*.quikstrike.net")),
    ("truth", "Truth Social", "Posts watched for market impact.", ("*.truthsocial.com",)),
    ("ai", "AI providers", "OpenAI, Anthropic, DeepSeek, Gemini, Grok, Groq and OpenRouter.",
     ("api.openai.com", "api.anthropic.com", "api.deepseek.com", "generativelanguage.googleapis.com",
      "api.x.ai", "api.groq.com", "*.openrouter.ai")),
    ("telegram", "Telegram", "Your bot's messages and buttons.", ("api.telegram.org",)),
    ("other", "Everything else", "Any other site the app or a module reaches.", ()),
)
ROUTE_KEYS = tuple(r[0] for r in ROUTES)
NEVER = ("*.entrystation.com", "*.paystack.co", "*.paystack.com", "api.ipify.org")
SCHEMES = ("http", "https")
TTL_S = 15

_lock = threading.Lock()
_cache: tuple[float, dict] = (0.0, {})


# ── which proxy a request goes through ───────────────────────────────────────
def _match(host: str, pattern: str) -> bool:
    if pattern.startswith("*."):
        base = pattern[2:]
        return host == base or host.endswith("." + base)
    return host == pattern


def _local(host: str) -> bool:
    if host in ("localhost", "") or host.endswith(".local") or host.endswith(".internal"):
        return True
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        return False


def route_of(host: str) -> str | None:
    """The kind of traffic a host is, or None for traffic that is never proxied."""
    h = (host or "").lower().strip(".")
    if not h or _local(h) or any(_match(h, p) for p in NEVER):
        return None
    for key, _l, _d, hosts in ROUTES:
        if any(_match(h, p) for p in hosts):
            return key
    return "other"


def _table() -> dict:
    """{route: proxy url} for every route that has an enabled proxy. Read at most every few
    seconds: every outside request asks, and most of them must not cost a database round trip."""
    global _cache
    now = time.monotonic()
    if _cache[0] > now:
        return _cache[1]
    with _lock:
        if _cache[0] > now:
            return _cache[1]
        out = {}
        try:
            import auth
            with db.connect() as conn:
                rows = conn.execute(
                    "SELECT r.route, p.url_enc FROM proxy_routes r JOIN proxies p ON p.id = r.proxy_id "
                    "WHERE p.enabled").fetchall()
            for r in rows:
                try:
                    out[r["route"]] = auth.decrypt(r["url_enc"])
                except Exception:
                    pass
        except Exception:
            out = _cache[1]            # the database blinked: keep routing as before, not direct
        _cache = (now + TTL_S, out)
        return out


def invalidate():
    global _cache
    _cache = (0.0, _cache[1])


def for_route(key: str) -> str | None:
    return _table().get(key)


def for_url(url) -> str | None:
    try:
        host = urlsplit(str(url)).hostname or ""
    except Exception:
        return None
    key = route_of(host)
    return _table().get(key) if key else None


# ── applied where traffic leaves ─────────────────────────────────────────────
_installed = False


def install():
    """Wrap requests, curl_cffi and httpx so every request picks its proxy by host. A caller that
    passes its own proxy keeps it. Safe to call more than once."""
    global _installed
    if _installed:
        return
    _installed = True
    try:
        import requests.sessions as rs
        orig = rs.Session.request

        def request(self, method, url, *a, **kw):
            if "proxies" not in kw and not self.proxies:
                p = for_url(url)
                if p:
                    kw["proxies"] = {"http": p, "https": p}
            return orig(self, method, url, *a, **kw)
        rs.Session.request = request
    except Exception:
        pass
    try:
        from curl_cffi.requests import session as cs

        def wrap(fn):
            def call(self, method, url, *a, **kw):
                if "proxy" not in kw and "proxies" not in kw and not getattr(self, "proxies", None):
                    p = for_url(url)
                    if p:
                        kw["proxy"] = p
                return fn(self, method, url, *a, **kw)
            return call
        cs.Session.request = wrap(cs.Session.request)

        orig_async = cs.AsyncSession.request

        async def arequest(self, method, url, *a, **kw):
            if "proxy" not in kw and "proxies" not in kw and not getattr(self, "proxies", None):
                p = for_url(url)
                if p:
                    kw["proxy"] = p
            return await orig_async(self, method, url, *a, **kw)
        cs.AsyncSession.request = arequest

        orig_ws = cs.AsyncSession.ws_connect

        async def ws_connect(self, url, *a, **kw):
            if "proxy" not in kw and "proxies" not in kw and not getattr(self, "proxies", None):
                p = for_url(url)
                if p:
                    kw["proxy"] = p
            return await orig_ws(self, url, *a, **kw)
        cs.AsyncSession.ws_connect = ws_connect
    except Exception:
        pass
    try:
        import httpx

        def mounts(kw, sync):
            # The AI SDKs build their own clients per call; a client given its own transport or
            # proxy keeps it.
            if any(k in kw for k in ("proxy", "proxies", "mounts", "transport")):
                return kw
            m = {}
            table = _table()
            for key, _l, _d, hosts in ROUTES:
                p = table.get(key)
                if p and key != "other":
                    for h in hosts:
                        m[f"all://{h}"] = httpx.HTTPTransport(proxy=p) if sync else httpx.AsyncHTTPTransport(proxy=p)
            return {**kw, "mounts": m} if m else kw
        c_init, a_init = httpx.Client.__init__, httpx.AsyncClient.__init__

        def client_init(self, *a, **kw):
            c_init(self, *a, **mounts(kw, True))

        def aclient_init(self, *a, **kw):
            a_init(self, *a, **mounts(kw, False))
        httpx.Client.__init__ = client_init
        httpx.AsyncClient.__init__ = aclient_init
    except Exception:
        pass


# ── the owner's list ─────────────────────────────────────────────────────────
_URL = re.compile(r"^(https?)://(?:([^:@/\s]+)(?::([^@/\s]*))?@)?([a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\]):(\d{1,5})/?$")


def parse(url: str) -> dict:
    """Read a proxy address the way a person types it. Raises ValueError saying what is wrong."""
    s = str(url or "").strip()
    if s and "://" not in s:
        s = "http://" + s
    m = _URL.match(s)
    if not m:
        if s.split("://")[0].lower().startswith("socks"):
            raise ValueError("SOCKS proxies are not supported yet. Use the http:// address your provider gives.")
        raise ValueError("Write it as http://host:port, or http://user:password@host:port.")
    scheme, user, pw, host, port = m.groups()
    if not 0 < int(port) < 65536:
        raise ValueError("That port is not a port number.")
    return {"url": s, "scheme": scheme, "user": user or "", "has_password": bool(pw), "host": host, "port": int(port)}


def shown(url: str) -> str:
    """The address with any password hidden."""
    try:
        p = parse(url)
    except ValueError:
        return "unreadable"
    who = f"{p['user']}:••••@" if p["has_password"] else (f"{p['user']}@" if p["user"] else "")
    return f"{p['scheme']}://{who}{p['host']}:{p['port']}"


def check(url: str) -> dict:
    """Send one request through it and say which address the world sees, and how long it took."""
    import requests
    t0 = time.monotonic()
    try:
        r = requests.get("https://api.ipify.org?format=json", proxies={"http": url, "https": url}, timeout=15)
        r.raise_for_status()
        return {"ok": True, "exit_ip": r.json().get("ip"), "ms": round((time.monotonic() - t0) * 1000)}
    except Exception as e:
        msg = str(e)
        why = ("the proxy asked for a username and password" if "407" in msg else
               "the proxy did not answer" if "timed out" in msg.lower() or "timeout" in msg.lower() else
               "could not connect to the proxy" if "connect" in msg.lower() else msg[:160])
        return {"ok": False, "error": why, "ms": round((time.monotonic() - t0) * 1000)}
