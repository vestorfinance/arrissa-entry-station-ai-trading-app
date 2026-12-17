"""
MetaTraderTrader: the canonical adapter.

It subclasses `broker_base.TraderBase` and implements only the primitives, so
the SL/TP ⇄ points ⇄ money calculators, margin maths, position sizing, the
natural-language command parser and the bulk close / break-even / lock-profit
orchestration all come for free and behave identically to TradeLocker's.

Two things make this adapter different from the other two.

**It is a bridge, not a client.** Every primitive is one `self._run(...)` hop
onto the hub's event loop (see `mt_hub`), because `mt5web` is asyncio and holds
a live socket while `TraderBase` is synchronous. Nothing here opens a
connection; the hub does, lazily, and reconnects under us without telling us.

**Instruments are fetched in two tiers.** `instruments()` must return every
tradable symbol, and a full cmd-18 spec fetch for a broker with 1,000+ symbols
is not something to do on a page load. So the full list comes from the cheap
symbol table (cmd 34: name, id, digits) and `instrument()`, which is what
`point_size()`, `quote_currency()` and the volume maths actually call, fetches
and caches the real spec for the one symbol being traded.
"""
from __future__ import annotations

import re
import time

import brokers as core_brokers
from broker_base import TraderBase

import mt_store
from mt_hub import HUB
from mt5web import TradeRejected
from mt5web.client import FIRST_TICK_WAIT

# Minutes -> the MT5 timeframe string cmd 11 wants. Core speaks minutes
# everywhere (the risk engine passes tf_minutes), MT5 speaks M1/H4/D1.
_TF_BY_MIN = {
    1: "M1", 2: "M2", 3: "M3", 4: "M4", 5: "M5", 6: "M6", 10: "M10", 12: "M12",
    15: "M15", 20: "M20", 30: "M30", 60: "H1", 120: "H2", 180: "H3", 240: "H4",
    360: "H6", 480: "H8", 720: "H12", 1440: "D1", 10080: "W1", 43200: "MN1",
}

_FX = re.compile(r"^[A-Z]{6}$")
# Currencies, so a six-letter name is only a pair when both halves are money
# (SNXUSD is six letters and a coin).
_FIAT = set("""USD EUR GBP JPY CHF AUD NZD CAD SEK NOK DKK PLN TRY ZAR MXN SGD HKD ILS CNH
CNY CZK HUF RON BGN HRK ISK RUB RUR UAH INR IDR KRW MYR PHP THB TWD VND PKR BDT LKR NPR AED
SAR QAR KWD BHD OMR JOD IQD LBP SYP EGP MAD DZD TND NGN GHS KES UGX MZN AOA XOF BWP ARS BRL
CLP COP BOB GTQ HNL AMD AZN GEL KZT KGS TJS TMT UZS BND VUV""".split())
# Index names that do not follow the region-plus-number pattern.
_INDICES = {"USTEC", "NAS100", "US100", "US30", "US500", "SPX", "NDX", "DXY", "STOXX50",
            "JP225", "UK100", "DE30", "DE40", "GER30", "GER40", "FR40", "AUS200", "HK50",
            "IN50", "CHINA50", "VIX"}

# The latest epoch second MT5 can carry. Every timestamp in this protocol is a
# signed 32-bit int (cmd 5 and cmd 11 both pack with '<i'), so anything larger
# does not fail at the broker, it raises `struct.error` on the way out.
_MAX_EPOCH_S = 2 ** 31 - 1


def _epoch_s(ms, default=None):
    """Epoch MILLISECONDS from core → epoch SECONDS for the wire, or `default`.

    Core's market layer uses a sentinel for "up to now": `_parse_end` returns
    9007199254740991, JavaScript's max safe integer, rather than a real time.
    Divided by 1000 that is still ~9e12, which overflows the int32 the protocol
    packs timestamps into: so the chart failed with a `struct.error` from deep
    inside the serializer, with nothing naming the sentinel.

    Anything that is not a plausible timestamp therefore means "now".
    """
    try:
        s = int(ms) // 1000
    except (TypeError, ValueError):
        return default
    return default if s <= 0 or s > _MAX_EPOCH_S else s


