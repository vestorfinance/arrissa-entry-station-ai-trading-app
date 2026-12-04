# Bond-yield fetcher

Fetches **government bond yields** (US treasuries, German Bunds, UK Gilts, JGBs,
plus the main 10-year cash yields and rate futures) from
[Investing.com](https://www.investing.com/rates-bonds/) and tags each one with the
**tradable symbols it moves**, so a consumer can ask *"which yields drive GBPUSD?"*
and get the UK gilt (GBP leg) and US treasury (USD leg) — the rate differential
that actually moves the pair.

## How it works

Data comes from Investing.com's unauthenticated JSON API:

```
GET https://api.investing.com/api/financialdata/{pid}/historical/chart/
        ?interval={P1D|PT1H|PT5M|PT1M}&pointscount={60|70|…|160}
→ {"data": [[ts_ms, open, high, low, close, volume, _], …]}
```

The last bar's **close is the near-live yield**. The numeric `pid` is stable, so
this never breaks when the site changes its HTML. The `pid → name` map is scraped
from `/rates-bonds/` at most once a week; the rest of the time only the API is
hit. Cloudflare fronts the site, so every request goes through
[`curl_cffi`](https://github.com/lexiforest/curl_cffi) impersonating Chrome.

Each instrument is classified from its name alone into **(country, currency,
tenor, kind)** — e.g. `"United Kingdom 10-Year"` → `GBP / 10Y / govbond` — and
mapped to the liquid instruments its rates move. See `bond_yields.py`
(`classify`, `instrument_currencies`, `bonds_for_instrument`).

## Layout

| File | Role |
|------|------|
| `bond_yields.py` | Reusable core: fetch + classify + yield→symbol mapping + `fetch_snapshot()`. Imported by the backend. |
| `bonds-yields-service.py` | Standalone daemon: seeds a JSON store, then polls every 60–120s on trading days. |

The backend runs its own copy of the fetcher against Postgres
(`backend/bonds.py`, started on app boot) and serves it at `/api/v1/bonds`. This
standalone service is for running the fetcher on its own (or writing the JSON
store for other tools).

## Lookback

History is capped at **30 recent bars** per yield — the API's `lookback` limit.
With the default daily (`P1D`) interval that's ~6 weeks of yield trend, and the
forming last bar tracks the near-live yield.

## Usage

```bash
pip install -r requirements.txt

python bonds-yields-service.py                 # run the daemon
python bonds-yields-service.py --once          # one pass, then exit (cron-friendly)
python bonds-yields-service.py --interval PT1H # hourly bars instead of daily
python bonds-yields-service.py --force-scrape  # refresh the pid→name map now

# quick check of the classifier + mapping:
python bond_yields.py                # dump all yields
python bond_yields.py GBPUSD         # only the yields that move GBPUSD
```
