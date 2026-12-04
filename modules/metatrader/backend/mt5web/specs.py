"""Instrument specifications for full-margin lot sizing.

Reverse-engineered from the broker's own protocol (verified against the Exness
margin-calculator HAR and live XM/Exness sessions):

  * cmd 34 (symbol database) record = 526 bytes, per symbol:
        name   @0    UTF-16LE (up to 64 bytes)
        digits @192  int32
        id     @196  uint32   <- the id used to request specs / subscribe ticks
  * cmd 18 (symbol specifications) request = [uint32 count][uint32 id ...];
    response = [uint32 count][ record*count ], record = 3068 bytes:
        description   @96    UTF-16LE ("Euro vs US Dollar")
        category      @992   UTF-16LE ("Majors"/"Metals"/"Crypto")
        currency_base @1276  UTF-16LE ("EUR")
        currency_prof @1308  UTF-16LE ("USD")   (profit / quote ccy)
        currency_marg @1340  UTF-16LE
        digits        @1392  int32    (== cmd-34 digits; NOT the fill mask)
        contract_size @1456  float64   (EURUSD 100000, XAUUSD 100)
        path          @1536  UTF-16LE ("Pro\\Forex\\EURUSD")
        volume_min    @1872  uint64  (lots * 1e8)   -> 0.01
        volume_max    @1880  uint64  (lots * 1e8)   -> e.g. 200
        volume_step   @1888  uint64  (lots * 1e8)   -> 0.01
        swap_long     @2080  float64
        swap_short    @2088  float64
        filling_mask  @2096  int32    (SYMBOL_FILLING_MODE: FOK=1,IOC=2,BOC=4)
        sessions      @2164  two 7-day tables (quote,trade), 64-byte stride/day,
                             (open,close) int16 minute pairs, zero-close ends day
  * cmd 7  (subscribe) request = [uint32 count][uint32 id ...]; the server then
    pushes cmd 8 ticks.
  * cmd 8  (tick) = 50 bytes:
        id  @0  uint32
        bid @12 float64  (raw integer price, divide by 10**digits)
        ask @20 float64  (raw integer price, divide by 10**digits)
"""

from __future__ import annotations

import struct
import zlib

# --- cmd 34: symbol meta ---------------------------------------------------
RECORD34 = 526
NAME_MAX = 64
DIGITS_OFFSET = 192
ID_OFFSET = 196

# --- cmd 18: specifications ------------------------------------------------
# Offsets reverse-engineered from the 3068-byte record (see research/dump_spec*).
REC18 = 3068
DESC_OFFSET = 96        # description, UTF-16LE ("Euro vs US Dollar")
CATEGORY_OFFSET = 992   # sector/category, UTF-16LE ("Majors"/"Metals"/"Crypto")
CURR_BASE_OFFSET = 1276     # base currency, UTF-16LE ("EUR")
CURR_PROFIT_OFFSET = 1308   # profit/quote currency ("USD")
CURR_MARGIN_OFFSET = 1340   # margin currency
DIGITS18_OFFSET = 1392  # price digits (matches cmd-34 digits) — NOT the fill mask
FILLING_OFFSET = 2096   # SYMBOL_FILLING_MODE bitmask: 1=FOK, 2=IOC, 4=BOC
EXEMODE_OFFSET = 1812   # SYMBOL_TRADE_EXEMODE: 0=request, 1=instant, 2=market, 3=exchange
EXEC_REQUEST, EXEC_INSTANT, EXEC_MARKET, EXEC_EXCHANGE = 0, 1, 2, 3
CONTRACT_OFFSET = 1456
PATH_OFFSET = 1536      # symbol tree path, UTF-16LE ("Pro\\Forex\\EURUSD")
VMIN_OFFSET = 1872
VMAX_OFFSET = 1880
VSTEP_OFFSET = 1888
SWAP_LONG_OFFSET = 2080     # swap long (float64, broker points)
SWAP_SHORT_OFFSET = 2088    # swap short (float64, broker points)
VOL_SCALE = 1e8

# trading sessions: two 7-day tables (quote then trade), 64-byte stride per day,
# each day a run of (open, close) int16 minute-of-day pairs, terminated by a
# zero close. Weekday index 0=Sunday .. 6=Saturday.
SESSION_BASE = 2164
SESSION_STRIDE = 64
SESSION_DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday",
                "Thursday", "Friday", "Saturday"]

