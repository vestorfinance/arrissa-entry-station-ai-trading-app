#!/usr/bin/env python3
"""Bond-yield fetch + classification core (Investing.com government bonds).

Reusable module: the standalone daemon (bonds-yields-service.py) and the backend
integration (backend/bonds.py) both import from here, exactly as fed.py imports
fed-watch-data-fetcher/fedwatch.py.

What it does
------------
* Pulls near-live yields from Investing.com's unauthenticated JSON API (stable
  numeric pids, so it never breaks when the site's HTML changes).
* Classifies each instrument into (country, currency, tenor, kind) purely from its
  name: "United Kingdom 10-Year" → GBP / 10Y / govbond.
* Maps every yield to the tradable symbols it MOVES, so a caller can ask "which
  yields affect GBPUSD?" and get UK gilts (GBP leg) + US treasuries (USD leg),
  the yield differential that actually drives the pair. See instrument_currencies()
  and bonds_for_instrument().

The API returns {"data": [[ts_ms, o, h, l, c, vol, _], ...]}; the last bar's close
is the near-live yield. Cloudflare fronts the site, so every request goes through
curl_cffi impersonating Chrome.
"""
from __future__ import annotations

import datetime as dt
import re
import time
import os
from concurrent.futures import ThreadPoolExecutor

from curl_cffi import requests

# ---------------------------------------------------------------------------
# Endpoints / fetch tuning
# ---------------------------------------------------------------------------
BONDS_URL = "https://www.investing.com/rates-bonds/"
API = "https://api.investing.com/api/financialdata/{pid}/historical/chart/"

# Investing.com hard-blocks (HTTP 403) datacenter/VPS IPs. On such a host set
# BONDS_PROXY (or the standard HTTPS_PROXY) to a residential/other proxy and every
# request below routes through it. Unset ⇒ direct (works from residential IPs).
_PROXY = os.environ.get("BONDS_PROXY") or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
_PROXIES = {"http": _PROXY, "https": _PROXY} if _PROXY else None

# The API only accepts these exact pointscount values; anything else 500s.
ALLOWED_POINTS = (60, 70, 90, 110, 120, 140, 160)
# Finest-to-coarsest granularities; thin instruments (some futures) lack fine bars.
INTERVAL_FALLBACK = ("P1D", "PT1H", "PT5M", "PT1M")
MAX_WORKERS = 8

HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-GB,en;q=0.9",
    "referer": "https://www.investing.com/",
    "origin": "https://www.investing.com",
}
PAGE_HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "en-GB,en;q=0.9",
    "referer": "https://www.investing.com/",
}

# Fallback pid->name map used on the very first run if the scrape fails. These
# numeric ids are stable on Investing.com, so this keeps working on its own.
DEFAULT_BONDS = {
    "23706": "United States 30-Year", "23705": "United States 10-Year",
    "23703": "United States 5-Year", "23701": "United States 2-Year",
    "25275": "Canada 10-Year", "24029": "Brazil 10-Year",
    "23693": "Germany 10-Year", "23778": "France 10-Year",
    "23673": "United Kingdom 10-Year", "23806": "Spain 10-Year",
    "23738": "Italy 10-Year", "23901": "Japan 10-Year",
    "23878": "Australia 10-Year", "23917": "Hong Kong 10-Year",
    "8880": "US 10 Year T-Note Futures", "8907": "US 30 Year T-Bond Futures",
    "8895": "Euro Bund Futures", "8886": "UK Gilt Futures",
    "8986": "Japan Government Bond Futures",
}

_ROW_RE = re.compile(r'<tr[^>]*id="pair_(\d+)"[^>]*>(.*?)</tr>', re.S)
_NAME_RE = re.compile(r'data-name="([^"]+)"')


