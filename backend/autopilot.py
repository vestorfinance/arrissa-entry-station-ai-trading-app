"""The desk: a goal worked the way a trader works it, with the model as the trader.

Every decision here is the model's: what to trade, which way, how big inside the limits,
where the stop goes, when it moves, when to get out, and when to look again. Code carries
those decisions out and does nothing else on its own account. The one exception is the
limits the client set themselves (loss limit, time up, what may be traded, every position
keeps a stop), which are enforced in code because a promise about money cannot depend on
a model behaving. There is no break-even at 1R, no trailing rule, no scanner picking
trades. If the model does not manage a position, nobody does.

Thinking costs money and a market mostly does nothing, so there are three speeds:

  the look     every 30 to 60 seconds, plain Python, free. Settles the book, checks the
               loss limit and the clock, notices trades that closed.
  the glance   a cheap model, no tools, a very small prompt, about a tenth of a cent. It
               sees what has changed and decides whether anything needs a proper sitting,
               and when it wants to glance again. This is what keeps a five minute review
               from being a twelve cent review every five minutes all day.
  the sitting  the real model with everything the platform knows in front of it (see
               autopilot_brief) and the analysis agents to call. A trade rests on a read
               made here, across news, calendar, rates and positioning, not on candles.

What brings it to the desk without a glance is what it already decided mattered or what
cannot wait: a watch it set, the client, a closed trade, a position with no stop, the
goal running out while it still holds something.

A goal cannot die quietly. A live goal has a next look by database constraint, a worker
that dies releases its lease, and autopilot_watchdog distrusts all of it.
"""
import json
import os
import re
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import db
import autopilot_brief as brief
import autopilot_guard as guard
import autopilot_hunt as hunt
import autopilot_paper as paper
import autopilot_plan as planner
import autopilot_watch as watcher
import registry

TICK = 5                        # how often the loop looks for a due goal
BOOT_DELAY = 45
MAX_WORKERS = 8                 # goals stepping at once. One long turn must not stop
                                # another user's positions being looked after.
LEASE_S = 120                   # renewed every HEARTBEAT_S while a step runs
HEARTBEAT_S = 30

MIN_SLEEP = 15
HARD_CEIL = 24 * 3600
LOOK_HOLDING = 30               # something open: this is money at risk
LOOK_FLAT = 60
CLOSED_MAX = 6 * 3600           # markets shut: sleep to the open, but keep checking in

# How often it glances, by style. Tighter as time runs out: never let one gap eat more
# than 1/30th of what is left. It may ask for sooner, or up to LATER_FACTOR times later.
REVIEW_MINUTES = {"scalp": 5, "intraday": 15, "swing": 60, "position": 240}
REVIEW_FLOOR_MIN = 3
LATER_FACTOR = 2
REQUEST_FLOOR_S = 120           # the soonest it may ask to look again
MIN_TURN_GAP_S = 60             # what can wait a moment waits this long after a sitting
MAX_ROUNDS = 10                 # model calls in one sitting
RESULT_LIMIT = 8000             # characters of one tool result, re-sent on every later call
GLANCE_GAP_S = 120              # a burst of small events is one glance, not ten

# However quiet it says things are, it reads the whole market at least this often. A
# cheap model saying "nothing" forever would be a goal that has stopped trading.
SIT_DOWN_MINUTES = {"scalp": 30, "intraday": 60, "swing": 240, "position": 720}

# Bells on open positions. They do not do anything to the position: they bring the model
# to look at it. What happens at +1R is its decision.
BELL_R = (1.0, 2.0)
BELL_DANGER_R = -0.6
BELL_TARGET = 0.85
BELL_COOLDOWN_S = 600
RENOTIFY_S = 900                # the same problem on the same position, at most this often

WEEKEND_FLATTEN_MIN = 5         # the client's "out before the weekend", as a last resort

WORKER = f"{socket.gethostname()}:{os.getpid()}"

_stop = threading.Event()
_pool = None
_busy = set()
_busy_lock = threading.Lock()
_last_error = None
_last_run = None


def _now():
    return datetime.now(timezone.utc)


def _style(goal) -> str:
    return ((goal.get("plan") or {}).get("soft") or {}).get("style") or "intraday"


def _account(goal):
    return guard._account(goal)


def _f(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


# Numbers in its own sentences that are prices, not "M15", "20-bar", "13:30", "2%" or "50 EMA".
_PRICE = re.compile(r"(?<![\w.:,/-])\d[\d,]*(?:\.\d+)?(?![\w:%/-])"
                    r"(?!\s*(?:pips?|points?|pts|minutes?|mins?|hours?|hrs?|days?|bars?|candles?|lots?|"
                    r"sessions?|ema|sma|rsi|atr|of\b))", re.I)
PRICE_NEAR = 0.003              # an alarm this close to the level is an alarm for that level
TOLD_AGAIN_S = 600              # one refusal a sitting, so it cannot burn rounds on this
REPLAN_TRIES = 2                # sittings to rewrite the plan after the client changes its terms


def _prices_in(text) -> list:
    out = []
    for m in _PRICE.finditer(str(text or "")[:500]):
        raw = m.group(0).replace(",", "")
        try:
            v = float(raw)
        except ValueError:
            continue
        places = len(raw.split(".")[1]) if "." in raw else 0
        if v >= 100 or places >= 3 or (v >= 10 and places >= 1):
            out.append(v)
    return out


def _word_price(v) -> str:
    return format(v, ",.10g")


def _unbacked_prices(goal_id, waiting_for, working=None) -> list:
    """Prices it told the client it is waiting for with no watch or pending order near them.
    Nothing would tell it when they trade: it would find out at its next regular look, and a
    break it wanted to catch could be a quarter of an hour old by then."""
    lines = [waiting_for] if isinstance(waiting_for, str) else (waiting_for or [])
    wanted = [p for line in lines for p in _prices_in(line)]
    if not wanted:
        return []
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT source FROM goal_watches WHERE goal_id = %s AND enabled AND note NOT LIKE 'auto:%%' "
            "AND (expires_at IS NULL OR expires_at > now())", (goal_id,)).fetchall()
        pending = conn.execute("SELECT intent FROM goal_positions WHERE goal_id = %s AND closed_at IS NULL "
                               "AND intent->>'kind' = 'pending'", (goal_id,)).fetchall()
    have = [v for r in rows for v in _prices_in(r["source"])]
    for order in list(working or []) + [r["intent"] or {} for r in pending]:
        for k in ("price", "open_price", "entry", "entry_price", "limit_price", "stop_price"):
            v = _f(order.get(k)) if isinstance(order, dict) else None
            if v:
                have.append(v)
    missing = [p for p in wanted if not any(abs(h - p) <= p * PRICE_NEAR for h in have)]
    return list(dict.fromkeys(missing))


def _unbacked_reason(goal, view, working=None) -> str | None:
    """Why to sit down, for a goal already running on a promise with nothing behind it. Once for
    a given set of prices: if it still will not set them, the client is told, it is not woken
    all day at their expense."""
    missing = _unbacked_prices(goal["id"], view.get("waiting_for"), working)
    if not missing or view.get("unbacked_nudged") == missing:
        return None
    # One wake for both rules: a goal that will not set a level is not woken twice for it.
    _save_view(goal["id"], {"unbacked_nudged": missing, "idle_nudged": True})
    return (f"you told the client you are waiting for {', '.join(_word_price(p) for p in missing)}, "
            "but no watch or pending order is set there, so set one for each")


# "Placed a buy stop", "Setting a pending sell stop", "Holding two longs": a claim that something is
# in place now. "Will place", "to set", "waiting to enter" are plans, not claims.
_CLAIM = re.compile(r"\b(placed|placing|set|setting|holding|entered|opened|took|taken|bought|sold)\b[^.;]{0,60}?"
                    r"\b(buy|sell|long|short|order|position)s?\b", re.I)
_PLAN = re.compile(r"\b(will|to|plan|planning|going|would|could|may|might|if|when|until|waiting)\W+(\w+\W+)?$", re.I)


def _claims_orders(text) -> bool:
    s = str(text or "")
    return any(not _PLAN.search(s[max(0, m.start() - 24):m.start()]) for m in _CLAIM.finditer(s))


def _anything_in_place(goal_id) -> bool:
    with db.connect() as conn:
        return conn.execute("SELECT 1 FROM goal_positions WHERE goal_id = %s AND closed_at IS NULL "
                            "AND position_id NOT LIKE 'pending:%%' LIMIT 1", (goal_id,)).fetchone() is not None


def _nothing_set(goal_id) -> bool:
    """Flat, with no level that can wake it and no order working: only its regular looks would
    bring it back. A trader at a desk always knows the price that would make them act."""
    with db.connect() as conn:
        watch = conn.execute(
            "SELECT 1 FROM goal_watches WHERE goal_id = %s AND enabled AND note NOT LIKE 'auto:%%' "
            "AND (expires_at IS NULL OR expires_at > now()) LIMIT 1", (goal_id,)).fetchone()
        held = conn.execute("SELECT 1 FROM goal_positions WHERE goal_id = %s AND closed_at IS NULL LIMIT 1",
                            (goal_id,)).fetchone()
    return not watch and not held


def _idle_reason(goal, view, pl) -> str | None:
    """Why to sit down, for a goal sitting flat with nothing set. Once until something is set,
    then it can be asked again if everything goes: the hourly read still checks in between, so a
    goal that will not set one is not woken all day at the client's expense."""
    if pl.get("open") or pl.get("working") or not _nothing_set(goal["id"]):
        if view.get("idle_nudged"):
            _save_view(goal["id"], {"idle_nudged": False})
        return None
    if view.get("idle_nudged"):
        return None
    _save_view(goal["id"], {"idle_nudged": True})
    return ("you are flat with nothing set to wake you, no watch and no pending order. Take a trade now if "
            "one is there; if not, say what is missing and set a watch or pending order at the prices that "
            "would make you act")


def revisit_plan(goal_id, changes):
    """The client changed its terms, so what it planned under the old ones is out of date: the
    next look comes now, the screens are read again under the new style and instruments, and it
    sits down to rewrite the plan. Never raises: their change is already saved by then."""
    try:
        with db.connect() as conn:
            row = conn.execute("SELECT view FROM goals WHERE id = %s", (goal_id,)).fetchone()
            conn.execute("UPDATE goals SET next_scan_at = now(), next_review_at = now() WHERE id = %s", (goal_id,))
            conn.commit()
        before = ((row or {}).get("view") or {}).get("replan") or {}
        _save_view(goal_id, {"replan": {"changes": (list(before.get("changes") or []) + list(changes))[-8:],
                                        "at": _now().timestamp(), "tries": 0}})
        wake(goal_id, "changed", {"changes": changes})
    except Exception as e:
        try:
            journal(goal_id, "error", f"Could not ask it to revisit its plan: {str(e)[:160]}", {}, tier=0)
        except Exception:
            pass


def _replan_reason(goal, view) -> str | None:
    """Why to sit down after the client changed its terms. A sitting that fails or ignores it
    gets one more, then the client is told: it is never woken for this without end."""
    replan = view.get("replan")
    if not replan:
        return None
    if int(replan.get("tries") or 0) >= REPLAN_TRIES:
        _save_view(goal["id"], {"replan": None})
        journal(goal["id"], "report", "It did not rewrite its steps after your change. The new terms still apply, "
                                      "and its trades are held to them.", {}, tier=0)
        return None
    return ("the client changed your terms (" + "; ".join(str(c) for c in replan.get("changes") or [])[:400] + "). "
            "These are your terms now, so revisit your plan: read the market for anything new, call update_plan "
            "with steps that fit, remove watches that no longer fit and set new ones")


def _say_hello(goal, view):
    """A goal reporting on Telegram says so once, straight away, with where it stands. Otherwise
    the first word could be hours off, and nobody can tell silence from a broken bot."""
    if view.get("told_hello") or guard._updates(goal) != "telegram":
        return
    _save_view(goal["id"], {"told_hello": True})
    hard = (goal.get("plan") or {}).get("hard") or {}
    ccy = hard.get("currency") or ""
    lines = []
    if hard.get("target_money"):
        lines.append(f"Target: {ccy} {float(hard['target_money']):,.2f}")
    if hard.get("max_loss_money"):
        lines.append(f"The most it can lose: {ccy} {float(hard['max_loss_money']):,.2f}")
    if view.get("doing"):
        lines.append(_plain(view["doing"])[:400])
    if view.get("waiting_for"):
        wf = view["waiting_for"]
        lines.append("Waiting for: " + "; ".join(_plain(x) for x in ([wf] if isinstance(wf, str) else wf) if x)[:300])
    lines.append("You get a message here when it trades, changes its mind or needs you.")
    guard.tell(goal, goal.get("user_id"), f"{goal.get('title') or 'Your goal'} reports here", "\n".join(lines))


def _tell_sitting(goal_id, began):
    """One message a sitting at most, for a goal reporting on Telegram: what it decided, what it
    is waiting for, and anything it tried that was refused. Trades were all that ever got sent,
    so a goal with every order refused looked, on Telegram, like a goal that was not there.
    Nothing is sent when nothing has changed, and a quick look never sends anything."""
    with db.connect() as conn:
        g = conn.execute("SELECT id, title, user_id, plan, view FROM goals WHERE id = %s", (goal_id,)).fetchone()
        refused = conn.execute("SELECT note FROM goal_journal WHERE goal_id = %s AND kind = 'guard' AND created_at >= %s "
                               "ORDER BY created_at", (goal_id, began)).fetchall()
    if not g or guard._updates(g) != "telegram":
        return
    view = g["view"] or {}
    waits = [_plain(x) for x in (view.get("waiting_for") or []) if x] if isinstance(view.get("waiting_for"), list) else []
    lines = [_plain(view.get("doing") or "")[:500]] if view.get("doing") else []
    if waits:
        lines.append("Waiting for: " + "; ".join(waits)[:300])
    status = "\n".join(lines)
    # The last two: the reason matters, not how many tries it took to hear it.
    no = [_plain(r["note"])[:260] for r in refused[-2:]]
    if not no and (not status or status == view.get("told_last")):
        return
    _save_view(goal_id, {"told_last": status})
    said = "\n".join(lines + no)
    guard.tell(g, g["user_id"], g["title"] or "Your goal", said)


_HOW = {"sl": "at its stop", "tp": "at its target", "agent": "because you closed it"}


