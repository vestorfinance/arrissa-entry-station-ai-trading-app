# Truth Social watcher

Watches [@realDonaldTrump](https://truthsocial.com/@realDonaldTrump)'s Truth Social
posts and keeps a slim JSON of them — one script, one output file.

## How it works

Truth Social runs a [Mastodon](https://docs.joinmastodon.org/methods/accounts/#statuses)-fork
API. A user's **public posts need no login or OAuth**:

```
GET https://truthsocial.com/api/v1/accounts/107780257626128497/statuses
```

The only obstacle is **Cloudflare**, which blocks ordinary HTTP clients based on
their TLS fingerprint (a plain `curl` gets a `403` challenge page). We defeat that
with [`curl_cffi`](https://github.com/lexiforest/curl_cffi) impersonating Chrome,
so the request carries a real browser TLS fingerprint.

> The `.har` that seeded this project also contains a full OAuth password-grant
> login — but public posts don't need it, so **we don't use it, and you should not
> commit the HAR** (it holds your password in cleartext). `.gitignore` excludes it.

## Output — `trump_posts.json`

One entry per post, **newest first**, containing only:

```json
{
  "name": "realDonaldTrump",
  "datetime": "2026-07-23T09:31:01.759Z",
  "content": "Justice at last??? … Jim Jordan sends Jack Smith criminal referral …",
  "origin": "original"
}
```

Content is normalized to **readable sentences**:

- **Reposts** (ReTruth / quote) are resolved — `content` is the *reposted* post's
  words, not a link, and `origin` is `"repost"` (otherwise `"original"`).
- Link-preview **card** `title` + `description` are folded into `content` (with
  duplicate headlines de-duplicated).
- Links to other posts and bare URLs are stripped.
- **Media-only posts** (image/video with no text) are dropped — no sentences to keep.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Usage

```bash
# Watch continuously, polling every 60s; append new posts to trump_posts.json
.venv/bin/python3 truth_watch.py

# Poll every 30s and pop a macOS notification on new posts
.venv/bin/python3 truth_watch.py --interval 30 --notify

# Fetch the latest once and exit (good for cron)
.venv/bin/python3 truth_watch.py --once

# Backfill history: page backward and fill trump_posts.json
.venv/bin/python3 truth_watch.py --backfill --max-pages 200

# Watch a different account (find its id via /api/v1/accounts/search?q=<handle>)
.venv/bin/python3 truth_watch.py --account-id 114891434307177789
```

Existing posts are keyed by timestamp, so re-runs never duplicate and restarts
don't lose history.

## Notes / caveats

- **Be gentle with polling.** The anonymous rate limit is tight; 30–60s is plenty.
  On `429` the script backs off automatically. Backfill goes slowly on purpose.
- If Cloudflare tightens up, bump the `impersonate=` target in `truth_watch.py`
  to a newer Chrome (`chrome124`, `chrome131`, …) — see the `curl_cffi` docs.
- This reads **public** posts only — the same data a logged-out browser sees.
