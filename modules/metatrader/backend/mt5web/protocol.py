"""MT5 web wire protocol: framing, the tag/value serializer, and commands.

Everything here mirrors the reverse-engineered terminal bundle so the bytes we
put on the wire are byte-for-byte compatible with the official web terminal.

Frame layout (one WebSocket binary message):

    [uint32 payload_len LE][uint32 flag LE][ AES-CBC(payload) ]

Decrypted payload:

    request : [rand u8][rand u8][uint16 cmd LE][ body ]
    response: [rand u8][rand u8][uint16 cmd LE][ resCode u8 ][ resBody ]

The body is a flat sequence of typed fields serialized by ``serialize`` and read
back by ``parse``. Field spec is a list of ``(prop_type, value, length)`` for
serialize and ``(prop_type, length)`` for parse.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass

HEADER_BYTE_LENGTH = 8

# --- property type ids (from the terminal's Ec serializer) -----------------
T_INT8 = 1
T_INT16 = 2
T_INT32 = 3
T_UINT8 = 4
T_UINT16 = 5
T_UINT32 = 6
T_FLOAT32 = 7
T_FLOAT64 = 8
T_STRING = 10       # 8-bit chars, fixed length
T_WSTRING = 11      # UTF-16LE, fixed length (bytes)
T_BUFFER = 12       # raw bytes, fixed length
T_INT64 = 17
T_UINT64 = 18

# --- command ids (subset; the full valid set is COMMANDS below) ------------
CMD_AUTH_START = 0      # crypto handshake / session-key exchange
CMD_LOGOUT = 2
CMD_ACCOUNT = 3         # account snapshot (balance, credit, currency, leverage)
CMD_TRADING_OPENED = 4  # snapshot: open positions + orders
CMD_ACCOUNT_UPDATE = 14 # server push: live account update
CMD_TRADE = 12         # trade request (open / close / modify)
CMD_TRADE_RESULT = 19  # async trade result push (matched by action_id)
CMD_SYMBOLS = 34       # gzipped symbol database (instrument list)
CMD_CHANGE_PASSWORD = 24
CMD_LOGIN = 28         # full account login (number + password)
CMD_RELOGIN = 29       # reconnect using a saved session cert
CMD_PROGRESS = 15      # server push: sync progress percentage
CMD_REGISTER = 43      # demo/live account registration

# Valid command set the terminal will accept (zc in the bundle).
COMMANDS = frozenset(
    [0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 17, 18, 19, 20, 21,
     22, 23, 24, 25, 27, 28, 29, 30, 33, 34, 37, 39, 40, 41, 42, 43, 44,
     50, 51, 52, 100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110,
     111, 112]
)


# ---------------------------------------------------------------------------
# Framing
# ---------------------------------------------------------------------------
def pack_frame(payload: bytes, flag: int = 1) -> bytes:
    """Wrap an (already encrypted) payload in the 8-byte transport header."""
    return struct.pack("<II", len(payload), flag) + payload


def unpack_frame(message: bytes) -> bytes:
    """Strip the 8-byte transport header, returning the encrypted payload."""
    if len(message) < HEADER_BYTE_LENGTH:
        raise ValueError("frame shorter than header")
    return message[HEADER_BYTE_LENGTH:]


def build_command(cmd: int, body: bytes = b"") -> bytes:
    """Build a request payload: [rand][rand][cmd u16 LE][body]."""
    return bytes([os.urandom(1)[0], os.urandom(1)[0]]) + struct.pack("<H", cmd) + body


@dataclass
class Response:
    command: int
    code: int          # 0 = success, >0 = server error code
    body: bytes


def parse_response(plaintext: bytes) -> Response:
    """Parse a decrypted response payload."""
    if len(plaintext) < 5:
        raise ValueError("response payload too short")
    command = struct.unpack_from("<H", plaintext, 2)[0]
    code = plaintext[4]
    return Response(command=command, code=code, body=plaintext[5:])


# ---------------------------------------------------------------------------
# Tag/value (de)serialization  (mirrors Ec.serialize / Ec.parse)
# ---------------------------------------------------------------------------
def _wstring_bytes(text: str, length: int) -> bytes:
    """UTF-16LE, zero-padded/truncated to exactly ``length`` bytes."""
    raw = text.encode("utf-16-le")[:length]
    return raw + b"\x00" * (length - len(raw))


def _read_wstring(buf: bytes) -> str:
    out = []
    for i in range(0, len(buf) - 1, 2):
        code = buf[i] | (buf[i + 1] << 8)
        if code == 0:
            break
        out.append(chr(code))
    return "".join(out)


def serialize(fields) -> bytes:
    """Serialize ``[(prop_type, value, length?), ...]`` to bytes.

    ``length`` is required for T_STRING / T_WSTRING / T_BUFFER (fixed-width).
    """
    out = bytearray()
    for field in fields:
        ptype, value = field[0], field[1]
        length = field[2] if len(field) > 2 else None
        if ptype == T_INT8:
            out += struct.pack("<b", value)
        elif ptype == T_UINT8:
            out += struct.pack("<B", value)
        elif ptype == T_INT16:
            out += struct.pack("<h", value)
        elif ptype == T_UINT16:
            out += struct.pack("<H", value)
        elif ptype == T_INT32:
            out += struct.pack("<i", value)
        elif ptype == T_UINT32:
            out += struct.pack("<I", value)
        elif ptype == T_INT64:
            out += struct.pack("<q", int(value))
        elif ptype == T_UINT64:
            out += struct.pack("<Q", int(value))
        elif ptype == T_FLOAT32:
            out += struct.pack("<f", value)
        elif ptype == T_FLOAT64:
            out += struct.pack("<d", value)
        elif ptype == T_STRING:
            raw = value.encode("latin-1")[:length]
            out += raw + b"\x00" * (length - len(raw))
        elif ptype == T_WSTRING:
            out += _wstring_bytes(value, length)
        elif ptype == T_BUFFER:
            raw = bytes(value)[:length]
            out += raw + b"\x00" * (length - len(raw))
        else:
            raise ValueError(f"unsupported serialize prop type {ptype}")
    return bytes(out)


def parse(buf: bytes, fields):
    """Parse ``buf`` per ``[(prop_type, length?), ...]`` into a list of values."""
    out = []
    off = 0
    for field in fields:
        ptype = field[0]
        length = field[1] if len(field) > 1 else None
        if ptype == T_INT8:
            out.append(struct.unpack_from("<b", buf, off)[0]); off += 1
        elif ptype == T_UINT8:
            out.append(struct.unpack_from("<B", buf, off)[0]); off += 1
        elif ptype == T_INT16:
            out.append(struct.unpack_from("<h", buf, off)[0]); off += 2
        elif ptype == T_UINT16:
            out.append(struct.unpack_from("<H", buf, off)[0]); off += 2
        elif ptype == T_INT32:
            out.append(struct.unpack_from("<i", buf, off)[0]); off += 4
        elif ptype == T_UINT32:
            out.append(struct.unpack_from("<I", buf, off)[0]); off += 4
        elif ptype == T_INT64:
            out.append(struct.unpack_from("<q", buf, off)[0]); off += 8
        elif ptype == T_UINT64:
            out.append(struct.unpack_from("<Q", buf, off)[0]); off += 8
        elif ptype == T_FLOAT32:
            out.append(struct.unpack_from("<f", buf, off)[0]); off += 4
        elif ptype == T_FLOAT64:
            out.append(struct.unpack_from("<d", buf, off)[0]); off += 8
        elif ptype == T_STRING:
            out.append(buf[off:off + length].split(b"\x00")[0].decode("latin-1"))
            off += length
        elif ptype == T_WSTRING:
            out.append(_read_wstring(buf[off:off + length])); off += length
        elif ptype == T_BUFFER:
            out.append(buf[off:off + length]); off += length
        else:
            raise ValueError(f"unsupported parse prop type {ptype}")
    return out
