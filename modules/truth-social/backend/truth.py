"""
Truth Social integration: a background listener saves watched users' posts into
Postgres, and query helpers expose them (Trump is watched by default; any other
user is fetched fresh on demand). Reuses the scraper's fetch + content shaping.
"""
import sys
import threading
import time as _time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# The scraper travels inside this module, a module carries its dependencies.
_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE / "fetcher"))

import truth_watch as tw            # the scraper module (fetch_page, to_slim, …)
from curl_cffi import requests as creq
from psycopg.types.json import Json  # noqa: F401 (kept for parity)

import db

BASE = "https://truthsocial.com/api/v1"
POLL_S = 90                          # be gentle with the anonymous rate limit
SEED = {"account_id": tw.TRUMP_ID, "handle": "realDonaldTrump", "display_name": "Donald J. Trump"}

_session = None


def _sess():
    global _session
    if _session is None:
        _session = creq.Session()
    return _session


# ── account resolution (handle → id) ────────────────────────────────────────────
def resolve_account(query: str):
    """Resolve a handle/name to a Truth Social account. Checks our DB first, then
    the Truth Social search API."""
    q = (query or "").strip().lstrip("@")
    if not q:
        return None
    nq = q.replace(" ", "").lower()
    with db.connect() as conn:
        row = conn.execute(
            "SELECT account_id, handle, display_name, watch FROM truth_users "
            "WHERE lower(handle) LIKE %s OR lower(replace(display_name,' ','')) LIKE %s "
            "ORDER BY watch DESC LIMIT 1",
            (f"%{nq}%", f"%{nq}%"),
        ).fetchone()
    if row:
        return {"account_id": row["account_id"], "handle": row["handle"],
                "display_name": row["display_name"], "watch": row["watch"], "known": True}
    # not in DB → resolve the exact handle via Truth Social's lookup endpoint
    # (works unauthenticated; the search endpoint requires a login). So the query
    # must be an exact handle for a not-yet-known user.
    try:
        r = _sess().get(f"{BASE}/accounts/lookup",
                        params={"acct": q}, headers=tw.HEADERS,
                        impersonate="chrome", timeout=30)
        if r.status_code == 200:
            a = r.json()
            if a and a.get("id"):
                return {"account_id": a.get("id"), "handle": a.get("username"),
                        "display_name": a.get("display_name"), "watch": False, "known": False}
    except Exception:
        pass
    return None


# ── persistence ─────────────────────────────────────────────────────────────────
def _parse_dt(s):
    try:
        return datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except Exception:
        return None


def save_posts(account_id, handle, statuses) -> int:
    added = 0
    with db.connect() as conn:
        for s in statuses:
            slim = tw.to_slim(s)
            if not slim["content"].strip():
                continue
            pdt = _parse_dt(slim["datetime"])
            if not pdt:
                continue
            got = conn.execute(
                """INSERT INTO truth_posts (post_id, account_id, handle, posted_at, content, origin)
                   VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (post_id) DO NOTHING RETURNING post_id""",
                (str(s.get("id")), account_id, slim["name"] or handle, pdt, slim["content"], slim["origin"]),
            ).fetchone()
            if got:
                added += 1
        conn.commit()
    return added


