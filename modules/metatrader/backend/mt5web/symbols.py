"""Instrument list parsing (cmd 34 = the broker's symbol database).

The cmd-34 response body is ``[uint32 raw_size][ zlib-deflate blob ]``. The
inflated payload is ``[uint32 count][ record * count ]`` where each record is a
fixed 526 bytes beginning with the symbol name (UTF-16LE). We only need the
names for the instrument picker, so we read those and skip the rest.
"""

from __future__ import annotations

import struct
import zlib

RECORD_SIZE = 526
NAME_OFFSET = 0      # the name is the first field of each record
NAME_MAX = 64        # bytes (32 UTF-16 chars)


def _wstr(buf: bytes, off: int, length: int) -> str:
    out = []
    for i in range(off, min(off + length, len(buf)) - 1, 2):
        c = buf[i] | (buf[i + 1] << 8)
        if c == 0:
            break
        out.append(chr(c))
    return "".join(out)


def parse_symbols(resbody: bytes) -> list[str]:
    """Return the sorted list of tradable symbol names from a cmd-34 body."""
    if len(resbody) < 4:
        return []
    try:
        raw = zlib.decompress(resbody[4:])
    except zlib.error:
        try:
            raw = zlib.decompress(resbody[4:], 16 + zlib.MAX_WBITS)  # gzip
        except zlib.error:
            return []

    if len(raw) < 4:
        return []
    count = struct.unpack_from("<I", raw, 0)[0]
    names: list[str] = []
    off = 4
    for _ in range(count):
        if off + RECORD_SIZE > len(raw):
            break
        name = _wstr(raw, off + NAME_OFFSET, NAME_MAX)
        if name:
            names.append(name)
        off += RECORD_SIZE
    return sorted(set(names))