def _tf_string(tf_minutes) -> str:
    """Nearest supported timeframe at or below the one asked for.

    An unsupported timeframe must not be an error here: the risk engine and the
    chart both compute a minute count, and refusing M7 would fail an analysis
    for a reason the user cannot act on. Rounding DOWN keeps more bars than
    asked rather than fewer.
    """
    try:
        m = int(tf_minutes)
    except (TypeError, ValueError):
        return "M15"
    if m in _TF_BY_MIN:
        return _TF_BY_MIN[m]
    lower = [k for k in sorted(_TF_BY_MIN) if k <= m]
    return _TF_BY_MIN[lower[-1]] if lower else "M1"


def _categorize(symbol: str, path: str, description: str = "") -> str:
    """The canonical instrument category, from whatever the broker tells us.

    MT5's `path` ("Forex\\Majors", "Crypto\\BTC") is the best signal and is used
    first; the symbol's own shape settles it when there is no path.
    """
    p = (path or "").lower()
    for needle, cat in (("forex", "forex"), ("crypto", "crypto"), ("metal", "metals"),
                        ("energ", "energies"), ("oil", "energies"), ("indic", "indices"),
                        ("index", "indices"), ("stock", "stocks"), ("share", "stocks"),
                        ("equit", "stocks"), ("bond", "bonds"), ("etf", "etfs")):
        if needle in p:
            return cat
    # The symbol's own shape. Brokers decorate names (Exness: EURUSDm, XM:
    # EURUSD#, contract variants: US30_x10m), so read the CORE: the leading run
    # of capitals and digits. Reading the whole name filed every Exness pair,
    # index and share under "other", because EURUSDM is not six letters.
    m = re.match(r"[A-Z0-9]+", symbol or "")
    s = m.group(0) if m else (symbol or "").upper()
    if s.startswith(("XAU", "XAG", "XPT", "XPD", "XAL", "XCU", "XNI", "XPB", "XZN")):
        return "metals"
    if s.startswith(("XNG", "XBR", "XTI", "USOIL", "UKOIL", "WTI", "BRENT", "NGAS")):
        return "energies"
    if s in _INDICES or s.rstrip("0123456789") in ("US", "DE", "GER", "UK", "JP", "FR", "AUS",
                                                    "HK", "IN", "STOXX", "ES", "IT", "CHINA"):
        return "indices"
    if s.startswith(("BTC", "ETH", "XRP", "LTC", "SOL", "DOGE", "ADA", "MBT")):
        return "crypto"
    if _FX.match(s) and s[:3] in _FIAT and s[3:] in _FIAT:
        return "forex"
    # A coin quoted in a currency: SNXUSD, 1INCHUSD, AAVEUSD.
    for q in ("USDT", "USD"):
        if s.endswith(q) and len(s) > len(q) and s[:-len(q)] not in _FIAT:
            return "crypto"
    if s.isalpha() and len(s) <= 5:
        return "stocks"                   # AAPL, TSLA, C, BA: a share's ticker
    return "other"