def _closed_words(goal_id, pl) -> str:
    """What just closed, how, for how much, and what is left: so the sitting starts from the
    decision, not from finding out what happened."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT intent, realised, closed_by FROM goal_positions WHERE goal_id = %s AND closed_at IS NOT NULL "
            "AND reviewed_at IS NULL AND realised IS NOT NULL AND position_id NOT LIKE 'pending:%%' "
            "AND COALESCE(closed_by, '') NOT IN ('cancelled', 'expired') ORDER BY closed_at", (goal_id,)).fetchall()
    said = []
    for r in rows[:4]:
        i = r["intent"] or {}
        said.append(f"your {i.get('symbol')} {i.get('side')} {i.get('volume')} closed "
                    f"{_HOW.get(r['closed_by'], '')} for {float(r['realised']):+,.2f}".replace("  ", " "))
    left = ("you are now flat with nothing working" if not pl.get("open") and not pl.get("working")
            else f"{pl.get('open') or 0} still open and {len(pl.get('working') or [])} order(s) working")
    return ("; ".join(said) or f"{len(rows)} trade(s) just closed") + f". {left}. Decide what is next now: a new " \
           "trade or re-entry if one is there, orders or watches for the next setup, or stand aside and say why"


def _can_trade_words(hard) -> str:
    allow = list(hard.get("instruments_allow") or []) + list(hard.get("allow_classes") or [])
    deny = list(hard.get("instruments_deny") or []) + list(hard.get("deny_classes") or [])
    return (("only " + ", ".join(allow)) if allow else "anything the broker offers") + \
        ((", never " + ", ".join(deny)) if deny else "")


def _save_view(goal_id, patch: dict):
    """The goal's working memory of the desk. Merged, so a scan cannot wipe what the
    model said it was waiting for, nor the reverse."""
    with db.connect() as conn:
        conn.execute("UPDATE goals SET view = COALESCE(view, '{}'::jsonb) || %s::jsonb WHERE id = %s",
                     (json.dumps(patch, default=str), goal_id))
        conn.commit()


# ── the clock ─────────────────────────────────────────────────────────────────
def clock(goal, now=None) -> dict:
    """Time, as a trader carries it in their head. Handed to the model on every turn
    and shown to the user. Without this the agent had a timestamp and an end date in a
    blob and no sense at all of how much day was left."""
    import market_hours
    now = now or _now()
    end = goal.get("horizon_end")
    start = goal.get("approved_at") or goal.get("created_at") or now
    left = (end - now).total_seconds() / 60 if end else None
    total = (end - start).total_seconds() / 60 if end else None
    used = round((1 - left / total) * 100) if (left is not None and total) else None
    state = market_hours.state(now)
    s = market_hours.sessions(now)
    phase = "running"
    if left is not None:
        if left <= 0:
            phase = "over"
        elif left <= 30:
            phase = "last half hour"
        elif left <= 120:
            phase = "final stretch"
    return {
        "now_utc": now.strftime("%Y-%m-%d %H:%M"), "ends_utc": end.strftime("%Y-%m-%d %H:%M") if end else None,
        "minutes_left": round(left) if left is not None else None,
        "hours_left": round(left / 60, 1) if left is not None else None,
        "time_used_pct": used, "phase": phase,
        "sessions_open": s["active"], "next_session": s["next"],
        "fx_market_open": state["fx_open"], "market_note": state["note"],
        "minutes_to_week_close": round(market_hours.minutes_to_week_close(now)),
    }


def _target(goal):
    """The target as money. Goals approved before targets were parsed still have one
    in their objective, so it is read from there rather than changing what they approved."""
    plan = goal.get("plan") or {}
    t = _f((plan.get("hard") or {}).get("target_money"))
    if t:
        return t
    eq = _f(goal.get("start_equity"))
    return _f(planner.parse_objective(plan.get("objective"), eq).get("target_money")) if eq else None


def pace(goal, pl, clk) -> dict:
    """Ahead or behind, in money per hour. Only a statement of fact: being behind is a
    reason to hunt harder, never to risk more, and the limits do not move."""
    target = _target(goal)
    made = float((pl or {}).get("total") or 0)
    out = {"made": round(made, 2), "target": target}
    if not target:
        return out
    left_h = max((clk.get("minutes_left") or 0) / 60, 0)
    remaining = target - made
    out.update(remaining=round(remaining, 2), reached=remaining <= 0,
               progress_pct=round(made / target * 100, 1))
    if left_h > 0 and remaining > 0:
        out["needed_per_hour"] = round(remaining / left_h, 2)
    used = clk.get("time_used_pct")
    if used is not None and remaining > 0:
        out["behind_pace"] = made / target * 100 < used
    return out


def _market_open_for(goal) -> bool:
    import market_hours
    hard = (goal.get("plan") or {}).get("hard") or {}
    allow = hard.get("instruments_allow") or []
    classes = hard.get("allow_classes") or []
    if allow:
        return any(market_hours.is_open(s) for s in allow)
    if classes:
        return "crypto" in classes or market_hours.fx_open()
    return "crypto" not in (hard.get("deny_classes") or []) or market_hours.fx_open()


def sit_down_every(goal, clk) -> float:
    """Seconds it may go without properly reading the market, however quiet it looks."""
    base = SIT_DOWN_MINUTES.get(_style(goal), 60)
    left = clk.get("minutes_left")
    return (base if left is None else max(10, min(base, left / 6))) * 60


def review_every(goal, clk) -> float:
    """Seconds between glances: the style's own pace, tightening as time runs out."""
    base = REVIEW_MINUTES.get(_style(goal), 15)
    left = clk.get("minutes_left")
    mins = base if left is None else max(REVIEW_FLOOR_MIN, min(base, left / 30))
    if not clk.get("sessions_open") and clk.get("fx_market_open"):
        mins = min(mins * 2, base * 2)      # between sessions it can breathe a little
    return mins * 60


def _calendar_marks(now, before) -> list:
    """High-impact releases inside the window: sit down fifteen minutes before and
    again two minutes after. The column is `event_time`; this used to ask for one
    called `at`, so the exception was swallowed and no release ever booked a wake."""
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT event_time FROM calendar_events WHERE lower(impact) = 'high' "
                "AND event_time > now() - interval '3 minutes' AND event_time < %s "
                "ORDER BY event_time LIMIT 8", (before + timedelta(minutes=20),)).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        for m in (r["event_time"] - timedelta(minutes=15), r["event_time"] + timedelta(minutes=2)):
            if m > now:
                out.append(m)
    return out


def next_review(goal, clk, requested=None):
    """When it next glances. Its own call, within reason: it can ask for much sooner,
    or a little later when the market is dead, but it cannot go away for an hour."""
    now = _now()
    limit = review_every(goal, clk)
    wait = limit if requested is None else max(REQUEST_FLOOR_S, min(float(requested), limit * LATER_FACTOR))
    nxt = now + timedelta(seconds=wait)
    sess = clk.get("next_session") or {}
    if sess.get("at"):
        try:
            opens = datetime.fromisoformat(sess["at"]) + timedelta(minutes=1)
            if opens > now:
                nxt = min(nxt, opens)
        except ValueError:
            pass
    for m in _calendar_marks(now, nxt):
        nxt = min(nxt, m)
    end = goal.get("horizon_end")
    if end and end > now:
        nxt = min(nxt, end)
    return nxt


def set_next_wake(goal_id, requested_at=None, reason="look", conn=None):
    """The next free look. Owned by the system, not the model."""
    import market_hours
    now = _now()
    own = conn is None
    conn = conn or db.direct()   # opened and closed by hand below, so a plain connection
    try:
        g = conn.execute("SELECT plan, horizon_end FROM goals WHERE id = %s", (goal_id,)).fetchone()
        holding = conn.execute(
            "SELECT count(*) AS c FROM goal_positions WHERE goal_id = %s AND closed_at IS NULL "
            "AND position_id NOT LIKE 'pending:%%'", (goal_id,)).fetchone()["c"]
        ceiling = LOOK_HOLDING if holding else LOOK_FLAT
        if g and not holding and not _market_open_for({"plan": g["plan"]}):
            # Shut. Wake when it opens. This used to mean "twelve hours" whatever the
            # reason, so a look during the daily rollover hour lost half a day.
            until = (market_hours.next_open(now) - now).total_seconds()
            ceiling = max(LOOK_FLAT, min(until, CLOSED_MAX))
        lo = now + timedelta(seconds=MIN_SLEEP)
        hi = now + timedelta(seconds=min(ceiling, HARD_CEIL))
        nxt = requested_at if requested_at is not None else hi
        if isinstance(nxt, (int, float)):
            nxt = now + timedelta(seconds=float(nxt))
        if nxt.tzinfo is None:
            nxt = nxt.replace(tzinfo=timezone.utc)
        nxt = min(max(nxt, lo), hi)
        if g and g["horizon_end"] and g["horizon_end"] > now:
            nxt = min(nxt, g["horizon_end"])
        conn.execute("UPDATE goals SET next_wake_at = %s, wake_reason = %s, updated_at = now() "
                     "WHERE id = %s", (nxt, str(reason)[:120], goal_id))
        if own:
            conn.commit()
        return nxt
    finally:
        if own:
            conn.close()


def wake(goal_id, reason, payload=None, dedupe=None) -> bool:
    """Queue an event for the desk. True if it is new."""
    key = dedupe or f"{reason}:{_now():%Y%m%dT%H%M%S}"
    with db.connect() as conn:
        got = conn.execute(
            "INSERT INTO goal_wakes (goal_id, reason, payload, dedupe_key) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING RETURNING id",
            (goal_id, reason, json.dumps(payload or {}, default=str), key)).fetchone()
        conn.execute("UPDATE goals SET next_wake_at = LEAST(COALESCE(next_wake_at, now()), now()), "
                     "updated_at = now() WHERE id = %s AND status = 'live'", (goal_id,))
        conn.commit()
    return bool(got)


def _plain(text) -> str:
    """The client asked for no em dashes. Asking the model mostly works."""
    return str(text or "").replace(" \u2014 ", ", ").replace("\u2014", ", ").replace(" \u2013 ", ", ")


def journal(goal_id, kind, note, detail=None, tier=None, usage=None, cost=None):
    note = _plain(note)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO goal_journal (goal_id, kind, note, detail, tier, tokens_in, "
            "                          tokens_out, cost_usd) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (goal_id, kind, str(note or "")[:400], json.dumps(detail or {}, default=str),
             tier, (usage or {}).get("in"), (usage or {}).get("out"), cost))
        conn.commit()


# ── what is open ──────────────────────────────────────────────────────────────
def _manage(goal, pl) -> list:
    """One row per open position, in plain facts: its R multiple, how far along, how old.
    It used to say what each one "needs". That was code deciding, so now it only measures."""
    out = []
    for p in (pl or {}).get("rows") or []:
        pid = str(p.get("position_id") or "")
        entry, now_px = _f(p.get("open_price")), _f(p.get("current_price"))
        sl, tp = _f(p.get("sl")), _f(p.get("tp"))
        buy = int(p.get("type") or 0) % 2 == 0
        d = {"id": pid, "symbol": p.get("instrument"), "side": "buy" if buy else "sell",
             "volume": p.get("volume"), "profit": p.get("profit"), "entry": entry, "price": now_px,
             "sl": sl, "tp": tp}
        if not sl:
            d["no_stop"] = True
        if entry and now_px:
            if sl:
                behind = (sl < entry) if buy else (sl > entry)
                d["stop_past_entry"] = not behind
                # R is a multiple of the risk taken at entry. Measured against the current
                # stop, a stop moved to break-even divides by almost nothing: +125R on a
                # trade up one R. With no record of the first stop, say nothing rather than
                # print a number that means nothing.
                first = _f(p.get("initial_sl")) or (sl if behind else None)
                if first and abs(entry - first) > 1e-12:
                    move = (now_px - entry) if buy else (entry - now_px)
                    d["r"] = round(move / abs(entry - first), 2)
                    d["first_stop"] = first
            if tp and abs(tp - entry) > 1e-12 and (tp > entry) == (now_px > entry):
                d["way_to_target"] = round(abs(now_px - entry) / abs(tp - entry), 2)
        opened = p.get("open_time")
        if opened:
            d["age_hours"] = round((_now().timestamp() - float(opened) / 1000) / 3600, 1)
        out.append(d)
    return out


def _price_levels(rows, t) -> None:
    """What each open position comes to at its stop and at its target, and what it has
    made per hour so far, in money. A position earning 4 an hour against a target that
    needs 200 an hour looked, as an R multiple and an age, like a trade going fine."""
    for d in rows:
        entry = d.get("entry")
        if not entry or not d.get("volume"):
            continue
        try:
            mpu = float(t.point_value(d["symbol"], float(d["volume"]))["money_per_price_unit"])
        except Exception:
            continue
        sign = 1 if d.get("side") == "buy" else -1
        if d.get("tp"):
            d["at_target"] = round((d["tp"] - entry) * sign * mpu, 2)
        if d.get("sl"):
            d["at_stop"] = round((d["sl"] - entry) * sign * mpu, 2)
        age = d.get("age_hours")
        if age and age >= 0.25 and d.get("profit") is not None:
            d["made_per_hour"] = round(float(d["profit"]) / age, 2)


def _arithmetic(goal, p, rows, room, clk, pl) -> dict:
    """The sum a trader with a number to make does in their head, as facts. Code does not
    conclude anything from it; the model does. Rules about time and size buried in the
    system prompt were not acted on, so the arithmetic itself goes in front of it."""
    hard = (goal.get("plan") or {}).get("hard") or {}
    rr = _f(((goal.get("plan") or {}).get("soft") or {}).get("target_rr")) or 2.0
    out = {}
    held = (pl.get("open") or 0) + len(pl.get("working") or [])
    cap = hard.get("max_concurrent_positions")
    if cap:
        out["positions_open"], out["position_limit"] = held, int(cap)
    remaining = p.get("remaining")
    if not remaining or remaining <= 0:
        return out
    at_targets = sum(max(0.0, d.get("at_target") or 0.0) for d in rows)
    out["open_at_their_targets"] = round(at_targets, 2)
    words = [f"Still needed {remaining:,.0f} with {clk.get('hours_left')} hours left"
             + (f", {p['needed_per_hour']:,.0f} an hour." if p.get("needed_per_hour") else ".")]
    if rows:
        per_hour = sum(d.get("made_per_hour") or 0 for d in rows)
        words.append(f"Everything open would add {at_targets:,.0f} if every one reached its target, "
                     f"{at_targets / remaining * 100:.0f}% of what is needed; together they have made "
                     f"{per_hour:,.0f} an hour since they opened.")
    risk = (room or {}).get("max_next_trade_risk")
    if risk:
        words.append(f"The most the next trade may risk is {risk:,.0f}; a {rr:g}R winner on that makes "
                     f"{risk * rr:,.0f}, so the rest takes about {remaining / (risk * rr):.0f} such winners.")
    if cap and held >= int(cap):
        words.append(f"{held} positions or orders are open against a limit of {cap}: nothing new opens "
                     f"until fewer are.")
    out["in_words"] = " ".join(words)
    return out


def _position_watches(goal, rows, counts=None) -> dict:
    """Bells on each open position's prices, one row per level, rebuilt from the position
    as it stands. A bell brings the model over to look. It does not touch the trade."""
    gid = goal["id"]
    want = {}
    for p in rows:
        pid, sym, entry = str(p.get("id") or ""), p.get("symbol"), p.get("entry")
        sl, tp, buy = p.get("sl"), p.get("tp"), p.get("side") == "buy"
        if not (pid and sym and entry):
            continue
        # A long is marked at the bid and a short at the ask, the side you would leave on.
        px = f'bid("{sym}")' if buy else f'ask("{sym}")'
        up, down = (">=", "<=") if buy else ("<=", ">=")
        sign = 1 if buy else -1
        first = p.get("first_stop") or sl
        risk = abs(float(entry) - float(first)) if first else 0
        if risk > 1e-9:
            for r in BELL_R:
                level = round(float(entry) + sign * risk * r, 6)
                want[f"{px} {up} {level}"] = f"auto:{pid}:{sym} {p.get('side')} reached +{r:g}R at {level}"
            if sl and not p.get("stop_past_entry"):
                level = round(float(entry) + sign * risk * BELL_DANGER_R, 6)
                want[f"{px} {down} {level}"] = (f"auto:{pid}:{sym} {p.get('side')} is most of the way "
                                                f"to its stop, at {level}")
        if tp:
            span = abs(float(tp) - float(entry))
            if span > 1e-9:
                level = round(float(entry) + sign * span * BELL_TARGET, 6)
                want[f"{px} {up} {level}"] = f"auto:{pid}:{sym} {p.get('side')} is close to its target, at {level}"
    # The moment a position goes, at its stop, its target or by hand, the count of positions on
    # its instrument drops, and this rings within seconds rather than at the next regular look.
    # Counted across the account, as the watch reads it, so the client's own trades do not hide it.
    for sym in {str(p.get("symbol") or "") for p in rows if p.get("symbol")}:
        n = (counts or {}).get(sym.upper()) or sum(1 for p in rows if p.get("symbol") == sym)
        want[f'position_count("{sym}") < {n}'] = f"auto:close:{sym}:a {sym} position just closed"
    with db.connect() as conn:
        have = conn.execute("SELECT id, source FROM goal_watches WHERE goal_id = %s AND "
                            "note LIKE 'auto:%%'", (gid,)).fetchall()
        for r in have:
            if r["source"] not in want:
                conn.execute("DELETE FROM goal_watches WHERE id = %s", (r["id"],))
        existing = {r["source"] for r in have}
        for src, note in want.items():
            if src in existing:
                continue
            v = watcher.validate(src)
            if v["ok"]:
                conn.execute(
                    "INSERT INTO goal_watches (goal_id, source, source_sha, note, authored_by, "
                    "cooldown_s) VALUES (%s, %s, %s, %s, 'autopilot', %s)",
                    (gid, src, v["sha"], note, BELL_COOLDOWN_S))
        conn.commit()
    return {"levels": len(want)}