# ---------------------------------------------------------------------------
# Classification: name -> (country, currency, tenor, kind)
# ---------------------------------------------------------------------------
# Country / issuer keyword -> the currency whose rates this yield reflects.
_COUNTRY_CCY = {
    "united states": "USD", "canada": "CAD", "brazil": "BRL", "germany": "EUR",
    "france": "EUR", "spain": "EUR", "italy": "EUR", "netherlands": "EUR",
    "united kingdom": "GBP", "japan": "JPY", "australia": "AUD",
    "hong kong": "HKD", "china": "CNH", "india": "INR", "switzerland": "CHF",
    "new zealand": "NZD", "mexico": "MXN", "singapore": "SGD",
    "south africa": "ZAR", "euro": "EUR",
}
# Futures whose name has no full country, matched by contract keyword.
_FUTURE_CCY = [
    ("t-note", "USD"), ("t-bond", "USD"), ("t-bill", "USD"), ("ultra", "USD"),
    ("bund", "EUR"), ("bobl", "EUR"), ("schatz", "EUR"), ("buxl", "EUR"),
    ("gilt", "GBP"), ("jgb", "JPY"),
]
_FUTURE_WORDS = ("futures", "t-note", "t-bond", "t-bill", "bund", "bobl",
                 "schatz", "buxl", "gilt", "jgb")
# Default tenor for futures that don't print a year in their name.
_FUTURE_TENOR = [("t-bond", "30Y"), ("ultra", "30Y"), ("buxl", "30Y"),
                 ("t-note", "10Y"), ("bund", "10Y"), ("gilt", "10Y"),
                 ("jgb", "10Y"), ("government bond", "10Y"),
                 ("bobl", "5Y"), ("schatz", "2Y")]

_YEAR_RE = re.compile(r"(\d+)\s*-?\s*year", re.I)
_MONTH_RE = re.compile(r"(\d+)\s*-?\s*month", re.I)


def classify(name: str) -> dict:
    """Derive (country, currency, tenor, kind) from an instrument name alone."""
    low = (name or "").lower()

    currency = None
    country = None
    for kw, ccy in _COUNTRY_CCY.items():
        if kw in low:
            currency, country = ccy, kw.title()
            break
    if currency is None:
        for kw, ccy in _FUTURE_CCY:
            if kw in low:
                currency = ccy
                break

    kind = "future" if any(w in low for w in _FUTURE_WORDS) else "govbond"

    tenor = None
    ym = _YEAR_RE.search(low)
    mm = _MONTH_RE.search(low)
    if ym:
        tenor = f"{int(ym.group(1))}Y"
    elif mm:
        tenor = f"{int(mm.group(1))}M"
    else:
        for kw, tn in _FUTURE_TENOR:
            if kw in low:
                tenor = tn
                break

    return {"country": country, "currency": currency, "tenor": tenor, "kind": kind}


# ---------------------------------------------------------------------------
# Yield -> tradable symbols it moves (the "strategic" mapping)
# ---------------------------------------------------------------------------
KNOWN_CCY = {"USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "ZAR", "SGD",
             "HKD", "CNH", "SEK", "NOK", "DKK", "PLN", "MXN", "TRY", "CNY", "INR",
             "BRL"}

# Per-currency, the liquid instruments its rates actually drive. Not exhaustive
# (the exotic FX tail is dropped), just the symbols where a yield move matters.
# This is what gets STORED as a yield's affected_symbols list.
CURRENCY_SYMBOLS = {
    # Crypto and energy sit here for the same reason gold does: they are priced in
    # dollars and re-priced by the US real yield, so a move in the curve moves them.
    "USD": ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD",
            "XAUUSD", "XAGUSD", "US500", "US30", "USTEC", "DXY",
            "BTCUSD", "ETHUSD", "XRPUSD", "SOLUSD", "USOIL", "UKOIL", "XNGUSD"],
    "EUR": ["EURUSD", "EURGBP", "EURJPY", "EURCHF", "EURAUD", "EURCAD", "EURNZD",
            "DE30", "FR40", "STOXX50"],
    "GBP": ["GBPUSD", "EURGBP", "GBPJPY", "GBPCHF", "GBPAUD", "GBPCAD", "UK100"],
    "JPY": ["USDJPY", "EURJPY", "GBPJPY", "AUDJPY", "CADJPY", "CHFJPY", "NZDJPY",
            "JP225"],
    "AUD": ["AUDUSD", "EURAUD", "GBPAUD", "AUDJPY", "AUDNZD", "AUDCAD", "AUDCHF",
            "AUS200"],
    "CAD": ["USDCAD", "EURCAD", "GBPCAD", "CADJPY", "AUDCAD", "CADCHF"],
    "CHF": ["USDCHF", "EURCHF", "GBPCHF", "CHFJPY", "AUDCHF", "CADCHF"],
    "NZD": ["NZDUSD", "EURNZD", "AUDNZD", "NZDJPY", "NZDCAD", "NZDCHF"],
    "HKD": ["HK50", "USDHKD"],
    "CNH": ["USDCNH"],
    "INR": ["USDINR", "IN50"],
    "BRL": ["USDBRL"],
    "MXN": ["USDMXN"],
    "ZAR": ["USDZAR", "ZARJPY"],
    "SGD": ["USDSGD"],
}