class MetaTraderTrader(TraderBase):
    """One MT5 account, behind the canonical interface."""

    def __init__(self, account, user_id=None):
        self.account = str(account)
        self.user_id = user_id
        self._broker_code = None
        self._meta = None
        self._symbols = None          # {name: {id, digits}} from cmd 34
        self._symbols_at = 0.0
        self._specs = {}              # name -> canonical instrument dict
        self._instr_list = None

    # ── the bridge ─────────────────────────────────────────────────────────────
    def _run(self, fn, **kw):
        return HUB.run(self.user_id, self.account, fn, **kw)

    # ── identity ───────────────────────────────────────────────────────────────
    @property
    def meta(self) -> dict:
        """Deposit currency and friends. Read once per adapter, from the row we
        already have, so the common case costs no round trip."""
        if self._meta is None:
            import db
            with db.connect() as conn:
                row = conn.execute(
                    "SELECT broker_code, server, name, currency, leverage, is_real, "
                    "       read_only FROM mt_accounts WHERE user_id = %s AND account = %s",
                    (self.user_id, self.account)).fetchone()
            if row is None:
                raise core_brokers.NoAccount(
                    f"Account {self.account} is not connected on the MetaTrader Gateway.")
            self._broker_code = row["broker_code"]
            self._meta = {
                "account": self.account, "broker": row["broker_code"],
                "server": row["server"], "name": row["name"],
                "currency": (row["currency"] or "USD").upper(),
                "leverage": row["leverage"], "is_real": row["is_real"],
                "read_only": row["read_only"], "platform": "mt5",
            }
        return self._meta

    @property
    def broker(self):
        return mt_store.get(self.meta["broker"])

    # ── instruments ────────────────────────────────────────────────────────────
    def _symbol_table(self) -> dict:
        """{name: {id, digits}}: the session's own copy (cmd 34, read once per
        login), so this never sends anything after the first call. Forcing a
        re-read here downloaded the whole symbol list every five minutes, on
        whatever call came next, an order included."""
        if self._symbols is None or time.monotonic() - self._symbols_at > 300:
            self._symbols = self._run(lambda c: c.get_symbol_meta())
            self._symbols_at = time.monotonic()
        return self._symbols or {}

    def instruments(self) -> list:
        """Every tradable symbol, cheaply.

        Spec-only fields (contract size, volume limits, profit currency) are
        filled in for symbols whose spec has already been fetched and left None
        otherwise: `instrument()` is the accessor that guarantees them, and it
        is the one every calculator goes through.
        """
        if self._instr_list is not None:
            return self._instr_list
        out = []
        for name, m in self._symbol_table().items():
            cached = self._specs.get(name)
            if cached:
                out.append(cached)
                continue
            out.append({
                "symbol": name, "international": name,
                "category": _categorize(name, ""), "digits": int(m.get("digits") or 5),
                "tick_size": 10 ** -int(m.get("digits") or 5),
                "contract_size": None, "volume_min": None, "volume_max": None,
                "volume_step": None, "currency": None, "currency_profit": None,
                "symbol_id": m.get("id"),
            })
        self._instr_list = out
        return out

    def instrument(self, symbol: str) -> dict:
        """One symbol, with its REAL spec, fetched once per session, then free.

        Overrides the base, which scans `instruments()`. That scan would hand
        back the cheap row whose contract size is None, and every lot-size and
        SL-in-money calculation downstream would quietly be wrong.
        """
        name = self.resolve(symbol)
        hit = self._specs.get(name)
        if hit is not None:
            return hit
        specs = self._run(lambda c: c.get_specs([name], want_price=False,
                                                tick_timeout=0.0))
        s = (specs or {}).get(name)
        if not s:
            raise ValueError(f"instrument {symbol} not tradable on this account")
        d = int(s.get("digits") or 5)
        ins = {
            "symbol": name,
            "international": s.get("description") or name,
            "category": _categorize(name, s.get("path") or "", s.get("description") or ""),
            "digits": d,
            # MT5 reports no tick size on cmd 18; for every instrument it serves
            # the point IS 10**-digits, which is what `point_size()` wants.
            "tick_size": 10 ** -d,
            "contract_size": s.get("contract_size"),
            "volume_min": s.get("volume_min"), "volume_max": s.get("volume_max"),
            "volume_step": s.get("volume_step"),
            "currency": s.get("currency_profit") or s.get("currency_base"),
            "currency_profit": s.get("currency_profit"),
            "currency_base": s.get("currency_base"),
            "currency_margin": s.get("currency_margin"),
            "swap_long": s.get("swap_long"), "swap_short": s.get("swap_short"),
            "symbol_id": s.get("id"),
            "filling_modes": s.get("filling_modes"),
        }
        self._specs[name] = ins
        self._instr_list = None            # the cheap list is now stale
        return ins

    def resolve(self, symbol: str) -> str:
        """The broker's own name for a symbol the caller typed.

        Brokers rename the same instrument freely, XAUUSD/GOLD, US30/DJ30, and
        XM suffixes every symbol with '#'. Being forgiving here is what stops a
        perfectly good agent instruction failing on a name the broker spells
        differently.
        """
        want = str(symbol or "").strip().upper()
        if not want:
            raise ValueError("no symbol given")
        table = self._symbol_table()
        if want in table:
            return want
        resolved = self._run(lambda c: c.resolve_symbol(want))
        if resolved:
            return resolved
        raise ValueError(f"instrument {symbol} not tradable on this account")

    # ── prices ─────────────────────────────────────────────────────────────────
    def price(self, symbol: str, side: str = "bid") -> float:
        name = self.resolve(symbol)
        want_ask = str(side).lower() == "ask"
        # A followed symbol answers from the live tick at once. A new one waits
        # only briefly for its first tick (that comes with the market's next move)
        # and otherwise takes the last bar, below, instead of holding a caller,
        # an order included, for up to two seconds.
        prices = self._run(lambda c: c.live_prices([name], wait=FIRST_TICK_WAIT))
        pair = (prices or {}).get(name)
        if pair:
            bid, ask = pair
            return float(ask if want_ask else bid)
        # No tick: the market is closed (a weekend, a holiday) or the symbol is
        # quiet. The price is still the last one it traded at, which is what a
        # terminal shows: the last one-minute bar's close (MT5 bars are the bid),
        # plus the spread that bar recorded for the ask.
        #
        # This used to raise SessionExpired, so every weekend price, quote and
        # calculator answered "your session has expired, reconnect", which no
        # reconnect could fix.
        bars = self._run(lambda c: c.get_bars(name, _tf_string(1), count=1), timeout=30)
        if bars:
            b = bars[-1]
            bid = float(b["close"])
            if not want_ask:
                return bid
            digits = int((self._symbol_table().get(name) or {}).get("digits") or 5)
            return round(bid + int(b.get("spread") or 0) * 10 ** -digits, digits)
        raise ValueError(f"No price for {name}: no live tick and no recent bars. "
                         "The market may be closed.")

    # ── account ────────────────────────────────────────────────────────────────
    def balance(self) -> dict:
        """Balance, equity, used margin and free margin.

        Answered from memory: the client keeps the account current from the
        server's pushes and background re-reads (see MT5WebClient.get_account),
        and `get_snapshot()` recomputes floating P/L from the live tick and
        returns balance, credit, equity, floating, swap and commission.

        **Used margin it does not return**, because cmd 3 does not carry it, and
        the snapshot's own `margin_free` is just equity. Reporting that as free
        margin would be actively harmful: `check_margin()` compares it against
        `margin_required()` to decide whether an order is affordable, so every
        affordability check would pass while the account was already fully
        committed. So it is computed here, over the open positions, with the
        **same formula the base class uses for `required`** consistency
        between the two sides of that comparison matters more than matching the
        broker's own rounding.
        """
        snap = self._run(lambda c: c.get_snapshot())
        bal = float(snap.get("balance") or 0.0)
        eq = float(snap.get("equity") if snap.get("equity") is not None else bal)
        used = self._used_margin(snap.get("positions_detail") or [])
        return {"balance": bal, "equity": eq, "margin": round(used, 2),
                "free_margin": round(eq - used, 2),
                "credit": float(snap.get("credit") or 0.0),
                "floating": float(snap.get("floating") or 0.0),
                "currency": snap.get("currency") or self.meta.get("currency")}

    def _used_margin(self, positions_detail: list) -> float:
        """Margin committed by the open positions.

        A position whose contract size we cannot read contributes nothing rather
        than a guess: an invented number here would silently move every
        affordability decision. `last_error`-style noise is not worth it either:
        the shortfall message will simply be optimistic for that one symbol.
        """
        lev = max(self.leverage(), 1)
        total = 0.0
        for p in positions_detail:
            try:
                sym = p.get("symbol") or p.get("instrument")
                cs = float(self.instrument(sym).get("contract_size") or 0)
                if cs <= 0:
                    continue
                lots = float(p.get("lots") or (float(p.get("volume") or 0) / 1e8))
                px = float(p.get("price_open") or p.get("open_price") or 0)
                if lots <= 0 or px <= 0:
                    continue
                total += lots * cs * px / lev
            except Exception:
                continue
        return total

    def account_info(self) -> dict:
        snap = self._run(lambda c: c.get_snapshot())
        return {"account": self.account,
                "currency": snap.get("currency") or self.meta.get("currency"),
                "name": snap.get("name") or self.meta.get("name"),
                "broker": self.meta.get("broker"),
                "server": self.meta.get("server"),
                "is_real": self.meta.get("is_real"),
                "read_only": self.meta.get("read_only"),
                "settings": {"leverage": int(snap.get("leverage")
                                             or self.meta.get("leverage") or 0)},
                "state": snap}

    # ── positions and orders ───────────────────────────────────────────────────
    def positions(self) -> list:
        # Marked to market, for the same reason the account total is: MT5 pushes
        # ticks and never P/L, so the profit on a position record is the
        # server's last word on it. Reporting that raw put two green rows under
        # a red total in the live panel, and fed a stale floating figure into
        # Autopilot's loss cap, which is the part that actually mattered.
        rows = self._run(lambda c: c.live_positions())
        HUB.note_stake(self.user_id, self.account, "positions", len(rows))   # reconnect pacing
        return [{
            "position_id": p.position_id,
            "instrument": p.symbol,
            "type": int(p.side),
            "volume": p.volume / 1e8,
            "open_price": float(p.price_open),
            "current_price": float(p.price_close),
            "sl": float(p.sl) or None,
            "tp": float(p.tp) or None,
            "profit": float(p.profit),
            "swap": float(p.storage),
            "commission": float(p.commission),
            "comment": p.comment,
            "open_time": int(p.time_create) * 1000 if p.time_create else None,
        } for p in rows]

    def orders(self) -> list:
        """Pending orders, from the same cmd-4 snapshot positions come from.

        `order_id` and `ticket_id` are both set to the ticket on purpose: the
        canonical contract names either, and a caller should not have to find
        out which this broker chose.
        """
        rows = self._run(lambda c: c.get_orders())
        HUB.note_stake(self.user_id, self.account, "orders", len(rows))      # reconnect pacing
        return [{
            "order_id": o.ticket, "ticket_id": o.ticket,
            "instrument": o.symbol,
            "type": int(o.order_type),
            "volume": o.volume / 1e8,
            "price": float(o.price),
            "sl": float(o.sl) or None,
            "tp": float(o.tp) or None,
            "comment": o.comment,
        } for o in rows]

    def history(self, from_ms, to_ms, instrument=None) -> list:
        """Closed trades in a window.

        MT5 reports DEALS, not trades: an open and a close are two deals sharing
        a position id. Only the closing deals are canonical history, which is
        what `entry == OUT` selects; the realised money is on that deal.
        """
        now_s = int(time.time())
        frm = _epoch_s(from_ms, default=0)
        to = _epoch_s(to_ms, default=now_s)   # the same 'now' sentinel reaches here
        deals = self._run(lambda c: c.get_deals(frm, to), timeout=45)
        want = str(instrument).upper() if instrument else None
        out = []
        for d in deals or []:
            if not getattr(d, "is_out", False):
                continue
            if d.action == 2:                      # a balance operation, not a trade
                continue
            if want and str(d.symbol).upper() != want:
                continue
            out.append({
                "instrument": d.symbol,
                # The CLOSING deal is the opposite side of the position it
                # closed, so the position's own direction is the inverse.
                "type": 1 if d.action == 0 else 0,
                "volume": d.volume / 1e8,
                "open_price": None,
                "close_price": float(d.price),
                "profit": float(d.profit),
                "reason": int(d.reason or 0),
                "sl": float(d.sl) or None,
                "tp": float(d.tp) or None,
                "swap": float(d.storage),
                "commission": float(d.commission),
                "open_time": None,
                "close_time": int(d.time_ms),
                "position_id": d.position_id,
                "deal_id": d.deal,
            })
        return out

    # ── candles ────────────────────────────────────────────────────────────────
    def raw_candles(self, symbol, tf_minutes, count, side, end_ms=None) -> list:
        """OHLCV, oldest first, in the canonical shape.

        `side` is part of the canonical signature because some brokers serve
        separate bid and ask series. MT5 serves one (bid-based) series per
        symbol, so the argument is accepted and ignored rather than faked.
        """
        name = self.resolve(symbol)
        tf = _tf_string(tf_minutes)
        n = int(count or 300)
        to_ts = _epoch_s(end_ms)          # None ⇒ 'now'; see _epoch_s on the sentinel
        bars = self._run(
            lambda c: c.get_bars(name, tf, count=n, to_ts=to_ts), timeout=45)
        return [{
            "t": int(b["time"]) * 1000,          # canonical time is MILLISECONDS
            "o": float(b["open"]), "h": float(b["high"]),
            "l": float(b["low"]), "c": float(b["close"]),
            "v": float(b.get("tick_volume") or 0),
        } for b in bars or []]

    # ── writes ─────────────────────────────────────────────────────────────────
    def _guard_write(self):
        if self.meta.get("read_only"):
            raise core_brokers.AccountRefused(
                f"Account {self.account} is connected with an investor (read-only) "
                f"password, so it can show prices and positions but cannot trade. "
                f"Reconnect it with the master password to trade.")

    def _submit_order(self, otype, symbol, volume, price, sl, tp, deviation,
                      tag="", expires_at=0) -> dict:
        """`tag` is stamped into the order's COMMENT, which is how this broker
        answers "who placed this".

        The MT5 web protocol has no `magic` field: magic is an EA-side concept
        and the terminal never sends one. What it does have is a 32-character
        comment on the trade request, and that comment round-trips onto the
        position, onto a resting order AND onto the closing deal in history. So
        it is a complete attribution channel across a trade's whole life, which
        is better than magic would have been: a magic number survives on the
        position but says nothing in the deal log.

        32 characters is the hard limit (T_WSTRING 64 bytes) and the server
        truncates silently past it, so it is truncated here where it can be seen.
        """
        self._guard_write()
        ins = self.instrument(symbol)
        name, digits = ins["symbol"], int(ins["digits"])
        lots = float(volume)
        o = int(otype)
        note = str(tag or "")[:32]
        if o in (0, 1):
            res = self._run(
                lambda c: c.open_market(name, o, lots, digits,
                                        filling_modes=ins.get("filling_modes"),
                                        deviation=int(deviation or 0),
                                        sl=float(sl or 0), tp=float(tp or 0),
                                        comment=note),
                timeout=60)
        else:
            if not price:
                raise ValueError("a pending order needs a price")
            res = self._run(
                lambda c: c.place_pending(name, o, lots, digits, price=float(price),
                                          sl=float(sl or 0), tp=float(tp or 0),
                                          comment=note, expires_at=int(expires_at or 0)),
                timeout=60)
        # For a market open, result.order IS the new position id; for a pending
        # one it is the resting order's ticket. Both are reported under both
        # canonical keys so callers never branch.
        return {"order": {"position_id": res.order, "ticket_id": res.order,
                          "price": float(res.price or price or 0),
                          "volume": res.volume / 1e8 if res.volume else lots,
                          "retcode": res.retcode, "deal": res.deal,
                          "bid": res.bid, "ask": res.ask,
                          "tag": note,
                          "latency_ms": round(res.elapsed_ms, 1)}}

    # ── optional capabilities ───────────────────────────────────────────────────
    # Declared on the adapter rather than assumed by core: a caller asks with
    # getattr and does without when a broker cannot answer.

    def closed_position(self, position_id, since_ms=None) -> dict | None:
        """What a closed position actually came to, from the broker's own deal
        history: realised profit in account currency, the close price, and
        WHETHER IT WAS THE STOP OR THE TARGET that did it.

        Settling a ledger by subtracting balances is guesswork on an account
        that also has manual trades. This is the broker's answer, per position.
        `closed_by` being 'sl' or 'tp' is also what makes an honest post-mortem
        possible: "my stops are too tight" is only knowable from this field.
        None means the position is still open.
        """
        pid = int(position_id)
        now_s = int(time.time())
        # Deal times are the broker's SERVER clock, not UTC. Exness keeps its servers on
        # UTC; most other brokers run theirs at GMT+2 or +3, a few behind UTC. Asked for
        # exactly "opened until now", a trade that closed a moment ago on a GMT+2 server
        # sat two hours past the end of the window, and the goal stopped asking before it
        # came into view: the trade showed as closed with no result. The position id makes
        # the match exact, so a day either side costs nothing and covers every server clock.
        pad = 86400
        from_s = (int((since_ms or 0) / 1000) or (now_s - 90 * 86400)) - pad
        return self._run(lambda c: c.position_result(pid, from_s, now_s + pad), timeout=45)

    def quote_age(self, symbol) -> float | None:
        """Seconds since the last tick for this symbol, or None if unknown.

        An unattended system must be able to tell a quiet market from a dead
        feed. Both look identical from a price alone, and trading on a stale
        quote is how an automated strategy sells a gap it cannot see."""
        name = self.instrument(symbol)["symbol"]

        async def _age(c):
            # A stale tick gets one resubscribe and a moment to arrive before it is
            # reported, so a stream that stopped is restarted rather than refused on.
            return await c.fresh_tick_age(name)
        return self._run(_age, timeout=15)

    def _submit_close(self, position_id, volume, price) -> dict:
        """Close (or part-close) a position.

        MT5 cannot close by ticket alone: the request is an opposing DEAL and
        needs the symbol, the side being closed, the volume and a price. All of
        that is on the live position, so it is read first, and a position that
        is already gone is reported as such rather than as a failed trade.
        """
        self._guard_write()
        pid = int(position_id)
        pos = next((p for p in self._run(lambda c: c.get_positions())
                    if int(p.position_id) == pid), None)
        if pos is None:
            raise core_brokers.AccountRefused(
                f"Position {pid} is not open on account {self.account}.")
        lots = float(volume) if volume else pos.volume / 1e8
        digits = int(pos.digits or self.instrument(pos.symbol)["digits"])
        # Closing a BUY sells at the bid; closing a SELL buys at the ask.
        px = float(price) if price else float(pos.price_close)
        res = self._run(
            lambda c: c.close_position(pos.symbol, pid, int(pos.side), lots,
                                       digits, px), timeout=60)
        return {"position": {"position_id": pid, "result_code": res.retcode,
                             "price": float(res.price or px),
                             "volume": res.volume / 1e8 if res.volume else lots,
                             "latency_ms": round(res.elapsed_ms, 1)}}

    def _submit_modify_position(self, position_id, sl, tp) -> dict:
        self._guard_write()
        pid = int(position_id)
        res = self._run(
            lambda c: c.modify_sltp(pid,
                                    sl=float(sl) if sl else None,
                                    tp=float(tp) if tp else None), timeout=60)
        return {"position_id": pid, "result_code": res.retcode,
                "sl": float(sl) if sl else None, "tp": float(tp) if tp else None}

    def _submit_modify_order(self, ticket, price, sl, tp) -> dict:
        """Change a pending order.

        MT5 echoes the whole order back on a modify, type, volume and price,
        so the current order is read first. Sending a modify without them
        replaces the order with a malformed one.
        """
        self._guard_write()
        tk = int(ticket)
        o = self._find_order(tk)
        ins = self.instrument(o["instrument"])
        res = self._run(
            lambda c: c.modify_order(ins["symbol"], tk, int(ins["digits"]),
                                     order_type=int(o["type"]),
                                     lots=float(o["volume"]),
                                     price=float(price or o["price"]),
                                     sl=float(sl or 0), tp=float(tp or 0)),
            timeout=60)
        return {"ticket_id": tk, "result_code": res.retcode}

    def _submit_cancel_order(self, ticket) -> dict:
        self._guard_write()
        tk = int(ticket)
        o = self._find_order(tk)
        ins = self.instrument(o["instrument"])
        res = self._run(
            lambda c: c.remove_order(ins["symbol"], tk, int(ins["digits"]),
                                     order_type=int(o["type"]),
                                     lots=float(o["volume"]),
                                     price=float(o["price"])), timeout=60)
        return {"ticket_id": tk, "result_code": res.retcode}

    def _find_order(self, ticket: int) -> dict:
        o = next((x for x in self.orders() if int(x["ticket_id"]) == int(ticket)), None)
        if o is None:
            raise core_brokers.AccountRefused(
                f"Order {ticket} is not pending on account {self.account}.")
        return o

    # ── live stream: push, not poll ────────────────────────────────────────────
    def live_stream(self, on_snapshot, stop_event, refresh_s=1.5, debounce_ms=300):
        """The live panel, every 1.5 seconds, the cadence of the EA-fed dashboard on the Vue
        platform. MT5's web session never sends profit after login: each pass prices every
        position at the live tick (see MT5WebClient.mark_to_market)."""
        return super().live_stream(on_snapshot, stop_event, refresh_s=refresh_s,
                                   debounce_ms=debounce_ms)

    def stream_ticks(self, symbols, on_tick, stop_event, interval=0.5):
        """Feed `on_tick` from the live cmd-8 push.

        The base class polls, because an HTTP broker leaves no choice. MT5
        *pushes* ticks into the session the moment they happen, so this reads the
        client's live cache instead and only wakes often enough to notice a
        change: the same WebSocket endpoint core already serves, with real
        latency behind it.
        """
        names = [self.resolve(s) for s in (symbols or [])]
        if not names:
            return
        last = {}
        while not stop_event.is_set():
            try:
                prices = self._run(lambda c: c.live_prices(names, wait=0.0))
                for name, (bid, ask) in (prices or {}).items():
                    if last.get(name) == (bid, ask):
                        continue
                    last[name] = (bid, ask)
                    on_tick({"symbol": name, "bid": bid, "ask": ask,
                             "time": int(time.time() * 1000)})
            except core_brokers.SessionExpired:
                stop_event.wait(2.0)          # the hub is reconnecting; let it
                continue
            except Exception:
                stop_event.wait(1.0)
                continue
            stop_event.wait(interval)