def upsert_user(account_id, handle, display_name, watch):
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO truth_users (account_id, handle, display_name, watch)
               VALUES (%s,%s,%s,%s)
               ON CONFLICT (account_id) DO UPDATE SET handle = EXCLUDED.handle,
                    display_name = EXCLUDED.display_name, watch = EXCLUDED.watch""",
            (account_id, handle, display_name, watch),
        )
        conn.commit()


# ── market-impact classification ─────────────────────────────────────────────────
# Each post is labelled high/low market impact EXACTLY ONCE. The gate: we only ever
# look at rows whose impact IS NULL, so if no new post has arrived the classifier
# makes ZERO AI calls. Posts are batched into one call to keep spend low.
#
# It used to name ONE model on ONE provider. When that account ran out of credit the
# classifier simply returned nothing, every post in that period stayed NULL, and
# because the pass only ever looked at the last 24 hours those posts then aged out
# of its window and were never labelled again, a temporary billing problem became
# permanent missing data. Hence two changes: a CHAIN of models, so one dead provider
# is not the end of it, and a backlog pass with no time window at all.
CLASSIFY_MODEL = "deepseek-v4-flash"   # cheap DeepSeek tier: still the first choice
CLASSIFY_WINDOW_H = 24                  # the HOT path: new posts as they arrive
CLASSIFY_BATCH = 15                     # posts per call
BACKLOG_EVERY_S = 900                   # drain old unlabelled posts every 15 min
BACKLOG_CHUNK = 60                      # and only this many per pass, to spread the spend
_last_backlog_at = 0.0
DEEPSEEK_BASE = "https://api.deepseek.com"

# One default per provider for this job: cheap, fast, and good enough to sort a
# tweet into two buckets. Order is the fallback order.
_FALLBACK_MODELS = (
    ("deepseek",  CLASSIFY_MODEL),
    ("openai",    "gpt-4.1-mini"),
    ("anthropic", "claude-haiku-4-5-20251001"),
    ("gemini",    "gemini-2.0-flash"),
    ("grok",      "grok-3-mini"),
    ("groq",      "llama-3.3-70b-versatile"),
    ("openrouter", "openai/gpt-4.1-mini"),
)

_classify_lock = threading.Lock()
_classify_stats = {"classified": 0, "high": 0, "low": 0, "calls": 0,
                   "last_at": None, "last_error": None, "last_model": None}

_CLASSIFY_SYSTEM = (
    "You are a financial-markets analyst. You are given recent social-media posts by "
    "high-profile political figures (chiefly Donald Trump). For EACH post decide whether "
    "it is likely to MOVE FINANCIAL MARKETS (forex, stock indices, gold, oil, bonds, "
    "crypto) in the near term.\n"
    "HIGH impact: tariffs / trade policy, Federal Reserve or interest-rate pressure, "
    "taxes, sanctions, major geopolitical or military action, energy / oil policy, direct "
    "statements about the economy, the US dollar, specific companies or markets, or key "
    "economic appointments.\n"
    "LOW impact: personal attacks, campaign rhetoric, culture-war or social topics, media "
    "criticism, reposts of praise, non-economic domestic politics, greetings, anything "
    "with no clear near-term market channel.\n"
    'Respond with ONLY a JSON object: {"results": [{"i": <index>, "impact": "high"|"low", '
    '"reason": "<=12 words"}]}, one entry per post, same order. No prose.'
)


def _deepseek_key():
    """Kept for compatibility: the admin-configured DeepSeek key."""
    return _key_for("deepseek")


def _key_holders():
    """User ids whose keys this job may spend. Community only.

    Community is bring-your-own-key: there are no app-level keys at all, and the
    user is also the operator, so their key is the only one there is and using it
    is the whole arrangement."""
    try:
        import edition
        if not edition.is_community():
            return []
        with db.connect() as conn:
            rows = conn.execute("SELECT id FROM users ORDER BY created_at LIMIT 5").fetchall()
        return [r["id"] for r in rows]
    except Exception:
        return []


def _keys_for(provider):
    """EVERY key we may use for this provider, best first: [(key, origin)].

    Which keys are eligible is decided by the edition, and the two answers are
    opposites rather than a preference order:

      · Enterprise: the app's own keys, only. A customer's key is theirs; a
        background job that serves the whole instance must never be billed to it,
        however conveniently it happens to have credit.
      · Community: the user's own keys, only. There is no app-level key on
        somebody's own box, and the person holding the key is the operator.

    A list rather than one key because a provider can hold more than one: an
    account can be valid and empty while another for the same provider works.
    """
    out, seen = [], set()
    try:
        import ai_keys
        import edition
    except Exception:
        return out

    if not edition.is_community():
        try:
            k = ai_keys.admin_key(provider)
            if k:
                out.append((k, "system"))
        except Exception:
            pass
        return out

    for uid in _key_holders():
        try:
            k = ai_keys.user_key(uid, provider)
        except Exception:
            continue
        if k and k not in seen:
            out.append((k, "user")); seen.add(k)
    return out


def _key_for(provider):
    """The first usable key, kept for callers that just want one."""
    ks = _keys_for(provider)
    return ks[0][0] if ks else None


def _selected_model():
    """Whatever the app is currently set to run on, as (provider, model).

    The operator picks a house model in Settings; a classifier that ignores it and
    insists on its own hardcoded one is the thing that broke. None if unset or
    unreadable: the chain still has its own defaults behind this."""
    try:
        with db.connect() as conn:
            row = conn.execute(
                "SELECT tier_chat_model FROM admin_settings WHERE id = 1").fetchone()
        alias = (row and row["tier_chat_model"] or "").strip()
        if not alias:
            return None
        if ":" in alias:
            p, m = alias.split(":", 1)
            return (p.strip().lower(), m.strip())
        import billing
        p, m = billing.resolve_model(alias)
        return (p, m)
    except Exception:
        return None


def _chain():
    """Models to try, best first: the selected one, then the known fallbacks.

    One entry per (model, KEY), so a provider whose system key is empty is still
    tried on the operator's own key before moving on to a different provider.
    Only entries we actually hold a key for: offering a model with no key just
    spends a round trip to be told so."""
    out, seen = [], set()
    for pm in (_selected_model(), *_FALLBACK_MODELS):
        if not pm:
            continue
        provider, model = pm
        if not provider or not model or (provider, model) in seen:
            continue
        seen.add((provider, model))
        for key, origin in _keys_for(provider):
            out.append((provider, model, key, origin))
    return out


def _ask_model(provider, model, key, system, user_msg):
    """One classification call, in whichever wire format the provider speaks.
    Returns the raw text. Raises on any failure, the caller decides what next."""
    import json as _json
    if provider == "anthropic":
        import requests as _rq
        r = _rq.post("https://api.anthropic.com/v1/messages", timeout=90,
                     headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                              "content-type": "application/json"},
                     json={"model": model, "max_tokens": 2000, "system": system,
                           "messages": [{"role": "user", "content": user_msg}]})
        data = r.json()
        if data.get("error"):
            raise RuntimeError((data["error"] or {}).get("message") or "refused")
        return "".join(b.get("text", "") for b in (data.get("content") or []))

    import ai_keys
    from openai import OpenAI
    base = ai_keys.OPENAI_WIRE.get(provider) or DEEPSEEK_BASE
    c = OpenAI(api_key=key, base_url=base, timeout=90)
    kw = {"model": model, "temperature": 0,
          "messages": [{"role": "system", "content": system},
                       {"role": "user", "content": user_msg}]}
    # JSON mode where it exists. Not every provider or model honours it, and a
    # refusal to accept the parameter must not be the end of the attempt.
    try:
        r = c.chat.completions.create(**kw, max_tokens=2000,
                                      response_format={"type": "json_object"})
    except Exception:
        r = c.chat.completions.create(**kw, max_tokens=2000)
    return r.choices[0].message.content or ""


def _parse(text, posts):
    """The model's answer → {post_id: (impact, reason)}. Tolerant of stray prose."""
    import json as _json
    import re as _re
    t = (text or "").strip()
    if not t:
        return {}
    if not t.startswith("{"):
        m = _re.search(r"\{.*\}", t, _re.S)      # fenced or chatty output
        t = m.group(0) if m else t
    try:
        data = _json.loads(t)
    except Exception:
        return {}
    out = {}
    for item in (data.get("results") if isinstance(data, dict) else data) or []:
        try:
            idx = int(item.get("i"))
            imp = "high" if str(item.get("impact", "")).lower().startswith("h") else "low"
            out[posts[idx]["post_id"]] = (imp, (item.get("reason") or "")[:200])
        except Exception:
            continue
    return out


