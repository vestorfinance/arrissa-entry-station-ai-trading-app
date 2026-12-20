"""What the trader knows before deciding anything.

Autopilot used to decide from candles and whatever the journal happened to say. Nothing
told it the Fed odds had doubled overnight, that payrolls were two hours away, or that
the client had asked about gold that morning. Every one of those facts was already in
this system, so a person at the same desk would have known them and it did not.

This gathers it all and keeps it small, because it is read on every sitting and every
token here is paid for several times in a turn. A digest answers "what is going on" and
the model can ask a tool for the detail. Nothing here is a verdict: no bias, no score,
no "this means buy". That part is the model's job.

Modules are reached through their registered tools, since core may never import one, so
an uninstalled module is just a source marked unavailable. A source that is broken says
so instead of quietly looking like a calm market.
"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import db

CACHE_S = 45
_cache = {}
_cache_lock = threading.Lock()

NEWS_HOURS = 12
UPCOMING_HOURS = 24
RELEASED_HOURS = 6


def _now():
    return datetime.now(timezone.utc)


def _tool(name, args, uid):
    import agent
    key = (name, json.dumps(args, sort_keys=True))
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_S:
            return hit[1]
    try:
        out = agent.execute_tool(name, dict(args), uid)
    except Exception as e:
        out = {"error": str(e)[:160]}
    if not isinstance(out, dict):
        out = {"error": "no data"}
    with _cache_lock:
        _cache[key] = (time.monotonic(), out)
    return out


def _when(raw):
    """A timestamp from a source, as an aware datetime, or None."""
    try:
        d = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _ago(raw, now=None):
    d = _when(raw)
    return round(((now or _now()) - d).total_seconds() / 60) if d else None


def _problem(out):
    """Why a source has nothing to give, in a few words, or None if it is fine."""
    err = str(out.get("error") or "")
    if not err:
        return None
    if "unknown tool" in err:
        return "not installed"
    if "stale" in err:
        days = None
        try:
            days = round(float(err.split("last saved ")[1].split("s ago")[0]) / 86400)
        except (IndexError, ValueError):
            pass
        return f"not updating (last data {days} days ago)" if days else "not updating"
    return err[:90]


# ── the sources ───────────────────────────────────────────────────────────────
def news(uid, since=None) -> dict:
    out = _tool("news", {"hours": NEWS_HOURS, "impact": "high", "limit": 8}, uid)
    bad = _problem(out)
    if bad:
        return {"unavailable": bad}
    rows = []
    for a in out.get("articles") or []:
        d = _when(a.get("time"))
        if since and d and d <= since:
            continue
        rows.append({"min_ago": _ago(d), "title": str(a.get("title") or "")[:110],
                     "about": (a.get("instruments") or [])[:4]})
    return {"high_impact": rows}


def truth(uid, since=None) -> dict:
    out = _tool("truth_posts", {"hours": 24, "impact": "high", "limit": 3}, uid)
    bad = _problem(out)
    if bad:
        return {"unavailable": bad}
    rows = []
    for p in out.get("posts") or []:
        d = _when(p.get("datetime"))
        if since and d and d <= since:
            continue
        rows.append({"min_ago": _ago(d), "said": str(p.get("content") or "")[:200],
                     "why_it_matters": str(p.get("impact_reason") or "")[:90]})
    return {"market_moving_posts_24h": rows}


def calendar(uid, since=None, hours=UPCOMING_HOURS) -> dict:
    now = _now()
    out = _tool("economic_calendar", {"impact": "high", "hours": hours, "limit": 8}, uid)
    bad = _problem(out)
    if bad:
        return {"unavailable": bad}
    upcoming = [{"in_min": -_ago(e.get("time"), now) if _ago(e.get("time"), now) is not None else None,
                 "event": f"{e.get('currency')} {e.get('event')}", "forecast": e.get("forecast"),
                 "previous": e.get("previous")}
                for e in out.get("events") or [] if not e.get("released")]
    released = []
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT event, currency, event_time, actual, forecast, previous FROM calendar_events "
                "WHERE lower(impact) = 'high' AND event_time BETWEEN %s AND now() "
                "AND actual IS NOT NULL ORDER BY event_time DESC LIMIT 6",
                (since or now - timedelta(hours=RELEASED_HOURS),)).fetchall()
        released = [{"min_ago": _ago(r["event_time"], now), "event": f"{r['currency']} {r['event']}",
                     "actual": r["actual"], "forecast": r["forecast"], "previous": r["previous"]}
                    for r in rows]
    except Exception:
        pass
    return {"coming_up": upcoming, "just_released": released}


def fed(uid) -> dict:
    out = _tool("fedwatch", {}, uid)
    bad = _problem(out)
    if bad:
        return {"unavailable": bad}
    # The odds and how far they have moved: a repricing is the news, the level is not.
    def short(col):
        return col.split("|")[0].replace("_", " ")
    odds = {}
    for row in out.get("distribution") or []:
        if float(row.get("now") or 0) < 1:
            continue
        odds[str(row.get("target_rate_bps"))] = {
            short(k): v for k, v in row.items()
            if k not in ("target_rate_bps", "is_current") and v is not None}
    return {"target_rate_bps": out.get("current_target_rate_bps"), "next_meeting": out.get("next_meeting"),
            "next_meeting_odds_pct": out.get("summary"), "odds_by_rate_and_how_they_moved": odds}


def yields(uid) -> dict:
    us = _tool("bond_yields", {"currency": "USD", "lookback": 1}, uid)
    bad = _problem(us)
    if bad:
        return {"unavailable": bad}
    def row(y):
        return {"yield": y.get("last"), "change": y.get("change")}
    curve = {str(y.get("tenor")): row(y) for y in us.get("yields") or []
             if y.get("tenor") in ("2Y", "5Y", "10Y", "30Y") and y.get("kind") == "govbond"}
    out = {"us": curve, "note": (us.get("market") or {}).get("note")}
    try:
        out["us_2s10s"] = round(float(curve["10Y"]["yield"]) - float(curve["2Y"]["yield"]), 3)
    except (KeyError, TypeError, ValueError):
        pass
    abroad = _tool("bond_yields", {"tenor": "10Y", "lookback": 1}, uid)
    ten = {str(y.get("currency")): row(y) for y in abroad.get("yields") or []
           if y.get("currency") != "USD" and y.get("kind") == "govbond"}
    if ten:
        out["ten_year_abroad"] = ten
    return out


def sentiment(uid, symbols=()) -> dict:
    out = _tool("sentiment", {}, uid)
    bad = _problem(out)
    if bad:
        return {"unavailable": bad}
    want = {str(s).upper() for s in symbols}
    rows = out.get("sentiment") or out.get("symbols") or out.get("rows") or []
    crowd = {}
    for r in rows:
        sym = str(r.get("symbol") or "").upper()
        if not want or sym in want:
            crowd[sym] = {"long_pct": r.get("long_percent"), "short_pct": r.get("short_percent")}
    return {"retail_crowd": crowd}


def central_banks(uid, symbols=()) -> dict:
    """What the market prices for the next decision of each central bank, and the rate
    divergence of the pairs on the screen: how the gap between a pair's two banks is
    priced to change. A paid module, so on most installs it is simply absent."""
    args = {"view": "digest"}
    if symbols:
        args["symbol"] = ",".join(str(s) for s in symbols)
    out = _tool("central_banks", args, uid)
    bad = _problem(out)
    if bad:
        return {"unavailable": bad}
    return {"next_decisions": out.get("next_decisions") or [],
            "pair_divergence": out.get("divergence") or [], "read": out.get("read")}


def economic_state(uid, symbols=()) -> dict:
    """The economic state behind the pairs on the screen, facts only: which currency should pay more
    over 12 months and which way the drivers push the rate gap. A paid module, absent on most installs."""
    args = {"view": "digest"}
    if symbols:
        args["symbol"] = ",".join(str(s) for s in symbols)
    out = _tool("economic_state", args, uid)
    bad = _problem(out)
    if bad:
        return {"unavailable": bad}
    return {"pairs": out.get("pairs") or [], "based_on": out.get("based_on"), "read": out.get("read")}


# Sources a paid module adds. Each is read, listed and named in the prompts only where
# its module is installed: an install that never bought it should not see "Central
# Banks: not installed" among its feeds as though something had broken, and the model
# should not be told about data it cannot have.
OPTIONAL_SOURCES = (("central_banks", "Central Banks", "central bank pricing and each pair's "
                                                       "rate divergence"),
                    ("sessions", "Trading Sessions", "the trading session and how each instrument usually "
                                                     "moves in it"),
                    ("economic_state", "Economic State Engine", "the economic state behind each major pair "
                                                                "(which currency should pay more and which way "
                                                                "the rate gap is pushed)"))


def optional_sources() -> list:
    """The optional sources installed here: (key, name, phrase)."""
    try:
        import registry
        return [o for o in OPTIONAL_SOURCES if registry.has_tool(o[0])]
    except Exception:
        return []


def with_optional(phrase: str, anchor: str) -> str:
    """`phrase` with the installed optional sources named after `anchor` (which must
    appear in it), so a list of what the trader reads stays true on every install."""
    extra = [o[2] for o in optional_sources()]
    if not extra or anchor not in phrase:
        return phrase
    return phrase.replace(anchor, f"{anchor}, {', '.join(extra)}", 1)


def watch_list() -> dict:
    """The day's system watch list, and the daily market scan where it ran."""
    out = {}
    try:
        with db.connect() as conn:
            w = conn.execute("SELECT symbols, run_slot FROM daily_watch_lists WHERE status = 'ok' "
                             "AND run_date >= (now() - interval '1 day')::date "
                             "ORDER BY created_at DESC LIMIT 1").fetchone()
            s = conn.execute("SELECT summary, picks FROM daily_market_scans WHERE status = 'ok' "
                             "AND scan_date >= (now() - interval '1 day')::date "
                             "ORDER BY created_at DESC LIMIT 1").fetchone()
    except Exception:
        return out
    if w and isinstance(w["symbols"], dict):
        out["todays_watch_list"] = {
            sym: {"why": str(v.get("why") or "")[:70], "support": (v.get("support") or [])[:2],
                  "resistance": (v.get("resistance") or [])[:2]}
            for sym, v in list(w["symbols"].items())[:10] if isinstance(v, dict)}
    if s and s["summary"]:
        out["todays_market_scan"] = str(s["summary"])[:400]
    return out


