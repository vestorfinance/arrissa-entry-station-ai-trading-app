"""What an AI model costs, for any model a user can pick.

billing.LLM_PRICING holds a handful of rates by hand, and every model it did not list
was costed at nothing: a goal on gpt-6 showed no model time, the "no price set" warning
on every turn, and the cheaper-model swaps that keep analysis runs cheap never fired, so
the analysts ran on the most expensive model of all. New models arrive every month; a
hand-kept table is always behind.

So the rates come from OpenRouter's public model list (no key, no account; nothing about
this installation is sent). For a provider's own models OpenRouter lists that provider's
own price. Fetched in the background, kept in the database so a restart offline still
has them, refreshed daily. A model the list does not have stays unpriced: no rate is
ever guessed.
"""
from __future__ import annotations

import re
import threading
import time

SOURCE = "https://openrouter.ai/api/v1/models"
REFRESH_S = 24 * 3600
RETRY_S = 3600
TIMEOUT_S = 20

_mem = {"prices": None, "at": 0.0, "tried": 0.0}
_lock = threading.Lock()
_busy = threading.Lock()

# A dated or "latest" snapshot of a listed model costs what the model does:
# claude-opus-4-5-20251101 is claude-opus-4.5, gpt-4.1-2025-04-14 is gpt-4.1.
_SNAPSHOT = re.compile(r"^(-\d{4}-\d{2}-\d{2}|-\d{8}|-\d{4}|-latest)$")


def parse(body: dict) -> dict:
    """{model id: {in, in_cache, out}} in USD per million tokens, from the list's body."""
    out = {}
    for m in (body or {}).get("data") or []:
        mid = str(m.get("id") or "").lower()
        if not mid or ":" in mid:              # :free, :batch and the like are not the API price
            continue
        p = m.get("pricing") or {}
        try:
            pin, pout = float(p.get("prompt")), float(p.get("completion"))
            cache = float(p.get("input_cache_read") or pin)
        except (TypeError, ValueError):
            continue
        if pin < 0 or pout < 0 or (pin == 0 and pout == 0):
            continue
        out[mid] = {"in": round(pin * 1e6, 6), "in_cache": round(cache * 1e6, 6),
                    "out": round(pout * 1e6, 6)}
    return out


def match(model: str, prices: dict) -> dict | None:
    """The listed price for this model id, as a provider's own API names it. Pure.

    The list says "openai/gpt-5.5" and "anthropic/claude-opus-4.5"; an API says "gpt-5.5"
    and "claude-opus-4-5-20251101". Exact names win; a dated snapshot of a listed model
    matches it; nothing else does, so gpt-5.5 never takes gpt-5's price."""
    if not model or not prices:
        return None
    m = str(model).strip().lower()
    if m in prices:
        return prices[m]
    if "/" in m:
        m = m.rsplit("/", 1)[1]
    best, best_len = None, -1
    for pid, p in prices.items():
        base = pid.split("/", 1)[1] if "/" in pid else pid
        for form in {base, base.replace(".", "-")}:
            if m == form or (m.startswith(form) and _SNAPSHOT.match(m[len(form):])):
                if len(form) > best_len:
                    best, best_len = p, len(form)
    return best


# ── keeping the list ─────────────────────────────────────────────────────────
def _ensure(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS model_prices (id INT PRIMARY KEY DEFAULT 1, "
                 "prices JSONB NOT NULL, fetched_at TIMESTAMPTZ NOT NULL DEFAULT now())")


def _from_db():
    try:
        import db
        with db.connect() as conn:
            _ensure(conn)
            r = conn.execute("SELECT prices, EXTRACT(EPOCH FROM fetched_at) AS at FROM model_prices "
                             "WHERE id = 1").fetchone()
            conn.commit()
        if r and r["prices"]:
            return r["prices"], float(r["at"])
    except Exception:
        pass
    return None, 0.0


def _to_db(prices):
    try:
        import db
        from psycopg.types.json import Json
        with db.connect() as conn:
            _ensure(conn)
            conn.execute("INSERT INTO model_prices (id, prices, fetched_at) VALUES (1, %s, now()) "
                         "ON CONFLICT (id) DO UPDATE SET prices = EXCLUDED.prices, fetched_at = now()",
                         (Json(prices),))
            conn.commit()
    except Exception:
        pass


def refresh() -> bool:
    """Fetch the list now. True when it was fetched and had prices in it."""
    if not _busy.acquire(blocking=False):
        return False
    try:
        _mem["tried"] = time.time()
        import requests
        r = requests.get(SOURCE, timeout=TIMEOUT_S, headers={"Accept": "application/json"})
        r.raise_for_status()
        prices = parse(r.json())
        if len(prices) < 20:                   # an error page or an empty answer, not a price list
            return False
        with _lock:
            _mem.update(prices=prices, at=time.time())
        _to_db(prices)
        return True
    except Exception as e:
        print(f"[model-prices] could not fetch the price list: {e!r}", flush=True)
        return False
    finally:
        _busy.release()


def _refresh_later():
    threading.Thread(target=refresh, name="model-prices", daemon=True).start()


def prices() -> dict:
    """The list as known now. Never waits on the network: a missing or old list is
    fetched in the background and used from the next call."""
    with _lock:
        have, at = _mem["prices"], _mem["at"]
    if have is None:
        have, at = _from_db()
        if have is not None:
            with _lock:
                _mem.update(prices=have, at=at)
    now = time.time()
    if (have is None or now - at > REFRESH_S) and now - _mem["tried"] > RETRY_S:
        _mem["tried"] = now
        _refresh_later()
    return have or {}


def lookup(model: str) -> dict | None:
    return match(model, prices())


def warm():
    """At start: load what was kept, and fetch if it is missing or old."""
    prices()