#  The rejections a user can actually do something about. MT5 returns a bare
#  integer and `mt5web` deliberately does not editorialise, so the translation
#  belongs here, at the edge that talks to a person.
RETCODE_TEXT = {
    10004: "The price moved before the order reached the server (requote). Try again.",
    10006: "The broker rejected the order.",
    10013: "The order was malformed, an invalid price, volume or symbol.",
    10014: "That lot size is not allowed on this symbol (check its min, max and step).",
    10015: "The order price is not valid for this symbol.",
    10016: "The stop-loss or take-profit is too close to the price, or on the wrong side of it.",
    10017: "Trading is disabled on this account.",
    10018: "The market for this symbol is closed.",
    10019: "Not enough free margin to open this position.",
    10020: "Prices have not changed since the order was priced.",
    10021: "There is no quote for this symbol right now.",
    10027: "This login cannot trade, AutoTrading is disabled, or it is an "
           "investor (read-only) password. Reconnect with the master password.",
    10030: "The broker does not support the order's filling mode.",
    10031: "No connection to the trade server.",
    10034: "The order would exceed this account's position or volume limit.",
}


def explain_rejection(exc) -> str | None:
    """Turn a TradeRejected into something worth reading, where we can.

    The one that matters most is 10027: an investor password logs in and reads
    perfectly, then refuses the first order. Reported as a bare number, the user
    is told their trade was invalid and goes to look at the trade.
    """
    if not isinstance(exc, TradeRejected):
        return None
    code = getattr(getattr(exc, "result", None), "retcode", None)
    text = RETCODE_TEXT.get(int(code)) if str(code).isdigit() else None
    if text:
        return text
    return f"The broker rejected the order (retcode {code})." if code else None
