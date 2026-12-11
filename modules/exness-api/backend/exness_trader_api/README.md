# exness_trader_api

The official Exness Trader API as a self-contained Python package: request signing, the REST client, live streams, HMR periods, and the "Sign in with Exness" flow.

Nothing in this directory imports the application it ships in. To use it in another project, copy the `exness_trader_api/` folder and install:

```
pip install requests cryptography websockets
```

Python 3.10 or newer.

## What you need from Exness

In the Exness Personal Area, open **Key Management** and create an API key. Store three values:

| Value | Where it comes from |
|---|---|
| API key | Key Management. It starts with `exnsk-`. |
| Private key | Shown once when Exness generates the pair: 128 hex characters. If you generate your own Ed25519 pair, use the PKCS#8 PEM instead. |
| Account id | The trading account the key is allowed to use. |

The gateway host is found for you. Pass `None` and the client asks the hosts
Exness publishes (`GATEWAYS`) in turn, passing over any that cannot be reached or
that something in front of Exness blocks, and keeps the one that answered
(`c.gateway`). Pass a host, or a list, only to try those first.

The key's scope decides what it can do:

- **Trading, Full access** can trade, and is tied to exactly one account.
- **Trading, Read-only** can read, and can cover up to 10 accounts.

## REST

```python
from exness_trader_api import TraderClient, fmt_volume, fmt_price

c = TraderClient(API_KEY, PRIVATE_KEY, None, ACCOUNT_ID)

c.account()                    # currency, leverage, status
c.instruments()                # names
cond = c.conditions("XAUUSD")  # digits, volume min/max/step, sessions
c.snapshot()                   # open orders, open positions, balance/equity/used margin
c.candles_back("XAUUSD", "M15", 500)

vol = fmt_volume(0.013, cond["volume_step"], cond["volume_min"], cond["volume_max"])
ack = c.open_position("XAUUSD", "buy", vol,
                      stop_loss=fmt_price(2310.5, cond["point_digits"]))
result = c.wait(ack)           # {"ok": True, ...}, or raises TradeRejected / OutcomeUnknown
```

How it behaves:

- **Access Point.** The client discovers the account's Access Point once and caches it. Pass `on_access_point=` to persist it, because discovery is rate-limited.
- **Rate limits.** The client reads the account's limits once and meters its own requests against them, so it slows itself down instead of earning a 429.
- **Writes.** Every write uses an idempotency key. A write whose connection drops is sent again with the same key, which Exness treats as the same request, never a second one.
- **Results.** `wait()` never guesses. A write either finishes or raises `OutcomeUnknown`, which means "check the open positions before sending it again".

## Streams

```python
from exness_trader_api import TicksStream, EventsStream

ev = EventsStream(c, hmr_instruments=["XAUUSD"]).start()
tk = TicksStream(c, at_stake=ev.at_stake).start()

tk.get("EURUSD", wait=3)       # {"bid", "ask", "time", "at"}
ev.state()                     # positions, orders, account_state, kept current
c.wait(ack, events=ev)         # resolves from the transaction_event, fast
```

Both streams share one background event loop thread.

- **Reconnecting.** After a drop, a stream reconnects on its own, subscribes again and rebuilds from the fresh snapshot. Exness offers no replay, so that is the only correct recovery.
- **Pacing.** The wait between attempts starts at 5 s and doubles to 120 s. While the account has a position or an order open, it is never more than 10 s. Only one attempt runs at a time per stream. Pass `Pacing(first, maximum, at_stake)` to change these.

## HMR

```python
from exness_trader_api import hmr
hmr.cap(ev.hmr.values(), "XAUUSD")   # the leverage cap in force now, or None
hmr.window(period)                   # (start, end) epoch seconds, weekly periods included
```

## Sign in with Exness (read-only)

Exness's OAuth server supports dynamic client registration and PKCE. Exness grants it **read-only** trading access through Exness MCP: account information, positions and orders.

Use it to learn which accounts a person has without asking them to type the numbers. Trading still needs an API key.

```python
from exness_trader_api import oauth, mcp

reg = oauth.register_client(REDIRECT_URI, "My app")
verifier, challenge = oauth.pkce_pair()
url = oauth.authorize_url(reg["client_id"], REDIRECT_URI, STATE, challenge)
# ... the user signs in, Exness redirects to REDIRECT_URI?code=...&state=...
tokens = oauth.exchange_code(reg["client_id"], code, REDIRECT_URI, verifier)

m = mcp.McpClient(tokens["access_token"]); m.initialize()
name = mcp.accounts_tool(m.tools())
accounts = mcp.find_accounts(mcp.json_of(m.call(name)))
```

## Errors

Every failure is one of the types in `errors`.

| Error | Meaning |
|---|---|
| `AuthError`, `PermissionDenied` | The key, the signature, the account or the IP list is wrong. |
| `RateLimited` | Too many requests. Carries `retry_after` when Exness gave one. |
| `Unavailable` | Exness is down or unreachable. Its `kind` is `dns`, `refused`, `timeout`, `tls` or `reset`. |
| `Blocked` | Something in front of the API refused the request. |
| `TradeRejected` | The broker said no to an accepted operation. |
| `OutcomeUnknown` | No final answer came back in time. |

Each error message is a sentence a person can act on. `explain(code)` gives the same text for a bare code.

## Tests

`tests/` in the module directory runs offline against Exness's published signing test vector and a fake server.
