# Myfxbook sentiment fetcher

Fetches the [Myfxbook Community Outlook](https://www.myfxbook.com/community/outlook) —
what share of retail traders are long vs short each instrument, commonly read as
a contrarian signal.

## Two data paths

| Source | Needs login | Symbols | Extras |
| --- | --- | --- | --- |
| **API** — `/api/get-community-outlook.json` | yes (free account) | ~187, incl. indices, BTC/ETH, oil, gas | volumes, open position counts |
| **HTML** — scrapes `/community/outlook` | no | ~72, FX + metals only | popularity %, live price, distance in pips |

`fetch_sentiment()` picks the API when credentials exist and falls back to the
HTML scraper otherwise. Both go through [`curl_cffi`](https://github.com/lexiforest/curl_cffi)
impersonating Chrome — Myfxbook sits behind Cloudflare. The API session token is
cached in `.myfxbook_session` and silently re-minted when it expires.

**To get crypto, indices and energy sentiment you need the API path.** Create a
`.env` beside this script:

```
MYFXBOOK_EMAIL=you@example.com
MYFXBOOK_PASSWORD=yourpassword
```

The backend's allow-list already covers those instruments, so they start being
saved the moment credentials exist — no code change needed.

## Usage

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

.venv/bin/python3 myfxbook_sentiment.py                 # API if creds, else HTML
.venv/bin/python3 myfxbook_sentiment.py --source html   # force the scraper
.venv/bin/python3 myfxbook_sentiment.py --out sentiment.json
```

## In the backend

`backend/sentiment.py` imports this module and runs it on a **jittered 10–30s**
loop, keeping **one row per symbol in the `sentiment` table, overwritten in
place** — this is a live gauge, not a time series, so the table never grows.
Instruments we wouldn't trade (exotics like USDCZK/ZARJPY, XAU crosses,
palladium/platinum, Scandi crosses) are filtered out before the write, so they
never reach the database.

| Endpoint | What it returns |
| --- | --- |
| `GET /api/v1/sentiment` | Every tracked instrument — **503 if the newest row is over 60s old** |
| `GET /api/v1/sentiment?symbol=gold` | One instrument (or a comma-separated list); `gold`, `xauusd`, `XAU/USD` all resolve |
| `GET /api/v1/sentiment?category=major` | By group: `major`, `cross`, `metal`, `energy`, `crypto`, `index` |
| `GET /api/v1/sentiment?bias=short` | Only what the crowd is long / short / mixed on |
| `GET /api/v1/sentiment?min_positions=1000` | Only symbols with real depth behind the percentages |
| `GET /api/v1/sentiment/symbols` | The tracked universe, with categories |
| `GET /api/v1/sentiment/status` | Fetcher health: last overwrite, symbols held, last error |

Reads **never** trigger a fetch — they serve whatever the fetcher last saved.

## Notes / caveats

- Prices in the HTML table are comma-grouped (`4,285.68`), which is why `_num`
  strips commas — matching digits alone silently yields `4.0` for gold.
- The HTML path exposes no volumes or position counts; those fields are simply
  absent from the API response rather than sent as null.
- Be reasonable with polling. 10–30s is already faster than the crowd's
  positioning meaningfully changes.
- **Depth varies wildly.** XAUUSD rests on ~17,000 open positions and BTCUSD on
  ~2,500, but the index rows often have 1–8 — "GER30 100% long" can be a single
  trade. `total_positions` is returned for exactly this reason; use
  `min_positions` when the number needs to mean something. Symbols with no
  positioning at all (SP500, EURO50 today) are never saved.
