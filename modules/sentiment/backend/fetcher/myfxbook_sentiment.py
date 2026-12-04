"""Fetch Myfxbook Community Outlook (retail long/short sentiment).

Two data paths, both reverse-engineered from www.myfxbook.com.har:

  * API (default when credentials exist), the official JSON endpoint
    /api/get-community-outlook.json. Needs a session from /api/login.json
    (a free Myfxbook account). Returns 187 symbols with long/short percentages,
    volumes, and open-position counts. Small, fast, stable.

  * HTML fallback (no account), scrapes the /community/outlook page table.
    Fewer symbols and no volumes/positions, but needs no login.

Credentials load from env vars MYFXBOOK_EMAIL / MYFXBOOK_PASSWORD, or a .env
file beside this script. Myfxbook sits behind Cloudflare, so requests use
curl_cffi (Chrome impersonation). The API session is cached to .myfxbook_session
and only refreshed when it expires.

Usage:
    python myfxbook_sentiment.py                  # API if creds, else HTML
    python myfxbook_sentiment.py --source html    # force the HTML scraper
    python myfxbook_sentiment.py --out sentiment.json
    python myfxbook_sentiment.py --symbols-only    # keep only symbols.json members
"""

import argparse
import json
import os
import re
import time
import urllib.parse
from pathlib import Path

from curl_cffi import requests

OUTLOOK_URL = "https://www.myfxbook.com/community/outlook"
LOGIN_API = "https://www.myfxbook.com/api/login.json"
OUTLOOK_API = "https://www.myfxbook.com/api/get-community-outlook.json"

_HERE = Path(__file__).resolve().parent
ENV_FILE = _HERE / ".env"
SESSION_CACHE = _HERE / ".myfxbook_session"

ROW_RE = re.compile(r'<tr class="outlook-symbol-row".*?</tr>', re.S)


def _pct(row: str, bar_class: str) -> float | None:
    m = re.search(rf'{bar_class}" style="width:\s*([\d.]+)%', row)
    return float(m.group(1)) if m else None


def _num(row: str, cell_id: str) -> float | None:
    # Thousands are comma-grouped (gold quotes as "4,285.68"), so commas must be
    # part of the match and stripped, matching [\d.]+ alone would yield 4.0.
    m = re.search(rf'id="{cell_id}"[^>]*>\s*([\d.,]+)', row)
    return float(m.group(1).rstrip(",").replace(",", "")) if m else None


def _pips(row: str, cell_id: str) -> int | None:
    # The number sits in its own span immediately before the word "pips":
    #   ...>-176</span> pips
    m = re.search(rf'id="{cell_id}".*?>(-?[\d,]+)</span>\s*pips', row, re.S)
    return int(m.group(1).rstrip(",").replace(",", "")) if m else None


# curl_cffi's plain "chrome" alias points at a TLS/JA3 fingerprint Myfxbook's
# Cloudflare now challenges (403 "Just a moment"). Which concrete Chrome profile
# clears the challenge changes as Cloudflare rotates its bot-management config,
# at time of writing only chrome124 passes, so we try a spread and REMEMBER the
# one that worked, which makes recovery automatic when the allowlist shifts.
IMPERSONATE_PROFILES = [
    "chrome124", "chrome131", "chrome136", "chrome142", "chrome145", "chrome146",
    "chrome123", "chrome120", "chrome116", "chrome110",
]
_good_profile: str | None = None


def _profile_order() -> list[str]:
    """Candidate impersonation profiles, last-known-good first (so the common
    path is a single request)."""
    if _good_profile and _good_profile in IMPERSONATE_PROFILES:
        return [_good_profile] + [p for p in IMPERSONATE_PROFILES if p != _good_profile]
    return list(IMPERSONATE_PROFILES)


def fetch_outlook_html(retries: int = 4) -> str:
    """Load the outlook page through a Cloudflare-clearing session.

    Deliberately gentle so we don't trip Cloudflare's rate limiter (HTTP 429 /
    error 1015): the happy path is a SINGLE request with the last-known-good
    profile; only on failure do we try one different profile per attempt,
    spaced out. A 429 aborts immediately, more requests only make it worse, so
    the caller backs off instead of bursting."""
    global _good_profile
    last_error: Exception | None = None
    order = _profile_order()
    for attempt in range(retries):
        prof = order[attempt % len(order)]
        try:
            session = requests.Session(impersonate=prof)
            resp = session.get(OUTLOOK_URL, headers={"referer": "https://www.myfxbook.com/"},
                               timeout=30)
            if resp.status_code == 429:
                # Rate limited: keep the good profile, bail so the caller cools off.
                raise RuntimeError(f"[{prof}] HTTP 429 rate limited, backing off")
            resp.raise_for_status()
            if "outlook-symbol-row" in resp.text:
                _good_profile = prof               # cache the winner for next time
                return resp.text
            last_error = RuntimeError(f"[{prof}] outlook table not present (Cloudflare challenge?)")
        except Exception as exc:
            last_error = RuntimeError(f"[{prof}] {exc}")
            if "429" in str(exc):
                break                              # don't burst into a rate limit
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"failed to fetch Myfxbook outlook after {retries} attempts: {last_error}")