# ── the client ────────────────────────────────────────────────────────────────
def client(goal) -> dict:
    """Who this is for. Their standing instructions, what they have told the assistant,
    their risk rules, what they have been asking about, and what they are holding
    themselves: all of it already in this system, none of it ever shown to the trader."""
    uid, gid = goal["user_id"], goal["id"]
    out = {}
    try:
        with db.connect() as conn:
            mem = conn.execute("SELECT content FROM user_memory WHERE user_id = %s", (uid,)).fetchone()
            pref = conn.execute("SELECT agent_instructions, default_trade_style, default_risk_pct "
                                "FROM user_prefs WHERE user_id = %s", (uid,)).fetchone()
            chats = conn.execute(
                "SELECT messages FROM chats WHERE user_id = %s AND updated_at > now() - interval '48 hours' "
                "ORDER BY updated_at DESC LIMIT 3", (uid,)).fetchall()
            past = conn.execute(
                "SELECT title, outcome, outcome_note FROM goals WHERE user_id = %s AND id <> %s "
                "AND outcome IS NOT NULL ORDER BY updated_at DESC LIMIT 3", (uid, gid)).fetchall()
    except Exception:
        return out
    if mem and mem["content"]:
        out["what_they_have_told_me"] = str(mem["content"]).strip()[:2000]
    if pref:
        if pref["agent_instructions"]:
            out["their_standing_instructions"] = str(pref["agent_instructions"])[:800]
        if pref["default_trade_style"]:
            out["usual_style"] = pref["default_trade_style"]
    asks = []
    for c in chats:
        for m in reversed(c["messages"] or []):
            if isinstance(m, dict) and m.get("role") == "user" and m.get("text"):
                asks.append(str(m["text"])[:100])
                if len(asks) >= 5:
                    break
        if len(asks) >= 5:
            break
    if asks:
        out["recently_asked_the_assistant"] = asks
    if past:
        out["earlier_goals"] = [{"goal": p["title"], "ended": p["outcome"],
                                 "note": str(p["outcome_note"] or "")[:90]} for p in past]
    try:
        import agent
        import autopilot_guard as guard
        acct = guard._account(goal)
        rules = agent.risk_profile_summary(uid, [{"account": acct}] if acct else [])
        if rules:
            out["their_risk_rules"] = " ".join(str(rules).split())[:400]
    except Exception:
        pass
    return out