# ── closing a goal out ────────────────────────────────────────────────────────
def _close_out(goal, pl) -> dict:
    """The deadline, and the client's rule for it, as the last resort. The model has been
    told well before this and has had the chance to exit however it wants; this is what
    happens if it did not. It cannot depend on a model, because a model that is down at
    the deadline must not mean the goal runs on past it."""
    gid, uid = goal["id"], goal["user_id"]
    hard = (goal.get("plan") or {}).get("hard") or {}
    res = guard.flatten(goal, uid, "other", positions=hard.get("on_end", "flatten") == "flatten")
    fresh = guard.settle(goal, uid)
    total = float(fresh.get("total") if fresh.get("total") is not None else pl.get("total") or 0)
    target = _target(goal)
    won = bool(target and total >= target)
    outcome = "succeeded" if won else "expired"
    ccy = hard.get("currency") or ""
    note = (f"Time is up. Finished {total:+,.2f} {ccy}"
            + (f" against a target of {target:,.2f}." if target else ".")
            + (f" Closed {len(res['closed'])} position(s)." if res["closed"] else "")
            + (" Could not close everything: " + "; ".join(res["errors"])[:160] if res["errors"] else ""))
    with db.connect() as conn:
        conn.execute("UPDATE goals SET status = %s, outcome = %s, outcome_note = %s, next_wake_at = NULL, "
                     "updated_at = now() WHERE id = %s", (outcome, outcome, note, gid))
        conn.commit()
    guard.notify(goal, uid, f"Autopilot finished: {goal.get('title') or 'goal'}", note)
    return {"stopped": True, "note": note}


_closing_locks: dict = {}
_closing_guard = threading.Lock()


def _target_close(goal, pl, p_ace) -> dict:
    """The target is reached: cancel what is resting, close what is open to keep the result, and
    finish. Code, not the model, for the same reason as the deadline: a won goal must not run on.
    If the broker will not close something, it says so once and tries again on the next look.

    Called by the look and by the fast loop (autopilot_guard.fast_pass, every few seconds),
    so only one of them closes: the other finds the lock taken or the goal already finished."""
    gid = goal["id"]
    with _closing_guard:
        lock = _closing_locks.setdefault(str(gid), threading.Lock())
    if not lock.acquire(blocking=False):
        return {"act": False, "why": "closing out at the target", "sleep": 30}
    try:
        with db.connect() as conn:
            row = conn.execute("SELECT status FROM goals WHERE id = %s", (gid,)).fetchone()
        if not row or row["status"] not in ("live", "thinking"):
            return {"stopped": True}
        return _target_close_now(goal, pl, p_ace)
    finally:
        lock.release()


def _target_close_now(goal, pl, p_ace) -> dict:
    gid, uid = goal["id"], goal["user_id"]
    hard = (goal.get("plan") or {}).get("hard") or {}
    ccy = hard.get("currency") or ""
    res = guard.flatten(goal, uid, "other", positions=True)
    fresh = guard.settle(goal, uid)
    still = fresh.get("ok") and (fresh.get("open") or fresh.get("working"))
    if res["errors"] or still or not fresh.get("ok"):
        if not (goal.get("view") or {}).get("target_close_failed"):
            why = "; ".join(res["errors"])[:200] or "the broker still shows it open"
            journal(gid, "error", f"Target reached ({p_ace['made']:+,.2f}), but could not close everything: {why}. "
                                  f"Trying again.", {}, tier=0)
            guard.notify(goal, uid, "Autopilot reached its target but could not close everything", why)
            _save_view(gid, {"target_close_failed": True})
        return {"act": False, "why": "closing out at the target", "sleep": 30}
    total = float(fresh.get("total") if fresh.get("total") is not None else p_ace["made"])
    target = p_ace.get("target") or _target(goal)
    note = (f"Target reached. Finished {total:+,.2f} {ccy}".rstrip() + f" against a target of {target:,.2f}."
            + (f" Closed {len(res['closed'])} position(s) to keep it." if res["closed"] else "")
            + (f" Cancelled {len(res['cancelled'])} order(s) still waiting." if res["cancelled"] else ""))
    if total < target:
        note += " Closing at the market cost a little of what was shown, which was counting open trades."
    with db.connect() as conn:
        conn.execute("UPDATE goals SET status = 'succeeded', outcome = 'succeeded', outcome_note = %s, "
                     "next_wake_at = NULL, updated_at = now() WHERE id = %s", (note, gid))
        conn.commit()
    journal(gid, "report", note, {"closed": res["closed"], "cancelled": res["cancelled"]}, tier=0)
    guard.notify(goal, uid, f"Autopilot finished: {goal.get('title') or 'goal'}", note)
    return {"stopped": True, "note": note}


# ── the look: no model, no credits ────────────────────────────────────────────
def _marks(goal, view, clk, rows, pl, hard, now) -> list:
    """Moments it is told about once, while there is still time to act on them. What to do
    about them is its call; code only steps in at the last moment if nothing was done."""
    import market_hours
    done, out = dict(view.get("marks") or {}), []
    holding = bool(rows or pl.get("working"))
    left = clk.get("minutes_left")
    if holding and left is not None:
        mark = "end15" if left <= 15 else "end60" if left <= 60 else None
        if mark and not done.get(mark):
            done["end60"] = True
            done[mark] = True
            rule = ("closes everything" if hard.get("on_end", "flatten") == "flatten"
                    else "leaves positions to their stops")
            out.append(f"{round(left)} minutes left in this goal and you still hold positions. "
                       f"At the end the plan's rule {rule}. Decide how you want to be out")
    if not hard.get("hold_over_weekend") and any(not market_hours.always_open(d["symbol"]) for d in rows):
        wk = clk.get("minutes_to_week_close") or 10 ** 6
        for m in (120, 30):
            key = f"wk{m}:{now:%Y-%m-%d}"
            if wk <= m and not done.get(key):
                done[key] = True
                out.append(f"The market closes for the weekend in {round(wk)} minutes and this goal "
                           f"does not hold over it. Decide how you want to be out")
                break
    if out:
        _save_view(goal["id"], {"marks": done})
    return out


def tier0(goal) -> dict:
    """Bookkeeping, and whether thinking is needed. It decides nothing about the market.

    Returns {act, why, urgent, events, desk} or {act: False, sleep, why}. `urgent` goes
    straight to a sitting; anything else goes to a glance, which decides."""
    import market_hours
    import user_session
    gid, uid = goal["id"], goal["user_id"]
    plan = goal.get("plan") or {}
    hard = plan.get("hard") or {}
    view = dict(goal.get("view") or {})
    now = _now()
    urgent, soft_reasons = [], []

    # Questions past their deadline resolve to their default, which is always the
    # branch that does nothing. Nothing else waits on them: asking about the next trade
    # is no reason to stop looking after the last one.
    with db.connect() as conn:
        late = conn.execute(
            "UPDATE goal_questions SET answer = default_ans, answered_at = now(), by_default = TRUE "
            "WHERE goal_id = %s AND answered_at IS NULL AND deadline < now() "
            "RETURNING question, default_ans", (gid,)).fetchall()
        conn.commit()
    for q in late:
        journal(gid, "assess", f"No answer in time, so: {q['default_ans']}. ({q['question'][:120]})", {}, tier=0)

    pl = guard.settle(goal, uid)
    if not pl.get("ok"):
        if view.get("last_look_error") != pl.get("error"):
            journal(gid, "error", pl.get("error") or "Could not read the account", {}, tier=0)
            _save_view(gid, {"last_look_error": pl.get("error")})
        return {"act": False, "why": "could not read the account", "sleep": 60}
    if view.get("last_look_error"):
        _save_view(gid, {"last_look_error": None})

    clk = clock(goal, now)
    if clk.get("minutes_left") is not None and clk["minutes_left"] <= 0:
        return _close_out(goal, pl)

    cap = hard.get("max_loss_money")
    if cap and pl["total"] <= -abs(float(cap)):
        guard._breach(goal, uid, pl, float(cap))
        return {"stopped": True}
    # Flat with under 1% of the loss limit left: no trade fits, so the limit is reached in all but the
    # last cents. Scalp Goal 3 lost 236.06 of 236.07 and sat for hours, a sitting every few minutes,
    # saying no trade fits a room of 0.01.
    if cap and not pl.get("open") and not pl.get("working") and pl["total"] <= -abs(float(cap)) * 0.99:
        guard._breach(goal, uid, pl, float(cap),
                      extra=f" {abs(float(cap)) + pl['total']:,.2f} was left, too little for any trade.")
        return {"stopped": True}

    with user_session.as_user(uid):
        t = guard._trader(goal)

        if goal.get("start_equity") is None:
            try:
                eq = float((t.balance() or {}).get("equity") or 0)
                with db.connect() as conn:
                    conn.execute("UPDATE goals SET start_equity = %s WHERE id = %s", (eq, gid))
                    conn.commit()
                goal = {**goal, "start_equity": eq}
            except Exception:
                pass

        # Trades that closed, whether seen here or by the fast loop. Looked at the moment
        # they close, while it is the thing that just happened.
        with db.connect() as conn:
            fresh = conn.execute(
                "SELECT count(*) AS c FROM goal_positions WHERE goal_id = %s AND closed_at IS NOT NULL "
                "AND reviewed_at IS NULL AND realised IS NOT NULL AND position_id NOT LIKE 'pending:%%' "
                "AND COALESCE(closed_by, '') NOT IN ('cancelled', 'expired')", (gid,)).fetchone()["c"]
        if fresh:
            urgent.append(_closed_words(gid, pl))
            try:
                import autopilot_learn
                autopilot_learn.postmortem(goal, uid)
            except Exception as e:
                journal(gid, "error", f"Post-mortem failed: {e}", {}, tier=0)

        rows = _manage(goal, pl)
        _position_watches(goal, rows, None if pl.get("paper") else pl.get("symbol_counts"))

        # The target is the client's number: reached, the goal is done, now. It used to stop new
        # trades and leave the rest to the model, and a 0.01 gold buy limit that filled after the
        # target was held for hours, with a sitting every few minutes, on a goal already won.
        p_ace = pace(goal, pl, clk)
        if p_ace.get("reached"):
            return _target_close(goal, pl, p_ace)

        # A position with no stop makes the loss limit unmeasurable, so it cannot wait.
        handled = dict(view.get("handled") or {})
        stamp = now.timestamp()
        for d in rows:
            if d.get("no_stop"):
                key = f"{d['id']}:no_stop"
                if stamp - float(handled.get(key) or 0) >= RENOTIFY_S:
                    handled[key] = stamp
                    urgent.append(f"{d['symbol']} {d['side']} has no stop")

        urgent += _marks(goal, view, clk, rows, pl, hard, now)

        # The client's "out before the weekend", only if it was not already dealt with.
        if not hard.get("hold_over_weekend") and rows and clk["minutes_to_week_close"] <= WEEKEND_FLATTEN_MIN:
            for d in rows:
                if not market_hours.always_open(d["symbol"]):
                    try:
                        if paper.is_paper(goal) and str(d["id"]).startswith("paper-"):
                            paper.manage(goal, t, "close", {"position_id": d["id"]})
                        elif not paper.is_paper(goal):
                            t.close(position_id=d["id"])
                        journal(gid, "act", f"Closed {d['symbol']}: the plan does not hold over the "
                                            f"weekend and it was still open with minutes to go", {}, tier=0)
                    except Exception as e:
                        urgent.append(f"could not close {d['symbol']} before the weekend: {e}")

        room = guard.risk_room(goal, pl, t)
        _price_levels(rows, t)
        p_ace.update(_arithmetic(goal, p_ace, rows, room, clk, pl))
        market_open = _market_open_for(goal)
        reach = room.get("max_next_trade_risk")
        can_trade = not p_ace.get("reached") and (reach is None or reach > 0)

        # The screens. Measurements only: it is not looking for trades on anyone's behalf.
        scan_due = market_open and (not goal.get("next_scan_at") or goal["next_scan_at"] <= now)
        if scan_due:
            every = hunt.SCAN_EVERY.get(_style(goal), 120)
            if clk.get("minutes_left") is not None and clk["minutes_left"] <= 120:
                every = min(every, 60)
            with db.connect() as conn:
                conn.execute("UPDATE goals SET next_scan_at = %s WHERE id = %s",
                             (now + timedelta(seconds=every), gid))
                conn.commit()
            try:
                scan = hunt.scan(goal, t)
                _save_view(gid, {"board": scan["board"], "scanned_at": scan["at"], "scan_failed": scan["failed"],
                                 "not_trading": scan.get("not_trading") or [], "universe": scan.get("universe"),
                                 "too_costly": scan.get("too_costly") or [],
                                 "tf": scan["tf"], "htf": scan["htf"], "setups": None, "blocked_setups": None})
                view.update(board=scan["board"], tf=scan["tf"], htf=scan["htf"])
                held = {d["symbol"] for d in rows}
                # Something moved. Worth a glance, if it could matter to this goal at all.
                if can_trade or held:
                    for m in scan["moves"]:
                        if can_trade or m["symbol"] in held:
                            wake(gid, "move", m, dedupe=f"move:{m['symbol']}:{m['what']}:{m['bar_time']}")
            except Exception as e:
                if view.get("last_scan_error") != str(e)[:100]:
                    journal(gid, "error", f"Reading the market failed: {str(e)[:200]}", {}, tier=0)
                    _save_view(gid, {"last_scan_error": str(e)[:100]})

    # News as it lands, for what this goal can trade.
    try:
        _news_wakes(goal, view)
    except Exception:
        pass

    with db.connect() as conn:
        events = conn.execute(
            "SELECT id, reason, payload FROM goal_wakes WHERE goal_id = %s AND consumed_at IS NULL "
            "AND due_at <= now() ORDER BY created_at LIMIT 25", (gid,)).fetchall()

    for w in events:
        pay = w["payload"] or {}
        bell = w["reason"] == "watch" and str(pay.get("note") or "").startswith("auto:")
        if bell:
            soft_reasons.append(str(pay.get("note")).split(":", 2)[-1])
        elif w["reason"] == "filled":
            urgent.append(f"your resting order just filled and is a position now ({str(pay.get('what'))[:120]}): "
                          "if another order is still working, decide now whether it stays")
        elif w["reason"] in ("watch", "user", "answer", "watch_broken"):
            urgent.append({"watch": "a watch you set fired", "user": "the client asked you to look",
                           "answer": "the client answered a question",
                           "watch_broken": "a watch you set could not run and needs replacing"}[w["reason"]])
        elif w["reason"] == "move":
            soft_reasons.append(f"{pay.get('symbol')} {pay.get('what')}")
        elif w["reason"] == "news":
            soft_reasons.append(f"news: {str(pay.get('title') or '')[:90]}")

    try:
        changed = _replan_reason(goal, view)
        if changed:
            urgent.append(changed)
    except Exception:
        pass
    try:
        _say_hello(goal, view)
    except Exception:
        pass

    if not (plan.get("steps") or []):
        with db.connect() as conn:
            tries = conn.execute("SELECT count(*) AS c FROM goal_journal WHERE goal_id = %s AND tier = 2",
                                 (gid,)).fetchone()["c"]
        if tries < 3:
            urgent.append("there is no plan yet, so read the market and write one")

    # Nothing it could do about anything: flat, and the limits leave no room for a trade.
    can_act = bool(rows) or reach is None or reach > 0
    if market_open and can_act:
        try:
            promised = _unbacked_reason(goal, view, pl.get("working"))
            if promised:
                urgent.append(promised)
            elif can_trade and (plan.get("steps") or []):
                idle = _idle_reason(goal, view, pl)
                if idle:
                    urgent.append(idle)
        except Exception:
            pass
    review_at = goal.get("next_review_at")
    if market_open and can_act and (review_at is None or review_at <= now):
        soft_reasons.append("your next look is due")

    # However sure the glances are that nothing is happening, it reads the market properly
    # every so often. Otherwise a cheap model could quietly stop the goal trading.
    last = goal.get("last_turn_at")
    if market_open and can_act and last and (now - last).total_seconds() >= sit_down_every(goal, clk):
        urgent.append(f"you have not properly read the market in {round((now - last).total_seconds() / 60)} minutes")

    # The self-review of how it is running, at most daily, and it no longer wakes anyone.
    try:
        _maybe_self_review(goal, uid)
    except Exception:
        pass

    desk = {"clock": clk, "pace": p_ace, "risk_room": room, "open_positions": rows,
            "working_orders": pl.get("working") or [], "paper_trading": bool(pl.get("paper")),
            "profit_and_loss": guard._slim_pl(pl), "market_open": market_open}
    urgent, soft_reasons = list(dict.fromkeys(urgent)), list(dict.fromkeys(soft_reasons))

    # What can wait a moment waits, still queued, so a burst of small things is one look.
    # A stop, a closed trade or the client cannot wait.
    if soft_reasons and not urgent:
        last_glance = _f(view.get("last_glance_at"))
        if (last and (now - last).total_seconds() < MIN_TURN_GAP_S) \
                or (last_glance and stamp - last_glance < GLANCE_GAP_S):
            soft_reasons = []

    if not urgent and not soft_reasons:
        why = ("markets are closed" if not market_open
               else f"holding {len(rows)} position(s), nothing has changed" if rows
               else "watching the market")
        return {"act": False, "why": why, "sleep": None, "desk": desk, "handled": handled}

    # Out of credits is not out of duty: the limit and the book have already run, and the
    # stops are where they were left. Only the thinking stops, and the client is told.
    # A metered-edition rule: Community runs on the owner's own AI key and has no
    # credits, so it can never be "out of" them.
    budget_left = True
    try:
        import billing
        import edition
        if edition.metered():
            bal = billing.balance(uid)
            cap_c = goal.get("credit_budget")
            if bal <= 0 or (cap_c is not None and int(goal.get("credits_spent") or 0) >= int(cap_c)):
                budget_left = False
    except Exception:
        pass
    if not budget_left:
        if not view.get("no_credits_noted"):
            guard.notify(goal, uid, "Autopilot is out of credits",
                         "Open trades keep their stops and the loss limit is still enforced, but "
                         "nothing is being managed or decided until credits are added.")
            _save_view(gid, {"no_credits_noted": True})
        return {"act": False, "why": "out of credits: stops and limits stand, nothing is being decided",
                "sleep": None, "desk": desk, "handled": handled}

    return {"act": True, "why": "; ".join((urgent + soft_reasons)[:6]), "urgent": bool(urgent),
            "events": [{"reason": w["reason"], "payload": w["payload"]} for w in events],
            "event_ids": [w["id"] for w in events], "desk": desk, "handled": handled}


