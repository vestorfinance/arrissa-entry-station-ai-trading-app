"""Account snapshot parsing (cmd 3 = getAccount, cmd 14 = live update).

Both commands return the same account struct, parsed by the terminal's ``Ml``.
The dynamic figures (equity, floating P/L, margin) are computed client-side
from the balance + open-position profits, so we only read the static-ish head
of the struct here (verified byte-for-byte against a captured cmd-3 response).

Layout (schema ``vl``):
    off 0   uint8    account_type
    off 1   int32    (login/flags)
    off 5   int32    (flags)
    off 9   float64  balance
    off 17  float64  credit
    off 25  wstr[64] account_currency
    off 89  uint32   currency_digits
    off 93  uint32   leverage
    off 97  wstr[256] account_name
"""

from __future__ import annotations

import struct
from dataclasses import dataclass


def _wstr(buf: bytes, off: int, length: int) -> str:
    out = []
    for i in range(off, off + length - 1, 2):
        c = buf[i] | (buf[i + 1] << 8)
        if c == 0:
            break
        out.append(chr(c))
    return "".join(out)


@dataclass
class Account:
    balance: float
    credit: float
    currency: str
    currency_digits: int
    leverage: int
    name: str

    def to_dict(self) -> dict:
        return {
            "balance": self.balance,
            "credit": self.credit,
            "currency": self.currency,
            "currency_digits": self.currency_digits,
            "leverage": self.leverage,
            "name": self.name,
        }


def parse_account(body: bytes) -> Account:
    return Account(
        balance=struct.unpack_from("<d", body, 9)[0],
        credit=struct.unpack_from("<d", body, 17)[0],
        currency=_wstr(body, 25, 64),
        currency_digits=struct.unpack_from("<I", body, 89)[0],
        leverage=struct.unpack_from("<I", body, 93)[0],
        name=_wstr(body, 97, 256),
    )