def _classify_batch(posts, chain):
    """Classify one batch, trying each model until one answers.

    Returns (results, model_label, error, chain), `chain` reordered so a model
    that just worked is tried first next time, and a dead one is not retried
    ahead of it for every remaining batch."""
    listing = "\n".join(f"[{i}] {(p['content'] or '').strip()[:600]}"
                        for i, p in enumerate(posts))
    user_msg = f"Posts:\n{listing}\n\nReturn the JSON object."
    errors = []
    for n, (provider, model, key, origin) in enumerate(list(chain)):
        label = f"{provider}:{model}" + ("" if origin == "system" else f" ({origin} key)")
        try:
            text = _ask_model(provider, model, key, _CLASSIFY_SYSTEM, user_msg)
            _classify_stats["calls"] += 1
            res = _parse(text, posts)
            if res:
                _classify_stats["last_model"] = label
                return res, label, None, (chain[n:] + chain[:n])
            errors.append(f"{label}: unparseable answer")
        except Exception as e:
            errors.append(f"{label}: {str(e)[:120]}")
    return {}, None, "; ".join(errors) or "no model available", chain


def _classify(rows, max_posts) -> int:
    """Shared body: label these rows, remember what failed. Returns how many."""
    posts = [{"post_id": r["post_id"], "content": r["content"]} for r in rows][:max_posts]
    if not posts:
        return 0
    chain = _chain()
    if not chain:
        _classify_stats["last_error"] = "no AI key configured for any provider"
        return 0

    total = 0
    for i in range(0, len(posts), CLASSIFY_BATCH):
        batch = posts[i:i + CLASSIFY_BATCH]
        res, label, err, chain = _classify_batch(batch, chain)
        with db.connect() as conn:
            for pid, (imp, reason) in res.items():
                conn.execute(
                    "UPDATE truth_posts SET impact=%s, impact_reason=%s, classified_at=now(), "
                    "classify_model=%s, classify_error=NULL WHERE post_id=%s",
                    (imp, reason, label, pid))
            # Anything left stays NULL but records WHY: "not looked at yet" and
            # "looked at and could not be decided" are different facts.
            #
            # The attempt counter only moves when a model ACTUALLY ANSWERED and
            # skipped this post. If no model answered at all, every provider out
            # of credit, say: that is not the post's fault, and counting it would
            # retire posts from the backlog for a billing problem. That is exactly
            # the failure being fixed here, so it must not be reintroduced by the
            # thing meant to stop one bad post eating the budget.
            missed = [p["post_id"] for p in batch if p["post_id"] not in res]
            answered = label is not None
            for pid in missed:
                conn.execute(
                    "UPDATE truth_posts SET classify_attempts = classify_attempts + %s, "
                    "classify_error = %s WHERE post_id = %s",
                    (1 if answered else 0,
                     (err or "the model returned no label for this post")[:300], pid))
            conn.commit()
        if err:
            _classify_stats["last_error"] = err[:300]
        total += len(res)
        _classify_stats["classified"] += len(res)
        _classify_stats["high"] += sum(1 for v in res.values() if v[0] == "high")
        _classify_stats["low"] += sum(1 for v in res.values() if v[0] == "low")
    if total:
        _classify_stats["last_at"] = datetime.now(timezone.utc).isoformat()
    return total