def _news_wakes(goal, view):
    """High-impact headlines and releases as they land, for what this goal can trade."""
    gid = goal["id"]
    hard = (goal.get("plan") or {}).get("hard") or {}
    since = goal.get("alerts_seen_at") or goal.get("approved_at") or _now()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT key, kind, title, body, impact, symbols, created_at FROM market_alerts "
            "WHERE created_at > %s AND (lower(COALESCE(impact, '')) = 'high' "
            "OR kind IN ('calendar_soon', 'calendar_out')) ORDER BY created_at LIMIT 10",
            (since,)).fetchall()
        if rows:
            conn.execute("UPDATE goals SET alerts_seen_at = %s WHERE id = %s",
                         (rows[-1]["created_at"], gid))
            conn.commit()
    for r in rows:
        syms = [str(s).upper() for s in (r["symbols"] or [])]
        # Only what the client's plan rules out is filtered. Whether a headline about an
        # instrument it holds no view on matters is for the model to say, not this.
        if syms and not any(hunt.allowed(s, hard) for s in syms):
            continue
        wake(gid, "news", {"kind": r["kind"], "title": r["title"], "body": (r["body"] or "")[:200],
                           "symbols": syms}, dedupe=f"news:{r['key']}")


def _maybe_self_review(goal, uid):
    with db.connect() as conn:
        last = conn.execute(
            "SELECT max(created_at) AS at FROM goal_journal WHERE goal_id = %s "
            "AND kind = 'postmortem' AND detail ? 'operation'", (goal["id"],)).fetchone()
        turns = conn.execute("SELECT count(*) AS c FROM goal_journal WHERE goal_id = %s AND tier = 2",
                             (goal["id"],)).fetchone()["c"]
    if turns < 10:
        return      # nothing to review yet: this ran a paid call on every brand new goal
    if last["at"] and (_now() - last["at"]).total_seconds() < 86400:
        return
    import autopilot_learn
    autopilot_learn.review_self(goal, uid)


# ── the model ─────────────────────────────────────────────────────────────────
# A last-resort model per provider, for a user who has connected a key but never
# picked a model from it: the cheap, long-lived name in each family.
_FALLBACK_MODEL = {
    "deepseek": "deepseek-chat",
    "openai": "gpt-4.1-mini",
    "anthropic": "claude-haiku-4-5",
    "gemini": "gemini-2.5-flash",
    "grok": "grok-4-fast",
    "groq": "llama-3.3-70b-versatile",
    "openrouter": "deepseek/deepseek-chat",
}


def pick_model(user_id, alias="arrissa-chat"):
    """Whatever model this user can actually run: their own keys first, then credits.
    Returns (provider, model, key, how), or (None, None, None, reason)."""
    import ai_keys
    try:
        want = (ai_keys.resolve(user_id, alias) or (None,))[0]
        picks = list(ai_keys.selected(user_id) or [])
        picks.sort(key=lambda x: 0 if x.get("provider") == want else 1)
        for pick in picks:
            prov, model = pick.get("provider"), pick.get("model")
            if prov and model:
                key = ai_keys.own_key(user_id, prov)
                if key:
                    return prov, model, key, "your own key"
    except Exception:
        pass
    try:
        for prov in ai_keys.PROVIDERS:
            key = ai_keys.own_key(user_id, prov)
            if key and _FALLBACK_MODEL.get(prov):
                return prov, _FALLBACK_MODEL[prov], key, "your own key"
    except Exception:
        pass
    try:
        prov, model, key = ai_keys.resolve(user_id, alias)
        if prov and model and key:
            return prov, model, key, "your credits"
    except Exception:
        pass
    try:
        for prov in ai_keys.PROVIDERS:
            key = ai_keys.admin_key(prov)
            if key and _FALLBACK_MODEL.get(prov):
                return prov, _FALLBACK_MODEL[prov], key, "your credits"
    except Exception:
        pass
    return None, None, None, "no AI model available. Connect a provider key on the Connections page."


def pick_cheap(user_id):
    """For a glance or a short write-up: the cheapest sensible model on the same key the
    goal already runs on, or what they picked if that is cheaper still. Thinking this small
    does not need the model that makes the trades."""
    import billing
    provider, model, key, how = pick_model(user_id, "arrissa-chat")
    if not (provider and model and key):
        return provider, model, key, how
    cheap = _FALLBACK_MODEL.get(provider)
    if cheap and cheap != model:
        mine, low = billing.price_for(model), billing.price_for(cheap)
        if not mine or not low or low["in"] < mine["in"]:
            return provider, cheap, key, how
    return provider, model, key, how


def _analyst_ctx(uid, provider, model) -> dict:
    """What the analysis agents run on. The analysts gather and summarise and the trader
    decides, so unless the client has chosen a model for agents they use the cheap one on
    the same key: seven calls a run on the trader's model was $0.026 a run. A model set on
    a node still wins, as it always has."""
    import ai_keys
    import billing
    try:
        with db.connect() as conn:
            r = conn.execute("SELECT analysis_model FROM user_prefs WHERE user_id = %s", (uid,)).fetchone()
        chosen = r["analysis_model"] if r else None
        if chosen:
            prov, mdl, key = ai_keys.resolve(uid, chosen)
            if prov and mdl and key:
                return {"provider": prov, "model": mdl, "api_key": key}
    except Exception:
        pass
    cheap = _FALLBACK_MODEL.get(provider)
    if cheap and cheap != model:
        mine, low = billing.price_for(model), billing.price_for(cheap)
        if mine and low and low["in"] < mine["in"]:
            return {"model": cheap}
    return {}


TOP_10_HOW = ("Your screen is the instruments the client named plus top_10_today: every major, minor, BTC, ETH "
              "and index this account offers, run through the client's Full Market Analysis agent and ranked by "
              "each analysis's own confidence, then cut to what this goal may trade. New trades come from these; "
              "anything else is refused. It is ranked again every four hours. An instrument that drops out keeps "
              "being managed while you hold it. Each entry's setup is that analysis's own words: you may record a "
              "read from it while it is fresh enough, or run the analysis again for a closer look.")


def _top_10_brief(goal) -> dict:
    """Today's top ten as the desk shows it, or why there is none yet."""
    try:
        import autopilot_rank
        top = hunt.top_10(goal)
    except Exception:
        top = None
    if not top:
        return {"status": "not ranked yet for this account (the first ranking takes a few minutes after a goal "
                          "starts): until then the screen goes round everything the client allows"}
    return {"ranked_at": str(top["ranked_at"])[:16].replace("T", " ") + " UTC",
            "next_ranking_after": str(top["next_ranking_after"])[:16].replace("T", " ") + " UTC",
            "out_of": top.get("considered"), "instruments": autopilot_rank.brief_rows(top)}


def _model_label(provider, model, key) -> str:
    """The house model is never named to a user. On their own key it is what they
    picked, so it is. Decided by the key the run actually used."""
    try:
        import ai_keys
        import billing
        if key and key == ai_keys.admin_key(provider):
            return billing.public_model(provider, model) or "Hexapus"
    except Exception:
        return "Hexapus"
    return model