# ORDER_FILLING_* enum values (what a trade request carries)
FILL_FOK = 0
FILL_IOC = 1
FILL_RETURN = 2
FILL_BOC = 3        # limit/stop-limit only — never used for market orders

# SYMBOL_FILLING_MODE bitmask flags (what the symbol advertises, from @2096):
# FOK=1, IOC=2, BOC=4. Return is a Market/Exchange default; BOC is passive
# (limit/stop-limit only) so it never enters the market-order candidate list.
MASK_FOK = 1
MASK_IOC = 2
MASK_BOC = 4


def filling_modes(mask: int) -> list[int]:
    """Ordered ORDER_FILLING candidates to try for a MARKET order, most-preferred
    first, derived from the symbol's SYMBOL_FILLING_MODE bitmask.

    FOK goes first whenever the symbol advertises it: probing every instrument
    class on Exness (demo + specs on real), RocketX, IC Markets and XM showed FOK
    is always advertised and always fills, while IOC is advertised on FX/metals
    yet rejected (10030) by Exness. Then IOC if advertised, then the remaining
    market-valid modes so a wrong first guess still resolves. BOC is never
    included — it is only valid for limit/stop-limit orders.
    """
    order: list[int] = []
    if mask & MASK_FOK:
        order.append(FILL_FOK)
    if mask & MASK_IOC:
        order.append(FILL_IOC)
    for f in (FILL_FOK, FILL_IOC, FILL_RETURN):   # ensure all three, no BOC
        if f not in order:
            order.append(f)
    return order


def order_filling(mask: int) -> int:
    """The single most-preferred market-order filling for ``mask``."""
    return filling_modes(mask)[0]


def filling_names(mask: int) -> list[str]:
    """Human-readable filling policies the symbol advertises, e.g. ["FOK","IOC"]."""
    names = []
    if mask & MASK_FOK:
        names.append("FOK")
    if mask & MASK_IOC:
        names.append("IOC")
    if mask & MASK_BOC:
        names.append("BOC")
    return names or ["Return"]

# --- cmd 8: tick -----------------------------------------------------------
TICK_ID_OFFSET = 0
TICK_BID_OFFSET = 12
TICK_ASK_OFFSET = 20
TICK_MIN_LEN = 28
TICK_RECORD_SIZE = 50   # one tick record; a cmd-8 body carries 1..N of them back to back


def _wstr(buf: bytes, off: int, length: int = NAME_MAX) -> str:
    out = []
    for i in range(off, min(off + length, len(buf)) - 1, 2):
        c = buf[i] | (buf[i + 1] << 8)
        if c == 0:
            break
        out.append(chr(c))
    return "".join(out)


def parse_symbol_meta(cmd34_body: bytes) -> dict[str, dict]:
    """From a cmd-34 body, return ``{name: {"id": int, "digits": int}}``."""
    if len(cmd34_body) < 4:
        return {}
    try:
        raw = zlib.decompress(cmd34_body[4:])
    except zlib.error:
        try:
            raw = zlib.decompress(cmd34_body[4:], 16 + zlib.MAX_WBITS)
        except zlib.error:
            return {}
    if len(raw) < 4:
        return {}
    count = struct.unpack_from("<I", raw, 0)[0]
    out: dict[str, dict] = {}
    off = 4
    for _ in range(count):
        if off + RECORD34 > len(raw):
            break
        name = _wstr(raw, off)
        if name:
            out[name] = {
                "id": struct.unpack_from("<I", raw, off + ID_OFFSET)[0],
                "digits": struct.unpack_from("<i", raw, off + DIGITS_OFFSET)[0],
            }
        off += RECORD34
    return out


def build_id_request(ids: list[int]) -> bytes:
    """Body for cmd 18 (specs) and cmd 7 (subscribe): [count][id ...]."""
    return struct.pack("<I", len(ids)) + b"".join(struct.pack("<I", i) for i in ids)


def _hhmm(m: int) -> str:
    """Minute-of-day -> "HH:MM" (1440 -> "24:00")."""
    return f"{m // 60:02d}:{m % 60:02d}"


