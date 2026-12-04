#!/usr/bin/env python3
"""Standalone bond-yield service for Investing.com government bonds.

Self-contained daemon: on startup it seeds/updates a persistent JSON store, then
polls the latest yields every 60-120 seconds on trading days only. All fetching,
classification and yield->symbol mapping lives in bond_yields.py; this file only
adds the JSON store and the poll loop (backend/bonds.py is the Postgres twin).

Each stored yield carries the tradable symbols it MOVES (see bond_yields.py), so
a consumer can filter by instrument, e.g. "yields affecting GBPUSD" returns UK
gilts (GBP leg) + US treasuries (USD leg). History is capped at 30 recent bars
per yield to match the API's lookback (<=30 points).

Usage:
    python bonds-yields-service.py                 # run the daemon (default)
    python bonds-yields-service.py --once          # one update pass, then exit (cron-friendly)
    python bonds-yields-service.py --data bonds_data.json --interval P1D
    python bonds-yields-service.py --force-scrape   # refresh the pid map now
"""
import argparse
import datetime as dt
import json
import os
import random
import signal
import sys
import time

import bond_yields as by

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
DATA_FILE = "bonds_data.json"

POLL_MIN_SEC = 60           # lower bound of the poll interval
POLL_MAX_SEC = 120          # upper bound of the poll interval
WEEKEND_IDLE_SEC = 30 * 60  # sleep between checks while markets are closed

PID_MAP_TTL = dt.timedelta(days=7)   # re-scrape the pid->name map at most weekly
LOOKBACK = 30               # bars kept per yield (the API's lookback cap)
DEFAULT_INTERVAL = "P1D"    # daily closes: 30 points = ~6 weeks of yield trend

_STOP = False  # set by SIGINT/SIGTERM for a graceful shutdown


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------
def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(ts: dt.datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def is_trading_day(ts: dt.datetime | None = None) -> bool:
    """True on Mon-Fri (UTC). Bond cash/futures markets are closed on weekends."""
    ts = ts or now_utc()
    return ts.weekday() < 5  # Mon=0 .. Fri=4; Sat=5, Sun=6


# ---------------------------------------------------------------------------
# Store persistence (atomic, so a crash mid-write never corrupts the file)
# ---------------------------------------------------------------------------
def load_store(path: str) -> dict:
    if not os.path.exists(path):
        return {"meta": {}, "bonds": {}}
    try:
        with open(path) as f:
            store = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {"meta": {}, "bonds": {}}
    store.setdefault("meta", {})
    store.setdefault("bonds", {})
    return store


def save_store(path: str, store: dict) -> None:
    store["meta"]["updated_at"] = iso(now_utc())
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, path)  # atomic on POSIX


# ---------------------------------------------------------------------------
# Sync passes
# ---------------------------------------------------------------------------
def ensure_pid_map(store: dict, force: bool = False) -> dict[str, str]:
    """Return the pid->name map, re-scraping if stale (>1 week) or forced."""
    meta = store["meta"]
    last = meta.get("pid_map_refreshed_at")
    stale = force or last is None
    if not stale and last:
        age = now_utc() - dt.datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        stale = age > PID_MAP_TTL

    if stale:
        print("Refreshing pid->name map (weekly scrape)...")
        scraped = by.scrape_pid_map()
        if scraped:
            meta["pid_map"] = scraped
            meta["pid_map_refreshed_at"] = iso(now_utc())
            print(f"  scraped {len(scraped)} instruments")
        else:
            print("  scrape failed; keeping existing/default map")
    return meta.get("pid_map") or by.DEFAULT_BONDS


def sync(store: dict, pid_map: dict[str, str], interval: str, label: str) -> int:
    """Fetch every yield, classify + map it, and overwrite the store's records."""
    records = by.fetch_snapshot(pid_map, interval=interval, lookback=LOOKBACK)
    for rec in records:
        store["bonds"][rec["pid"]] = rec
    missing = len(pid_map) - len(records)
    print(f"{label}: {len(records)} yields stored" + (f", {missing} had no data" if missing else ""))
    return len(records)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------
def _handle_signal(signum, frame):
    global _STOP
    _STOP = True
    print("\nShutting down after current pass...")


def run(path: str, interval: str, once: bool, force_scrape: bool) -> None:
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    store = load_store(path)
    pid_map = ensure_pid_map(store, force=force_scrape)

    sync(store, pid_map, interval, label="Startup sync")
    save_store(path, store)

    if once:
        print(f"Saved {path} (--once). Exiting.")
        return

    print(f"Polling every {POLL_MIN_SEC}-{POLL_MAX_SEC}s on trading days. Ctrl+C to stop.")
    while not _STOP:
        if is_trading_day():
            pid_map = ensure_pid_map(store)   # re-scrape when the weekly TTL rolls over
            try:
                sync(store, pid_map, interval, label=iso(now_utc()))
                save_store(path, store)
            except Exception as exc:  # keep the daemon alive across transient errors
                print(f"  update error: {exc}")
            delay = random.uniform(POLL_MIN_SEC, POLL_MAX_SEC)
        else:
            print(f"{iso(now_utc())}: weekend / market closed - idling")
            delay = WEEKEND_IDLE_SEC

        # Sleep in short slices so shutdown stays responsive.
        waited = 0.0
        while waited < delay and not _STOP:
            time.sleep(min(2.0, delay - waited))
            waited += 2.0

    save_store(path, store)
    print(f"Saved {path}. Bye.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Investing.com bond-yield service")
    parser.add_argument("--data", default=DATA_FILE, help=f"JSON store path (default: {DATA_FILE})")
    parser.add_argument("--interval", default=DEFAULT_INTERVAL, help="bar interval (default: P1D)")
    parser.add_argument("--once", action="store_true", help="run one update pass and exit")
    parser.add_argument("--force-scrape", action="store_true", help="refresh the pid map now")
    args = parser.parse_args()

    try:
        run(args.data, args.interval, args.once, args.force_scrape)
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