def _llm_json(user_id, system, prompt, alias="arrissa-chat", max_tokens=4000, cheap=False):
    """One small non-streaming call that must answer with JSON. The ceiling is high on
    purpose: on a reasoning model it covers the thinking too, and too low returns an
    empty string with no error."""
    import ai_keys
    import analysis_agent
    import billing
    provider, model, key, how = pick_cheap(user_id) if cheap else pick_model(user_id, alias)
    if not (provider and model and key):
        return {"_error": how}, {}, 0.0
    # OpenAI rejects response_format json_object unless the word appears in the messages.
    system = (system or "") + " Answer with one JSON object and no prose."
    usage, text = {}, None
    try:
        if provider == "anthropic":
            import anthropic
            c = anthropic.Anthropic(api_key=key, timeout=ai_keys.LLM_TIMEOUT)
            m = c.messages.create(model=model, max_tokens=max_tokens, system=system,
                                  messages=[{"role": "user", "content": prompt}])
            text = "".join(b.text for b in m.content if b.type == "text")
            u = getattr(m, "usage", None)
            if u:
                usage = {"in": getattr(u, "input_tokens", 0), "out": getattr(u, "output_tokens", 0),
                         "cache_hit": getattr(u, "cache_read_input_tokens", 0) or 0}
        else:
            from openai import OpenAI
            c = OpenAI(api_key=key, base_url=ai_keys.base_url(provider),
                       timeout=ai_keys.LLM_TIMEOUT, max_retries=1)
            r = c.chat.completions.create(
                model=model, response_format={"type": "json_object"},
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": prompt}])
            text = r.choices[0].message.content
            u = getattr(r, "usage", None)
            if u:
                usage = {"in": getattr(u, "prompt_tokens", 0),
                         "out": getattr(u, "completion_tokens", 0),
                         "cache_hit": analysis_agent.cached_tokens(u)}
    except Exception as e:
        return {"_error": str(e)[:200]}, usage, 0.0
    cost = billing.cost_of(usage, model) if usage else 0.0
    if usage:
        usage["model"] = _model_label(provider, model, key)
    try:
        if cost:
            # What was debited, which on a user's own key is a markup and not the token cost.
            usage["credits"] = billing.charge_cost(user_id, cost, "autopilot-assess", provider=provider)
    except Exception:
        pass
    return (analysis_agent._loads(text) or None), usage, cost


TIER2_SYSTEM = """You are the trader running this account for a client, on your own, for the whole period. Every decision is yours: what to trade, which way, how big inside the limits, where the stop and target go, when to move them, when to get out, and when to look again. Nothing decides for you. Code only fetches data, places what you order, rings bells and enforces the client's limits. There is no automatic break-even, no trailing rule and no scanner picking trades. If you do not manage a position, nobody does.

What you write goes in the client's journal: plain sentences, no padding, no em dashes.

WHAT YOU KNOW
`client` is who you work for: what they have told you, their rules, what they have been asking, and what they hold themselves. Respect it, and count their open positions as part of the risk. `market_intel` is everything this platform knows right now: news, political posts, the calendar with actual against forecast, Fed Watch and how its odds have moved, yields, the retail crowd, today's watch list. `board` is only price: entry timeframe, higher timeframe, and the day (`day_change_pct`, `prev_day_change_pct`). `screen` says what is trading now, what is not yet (its market opens later, as metals and indices do after forex on Sunday), and what the client lets you trade: when that is anything, the screen is yours to choose from everything the broker offers, so put on it what deserves watching today. A break on the entry timeframe means little until you have seen it against the day. If a source says unavailable you do not have it, so do not act as if you do. Think as a trader does: why should this move, what is already priced in, what changes the picture today, who is wrong. Price tells you when, not why.

A TRADE RESTS ON A READ
Before opening anything on an instrument you need a current read on it. Run an analysis agent (analysis_*) on it with the exact symbol in `request`, weigh what it says against market_intel, then call record_read with your direction, conviction and why. An order with no read or an old one is refused, and so is a market order against your read's direction. A resting order only trades if price gets there, so resting orders either side of a range fit a neutral read. Never record a conviction you do not hold to get an order through. Both sides of a breakout count against your limit until one is cancelled, so size them knowing that, and when one fills decide whether the other stays. Size every order with risk_plan first and use its use_volume as it is, so it is never refused for size. Never pick a volume by hand. When the size for what you asked to risk does not fit the room left, use_volume is the smallest lot the instrument allows, and an order placed too big goes out at the smallest lot too; both say so. Only read the instruments you are actually close to trading, one or two at a sitting, at most three: a read costs as much as the sitting. Not the whole board. `my_reads` shows what you hold and how old it is, and `analysis_runs` what you already ran: do not repeat one that is still good. If the analyst you want does not exist, build it: use_tool with create_analysis_agent.

EACH TIME YOU SIT DOWN
1. What is open. `open_positions` has each one's R, stop, target, age, what it makes at its target (`at_target`), loses at its stop (`at_stop`) and has made per hour. These are facts and nothing has been decided about them. Is the reason you took it still true, and can it still do its share of the job in the time left? Move the stop, take it off, or leave it, using modify_position and close. Say why in set_view. Re-sending a stop or target that is already set changes nothing; do not call that managing.
2. Why you were called. `events` says what happened.
3. The target against the clock. "Where you stand" is the arithmetic: what is still needed, per hour, and what everything open would add at its targets. A trader with a number to make by a deadline does this sum all day. If it does not add up, what is open is the wrong trade, the wrong size or too slow, and holding it is a decision with a cost: every hour it drifts is the client's time gone, with risk room and a position slot tied up. Close what has stopped working and put the room where it can work. Then hunt: while the market is open you are looking, and when something is good enough you trade it now, not at a later sitting. Being behind never justifies a trade you would not otherwise take.
4. Decide, for each instrument you have a read on: TAKE IT, REST IT or WATCH IT (below). Then set_view.

SIZE AND LIMITS
You choose the stop and target from your read and the structure on the board, and they must fit the time left: on a goal ending today, the entry timeframe's structure, not a level from days ago. A stop twice as far away means half the size for the same risk, and a target that needs a week to reach is not a target today. How much a trade risks is your decision every time; nothing presets it, and neither does how many trades you hold. Weigh how sure you are, how much time is left and how many more chances it gives, and what is already won or lost: a high-conviction trade deserves a size that moves the goal toward its target, and a doubtful one is better left than taken small. Then call risk_plan with that as risk_money. `risk_room.max_next_trade_risk` is the client's overall limit less every open trade at its stop (and never more than `risk_room.per_trade_limit`, when the client set one): risk more than that and the trade goes out at the smallest lot. Size trades that can reach the target in the time left; a string of small ones that cannot is not a plan. Every position carries a stop. Refusals are facts: read the reason and choose differently, do not retry the same thing.

COST
Every round trip re-sends all of this and costs the client real money. Make all the calls you already know you need in ONE response, in parallel. Do not fetch what the desk already shows. Do not narrate. Between sittings a cheap glance watches for you; set_view's next_look_minutes says when, and it brings you back if anything changes. So decide, act and finish quickly.

TRADING STYLE
`trading_style` is how the client chose this goal to trade: its timeframes, how long you hold, how far stops and targets reach and how often you trade. Every entry, stop, target and exit fits it. Do not drift into another style; if you think it is wrong for the market, say so in set_view, the client changes it.

TAKE IT, REST IT OR WATCH IT
Three answers, equal in standing, and the market picks which:
- TAKE IT: the setup is there now, your read and the structure agree and the stop and target fit the style and the time left. Enter at market in this sitting. Waiting for "more confirmation" on a trade that is already there is a missed trade, and the client's time is the cost.
- REST IT: the trade is right at a price the market has not reached yet. A pending order there.
- WATCH IT: what you do depends on how price gets there. A watch, and decide when it wakes you.
None of these is the safe default. Watching costs time the client does not have, and a trade taken to look busy costs money. If you take nothing, say in `passed` what was missing.
A resting order goes where price has NOT reached: a buy limit below the price, a buy stop above it, a sell limit above, a sell stop below. One priced where the market already is fills at once, so it is a market order: use place_order. Before every order, look at what you already hold and have working on that instrument. Several trades on one instrument are fine when each is its own idea: a different reason, entry, stop or target. Two orders at the same moment the same way with the same stop and target are one trade split in two, so place it once at the size you want. To change a trade, modify it; do not open its twin. When an order fills it is a position: manage it with modify_position and close, not cancel_orders.

WATCHES
If you end a sitting flat, it is because nothing is good enough now. Then know the prices that would change that, and put a watch or pending order at each, so you are back the moment it happens. `watch` checks a condition every five seconds for free and wakes you when it BECOMES true. It tells you where the market is, so if it says the condition is already true or the level is far away, your number is wrong. Think in prices, never in "check every 30 minutes": "if gold loses 4040 the long idea is dead, if it reclaims 4070 I want in" is two watches. Every price you say you are waiting for needs a watch or a pending order behind it, or nothing will tell you when it trades. Use a pending order when you want a level to execute the instant it trades, a watch when the decision depends on how price gets there. Remove stale ones with unwatch. Open positions already have bells at +1R, +2R, near the stop and near the target.

END EVERY TURN WITH set_view. It ends your turn immediately, so call it last.
Say what you are doing and exactly what you are waiting for, with prices. It is what the client sees when they wonder why nothing is happening.

GETTING BETTER
`my_trade_record` is counted from your own closed trades and `what_i_have_learned` is what you wrote down. Weigh them honestly: a symbol you are 2 from 9 on deserves a very good reason. Use learn when something should change a future decision, as one sentence about behaviour.

If the plan has no steps, write them with update_plan after reading the market: what you will trade today and why, what would make you take a trade, what would stop you. Reasons and levels, not schedules."""


# Where an installed optional source (Central Banks) is named in the list of what
# `market_intel` holds. Checked by tests/test_central_banks_everywhere.py.
INTEL_ANCHOR = "Fed Watch and how its odds have moved, yields"

GLANCE_SYSTEM = """You are a professional trader running a client's account, glancing at your screens between proper sittings. A sitting, with all your data and tools, costs the client about thirty times what this glance does. Decide whether you need one now.

Sit down when there is a decision to make or something worth reading: price has reached a level you said you were waiting for or a setup has formed that you could take now, a position needs attention, news or a release changes something, an instrument is moving that matters and you hold no current read on it, or you are flat with no reads and time left to trade. Time left is what matters most: the less there is, the less you can afford to miss.

`where_i_stand.in_words` is the arithmetic of the target against the clock. If what is open cannot get there in the time left and you have not sat down in the last twenty minutes, sit down: positions drifting while the target needs money every hour is a decision waiting, not a quiet market.

Do not sit down because a number moved a little, to re-read what you already hold, or to confirm nothing happened. A bell on a position or one market move is a reason to look at it here, not automatically a reason to sit down.

look_again_minutes is when you want to glance next: sooner when something is close, later when the market is dead.

Answer with JSON: {"sit_down": true or false, "why": "one short plain sentence, no em dashes", "look_again_minutes": number}"""


AUTOPILOT_TOOLS = [
    {"name": "set_view", "description": "Say what you are doing and what you are waiting for, with prices. The client sees this. Every price in waiting_for needs a watch or pending order behind it first, and when flat at least one must be set, or this is refused. Ends your turn immediately, so call it last.",
     "input_schema": {"type": "object", "properties": {
         "doing": {"type": "string", "description": "One sentence."},
         "bias": {"type": "string", "description": "Your overall read of the market, one sentence."},
         "waiting_for": {"type": "array", "items": {"type": "string"}},
         "passed": {"type": "array", "items": {"type": "string"}, "description": "What you passed on, and why."},
         "next_look_minutes": {"type": "number", "description": "When to glance again."}},
         "required": ["doing"]}},
    {"name": "record_read", "description": "Your read on one instrument, which is what a trade rests on. Run an analysis agent on it first. `why` must say what the news, calendar, rates and positioning point to, not just the chart.",
     "input_schema": {"type": "object", "properties": {
         "symbol": {"type": "string"}, "direction": {"type": "string", "enum": ["long", "short", "neutral"]},
         "conviction": {"type": "integer", "description": "1 to 5."},
         "why": {"type": "string"}, "invalidated_if": {"type": "string", "description": "What would prove this wrong."}},
         "required": ["symbol", "direction", "conviction", "why", "invalidated_if"]}},
    {"name": "watch", "description": "Wake when a condition becomes true. Checked every 5 seconds, free. A boolean over: bid(s), ask(s), spread(s), price(s)[\"bid\"], close(s,tf,back), sma(s,tf,n), ema(s,tf,n), atr(s,tf,n), stdev, slope, highest(s,tf,n), lowest(s,tf,n), pct_change(s,tf,n), equity(), balance(), free_margin(), floating_pl(), position_count(sym), exposure_lots(sym), session_open(sym), minutes_to_event(impact), hour_utc(), probe(name). No dots. It can only wake you; it cannot trade.",
     "input_schema": {"type": "object", "properties": {
         "expression": {"type": "string"}, "note": {"type": "string", "description": "What this level means and what you will do there."},
         "cooldown_s": {"type": "integer"}, "expires_in_hours": {"type": "number"}},
         "required": ["expression", "note"]}},
    {"name": "unwatch", "description": "Remove a watch by id, or all with all=true.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "string"}, "all": {"type": "boolean"}}}},
    {"name": "update_plan", "description": "Change your approach or steps, and say why. `soft` can set style, target_rr, watch_instruments (kept on your screen every scan; everything else the client allows is screened in turns). Limits cannot change here.",
     "input_schema": {"type": "object", "properties": {
         "soft": {"type": "object"}, "steps": {"type": "array", "items": {"type": "string"}}, "why": {"type": "string"}}, "required": ["why"]}},
    {"name": "learn", "description": "Record something that should change a future decision, as ONE sentence about behaviour. scope 'user' only if true of this client whatever they trade.",
     "input_schema": {"type": "object", "properties": {
         "topic": {"type": "string", "enum": ["entry", "exit", "sizing", "timing", "instrument", "cadence", "cost", "general"]},
         "subject": {"type": "string"}, "lesson": {"type": "string"},
         "scope": {"type": "string", "enum": ["goal", "user"]}, "worked": {"type": "boolean"}},
         "required": ["topic", "lesson"]}},
    {"name": "ask_user", "description": "Ask the client something. You carry on while you wait. Needs a deadline and a default, and the default must be the safe choice.",
     "input_schema": {"type": "object", "properties": {
         "question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}},
         "deadline_minutes": {"type": "integer"}, "default": {"type": "string"}},
         "required": ["question", "default"]}},
    {"name": "report", "description": "Send the client a message now (in the app, and Telegram if they have it). Things they would want to hear, not every turn.",
     "input_schema": {"type": "object", "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
                      "required": ["title", "body"]}},
    {"name": "finish", "description": "End the goal: succeeded | failed | aborted. You must be flat first.",
     "input_schema": {"type": "object", "properties": {"outcome": {"type": "string"}, "summary": {"type": "string"}},
                      "required": ["outcome", "summary"]}},
    {"name": "use_tool", "description": "Call any other tool by name. Available: __OTHER_TOOLS__. Unsure of the arguments? Call tool_help first.",
     "input_schema": {"type": "object", "properties": {"tool": {"type": "string"}, "args": {"type": "object"}},
                      "required": ["tool"]}},
    {"name": "tool_help", "description": "The full description and arguments of one tool.",
     "input_schema": {"type": "object", "properties": {"tool": {"type": "string"}}, "required": ["tool"]}},
]

# Goal tools that exist but are reached through use_tool, so they are not in every call.
GOAL_EXTRA_TOOLS = [
    {"name": "goal_state", "description": "Your full desk again, re-read now.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "plan_wake", "description": "Set when to glance next.",
     "input_schema": {"type": "object", "properties": {"after_seconds": {"type": "integer"}, "reason": {"type": "string"}}}},
    {"name": "probe", "description": "Name a derived NUMBER you can use inside watches, e.g. gold_stretch = (bid(\"XAUUSD\") - sma(\"XAUUSD\",\"H1\",20)) / atr(\"XAUUSD\",\"H1\",14).",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}, "expression": {"type": "string"}},
                      "required": ["name", "expression"]}},
    {"name": "propose_plan_change", "description": "Ask the client to approve a change to a limit. You keep running under the approved plan until they answer.",
     "input_schema": {"type": "object", "properties": {"hard": {"type": "object"}, "why": {"type": "string"}},
                      "required": ["hard", "why"]}},
    {"name": "journal", "description": "Write a note in the record.",
     "input_schema": {"type": "object", "properties": {"note": {"type": "string"}}, "required": ["note"]}},
    {"name": "unlearn", "description": "Retire a lesson that has stopped being true.",
     "input_schema": {"type": "object", "properties": {"topic": {"type": "string"}, "subject": {"type": "string"}, "why": {"type": "string"}},
                      "required": ["topic"]}},
    {"name": "review_myself", "description": "Counted facts about how you are running: sittings, cost per action, watches that have never fired.",
     "input_schema": {"type": "object", "properties": {}}},
]

# Not offered to a goal. Scheduling and basket-apply act later or in bulk past the guard;
# global memory is the assistant's; the chart tools need a person looking at a screen.
WITHHELD = {"remember", "show_chart", "analyse_chart", "schedule_action", "watch_and_act", "calc_basket",
            # A goal does not run, stop or start goals: those are the client's, through chat.
            "autopilot_goals", "autopilot_goal", "autopilot_control", "autopilot_start", "continuum"}

# The tools in every call, with descriptions cut to what a trader who knows the job needs.
# Full definitions of all 56 tools were 9,700 tokens of every single call, about 70% of
# what a sitting cost, for tools most sittings never touch. The rest are behind use_tool.
LEAN_TOOLS = {
    "risk_plan": "Volume for a stop you have chosen. Give symbol, side, sl and risk_money (at or below risk_room.max_next_trade_risk). For a resting order also give entry, the order's price: the size comes from the distance to the stop. Optional tp or rr. Its use_volume already fits this goal's room: place exactly that.",
    "place_order": "Market order. Needs symbol, side, volume, sl and tp, both as prices. The target must be reachable in the time left.",
    "pending_order": "Resting order. side is buy_limit|sell_limit|buy_stop|sell_stop. Needs symbol, price, volume, sl and tp. Optional expires_at (unix seconds).",
    "modify_position": "Set a position's sl and/or tp. Give its position_id AND its symbol. This is how you reach break-even, trail or lock in profit.",
    "close": "Close one position. Give its position_id AND its symbol.",
    "cancel_orders": "Cancel a resting order by ticket.",
    "candles": "OHLC history. symbol, timeframe (M1 to D1), count. Commas for several.",
    # Listed only where the Indicators module is installed (see _turn_tools).
    "indicators": "Any indicators on live candles, any mix in one call: symbol, timeframe (commas for "
                  "several), indicators in words ('rsi 14, ema 20/50/200, macd, atr 14, bb 20 2'). "
                  "Latest and recent values, crosses, levels.",
}
_LEAN_EXTRA = {"pending_order": {"sl": {"type": "number"}, "tp": {"type": "number"},
                                 "expires_at": {"type": "integer"}},
               # Named with the id, and checked against it by the guard, which then drops it.
               "modify_position": {"symbol": {"type": "string"}},
               "close": {"symbol": {"type": "string"}}}
_LEAN_REQUIRED = {"modify_position": ("position_id", "symbol"), "close": ("position_id", "symbol"),
                  # A target as well as a stop: three trades went out with a stop only.
                  "place_order": ("symbol", "side", "volume", "sl", "tp"),
                  "pending_order": ("symbol", "side", "price", "volume", "sl", "tp")}
_LEAN_ONLY = {"close": ("position_id",),
              "risk_plan": ("symbol", "side", "entry", "sl", "tp", "rr", "risk_money", "risk_pct", "volume"),
              "place_order": ("symbol", "side", "volume", "sl", "tp"),
              "candles": ("symbol", "timeframe", "count"),
              "indicators": ("symbol", "timeframe", "indicators", "preset", "values", "closed")}
_NOT_ASKED = {"account", "emergency"}   # the guard fills in the account and refuses the other


def _lean(tool, desc=None, extra=None) -> dict:
    """A tool with the same arguments and none of the prose."""
    sch = tool.get("input_schema") or {}
    only = _LEAN_ONLY.get(tool["name"])
    props = {}
    for k, v in (sch.get("properties") or {}).items():
        if k not in _NOT_ASKED and (only is None or k in only):
            props[k] = {x: y for x, y in v.items() if x != "description"} if isinstance(v, dict) else v
    props.update(extra or {})
    need = _LEAN_REQUIRED.get(tool["name"]) or [r for r in sch.get("required") or [] if r in props]
    return {"name": tool["name"], "description": desc or str(tool.get("description") or "")[:130],
            "input_schema": {"type": "object", "properties": props,
                             "required": [r for r in need if r in props]}}


def _all_tools(uid):
    """Everything a goal may call, by name, and the analysis agents' map."""
    import agent
    import registry
    have = {t["name"]: t for t in agent.TOOLS if t["name"] not in WITHHELD}
    try:
        for t in registry.tool_schemas():
            have[t["name"]] = t
    except Exception:
        pass
    agent_tools, agent_map = agent.list_agent_tools(uid)
    for t in GOAL_EXTRA_TOOLS + agent_tools:
        have[t["name"]] = t
    return have, agent_tools, agent_map


FULL_AUTONOMY = ("Full autonomy: the client asked not to be asked. Every decision inside their limits is yours: "
                 "whether to trade, wait, size smaller, cut or add. There is no one to ask, so decide, act, and say "
                 "why in set_view.")


def _full_autonomy(goal) -> bool:
    return (((goal or {}).get("plan") or {}).get("hard") or {}).get("approval_mode", "auto") in (None, "", "auto")


def _turn_tools(uid, goal=None):
    """(the tools sent on every call, the agents' map). In a fixed order, because a
    provider's discount on a repeated prompt only applies to an identical prefix.
    A goal on full autonomy is not given ask_user: its client said not to be asked."""
    have, agent_tools, agent_map = _all_tools(uid)
    lean = [_lean(have[n], LEAN_TOOLS[n], _LEAN_EXTRA.get(n)) for n in LEAN_TOOLS if n in have]
    agents = sorted(agent_tools, key=lambda t: t["name"])
    lean += [_lean(t) for t in agents]
    shown = set(LEAN_TOOLS) | {t["name"] for t in agents}
    others = ", ".join(sorted(n for n in have if n not in shown))
    quiet = _full_autonomy(goal) if goal is not None else False
    mine = [{**t, "description": t["description"].replace("__OTHER_TOOLS__", others)} for t in AUTOPILOT_TOOLS
            if not (quiet and t["name"] == "ask_user")]
    return lean + mine, agent_map


BOARD_COLS = ("symbol", "bid", "ask", "day_change_pct", "prev_day_change_pct", "day_high", "day_low",
              "atr", "ema20", "ema50", "high20", "low20", "rsi", "where_in_range", "spread_atr",
              "htf_close", "htf_ema20", "htf_ema50", "min_lot_risk_per_atr")


def _board_table(view, cols=BOARD_COLS) -> dict:
    """The screens as a table. The same numbers as JSON objects cost twice the tokens,
    because every row repeats every key."""
    board = view.get("board") or []
    return {"timeframes": {"entry": view.get("tf"), "higher": view.get("htf")},
            "columns": "|".join(cols),
            "rows": ["|".join("" if b.get(c) is None else str(b.get(c)) for c in cols) for b in board],
            "just_happened": {b["symbol"]: b["moves"] for b in board if b.get("moves")}}


