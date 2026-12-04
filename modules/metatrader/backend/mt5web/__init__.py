"""mt5web — a broker-agnostic client for the MetaTrader 5 web terminal protocol.

The wire protocol (AES-CBC transport, cmd-0 key handshake, cmd-28 login, the
tag/value serializer) is identical across brokers. Only a handful of variables
differ per broker — the WebSocket host, the login url, and the static crypto
key — and those live in a SQLite table (see :mod:`mt5web.config`).
"""

from .auth import LoginResult
from .client import MT5Error, MT5WebClient, TradeRejected
from .config import Broker, BrokerStore
from .trade import (
    Filling,
    TradeAction,
    TradeRequest,
    TradeResult,
    TradeType,
    lots_to_volume,
    volume_to_lots,
)

__all__ = [
    "MT5WebClient",
    "MT5Error",
    "TradeRejected",
    "Broker",
    "BrokerStore",
    "LoginResult",
    "TradeType",
    "TradeAction",
    "Filling",
    "TradeRequest",
    "TradeResult",
    "lots_to_volume",
    "volume_to_lots",
]
