"""WebSocket transport with an optional browser-impersonating backend.

Most brokers accept a plain WebSocket client (``websockets``). Some (e.g.
FxPro) sit behind Cloudflare Bot Management, which 403s any client whose TLS /
HTTP fingerprint isn't a real browser. For those, ``curl_cffi`` opens the same
socket while impersonating Chrome's fingerprint, sailing past the bot check.

Both backends expose the same tiny async interface used by the client:
    await t.send(data: bytes)
    data = await t.recv()          # one complete binary message
    await t.close()
and raise :class:`TransportClosed` when the socket is gone.
"""

from __future__ import annotations

import asyncio
import pathlib
import ssl
import tempfile

import websockets
from websockets.exceptions import ConnectionClosed, WebSocketException

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36"
)

# Some broker gateways serve an incomplete certificate chain (leaf only, missing
# an intermediate). Browsers fetch the missing cert via the AIA extension;
# Python/curl_cffi do not, so verification fails. We bundle the well-known
# public intermediates in certs/extra_cas.pem and build a CA bundle that appends
# them to the default trust store — completing the chain WITHOUT disabling
# verification (which would expose the credential-bearing login to MITM).
_EXTRA_CAS = pathlib.Path(__file__).resolve().parent / "certs" / "extra_cas.pem"


def _broker_proxy() -> str | None:
    """The proxy the owner chose for broker traffic, if any. A gateway's host cannot be listed in
    advance, so it is asked for by name. Outside the app (this package on its own) there is none."""
    try:
        import proxies
        return proxies.for_route("brokers")
    except Exception:
        return None
_ca_bundle_path: str | None = None


def ca_bundle() -> str:
    """Path to a CA bundle = default roots + our bundled intermediates. Built
    once and cached. Falls back to the default store if anything goes wrong."""
    global _ca_bundle_path
    if _ca_bundle_path:
        return _ca_bundle_path
    try:
        import certifi
        base = pathlib.Path(certifi.where()).read_bytes()
    except Exception:  # noqa: BLE001
        base = b""
        for p in ("/etc/ssl/certs/ca-certificates.crt",
                  "/etc/pki/tls/certs/ca-bundle.crt"):
            fp = pathlib.Path(p)
            if fp.exists():
                base = fp.read_bytes()
                break
    extra = _EXTRA_CAS.read_bytes() if _EXTRA_CAS.exists() else b""
    out = pathlib.Path(tempfile.gettempdir()) / "mt5web_ca_bundle.pem"
    out.write_bytes(base + b"\n" + extra)
    _ca_bundle_path = str(out)
    return _ca_bundle_path


def ssl_context() -> ssl.SSLContext:
    """Default-secure TLS context that also trusts our bundled intermediates."""
    try:
        return ssl.create_default_context(cafile=ca_bundle())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


class TransportClosed(Exception):
    """The underlying socket has closed or errored."""


class WebsocketsTransport:
    """Default transport backed by the ``websockets`` library."""

    def __init__(self, ws) -> None:
        self._ws = ws

    @classmethod
    async def connect(cls, broker, *, open_timeout: float) -> "WebsocketsTransport":
        ws = await websockets.connect(
            broker.ws_url,
            origin=broker.ws_origin,
            user_agent_header=USER_AGENT,
            open_timeout=open_timeout,
            max_size=None,
            ping_interval=None,   # gateway uses app-level cmd-51 heartbeats
            ssl=ssl_context() if broker.ws_url.startswith("wss") else None,
            proxy=_broker_proxy() or True,     # True: the environment's, as before
        )
        return cls(ws)

    async def send(self, data: bytes) -> None:
        try:
            await self._ws.send(data)
        except (ConnectionClosed, WebSocketException) as exc:
            raise TransportClosed(str(exc)) from exc

    async def recv(self) -> bytes:
        try:
            return await self._ws.recv()
        except (ConnectionClosed, WebSocketException) as exc:
            raise TransportClosed(str(exc)) from exc

    async def close(self) -> None:
        try:
            await self._ws.close()
        except Exception:  # noqa: BLE001
            pass


class CurlCffiTransport:
    """Transport that impersonates a browser TLS fingerprint via curl_cffi,
    to get through Cloudflare bot protection."""

    def __init__(self, session, ws) -> None:
        self._session = session
        self._ws = ws
        # libcurl's WS handle is not safe for concurrent sends; serialise them
        self._send_lock = asyncio.Lock()

    @classmethod
    async def connect(cls, broker, *, open_timeout: float,
                      impersonate: str) -> "CurlCffiTransport":
        from curl_cffi import requests as cr

        session = cr.AsyncSession()
        try:
            ws = await session.ws_connect(
                broker.ws_url,
                impersonate=impersonate,
                proxy=_broker_proxy(),
                headers={"Origin": broker.ws_origin, "User-Agent": USER_AGENT},
                timeout=open_timeout,
                verify=ca_bundle(),   # complete chains for gateways that omit intermediates
                # replies can be big (a busy account's deal history passed 4 MB): the 4 MiB
                # default closed the session on such a reply, every time it was requested
                max_message_size=64 * 1024 * 1024,
            )
        except Exception:
            await session.close()
            raise
        return cls(session, ws)

    async def send(self, data: bytes) -> None:
        # any I/O failure (CurlError broken pipe, WS closed, OSError, ...) means
        # the socket is gone -> surface as TransportClosed so the pool reconnects
        try:
            async with self._send_lock:
                await self._ws.send_bytes(data)
        except Exception as exc:  # noqa: BLE001
            raise TransportClosed(str(exc)) from exc

    async def recv(self) -> bytes:
        try:
            msg = await self._ws.recv()
        except Exception as exc:  # noqa: BLE001
            raise TransportClosed(str(exc)) from exc
        # curl_cffi returns (payload, frame); older builds may return bytes
        return msg[0] if isinstance(msg, tuple) else msg

    async def close(self) -> None:
        try:
            await self._ws.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            await self._session.close()
        except Exception:  # noqa: BLE001
            pass


async def open_transport(broker, *, open_timeout: float):
    """Pick the transport for a broker: curl_cffi if it declares ``impersonate``."""
    impersonate = (getattr(broker, "impersonate", "") or "").strip()
    if impersonate:
        return await CurlCffiTransport.connect(
            broker, open_timeout=open_timeout, impersonate=impersonate)
    return await WebsocketsTransport.connect(broker, open_timeout=open_timeout)