def parse_sentiment(html: str) -> list[dict]:
    """Parse each symbol's retail long/short sentiment from the outlook table."""
    out = []
    for row in ROW_RE.finditer(html):
        r = row.group(0)
        sym_m = re.search(r'symbolName="([^"]+)"', r)
        if not sym_m:
            continue
        symbol = sym_m.group(1)
        out.append({
            "symbol": symbol,
            "short_percent": _pct(r, "progress-bar-danger"),
            "long_percent": _pct(r, "progress-bar-success"),
            "popularity_percent": _pct(r, "yellow-casablanca"),
            "avg_short_price": _num(r, f"shortPriceCell{symbol}"),
            "short_distance_pips": _pips(r, f"shortDisCell{symbol}"),
            "avg_long_price": _num(r, f"longPriceCell{symbol}"),
            "long_distance_pips": _pips(r, f"longDisCell{symbol}"),
            "current_price": _num(r, f"rateCell{symbol}"),
            "source": "myfxbook",
        })
    return out


# --- Official API path -----------------------------------------------------

class RateLimited(RuntimeError):
    """The Myfxbook API's daily request quota is exhausted. Retrying within the
    same day won't help, callers should fall back to the HTML source."""


def _from_connections() -> tuple[str, str] | None:
    """The credentials as the OPERATOR entered them, in Settings > Connections.

    This is the way they are meant to arrive. Editing a .env file means shell
    access, a restart, and a secret sitting in plaintext next to the code, which
    is a lot to ask of somebody whose only other job here is pasting an API key
    into a form.

    Stored encrypted, like every other connection. Read at call time rather than
    at import, so entering them starts the next fetch working without a restart.

    Community-wide sentiment is one figure for the whole instance, not per user,
    so the first account holding the connection supplies it, on a single-user
    box that is simply the owner.
    """
    try:
        import connections
        for user_id in connections.users_with("myfxbook"):
            email = connections.value(user_id, "myfxbook", "email")
            password = connections.secret(user_id, "myfxbook", "password")
            if email and password:
                return (email, password)
    except Exception:
        pass
    return None


def _load_credentials() -> tuple[str, str] | None:
    """Connections first, then MYFXBOOK_EMAIL / MYFXBOOK_PASSWORD from env."""
    from_ui = _from_connections()
    if from_ui:
        return from_ui

    email = os.environ.get("MYFXBOOK_EMAIL")
    password = os.environ.get("MYFXBOOK_PASSWORD")
    if not (email and password) and ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip()
            if key == "MYFXBOOK_EMAIL":
                email = email or val
            elif key == "MYFXBOOK_PASSWORD":
                password = password or val
    return (email, password) if email and password else None


# A single curl_cffi session is reused across calls (connection keep-alive) and
# rebuilt only when a request fails, so long-running polling stays cheap.
_SESSION = None


def _session(fresh: bool = False):
    global _SESSION
    if fresh or _SESSION is None:
        # Reuse the profile the HTML path found to clear Cloudflare (it runs every
        # cycle, so it discovers a working fingerprint before the API is polled).
        _SESSION = requests.Session(impersonate=_profile_order()[0])
    return _SESSION


def _login() -> str:
    """Log in and return the API session token (decoded, the API returns it
    already URL-encoded, which would double-encode if passed through as-is)."""
    creds = _load_credentials()
    if not creds:
        raise RuntimeError("no Myfxbook credentials (set MYFXBOOK_EMAIL / MYFXBOOK_PASSWORD)")
    email, password = creds
    resp = _session().get(LOGIN_API, params={"email": email, "password": password}, timeout=30)
    data = resp.json()
    if data.get("error") or not data.get("session"):
        raise RuntimeError(f"Myfxbook login failed: {data.get('message')}")
    token = urllib.parse.unquote(data["session"])
    SESSION_CACHE.write_text(token)
    return token