# Equity indices -> the currency whose home yields move them (rate sensitivity).
_INDEX_CCY = {
    "US500": "USD", "US30": "USD", "USTEC": "USD", "DXY": "USD",
    "DE30": "EUR", "FR40": "EUR", "STOXX50": "EUR", "IT40": "EUR",
    "UK100": "GBP", "JP225": "JPY", "AUS200": "AUD", "HK50": "HKD",
    "IN50": "INR",
}

# Friendly / broker-variant names -> the canonical symbol we reason about.
_ALIASES = {
    "GOLD": "XAUUSD", "XAU": "XAUUSD", "SILVER": "XAGUSD", "XAG": "XAGUSD",
    "SPX": "US500", "SPX500": "US500", "SP500": "US500", "US500X100": "US500",
    "DOW": "US30", "DJIA": "US30", "DJI30": "US30", "WS30": "US30", "US30X10": "US30",
    "NASDAQ": "USTEC", "NDX": "USTEC", "NAS100": "USTEC", "NDX100": "USTEC",
    "USTECX100": "USTEC", "US100": "USTEC",
    "DAX": "DE30", "DE40": "DE30", "GER30": "DE30", "GER40": "DE30",
    "FTSE": "UK100", "UKX": "UK100",
    "NIKKEI": "JP225", "JPN225": "JP225",
    "CAC": "FR40", "CAC40": "FR40",
    "ASX": "AUS200", "ASX200": "AUS200",
    "STOXX": "STOXX50", "EUSTX50": "STOXX50", "EU50": "STOXX50", "EURO50": "STOXX50",
    "HSI": "HK50", "HANGSENG": "HK50",
    "NIFTY": "IN50", "NIFTY50": "IN50",
    "DOLLAR": "DXY", "DXYUSD": "DXY", "USDX": "DXY",
}


def resolve_instrument(query: str) -> str:
    """Normalise a caller's symbol: 'eur/usd' -> EURUSD, 'gold' -> XAUUSD,
    'nasdaq' -> USTEC."""
    q = (query or "").upper().replace("/", "").replace("-", "").replace("_", "").replace(" ", "")
    return _ALIASES.get(q, q)


# Everything else priced in dollars and moved by the dollar rate the world
# discounts against. Crypto is the case that used to be refused outright, and
# refusing it was wrong: bitcoin is the most rate-sensitive asset on the list,
# it rallies when real yields fall and sells off when they rise, and 2022 was a
# yield story from start to finish. Oil, gas and the dollar index are here for
# the same reason. They take the US curve because that is what actually drives
# them; there is no sovereign issuing bitcoin.
_USD_DRIVEN = {
    "BTCUSD", "ETHUSD", "XRPUSD", "SOLUSD", "ADAUSD", "DOGEUSD", "BNBUSD",
    "LTCUSD", "DOTUSD", "AVAXUSD", "LINKUSD", "MATICUSD", "TRXUSD",
    "USOIL", "UKOIL", "XNGUSD", "XCUUSD", "DXY",
}


def instrument_currencies(symbol: str) -> list[str]:
    """The currencies whose government yields move `symbol`.

    * FX pair (EURUSD)          -> both legs        ['EUR', 'USD']
    * metal (XAUUSD, XAUEUR)    -> USD + quote leg  ['USD'] / ['USD', 'EUR']
    * index (USTEC, DE30)       -> its home currency ['USD'] / ['EUR']
    * crypto, oil, gas, DXY     -> ['USD'], dollar-priced and rate-driven
    * genuinely unknown         -> []
    """
    s = resolve_instrument(symbol)
    if s in _INDEX_CCY:
        return [_INDEX_CCY[s]]
    if s in _USD_DRIVEN:
        return ["USD"]
    # Metals: priced off USD real yields; a non-USD quote adds that leg too.
    if len(s) == 6 and s[:3] in ("XAU", "XAG", "XPT", "XPD"):
        out = ["USD"]
        quote = s[3:]
        if quote in KNOWN_CCY and quote != "USD":
            out.append(quote)
        return out
    if len(s) == 6 and s[:3] in KNOWN_CCY and s[3:] in KNOWN_CCY:
        legs = [s[:3], s[3:]]
        return list(dict.fromkeys(legs))       # dedupe, keep order
    if s in KNOWN_CCY:
        return [s]
    # A dollar-quoted instrument we don't otherwise know (a new crypto, say) is
    # still a dollar asset, the US curve is a better answer than silence.
    if len(s) > 3 and s.endswith("USD"):
        return ["USD"]
    return []