def held_by_hand(goal) -> dict:
    """What is on the account that this goal did not open, and what was traded by hand
    lately. Same account, same money: a long gold position the client opened this morning
    is part of the risk whether or not the goal owns it."""
    import autopilot_guard as guard
    import user_session
    out = {}
    try:
        with db.connect() as conn:
            mine = {str(r["position_id"]) for r in conn.execute(
                "SELECT position_id FROM goal_positions WHERE goal_id = %s", (goal["id"],)).fetchall()}
        with user_session.as_user(goal["user_id"]):
            t = guard._trader(goal)
            pos = t.positions() or []
            out["open_on_the_account_not_mine"] = [
                {"symbol": p.get("instrument"), "side": "buy" if int(p.get("type") or 0) % 2 == 0 else "sell",
                 "volume": p.get("volume"), "profit": p.get("profit")}
                for p in pos if str(p.get("position_id")) not in mine][:8]
            bal = t.balance() or {}
            out["account"] = {k: bal.get(k) for k in ("balance", "equity", "margin_free", "currency")
                              if bal.get(k) is not None}
    except Exception as e:
        out["account_read_failed"] = str(e)[:90]
    return out


# ── putting it together ───────────────────────────────────────────────────────
SOURCE_NAMES = (("news", "News"), ("calendar", "Calendar"), ("fed_watch", "Fed Watch"),
                ("yields", "Yields"), ("truth_social", "Truth Social"), ("sentiment", "Sentiment"))