def classify_unclassified(within_hours=CLASSIFY_WINDOW_H, max_posts=90) -> int:
    """THE GATE. Classify recent posts with no impact label yet, nothing else.
    No unclassified post ⇒ no AI call. Used for new posts as they are scraped."""
    with _classify_lock:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT post_id, content FROM truth_posts "
                "WHERE impact IS NULL AND posted_at >= now() - make_interval(hours => %s) "
                "ORDER BY posted_at DESC LIMIT %s",
                (within_hours, max_posts)).fetchall()
        return _classify(rows, max_posts)


def classify_backlog(max_posts=400, max_attempts=3) -> dict:
    """Every unlabelled post, however old. No time window.

    This is what the 24-hour gate can never do: posts that went unlabelled while
    a provider was refusing calls are, by the time anyone notices, older than the
    window that would have picked them up. Skips posts already tried repeatedly,
    so one unparseable post cannot absorb the whole budget on every run."""
    with _classify_lock:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT post_id, content FROM truth_posts "
                "WHERE impact IS NULL AND classify_attempts < %s "
                "ORDER BY posted_at DESC LIMIT %s",
                (max_attempts, max_posts)).fetchall()
            left = conn.execute(
                "SELECT count(*) AS n FROM truth_posts WHERE impact IS NULL").fetchone()["n"]
        pending = len(rows)
        done = _classify(rows, max_posts)
    with db.connect() as conn:
        still = conn.execute(
            "SELECT count(*) AS n FROM truth_posts WHERE impact IS NULL").fetchone()["n"]
    return {"attempted": pending, "classified": done,
            "unclassified_before": left, "unclassified_now": still,
            "error": _masked(_classify_stats.get("last_error"))}