def affected_symbols(currency: str) -> list[str]:
    """The liquid instruments a `currency`'s yields move: stored per yield."""
    return list(CURRENCY_SYMBOLS.get((currency or "").upper(), []))


def bonds_for_instrument(symbol: str, bonds: list[dict]) -> list[dict]:
    """From a set of yield records, those that move `symbol`, i.e. whose currency
    is one of the instrument's legs. Empty when nothing sovereign drives it."""
    ccys = set(instrument_currencies(symbol))
    if not ccys:
        return []
    return [b for b in bonds if (b.get("currency") or "").upper() in ccys]


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------
def scrape_pid_map(retries: int = 4) -> dict[str, str]:
    """Scrape /rates-bonds/ once to (re)discover the stable pid->name map."""
    for attempt in range(retries):
        resp = requests.get(BONDS_URL, headers=PAGE_HEADERS, impersonate="chrome", timeout=30, proxies=_PROXIES)
        if resp.status_code == 403:
            return {}                         # hard IP block: retrying only wastes the cycle
        if resp.status_code == 200 and "pair_" in resp.text:
            mapping: dict[str, str] = {}
            for pid, row in _ROW_RE.findall(resp.text):
                name = _NAME_RE.search(row)
                if name and pid not in mapping:
                    mapping[pid] = name.group(1)
            if mapping:
                return mapping
        time.sleep(1.5 * (attempt + 1))
    return {}


def _fetch_bars(pid: str, interval: str, want: int, retries: int = 4) -> list[list] | None:
    """Fetch OHLC bars for one pid at one interval. `want` snaps to a valid count."""
    points = next((p for p in ALLOWED_POINTS if p >= want), ALLOWED_POINTS[-1])
    params = {"interval": interval, "pointscount": points}
    for attempt in range(retries):
        resp = requests.get(API.format(pid=pid), params=params,
                            headers=HEADERS, impersonate="chrome", timeout=30, proxies=_PROXIES)
        if resp.status_code == 200:
            return resp.json().get("data", [])
        if resp.status_code == 403:
            return None                       # hard IP block: retrying only wastes the cycle
        time.sleep(1.0 * (attempt + 1))
    return None


def fetch_bars_with_fallback(pid: str, interval: str, want: int) -> tuple[list[list], str | None]:
    """Try `interval`, then coarser ones, until a non-empty series comes back."""
    order = [interval] + [i for i in INTERVAL_FALLBACK if i != interval]
    for iv in order:
        bars = _fetch_bars(pid, iv, want)
        if bars:
            return bars, iv
    return [], None


def _bar(row: list) -> dict:
    """[ts_ms, o, h, l, c, vol, _] -> labelled bar keyed by an ISO minute string."""
    ts = dt.datetime.utcfromtimestamp(row[0] / 1000)
    return {"t": ts.strftime("%Y-%m-%d %H:%M"),
            "o": row[1], "h": row[2], "l": row[3], "c": row[4]}


def normalise(pid: str, name: str, rows: list[list], interval: str | None,
              lookback: int = 30) -> dict:
    """One yield's fetched rows -> a stored record: classified, mapped to the
    symbols it moves, with at most `lookback` most-recent bars and summary fields."""
    meta = classify(name)
    bars = sorted((_bar(r) for r in rows), key=lambda b: b["t"])
    if lookback and lookback > 0:
        bars = bars[-lookback:]

    rec = {
        "pid": str(pid), "name": name,
        "country": meta["country"], "currency": meta["currency"],
        "tenor": meta["tenor"], "kind": meta["kind"],
        "interval": interval,
        "history": bars,
        "affected_symbols": affected_symbols(meta["currency"]),
        "last": None, "prev_close": None, "change": None, "change_pct": None,
        "as_of": None,
    }
    if bars:
        last_c = bars[-1]["c"]
        prev_c = bars[-2]["c"] if len(bars) >= 2 else None
        change = round(last_c - prev_c, 4) if prev_c is not None else None
        rec.update({
            "last": last_c,
            "prev_close": prev_c,
            "change": change,
            "change_pct": round(change / prev_c * 100, 3) if change and prev_c else None,
            "as_of": bars[-1]["t"] + "Z",
        })
    return rec