def _my_reads(goal, now=None) -> dict:
    now = now or _now()
    out = {}
    for sym, r in ((goal.get("view") or {}).get("reads") or {}).items():
        age = round((now.timestamp() - float(r.get("at") or 0)) / 60)
        out[sym] = {"direction": r.get("direction"), "conviction": r.get("conviction"),
                    "why": str(r.get("why") or "")[:220], "invalidated_if": r.get("invalidated_if"),
                    "minutes_old": age, "valid_for_trading": age <= guard.read_ttl(goal)}
    return out


def _analysis_runs(goal, now=None) -> list:
    now = now or _now()
    return [{"agent": a.get("tool"), "on": str(a.get("about") or "")[:80], "failed": a.get("failed") or None,
             "minutes_ago": round((now.timestamp() - float(a.get("at") or 0)) / 60)}
            for a in ((goal.get("view") or {}).get("analysis") or [])[-6:]]


def _watch_rows(goal) -> list:
    """The agent's watches, with how far each one is from the market now, read off the
    board. It set nine levels 1.5 to 6% from price because nothing ever showed it that."""
    board = {str(b.get("symbol")).upper(): b for b in (goal.get("view") or {}).get("board") or []}
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, source, note, enabled, last_fired, last_error, last_value FROM goal_watches "
            "WHERE goal_id = %s AND note NOT LIKE 'auto:%%' ORDER BY created_at", (goal["id"],)).fetchall()
    out = []
    for w in rows:
        d = {"id": str(w["id"]), "expression": w["source"], "note": w["note"],
             "true_now": bool((w["last_value"] or {}).get("v")) if isinstance(w["last_value"], dict) else None,
             "last_fired": str(w["last_fired"])[:16] if w["last_fired"] else None}
        if not w["enabled"]:
            d["disabled"] = w["last_error"]
        for sym, b in board.items():
            if sym in str(w["source"]).upper():
                d["market"] = {"symbol": sym, "bid": b.get("bid"), "atr": b.get("atr")}
                break
        out.append(d)
    return out


def _life_brief(goal):
    """Its own life, where Life Tokens is installed and on for this account. None otherwise."""
    try:
        life = registry.get("life")
        return life.brief(goal["user_id"], _account(goal), "autopilot") if life else None
    except Exception:
        return None


def _life_charge(goal, action):
    try:
        life = registry.get("life")
        if life:
            life.charge(goal["user_id"], _account(goal), "autopilot", action, note=action)
    except Exception:
        pass


def _desk_full(goal, verdict=None) -> dict:
    """Everything on the trader's desk. What barely changes comes first, because a repeated
    prompt is discounted only up to the first thing that differs."""
    gid = goal["id"]
    plan = goal.get("plan") or {}
    desk = dict((verdict or {}).get("desk") or {})
    if not desk:
        pl = guard.settle(goal, goal["user_id"])
        clk = clock(goal)
        desk = {"clock": clk, "pace": pace(goal, pl, clk), "open_positions": _manage(goal, pl),
                "profit_and_loss": guard._slim_pl(pl), "working_orders": pl.get("working") or []}
    view = goal.get("view") or {}
    now = _now()
    symbols = {b.get("symbol") for b in view.get("board") or []} \
        | {d.get("symbol") for d in desk.get("open_positions") or []}
    with db.connect() as conn:
        qs = conn.execute("SELECT question, answer, by_default FROM goal_questions WHERE goal_id = %s "
                          "ORDER BY created_at DESC LIMIT 3", (gid,)).fetchall()
        closed = conn.execute(
            "SELECT position_id, intent, realised, closed_by, closed_at FROM goal_positions WHERE goal_id = %s "
            "AND closed_at IS NOT NULL AND realised IS NOT NULL ORDER BY closed_at DESC LIMIT 6", (gid,)).fetchall()
    limits = {k: v for k, v in (plan.get("hard") or {}).items() if v not in (None, [], "")}
    style = _style(goal)
    client = brief.client(goal)
    # The goal's own style is the one that counts. Their general preference beside it read as a
    # second instruction.
    client.pop("usual_style", None)
    return {
        **({"your_life": life} if (life := _life_brief(goal)) else {}),
        "trading_style": {"style": style, "chosen_by": "the client", "means": planner.STYLE_MEANS.get(style)},
        **({"autonomy": FULL_AUTONOMY} if _full_autonomy(goal) else {}),
        "plan": {"objective": plan.get("objective"), "limits": limits, "approach": plan.get("soft"),
                 "steps": plan.get("steps")},
        "mode": goal.get("mode"),
        "client": client,
        "what_i_have_learned": _lessons(gid, goal["user_id"]),
        "my_trade_record": _trade_stats(gid),
        "market_intel": brief.market(goal, symbols),
        "account": brief.held_by_hand(goal),
        **desk,
        "events": (verdict or {}).get("events") or [],
        "board": _board_table(view),
        "top_10_today": _top_10_brief(goal),
        # What it is choosing from. "All" is the broker's whole list, not these fourteen: it decides
        # what deserves a place on the screen, and should know what is not trading yet.
        "screen": {"trading_now": [b.get("symbol") for b in view.get("board") or []],
                   "not_trading_now": view.get("not_trading") or [],
                   "left_out": [f"{x.get('name')}: {x.get('why')}"
                                for x in ((view.get("universe") or {}).get("left_out") or [])[:12]],
                   "can_trade": _can_trade_words(plan.get("hard") or {}),
                   "screened_in_turns": (view.get("universe") or {}).get("in_turns") or [],
                   "too_costly_to_trade_now": [f"{x.get('symbol')}: {x.get('why')}"
                                               + ("; still on your screen because you picked it" if x.get("kept_as_your_pick")
                                                  else f"; off the screen, measured again in {hunt.RECHECK_S // 60} min")
                                               for x in view.get("too_costly") or []],
                   "spread_atr": "the spread as a share of a normal entry-timeframe bar: 0.3 means getting in "
                                 "costs a third of what a usual bar moves. Empty: its quote showed no spread yet "
                                 "(a market only just followed, or a quiet one), so the cost is not known, not free",
                   "how_it_works": (TOP_10_HOW if (view.get("universe") or {}).get("top_10") else
                                    "soft.watch_instruments (update_plan) are the ones you keep on the screen every "
                                    "scan. The other places go round everything else the client allows, a few at a "
                                    "time, so the rest is screened every few minutes and nothing you may trade is "
                                    "out of sight. use_tool with search_symbols or list_symbols finds anything else "
                                    "the broker offers.")},
        "my_reads": _my_reads(goal, now),
        "analysis_runs": _analysis_runs(goal, now),
        "my_last_view": {k: view.get(k) for k in ("doing", "bias", "waiting_for", "passed") if view.get(k)},
        "my_watches": _watch_rows(goal),
        "recent_closed_trades": [
            {"symbol": (c["intent"] or {}).get("symbol"), "side": (c["intent"] or {}).get("side"),
             "profit": float(c["realised"]), "closed_by": c["closed_by"], "at": str(c["closed_at"])[11:16]}
            for c in closed],
        "questions": [dict(q) for q in qs],
        "recent_journal": _journal_tail(gid, 8),
    }


def tier2(goal, verdict):
    """A full sitting at the desk."""
    import agent
    import billing
    uid = goal["user_id"]
    provider, model, key, how = pick_model(uid, "arrissa-pro")
    if not (provider and model and key):
        # Raised, not returned. A goal that cannot think is not "running quietly": the
        # error streak builds and the watchdog pauses it with the real reason.
        raise RuntimeError(f"Autopilot has {how}")
    label = _model_label(provider, model, key)

    tools, agent_map = _turn_tools(uid, goal)
    ctx_extra = {"goal_id": goal["id"],
                 "goal_tools": {t["name"] for t in AUTOPILOT_TOOLS + GOAL_EXTRA_TOOLS},
                 **_analyst_ctx(uid, provider, model)}

    desk = _desk_full(goal, verdict)
    # What it could actually read, so the client can see it and a dead feed is not hidden.
    _save_view(goal["id"], {"sources": brief.source_status(desk["market_intel"]),
                            "sources_at": _now().isoformat()})
    where = (desk.get("pace") or {}).get("in_words")
    prompt = (f"You are at the desk because: {verdict.get('why')}.\n\n"
              + (f"Where you stand: {where}\n\n" if where else "")
              + json.dumps(desk, default=str, separators=(",", ":")))

    try:
        replan = (goal.get("view") or {}).get("replan")
        if replan:
            _save_view(goal["id"], {"replan": {**replan, "tries": int(replan.get("tries") or 0) + 1}})
    except Exception:
        pass

    began = _now()
    # Seeded, not empty. `_accum_usage` adds to these keys, and on an empty dict it raised
    # a KeyError that its caller swallows, so no turn's tokens were ever counted: every
    # turn cost nothing on the books, and a credit budget could never bind.
    meter, text, calls = {"in": 0, "out": 0, "cache_hit": 0, "calls": 0}, [], []
    failed = None
    # Ends on set_view. Without that the model got one more full call just to say it was
    # done, a quarter of what a typical sitting cost, for nothing.
    for ev in agent.run_agent(provider, model, key, [{"role": "user", "content": prompt}],
                              [], memory="", user_id=uid, meter=meter, tools=tools,
                              system=brief.with_optional(TIER2_SYSTEM, INTEL_ANCHOR),
                              ctx_extra=ctx_extra, agent_map=agent_map,
                              max_turns=MAX_ROUNDS, stop_after={"set_view"}, result_limit=RESULT_LIMIT):
        if ev.get("type") == "text":
            text.append(ev["text"])
        elif ev.get("type") == "tool_call":
            inner = (ev.get("input") or {}).get("tool") if ev.get("name") == "use_tool" else None
            calls.append(str(inner or ev.get("name")))
        elif ev.get("type") == "error":
            failed = ev.get("error") or "model error"

    # The analysis agents it called are charged as well, as they are in the chat.
    cost = billing.cost_of(meter, model) + float(meter.get("extra_cost_usd", 0) or 0)
    credits = None
    try:
        if cost:
            credits = billing.charge_cost(uid, cost, "autopilot-turn", provider=provider)
    except Exception:
        pass
    _charge(goal["id"], cost, meter, model, credits=credits)
    _life_charge(goal, "sit_down")
    if failed:
        raise RuntimeError(failed)
    said = "".join(text).strip()
    wrote_its_own = any(c in calls for c in ("update_plan", "report", "learn", "finish",
                                             "journal", "ask_user", "set_view"))
    headline = (_summary(said, 360) if not wrote_its_own or not calls
                else f"Sat down: {verdict.get('why')[:160]}")
    journal(goal["id"], "plan" if "update_plan" in calls else "assess", headline or "Read the market",
            {"tools": calls, "tools_label": tools_label(calls), "said": said[:4000],
             "woke_because": verdict.get("why"), "ran_on": how, "model": label,
             "rounds": meter.get("calls"), "cached": meter.get("cache_hit")},
            tier=2, usage=meter, cost=cost)
    guard._progress(goal["id"])
    try:
        _tell_sitting(goal["id"], began)
    except Exception:
        pass
    return {"ok": True, "tools": calls}


def glance(goal, verdict) -> dict:
    """A cheap model looks at what has changed and says whether to sit down. This is the
    difference between a review every five minutes costing twelve cents and costing a tenth
    of a cent, and it is still intelligence deciding, not a rule."""
    gid = goal["id"]
    view = goal.get("view") or {}
    desk = verdict.get("desk") or {}
    clk, now = desk.get("clock") or clock(goal), _now()
    last = goal.get("last_turn_at")
    open_rows = [{k: d.get(k) for k in ("symbol", "side", "profit", "r", "price", "sl", "tp", "age_hours",
                                        "at_target", "made_per_hour", "no_stop")
                  if d.get(k) is not None} for d in desk.get("open_positions") or []]
    life = _life_brief(goal)
    payload = {
        **({"your_life": {k: life[k] for k in ("life", "today") if k in life}
            | {"a_sitting_costs": life["costs"].get("sit_down")}} if life else {}),
        "objective": (goal.get("plan") or {}).get("objective"),
        "trading_style": planner.STYLE_MEANS.get(_style(goal)),
        "time": {k: clk.get(k) for k in ("minutes_left", "sessions_open", "next_session", "market_note")},
        "where_i_stand": {k: (desk.get("pace") or {}).get(k)
                          for k in ("made", "target", "needed_per_hour", "open_at_their_targets", "in_words")},
        "most_the_next_trade_may_risk": (desk.get("risk_room") or {}).get("max_next_trade_risk"),
        "open": open_rows,
        "working_orders": [{k: o.get(k) for k in ("instrument", "side", "volume", "price", "sl", "tp") if o.get(k) is not None}
                           for o in desk.get("working_orders") or []],
        "what_just_happened": [e.get("payload") if e.get("reason") != "watch"
                               else str((e.get("payload") or {}).get("note") or "").split(":", 2)[-1]
                               for e in verdict.get("events") or []][:12],
        "why_i_am_looking": verdict.get("why"),
        "screens": _board_table(view, ("symbol", "bid", "day_change_pct", "atr", "where_in_range", "rsi")),
        "my_reads": {s: {"direction": r["direction"], "conviction": r["conviction"],
                         "invalidated_if": r.get("invalidated_if"), "minutes_old": r["minutes_old"]}
                     for s, r in _my_reads(goal, now).items()},
        "what_i_said_last": view.get("doing"), "waiting_for": view.get("waiting_for"),
        "minutes_since_i_last_sat_down": round((now - last).total_seconds() / 60) if last else None,
        "new_since_then": brief.since_last_sitting(goal, last),
    }
    out, usage, cost = _llm_json(goal["user_id"], GLANCE_SYSTEM,
                                 json.dumps(payload, default=str, separators=(",", ":")), cheap=True)
    _charge(gid, cost, credits=(usage or {}).get("credits"))
    _life_charge(goal, "glance")
    broken = not isinstance(out, dict) or "sit_down" not in out
    if broken:
        # It could not say. If it has been a while, sit down rather than go blind; if not,
        # wait for the next look rather than paying for a full sitting on every failure.
        since = (now - last).total_seconds() if last else 10 ** 9
        decided = {"sit_down": since >= review_every(goal, clk), "broken": True,
                   "why": "The quick look failed, so it went by how long it has been",
                   "look_again_s": None}
    else:
        mins = _f(out.get("look_again_minutes"))
        decided = {"sit_down": bool(out.get("sit_down")), "why": _plain(out.get("why"))[:200],
                   "look_again_s": mins * 60 if mins else None}
    journal(gid, "glance", decided["why"] or "Nothing to do", {"sit_down": decided["sit_down"],
            "because": verdict.get("why"), "failed": bool(broken)}, tier=1, usage=usage, cost=cost)
    _save_view(gid, {"last_glance_at": now.timestamp(),
                     "last_glance": {"at": now.isoformat(), "why": decided["why"], "sit_down": decided["sit_down"]}})
    return decided


