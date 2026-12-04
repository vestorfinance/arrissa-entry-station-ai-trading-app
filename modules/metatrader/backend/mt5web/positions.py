"""Parse open positions from the server's transaction pushes (cmd 10).

A cmd-10 body begins with a uint32 ``flag_mask``:
  0 = open order, 1 = history order, 2 = deal/position transaction.

A flag_mask=2 record (``Ku``) is:
  [ Xu header ] [ deals array ] [ positions array ]
where the Xu header itself embeds the single affected ``trade_position``.
Both the header position and the trailing array carry the same 344-byte
position record (schema ``mu`` in the bundle), verified byte-for-byte against
the captured session.

A position with ``volume == 0`` has been closed — callers should drop it.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

# position record (mu) — 344 bytes
_POS_SIZE = 344
# deal record (Pd) — 356 bytes (embedded in header + deals array)
_DEAL_SIZE = 356
# Xu header (ju): 3×u32 + deal(356) + position(344) + 5×f64
_HEADER_SIZE = 12 + _DEAL_SIZE + _POS_SIZE + 40

BUY = 0
SELL = 1


@dataclass
class Position:
    position_id: int
    trade_order: int
    symbol: str
    side: int             # 0 = buy, 1 = sell
    price_open: float
    price_close: float    # current price to close at
    sl: float
    tp: float
    volume: int           # integer units (lots * 1e8)
    profit: float
    digits: int
    commission: float
    storage: float        # swap
    comment: str
    time_create: int
    time_update: int

    @property
    def side_name(self) -> str:
        return "buy" if self.side == BUY else "sell"

    @property
    def lots(self) -> float:
        return self.volume / 1e8

    def to_dict(self) -> dict:
        return {
            "position_id": self.position_id,
            "trade_order": self.trade_order,
            "symbol": self.symbol,
            "side": self.side_name,
            "volume": self.volume,
            "lots": self.lots,
            "price_open": self.price_open,
            "price_current": self.price_close,
            "sl": self.sl,
            "tp": self.tp,
            "profit": self.profit,
            "swap": self.storage,
            "commission": self.commission,
            "digits": self.digits,
            "comment": self.comment,
            "time_create": self.time_create,
        }


def _read_wstr(buf: bytes, off: int, length: int) -> str:
    out = []
    for i in range(off, off + length - 1, 2):
        code = buf[i] | (buf[i + 1] << 8)
        if code == 0:
            break
        out.append(chr(code))
    return "".join(out)


def _parse_position(buf: bytes, off: int) -> Position:
    position_id = struct.unpack_from("<q", buf, off)[0]
    trade_order = struct.unpack_from("<q", buf, off + 8)[0]
    time_create = struct.unpack_from("<I", buf, off + 16)[0]
    time_update = struct.unpack_from("<I", buf, off + 20)[0]
    symbol = _read_wstr(buf, off + 24, 64)
    side = struct.unpack_from("<I", buf, off + 88)[0]
    price_open = struct.unpack_from("<d", buf, off + 92)[0]
    price_close = struct.unpack_from("<d", buf, off + 100)[0]
    sl = struct.unpack_from("<d", buf, off + 108)[0]
    tp = struct.unpack_from("<d", buf, off + 116)[0]
    volume = struct.unpack_from("<Q", buf, off + 124)[0]
    profit = struct.unpack_from("<d", buf, off + 132)[0]
    commission = struct.unpack_from("<d", buf, off + 156)[0]
    storage = struct.unpack_from("<d", buf, off + 164)[0]
    comment = _read_wstr(buf, off + 188, 64)
    digits = struct.unpack_from("<I", buf, off + 260)[0]
    return Position(
        position_id=position_id, trade_order=trade_order, symbol=symbol,
        side=side, price_open=price_open, price_close=price_close, sl=sl, tp=tp,
        volume=volume, profit=profit, digits=digits, commission=commission,
        storage=storage, comment=comment, time_create=time_create,
        time_update=time_update,
    )


# open (pending) order record in the cmd-4 snapshot — 356 bytes. Offsets decoded
# live on Exness against known orders (ticket, symbol, type, prices, volume, comment).
_ORDER_SIZE = 356
ORDER_TYPE_NAMES = {2: "BUY LIMIT", 3: "SELL LIMIT", 4: "BUY STOP", 5: "SELL STOP",
                    6: "BUY STOP LIMIT", 7: "SELL STOP LIMIT"}


@dataclass
class Order:
    ticket: int
    symbol: str
    order_type: int       # TradeType: 2 buy limit, 3 sell limit, 4 buy stop, 5 sell stop
    price: float
    sl: float
    tp: float
    volume: int           # lots * 1e8
    comment: str

    @property
    def lots(self) -> float:
        return self.volume / 1e8

    @property
    def type_name(self) -> str:
        return ORDER_TYPE_NAMES.get(self.order_type, f"TYPE {self.order_type}")


def parse_snapshot_orders(body: bytes) -> list[Order]:
    """Open pending orders from a cmd-4 response: they follow the positions block
    as [u32 count][356-byte records]."""
    if len(body) < 4:
        return []
    npos = struct.unpack_from("<I", body, 0)[0]
    off = 4 + npos * _POS_SIZE
    if off + 4 > len(body):
        return []
    n = struct.unpack_from("<I", body, off)[0]
    off += 4
    out: list[Order] = []
    for _ in range(n):
        if off + _ORDER_SIZE > len(body):
            break
        out.append(Order(
            ticket=struct.unpack_from("<q", body, off)[0],
            symbol=_read_wstr(body, off + 72, 64),
            order_type=struct.unpack_from("<I", body, off + 148)[0],
            price=struct.unpack_from("<d", body, off + 164)[0],
            sl=struct.unpack_from("<d", body, off + 188)[0],
            tp=struct.unpack_from("<d", body, off + 196)[0],
            volume=struct.unpack_from("<Q", body, off + 204)[0],
            comment=_read_wstr(body, off + 240, 64),
        ))
        off += _ORDER_SIZE
    return out


def parse_snapshot(body: bytes) -> list[Position]:
    """Parse a cmd-4 (getTradingOpened) response: [u32 count][positions...].

    This is the authoritative open-positions snapshot. Orders follow the
    positions block but are ignored here.
    """
    if len(body) < 4:
        return []
    count = struct.unpack_from("<I", body, 0)[0]
    out: list[Position] = []
    off = 4
    for _ in range(count):
        if off + _POS_SIZE > len(body):
            break
        out.append(_parse_position(body, off))
        off += _POS_SIZE
    return out


def extract_positions(body: bytes) -> list[Position]:
    """Return every position referenced by a cmd-10 record body.

    Handles concatenated flag_mask=2 records; ignores order (0/1) records.
    """
    positions: list[Position] = []
    off = 0
    n = len(body)
    while off + 4 <= n:
        flag_mask = struct.unpack_from("<I", body, off)[0]
        if flag_mask != 2:
            break  # order record(s) — not positions
        try:
            # header's embedded trade_position
            pos_off = off + 12 + _DEAL_SIZE
            positions.append(_parse_position(body, pos_off))
            cur = off + _HEADER_SIZE
            n_deals = struct.unpack_from("<I", body, cur)[0]
            cur += 4 + n_deals * _DEAL_SIZE
            n_pos = struct.unpack_from("<I", body, cur)[0]
            cur += 4
            for _ in range(n_pos):
                positions.append(_parse_position(body, cur))
                cur += _POS_SIZE
            off = cur
        except struct.error:
            break
    return positions
