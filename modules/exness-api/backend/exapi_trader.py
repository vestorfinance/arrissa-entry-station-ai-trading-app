"""
ExnessApiTrader: an Exness account over Exness's official Trader API, behind the
same canonical interface as every other broker.

Like the MT5 adapter it subclasses `broker_base.TraderBase` and implements only
the primitives, so the SL/TP and money calculators, sizing, the command parser
and the bulk close / break-even / lock-profit orchestration behave identically.

What is different about this API, and where each difference is absorbed:

* **SL and TP are not on the position.** Exness keeps them on a linked `sltp`
  order. `positions()` joins them back on; `_submit_modify_position` edits,
  attaches or cancels that order.
* **Positions carry no profit.** It is marked here against the live tick with
  Exness's own published formula: volume x price move x contract size x the
  quote-to-account rate. Account equity is Exness's own figure.
* **Writes are asynchronous.** Each returns an operation id; the outcome comes
  on the events stream (or from operation status). Nothing here reports a
  trade as done before Exness says it is, and an unknown outcome says so.
* **Positions carry no comment.** The comment is still sent (it shows in the
  Exness terminal), and the tag is also remembered locally so the app can tell
  its own trades from the user's.
* **Leverage can be capped (HMR).** The account stream reports the periods, and
  `margin_required` applies the cap in force for that instrument.
"""
from __future__ import annotations

import functools
import queue
import re
import time

import brokers as core_brokers          # core
from broker_base import TraderBase     # core

from exness_trader_api import errors as E
from exness_trader_api import hmr as H
from exness_trader_api.client import epoch, parse_leverage
from exness_trader_api.client import UNSET
from exness_trader_api.decimals import fmt_price, fmt_volume, to_float

import exapi_store as store
from exapi_hub import HUB

BROKER_ID = "exness-api"

# Minutes -> Exness timeframe. Core speaks minutes; an unsupported count rounds
# DOWN to the nearest supported one (more bars rather than fewer, never an error).
_TF_BY_MIN = {1: "M1", 3: "M3", 5: "M5", 10: "M10", 15: "M15", 30: "M30", 60: "H1",
              120: "H2", 240: "H4", 1440: "D1", 10080: "W1", 43200: "MN"}

# Exness's order reasons -> the MT-style close reasons core already labels.
_REASON_INT = {"sl": 4, "tp": 5, "so": 6}

# Exness's "Unlimited" leverage has no number. Margin is estimated at the highest
# finite leverage instead: an estimate that errs towards MORE margin, never less.
UNLIMITED_AS = 2000
DEFAULT_SLIPPAGE_POINTS = 20       # instant execution, when the caller named none

_FX = re.compile(r"^[A-Z]{6}$")
_FIAT = set("""USD EUR GBP JPY CHF AUD NZD CAD SEK NOK DKK PLN TRY ZAR MXN SGD HKD ILS CNH
CNY CZK HUF RON THB INR IDR KRW MYR PHP TWD AED SAR QAR KWD BHD BRL ARS CLP COP""".split())


class TradeRefused(ValueError):
    """Exness accepted the request and then refused the trade, in plain words."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class OutcomeUnknown(RuntimeError):
    """Sent and acknowledged, no final answer in time. It may have gone through."""


def _categorize(name: str, category: str = "") -> str:
    c = (category or "").lower()
    for needle, cat in (("forex", "forex"), ("fx", "forex"), ("crypto", "crypto"),
                        ("metal", "metals"), ("energ", "energies"), ("oil", "energies"),
                        ("indic", "indices"), ("index", "indices"), ("stock", "stocks"),
                        ("share", "stocks")):
        if needle in c:
            return cat
    m = re.match(r"[A-Z0-9]+", name or "")
    s = m.group(0) if m else (name or "").upper()
    if s.startswith(("XAU", "XAG", "XPT", "XPD", "XAL", "XCU", "XNI", "XPB", "XZN")):
        return "metals"
    if s.startswith(("XNG", "XBR", "XTI", "USOIL", "UKOIL")):
        return "energies"
    if s.startswith(("BTC", "ETH", "XRP", "LTC", "SOL", "DOGE", "ADA", "BCH", "DOT", "LINK")):
        return "crypto"
    if _FX.match(s) and s[:3] in _FIAT and s[3:] in _FIAT:
        return "forex"
    for q in ("USDT", "USD"):
        if s.endswith(q) and len(s) > len(q) and s[:-len(q)] not in _FIAT:
            return "crypto"
    return "other"


def _guess_digits(name: str) -> int:
    """Digits for an instrument whose conditions have not been fetched yet. Replaced
    by the real `point_digits` as soon as they have (the hub warms them)."""
    s = (name or "").upper()
    cat = _categorize(name)
    if cat == "forex":
        return 3 if s[3:6] == "JPY" else 5
    if cat == "metals":
        return 3
    if cat == "energies":
        return 3
    return 2


def _tf_string(tf_minutes) -> str:
    try:
        m = int(tf_minutes)
    except (TypeError, ValueError):
        return "M15"
    if m in _TF_BY_MIN:
        return _TF_BY_MIN[m]
    lower = [k for k in sorted(_TF_BY_MIN) if k <= m]
    return _TF_BY_MIN[lower[-1]] if lower else "M1"


def _ms(iso_time):
    s = epoch(iso_time)
    return int(s * 1000) if s is not None else None


def _iso(epoch_s):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(float(epoch_s), timezone.utc).isoformat()


def _secs(ms, default=None):
    """Core's epoch MILLISECONDS -> seconds; its 'up to now' sentinel -> default."""
    try:
        s = float(ms) / 1000.0
    except (TypeError, ValueError):
        return default
    if s <= 0 or s > time.time() + 86400:
        return default
    return s