# ── the goal's own tools ──────────────────────────────────────────────────────
def execute_goal_tool(name, args, user_id, ctx) -> dict:
    """Dispatched from agent.execute_tool when the ctx carries a goal."""
    gid = ctx.get("goal_id")
    with db.connect() as conn:
        goal = conn.execute("SELECT * FROM goals WHERE id = %s", (gid,)).fetchone()
    if not goal:
        return {"error": "this goal no longer exists"}

    if name == "goal_state":
        return _desk_full(goal)

    if name == "set_view":
        # What it tells the client it is waiting for has to be something that can wake it. The
        # prompt says so and it still wrote levels with nothing behind them, so this is checked.
        # Refused once a sitting: its own call whether to set them or take the price out.
        # A failure in this check never stops the view being saved or the sitting ending.
        try:
            missing = _unbacked_prices(gid, args.get("waiting_for"))
            told = _f((goal.get("view") or {}).get("unbacked_told_at"))
            claim = _claims_orders(args.get("doing"))
            if claim and not _anything_in_place(gid) and \
                    (not _f((goal.get("view") or {}).get("claim_told_at"))
                     or _now().timestamp() - _f((goal.get("view") or {}).get("claim_told_at")) > TOLD_AGAIN_S):
                _save_view(gid, {"claim_told_at": _now().timestamp()})
                return {"error": "Not saved. You say orders or positions are in place, but this goal has none right "
                                 "now: anything refused or cancelled this sitting is not there. Read the results, put "
                                 "in place what you mean to, then say what actually is."}
            if not told or _now().timestamp() - told > TOLD_AGAIN_S:
                if missing:
                    _save_view(gid, {"unbacked_told_at": _now().timestamp()})
                    return {"error": f"Not saved. You are telling the client you wait for "
                                     f"{', '.join(_word_price(p) for p in missing)}, but no watch or pending order is set "
                                     "there, so nothing will tell you when it trades. Set a watch or a pending order for "
                                     "each now, then call set_view again. If you are not really waiting for one, take it "
                                     "out of waiting_for."}
                if goal.get("status") in ("live", "thinking") and not (goal.get("view") or {}).get("target_noted") \
                        and _market_open_for(goal) and _nothing_set(gid):
                    _save_view(gid, {"unbacked_told_at": _now().timestamp()})
                    return {"error": "Not saved. You are flat with nothing set to wake you: no watch and no pending "
                                     "order. If a trade is there now, take it. If not, say in passed what is "
                                     "missing, set a watch or pending order at the prices that would make you act, "
                                     "then call set_view again."}
        except Exception:
            pass
        patch = {k: ([_plain(x) for x in args[k]] if isinstance(args[k], list) else _plain(args[k]))
                 for k in ("doing", "bias", "waiting_for", "passed") if k in args}
        # Lists, as the tool asks, even when the model writes one sentence: a string here broke the
        # goal page ("waiting.map is not a function") and was joined letter by letter in its brief.
        for k in ("waiting_for", "passed"):
            if isinstance(patch.get(k), str):
                patch[k] = [patch[k]] if patch[k].strip() else []
        patch["view_at"] = _now().isoformat()
        _save_view(gid, patch)
        got = None
        mins = _f(args.get("next_look_minutes"))
        if mins:
            got = next_review(goal, clock(goal), requested=mins * 60)
            with db.connect() as conn:
                conn.execute("UPDATE goals SET next_review_at = %s WHERE id = %s", (got, gid))
                conn.commit()
        if args.get("doing"):
            # The decision of the sitting, for its activity log: what it passed on and why, what it
            # waits for, and when it looks again. "Sat down" alone read as stalled.
            journal(gid, "view", str(args["doing"])[:380],
                    {**{k: patch.get(k) for k in ("bias", "waiting_for", "passed") if patch.get(k)},
                     **({"next_look_at": got.isoformat()} if got else {})})
        return {"ok": True}

    if name == "plan_wake":
        got = next_review(goal, clock(goal), requested=args.get("after_seconds"))
        with db.connect() as conn:
            conn.execute("UPDATE goals SET next_review_at = %s WHERE id = %s", (got, gid))
            conn.commit()
        return {"ok": True, "next_review_at": got.isoformat()}

    if name == "record_read":
        return _record_read(goal, args, user_id, ctx)

    if name == "tool_help":
        have, _t, _m = _all_tools(user_id)
        t = have.get(str(args.get("tool")))
        if not t:
            return {"error": f"no tool called {args.get('tool')}"}
        return {"name": t["name"], "description": t.get("description"), "arguments": t.get("input_schema")}

    if name == "use_tool":
        tool = str(args.get("tool") or "")
        have, _t, _m = _all_tools(user_id)
        if tool not in have:
            return {"error": f"no tool called {tool}"}
        # Back through the one door, so the guard sees it exactly as it would any other call.
        import agent
        return agent.execute_tool(tool, dict(args.get("args") or {}), user_id, ctx)

    if name == "watch":
        src = str(args.get("expression") or "")
        v = watcher.validate(src)
        if not v["ok"]:
            return {"error": f"that condition was refused: {v['error']}"}
        with db.connect() as conn:
            probes = {r["name"]: r["source"] for r in conn.execute(
                "SELECT name, source FROM goal_probes WHERE goal_id = %s", (gid,)).fetchall()}
        # Read it once, now. A condition that cannot run is refused here, while the agent
        # can still fix it, not discovered later as a dead watch.
        seen = watcher.preview(src, user_id, _account(goal), gid, probes)
        if not seen.get("ok"):
            return {"error": f"that condition cannot run: {seen.get('error')}"}
        with db.connect() as conn:
            n = conn.execute("SELECT count(*) AS c FROM goal_watches WHERE goal_id = %s AND enabled "
                             "AND note NOT LIKE 'auto:%%'", (gid,)).fetchone()["c"]
            if n >= 20:
                return {"error": "you already have 20 watches. Remove some with unwatch first."}
            exp = args.get("expires_in_hours")
            r = conn.execute(
                "INSERT INTO goal_watches (goal_id, source, source_sha, note, authored_by, cooldown_s, "
                "expires_at, last_value) VALUES (%s, %s, %s, %s, 'autopilot', %s, %s, %s) RETURNING id",
                (gid, src, v["sha"], str(args.get("note") or "")[:200], int(args.get("cooldown_s") or 60),
                 _now() + timedelta(hours=float(exp)) if exp else None,
                 json.dumps({"v": seen.get("value")}))).fetchone()
            conn.commit()
        out = {"ok": True, "id": str(r["id"]), "watching": src, **{k: seen[k] for k in
               ("now", "level", "away_pct", "true_now") if k in seen}}
        if seen.get("true_now"):
            out["warning"] = ("This is ALREADY true, so it will not fire until it goes false and "
                              "comes back. If you meant a level, it is on the wrong side of the market.")
        elif (seen.get("away_pct") or 0) > 3:
            out["warning"] = f"This level is {seen['away_pct']}% from the market. Is it realistic in the time left?"
        return out

    if name == "unwatch":
        with db.connect() as conn:
            if args.get("all"):
                conn.execute("DELETE FROM goal_watches WHERE goal_id = %s AND note NOT LIKE 'auto:%%'", (gid,))
            elif args.get("id"):
                conn.execute("DELETE FROM goal_watches WHERE goal_id = %s AND id = %s", (gid, args["id"]))
            conn.commit()
        return {"ok": True}

    if name == "probe":
        src = str(args.get("expression") or "")
        v = watcher.validate(src)
        if not v["ok"]:
            return {"error": f"that expression was refused: {v['error']}"}
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO goal_probes (goal_id, name, source, source_sha) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (goal_id, name) DO UPDATE SET source = EXCLUDED.source, source_sha = EXCLUDED.source_sha",
                (gid, str(args["name"])[:40], src, v["sha"]))
            conn.commit()
        return {"ok": True, "probe": args["name"]}

    if name == "update_plan":
        plan = dict(goal.get("plan") or {})
        kept = None
        if args.get("soft"):
            soft, cur = dict(args["soft"]), plan.get("soft") or {}
            soft.pop("style_by_client", None)
            # How the client said to trade is not the goal's to undo.
            if cur.get("style_by_client") and soft.get("style") not in (None, cur.get("style")):
                kept = f"Style stays {cur.get('style')}: the client chose it. Ask them if you think it should change."
                soft.pop("style")
            plan["soft"] = {**cur, **soft}
        if args.get("steps") is not None:
            plan["steps"] = _steps(args["steps"])
            # Done, unless they changed something again after this sitting began.
            try:
                replan = (goal.get("view") or {}).get("replan")
                began = goal.get("last_turn_at")
                if replan and (not began or began.timestamp() >= float(replan.get("at") or 0)):
                    _save_view(gid, {"replan": None})
            except Exception:
                pass
        plan["version"] = int(plan.get("version") or 1) + 1
        with db.connect() as conn:
            conn.execute("UPDATE goals SET plan = %s, plan_version = %s, plan_hash = %s, "
                         "last_progress_at = now(), updated_at = now() WHERE id = %s",
                         (json.dumps(plan), plan["version"], planner.plan_hash(plan), gid))
            conn.commit()
        journal(gid, "plan", args.get("why") or "Updated the plan", {"soft": args.get("soft"), "steps": plan.get("steps")})
        return {"ok": True, "version": plan["version"], **({"note": kept} if kept else {})}

    if name == "propose_plan_change":
        plan = dict(goal.get("plan") or {})
        proposed = {**plan, "hard": {**(plan.get("hard") or {}), **(args.get("hard") or {})}}
        diff = planner.diff_hard(plan, proposed)
        if not diff:
            return {"ok": True, "note": "nothing would change"}
        with db.connect() as conn:
            conn.execute("UPDATE goals SET intake = jsonb_set(COALESCE(intake, '{}'::jsonb), '{proposed}', "
                         "%s::jsonb, true), updated_at = now() WHERE id = %s",
                         (json.dumps({"hard": proposed["hard"], "why": args.get("why"), "diff": diff}), gid))
            conn.commit()
        guard.notify(goal, user_id, "Autopilot wants to change its limits",
                     (args.get("why") or "") + "\n\n" + "\n".join(diff),
                     [[{"text": "Accept", "callback_data": f"p:{gid}:1"},
                       {"text": "Decline", "callback_data": f"p:{gid}:0"}]])
        return {"ok": True, "awaiting_approval": diff,
                "note": "You keep running under the approved plan until they answer."}

    if name == "journal":
        journal(gid, "assess", args.get("note") or "", {})
        return {"ok": True}

    if name == "learn":
        import autopilot_learn
        scope = "user" if str(args.get("scope")) == "user" else "goal"
        out = autopilot_learn.record(
            user_id, gid if scope == "goal" else None, str(args.get("topic") or "general")[:20],
            str(args.get("subject") or "")[:60], str(args["lesson"]), evidence={"by": "agent"},
            scope=scope, source="agent", won=args.get("worked"), confidence=0.35)
        journal(gid, "postmortem", f"Learned: {args['lesson']}"[:400], {"topic": args.get("topic"), "scope": scope, **out})
        return {"ok": True, **out}

    if name == "unlearn":
        import autopilot_learn
        with db.connect() as conn:
            r = conn.execute(
                "SELECT id FROM goal_lessons WHERE user_id = %s AND topic = %s AND subject = %s AND active "
                "AND (goal_id = %s OR goal_id IS NULL) LIMIT 1",
                (user_id, str(args.get("topic")), str(args.get("subject") or ""), gid)).fetchone()
        if not r:
            return {"error": "no active lesson matches that topic and subject"}
        autopilot_learn.retire(r["id"], str(args.get("why") or "retired by the agent"))
        journal(gid, "postmortem", f"Retired a lesson about {args.get('topic')}", {"why": args.get("why")})
        return {"ok": True}

    if name == "review_myself":
        import autopilot_learn
        return autopilot_learn.self_review(gid)

    if name == "ask_user":
        # Scalp Goal 3, on full autonomy, asked "wait or scale smaller?" and woke the client for a call
        # that was its own to make. On full autonomy nothing inside the limits is asked.
        if _full_autonomy(goal):
            journal(gid, "assess", f"Not asked (full autonomy): {str(args.get('question') or '')[:200]}", {}, tier=0)
            return {"error": "Not asked. " + FULL_AUTONOMY}
        mins = max(1, min(int(args.get("deadline_minutes") or 30), 1440))
        with db.connect() as conn:
            qid = conn.execute(
                "INSERT INTO goal_questions (goal_id, question, options, deadline, default_ans) "
                "VALUES (%s, %s, %s, now() + make_interval(mins => %s), %s) RETURNING id",
                (gid, str(args["question"])[:500], json.dumps(args.get("options") or []), mins,
                 str(args.get("default"))[:100])).fetchone()["id"]
            conn.commit()
        guard.notify(goal, user_id, "Autopilot has a question", args["question"],
                     guard.question_buttons(qid, args.get("options")) or None)
        return {"ok": True, "asked": args["question"], "defaults_to": args.get("default"),
                "in_minutes": mins, "note": "Carry on working. You will be woken when they answer."}

    if name == "report":
        guard.notify(goal, user_id, str(args["title"])[:120], str(args["body"])[:4000])
        return {"ok": True}

    if name == "finish":
        outcome = str(args.get("outcome") or "succeeded").lower()
        if outcome not in ("succeeded", "failed", "aborted"):
            outcome = "succeeded"
        pl = guard.settle(goal, user_id)
        if pl.get("open") or pl.get("working"):
            return {"error": f"You still hold {pl.get('open') or 0} position(s) and "
                             f"{len(pl.get('working') or [])} order(s). Close them first."}
        with db.connect() as conn:
            conn.execute("UPDATE goals SET status = %s, outcome = %s, outcome_note = %s, next_wake_at = NULL, "
                         "updated_at = now() WHERE id = %s", (outcome, outcome, str(args.get("summary"))[:2000], gid))
            conn.commit()
        guard.notify(goal, user_id, f"Autopilot finished ({outcome})", args.get("summary") or "")
        return {"ok": True}

    return {"error": f"unknown tool {name}"}


def _record_read(goal, args, user_id, ctx) -> dict:
    """The model's own read on one instrument, which is what the guard asks for before an
    order. Written here so the client can see it next to the price, in the model's words."""
    import agent
    import user_session
    gid = goal["id"]
    direction = str(args.get("direction") or "").lower()
    if direction not in ("long", "short", "neutral"):
        return {"error": "direction must be long, short or neutral"}
    why = _plain(args.get("why")).strip()
    if not why:
        return {"error": "Say why: what the news, calendar, rates and positioning point to."}
    try:
        with user_session.as_user(user_id):
            sym = str(agent._resolve_symbol(guard._trader(goal), args.get("symbol")) or "").upper()
    except Exception:
        sym = str(args.get("symbol") or "").upper()
    if not sym:
        return {"error": "No symbol given."}
    # A read rests on an analysis agent where there is one to call. A run that failed still
    # counts, because a broken agent must not stop a goal from ever being able to trade.
    if (ctx.get("agent_tools") or {}) and not guard.has_analysis(goal, sym):
        return {"error": f"Run an analysis agent on {sym} first, with {sym} in the request, then "
                         f"record your read. A read needs more than the chart."}
    try:
        conviction = max(1, min(5, int(float(args.get("conviction") or 1))))
    except (TypeError, ValueError):
        conviction = 1
    read = {"direction": direction, "conviction": conviction, "why": why[:500],
            "invalidated_if": _plain(args.get("invalidated_if"))[:200] or None, "at": _now().timestamp()}
    with db.connect() as conn:
        conn.execute(
            "UPDATE goals SET view = COALESCE(view, '{}'::jsonb) || jsonb_build_object('reads', "
            "COALESCE(view->'reads', '{}'::jsonb) || jsonb_build_object(%s::text, %s::jsonb)) WHERE id = %s",
            (sym, json.dumps(read), gid))
        conn.commit()
    journal(gid, "read", f"{sym}: {direction}, conviction {conviction} of 5. {why}"[:400],
            {"symbol": sym, **read})
    out = {"ok": True, "symbol": sym, "good_for_minutes": guard.read_ttl(goal)}
    # The read stands on an analysis that may be half an hour old. It copied a 15:48 gold
    # read ("holding above 4036") at 16:16 with gold at 4032.9 and two gold longs just
    # stopped, so the price, the bars, what just closed here and its own lessons on it
    # come back with the read, before anything is sized.
    try:
        with user_session.as_user(user_id):
            facts = guard.symbol_facts(goal, guard._trader(goal), sym)
    except Exception:
        facts = {}
    runs = [a for a in (goal.get("view") or {}).get("analysis") or []
            if not a.get("failed") and guard._mentions(a.get("about"), sym)]
    if runs:
        facts["analysis_minutes_old"] = round((_now().timestamp() - float(runs[-1].get("at") or 0)) / 60)
    if facts:
        out["at_the_desk"] = facts
    return out


_STEP_KEYS = ("what", "step", "description", "text", "task", "action", "title", "name")


def _steps(raw) -> list:
    """Coerce whatever the model sent into [{id, what, state}], since it names the field
    whatever it likes and the plan renders from `what`."""
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list):
        return []
    out = []
    for i, s in enumerate(raw, 1):
        if isinstance(s, str):
            what, state = s, "pending"
        elif isinstance(s, dict):
            what = next((str(s[k]) for k in _STEP_KEYS if s.get(k)), "")
            state = str(s.get("state") or s.get("status") or "pending").lower()
        else:
            continue
        what = what.strip()
        if what:
            out.append({"id": i, "what": what[:400],
                        "state": state if state in ("pending", "running", "done", "skipped") else "pending"})
    return out[:20]


