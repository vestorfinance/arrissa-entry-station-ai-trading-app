"""Client for Arrissa Pay, the central payment service.

Entry Station holds no payment-provider keys and never appears in the provider's
records. It asks Arrissa Pay to collect an amount, quoting its own `es_...`
reference, and is told the outcome on a signed callback. Everything the provider
sees belongs to Arrissa Pay: the reference, the plan, the return URL.

Replaces `paystack.py` for anything to do with taking money. The provider name
deliberately does not appear in this module's interface, so swapping or adding a
provider later is a change inside the pay service, not here.

Requests are signed:

    canonical = METHOD \\n PATH \\n TIMESTAMP \\n NONCE \\n sha256hex(body)
    X-ATP-Signature = hex(HMAC_SHA256(signing secret, canonical))

PATH excludes the query string, so a GET's filters are not covered by the
signature. That is deliberate and safe: the app is identified by its key, and
the only thing a filter can reach is the app's own data.

ARRISSA_PAY_URL may be an internal address (http://127.0.0.1:PORT) when the pay
service runs on the same host: this traffic carries the amount and never needs to
leave the machine. The checkout URL handed back is always the public one, because
the pay service builds it from its own PUBLIC_URL rather than from the request.
"""
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

import config

TIMEOUT = 15


class PayError(RuntimeError):
    """A call to the pay service failed.

    Carries the HTTP status so the caller can tell "we sent something wrong",
    which is a bug here and a 4xx, from "the service is down", which is an
    outage and a 5xx. Sniffing the status back out of the message text is how
    that distinction gets quietly lost.

    `status` is 0 when the service could not be reached at all.
    """

    def __init__(self, message: str, status: int = 0, detail: str = ""):
        super().__init__(message)
        self.status = status
        self.detail = detail

    @property
    def is_our_fault(self) -> bool:
        """True when the pay service rejected the request rather than failing."""
        return 400 <= self.status < 500


def configured() -> bool:
    """Whether this instance can talk to the pay service at all."""
    return bool(config.ARRISSA_PAY_URL and config.ARRISSA_PAY_APP_KEY
                and config.ARRISSA_PAY_SIGNING_SECRET)


def _headers(method: str, path: str, body: bytes) -> dict:
    ts = str(int(time.time()))
    nonce = secrets.token_hex(16)
    canonical = "\n".join([
        method.upper(), path, ts, nonce, hashlib.sha256(body).hexdigest(),
    ])
    sig = hmac.new(config.ARRISSA_PAY_SIGNING_SECRET.encode(),
                   canonical.encode(), hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        # Named explicitly: urllib's default is "Python-urllib/3.x", which a WAF
        # in front of the pay service blocks outright (Cloudflare 1010), and the
        # failure surfaces as an unexplained 403 on a perfectly good request.
        "User-Agent": "EntryStation/1.0 (arrissa-pay client)",
        "X-ATP-Key": config.ARRISSA_PAY_APP_KEY,
        "X-ATP-Timestamp": ts,
        "X-ATP-Nonce": nonce,
        "X-ATP-Signature": sig,
    }


def _call(method: str, path: str, payload=None, extra_headers=None):
    body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    # The signature covers the path without the query string (see module docstring).
    sign_path = path.split("?")[0]
    headers = _headers(method, sign_path, body)
    headers.update(extra_headers or {})

    req = urllib.request.Request(
        config.ARRISSA_PAY_URL.rstrip("/") + path,
        data=body if payload is not None else None,
        headers=headers,
        method=method.upper(),
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:300]
        raise PayError(f"arrissa-pay {method} {sign_path}: {e.code} {detail}",
                       status=e.code, detail=detail) from e
    except urllib.error.URLError as e:
        raise PayError(f"arrissa-pay unreachable: {e.reason}", status=0) from e