def sessions(uid, symbols=()) -> dict:
    """The session on now and, for the instruments on the screen, how busy they usually are in it
    and how they are moving so far against that. A free module; absent where not installed."""
    args = {"view": "digest"}
    if symbols:
        args["symbols"] = ",".join(str(s) for s in list(symbols)[:8])
    out = _tool("sessions", args, uid)
    bad = _problem(out)
    if bad:
        return {"unavailable": bad}
    return out


def _optional(uid, symbols=()) -> dict:
    out = {}
    for key, _name, _phrase in optional_sources():
        if key == "central_banks":
            out[key] = central_banks(uid, symbols)
        elif key == "sessions":
            out[key] = sessions(uid, symbols)
        elif key == "economic_state":
            out[key] = economic_state(uid, symbols)
    return out


def market(goal, symbols=()) -> dict:
    uid = goal["user_id"]
    out = {"news": news(uid), "truth_social": truth(uid), "calendar": calendar(uid),
           "fed_watch": fed(uid), "yields": yields(uid), "sentiment": sentiment(uid, symbols)}
    out.update(_optional(uid, symbols))
    out.update(watch_list())
    return out


def source_status(intel) -> list:
    """What it could actually read, for the client to see. "It uses all the data" should
    be checkable, and a dead feed should be visible instead of silently missing."""
    rows = []
    for key, name in SOURCE_NAMES + tuple((o[0], o[1]) for o in optional_sources()):
        bad = (intel.get(key) or {}).get("unavailable")
        rows.append({"name": name, "ok": not bad, "note": bad})
    return rows


def sources_now(goal) -> list:
    """The check a sitting makes, made now, for the goal page. The page used to show what
    the last sitting saw, so Sentiment came back and still read "not updating (last data
    101 days ago)" until the trader next sat down. Cached like every read here."""
    uid = goal["user_id"]
    return source_status({"news": news(uid), "truth_social": truth(uid), "calendar": calendar(uid),
                          "fed_watch": fed(uid), "yields": yields(uid), "sentiment": sentiment(uid),
                          **_optional(uid)})


def since_last_sitting(goal, since) -> dict:
    """What is new, for a glance. Small on purpose: this goes to a cheap model and only
    has to answer whether anything has changed enough to sit down."""
    uid = goal["user_id"]
    out = {}
    n = news(uid, since=since)
    out["news"] = n.get("high_impact", []) if not n.get("unavailable") else []
    t = truth(uid, since=since)
    out["truth_social"] = t.get("market_moving_posts_24h", []) if not t.get("unavailable") else []
    c = calendar(uid, since=since, hours=3)
    out["calendar_next_3h"] = c.get("coming_up", [])
    out["calendar_released"] = c.get("just_released", [])
    return out