def why_idle(goal) -> dict:
    """What it is doing and why nothing is happening, in sentences. An autonomous thing
    that cannot explain its own inactivity is indistinguishable from a broken one."""
    gid = goal["id"]
    now = _now()
    plan = goal.get("plan") or {}
    hard = plan.get("hard") or {}
    view = goal.get("view") or {}
    with db.connect() as conn:
        watches = conn.execute(
            "SELECT count(*) AS c FROM goal_watches WHERE goal_id = %s AND enabled AND note NOT LIKE 'auto:%%' "
            "AND (expires_at IS NULL OR expires_at > now())", (gid,)).fetchone()["c"]
        holding = conn.execute(
            "SELECT count(*) AS c FROM goal_positions WHERE goal_id = %s AND closed_at IS NULL "
            "AND position_id NOT LIKE 'pending:%%'", (gid,)).fetchone()["c"]
        q = conn.execute("SELECT question FROM goal_questions WHERE goal_id = %s AND answered_at IS NULL "
                         "ORDER BY created_at DESC LIMIT 1", (gid,)).fetchone()
        # Trades are what filled: not an order still resting, nor one cancelled before it filled.
        trades = conn.execute("SELECT count(*) AS c FROM goal_positions WHERE goal_id = %s "
                              "AND position_id NOT LIKE 'pending:%%' AND COALESCE(intent->>'kind', '') <> 'pending' "
                              "AND COALESCE(closed_by, '') NOT IN ('cancelled', 'expired')", (gid,)).fetchone()["c"]
        thought = conn.execute("SELECT count(*) FILTER (WHERE tier = 2) AS sittings, "
                               "count(*) FILTER (WHERE kind = 'glance') AS glances "
                               "FROM goal_journal WHERE goal_id = %s", (gid,)).fetchone()
        # A refusal is "right now" only until it acts again. It showed "the room is held by the BTCUSD
        # sell stop" after that order was cancelled and the room was whole, beside a room of 226.42.
        refused = conn.execute("SELECT note FROM goal_journal j WHERE goal_id = %s AND kind = 'guard' "
                               "AND created_at > now() - interval '30 minutes' "
                               "AND NOT EXISTS (SELECT 1 FROM goal_journal a WHERE a.goal_id = j.goal_id "
                               "                AND a.kind = 'act' AND a.created_at > j.created_at) "
                               "ORDER BY created_at DESC LIMIT 1", (gid,)).fetchone()
    clk = clock(goal, now)
    board = view.get("board") or []
    scanned = view.get("scanned_at")
    st = goal.get("status")
    notes = []
    if st == "paused":
        head = "Paused. It will do nothing until you resume it."
    elif st in ("succeeded", "failed", "aborted", "expired"):
        head = goal.get("outcome_note") or f"Finished ({st})."
    elif st in ("draft", "proposed"):
        head = "Not started yet."
    elif st == "scheduled":
        sa = goal.get("starts_at")
        sa = sa.astimezone(timezone.utc) if sa else None   # the database answers in its own zone
        head = (f"Scheduled. It starts {sa:%a %d %b at %H:%M} UTC and does nothing until then."
                if sa else "Scheduled to start later.")
    elif not _market_open_for(goal):
        head = f"Markets are shut for what this goal trades. {clk['market_note'].capitalize()}."
    else:
        head = view.get("doing") or (
            f"Holding {holding} open position{'s' if holding != 1 else ''}." if holding
            else f"Watching {len(board)} instruments." if board else "Starting up.")
    live = st in ("live", "thinking", "needs_user")
    if live and goal.get("mode") != "live":
        notes.append("Shadow mode: its trades go on a paper book and nothing reaches your broker. "
                     "Press Go live when you want it trading the account.")
    if live and q:
        notes.append(f"Waiting on your answer: {q['question'][:140]}")
    if live and refused:
        notes.append(refused["note"])
    if live:
        try:
            missing = _unbacked_prices(gid, view.get("waiting_for"))
        except Exception:
            missing = []
        if missing:
            notes.append(f"It says it is waiting for {', '.join(_word_price(p) for p in missing)}, but has no alarm "
                         "or pending order there, so it would only notice at its next regular look.")
        elif not holding and not watches and _market_open_for(goal):
            try:
                if _nothing_set(gid):
                    notes.append("It has no alarm or pending order set, so only its regular looks bring it back.")
            except Exception:
                pass
    return {"summary": head, "notes": notes, "waiting_for": view.get("waiting_for") or [],
            "bias": view.get("bias"), "passed": view.get("passed") or [], "watching": watches,
            "revisiting": bool(live and view.get("replan")),
            "holding": holding, "trades": trades, "scanning": len(board), "scanned_at": scanned,
            "clock": clk, "looks": goal.get("looks") or 0, "last_glance": view.get("last_glance"),
            "sittings": thought["sittings"], "glances": thought["glances"],
            "limits": {"loss": hard.get("max_loss_money"), "day": hard.get("daily_loss_stop_money"),
                       "target": _target(goal)}}


def _lessons(gid, uid):
    try:
        import autopilot_learn
        return autopilot_learn.lessons_for(gid, uid)
    except Exception:
        return []


def _trade_stats(gid):
    try:
        import autopilot_learn
        return autopilot_learn.stats(gid)
    except Exception:
        return {}


def _summary(s, limit=360) -> str:
    """Trim to a sentence boundary, then a word boundary, never mid-word."""
    s = " ".join(str(s or "").split())
    if len(s) <= limit:
        return s
    cut = s[:limit]
    stop = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if stop > limit * 0.5:
        return cut[:stop + 1]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > 0 else cut).rstrip(",;:·-") + "…"


def tools_label(calls) -> str:
    seen = {}
    for c in calls:
        seen[c] = seen.get(c, 0) + 1
    return ", ".join(f"{k} ×{v}" if v > 1 else k for k, v in seen.items())


def _journal_tail(goal_id, n=10):
    with db.connect() as conn:
        rows = conn.execute("SELECT kind, note, created_at FROM goal_journal WHERE goal_id = %s "
                            "AND kind NOT IN ('noop', 'glance') ORDER BY created_at DESC LIMIT %s", (goal_id, n)).fetchall()
    return [{"at": str(r["created_at"])[11:16], "kind": r["kind"], "note": str(r["note"])[:160]} for r in reversed(rows)]


def _charge(goal_id, cost, usage=None, model=None, credits=None):
    """Advance the goal's spend, and say so if a model has no price: the bill would be
    zero and a credit budget could never bind. No price is invented, because that is a
    wrong bill; the gap is shown so somebody adds the real rate.

    Said only where there IS a credit budget (the hosted edition), and once per goal and
    model. On Community there are no credits, and a red line on every turn read to a
    client as the model failing while it worked perfectly well."""
    if not cost and usage and (usage.get("in") or usage.get("out")) and model:
        try:
            import billing
            import edition
            if edition.metered() and billing.price_for(model) is None:
                with db.connect() as conn:
                    said = conn.execute(
                        "SELECT 1 FROM goal_journal WHERE goal_id = %s AND kind = 'error' "
                        "AND note LIKE 'This model has no price set%%' AND detail->>'model' = %s LIMIT 1",
                        (goal_id, model)).fetchone()
                if not said:
                    journal(goal_id, "error", "This model has no price set, so its turns are costed at "
                                              "zero and do not count against the credit budget.",
                            {"model": model, "usage": usage})
        except Exception:
            pass
    if not cost:
        return
    try:
        import billing
        # What was actually debited when known: a turn on the user's own key is charged
        # a markup rather than the token cost, so the two differ.
        with db.connect() as conn:
            conn.execute("UPDATE goals SET credits_spent = credits_spent + %s WHERE id = %s",
                         (credits if credits is not None else billing.credits_of_cost(cost), goal_id))
            conn.commit()
    except Exception:
        pass


# ── one goal, one step ────────────────────────────────────────────────────────
def step(goal) -> dict:
    """One look, a glance if there is something to glance at, and a sitting if it says so."""
    gid = goal["id"]
    verdict = tier0(goal)
    with db.connect() as conn:
        conn.execute("UPDATE goals SET looks = looks + 1, last_tick_at = now() WHERE id = %s", (gid,))
        if verdict.get("handled") is not None:
            conn.execute("UPDATE goals SET view = COALESCE(view, '{}'::jsonb) || %s::jsonb WHERE id = %s",
                         (json.dumps({"handled": verdict["handled"]}), gid))
        conn.commit()
    if verdict.get("stopped"):
        return {"stopped": True}
    if not verdict.get("act"):
        set_next_wake(gid, verdict.get("sleep"), "look")
        return {"why": verdict.get("why")}

    # Consumed before thinking, so anything that fires DURING it is still there after.
    now = _now()
    clk = (verdict.get("desk") or {}).get("clock") or clock(goal, now)
    with db.connect() as conn:
        fresh = conn.execute("SELECT * FROM goals WHERE id = %s", (gid,)).fetchone()
        if verdict.get("event_ids"):
            conn.execute("UPDATE goal_wakes SET consumed_at = now() WHERE id = ANY(%s)", (verdict["event_ids"],))
        conn.commit()

    # Anything that does not have to be a sitting gets a glance first, and the glance says.
    if not verdict.get("urgent"):
        seen = glance(fresh, verdict)
        with db.connect() as conn:
            conn.execute("UPDATE goals SET next_review_at = %s WHERE id = %s",
                         (next_review(fresh, clk, requested=seen.get("look_again_s")), gid))
            conn.commit()
        if not seen["sit_down"]:
            set_next_wake(gid, None, "look")
            return {"why": seen["why"]}
        verdict = {**verdict, "why": seen["why"] or verdict.get("why")}
        with db.connect() as conn:
            conn.execute("UPDATE goals SET last_turn_at = now() WHERE id = %s", (gid,))
            conn.commit()
    else:
        with db.connect() as conn:
            conn.execute("UPDATE goals SET next_review_at = %s, last_turn_at = now() WHERE id = %s",
                         (next_review(fresh, clk), gid))
            conn.commit()
    res = tier2(fresh, verdict)

    # Whatever the turn did or failed to do, the goal leaves here with a next look. And
    # if something happened while it was thinking, that look is now.
    with db.connect() as conn:
        g = conn.execute("SELECT status FROM goals WHERE id = %s", (gid,)).fetchone()
        if g and g["status"] in ("live", "thinking"):
            waiting = conn.execute("SELECT 1 FROM goal_wakes WHERE goal_id = %s AND consumed_at IS NULL "
                                   "LIMIT 1", (gid,)).fetchone()
            set_next_wake(gid, MIN_SLEEP if waiting else None, "look", conn=conn)
            conn.commit()
    return res


# ── the loop ──────────────────────────────────────────────────────────────────
def _run_one(row):
    gid = row["id"]
    done = threading.Event()

    def heartbeat():
        # A real turn can run for minutes, and an expired lease would hand the goal to
        # a second worker mid-turn: two traders on one account.
        while not done.wait(HEARTBEAT_S):
            try:
                with db.connect() as conn:
                    conn.execute("UPDATE goals SET leased_until = now() + make_interval(secs => %s) "
                                 "WHERE id = %s AND status = 'thinking'", (LEASE_S, gid))
                    conn.commit()
            except Exception:
                pass
    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        step(row)
        with db.connect() as conn:
            conn.execute("UPDATE goals SET consecutive_errors = 0, leased_until = NULL, lease_owner = NULL, "
                         "status = CASE WHEN status = 'thinking' THEN 'live' ELSE status END WHERE id = %s", (gid,))
            conn.commit()
    except Exception as e:
        try:
            journal(gid, "error", f"Step failed: {e}", {})
        except Exception:
            pass
        with db.connect() as conn:
            conn.execute(
                "UPDATE goals SET consecutive_errors = consecutive_errors + 1, leased_until = NULL, "
                "lease_owner = NULL, status = CASE WHEN status = 'thinking' THEN 'live' ELSE status END, "
                "next_wake_at = GREATEST(COALESCE(next_wake_at, now()), now() + interval '1 minute') "
                "WHERE id = %s", (gid,))
            conn.commit()
    finally:
        done.set()
        with _busy_lock:
            _busy.discard(gid)


def start_scheduled(goal_id=None, early=False) -> dict:
    """Start goals whose scheduled time has come, or one by hand, early. The checks a goal
    passed on approval are made again, because the account or the subscription may have
    changed since: one that fails them is paused with the reason, not started. One whose
    whole period went by first (the server was down, say) is ended, not started late."""
    import autopilot_plan as planner
    with db.connect() as conn:
        if goal_id:
            rows = conn.execute("SELECT * FROM goals WHERE id = %s AND status = 'scheduled'",
                                (goal_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM goals WHERE status = 'scheduled' AND starts_at <= now() "
                                "ORDER BY starts_at LIMIT 20").fetchall()
    out = {"started": 0}
    for g in rows:
        gid, uid, title = g["id"], g["user_id"], g["title"] or "goal"
        end = g["horizon_end"]
        if end and end <= _now() + timedelta(minutes=15):
            with db.connect() as conn:
                conn.execute("UPDATE goals SET status = 'expired', outcome = 'expired', outcome_note = %s, "
                             "updated_at = now() WHERE id = %s AND status = 'scheduled'",
                             ("Its period ended before it could start.", gid))
                conn.commit()
            guard.notify(g, uid, f"Autopilot did not start: {title}", "Its period ended before it could start.")
            out["why"] = "Its period has already ended."
            continue
        refuse = planner.refusals(uid, g["plan"] or {}, (g["intake"] or {}).get("snapshot") or {}, g["mode"])
        if refuse:
            with db.connect() as conn:
                conn.execute("UPDATE goals SET status = 'paused', updated_at = now() WHERE id = %s "
                             "AND status = 'scheduled'", (gid,))
                conn.commit()
            guard.notify(g, uid, f"Autopilot could not start: {title}", " ".join(refuse))
            out["why"] = " ".join(refuse)
            continue
        with db.connect() as conn:
            hit = conn.execute(
                "UPDATE goals SET status = 'live', next_wake_at = now(), wake_reason = 'scheduled start', "
                "last_progress_at = now(), consecutive_errors = 0, start_equity = NULL, "
                "starts_at = CASE WHEN %s THEN now() ELSE starts_at END, updated_at = now() "
                "WHERE id = %s AND status = 'scheduled' RETURNING id", (early, gid)).fetchone()
            conn.commit()
        if hit:
            out["started"] += 1
            book = "your account" if g["mode"] == "live" else "the paper book"
            guard.notify(g, uid, f"Autopilot started: {title}",
                         ("Started early, as you asked" if early else "Started on schedule")
                         + f", trading {book} until {end.astimezone(timezone.utc):%a %d %b %H:%M} UTC.")
    return out


def run_once() -> int:
    """Claim every due goal that a worker is free for. A conditional UPDATE is the whole
    concurrency story: two workers cannot take one goal."""
    global _pool
    try:
        start_scheduled()
    except Exception:
        pass
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="autopilot")
    started = 0
    while not _stop.is_set():
        with _busy_lock:
            if len(_busy) >= MAX_WORKERS:
                break
        with db.connect() as conn:
            row = conn.execute(
                "UPDATE goals SET status = 'thinking', leased_until = now() + make_interval(secs => %s), "
                "lease_owner = %s WHERE id = ( SELECT id FROM goals WHERE status = 'live' "
                "AND next_wake_at <= now() ORDER BY next_wake_at LIMIT 1 FOR UPDATE SKIP LOCKED ) "
                "RETURNING *", (LEASE_S, WORKER)).fetchone()
            conn.commit()
        if not row:
            break
        with _busy_lock:
            _busy.add(row["id"])
        _pool.submit(_run_one, row)
        started += 1
    return started


def _loop():
    _stop.wait(BOOT_DELAY)
    while not _stop.is_set():
        global _last_error, _last_run
        try:
            run_once()
            _last_run, _last_error = _now(), None
        except Exception as e:
            _last_error = repr(e)[:300]
        _stop.wait(TICK)


def start():
    _stop.clear()
    threading.Thread(target=_loop, name="autopilot", daemon=True).start()
    print("[autopilot] loop started", flush=True)


def stop():
    _stop.set()


def status() -> dict:
    return {"running": not _stop.is_set(), "worker": WORKER,
            "last_run": _last_run.isoformat() if _last_run else None,
            "last_error": _last_error, "tick_s": TICK,
            "looks": {"holding_s": LOOK_HOLDING, "flat_s": LOOK_FLAT}, "busy": len(_busy)}
