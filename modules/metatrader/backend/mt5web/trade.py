"""Trading: build cmd-12 trade requests and parse cmd-19 results.

Reverse-engineered from the terminal's ``getTradeRequest`` (request) and the
``$p``/``Ep`` schemas (async result). Byte-for-byte compatible with the web
terminal — see ``scripts/verify_against_har.py``.

Flow (market open or close):

    client --cmd 12 (trade request)--> server        # 248-byte body
    client <--cmd 12 (uint32 ack)---- server
    client <--cmd 19 (result, retcode 10002)-- server # "accepted", not final
    client <--cmd 19 (result, retcode 10009)-- server # "done"  -> final

Volume is an integer of ``lots * 1e8`` (0.01 lots -> 1_000_000).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import protocol as p


# --- enums -----------------------------------------------------------------
class TradeType:
    BUY = 0
    SELL = 1
    BUY_LIMIT = 2
    SELL_LIMIT = 3
    BUY_STOP = 4
    SELL_STOP = 5
    BUY_STOP_LIMIT = 6
    SELL_STOP_LIMIT = 7


class TradeAction:
    REQUEST = 1       # request execution (two-step quote) — not supported
    INSTANT = 2       # instant execution: order carries the price + max deviation
    DEAL = 3          # market execution (open or close), price 0
    EXCHANGE = 4      # exchange execution
    PENDING = 5
    SLTP = 6          # modify sl/tp
    MODIFY = 7
    REMOVE = 8        # delete a pending order
    CLOSE_BY = 10


class TimeType:
    """ORDER_TIME_* — how long a pending order lives.

    GTC is the terminal's own default and what `pending_order` sent
    unconditionally until an expiry was needed. SPECIFIED is the one that
    matters to anything automated: an order placed to catch a condition should
    stop existing when the condition stops being interesting, rather than
    resting at the broker for a month waiting to surprise somebody.
    """
    GTC = 0             # good till cancelled
    DAY = 1             # good for the trading day
    SPECIFIED = 2       # good until time_expiration (epoch SECONDS)
    SPECIFIED_DAY = 3   # good until the day of time_expiration


class Filling:
    """ORDER_FILLING_* enum — the value carried in a trade request.

    Note this is a different value space from the SYMBOL_FILLING_MODE *bitmask*
    the symbol advertises (there FOK=1, IOC=2). See ``specs.filling_modes``.
    """
    FOK = 0           # fill or kill: all-or-nothing
    IOC = 1           # immediate or cancel: fill what's available, cancel rest
    RETURN = 2        # partial fill leaves the remainder working (Market/Exchange)
    BOC = 3           # book or cancel: passive, LIMIT/STOP-LIMIT ONLY — never market

    # fillings that are valid for a market order, in the order we try them
    MARKET_ORDER = (IOC, FOK, RETURN)  # BOC deliberately excluded


# type_flags observed in the terminal
FLAG_OPEN = 2
FLAG_CLOSE = 3

# Trade server return codes (subset; retcode field of the result)
RET_DONE = 10009          # request completed
RET_DONE_PARTIAL = 10010
RET_PLACED = 10008
RET_REQUOTE = 10004
RET_REJECT = 10006
RET_CANCEL = 10007
RET_INVALID_FILL = 10030  # unsupported filling mode for this symbol
RET_PRICE_CHANGED = 10020 # price changed (instant execution)
RET_PRICE_OFF = 10021     # no quotes to process the request
RET_PLACED_ORDER = 11001

# retcodes that mean "not final yet" (mirrors yp.isFinal)
_NONFINAL = {0, 10001, 10002, 10003, 10028}


def is_final(retcode: int) -> bool:
    return retcode not in _NONFINAL


def is_success(retcode: int) -> bool:
    return retcode in (RET_DONE, RET_DONE_PARTIAL, RET_PLACED, RET_PLACED_ORDER)


# --- lots <-> integer volume ----------------------------------------------
def lots_to_volume(lots: float) -> int:
    """0.01 lots -> 1_000_000  (integer of lots * 1e8)."""
    return int(round(lots * 1e8))


def volume_to_lots(volume: int) -> float:
    return volume / 1e8


# --- request ---------------------------------------------------------------
@dataclass
class TradeRequest:
    action_id: int = 0
    trade_action: int = TradeAction.DEAL
    trade_symbol: str = ""
    trade_volume: int = 0
    digits: int = 0
    trade_order: int = 0
    trade_type: int = TradeType.BUY
    type_filling: int = Filling.IOC
    type_time: int = 0
    type_flags: int = 0
    type_reason: int = 0
    price_order: float = 0.0
    price_trigger: float = 0.0
    price_sl: float = 0.0
    price_tp: float = 0.0
    price_deviation: int = 0
    price_top: float = 0.0
    price_bottom: float = 0.0
    comment: str = ""
    trade_position: int = 0
    position_by: int = 0
    time_expiration: int = 0

    def serialize(self) -> bytes:
        return p.serialize([
            (p.T_UINT32, self.action_id),
            (p.T_UINT32, self.trade_action),
            (p.T_WSTRING, self.trade_symbol[:32], 64),
            (p.T_UINT64, self.trade_volume),
            (p.T_UINT32, self.digits),
            (p.T_UINT64, self.trade_order),
            (p.T_UINT32, self.trade_type),
            (p.T_UINT32, self.type_filling),
            (p.T_UINT32, self.type_time),
            (p.T_UINT32, self.type_flags),
            (p.T_UINT32, self.type_reason),
            (p.T_FLOAT64, self.price_order),
            (p.T_FLOAT64, self.price_trigger),
            (p.T_FLOAT64, self.price_sl),
            (p.T_FLOAT64, self.price_tp),
            (p.T_UINT32, self.price_deviation),
            (p.T_FLOAT64, self.price_top),
            (p.T_FLOAT64, self.price_bottom),
            (p.T_WSTRING, self.comment[:32], 64),
            (p.T_UINT64, self.trade_position),
            (p.T_UINT64, self.position_by),
            (p.T_UINT32, self.time_expiration),
        ])


# --- result (cmd 19) -------------------------------------------------------
# request echo (Ap) and result (Ep) buffer sizes inside the cmd-19 body
_REQUEST_ECHO_SIZE = 248
_RESULT_SIZE = 128

_RESULT_SPEC = [
    (p.T_UINT32,),   # retcode
    (p.T_INT64,),    # deal
    (p.T_INT64,),    # trade_order  (== position id for a market open)
    (p.T_INT64,),    # volume (executed, integer units)
    (p.T_FLOAT64,),  # price
    (p.T_UINT32,),   # res_time
    (p.T_FLOAT64,),  # bid
    (p.T_FLOAT64,),  # ask
    (p.T_FLOAT64,),  # last
    (p.T_WSTRING, 64),  # comment
]


@dataclass
class TradeResult:
    action_id: int
    retcode: int
    deal: int
    order: int          # for a market open this is also the new position id
    volume: int
    price: float
    bid: float
    ask: float
    last: float
    comment: str
    raw_request_id: int = 0
    ack_ms: float = 0.0      # request -> server ack (cmd 12 response)
    elapsed_ms: float = 0.0  # request -> final result (cmd 19 done) = fill latency

    @property
    def ok(self) -> bool:
        return is_success(self.retcode)

    @property
    def lots(self) -> float:
        return volume_to_lots(self.volume)


def parse_trade_result(body: bytes) -> TradeResult:
    """Parse a cmd-19 result body: [reqId u32][request echo 248][result 128]."""
    import struct

    request_id = struct.unpack_from("<I", body, 0)[0]
    echo = body[4:4 + _REQUEST_ECHO_SIZE]
    action_id = struct.unpack_from("<I", echo, 0)[0]
    result_buf = body[4 + _REQUEST_ECHO_SIZE:4 + _REQUEST_ECHO_SIZE + _RESULT_SIZE]
    (retcode, deal, order, volume, price, _res_time,
     bid, ask, last, comment) = p.parse(result_buf, _RESULT_SPEC)
    return TradeResult(
        action_id=action_id, retcode=retcode, deal=deal, order=order,
        volume=volume, price=price, bid=bid, ask=ask, last=last,
        comment=comment, raw_request_id=request_id,
    )


# --- high-level request builders (mirror the terminal) ---------------------
def market_order(
    action_id: int,
    symbol: str,
    side: int,
    volume: int,
    digits: int,
    *,
    filling: int = Filling.IOC,
    deviation: int = 0,
    sl: float = 0.0,
    tp: float = 0.0,
    comment: str = "",
    action: int = TradeAction.DEAL,
    price: float = 0.0,
) -> TradeRequest:
    """Open a position (type_flags=OPEN). Market execution: action DEAL, price 0.
    Instant execution: action INSTANT with ``price`` (ask for buy, bid for sell)
    and ``deviation`` (max slippage in points)."""
    return TradeRequest(
        action_id=action_id,
        trade_action=action,
        trade_symbol=symbol,
        trade_volume=volume,
        digits=digits,
        trade_type=side,
        type_filling=filling,
        type_flags=FLAG_OPEN,
        price_order=price,
        price_deviation=deviation,
        price_sl=sl,
        price_tp=tp,
        comment=comment,
    )


def pending_order(
    action_id: int,
    symbol: str,
    order_type: int,
    volume: int,
    digits: int,
    *,
    price: float,
    sl: float = 0.0,
    tp: float = 0.0,
    comment: str = "",
    filling: int = Filling.RETURN,
    expires_at: int = 0,
) -> TradeRequest:
    """Place a pending order (trade_action=PENDING). ``order_type`` is
    TradeType.BUY_LIMIT / SELL_LIMIT / BUY_STOP / SELL_STOP; ``price`` the
    trigger price.

    ``expires_at`` is an epoch in SECONDS; given, the order is ORDER_TIME_
    SPECIFIED and the server drops it at that moment. Omitted, it is
    good-till-cancelled as before. The two fields travel together — a
    time_expiration with type_time still GTC is silently ignored by the server,
    which looks exactly like an expiry that does not work.
    """
    return TradeRequest(
        action_id=action_id,
        trade_action=TradeAction.PENDING,
        trade_symbol=symbol,
        trade_volume=volume,
        digits=digits,
        trade_type=order_type,
        type_filling=filling,
        type_time=TimeType.SPECIFIED if expires_at else TimeType.GTC,
        type_flags=FLAG_OPEN,
        price_order=price,
        price_sl=sl,
        price_tp=tp,
        comment=comment,
        time_expiration=int(expires_at or 0),
    )


def remove_order(action_id: int, symbol: str, order_ticket: int, digits: int, *,
                 order_type: int, volume: int, price: float) -> TradeRequest:
    """Delete a pending order (trade_action=REMOVE). The server refuses a bare
    ticket (10023 "order state changed"); it wants the order's type, volume and
    price echoed back (verified live on Exness)."""
    return TradeRequest(
        action_id=action_id,
        trade_action=TradeAction.REMOVE,
        trade_symbol=symbol,
        digits=digits,
        trade_order=order_ticket,
        trade_type=order_type,
        trade_volume=volume,
        price_order=price,
        type_filling=Filling.RETURN,
    )


def modify_order(action_id: int, symbol: str, order_ticket: int, digits: int, *,
                 order_type: int, volume: int, price: float, sl: float = 0.0, tp: float = 0.0) -> TradeRequest:
    """Change a pending order's SL / TP (trade_action=MODIFY). Like REMOVE, the
    order's type, volume and price are echoed back; 0 clears a level."""
    return TradeRequest(
        action_id=action_id,
        trade_action=TradeAction.MODIFY,
        trade_symbol=symbol,
        digits=digits,
        trade_order=order_ticket,
        trade_type=order_type,
        trade_volume=volume,
        type_time=0,
        price_order=price,
        price_sl=sl,
        price_tp=tp,
        type_filling=Filling.RETURN,
    )