# ---------------------------------------------------------------------------
# US Treasury (home.treasury.gov), a free daily yield-curve CSV that, unlike
# Investing.com, is NOT IP-blocked from datacenter/VPS hosts. Covers the US
# tenors that drive gold, indices and USD pairs (the bulk of the mapping). US
# pids reuse the Investing ids so these upsert onto the same rows.
# ---------------------------------------------------------------------------
UST_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
           "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve"
           "&field_tdr_date_value={year}&page&_format=csv")
# CSV column -> (tenor, pid). Core tenors reuse the Investing US pids (23701/03/05/06).
UST_TENORS = {"3 Mo": ("3M", "ust-3m"),
              "1 Yr": ("1Y", "ust-1y"), "2 Yr": ("2Y", "23701"), "3 Yr": ("3Y", "ust-3y"),
              "5 Yr": ("5Y", "23703"), "7 Yr": ("7Y", "ust-7y"), "10 Yr": ("10Y", "23705"),
              "20 Yr": ("20Y", "ust-20y"), "30 Yr": ("30Y", "23706")}


def fetch_us_treasury(lookback: int = 30) -> list[dict]:
    """Fetch the US Treasury daily par-yield curve and return records in the same
    shape as fetch_snapshot (via normalise), so they store/map identically. Empty
    on any failure: the caller keeps whatever else it got."""
    import csv
    import io
    year = dt.datetime.utcnow().year
    text = None
    for y in (year, year - 1):                  # early-January safety
        try:
            r = requests.get(UST_URL.format(year=y), timeout=25,
                             headers={"user-agent": "Mozilla/5.0"}, proxies=_PROXIES)
            if r.status_code == 200 and "Date" in r.text[:120]:
                text = r.text
                break
        except Exception:
            continue
    if not text:
        return []
    rows = [row for row in csv.DictReader(io.StringIO(text)) if row.get("Date")]
    if not rows:
        return []
    rows.sort(key=lambda r: dt.datetime.strptime(r["Date"].strip(), "%m/%d/%Y"))  # oldest→newest

    def to_ms(datestr):
        return int(dt.datetime.strptime(datestr.strip(), "%m/%d/%Y").timestamp() * 1000)

    out = []
    for col, (tenor, pid) in UST_TENORS.items():
        if col not in rows[0]:
            continue
        bars = []
        for row in rows:
            v = (row.get(col) or "").strip()
            try:
                y = float(v)
            except (TypeError, ValueError):
                continue
            bars.append([to_ms(row["Date"]), y, y, y, y])   # daily yield ⇒ flat OHLC
        if bars:
            # classify() reads the NAME, so the unit has to be right: "3M" is a
            # 3-Month bill, and calling it "3-Year" files it as the 3-year note.
            unit = "Month" if tenor.endswith("M") else "Year"
            name = f"United States {tenor[:-1]}-{unit}"      # classify() ⇒ USD / this tenor
            out.append(normalise(pid, name, bars, "P1D", lookback=lookback))
    return out


def fetch_snapshot(pid_map: dict[str, str] | None = None, interval: str = "P1D",
                   want: int = 60, lookback: int = 30) -> list[dict]:
    """Fetch every yield concurrently and return classified, symbol-mapped records
    (each with up to `lookback` most-recent bars). Yields with no data are skipped."""
    pid_map = pid_map or DEFAULT_BONDS
    lookback = max(1, min(int(lookback or 30), 30))     # hard cap: 30 points

    def work(item):
        pid, name = item
        rows, used = fetch_bars_with_fallback(pid, interval, want)
        return pid, name, rows, used

    out = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        for pid, name, rows, used in pool.map(work, pid_map.items()):
            if rows:
                out.append(normalise(pid, name, rows, used, lookback=lookback))
    return out


