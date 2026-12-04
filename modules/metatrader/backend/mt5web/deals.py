"""Trade history (deals) — cmd 5.

Request body: two int32 unix seconds (from, to). Response: uint32 deal count,
then fixed 356-byte deal records, then the history orders (not parsed here).
Layout from the web terminal's deal series (types: 17 int64, 11 UTF-16 string of
propLength bytes, 6 uint32, 8 double, 18 uint64, 3 int32).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

DEAL_SIZE = 356

ENTRY_IN, ENTRY_OUT, ENTRY_INOUT, ENTRY_OUT_BY = 0, 1, 2, 3
ACTION_BUY, ACTION_SELL, ACTION_BALANCE = 0, 1, 2
REASON_SL, REASON_TP = 3, 4            # as reported by the server for SL / TP executions


def _wstr(buf: bytes, off: int, length: int) -> str:
    return buf[off:off + length].decode("utf-16-le", "ignore").split("\x00", 1)[0]


@dataclass
class Deal:
    deal: int
    order: int
    time_ms: int
    symbol: str
    action: int            # 0 buy, 1 sell, 2 balance, ...
    entry: int             # 0 in, 1 out, 2 in/out, 3 out by
    price: float
    sl: float
    tp: float
    volume: int            # lots * 1e8
    profit: float          # account currency
    commission: float
    storage: float         # swap
    fee: float
    position_id: int
    comment: str
    contract_size: float
    digits: int
    reason: int

    @property
    def lots(self) -> float:
        return self.volume / 1e8

    @property
    def net(self) -> float:
        return self.profit + self.commission + self.storage + self.fee

    @property
    def is_out(self) -> bool:
        return self.entry in (ENTRY_OUT, ENTRY_INOUT, ENTRY_OUT_BY)

    @property
    def closed_by(self) -> str:
        """'sl' / 'tp' when the server executed a stop, else 'other'."""
        c = self.comment.lower()
        if self.reason == REASON_SL or c.startswith("[sl"):
            return "sl"
        if self.reason == REASON_TP or c.startswith("[tp"):
            return "tp"
        return "other"


def build_request(from_s: int, to_s: int) -> bytes:
    return struct.pack("<ii", int(from_s), int(to_s))


def parse_deals(body: bytes) -> list[Deal]:
    if len(body) < 4:
        return []
    n = struct.unpack_from("<I", body, 0)[0]
    out = []
    for k in range(n):
        o = 4 + DEAL_SIZE * k
        if o + DEAL_SIZE > len(body):
            break
        u = lambda f, off: struct.unpack_from(f, body, o + off)[0]
        out.append(Deal(
            deal=u("<q", 0), order=u("<q", 72), time_ms=u("<I", 80) * 1000 + u("<i", 340), symbol=_wstr(body, o + 88, 64),
            action=u("<I", 152), entry=u("<I", 156), price=u("<d", 160), sl=u("<d", 176), tp=u("<d", 184),
            volume=u("<Q", 192), profit=u("<d", 200), commission=u("<d", 224), storage=u("<d", 232), fee=u("<d", 348),
            position_id=u("<q", 248), comment=_wstr(body, o + 256, 64), contract_size=u("<d", 320), digits=u("<I", 328),
            reason=u("<I", 336)))
    return out
