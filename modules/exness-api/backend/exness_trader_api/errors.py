"""
What can go wrong, as types a caller can branch on, and as sentences a person can act on.

Exness answers with a numeric `code` and a `<CATEGORY>_<REASON>` name. The code is
the primary signal; HTTP status only says which layer answered. So the classes
here are chosen from the code first and the status second.

Two failures look alike and are not:

* A synchronous error (before the 202 ACK): the request never became an operation.
* An asynchronous one (`transaction_event` / operation status `rejected` or
  `failed`): the operation existed and the broker said no. That is
  `TradeRejected`, and it carries the same code vocabulary.

`OutcomeUnknown` is the third and most important case for a trading system: the
request was sent and no final answer came back in time. It may or may not have
executed. Retrying blindly can double a position; the caller must reconcile
(snapshot or operation status) first, which is what the client's `wait()` does
before giving up.
"""
from __future__ import annotations

# The public codes, from the Trader API contract (PublicApiErrorCode).
CODES = {
    1: "SYSTEM_RATE_LIMIT", 2: "SYSTEM_TEMPORARY_UNAVAILABLE", 3: "SYSTEM_INTERNAL_ERROR",
    1000: "AUTH_INVALID_API_KEY", 1001: "AUTH_INVALID_SIGNATURE", 1002: "AUTH_PERMISSION_DENIED",
    2000: "ACCOUNT_NOT_FOUND", 2001: "ACCOUNT_DISABLED", 2002: "ACCOUNT_CLOSE_ONLY",
    3000: "REQUEST_INVALID", 3001: "REQUEST_INVALID_PARAMETERS", 3002: "REQUEST_INVALID_PRICE",
    3003: "REQUEST_INVALID_TIMEFRAME", 3004: "REQUEST_INVALID_TIME_RANGE",
    3005: "REQUEST_INVALID_COUNT", 3006: "REQUEST_INVALID_LIMIT", 3007: "REQUEST_INVALID_CURSOR",
    3008: "REQUEST_INVALID_PRICE_TYPE", 3009: "REQUEST_INVALID_FILTER_COMBINATION",
    3010: "REQUEST_UNSUPPORTED_MEDIA_TYPE", 3011: "REQUEST_METHOD_NOT_ALLOWED",
    3012: "REQUEST_ORDER_NOT_FOUND", 3013: "REQUEST_POSITION_NOT_FOUND",
    3014: "REQUEST_OPERATION_NOT_FOUND", 3015: "REQUEST_RATE_LIMIT",
    4000: "MARKET_INSTRUMENT_NOT_FOUND", 4001: "MARKET_TRADE_DISABLED", 4002: "MARKET_CLOSE_ONLY",
    4003: "MARKET_SESSION_CLOSED", 4004: "MARKET_NO_QUOTES",
    5000: "TRADING_RULE_INVALID_VOLUME", 5001: "TRADING_RULE_VOLUME_TOO_SMALL",
    5002: "TRADING_RULE_VOLUME_TOO_LARGE", 5003: "TRADING_RULE_INVALID_VOLUME_STEP",
    5004: "TRADING_RULE_INVALID_REMAINING_VOLUME", 5005: "TRADING_RULE_INVALID_PRICE_LEVELS",
    5006: "TRADING_RULE_INSUFFICIENT_MARGIN", 5007: "TRADING_RULE_MARGIN_LEVEL_TOO_LOW",
    5008: "TRADING_RULE_OPERATION_RESTRICTED", 5009: "TRADING_RULE_TOO_MANY_PENDING_ORDERS",
    5010: "TRADING_RULE_TOO_MANY_OPEN_POSITIONS",
    6000: "EXECUTION_REQUOTE", 6001: "EXECUTION_REJECTED",
}
NAMES = {v: k for k, v in CODES.items()}

# What each one means to the person whose order it was. Exness's names are
# accurate and unreadable; these say what to DO.
TEXT = {
    1: "Exness is throttling requests on this account right now. Wait a moment and try again.",
    2: "Exness's trading service is temporarily unavailable. Try again shortly.",
    3: "Exness had an internal error with this request. Try again shortly.",
    1000: "Exness does not recognise this API key. Check it in Key Management: it may have "
          "been revoked or expired.",
    1001: "Exness rejected the request signature. The private key does not belong to this "
          "API key, or this machine's clock is wrong.",
    1002: "This API key is not allowed to do that: the account is not on the key, the key is "
          "read-only, or this machine's IP is not on the key's allowed list.",
    2000: "Exness does not know this account on this key.",
    2001: "This account is disabled at Exness.",
    2002: "This account is in close-only mode: positions can be closed and orders cancelled, "
          "but nothing new can be opened.",
    3000: "Exness rejected the request as invalid.",
    3001: "Exness rejected one of the request's values.",
    3002: "The price is not valid for this instrument (check its decimal places).",
    3003: "That timeframe is not supported.",
    3004: "That time range is not allowed (too long, too old, or reversed).",
    3005: "That number of candles is not allowed.",
    3012: "That order is no longer pending.",
    3013: "That position is no longer open.",
    3014: "Exness no longer has a record of that operation (they keep them 24 hours).",
    3015: "This API key has used its request allowance for now. Slow down and try again.",
    4000: "This instrument is not available on this account.",
    4001: "Trading is disabled on this instrument.",
    4002: "This instrument is close-only right now.",
    4003: "The market for this instrument is closed.",
    4004: "There is no quote for this instrument right now.",
    5000: "That lot size is not allowed on this instrument.",
    5001: "That lot size is below this instrument's minimum.",
    5002: "That lot size is above this instrument's maximum.",
    5003: "That lot size does not fit this instrument's lot step.",
    5004: "That partial close would leave a volume the instrument does not allow.",
    5005: "The stop-loss or take-profit is on the wrong side of the price, or too close to it.",
    5006: "Not enough free margin to open this position.",
    5007: "The account's margin level is too low for this.",
    5008: "Exness does not allow this operation on this account or instrument right now.",
    5009: "This account has reached its limit of pending orders.",
    5010: "This account has reached its limit of open positions.",
    6000: "The price moved before the order was filled (requote). Try again.",
    6001: "Exness rejected the order at execution.",
}