def _current_token() -> str:
    """The cached session token, logging in to mint one if absent."""
    if SESSION_CACHE.exists():
        cached = SESSION_CACHE.read_text().strip()
        if cached:
            return cached
    return _login()


def fetch_sentiment_api(retries: int = 5) -> list[dict]:
    """Fetch community outlook via the official API.

    Resilient for continual use: reuses one session, transparently re-logs-in
    when the token expires ("Invalid session"), and retries transient network /
    Cloudflare failures with backoff, rebuilding the session each time.
    """
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            resp = _session().get(OUTLOOK_API, params={"session": _current_token()}, timeout=30)
            data = resp.json()
            if data.get("error"):
                message = data.get("message") or ""
                if "session" in message.lower():
                    _login()  # token expired: refresh and retry
                    raise RuntimeError("session expired; refreshed")
                if "limit" in message.lower():
                    # daily quota hit: pointless to retry, bail so we fall back to HTML
                    raise RateLimited(f"Myfxbook outlook API error: {message}")
                raise RuntimeError(f"Myfxbook outlook API error: {message}")
            return [{
                "symbol": s["name"],
                "short_percent": s.get("shortPercentage"),
                "long_percent": s.get("longPercentage"),
                "short_volume": s.get("shortVolume"),
                "long_volume": s.get("longVolume"),
                "short_positions": s.get("shortPositions"),
                "long_positions": s.get("longPositions"),
                "total_positions": s.get("totalPositions"),
                "avg_short_price": s.get("avgShortPrice"),
                "avg_long_price": s.get("avgLongPrice"),
                "source": "myfxbook",
            } for s in data.get("symbols", [])]
        except RateLimited:
            raise                 # daily quota: fail fast, don't burn retries
        except Exception as exc:
            last_error = exc
            _session(fresh=True)  # rebuild the connection for the next attempt
            time.sleep(min(1.5 * (attempt + 1), 10))
    raise RuntimeError(f"Myfxbook API failed after {retries} attempts: {last_error}")


def fetch_sentiment(symbols_only: bool = False, source: str = "auto") -> list[dict]:
    """Fetch sentiment via the API (default when credentials exist) or HTML.

    In "auto"/"api" mode the API is tried first, but ANY failure (daily quota,
    login, Cloudflare) transparently falls back to the HTML scraper, which needs
    no account and has no quota, so a caller always gets data if either path is
    up. Pass source="html" to skip the API entirely."""
    if source == "auto":
        source = "api" if _load_credentials() else "html"
    if source == "api":
        try:
            data = fetch_sentiment_api()
        except Exception:
            data = parse_sentiment(fetch_outlook_html())   # fall back to the scraper
    else:
        data = parse_sentiment(fetch_outlook_html())
    if symbols_only:
        try:
            with open(_HERE / "symbols.json") as f:
                valid = set(json.load(f)["symbols"])
            data = [d for d in data if d["symbol"] in valid]
        except FileNotFoundError:
            pass
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch Myfxbook community sentiment")
    parser.add_argument("--out", help="write results to a JSON file")
    parser.add_argument("--symbols-only", action="store_true",
                        help="keep only symbols present in symbols.json")
    parser.add_argument("--source", choices=["auto", "api", "html"], default="auto",
                        help="data source (default: api if credentials exist, else html)")
    args = parser.parse_args()

    data = fetch_sentiment(symbols_only=args.symbols_only, source=args.source)

    # Extra column: open positions (API) or popularity % (HTML), whichever exists.
    has_positions = any(d.get("total_positions") is not None for d in data)
    extra_label = "Positions" if has_positions else "Popularity"

    print(f"Myfxbook community sentiment: {len(data)} symbols\n")
    print(f"  {'Symbol':10} {'Short':>6} {'Long':>6} {extra_label:>12}  Bias")
    for d in sorted(data, key=lambda x: -(x["long_percent"] or 0)):
        long = d["long_percent"] or 0
        bias = "LONG" if long >= 60 else "SHORT" if long <= 40 else "mixed"
        extra = d.get("total_positions") if has_positions else d.get("popularity_percent")
        extra_str = f"{extra:,.0f}" if extra is not None else "-"
        print(f"  {d['symbol']:10} {d['short_percent']:5.0f}% {d['long_percent']:5.0f}% "
              f"{extra_str:>12}  {bias}")

    if args.out:
        with open(args.out, "w") as f:
            json.dump(data, f, indent=2)
        print(f"\nSaved {len(data)} symbols to {args.out}")


if __name__ == "__main__":
    main()