def _base_name(name: str) -> str:
    """'XAUUSDm' -> 'XAUUSD': an account-type suffix is trailing lowercase."""
    s = str(name or "").strip().replace("/", "")
    return re.sub(r"[a-z]+$", "", s) if re.search(r"[A-Z]", s) else s


def _mapped(fn):
    """Gateway exceptions -> core's, so the app answers in the right status and words."""
    @functools.wraps(fn)
    def run(self, *a, **kw):
        try:
            return fn(self, *a, **kw)
        except E.ExnessApiError as e:
            raise self._translate(e) from None
    return run


class ExnessApiTrader(TraderBase):
    """One Exness account over the official API."""

    def __init__(self, account, user_id=None):
        self.account = str(account)
        self.user_id = user_id
        self._meta = None
        self._meta_at = 0.0

    # ── plumbing ───────────────────────────────────────────────────────────────
    @property
    def _e(self):
        return HUB.entry(self.user_id, self.account)

    def _translate(self, e: E.ExnessApiError) -> Exception:
        acct = self.account
        text = str(e)
        if isinstance(e, E.TradeRejected):
            if e.code in (1002, 2000, 2001, 2002):
                return core_brokers.AccountRefused(f"Account {acct}: {text}")
            return TradeRefused(text, code=e.code)
        if isinstance(e, E.OutcomeUnknown):
            return OutcomeUnknown(text)
        if isinstance(e, E.PermissionDenied):
            self._note(text)
            return core_brokers.AccountRefused(f"Account {acct}: {text}")
        if isinstance(e, E.AuthError):
            self._note(text)
            return core_brokers.SessionExpired(
                f"Exness refused the API key for account {acct}. {text} "
                f"Add a new key for it on the Accounts page.")
        if isinstance(e, E.NotFound):
            if e.code == 4000:
                return ValueError(text)
            return core_brokers.AccountRefused(f"Account {acct}: {text}")
        if isinstance(e, (E.RateLimited, E.Unavailable, E.Blocked)):
            return core_brokers.SessionExpired(text)
        if isinstance(e, E.BadRequest):
            return ValueError(text)
        return RuntimeError(text)

    def _note(self, text):
        try:
            store.set_error(self.user_id, self.account, text)
        except Exception:
            pass

    # ── identity ───────────────────────────────────────────────────────────────
    @property
    def meta(self) -> dict:
        if self._meta is None or time.time() - self._meta_at > 60:
            row = store.account_row(self.user_id, self.account)
            if row is None:
                raise core_brokers.NoAccount(
                    f"Account {self.account} is not connected on Exness Official API.")
            self._meta = {
                "account": self.account, "broker": "exness",
                "server": row["server"], "name": row["name"],
                "currency": (row["currency"] or "USD").upper(),
                "leverage": row["leverage"], "is_real": row["is_real"],
                "read_only": row["key_id"] is None or row["key_access"] != "full",
                "account_status": row["account_status"],
                "platform": row["platform"] or "mt5",
            }
            self._meta_at = time.time()
        return self._meta

    # ── instruments ────────────────────────────────────────────────────────────
    @staticmethod
    def _shape(name: str, c: dict) -> dict:
        d = c.get("point_digits")
        d = int(d) if d is not None else _guess_digits(name)
        return {
            "symbol": name,
            "international": c.get("international_name") or c.get("description") or name,
            "description": c.get("description"),
            "category": _categorize(name, c.get("category") or ""),
            "digits": d, "tick_size": 10 ** -d,
            "contract_size": to_float(c.get("contract_size")),
            "volume_min": to_float(c.get("volume_min")),
            "volume_max": to_float(c.get("volume_max")),
            "volume_step": to_float(c.get("volume_step")),
            "currency": c.get("quote_currency"), "currency_profit": c.get("quote_currency"),
            "currency_base": c.get("base_currency"), "currency_margin": c.get("margin_currency"),
            "swap_long": to_float(c.get("swap_long")), "swap_short": to_float(c.get("swap_short")),
            "calc_mode": c.get("calc_mode"), "exec_mode": c.get("exec_mode"),
            "margin_percent": to_float(c.get("margin_percent")),
            "trade_mode": c.get("trade_mode"), "order_types": c.get("order_types"),
            "filling_modes": c.get("filling_modes"), "trade_sessions": c.get("trade_sessions"),
        }

    @_mapped
    def instruments(self) -> list:
        """Every instrument on the account. Rows whose conditions are not fetched yet
        carry a best-guess `digits` and no volume limits; `instrument()` is the
        accessor every calculator uses, and it always has the real ones."""
        e = self._e
        out = []
        for n in HUB.names(e):
            c = HUB.cached_spec(e, n)
            if c is not None:
                out.append(self._shape(n, c))
                continue
            d = _guess_digits(n)
            out.append({"symbol": n, "international": n, "category": _categorize(n),
                        "digits": d, "tick_size": 10 ** -d, "contract_size": None,
                        "volume_min": None, "volume_max": None, "volume_step": None,
                        "currency": None, "currency_profit": None})
        return out

    @_mapped
    def instrument(self, symbol: str) -> dict:
        name = self.resolve(symbol)
        e = self._e
        c = HUB.spec(e, name)
        HUB.want_hmr(e, name)
        return self._shape(name, c)

    @_mapped
    def resolve(self, symbol: str) -> str:
        """The account's own name for what the caller typed: exact, any case, or
        with/without an account-type suffix (XAUUSD / XAUUSDm)."""
        want = str(symbol or "").strip().replace("/", "")
        if not want:
            raise ValueError("no symbol given")
        names = HUB.names(self._e)
        up = {n.upper(): n for n in names}
        if want.upper() in up:
            return up[want.upper()]
        base = {}
        for n in names:
            base.setdefault(_base_name(n).upper(), n)
        hit = base.get(_base_name(want).upper())
        if hit:
            return hit
        raise ValueError(f"instrument {symbol} not tradable on this account")

    def _pair_price(self, base: str, quote: str):
        try:
            name = self.resolve(f"{base}{quote}")
        except Exception:
            return None
        if _base_name(name).upper() != f"{base}{quote}".upper():
            return None
        try:
            return float(self.price(name, "bid"))
        except Exception:
            return None

    # ── prices ─────────────────────────────────────────────────────────────────
    @_mapped
    def price(self, symbol: str, side: str = "bid") -> float:
        name = self.resolve(symbol)
        want_ask = str(side).lower() == "ask"
        e = self._e
        t = HUB.tick(e, name, wait=2.0)
        if t is not None:
            v = t.get("ask") if want_ask else t.get("bid")
            if v is not None:
                return float(v)
        # No live tick: a closed market or a quiet one. The last price is still the
        # last one-minute bar's close, which is what a terminal shows.
        rows = e.client.candles_back(name, "M1", 1, price_type="both")
        if rows:
            r = rows[-1]
            leg = r.get("ask" if want_ask else "bid")
            if isinstance(leg, dict) and leg.get("close") is not None:
                return float(leg["close"])
            if r.get("close") is not None:
                return float(r["close"])
        raise ValueError(f"No price for {name}: no live tick and no recent bars. "
                         "The market may be closed.")

    @_mapped
    def quote(self, symbol: str) -> dict:
        name = self.resolve(symbol)
        t = HUB.tick(self._e, name, wait=2.0)
        if t is not None and t.get("bid") is not None and t.get("ask") is not None:
            return {"bid": float(t["bid"]), "ask": float(t["ask"])}
        return {"bid": self.price(name, "bid"), "ask": self.price(name, "ask")}

    @_mapped
    def quote_age(self, symbol) -> float | None:
        """Seconds since the last tick for this symbol, or None if unknown."""
        name = self.resolve(symbol)
        tk = HUB.ticks(self._e)
        t = tk.get(name, wait=1.0)
        if not t:
            return None
        ts = epoch(t.get("time")) or t.get("at")
        return max(0.0, time.time() - float(ts)) if ts else None

    # ── account ────────────────────────────────────────────────────────────────
    @_mapped
    def balance(self) -> dict:
        st = HUB.state(self._e)
        a = st.get("account_state") or {}
        bal = to_float(a.get("balance"), 0.0)
        eq = to_float(a.get("equity"), bal)
        used = to_float(a.get("used_margin"), 0.0)
        return {"balance": bal, "equity": eq, "margin": round(used, 2),
                "free_margin": round(eq - used, 2), "floating": round(eq - bal, 2),
                "currency": self.meta.get("currency")}

    @_mapped
    def account_info(self) -> dict:
        d = HUB.account_details(self._e)
        s = d.get("settings") or {}
        return {"account": self.account,
                "currency": s.get("currency") or self.meta.get("currency"),
                "name": d.get("account_name") or self.meta.get("name"),
                "broker": "exness", "server": self.meta.get("server"),
                "is_real": self.meta.get("is_real"), "read_only": self.meta.get("read_only"),
                "settings": {"leverage": self.leverage(),
                             "leverage_text": s.get("leverage"),
                             "margin_call_level": s.get("margin_call_level"),
                             "stopout_level": s.get("stopout_level"),
                             "trade_mode": s.get("trade_mode"),
                             "account_status": s.get("account_status"),
                             "execution_mode": s.get("execution_mode")}}

    @_mapped
    def leverage(self) -> int:
        """The account's leverage right now (re-read every few minutes: it can be
        changed in the Personal Area at any time)."""
        try:
            raw = (HUB.account_details(self._e).get("settings") or {}).get("leverage")
        except E.ExnessApiError:
            raw = None
        if raw is not None and str(raw).strip().lower().startswith("unlim"):
            return UNLIMITED_AS
        lev = parse_leverage(raw) or int(self.meta.get("leverage") or 0)
        return lev or 1

    @_mapped
    def margin_required(self, symbol: str, volume: float, price: float = None) -> float:
        """Exness's published used-margin formula, with any HMR cap in force applied.

        forex / forex_no_leverage:  volume x contract x margin_rate x pct
        cfd / cfd_leverage:         volume x contract x price x margin_rate x pct
        pct = 1 / leverage (forex, cfd_leverage) or margin_percent (the fixed modes)."""
        ins = self.instrument(symbol)
        name = ins["symbol"]
        cs = float(ins.get("contract_size") or 0)
        mode = (ins.get("calc_mode") or "").lower()
        lev = self.leverage()
        cap = HUB.hmr_cap(self._e, name)
        if cap:
            lev = min(lev, cap)
        if mode in ("forex_no_leverage", "cfd"):
            mp = float(ins.get("margin_percent") or 0)
            pct = mp / 100.0 if mp > 1 else mp
        else:
            pct = 1.0 / max(lev, 1)
        acct = self.account_currency()
        mccy = (ins.get("currency_margin") or "").upper()
        if mode in ("forex", "forex_no_leverage"):
            rate = self.fx_rate(mccy, acct) if mccy else None
            if rate:
                return round(float(volume) * cs * rate * pct, 2)
            # No direct conversion: price the notional in quote currency instead.
            px = price if price is not None else self.price(name, "ask")
            q = self.fx_rate(self.quote_currency(name), acct) or 1.0
            return round(float(volume) * cs * float(px) * q * pct, 2)
        px = price if price is not None else self.price(name, "ask")
        rate = (self.fx_rate(mccy, acct) if mccy else None) or \
            self.fx_rate(self.quote_currency(name), acct) or 1.0
        return round(float(volume) * cs * float(px) * rate * pct, 2)

    @_mapped
    def hmr_status(self, symbol: str | None = None, upcoming_hours: int = 72) -> dict:
        """HMR straight from this account's stream: is leverage capped on `symbol`
        now, until when, and when the next window starts. Without a symbol, every
        window running now or starting within `upcoming_hours`."""
        e = self._e
        ev = HUB.events(e, wait=3.0)
        name = self.resolve(symbol) if symbol else None
        if name:
            ev.want_hmr([name])
        deadline = time.monotonic() + 3.0
        while not ev.hmr_at and time.monotonic() < deadline and ev.connected:
            time.sleep(0.1)
        periods = list(ev.hmr.values())
        now = time.time()

        def shape(p):
            w = H.window(p)
            return {"id": p.get("period_id"), "kind": p.get("event_type"),
                    "leverage_cap": H.leverage_of(p),
                    "start": _iso(w[0]) if w else None, "end": _iso(w[1]) if w else None,
                    "instruments": (p.get("instruments") or [])[:40],
                    "instrument_count": len(p.get("instruments") or [])}

        base = {"source": "Exness Trader API, live", "account": self.account,
                "account_leverage": self.leverage(),
                "subscribed": list(ev.hmr_wanted), "received": bool(ev.hmr_at)}
        if name:
            mine = [p for p in periods if name in (p.get("instruments") or [])]
            act = H.active(mine, name)
            cap = H.cap(mine, name)
            ends = [H.window(p)[1] for p in act if H.window(p)]
            nxt = sorted(w[0] for w in (H.window(p) for p in mine) if w and w[0] > now)
            return {**base, "symbol": name, "in_hmr": bool(act), "leverage_cap": cap,
                    "lifts_at": _iso(min(ends)) if ends else None,
                    "lifts_in_seconds": int(min(ends) - now) if ends else None,
                    "next_at": _iso(nxt[0]) if nxt else None,
                    "next_in_seconds": int(nxt[0] - now) if nxt else None}
        horizon = now + upcoming_hours * 3600
        act = [shape(p) for p in H.active(periods)]
        soon = [shape(p) for p in periods
                if (lambda w: w and now < w[0] <= horizon)(H.window(p))]
        return {**base, "active": act, "upcoming": sorted(soon, key=lambda x: x["start"] or "")}

    # ── positions and orders ───────────────────────────────────────────────────
    def _pnl(self, name, is_buy, vol, open_price, cur, cache) -> float:
        """Exness's floating PnL: volume x move x contract size x quote->account rate."""
        if cur is None or not open_price:
            return 0.0
        try:
            if name not in cache:
                ins = self.instrument(name)
                cs = float(ins.get("contract_size") or 0)
                rate = self.fx_rate(self.quote_currency(name), self.account_currency()) or 0.0
                cache[name] = (cs, rate)
            cs, rate = cache[name]
            move = (cur - open_price) if is_buy else (open_price - cur)
            return round(vol * move * cs * rate, 2)
        except Exception:
            return 0.0

    def _ticks_for(self, names, wait=1.5) -> dict:
        """Latest ticks for several instruments, subscribing them together and
        waiting once, not once per name."""
        e = self._e
        tk = HUB.ticks(e)
        tk.add(list(names))
        out, deadline = {}, time.monotonic() + wait
        for n in names:
            t = HUB.tick(e, n, wait=max(0.0, deadline - time.monotonic()))
            if t is not None:
                out[n] = t
        return out

    @_mapped
    def positions(self) -> list:
        e = self._e
        st = HUB.state(e)
        sltp = {}
        for o in st.get("orders") or []:
            if o.get("order_type") == "sltp" and o.get("position_id"):
                sltp[str(o["position_id"])] = o
        open_ = [p for p in st.get("positions") or [] if p.get("state") != "closed"]
        if not open_:
            return []
        tags = store.tags(self.user_id, self.account)
        ticks = self._ticks_for({p.get("instrument") for p in open_})
        cache, rows = {}, []
        for p in open_:
            pid = str(p.get("position_id"))
            name = p.get("instrument")
            is_buy = p.get("direction") == "buy"
            vol = to_float(p.get("volume"), 0.0)
            op = to_float(p.get("open_price"), 0.0)
            t = ticks.get(name)
            cur = None
            if t is not None:
                cur = t.get("bid") if is_buy else t.get("ask")
                cur = float(cur) if cur is not None else None
            o = sltp.get(pid) or {}
            rows.append({
                "position_id": pid, "instrument": name, "type": 0 if is_buy else 1,
                "volume": vol, "open_price": op, "current_price": cur,
                "sl": to_float(o.get("stop_loss_price")) or None,
                "tp": to_float(o.get("take_profit_price")) or None,
                "profit": self._pnl(name, is_buy, vol, op, cur, cache),
                "swap": to_float(p.get("swap"), 0.0),
                "commission": to_float(p.get("commission"), 0.0),
                "comment": tags.get(pid),
                "open_time": _ms(p.get("create_time")),
                "sltp_order_id": str(o["order_id"]) if o.get("order_id") else None,
            })
        return rows

    @_mapped
    def orders(self) -> list:
        st = HUB.state(self._e)
        tags = None
        out = []
        for o in st.get("orders") or []:
            kind = o.get("order_type")
            if kind not in ("limit", "stop") or o.get("state") not in (None, "placed", "pending_new"):
                continue
            if tags is None:
                tags = store.tags(self.user_id, self.account)
            oid = str(o.get("order_id"))
            is_buy = o.get("direction") == "buy"
            otype = (2 if is_buy else 3) if kind == "limit" else (4 if is_buy else 5)
            out.append({"order_id": oid, "ticket_id": oid, "instrument": o.get("instrument"),
                        "type": otype, "volume": to_float(o.get("volume"), 0.0),
                        "price": to_float(o.get("price"), 0.0),
                        "sl": to_float(o.get("stop_loss_price")) or None,
                        "tp": to_float(o.get("take_profit_price")) or None,
                        "comment": tags.get(oid), "state": o.get("state"),
                        "open_time": _ms(o.get("create_time"))})
        return out

    # ── history ────────────────────────────────────────────────────────────────
    def _reasons(self, frm, to, name=None) -> dict:
        """order_id -> why it filled ('sl', 'tp', 'so', ...). Best effort: history
        without reasons is still history."""
        try:
            items = self._e.client.orders_history(frm, to, instrument=name)
        except E.ExnessApiError:
            return {}
        out = {}
        for it in items:
            o = it.get("order") if isinstance(it.get("order"), dict) else it
            if o.get("order_id") is not None and o.get("reason"):
                out[str(o["order_id"])] = o["reason"]
        return out

    @_mapped
    def history(self, from_ms, to_ms, instrument=None) -> list:
        """Closed trades: the `close` deals, joined to their opening deal, their
        swap deals and the reason their order filled."""
        now = time.time()
        frm = _secs(from_ms, default=now - 30 * 86400)
        to = _secs(to_ms, default=now)
        name = self.resolve(instrument) if instrument else None
        e = self._e
        items = [it.get("deal") if isinstance(it.get("deal"), dict) else it
                 for it in e.client.deals_history(frm, to, instrument=name)]
        closes = [d for d in items if d.get("type") == "close"]
        if not closes:
            return []
        opens = {str(d.get("position_id")): d for d in items if d.get("type") == "open"}
        swaps = {}
        for d in items:
            if d.get("type") == "swap_fee" and d.get("position_id"):
                swaps[str(d["position_id"])] = swaps.get(str(d["position_id"]), 0.0) + \
                    to_float((d.get("profit") or {}).get("amount"), 0.0)
        reasons = self._reasons(frm, to, name)
        out = []
        for d in closes:
            pid = str(d.get("position_id"))
            od = opens.get(pid) or {}
            out.append({
                "instrument": d.get("instrument"),
                # The closing deal is the opposite side of the position it closed.
                "type": 1 if d.get("direction") == "buy" else 0,
                "volume": to_float(d.get("volume"), 0.0),
                "open_price": to_float(od.get("price")),
                "close_price": to_float(d.get("price")),
                "profit": to_float((d.get("profit") or {}).get("amount"), 0.0),
                "reason": _REASON_INT.get(reasons.get(str(d.get("order_id"))), 0),
                "sl": None, "tp": None,
                "swap": round(swaps.get(pid, 0.0), 2),
                "commission": to_float(d.get("commission"), 0.0),
                "open_time": _ms(od.get("create_time")),
                "close_time": _ms(d.get("create_time")),
                "position_id": pid, "deal_id": str(d.get("deal_id")),
            })
        return out

    @_mapped
    def closed_position(self, position_id, since_ms=None) -> dict | None:
        """What a closed position came to, from Exness's own deals: profit, close
        price, and whether the stop or the target did it. None while still open."""
        pid = str(position_id)
        e = self._e
        st = HUB.state(e)
        if any(str(p.get("position_id")) == pid for p in st.get("positions") or []):
            return None
        now = time.time()
        frm = _secs(since_ms, default=None) or now - 90 * 86400
        items = [it.get("deal") if isinstance(it.get("deal"), dict) else it
                 for it in e.client.deals_history(frm, now + 60)]
        closes = [d for d in items if d.get("type") == "close" and str(d.get("position_id")) == pid]
        if not closes:
            return None
        last = max(closes, key=lambda d: epoch(d.get("create_time")) or 0)
        t_last = epoch(last.get("create_time")) or now
        reason = self._reasons(t_last - 86400, min(now, t_last + 3600),
                               last.get("instrument")).get(str(last.get("order_id")))
        return {"close_price": to_float(last.get("price")),
                "profit": round(sum(to_float((d.get("profit") or {}).get("amount"), 0.0)
                                    for d in closes), 2),
                "closed_by": reason if reason in ("sl", "tp") else "other",
                "close_ms": _ms(last.get("create_time")),
                "lots": round(sum(to_float(d.get("volume"), 0.0) for d in closes), 8)}

    @_mapped
    def filled_position(self, order_id, since_ms=None) -> str | None:
        """The position a resting order became, or None (still resting, cancelled, or not yet
        in the history). Exness gives the position a number of its own, so an order that filled
        simply vanished: Autopilot recorded it as cancelled, placed it again, and held the trade
        twice. The opening deal names both numbers. The order's tag is carried to the position,
        so it is known as the app's own from then on."""
        oid = str(order_id)
        e = self._e
        st = HUB.state(e)
        if any(str(o.get("order_id")) == oid for o in st.get("orders") or []):
            return None
        now = time.time()
        frm = (_secs(since_ms, default=None) or now - 2 * 86400) - 120
        items = [it.get("deal") if isinstance(it.get("deal"), dict) else it
                 for it in e.client.deals_history(frm, now + 60)]
        opened = [d for d in items if d.get("type") == "open" and str(d.get("order_id")) == oid
                  and d.get("position_id") is not None]
        if not opened:
            return None
        pid = str(opened[0]["position_id"])
        tag = store.tags(self.user_id, self.account).get(oid)
        if tag:
            store.tag_set(self.user_id, self.account, pid, tag)
        return pid

    # ── candles ────────────────────────────────────────────────────────────────
    @_mapped
    def raw_candles(self, symbol, tf_minutes, count, side, end_ms=None) -> list:
        name = self.resolve(symbol)
        rows = self._e.client.candles_back(
            name, _tf_string(tf_minutes), int(count or 300), end=_secs(end_ms),
            price_type="ask" if str(side).lower() == "ask" else "bid")
        out = []
        for r in rows:
            if r.get("open") is None:
                continue
            out.append({"t": _ms(r.get("time")), "o": float(r["open"]), "h": float(r["high"]),
                        "l": float(r["low"]), "c": float(r["close"]),
                        "v": float(r.get("volume") or 0)})
        return out

    # ── writes ─────────────────────────────────────────────────────────────────
    def _guard_write(self):
        if self.meta.get("read_only"):
            raise core_brokers.AccountRefused(
                f"Account {self.account} is connected with a read-only API key, so it can "
                f"show prices and positions but cannot trade. Add a Trading (full access) "
                f"key for it on the Accounts page.")

    def _write(self, send):
        """Send one write and wait for Exness's final word on it."""
        e = self._e
        ev = HUB.events(e, wait=3.0)
        before = None
        if ev.authoritative:
            st = ev.state()
            before = ({str(p.get("position_id")) for p in st["positions"]},
                      {str(o.get("order_id")) for o in st["orders"]})
        t0 = time.perf_counter()
        ack = send(e.client)
        res = e.client.wait(ack, timeout=25, events=ev if ev.connected else None)
        return res, (time.perf_counter() - t0) * 1000, before

    def _find_new(self, res, kind, name, side, before):
        """The id (and fill price) a write produced: from its transaction event, or,
        when the event was missed, the one new row of that shape in a fresh snapshot."""
        payload = ((res or {}).get("event") or {}).get("payload") or {}
        if kind == "position":
            fill = next((to_float(d.get("price")) for d in payload.get("deals") or []
                         if d.get("type") == "open"), None)
            for p in payload.get("positions") or []:
                if p.get("instrument") == name and p.get("state") != "closed":
                    return str(p.get("position_id")), fill or to_float(p.get("open_price"))
        else:
            for o in payload.get("orders") or []:
                if o.get("order_type") in ("limit", "stop"):
                    return str(o.get("order_id")), to_float(o.get("price"))
        st = HUB.state(self._e, fresh=True)
        if kind == "position":
            seen = before[0] if before else set()
            rows = [p for p in st["positions"] if str(p.get("position_id")) not in seen
                    and p.get("instrument") == name and p.get("direction") == side]
            rows.sort(key=lambda p: epoch(p.get("create_time")) or 0)
            if rows and (before or len(rows) == 1):
                return str(rows[-1].get("position_id")), to_float(rows[-1].get("open_price"))
        else:
            seen = before[1] if before else set()
            rows = [o for o in st["orders"] if str(o.get("order_id")) not in seen
                    and o.get("instrument") == name and o.get("direction") == side
                    and o.get("order_type") in ("limit", "stop")]
            rows.sort(key=lambda o: epoch(o.get("create_time")) or 0)
            if rows and (before or len(rows) == 1):
                return str(rows[-1].get("order_id")), to_float(rows[-1].get("price"))
        return None, None

    def _instant_terms(self, ins, deal_side, price=None, deviation=None):
        """On instant execution (Exness Pro accounts) a deal fills only at the price
        the request names, within `deviation` points; a request without them is
        requoted, closes included. Market execution needs neither: (None, None).
        With no deviation from the caller, allow twice the spread, at least
        DEFAULT_SLIPPAGE_POINTS: what a terminal's own default would let through."""
        if (ins.get("exec_mode") or "") != "instant":
            return None, None
        name = ins["symbol"]
        q = self.quote(name)
        px = price or (q["ask"] if deal_side == "buy" else q["bid"])
        if deviation:
            dev = int(deviation)
        else:
            pt = self.point_size(name)
            spread = (float(q["ask"]) - float(q["bid"])) / pt if pt else 0
            dev = max(DEFAULT_SLIPPAGE_POINTS, int(round(spread * 2)))
        return fmt_price(px, int(ins["digits"])), dev

    @_mapped
    def _submit_order(self, otype, symbol, volume, price, sl, tp, deviation, tag="") -> dict:
        """A market position (0/1) or a pending limit/stop order (2-5).

        `tag` goes to Exness as the order comment (it shows in their terminal) and
        is remembered here against the new position or order, because Exness
        returns no comment on either."""
        self._guard_write()
        ins = self.instrument(symbol)
        name, digits = ins["symbol"], int(ins["digits"])
        vol = fmt_volume(volume, ins.get("volume_step"), ins.get("volume_min"),
                         ins.get("volume_max"))
        slv = fmt_price(sl, digits) if sl else None
        tpv = fmt_price(tp, digits) if tp else None
        note = str(tag or "")[:32] or None
        o = int(otype)
        side = "buy" if o % 2 == 0 else "sell"
        if o in (0, 1):
            px, dev = self._instant_terms(ins, side, price, deviation)
            res, ms, before = self._write(lambda c: c.open_position(
                name, side, vol, price=px, deviation=dev, stop_loss=slv, take_profit=tpv,
                comment=note))
            ref, fill = self._find_new(res, "position", name, side, before)
        else:
            if not price:
                raise ValueError("a pending order needs a price")
            kind = "limit" if o in (2, 3) else "stop"
            res, ms, before = self._write(lambda c: c.place_order(
                name, side, kind, vol, fmt_price(price, digits), stop_loss=slv,
                take_profit=tpv, comment=note))
            ref, fill = self._find_new(res, "order", name, side, before)
        if note and ref:
            store.tag_set(self.user_id, self.account, ref, note)
        return {"order": {"position_id": ref, "ticket_id": ref,
                          "price": fill or float(price or 0), "volume": float(vol),
                          "retcode": res.get("status"), "operation_id": res.get("operation_id"),
                          "tag": note or "", "latency_ms": round(ms, 1)}}

    def _open_position(self, position_id) -> dict:
        pid = str(position_id)
        for fresh in (False, True):
            st = HUB.state(self._e, fresh=fresh)
            pos = next((p for p in st["positions"] if str(p.get("position_id")) == pid), None)
            if pos is not None:
                return pos, st
        raise core_brokers.AccountRefused(f"Position {pid} is not open on account {self.account}.")

    @_mapped
    def _submit_close(self, position_id, volume, price) -> dict:
        self._guard_write()
        pos, _ = self._open_position(position_id)
        pid = str(position_id)
        full = to_float(pos.get("volume"), 0.0)
        ins = self.instrument(pos["instrument"])
        vol = None
        if volume and float(volume) < full - 1e-9:
            vol = fmt_volume(volume, ins.get("volume_step"), ins.get("volume_min"), full)
        # Closing a buy is a sell at the bid; closing a sell is a buy at the ask.
        deal = "sell" if str(pos.get("direction") or "").lower() == "buy" else "buy"
        px, dev = self._instant_terms(ins, deal, price)
        res, ms, _ = self._write(lambda c: c.close_position(pid, volume=vol, price=px,
                                                            deviation=dev))
        payload = (res.get("event") or {}).get("payload") or {}
        px = next((to_float(d.get("price")) for d in payload.get("deals") or []
                   if d.get("type") == "close"), None)
        return {"position": {"position_id": pid, "result_code": res.get("status"),
                             "price": px or float(price or 0),
                             "volume": float(vol) if vol else full,
                             "latency_ms": round(ms, 1)}}

    @_mapped
    def _submit_modify_position(self, position_id, sl, tp) -> dict:
        """SL/TP live on the position's `sltp` order: edit it, attach one, or cancel
        it when both levels are removed. 0 or None removes a level."""
        self._guard_write()
        pos, st = self._open_position(position_id)
        pid = str(position_id)
        digits = int(self.instrument(pos["instrument"])["digits"])
        slv = fmt_price(sl, digits) if sl else None
        tpv = fmt_price(tp, digits) if tp else None
        o = next((x for x in st["orders"] if x.get("order_type") == "sltp"
                  and str(x.get("position_id")) == pid), None)
        if o is not None:
            oid = str(o["order_id"])
            if slv is None and tpv is None:
                res, _, _ = self._write(lambda c: c.cancel_order(oid))
            else:
                res, _, _ = self._write(lambda c: c.modify_order(
                    oid, stop_loss=slv, take_profit=tpv))
        elif slv is None and tpv is None:
            return {"position_id": pid, "result_code": "unchanged", "sl": None, "tp": None}
        else:
            res, _, _ = self._write(lambda c: c.attach_sltp(pid, stop_loss=slv, take_profit=tpv))
        return {"position_id": pid, "result_code": res.get("status"),
                "sl": float(slv) if slv else None, "tp": float(tpv) if tpv else None}

    def _pending(self, ticket) -> dict:
        tk = str(ticket)
        for fresh in (False, True):
            st = HUB.state(self._e, fresh=fresh)
            o = next((x for x in st["orders"] if str(x.get("order_id")) == tk
                      and x.get("order_type") in ("limit", "stop")), None)
            if o is not None:
                return o
        raise core_brokers.AccountRefused(f"Order {tk} is not pending on account {self.account}.")

    @_mapped
    def _submit_modify_order(self, ticket, price, sl, tp) -> dict:
        self._guard_write()
        o = self._pending(ticket)
        digits = int(self.instrument(o["instrument"])["digits"])
        tk = str(ticket)
        res, _, _ = self._write(lambda c: c.modify_order(
            tk, price=fmt_price(price, digits) if price else UNSET,
            stop_loss=fmt_price(sl, digits) if sl else None,
            take_profit=fmt_price(tp, digits) if tp else None))
        return {"ticket_id": tk, "result_code": res.get("status")}

    @_mapped
    def _submit_cancel_order(self, ticket) -> dict:
        self._guard_write()
        tk = str(ticket)
        self._pending(tk)
        res, _, _ = self._write(lambda c: c.cancel_order(tk))
        return {"ticket_id": tk, "result_code": res.get("status")}

    # ── live streams: push, not poll ───────────────────────────────────────────
    def live_stream(self, on_snapshot, stop_event, refresh_s=1.0, debounce_ms=300):
        """The live panel. Positions, money and prices are all pushed into memory by
        the two account sockets, so each pass is a read, not a request.

        A row's figure is the price move only: Exness charges swap and commission to
        the balance when they happen, so adding them again here would count them
        twice against the equity Exness reports."""
        fails = 0
        while not stop_event.is_set():
            try:
                b = self.balance()
                rows = []
                for p in self.positions():
                    rows.append({"position_id": str(p["position_id"]), "symbol": p["instrument"],
                                 "side": "buy" if p["type"] == 0 else "sell",
                                 "volume": float(p["volume"] or 0),
                                 "profit": round(float(p["profit"] or 0), 2),
                                 "swap": round(float(p["swap"] or 0), 2),
                                 "commission": round(float(p["commission"] or 0), 2),
                                 "open_price": float(p["open_price"] or 0),
                                 "current_price": p.get("current_price"),
                                 "sl": p.get("sl"), "tp": p.get("tp")})
                bal = float(b.get("balance") or 0)
                floating = round(sum(r["profit"] for r in rows), 2)
                on_snapshot({"account": self.account, "balance": round(bal, 2),
                             "equity": round(float(b.get("equity") or bal + floating), 2),
                             "floating_profit": floating, "positions": rows,
                             "ts": int(time.time() * 1000)})
                fails = 0
                stop_event.wait(refresh_s)
            except Exception as e:
                fails += 1
                if fails >= 3:
                    try:
                        on_snapshot({"error": str(e)})
                    except Exception:
                        pass
                stop_event.wait(min(refresh_s * fails * 2, 30))

    def stream_ticks(self, symbols, on_tick, stop_event, poll_ms=None, **_kw):
        """Feed `on_tick` from the live ticks socket as ticks arrive."""
        names = [self.resolve(s) for s in (symbols or [])]
        if not names:
            return
        want = set(names)
        q = queue.Queue(maxsize=2000)

        def fn(t):
            if t.get("instrument") in want:
                try:
                    q.put_nowait(t)
                except queue.Full:
                    pass

        def emit(t):
            on_tick({"symbol": t["instrument"], "bid": t.get("bid"), "ask": t.get("ask"),
                     "ts": int(time.time() * 1000),
                     "time": _ms(t.get("time")) or int(time.time() * 1000)})

        tk = None
        try:
            while not stop_event.is_set():
                if tk is None or not tk.running:
                    if tk is not None:
                        tk.unlisten(fn)
                    try:
                        tk = HUB.ticks(self._e)
                    except Exception:
                        tk = None
                        stop_event.wait(2.0)
                        continue
                    tk.add(names)
                    tk.listen(fn)
                    for n in names:
                        t = tk.ticks.get(n)
                        if t:
                            emit(t)
                try:
                    t = q.get(timeout=1.0)
                except queue.Empty:
                    tk.touch()
                    continue
                tk.touch()
                emit(t)
        finally:
            if tk is not None:
                tk.unlisten(fn)
