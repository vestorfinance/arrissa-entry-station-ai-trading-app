"""Full-margin lot sizing.

Computes the largest lot an account can open on an instrument, given the live
broker settings at the moment of calculation (leverage + instrument specs +
current price). Deliberately opens only ``fill`` (default 90%) of the true max
so a small margin-requirement gap won't reject the order, and never exceeds the
broker's ``volume_max`` for the instrument.

    margin_per_lot = contract_size * price * margin_rate / leverage

This is the standard MT5 margin for Forex/CFD calc modes. Because it's called
at arm time it always reflects the broker's current leverage, not a constant.
"""

from __future__ import annotations

import math


def price_factor(instrument: str, category: str, deposit_ccy: str,
                 price: float | None) -> float | None:
    """Price of one unit of the instrument's BASE asset in the deposit currency
    — the ``price`` term of the margin formula.

    * FX ``BASEQUOTE``: if base == deposit the base is already the deposit
      currency so the factor is 1.0; if quote == deposit it's the pair price;
      a cross vs the deposit currency needs a conversion we don't have -> None.
    * metal / index / crypto are quoted in USD, so on a USD account the factor
      is the price; otherwise -> None.
    """
    dep = (deposit_ccy or "").upper()
    s = (instrument or "").upper()
    if category == "fx" and len(s) >= 6:
        base, quote = s[:3], s[3:6]
        if base == dep:
            return 1.0
        if quote == dep and price:
            return price
        return None
    if dep == "USD" and price:
        return price
    return None


def max_lot(balance: float, price: float, contract_size: float, leverage: float, *,
            margin_rate: float = 1.0, volume_min: float = 0.01,
            volume_max: float = 100.0, volume_step: float = 0.01,
            fill: float = 0.90) -> float:
    """Largest openable lot at ``fill`` of available margin, floored to
    ``volume_step`` and clamped to ``[volume_min, volume_max]``. 0.0 if the
    balance can't even margin the minimum lot."""
    if balance <= 0 or price <= 0 or leverage <= 0 or contract_size <= 0:
        return 0.0
    margin_per_lot = contract_size * price * margin_rate / leverage
    if margin_per_lot <= 0:
        return 0.0
    raw = (balance * fill) / margin_per_lot
    if volume_step > 0:
        raw = math.floor(round(raw / volume_step, 6)) * volume_step
    lot = min(raw, volume_max)
    if lot + 1e-9 < volume_min:
        return 0.0
    return round(lot, 2)