# ---------------------------------------------------------------------------
# Yahoo Finance: the LIVE leg.
#
# The Treasury curve is published once a business day, so between publications
# every yield we hold is a fixed number no matter what the market does. Yahoo
# carries the CBOE yield indices, which move through the US session in 15-minute
# bars, and covers the four tenors that matter most: 3M, 5Y, 10Y and 30Y.
#
# Two things this box taught us and the code should not forget:
#   · Yahoo answers 429 "Too Many Requests" to a plain `requests` call from a
#     datacenter IP, and 200 to the SAME request through curl_cffi impersonating
#     Chrome. It is a TLS-fingerprint check, not a rate limit, so no amount of
#     backing off would have fixed it.
#   · There are no non-US sovereigns here. ^GDBR10 and every UK/JP variant 404.
#     Gilts, bunds and JGBs still need a source we do not have.
# ---------------------------------------------------------------------------
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
# Yahoo ticker -> (our pid, the name classify() understands). The pids are the
# SAME rows the Treasury curve writes, so the live value lands on the daily
# record instead of creating a second, competing copy of the same tenor.
YAHOO_TENORS = {
    "%5EIRX": ("ust-3m", "United States 3-Month"),
    "%5EFVX": ("23703", "United States 5-Year"),
    "%5ETNX": ("23705", "United States 10-Year"),
    "%5ETYX": ("23706", "United States 30-Year"),
}
# Its own headers: the module-level HEADERS announce an investing.com referer and
# origin, which is a strange thing to tell Yahoo and an easy thing to be refused for.
YAHOO_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.9",
    "referer": "https://finance.yahoo.com/",
    "origin": "https://finance.yahoo.com",
}


def fetch_yahoo(interval: str = "15m", range_: str = "5d", lookback: int = 30) -> list[dict]:
    """The live US yields as normalised records. Empty on any failure, the caller
    keeps whatever else it has, because a missing live overlay is a stale number,
    while a raised exception here would be no numbers at all."""
    def work(item):
        ticker, (pid, name) = item
        try:
            r = requests.get(YAHOO_URL.format(ticker=ticker),
                             params={"interval": interval, "range": range_},
                             headers=YAHOO_HEADERS, impersonate="chrome", timeout=25,
                             proxies=_PROXIES)
            if r.status_code != 200:
                return None
            result = (r.json().get("chart") or {}).get("result") or []
            if not result:
                return None
            d = result[0]
            stamps = d.get("timestamp") or []
            q = ((d.get("indicators") or {}).get("quote") or [{}])[0]
            closes, opens = q.get("close") or [], q.get("open") or []
            highs, lows = q.get("high") or [], q.get("low") or []
            rows = []
            for i, ts in enumerate(stamps):
                c = closes[i] if i < len(closes) else None
                if c is None:                       # gaps are normal in 15m bars
                    continue
                o = opens[i] if i < len(opens) and opens[i] is not None else c
                h = highs[i] if i < len(highs) and highs[i] is not None else c
                lo = lows[i] if i < len(lows) and lows[i] is not None else c
                # Yahoo hands back full float64 (4.744999885559082). A yield is
                # quoted in basis points, so 3 decimals is the real precision and
                # the rest is noise that would print in the UI.
                rows.append([ts * 1000, round(o, 3), round(h, 3), round(lo, 3), round(c, 3)])
            if not rows:
                return None
            return normalise(pid, name, rows, "PT15M", lookback=lookback)
        except Exception:
            return None

    out = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        for rec in pool.map(work, YAHOO_TENORS.items()):
            if rec:
                out.append(rec)
    return out


# ---------------------------------------------------------------------------
# TradingView: the broad leg, and the only one that has the world.
#
# Its market pages are SERVER-RENDERED: the yields are in the HTML of the first
# response, not fetched afterwards by script, so one GET returns the table. The
# websocket the page then opens only streams updates to a page already showing
# numbers, which is why we never need it.
#
# What it gives that nothing else here does:
#   · 49 countries' 10-year yields, gilts, bunds, JGBs, the legs that have been
#     missing since Investing.com blocked this IP, and the reason GBPUSD could
#     only ever be told about its USD side.
#   · 13 US tenors, 1M to 30Y, against the Treasury's 8 and Yahoo's 4.
#
# It answers this VPS in ~0.6s through curl_cffi (Cloudflare fronts it, as it
# fronts Investing.com: the difference is that TradingView does not blocklist
# the IP, it only checks the TLS fingerprint). It carries NO history: each fetch
# is one snapshot, so history is accumulated across fetches by the caller.
# ---------------------------------------------------------------------------
TV_PAGES = {
    "world10y": "https://www.tradingview.com/markets/bonds/prices-all-10-year/",
    "us": "https://www.tradingview.com/markets/bonds/prices-usa/",
}
TV_HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9",
}
# tenor -> the pid the US curve already uses, so every source writes one row per
# tenor instead of one row per source.
_UST_PID_BY_TENOR = {tenor: pid for tenor, pid in UST_TENORS.values()}
_TV_ROW = re.compile(r'data-rowkey="([^"]+)"(.*?)(?=data-rowkey="|</tbody>)', re.S)
_TV_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TV_TAGS = re.compile(r"<[^>]+>")