def create_intent(*, app_reference, amount_zar, kind, email, return_url,
                  interval=None, idempotency_key=None,
                  description=None, product_code=None, amount_usd=None,
                  recurring_amount_zar=None, recurring_amount_usd=None) -> dict:
    """Ask for a payment and get back the URL to send the customer to.

    `amount_zar` is in whole Rand, as the rest of this codebase holds prices; the
    pay service works in cents, so the one conversion lives here. Rounding is
    explicit because a rounding bug in this function is a wrong charge.

    `amount_usd`, when given, is the original hard-currency price. Arrissa Pay
    offers Payoneer as the primary method and collects THIS amount in US dollars,
    while Paystack still collects `amount_zar` in Rand. The dollar figure is the
    canonical catalogue price (prices here are quoted in USD and converted to ZAR
    for the local card rail), so Payoneer charges what the product actually costs
    rather than a figure that drifts with the exchange rate. Omit it and only the
    Rand method is offered.

    `recurring_amount_zar` / `recurring_amount_usd` are for a subscription whose
    first period is priced differently from its renewals (an upgrade, with what
    the buyer already paid taken off the first year). The amounts above are what
    is charged NOW; these are what every renewal charges. The pay service wants
    both whenever Payoneer is offered, so `recurring_amount_usd` goes with
    `amount_usd`, and it refuses a pair that does not match up.
    """
    amount_minor = int(round(float(amount_zar) * 100))
    # `description` and `product_code` are for Arrissa Pay's own records and its
    # own checkout page. They are NOT forwarded to the payment provider — that
    # is the whole reason this service sits in the middle. Without them the
    # dashboard can show a price and a reference but not what was sold, which
    # makes a payment impossible to reconcile against an order.
    payload = {
        "app_reference": app_reference,
        "kind": "subscription" if kind == "subscription" else "one_off",
        "amount_minor": amount_minor,
        "currency": "ZAR",
        "customer_email": email,
        "return_url": return_url,
    }
    if amount_usd is not None:
        # In cents, same as amount_minor. Guarded here so a zero or negative
        # price never reaches the pay service as a "valid" Payoneer amount.
        usd_minor = int(round(float(amount_usd) * 100))
        if usd_minor > 0:
            payload["payoneer_amount_minor"] = usd_minor
            payload["payoneer_currency"] = "USD"
    if description:
        payload["description"] = str(description)[:200]
    if product_code:
        payload["product_code"] = str(product_code)[:80]
    if payload["kind"] == "subscription":
        # monthly or annually; the pay service names the plan neutrally from the
        # price and interval, so nothing about the tier reaches the provider.
        payload["interval"] = "monthly" if (interval or "monthly") == "monthly" else "annually"
        if recurring_amount_zar is not None:
            payload["recurring_amount_minor"] = int(round(float(recurring_amount_zar) * 100))
            if "payoneer_amount_minor" in payload:
                if recurring_amount_usd is None:
                    raise ValueError("a renewal price in USD is needed when Payoneer is offered")
                payload["recurring_payoneer_amount_minor"] = int(round(float(recurring_amount_usd) * 100))

    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    out = _call("POST", "/v1/intents", payload, headers)
    want = payload.get("recurring_amount_minor")
    if want and want != amount_minor and not out.get("replayed") \
            and out.get("recurring_amount_minor") != want:
        # A pay service that does not know the field ignores it, and the buyer
        # would then renew at the first-year price for good. Refuse instead: the
        # checkout fails now, visibly, rather than undercharging every year.
        raise PayError("the pay service did not accept the renewal price", status=502)
    return out


def subscriptions_for(app_reference: str) -> list:
    """The pay service's subscriptions opened under one of our references."""
    out = _call("GET", f"/v1/subscriptions?app_reference={urllib.parse.quote(app_reference)}")
    return (out or {}).get("subscriptions", [])


def get_payment(reference: str):
    """The pull backstop: if a callback was lost, this still has the truth."""
    try:
        return _call("GET", f"/v1/payments/{reference}")
    except PayError as e:
        if e.status == 404:
            return None
        raise


def find_payments(app_reference: str) -> list:
    out = _call("GET", f"/v1/payments?app_reference={urllib.parse.quote(app_reference)}")
    return (out or {}).get("payments", [])


def cancel_subscription(subscription_id) -> dict:
    return _call("POST", f"/v1/subscriptions/{subscription_id}/cancel", {})


def verify_callback(raw: bytes, timestamp: str, signature: str) -> bool:
    """Checks a callback really came from the pay service.

    The timestamp is inside the signature and is also checked for age, so a
    captured callback cannot be replayed later. Idempotency on the event id is
    still required by the caller: a genuine callback can arrive twice.
    """
    if not (config.ARRISSA_PAY_CALLBACK_SECRET and timestamp and signature):
        return False
    try:
        if abs(int(time.time()) - int(timestamp)) > 300:
            return False
    except (TypeError, ValueError):
        return False
    want = hmac.new(config.ARRISSA_PAY_CALLBACK_SECRET.encode(),
                    f"{timestamp}\n{raw.decode()}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, str(signature))