def _masked(text):
    """Which models do this is ours. This answers anyone with an API key, so no names."""
    if not text:
        return text
    import ai_keys
    return ai_keys.mask_names(text)


def classify_status() -> dict:
    """Classifier health/counters + how many posts remain unlabelled."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT count(*) FILTER (WHERE impact IS NULL) AS unclassified, "
            "count(*) FILTER (WHERE impact='high') AS high, "
            "count(*) FILTER (WHERE impact='low') AS low, "
            "count(*) FILTER (WHERE impact IS NULL AND classify_attempts > 0) AS failed "
            "FROM truth_posts").fetchone()
    chain = _chain()
    # Session counters FIRST, so the database totals win the merge. Both dicts
    # carry "high"/"low" and they mean different things, this pass versus all
    # time: and it was the running total that was being reported as the total.
    stats = {k: v for k, v in _classify_stats.items() if k != "last_model"}
    stats["last_error"] = _masked(stats.get("last_error"))
    return {**stats,
            "key_configured": bool(chain),
            "unclassified": row["unclassified"], "tried_and_failed": row["failed"],
            "high": row["high"], "low": row["low"],
            "this_pass": {"classified": _classify_stats["classified"],
                          "high": _classify_stats["high"], "low": _classify_stats["low"]}}


# ── time windows ────────────────────────────────────────────────────────────────
def _window(minutes=0, hours=0, days=0, range=None):
    import pretend_time
    return pretend_time.cap(*_window_raw(minutes, hours, days, range))


def _window_raw(minutes=0, hours=0, days=0, range=None):
    # Windows are measured from pretend_time.now(), which is the real clock
    # unless the request asked to be answered as of some past moment. A
    # replay measuring "the last six hours" from TODAY would return nothing
    # but rows the middleware then deletes.
    import pretend_time
    now = pretend_time.now()
    # `last-N-unit` is understood by every data API, so "the last three weeks"
    # is the same request here as anywhere else. Checked before the named
    # presets so it cannot be shadowed by one.
    import time_range
    _last = time_range.parse(range)
    if _last:
        return now - _last, None
    if range:
        r = range.lower()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if r == "today":
            return start, None
        if r == "yesterday":
            return start - timedelta(days=1), start
        if r == "this_week":
            return start - timedelta(days=now.weekday()), None
        if r == "last_7_days" or r == "week":
            return now - timedelta(days=7), None
        if r == "last_30_days" or r == "month":
            return now - timedelta(days=30), None
    total = (minutes or 0) + (hours or 0) * 60 + (days or 0) * 1440
    if total <= 0:
        total = 1440   # default: last 24h
    return now - timedelta(minutes=total), None


def _rows(account_id, since, until, limit, impact=None):
    q = ("SELECT post_id, handle, posted_at, content, origin, impact, impact_reason, "
         "       classify_attempts, classify_error "
         "FROM truth_posts WHERE account_id = %s AND posted_at >= %s")
    args = [account_id, since]
    if until:
        q += " AND posted_at <= %s"
        args.append(until)
    if impact == "unclassified":
        q += " AND impact IS NULL"
    elif impact:
        q += " AND impact = %s"
        args.append(impact)
    q += " ORDER BY posted_at DESC LIMIT %s"
    args.append(limit)
    with db.connect() as conn:
        rows = conn.execute(q, args).fetchall()
    # An unlabelled post says so. It used to come back with impact null, which a
    # reader has to guess at, "not market-moving" and "we could not tell" are
    # different facts, and only one of them is a judgement we actually made.
    return [{"post_id": r["post_id"], "handle": r["handle"],
             "datetime": r["posted_at"].isoformat(), "content": r["content"],
             "origin": r["origin"],
             "impact": r["impact"] or "unclassified",
             "impact_reason": r["impact_reason"] or (
                 f"not classified: {r['classify_error']}" if r["classify_error"]
                 else "not classified yet"),
             "classified": r["impact"] is not None}
            for r in rows]


# ── public query (the API/agent entry point) ────────────────────────────────────
def query(user="trump", minutes=0, hours=0, days=0, range=None, limit=100, impact=None):
    """Recent posts in a window. `impact` filters by market impact: 'high' returns
    only market-moving posts (the cheap way to skip noise), 'low' the rest, None
    all. Impact is set by the background DeepSeek gate; brand-new posts may be
    briefly unlabelled (so excluded by a 'high' filter until the next classify pass)."""
    acct = resolve_account(user)
    if not acct:
        return {"error": f"no Truth Social user matching '{user}'"}
    since, until = _window(minutes, hours, days, range)
    impact = (impact or "").strip().lower() or None
    if impact not in (None, "high", "low", "unclassified"):
        impact = None

    # not watched (and never fetched) → fetch fresh on demand and cache
    fresh = False
    if not acct.get("watch"):
        try:
            statuses = tw.fetch_page(_sess(), acct["account_id"], limit=40)
            save_posts(acct["account_id"], acct["handle"], statuses)
            upsert_user(acct["account_id"], acct["handle"], acct.get("display_name"), False)
            fresh = True
            if impact:                 # on-demand user + impact filter → label now so it's usable
                classify_unclassified()
        except Exception:
            pass

    posts = _rows(acct["account_id"], since, until, limit, impact=impact)
    return {"user": acct["handle"], "display_name": acct.get("display_name"),
            "watched": bool(acct.get("watch")), "on_demand": fresh,
            "impact_filter": impact,
            "window": {"since": since.isoformat(), "until": until.isoformat() if until else None},
            "count": len(posts), "posts": posts}


def list_users():
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT u.account_id, u.handle, u.display_name, u.watch, u.last_checked,
                      (SELECT count(*) FROM truth_posts p WHERE p.account_id = u.account_id) AS posts
               FROM truth_users u ORDER BY u.watch DESC, u.handle""").fetchall()
    return [{"account_id": r["account_id"], "handle": r["handle"], "display_name": r["display_name"],
             "watch": r["watch"], "posts": r["posts"],
             "last_checked": r["last_checked"].isoformat() if r["last_checked"] else None} for r in rows]


