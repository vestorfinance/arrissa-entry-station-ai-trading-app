"""Deobfuscation helpers used by MT5 web terminals.

Broker bundles ship their static crypto secret as an *obfuscated* hex string so
it isn't trivially greppable. The routine below is lifted verbatim from the
terminal JS (function ``rr`` / ``obfuscation``):

    for each char c:
        code 28 -> '&'
        code 23 -> '!'
        otherwise -> chr(code - 1)

Applying it to the obfuscated string yields a plain hex string, which
``hex_to_bytes`` turns into the raw AES key bytes.
"""

from __future__ import annotations


def deobfuscate_shift1(value: str) -> str:
    """Reverse the terminal's ``char - 1`` obfuscation, returning plain text."""
    out = []
    for ch in value:
        code = ord(ch)
        if code == 28:
            out.append("&")
        elif code == 23:
            out.append("!")
        else:
            out.append(chr(code - 1))
    return "".join(out)


def hex_to_bytes(hex_str: str) -> bytes:
    """Parse a hex string into bytes (matches the terminal's ``or`` helper)."""
    if len(hex_str) % 2:
        raise ValueError("hex string must have an even length")
    return bytes(int(hex_str[i : i + 2], 16) for i in range(0, len(hex_str), 2))


# Registry so brokers can name their obfuscation scheme in the DB and stay
# pluggable if a broker ever ships a different one.
OBFUSCATORS = {
    "shift1": deobfuscate_shift1,
    "none": lambda v: v,
}


def resolve_static_key(secret: str, scheme: str = "shift1") -> bytes:
    """Turn a broker's stored ``crypto_secret`` into raw AES key bytes."""
    try:
        deob = OBFUSCATORS[scheme]
    except KeyError as exc:
        raise ValueError(f"unknown obfuscation scheme: {scheme!r}") from exc
    return hex_to_bytes(deob(secret))