def parse_sessions(rec: bytes) -> tuple[list, list]:
    """Return ``(quote, trade)`` session tables — each a list of 7 weekdays
    (Sunday-first), where each day is a list of ``{"open","close","day"}`` with
    HH:MM times. An empty day list means the market is closed that day."""
    def _day(block_off: int, day_name: str) -> list:
        out = []
        o = block_off
        for _ in range(SESSION_STRIDE // 4):     # up to 16 intervals per day
            if o + 4 > len(rec):
                break
            op = struct.unpack_from("<h", rec, o)[0]
            cl = struct.unpack_from("<h", rec, o + 2)[0]
            o += 4
            if cl <= 0:                          # zero close terminates the day
                break
            out.append({"day": day_name, "open": _hhmm(op), "close": _hhmm(cl)})
        return out

    quote, trade = [], []
    for d in range(7):
        quote.append(_day(SESSION_BASE + SESSION_STRIDE * d, SESSION_DAYS[d]))
        trade.append(_day(SESSION_BASE + SESSION_STRIDE * (7 + d), SESSION_DAYS[d]))
    return quote, trade


def parse_specs(cmd18_body: bytes, *, sessions: bool = False) -> dict[str, dict]:
    """From a cmd-18 body, return ``{name: {...}}`` per symbol: contract size,
    lot volume limits, allowed filling, the three currencies, description/path,
    swap long/short, and (when ``sessions``) the quote/trade trading hours."""
    if len(cmd18_body) < 4:
        return {}
    count = struct.unpack_from("<I", cmd18_body, 0)[0]
    out: dict[str, dict] = {}
    off = 4
    for _ in range(count):
        rec = cmd18_body[off:off + REC18]
        off += REC18
        if len(rec) < REC18:
            break
        name = _wstr(rec, 0)
        if not name:
            continue
        mask = struct.unpack_from("<I", rec, FILLING_OFFSET)[0]
        row = {
            "contract_size": struct.unpack_from("<d", rec, CONTRACT_OFFSET)[0],
            "volume_min": struct.unpack_from("<Q", rec, VMIN_OFFSET)[0] / VOL_SCALE,
            "volume_max": struct.unpack_from("<Q", rec, VMAX_OFFSET)[0] / VOL_SCALE,
            "volume_step": struct.unpack_from("<Q", rec, VSTEP_OFFSET)[0] / VOL_SCALE,
            "filling_mask": mask,
            "exec_mode": struct.unpack_from("<i", rec, EXEMODE_OFFSET)[0],
            "filling": order_filling(mask),
            "filling_modes": filling_modes(mask),
            "currency_base": _wstr(rec, CURR_BASE_OFFSET, 16),
            "currency_profit": _wstr(rec, CURR_PROFIT_OFFSET, 16),
            "currency_margin": _wstr(rec, CURR_MARGIN_OFFSET, 16),
            "description": _wstr(rec, DESC_OFFSET, 128),
            "category": _wstr(rec, CATEGORY_OFFSET, 64),
            "path": _wstr(rec, PATH_OFFSET, 128),
            "swap_long": round(struct.unpack_from("<d", rec, SWAP_LONG_OFFSET)[0], 4),
            "swap_short": round(struct.unpack_from("<d", rec, SWAP_SHORT_OFFSET)[0], 4),
        }
        if sessions:
            q, t = parse_sessions(rec)
            row["sessions_quote"] = q
            row["sessions_trade"] = t
        out[name] = row
    return out


def parse_tick(body: bytes) -> tuple[int, int, int] | None:
    """Return the FIRST ``(symbol_id, bid_raw, ask_raw)`` of a cmd-8 body, or None.
    The raw prices are integers scaled by 10**digits. A body can hold several
    ticks — use ``parse_ticks`` to get them all."""
    if len(body) < TICK_MIN_LEN:
        return None
    sid = struct.unpack_from("<I", body, TICK_ID_OFFSET)[0]
    bid = struct.unpack_from("<d", body, TICK_BID_OFFSET)[0]
    ask = struct.unpack_from("<d", body, TICK_ASK_OFFSET)[0]
    return sid, int(bid), int(ask)


def parse_ticks(body: bytes) -> list[tuple[int, int, int]]:
    """Every ``(symbol_id, bid_raw, ask_raw)`` in a cmd-8 body. The server batches
    ticks of different symbols (and several ticks of one symbol) into one push:
    records are TICK_RECORD_SIZE bytes each. Reading only the first one loses
    ticks whenever more than one symbol is subscribed."""
    out = []
    n = len(body)
    off = 0
    while n - off >= TICK_MIN_LEN:
        sid = struct.unpack_from("<I", body, off + TICK_ID_OFFSET)[0]
        bid = struct.unpack_from("<d", body, off + TICK_BID_OFFSET)[0]
        ask = struct.unpack_from("<d", body, off + TICK_ASK_OFFSET)[0]
        out.append((sid, int(bid), int(ask)))
        off += TICK_RECORD_SIZE
    return out
