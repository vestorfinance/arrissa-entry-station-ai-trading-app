#!/usr/bin/env python3
"""Watch @realDonaldTrump's Truth Social posts and keep a slim JSON of them.

Truth Social runs a Mastodon-fork API; a user's public posts are at
    GET /api/v1/accounts/{id}/statuses
No login is needed, but the site is behind Cloudflare, which blocks plain HTTP
clients on TLS fingerprint. curl_cffi impersonating Chrome gets through.

Output: a single file, trump_posts.json, one entry per post:
    { "name": <handle>, "datetime": <ISO>, "content": <plain sentences>, "origin": "original"|"repost" }

Reposts (ReTruth / quote) are resolved: the content is the *reposted* post's
text, not a link. Link-preview card title+description are folded into content.
Links to other posts (and bare URLs) are stripped so content reads as sentences.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from curl_cffi import requests

TRUMP_ID = "107780257626128497"
BASE = "https://truthsocial.com/api/v1"
OUT_FILE = Path(__file__).with_name("trump_posts.json")
HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.9",
    "referer": "https://truthsocial.com/@realDonaldTrump",
}

URL_RE = re.compile(r"https?://[^\s<]+")           # any URL (incl. links to other posts)
RT_PREFIX_RE = re.compile(r"^\s*RT[:\s]+(@\S+)?\s*", re.I)


# ─────────────────────────── content shaping ───────────────────────────

def clean_html(content_html: str) -> str:
    text = re.sub(r"</p>\s*<p>", "\n\n", content_html or "")
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


def card_parts(card: dict | None) -> list[str]:
    """title and description of a link-preview card, as separate parts so dedup
    can drop a title that merely echoes the post's own headline."""
    if not card:
        return []
    return [(card.get("title") or "").strip(), (card.get("description") or "").strip()]


def _pick_text(status: dict) -> str:
    """A post's own words, as plain sentences: HTML stripped, all URLs removed
    (a bare-link post contributes no sentence; its meaning, if any, comes from
    the link-preview card instead)."""
    text = clean_html(status.get("content", ""))
    text = RT_PREFIX_RE.sub("", text, count=1)  # drop a leading "RT: @user"
    return URL_RE.sub("", text).strip()


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _join_unique(parts: list[str], min_dup_len: int = 15) -> str:
    """Join non-empty parts, dropping any that duplicate another after
    normalization: a card title often echoes the post's own headline. Only
    parts at least min_dup_len chars are treated as dupes, so short genuine
    comments are never swallowed by a longer article description."""
    kept: list[tuple[str, str]] = []  # (text, normalized)
    for p in (x.strip() for x in parts):
        np = _norm(p)
        if not p or not np:
            continue
        if len(np) >= min_dup_len and any(np in kn for _, kn in kept):
            continue  # contained in a longer kept part
        kept = [(k, kn) for k, kn in kept
                if not (len(kn) >= min_dup_len and kn in np)]  # drop shorter dupes
        kept.append((p, np))
    content = "\n\n".join(k for k, _ in kept)
    content = re.sub(r"[ \t]+", " ", content)
    content = re.sub(r"\n{3,}", "\n\n", content)
    return content.strip()


def to_slim(status: dict) -> dict:
    """Reduce a status to name / datetime / content / origin.

    Reposts (ReTruth = reblog, quote) are resolved to the reposted post's
    words. For a quote, the account's own commentary is kept and prepended.
    """
    reblog = status.get("reblog")
    quote = status.get("quote")

    if reblog:
        origin = "repost"
        parts = [_pick_text(reblog), *card_parts(reblog.get("card"))]
    elif quote:
        origin = "repost"
        # Drill through an empty quote wrapper that just points at another post.
        if not (_pick_text(quote) or quote.get("card")):
            quote = quote.get("reblog") or quote.get("quote") or quote
        parts = [_pick_text(status), *card_parts(status.get("card")),
                 _pick_text(quote), *card_parts(quote.get("card"))]
    else:
        origin = "original"
        parts = [_pick_text(status), *card_parts(status.get("card"))]

    return {
        "name": (status.get("account") or {}).get("username", ""),
        "datetime": status.get("created_at", ""),
        "content": _join_unique(parts),
        "origin": origin,
    }


# ─────────────────────────── file I/O ───────────────────────────

def load_slim() -> dict[str, dict]:
    """Return existing slim posts keyed by datetime."""
    try:
        data = json.loads(OUT_FILE.read_text())
        return {p["datetime"]: p for p in data.get("posts", [])}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_slim(account_id: str, by_dt: dict[str, dict]) -> list[dict]:
    ordered = sorted(by_dt.values(), key=lambda p: p["datetime"], reverse=True)
    payload = {
        "account_id": account_id,
        "fetched_at": datetime.now().astimezone().isoformat(),
        "count": len(ordered),
        "posts": ordered,
    }
    OUT_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    return ordered


