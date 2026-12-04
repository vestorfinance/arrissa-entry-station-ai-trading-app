"""Lightweight broker gateway health probe.

Performs the cmd-0 crypto handshake only (no account login), which proves:
  - the WebSocket gateway is reachable, and
  - our stored static key is valid (the handshake decrypts and yields a key).

Returns a plain dict so it serializes straight to JSON for the admin API.
"""

from __future__ import annotations

from time import perf_counter

from .client import MT5WebClient
from .config import Broker


async def probe_broker(broker: Broker, *, timeout: float = 8.0) -> dict:
    t0 = perf_counter()
    client = MT5WebClient(broker, open_timeout=timeout, recv_timeout=timeout)
    try:
        await client.connect()  # connect + cmd-0 handshake
        elapsed = (perf_counter() - t0) * 1000
        key_bytes = len(client._key) if client._key else 0
        await client.close()
        return {
            "code": broker.code,
            "ok": True,
            "handshake_ms": round(elapsed, 1),
            "session_key_bytes": key_bytes,
            "ws_url": broker.ws_url,
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 - report any failure to the UI
        try:
            await client.close()
        except Exception:  # noqa: BLE001
            pass
        return {
            "code": broker.code,
            "ok": False,
            "handshake_ms": round((perf_counter() - t0) * 1000, 1),
            "session_key_bytes": 0,
            "ws_url": broker.ws_url,
            "error": f"{type(exc).__name__}: {exc}",
        }
