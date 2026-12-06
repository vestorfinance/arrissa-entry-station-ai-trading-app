# CME FedWatch fetcher

Fetches the [CME FedWatch Tool](https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html)
— the market-implied probabilities of the Fed cutting, holding or hiking at the
next FOMC meeting, derived from Fed Funds futures.

## How it works

The FedWatch Tool on cmegroup.com is an embedded **QuikStrike** (ASP.NET) view
hosted at `cmegroup-tools.quikstrike.net`. Reverse-engineered from the site's
HAR, the flow is two requests:

1. `GET QuikStrikeTools.aspx` **with a `cmegroup.com` Referer** (QuikStrike's
   access control denies anything else) → a "Loading View…" shim that mints a
   session (`qsid` + `insid`) through a forms-auth redirect.
2. `GET QuikStrikeView.aspx?…&insid=…&qsid=…` → the rendered page whose HTML
   holds the probability table for the **next** FOMC meeting.

Both go through [`curl_cffi`](https://github.com/lexiforest/curl_cffi)
impersonating Chrome, so the TLS fingerprint passes the bot checks. The whole
bootstrap is retried — QuikStrike often errors once before the session is ready.

Only the nearest meeting's full table renders on load; later meetings need
ASP.NET `__doPostBack` round-trips, so they appear under `meetings` (dates only).

## Output

```json
{
  "source": "cme_fedwatch",
  "as_of": "23 Jul 2026 04:02:38",
  "current_target_rate_bps": "350-375",
  "next_meeting": "29 Jul26",
  "meetings": ["29 Jul26", "16 Sep26", "…"],
  "probability_columns": ["now", "1_day|22 Jul 2026", "1_week|16 Jul 2026", "1_month|23 Jun 2026"],
  "summary": { "ease": 0.0, "no_change": 66.3, "hike": 33.7 },
  "distribution": [
    { "target_rate_bps": "350-375", "is_current": true, "now": 66.3, "1_day|22 Jul 2026": 65.8 }
  ]
}
```

`as_of` is CME's own stamp, in **Central Time**, and only moves when CME
recomputes — it is not the fetch time.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Usage

```bash
# Print the current probabilities
.venv/bin/python3 fedwatch.py

# …and save the raw JSON
.venv/bin/python3 fedwatch.py --out fedwatch.json
```

## In the backend

`backend/fed.py` imports this module and runs it on a **jittered 60–120s** loop,
saving every snapshot into the `fedwatch_snapshots` table. The API exposes them:

| Endpoint | What it returns |
| --- | --- |
| `GET /api/v1/fedwatch` | The freshest snapshot — **503 if it's over 5 minutes old**, since that means fetching has stopped working |
| `GET /api/v1/fedwatch?at=2026-07-23T14:30:00Z` | The state as at that moment (newest snapshot at or before it) |
| `GET /api/v1/fedwatch/history?hours=6` | Headline probabilities over a window, newest first |
| `GET /api/v1/fedwatch/status` | Fetcher health: last save, counts, last error |

Freshness is judged on our `fetched_at`, never on CME's `as_of`.

## Notes / caveats

- **Be gentle.** 60–120s is already far faster than CME recomputes; don't tighten it.
- If QuikStrike starts denying access, check the `Referer` first — it is the
  load-bearing header — then bump the `impersonate=` target to a newer Chrome.
- Parsing is HTML-regex based against a rendered ASP.NET page; a CME redesign
  will break it. `fetch_view_html` fails loudly when the probability table is
  missing rather than returning a half-parsed snapshot.