# ─────────────────────────── fetching ───────────────────────────

def fetch_page(session, account_id, max_id=None, limit=20, max_retries=5) -> list[dict]:
    params = {
        "exclude_replies": "true",
        "only_replies": "false",
        "with_muted": "true",
        "limit": str(limit),
    }
    if max_id:
        params["max_id"] = max_id
    for attempt in range(max_retries):
        r = session.get(f"{BASE}/accounts/{account_id}/statuses",
                        params=params, headers=HEADERS, impersonate="chrome", timeout=30)
        if r.status_code == 429:
            wait = int(r.headers.get("retry-after", 0)) or min(60 * (attempt + 1), 300)
            print(f"  rate limited (429), backing off {wait}s "
                  f"(retry {attempt + 1}/{max_retries})", flush=True)
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("giving up after repeated 429s")


def notify(text: str) -> None:
    try:
        subprocess.run(
            ["osascript", "-e",
             f'display notification {json.dumps(text[:200])} with title "New Trump Truth"'],
            check=False, capture_output=True)
    except FileNotFoundError:
        pass


def merge(by_dt: dict, statuses: list[dict]) -> int:
    """Add new statuses (by datetime) to the map. Returns how many were new.

    Media-only posts (image/video with no text) have no sentences to keep, so
    they are skipped: the JSON holds only posts with real content.
    """
    added = 0
    for s in statuses:
        slim = to_slim(s)
        if not slim["content"].strip():
            continue
        if slim["datetime"] not in by_dt:
            by_dt[slim["datetime"]] = slim
            added += 1
    return added


# ─────────────────────────── commands ───────────────────────────

def cmd_backfill(session, account_id, by_dt, max_pages, delay):
    max_id = None
    try:
        for page in range(1, max_pages + 1):
            batch = fetch_page(session, account_id, max_id=max_id)
            if not batch:
                print(f"Page {page}: empty: reached the end.", flush=True)
                break
            merge(by_dt, batch)
            oldest = min(int(s["id"]) for s in batch)
            save_slim(account_id, by_dt)
            print(f"Page {page}: total {len(by_dt)}  "
                  f"{batch[-1].get('created_at','?')[:10]} … {batch[0].get('created_at','?')[:10]}",
                  flush=True)
            max_id = str(oldest)
            time.sleep(delay)
        else:
            print(f"Stopped at --max-pages={max_pages}.", flush=True)
    except KeyboardInterrupt:
        print("\nInterrupted: saving what we have.", flush=True)
    ordered = save_slim(account_id, by_dt)
    if ordered:
        print(f"\nSaved {len(ordered)} posts -> {OUT_FILE.name}")
        print(f"Range: {ordered[-1]['datetime']}  …  {ordered[0]['datetime']}")


def cmd_watch(session, account_id, by_dt, interval, do_notify):
    if not by_dt:
        merge(by_dt, fetch_page(session, account_id))
        save_slim(account_id, by_dt)
    print(f"Watching {account_id} every {interval}s ({len(by_dt)} posts on file). "
          f"Ctrl-C to stop.", flush=True)
    while True:
        try:
            new = merge(by_dt, fetch_page(session, account_id))
            if new:
                ordered = save_slim(account_id, by_dt)
                latest = ordered[0]
                print(f"[{datetime.now():%H:%M:%S}] +{new} new: "
                      f"{(latest['content'] or '(no text)')[:80]}", flush=True)
                if do_notify:
                    notify(f"{new} new: {latest['content'] or '(media)'}")
        except requests.RequestsError as exc:
            print(f"[{datetime.now():%H:%M:%S}] request error: {exc}", file=sys.stderr)
        except Exception as exc:
            print(f"[{datetime.now():%H:%M:%S}] error: {exc}", file=sys.stderr)
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\nStopped.")
            return


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--account-id", default=TRUMP_ID,
                    help="numeric account id (default: @realDonaldTrump)")
    ap.add_argument("--interval", type=int, default=60, help="watch poll seconds")
    ap.add_argument("--notify", action="store_true", help="macOS desktop notification on new posts")
    ap.add_argument("--backfill", action="store_true", help="page back through history and exit")
    ap.add_argument("--max-pages", type=int, default=200, help="backfill page cap (20 posts each)")
    ap.add_argument("--delay", type=float, default=3.0, help="seconds between backfill pages")
    ap.add_argument("--once", action="store_true", help="fetch latest once and exit")
    args = ap.parse_args()

    session = requests.Session()
    by_dt = load_slim()

    if args.backfill:
        cmd_backfill(session, args.account_id, by_dt, args.max_pages, args.delay)
    elif args.once:
        new = merge(by_dt, fetch_page(session, args.account_id))
        save_slim(args.account_id, by_dt)
        print(f"+{new} new (total {len(by_dt)}) -> {OUT_FILE.name}")
    else:
        cmd_watch(session, args.account_id, by_dt, args.interval, args.notify)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