def watch(user):
    acct = resolve_account(user)
    if not acct:
        return {"error": f"no Truth Social user matching '{user}'"}
    upsert_user(acct["account_id"], acct["handle"], acct.get("display_name"), True)
    try:
        save_posts(acct["account_id"], acct["handle"], tw.fetch_page(_sess(), acct["account_id"], limit=40))
    except Exception:
        pass
    return {"ok": True, "watching": acct["handle"], "account_id": acct["account_id"]}


def unwatch(user):
    acct = resolve_account(user)
    if not acct:
        return {"error": f"no Truth Social user matching '{user}'"}
    upsert_user(acct["account_id"], acct["handle"], acct.get("display_name"), False)
    return {"ok": True, "unwatched": acct["handle"]}


# ── background listener ──────────────────────────────────────────────────────────
_started = False

# Switching a module off must actually switch it off. `_stop` is what makes the
# difference between "nothing reads this any more" and "this has stopped": the
# loop checks it, and waits on it instead of sleeping, so a disable takes effect
# at once rather than after the current interval.
_stop = threading.Event()
_last_poll_at = None      # the heartbeat: when the loop last completed a pass
_last_error = None
_last_error_at = None


def status() -> dict:
    """Worker health, in the shape every other fetcher reports.

    This did not exist. The admin panel calls `status()` on each source, and a
    module that does not answer was rendered as "not running", so a fetcher
    that had been polling happily for hours showed up dead, and switching the
    module off and on again looked like it had failed to start."""
    from datetime import datetime, timezone
    with db.connect() as conn:
        # posted_at is when Trump wrote it; fetched_at is when we saw it. The
        # panel is about US, so the freshness figures come off fetched_at.
        c = conn.execute(
            "SELECT count(*) AS total, max(posted_at) AS newest, "
            "count(*) FILTER (WHERE fetched_at >= now() - interval '24 hours') AS last_24h "
            "FROM truth_posts").fetchone()
        watching = conn.execute(
            "SELECT count(*) AS n FROM truth_users WHERE watch = true").fetchone()["n"]
    age = (datetime.now(timezone.utc) - _last_poll_at).total_seconds() if _last_poll_at else None
    iso = lambda d: d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if d else None
    return {
        "running": _started,
        # One missed cycle is a slow page, not a fault. Three is a fault.
        "healthy": bool(age is not None and age <= POLL_S * 3),
        "last_fetch_at": iso(_last_poll_at),
        "age_seconds": round(age, 1) if age is not None else None,
        "poll_interval_seconds": POLL_S,
        "watching_accounts": watching,
        "posts_total": c["total"],
        "posts_last_24h": c["last_24h"],
        "newest_post_at": iso(c["newest"]),
        "last_error": _last_error,
        "last_error_at": iso(_last_error_at),
    }


