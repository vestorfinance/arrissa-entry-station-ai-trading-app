"""Login (cmd 28) payload builder and response parser.

Field layout is taken verbatim from the terminal's ``login`` serializer::

    [6,  version]                       uint32
    [11, password[:32],          64]    UTF-16LE, plaintext password
    [11, otp[:64],              128]    UTF-16LE one-time-password
    [12, cid,                    16]    16-byte client/device id
    [11, utm_campaign[:32],      64]
    [11, utm_source[:32],        64]
    [18, leadCookieId]                  uint64
    [11, leadAffiliateSite[:64],128]
    [6,  min(len(url),128)]             uint32
    [11, url[:128],             256]    UTF-16LE terminal url (e.g. "mt5.xm.com")
    [18, login]                         uint64 account number
    [12, cert,                  160]    160-byte cert (zeros for password login)
    [18, session]                       uint64

If ``password`` is a 320-char hex string it is treated as a certificate: the
cert field carries its 160 bytes and the plaintext password field is empty.
The response is ``[{buffer:160}, {uint64}]`` -> (cert_hex, session_id).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from . import protocol as p

LOGIN_RESPONSE_SPEC = [(p.T_BUFFER, 160), (p.T_UINT64,)]


@dataclass
class LoginResult:
    cert_hex: str        # reusable certificate for cmd-29 reconnects
    session_id: int


def new_cid() -> bytes:
    """A random 16-byte client id. The server treats it as opaque."""
    return os.urandom(16)


def build_login_payload(
    login: int,
    password: str,
    url: str,
    *,
    cid: bytes | None = None,
    otp: str = "",
    session: int = 0,
    version: int = 0,
) -> bytes:
    """Serialize a cmd-28 login body."""
    cid = cid if cid is not None else new_cid()
    if len(cid) != 16:
        raise ValueError("cid must be 16 bytes")

    if password and len(password) == 320:
        # certificate login: hex password -> 160-byte cert, empty text password
        pw_text = ""
        cert = bytes(int(password[i : i + 2], 16) for i in range(0, 320, 2))
    else:
        pw_text = password[:32]
        cert = b"\x00" * 160

    fields = [
        (p.T_UINT32, version),
        (p.T_WSTRING, pw_text, 64),
        (p.T_WSTRING, otp[:64], 128),
        (p.T_BUFFER, cid, 16),
        (p.T_WSTRING, "", 64),                  # utm_campaign
        (p.T_WSTRING, "", 64),                  # utm_source
        (p.T_UINT64, 0),                        # leadCookieId
        (p.T_WSTRING, "", 128),                 # leadAffiliateSite
        (p.T_UINT32, min(len(url), 128)),
        (p.T_WSTRING, url[:128], 256),
        (p.T_UINT64, int(login)),
        (p.T_BUFFER, cert, 160),
        (p.T_UINT64, int(session)),
    ]
    return p.serialize(fields)


def parse_login_response(body: bytes) -> LoginResult:
    cert, session_id = p.parse(body, LOGIN_RESPONSE_SPEC)
    return LoginResult(cert_hex=cert.hex(), session_id=session_id)