def modify_sltp(
    action_id: int,
    symbol: str,
    position_ticket: int,
    volume: int,
    digits: int,
    *,
    sl: float = 0.0,
    tp: float = 0.0,
) -> TradeRequest:
    """Modify a position's stop-loss / take-profit (trade_action=SLTP).

    Pass the values you want to keep as-is unchanged (the terminal always sends
    both fields; 0 clears a level). ``break_even`` is just sl = price_open.
    """
    return TradeRequest(
        action_id=action_id,
        trade_action=TradeAction.SLTP,
        trade_symbol=symbol,
        trade_volume=volume,
        digits=digits,
        trade_position=position_ticket,
        price_sl=sl,
        price_tp=tp,
    )


def close_order(
    action_id: int,
    symbol: str,
    position_ticket: int,
    position_side: int,
    volume: int,
    digits: int,
    price: float,
    *,
    filling: int = Filling.IOC,
    deviation: int = 0,
    action: int = TradeAction.DEAL,
) -> TradeRequest:
    """Close a position with an opposing market DEAL.

    Closing a BUY -> sell at bid; closing a SELL -> buy at ask.
    ``price`` is that close price; ``position_side`` is the OPEN side.
    """
    close_side = TradeType.SELL if position_side == TradeType.BUY else TradeType.BUY
    return TradeRequest(
        action_id=action_id,
        trade_action=action,
        trade_symbol=symbol,
        trade_volume=volume,
        digits=digits,
        trade_type=close_side,
        type_filling=filling,
        type_flags=FLAG_CLOSE,
        price_order=price,
        price_deviation=deviation,
        trade_position=position_ticket,
    )
