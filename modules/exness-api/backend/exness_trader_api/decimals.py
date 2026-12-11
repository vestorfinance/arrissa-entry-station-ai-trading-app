"""
Prices and volumes as the decimal strings Exness requires.

The API refuses floats for anything that trades: volumes and prices are strings
in plain dot notation, no exponent, no thousands separator. A float printed
naively is exactly what it refuses: `str(1e-05)` is "1e-05", and 0.1 + 0.2 is
0.30000000000000004. Every conversion goes through `Decimal` for that reason.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, InvalidOperation


def D(x) -> Decimal:
    if isinstance(x, Decimal):
        return x
    try:
        return Decimal(str(x))
    except (InvalidOperation, ValueError):
        raise ValueError(f"not a number: {x!r}") from None


def plain(d: Decimal) -> str:
    """Plain dot notation, no exponent, no trailing zeros past the point."""
    s = format(d.normalize(), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def fmt_price(value, digits: int | None) -> str:
    """A price rounded to the instrument's `point_digits` (at most that many decimals)."""
    d = D(value)
    if d <= 0:
        raise ValueError("a price must be above zero")
    if digits is not None:
        d = d.quantize(Decimal(1).scaleb(-int(digits)), rounding=ROUND_HALF_UP)
    return plain(d)


def fmt_volume(value, step=None, vmin=None, vmax=None) -> str:
    """A volume on the instrument's grid: `vmin + k*step`, rounded DOWN.

    Down, not to nearest: rounding a lot size up spends margin the caller did not
    choose to spend. A volume below the minimum is refused here rather than at the
    broker, with the numbers in the message.
    """
    v = D(value)
    if v <= 0:
        raise ValueError("a volume must be above zero")
    if step is not None and D(step) > 0:
        st = D(step)
        base = D(vmin) if vmin is not None else Decimal(0)
        if v >= base:
            k = ((v - base) / st).to_integral_value(rounding=ROUND_DOWN)
            v = base + k * st
    if vmin is not None and v < D(vmin):
        raise ValueError(f"{plain(D(value))} lots is below the minimum of {plain(D(vmin))}")
    if vmax is not None and D(vmax) > 0 and v > D(vmax):
        v = D(vmax)
    return plain(v)


def to_float(s, default=None):
    if s is None or s == "":
        return default
    try:
        return float(s)
    except (TypeError, ValueError):
        return default
