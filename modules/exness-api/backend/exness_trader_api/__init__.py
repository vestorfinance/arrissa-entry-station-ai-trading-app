"""
exness_trader_api: the official Exness Trader API, as a self-contained Python package.

Self-contained on purpose: nothing in here imports the application it ships in.
Copy this directory into any project, install `requests`, `cryptography` and
`websockets`, and it works the same. See README.md.

    from exness_trader_api import TraderClient, TicksStream, EventsStream

    c = TraderClient(api_key, private_key, None, account_id)   # None: find the gateway
    c.account()                                   # signed read
    ack = c.open_position("EURUSD", "buy", "0.01")
    c.wait(ack)                                   # the final outcome, or an exception
"""
from .client import (TraderClient, GATEWAYS, TIMEFRAMES, UNSET, base_url, epoch, iso,
                     parse_leverage)
from .decimals import fmt_price, fmt_volume
from .errors import (ExnessApiError, AuthError, PermissionDenied, NotFound, RateLimited,
                     Unavailable, Blocked, BadRequest, TradeRejected, OutcomeUnknown, explain)
from .signing import Signer, load_signing_key, new_idempotency_key, public_key_spki_b64
from .stream import EventsStream, TicksStream, Pacing
from . import hmr, mcp, oauth

__version__ = "1.0.0"

__all__ = [
    "TraderClient", "GATEWAYS", "TIMEFRAMES", "UNSET", "base_url", "epoch", "iso", "parse_leverage",
    "fmt_price", "fmt_volume",
    "ExnessApiError", "AuthError", "PermissionDenied", "NotFound", "RateLimited",
    "Unavailable", "Blocked", "BadRequest", "TradeRejected", "OutcomeUnknown", "explain",
    "Signer", "load_signing_key", "new_idempotency_key", "public_key_spki_b64",
    "EventsStream", "TicksStream", "Pacing", "hmr", "mcp", "oauth",
]