def _tv_text(html: str) -> str:
    return re.sub(r"\s+", " ", _TV_TAGS.sub(" ", html or "")).strip()


def _tv_number(cell: str):
    """'4.718%' / '+0.045 PCTPAR' / '−0.39%' -> float. TradingView writes the
    MINUS SIGN as U+2212, not a hyphen, so a plain float() silently fails on
    every falling yield: which would read as 'no change' rather than an error."""
    if not cell:
        return None
    s = cell.replace("−", "-").replace("−", "-").replace(",", "")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def fetch_tradingview(lookback: int = 30) -> list[dict]:
    """Every yield TradingView lists, as normalised records with a single-point
    history (it publishes no bars). Empty on failure, so the caller falls back."""
    seen, out = set(), []
    for page, url in TV_PAGES.items():
        try:
            r = requests.get(url, headers=TV_HEADERS, impersonate="chrome",
                             timeout=30, proxies=_PROXIES)
            if r.status_code != 200:
                continue
            html = r.text or ""
        except Exception:
            continue

        stamp = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
        ts_ms = int(stamp.timestamp() * 1000)
        for rowkey, body in _TV_ROW.findall(html):
            cells = [_tv_text(c) for c in _TV_CELL.findall(body)]
            if len(cells) < 3:
                continue
            symbol = rowkey.split(":")[-1]                 # TVC:GB10Y -> GB10Y
            if symbol in seen:
                continue
            # cells: [<sym> <full name>, coupon, YIELD, maturity, …, price, chg%, chg]
            name = cells[0]
            if name.upper().startswith(symbol.upper()):
                name = name[len(symbol):].strip()
            yield_pct = _tv_number(cells[2])
            if yield_pct is None or not name:
                continue
            change = _tv_number(cells[7]) if len(cells) > 7 else None
            # A US tenor must land on the pid the Treasury curve writes, or the
            # same yield exists twice: once with a live level and no history, once
            # with history and yesterday's level. Everything else gets its own row.
            meta = classify(name)
            pid = f"tv-{symbol}"
            if meta["currency"] == "USD" and meta["tenor"]:
                pid = _UST_PID_BY_TENOR.get(meta["tenor"], f"ust-{meta['tenor'].lower()}")
            rec = normalise(pid, name, [[ts_ms, yield_pct, yield_pct,
                                         yield_pct, yield_pct]],
                            "PT15M", lookback=lookback)
            # TradingView lists 49 countries; we can only USE a yield we can say
            # something about. Vietnam, Iceland, Peru and two dozen others map to
            # no currency we trade, so they would be stored forever and never
            # answer a question: the whole point of a yield here is "which of my
            # instruments does this move".
            if not rec["currency"] or not rec["affected_symbols"]:
                continue
            # normalise() derives change from consecutive bars, and one snapshot has
            # none: but the page states the day's change outright, so use it.
            if change is not None:
                prev = round(yield_pct - change, 4)
                rec.update({"prev_close": prev, "change": change,
                            "change_pct": round(change / prev * 100, 3) if prev else None})
            seen.add(symbol)
            out.append(rec)
    return out


if __name__ == "__main__":
    # Quick manual check: python bond_yields.py [SYMBOL]
    import json
    import sys

    snap = fetch_snapshot(lookback=5)
    if len(sys.argv) > 1:
        snap = bonds_for_instrument(sys.argv[1], snap)
        print(f"Yields affecting {sys.argv[1]} ({instrument_currencies(sys.argv[1])}):")
    for b in snap:
        print(f"  {b['name']:<34} {b['currency']}/{b['tenor']:<4} "
              f"last={b['last']} change={b['change']}  -> {', '.join(b['affected_symbols'][:6])}")
    if len(sys.argv) <= 1:
        print(json.dumps(snap[0], indent=2))
