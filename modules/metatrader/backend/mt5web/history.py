"""Historical bars (cmd 11) — the chart/rates request.

Reverse-engineered from the MT5 web protocol (verified live):

  request  = [ symbol name UTF-16LE, 64-byte field ]
             [ uint16 timeframe (ENUM_TIMEFRAMES) ]
             [ int32 from_time ][ int32 to_time ]      (Unix seconds, UTC)

  response = array of 48-byte bars (MqlRates):
             time  int32   @0   (Unix seconds)
             open  float64 @4
             high  float64 @12
             low   float64 @20
             close float64 @28
             tick_volume int64 @36
             spread      int32 @44
"""

from __future__ import annotations

import struct

BAR_SIZE = 48
NAME_FIELD = 64

# ENUM_TIMEFRAMES values the terminal sends. Minutes are the raw minute count;
# hours are 16384+hours; D1/W1/MN1 use the high-bit buckets.
TIMEFRAMES: dict[str, int] = {
    "M1": 1, "M2": 2, "M3": 3, "M4": 4, "M5": 5, "M6": 6,
    "M10": 10, "M12": 12, "M15": 15, "M20": 20, "M30": 30,
    "H1": 16385, "H2": 16386, "H3": 16387, "H4": 16388,
    "H6": 16390, "H8": 16392, "H12": 16396,
    "D1": 16408, "W1": 32769, "MN1": 49153,
}

# seconds per bar, for turning a `count` into a from/to window
TF_SECONDS: dict[str, int] = {
    "M1": 60, "M2": 120, "M3": 180, "M4": 240, "M5": 300, "M6": 360,
    "M10": 600, "M12": 720, "M15": 900, "M20": 1200, "M30": 1800,
    "H1": 3600, "H2": 7200, "H3": 10800, "H4": 14400, "H6": 21600,
    "H8": 28800, "H12": 43200, "D1": 86400, "W1": 604800, "MN1": 2592000,
}


def normalize_timeframe(tf: str) -> str:
    t = (tf or "").strip().upper()
    if t not in TIMEFRAMES:
        raise ValueError(f"unknown timeframe '{tf}'. one of: {', '.join(TIMEFRAMES)}")
    return t


def build_request(symbol: str, timeframe: str, from_ts: int, to_ts: int) -> bytes:
    tf = normalize_timeframe(timeframe)
    name = symbol.encode("utf-16-le")[:NAME_FIELD]
    name = name + b"\x00" * (NAME_FIELD - len(name))
    return name + struct.pack("<Hii", TIMEFRAMES[tf], int(from_ts), int(to_ts))


def parse_bars(body: bytes) -> list[dict]:
    """Parse a cmd-11 response into a list of bar dicts, oldest first."""
    out: list[dict] = []
    n = len(body) // BAR_SIZE
    for k in range(n):
        o = k * BAR_SIZE
        t = struct.unpack_from("<i", body, o)[0]
        oo, hi, lo, cl = struct.unpack_from("<dddd", body, o + 4)
        tv = struct.unpack_from("<q", body, o + 36)[0]
        sp = struct.unpack_from("<i", body, o + 44)[0]
        # guard against occasional trailing/garbage records
        if t <= 0 or not (hi >= lo and hi >= oo >= lo and hi >= cl >= lo):
            continue
        out.append({"time": t, "open": oo, "high": hi, "low": lo,
                    "close": cl, "tick_volume": tv, "spread": sp})
    return out