def explain(code, name: str | None = None, fallback: str | None = None) -> str:
    try:
        c = int(code)
    except (TypeError, ValueError):
        c = NAMES.get(str(name or code or ""))
    if c in TEXT:
        return TEXT[c]
    label = CODES.get(c) or name or code
    return fallback or (f"Exness refused the request ({label})." if label else "Exness refused the request.")


class ExnessApiError(Exception):
    """Base class. `code` is the numeric public code when Exness sent one."""

    def __init__(self, message: str, *, status: int | None = None, code=None,
                 name: str | None = None, description: str | None = None,
                 retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        try:
            self.code = int(code) if code is not None else NAMES.get(name or "")
        except (TypeError, ValueError):
            self.code = NAMES.get(str(code))
        self.name = name or CODES.get(self.code)
        self.description = description
        self.retry_after = retry_after


class AuthError(ExnessApiError):
    """The key, signature or clock is wrong (401, codes 1000/1001)."""


class PermissionDenied(AuthError):
    """The key is valid but not allowed this (1002): wrong account, read-only key, IP list."""


class NotFound(ExnessApiError):
    """The account, order, position or instrument does not exist on this key."""


class RateLimited(ExnessApiError):
    """Too many requests (429, codes 1 and 3015). `retry_after` when Exness said."""


class Unavailable(ExnessApiError):
    """Exness could not be reached or said it is down (503, codes 2/3, network).

    `kind` names the network cause when there was one: 'dns', 'refused', 'timeout',
    'tls', 'reset', so a message can say whose problem it is."""

    def __init__(self, message: str, *, kind: str | None = None, **kw):
        super().__init__(message, **kw)
        self.kind = kind


class Blocked(ExnessApiError):
    """A 403 that is HTML or plain text: infrastructure in front of Exness (a firewall,
    a region block) refused the request before the API saw it."""


class BadRequest(ExnessApiError):
    """The request itself was refused (400 with a 3xxx code)."""


class TradeRejected(ExnessApiError):
    """The operation was accepted (202) and then rejected or failed at the broker."""

    def __init__(self, message: str, *, operation_id=None, status_text=None, **kw):
        super().__init__(message, **kw)
        self.operation_id = operation_id
        self.status_text = status_text       # 'rejected' | 'failed'


class OutcomeUnknown(ExnessApiError):
    """Sent, acknowledged, and no final answer in time. It may have executed."""

    def __init__(self, message: str, *, operation_id=None, client_request_id=None, **kw):
        super().__init__(message, **kw)
        self.operation_id = operation_id
        self.client_request_id = client_request_id


def from_response(status: int, body, headers=None) -> ExnessApiError:
    """The right exception for an HTTP error response."""
    retry = None
    if headers:
        ra = headers.get("Retry-After") or headers.get("retry-after")
        try:
            retry = float(ra) if ra is not None else None
        except ValueError:
            retry = None
    if not isinstance(body, dict):
        text = str(body or "").strip()
        if status == 403:
            return Blocked("Something in front of Exness refused this request (HTTP 403, not "
                           "from the API itself): a firewall or region block on this server's "
                           "address, or the wrong host.", status=status, description=text[:300])
        if status == 429:
            return RateLimited(TEXT[3015], status=status, retry_after=retry)
        if status in (502, 503, 504):
            return Unavailable(TEXT[2], status=status, description=text[:300])
        return ExnessApiError(f"Exness answered HTTP {status}.", status=status,
                              description=text[:300])
    code = body.get("code")
    name = body.get("error_message")
    desc = body.get("description")
    if retry is None:
        try:
            retry = float(body["retry_after"]) if body.get("retry_after") is not None else None
        except (TypeError, ValueError):
            retry = None
    try:
        c = int(code) if code is not None else NAMES.get(name or "")
    except (TypeError, ValueError):
        c = NAMES.get(str(name or ""))
    msg = explain(c, name)
    kw = dict(status=status, code=c, name=name, description=desc, retry_after=retry)
    if c == 1002:
        return PermissionDenied(msg, **kw)
    if c in (1000, 1001) or status == 401:
        return AuthError(msg, **kw)
    if c in (1, 3015) or status == 429:
        return RateLimited(msg, **kw)
    if c in (2, 3) or status in (500, 502, 503, 504):
        return Unavailable(msg, **kw)
    if c in (2000, 3012, 3013, 3014, 4000) or status == 404:
        return NotFound(msg, **kw)
    if status == 403:
        return PermissionDenied(msg, **kw)
    if status == 400:
        return BadRequest(msg, **kw)
    return ExnessApiError(msg, **kw)
