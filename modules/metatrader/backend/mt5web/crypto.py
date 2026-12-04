"""AES-CBC transport crypto for the MT5 web protocol.

The terminal encrypts every WebSocket payload with AES-CBC using a **fixed
all-zero IV** and PKCS#7 padding (WebCrypto's default for AES-CBC). The key is
either the broker's static key (for the cmd-0 handshake) or the per-session key
handed back by the server during that handshake.
"""

from __future__ import annotations

from Crypto.Cipher import AES

ZERO_IV = b"\x00" * 16


def _pkcs7_pad(data: bytes, block: int = 16) -> bytes:
    pad = block - (len(data) % block)
    return data + bytes([pad]) * pad


def _pkcs7_unpad(data: bytes) -> bytes:
    if not data:
        return data
    pad = data[-1]
    if 1 <= pad <= 16 and data[-pad:] == bytes([pad]) * pad:
        return data[:-pad]
    return data  # not padded / already stripped


def encrypt(plaintext: bytes, key: bytes) -> bytes:
    """AES-CBC encrypt with a zero IV and PKCS#7 padding."""
    cipher = AES.new(key, AES.MODE_CBC, ZERO_IV)
    return cipher.encrypt(_pkcs7_pad(plaintext))


def decrypt(ciphertext: bytes, key: bytes) -> bytes:
    """AES-CBC decrypt (zero IV), stripping PKCS#7 padding."""
    if not ciphertext or len(ciphertext) % 16:
        raise ValueError("ciphertext is not a multiple of the AES block size")
    cipher = AES.new(key, AES.MODE_CBC, ZERO_IV)
    return _pkcs7_unpad(cipher.decrypt(ciphertext))