def stop_fetcher():
    """Stop the loop. Idempotent, and safe to call when it never started."""
    global _started
    _stop.set()
    _started = False


def ensure_seed():
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO truth_users (account_id, handle, display_name, watch) "
            "VALUES (%s,%s,%s,true) ON CONFLICT (account_id) DO NOTHING",
            (SEED["account_id"], SEED["handle"], SEED["display_name"]),
        )
        conn.commit()


def start_listener():
    global _started
    if _started:
        return
    _started = True
    _stop.clear()
    try:
        ensure_seed()
    except Exception:
        pass
    threading.Thread(target=_loop, daemon=True).start()


def _loop():
    global _last_poll_at, _last_error, _last_error_at
    from datetime import datetime, timezone
    while not _stop.is_set():
        try:
            with db.connect() as conn:
                users = conn.execute(
                    "SELECT account_id, handle FROM truth_users WHERE watch = true").fetchall()
            for u in users:
                try:
                    statuses = tw.fetch_page(_sess(), u["account_id"], limit=20)
                    save_posts(u["account_id"], u["handle"], statuses)
                    with db.connect() as conn:
                        conn.execute("UPDATE truth_users SET last_checked = now() WHERE account_id = %s",
                                     (u["account_id"],))
                        conn.commit()
                except Exception:
                    pass
                _stop.wait(2)          # space out multiple users
            # Label any freshly-scraped posts (and, on the first pass, the 24h
            # backfill). No-op with zero AI calls when nothing is unclassified.
            try:
                classify_unclassified()
            except Exception:
                pass
            # Then chip away at anything older that never got labelled. This is
            # what makes an outage temporary rather than permanent: while every
            # provider was refusing calls nothing could be labelled, and the
            # 24-hour gate would never look at those posts again. This one does,
            # so the backlog drains by itself the moment a key works again.
            # Costs nothing when the backlog is empty, the query returns no rows
            # and no call is made.
            global _last_backlog_at
            if (_time.time() - _last_backlog_at) >= BACKLOG_EVERY_S:
                _last_backlog_at = _time.time()
                try:
                    out = classify_backlog(max_posts=BACKLOG_CHUNK)
                    if out.get("classified"):
                        print(f"[truth] backlog: labelled {out['classified']}, "
                              f"{out['unclassified_now']} still unlabelled", flush=True)
                except Exception:
                    pass
            # Stamped at the END of a pass, so the heartbeat means "a cycle
            # finished", not "a cycle was attempted".
            _last_poll_at = datetime.now(timezone.utc)
            _last_error = None
        except Exception as e:
            _last_error = str(e)[:300]
            _last_error_at = datetime.now(timezone.utc)
        _stop.wait(POLL_S)
