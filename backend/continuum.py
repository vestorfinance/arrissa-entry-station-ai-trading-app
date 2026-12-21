"""The Continuum Transfunctioner: the CEO of Autopilot.

Autopilot pursues one goal. This keeps an account working as a going concern: it sets the objective,
hands goals to Autopilot, watches them, ends them, learns from them and sets the next, without stopping.
One per account (a "desk", a row of `continuum`), each with its own mandate, switch, limits, record and
goals; a user may run as many as they have accounts. Everything below is per desk.
A challenge layer asks it designed questions about running the whole account, on a schedule and whenever
it looks stagnant, so it cannot settle into doing nothing. See CONTINUUM_TRANSFUNCTIONER_PLAN.md.

What it decides is the model's: when the next goal starts, what it focuses on, its words, when a goal
ends early, the account's objective. What it may not decide is the owner's: each goal's target and loss
limit, its style and period, how many run at once, and the daily and drawdown limits, which code holds.
Goals are made and started through Autopilot's own intake and approval, so every Autopilot rule applies.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone

import continuum_schedule as sched
import db

TICK_S = 30                     # how often the loop looks for a user with something due
BOOK_EVERY_S = 120              # bookkeeping (equity, goals, limits): cheap, no model
DECIDE_MIN_S, DECIDE_MAX_S = 5 * 60, 60 * 60
IDLE_DECIDE_MAX_S = 20 * 60     # idle with room for a goal: it looks again at least this often
IDLE_PUSH_MIN = 20              # idle this long with room and an open market: a question it must answer
STUCK_AFTER = 3                 # waits in a row while idle before the owner is told
STALL_MIN = 90                  # a running goal with no new trade or order this long is put to it
NEARLY_SPENT = 0.95             # flat with this share of its loss limit gone: too little room to trade
RUNNING = ("draft", "proposed", "scheduled", "live", "thinking", "needs_user", "paused")
FINISHED = ("succeeded", "failed", "aborted", "expired")

DEFAULTS = {
    "account": "",
    "objective_mode": "own",            # own | user
    "objectives": "",                   # the owner's, one per line, in user mode
    "target_pct": 2.0,
    "max_loss_pct": 2.0,
    "style": "scalp",
    "period": "4 hours",
    "max_goals": 1,
    "approval_mode": "full autonomy",   # trades inside each goal
    "goal_mode": "live",                # live on the account | shadow (paper)
    "instruments": "all",
    "updates": "app",
    "start_goals": "auto",              # auto | ask (each goal waits for Accept and activate)
    "daily_loss_pct": 4.0,
    "drawdown_pct": 10.0,
    "questions_every_h": 3.0,
    **sched.DEFAULTS,                   # when it works: all the time, set weekly times, or one stretch
}

# ── the challenge layer: designed questions about running the whole account ───────────────────
QUESTIONS = (
    ("direction", "What is this account trying to achieve now, in one sentence, and is it on track?"),
    ("results", "Which of the recent goals made money and which lost, and what do the winners have in common?"),
    ("risk", "Given where the account stands against its peak and today's start, is the next goal's risk still right, and why?"),
    ("markets", "Which markets are moving or about to, and is the next goal aimed where the movement is?"),
    ("timing", "Is now a good time to start a goal: sessions open, news in the next hour, liquidity?"),
    ("process", "What does the record say about how goals are set up: their focus, their length, their timing? What would you change?"),
    ("capital", "If the account carried on like its last five goals for a month, where would it end up? Is that acceptable?"),
    ("waiting", "What does waiting cost right now, in time left and opportunities missed?"),
    ("learning", "What did the last goal teach, and how will the next one use it?"),
    ("focus", "Are goals spread too thin or too narrow across instruments? What should the next one concentrate on?"),
)

_lock = threading.Lock()
_running_desks: set = set()


# ── storage ───────────────────────────────────────────────────────────────────
def _now():
    return datetime.now(timezone.utc)


def _row(r) -> dict:
    return {"id": str(r["id"]), "user_id": str(r["user_id"]), "enabled": r["enabled"],
            "settings": {**DEFAULTS, **(r["settings"] or {})}, "state": dict(r["state"] or {}),
            "created_at": r["created_at"], "prompt": r.get("prompt") or "",
            "instructions": r.get("instructions") or ""}


def get(cid) -> dict | None:
    """One desk, by its id."""
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM continuum WHERE id = %s", (str(cid),)).fetchone()
    return _row(r) if r else None


def desks(user_id) -> list:
    """The user's desks, oldest first. With none, a blank one is made, so the page always has one to set."""
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM continuum WHERE user_id = %s ORDER BY created_at, id",
                            (str(user_id),)).fetchall()
        if not rows:                    # two first page loads at once make one, not two
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (str(user_id),))
            conn.execute("INSERT INTO continuum (user_id) SELECT %s WHERE NOT EXISTS "
                         "(SELECT 1 FROM continuum WHERE user_id = %s)", (str(user_id), str(user_id)))
            conn.commit()
            rows = conn.execute("SELECT * FROM continuum WHERE user_id = %s ORDER BY created_at, id",
                                (str(user_id),)).fetchall()
    return [_row(r) for r in rows]


def desk_of(user_id, cid=None, account=None) -> dict | None:
    """The user's desk by id or by account; with neither, their first. None when it is not theirs."""
    rows = desks(user_id)
    if cid:
        return next((r for r in rows if r["id"] == str(cid)), None)
    if account not in (None, ""):
        return next((r for r in rows if str(r["settings"]["account"]) == str(account).strip()), None)
    return rows[0]


def add_desk(user_id, account, settings=None) -> dict:
    """A new desk for one more account, on the defaults (or the settings given). Raises ValueError in
    plain words when the account already has one."""
    account = str(account or "").strip()
    if not account:
        raise ValueError("Choose the account it runs.")
    if any(str(r["settings"]["account"]) == account for r in desks(user_id)):
        raise ValueError(f"Account {account} already has its own Continuum.")
    with db.connect() as conn:
        r = conn.execute("INSERT INTO continuum (user_id, settings) VALUES (%s, %s::jsonb) RETURNING *",
                         (str(user_id), json.dumps({**(settings or {}), "account": account}))).fetchone()
        conn.commit()
    return _row(r)


def save_state(cid, patch: dict):
    with db.connect() as conn:
        conn.execute("UPDATE continuum SET state = COALESCE(state, '{}'::jsonb) || %s::jsonb, updated_at = now() "
                     "WHERE id = %s", (json.dumps(patch, default=str), str(cid)))
        conn.commit()


def log(cid, kind, note, detail=None):
    """Into the desk's own record; the user is taken from the desk."""
    note = str(note or "").replace(" — ", ", ").replace("—", ", ")[:600]
    with db.connect() as conn:
        conn.execute("INSERT INTO continuum_log (user_id, continuum_id, kind, note, detail) "
                     "SELECT user_id, id, %s, %s, %s FROM continuum WHERE id = %s",
                     (kind, note, json.dumps(detail or {}, default=str), str(cid)))
        conn.commit()


def _tell(user_id, settings, text):
    """Key moments go to Telegram too when the owner chose it, named by the account, since one user may
    run several. Never in the way of anything."""
    if settings.get("updates") != "telegram":
        return
    try:
        import registry
        ch = registry.get("telegram:goals")
        if ch:
            acct = settings.get("account")
            ch.send(user_id, f"*Continuum{' on ' + str(acct) if acct else ''}*\n{text}")
    except Exception:
        pass


# ── reading the account and its goals ────────────────────────────────────────
def _equity(user_id, account):
    import agent
    try:
        r = agent.execute_tool("account_stats", {"account": int(account)} if str(account).isdigit()
                               else {"account": account}, user_id)
        e = r.get("equity") if isinstance(r, dict) else None
        return float(e) if e is not None else None
    except Exception:
        return None


def _goals(cid) -> list:
    """This desk's own goals, never the owner's or another desk's."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT g.id, g.title, g.status, g.mode, g.outcome, g.outcome_note, g.created_at, g.updated_at, "
            "g.horizon_end, g.view->>'doing' AS doing, g.plan->'hard'->'target_money' AS target, "
            "g.plan->'hard' AS hard, "
            "(SELECT COALESCE(SUM(realised), 0) FROM goal_positions p WHERE p.goal_id = g.id "
            " AND p.realised IS NOT NULL) AS realised "
            "FROM goals g WHERE g.continuum_id = %s AND g.origin = 'continuum' ORDER BY g.created_at DESC LIMIT 30",
            (str(cid),)).fetchall()
    return [{"id": str(r["id"]), "title": r["title"], "status": r["status"], "mode": r["mode"],
             "outcome": r["outcome"], "outcome_note": r["outcome_note"], "realised": float(r["realised"] or 0),
             "target": float(r["target"]) if r["target"] is not None else None, "doing": r["doing"],
             "trades": trades_words(r["hard"]),
             "created_at": r["created_at"], "updated_at": r["updated_at"], "ends": r["horizon_end"]} for r in rows]


def _traded_classes(goal_ids) -> dict:
    """goal id -> the classes its trades were in (from its own ledger), for the record the model reads.
    Its record of "Crypto Scalp 1..12" read as proof that crypto works, when nothing else was tried."""
    if not goal_ids:
        return {}
    import autopilot_hunt as hunt
    with db.connect() as conn:
        rows = conn.execute("SELECT goal_id, intent->>'symbol' AS sym FROM goal_positions WHERE goal_id = ANY(%s::uuid[])",
                            ([str(g) for g in goal_ids],)).fetchall()
    out = {}
    for r in rows:
        cls = hunt.class_of(r["sym"] or "")
        if cls:
            out.setdefault(str(r["goal_id"]), set()).add(cls)
    return {k: sorted(v) for k, v in out.items()}


def _plain_symbols(text) -> str:
    """'BTCUSDm and ETHUSDm' -> 'BTCUSD and ETHUSD': the broker's suffix hid the focus from the
    constraint reader, so the goal was given nothing to keep to ("Trades everything...")."""
    import re
    import autopilot_hunt as hunt
    return re.sub(r"\b([A-Z][A-Z0-9]{2,})(?:\.[A-Za-z]+|[a-z]{1,4})\b",
                  lambda m: m.group(1) if hunt.class_of(m.group(1)) else m.group(0), str(text or ""))


def _classes_in(focus) -> list:
    """The classes a focus names: 'crypto', 'USDJPY and gold' -> ['fx', 'metals']."""
    import autopilot_hunt as hunt
    import autopilot_plan as planner
    c = planner.parse_constraints(planner.everything_read(_plain_symbols(focus)))
    got = set(c["allow_classes"]) | {hunt.class_of(a) for a in c["allow"]}
    return sorted(x for x in got if x)


def _aims(goal_ids) -> dict:
    """goal id -> the classes it was aimed at, from the focus it was started with. Goals 17 to 20
    sat 90 minutes on BTC and ETH with nothing to trade and were stopped: with no trades they were
    counted nowhere, so crypto's record showed only its wins."""
    if not goal_ids:
        return {}
    with db.connect() as conn:
        rows = conn.execute("SELECT detail->>'goal_id' AS gid, detail->>'focus' AS focus FROM continuum_log "
                            "WHERE kind = 'goal' AND detail->>'goal_id' = ANY(%s) AND detail ? 'focus'",
                            ([str(g) for g in goal_ids],)).fetchall()
    return {r["gid"]: _classes_in(r["focus"]) for r in rows if _classes_in(r["focus"])}


def _streak(finished, traded, aims=None) -> tuple:
    """(class, how many) when the latest finished goals were all in that one class: where they
    traded, or where they were aimed when they traded nothing."""
    cls, n = None, 0
    for g in finished:
        got = traded.get(str(g["id"])) or (aims or {}).get(str(g["id"]))
        if not got:
            continue                          # aimed nowhere known, traded nothing: says nothing
        if len(got) != 1 or (cls and got[0] != cls):
            break
        cls, n = got[0], n + 1
    return cls, n


STREAK_ASK = 3


def _record_by_class(ctx) -> dict:
    """How the recent goals did, class by class, and which classes the mandate allows that were
    never tried: so a one-class record reads as one class tried, not one class proven."""
    traded, aims = ctx.get("traded") or {}, ctx.get("aims") or {}
    out = {}
    for g in ctx["finished"][:10]:
        did = traded.get(str(g["id"]))
        for c in did or aims.get(str(g["id"])) or []:
            r = out.setdefault(c, {"goals": 0, "net": 0.0, "ended_with_no_trade": 0})
            r["goals"] += 1
            r["net"] = round(r["net"] + float(g["realised"] or 0), 2)
            r["ended_with_no_trade"] += 0 if did else 1
    allowed = list(((ctx.get("instruments") or {}).get("by_class") or {}).keys())
    return {"tried": out, "never_tried": [c for c in allowed if c not in out]}


MISAIMED_RATIO = 1.3
MISAIMED_MIN_AGE_MIN = 30
AHEAD_MAX_H = 8


def _ahead_hours(s) -> int:
    """The goal's own time in hours (its period), capped: the hours ahead are read over the time a
    goal will actually trade. A day averages every hour out, so it is capped at eight."""
    try:
        import autopilot_plan
        now = _now()
        h = (autopilot_plan._horizon(s.get("period"), now) - now).total_seconds() / 3600
        return max(1, min(int(round(h)), AHEAD_MAX_H))
    except Exception:
        return 4


def _class_board(ctx):
    """Per class, its best instrument and the number classes are compared on, worded for the
    questions: {class: {"symbol", "score", "says"}}. The hours AHEAD when the Trading Sessions
    module is installed (what the goal's hours usually bring from now, moved by today's pace
    against its usual for the same hours), else the last four hours. Choosing by the hours just
    gone picked a market on a busy hour it was leaving, then stopped what it had started."""
    sess = ctx.get("session") or {}
    ahead = sess.get("best_ahead_by_class")
    if ahead:
        h = sess.get("hours_ahead") or 4
        return {k: {"symbol": v["symbol"], "score": float(v["expected_ahead"] or 0),
                    "says": (f"{k} {v['symbol']}: usually {v['usual_ahead']} of its own average hour over the next "
                             f"{h}h, {v['trend']}"
                             + (f", today {v['today']}x its usual for these hours" if v.get("today") else ""))}
                for k, v in ahead.items()}
    busiest = (ctx.get("movement") or {}).get("busiest_by_class") or {}
    return {k: {"symbol": v["symbol"], "score": float(v["activity_vs_normal"] or 0),
                "says": f"{k} {v['symbol']}: last 4h {v['activity_vs_normal']} of its own normal, moved {v['move_4h']}",
                "raw": v}
            for k, v in busiest.items()}


def _age_min(g):
    made = g.get("created_at")
    if not made:
        return None
    try:
        made = made if isinstance(made, datetime) else datetime.fromisoformat(str(made))
        made = made if made.tzinfo else made.replace(tzinfo=timezone.utc)
        return (_now() - made).total_seconds() / 60
    except (TypeError, ValueError):
        return None


def _misaimed(ctx) -> list:
    """Running goals that hold nothing and are aimed at a class clearly quieter than another:
    [(goal, its class, its best, (other class, other's best))], on the same numbers it chooses
    by. Crypto Scalp 21 sat flat on BTC and ETH waiting for breakouts while USDJPY ran at 1.8 of
    its normal; the desk itself said FX was better, then waited for an hour because "the goals
    it may run are all running". A goal it started in the last half hour was chosen on these same
    numbers and is left to work: starting a goal only to stop it is waste."""
    board = _class_board(ctx)
    out = []
    for g in ctx.get("running") or []:
        if g.get("status") not in ("live", "thinking") or (g.get("health") or {}).get("open_trades_and_orders"):
            continue
        age = _age_min(g)
        if age is not None and age < MISAIMED_MIN_AGE_MIN:
            continue
        aimed = (ctx.get("aims_running") or {}).get(str(g["id"])) or []
        if len(aimed) != 1 or aimed[0] not in board:
            continue
        mine = board[aimed[0]]
        best = max(((k, v) for k, v in board.items() if k != aimed[0]), key=lambda kv: kv[1]["score"], default=None)
        if best and best[1]["score"] >= max(1.0, MISAIMED_RATIO * mine["score"]):
            out.append((g, aimed[0], mine, best))
    return out


def _names_instruments(text) -> bool:
    import re
    import autopilot_hunt as hunt
    return any(hunt.class_of(w) for w in re.findall(r"[A-Za-z0-9]{3,10}", str(text or ""))
               if any(ch.isdigit() for ch in w) or w.isupper())


def _health(g) -> dict:
    """What it needs to judge a running goal, from the database: how much of its loss limit is gone,
    what it holds, and how long since it last placed anything. Scalp Goal 3 sat flat with 0.01 of
    236.07 left for hours while this saw only "running", and decided to wait, again and again."""
    with db.connect() as conn:
        cap = conn.execute("SELECT plan->'hard'->>'max_loss_money' AS cap FROM goals WHERE id = %s",
                           (g["id"],)).fetchone()["cap"]
        p = conn.execute(
            "SELECT count(*) FILTER (WHERE closed_at IS NULL) AS open, max(opened_at) AS last "
            "FROM goal_positions WHERE goal_id = %s AND COALESCE(closed_by, '') NOT IN ('cancelled', 'expired')",
            (g["id"],)).fetchone()
    cap = float(cap) if cap else None
    lost = max(0.0, -float(g["realised"] or 0))
    since = p["last"] or g["created_at"]
    mins = round((_now() - since).total_seconds() / 60)
    out = {"loss_limit": cap, "loss_used": round(lost, 2),
           "loss_used_pct": round(lost / cap * 100, 1) if cap else None,
           "open_trades_and_orders": int(p["open"] or 0), "minutes_since_it_last_placed_anything": mins,
           "stalled": None}
    if cap and not p["open"] and lost >= cap * NEARLY_SPENT:
        out["stalled"] = (f"has lost {lost:,.2f} of its {cap:,.2f} loss limit and is flat: too little room is left "
                          f"for a trade")
    elif mins >= STALL_MIN:
        out["stalled"] = f"has not placed a trade or an order for {mins} minutes"
    return out


# ── the owner's limits ───────────────────────────────────────────────────────
def _governance(row, equity) -> dict:
    """Peak, today's start, and the limits. Returns what is allowed now."""
    st, s = row["state"], row["settings"]
    out = {"may_start": True, "why_not": None}
    if equity is None:
        return {"may_start": False, "why_not": "the account could not be read"}
    today = _now().strftime("%Y-%m-%d")
    patch = {}
    if not st.get("start_equity"):
        patch["start_equity"] = equity
    peak = max(float(st.get("peak_equity") or 0), equity)
    if peak != st.get("peak_equity"):
        patch["peak_equity"] = peak
    if st.get("day") != today:
        patch.update(day=today, day_start_equity=equity)
    day_start = float(patch.get("day_start_equity") or st.get("day_start_equity") or equity)
    patch["equity"] = equity
    cid, user_id = row["id"], row["user_id"]
    save_state(cid, patch)
    st.update(patch)

    dd = (peak - equity) / peak * 100 if peak else 0
    day_loss = (day_start - equity) / day_start * 100 if day_start else 0
    out.update(drawdown_pct=round(dd, 2), day_loss_pct=round(day_loss, 2), peak=peak, day_start=day_start)
    if dd >= float(s["drawdown_pct"]):
        _suspend(row, f"the account is {dd:.1f}% below its peak of {peak:,.2f}, past the "
                                f"{s['drawdown_pct']}% limit")
        return {**out, "may_start": False, "why_not": "suspended at the drawdown limit"}
    if day_loss >= float(s["daily_loss_pct"]):
        if st.get("paused_day") != today:
            save_state(cid, {"paused_day": today})
            log(cid, "limit", f"Down {day_loss:.1f}% today, past the {s['daily_loss_pct']}% daily limit. "
                                  "No new goals until tomorrow (UTC); running goals keep their own limits.")
            _tell(user_id, s, f"Down {day_loss:.1f}% today. No new goals until tomorrow.")
        return {**out, "may_start": False, "why_not": "the daily loss limit is reached; new goals wait for tomorrow"}
    return out


def _suspend(row, why):
    """Capital preservation: stop its goals, close their positions, and wait for the owner."""
    if row["state"].get("suspended"):
        return
    cid, user_id = row["id"], row["user_id"]
    save_state(cid, {"suspended": why, "suspended_at": _now().isoformat()})
    stopped = []
    for g in _goals(cid):
        if g["status"] in RUNNING:
            try:
                _stop_goal(user_id, g["id"], close=True, why=f"it was suspended, {why}")
                stopped.append(g["title"])
            except Exception:
                pass
    log(cid, "suspend", f"Suspended: {why}. Stopped its goals and closed their positions"
                            + (f" ({', '.join(stopped)})" if stopped else "") + ". Resume it when you are ready.",
        {"stopped": stopped})
    _tell(user_id, row["settings"], f"Suspended: {why}. Its goals are stopped. Resume it from its page.")


# ── acting through Autopilot ─────────────────────────────────────────────────
def _user(user_id):
    with db.connect() as conn:
        r = conn.execute("SELECT id, email FROM users WHERE id = %s", (user_id,)).fetchone()
    return {"id": str(r["id"]), "email": r["email"]}


def _make_goal(row, focus, objective, title) -> dict:
    """A goal on the owner's parameters, through Autopilot's own intake, then started through its own
    approval when the owner chose that. Never replaces or touches the owner's own goals."""
    import autopilot_api as api
    from fastapi import HTTPException
    cid, user_id, s = row["id"], row["user_id"], row["settings"]
    user = _user(user_id)
    target, loss = f"{float(s['target_pct']):g}%", f"{float(s['max_loss_pct']):g}%"
    # A goal may trade everything the client's mandate allows: the focus is where it starts
    # looking, told to it in its objective, never a limit. Written as a limit, a focus of "fx"
    # kept a goal off crypto, gold and indices for its whole life on a mandate of "all".
    constraints = goal_constraints(s.get("instruments"), "all")
    words = str(objective or "").strip() or f"make {target}"
    if target not in words:
        words = f"{words} (target {target})"
    start = _plain_symbols(str(focus or "").strip())
    if start and start.lower() not in ("all", "everything", "anything"):
        words = f"{words}. Starting focus: {start}; anything the client allows stays open to it"
    answers = {"objective": words, "max_loss_money": loss, "horizon": s["period"], "constraints": constraints,
               "style": s["style"], "approval_mode": s["approval_mode"], "updates": s["updates"],
               "manage_existing": "no"}
    try:
        created = api.create(body={"account": s["account"], "title": str(title or "")[:80] or "", "mode": "shadow"},
                             user=user)
    except HTTPException as e:
        raise RuntimeError(str(e.detail))
    gid = created["goal"]["id"]
    try:
        api.intake(gid, body={"key": "target", "value": target}, user=user)
        r = api.intake(gid, body={"key": "style", "value": s["style"]}, user=user)
        for _ in range(12):
            if r.get("plan"):
                break
            q = r.get("question")
            if not q:
                break
            value = answers.get(q["key"])
            if value in (None, ""):
                raise RuntimeError(f"Autopilot asked something the settings do not answer: {q.get('ask')}")
            r = api.intake(gid, body={"key": q["key"], "value": value}, user=user)
        if not r.get("plan"):
            raise RuntimeError("Autopilot did not finish setting the goal up.")
    except Exception as e:
        with db.connect() as conn:
            conn.execute("DELETE FROM goals WHERE id = %s AND status IN ('draft', 'proposed')", (gid,))
            conn.commit()
        raise RuntimeError(getattr(e, "detail", None) or str(e))
    with db.connect() as conn:
        conn.execute("UPDATE goals SET origin = 'continuum', continuum_id = %s WHERE id = %s", (cid, gid))
        g = conn.execute("SELECT plan_hash, status FROM goals WHERE id = %s", (gid,)).fetchone()
        conn.commit()
    started = False
    if s["start_goals"] == "auto":
        try:
            api.approve(gid, body={"hash": g["plan_hash"], "mode": s["goal_mode"]}, user=user)
            started = True
        except HTTPException as e:
            log(cid, "error", f"Set up a goal but could not start it: {e.detail}", {"goal_id": gid})
    return {"goal_id": gid, "started": started, "constraints": constraints}


def _start_waiting(row, running, gov) -> bool:
    """Its own goals set up but never started (they waited for the client's press) are started
    when the desk starts its goals itself: that was the client's choice, so nothing waits for
    them. One that has lost half its period waiting is dropped, and the next look sets a fresh
    one. True when anything changed."""
    s, cid = row["settings"], row["id"]
    if s.get("start_goals") != "auto" or not gov.get("may_start"):
        return False
    import autopilot_api as api
    from fastapi import HTTPException
    changed = False
    for g in [g for g in running if g["status"] == "proposed"]:
        ends, made = g.get("ends"), g.get("created_at")
        if ends and made and (ends - _now()).total_seconds() < (ends - made).total_seconds() / 2:
            with db.connect() as conn:
                conn.execute("DELETE FROM goals WHERE id = %s AND status = 'proposed' AND origin = 'continuum'",
                             (g["id"],))
                conn.commit()
            log(cid, "note", f"Dropped {g['title']}: it waited too long to start. The next goal is set fresh.")
            changed = True
            continue
        try:
            with db.connect() as conn:
                h = conn.execute("SELECT plan_hash FROM goals WHERE id = %s", (g["id"],)).fetchone()
            api.approve(g["id"], body={"hash": h["plan_hash"], "mode": s["goal_mode"]}, user=_user(row["user_id"]))
            log(cid, "goal", f"Started: {g['title']}, which was waiting to start.", {"goal_id": g["id"]})
            changed = True
        except HTTPException as e:
            if (row["state"].get("start_refused") or {}).get(g["id"]) != str(e.detail):
                log(cid, "error", f"Could not start {g['title']}: {e.detail}", {"goal_id": g["id"]})
                save_state(cid, {"start_refused": {g["id"]: str(e.detail)}})
    return changed


_CLASS_WORD = {"fx": "forex", "metals": "metals", "indices": "indices", "energy": "energy", "crypto": "crypto"}


def mandate_limits(instruments) -> dict:
    """The client's "What it may trade" as plan limits."""
    import autopilot_plan as planner
    m = planner.parse_constraints(planner.everything_read(str(instruments or "all")))
    return {"instruments_allow": m["allow"], "instruments_deny": m["deny"],
            "allow_classes": m["allow_classes"], "deny_classes": m["deny_classes"]}


def goal_constraints(mandate, focus) -> str:
    """What a goal it starts may trade: the focus it chose, inside the client's mandate.

    The mandate's "What it may trade" used to reach the model only as advice: a goal got the
    model's focus and nothing else, so "all" on a mandate saying "no crypto" could trade
    crypto. Now a focus outside the mandate gives way to the mandate, and every ban in the
    mandate goes into every goal."""
    import autopilot_hunt as hunt
    import autopilot_plan as planner
    m = planner.parse_constraints(planner.everything_read(str(mandate or "all")))
    f = planner.parse_constraints(planner.everything_read(_plain_symbols(focus or "all")))
    allow, classes = list(f["allow"]), list(f["allow_classes"])
    if m["allow"] or m["allow_classes"]:
        mh = {"instruments_allow": m["allow"], "allow_classes": m["allow_classes"]}
        allow = [a for a in allow if hunt.allowed(a, mh)]
        classes = [c for c in classes if c in m["allow_classes"]]
        if not (allow or classes):
            allow, classes = list(m["allow"]), list(m["allow_classes"])
    deny = sorted(set(m["deny"]) | set(f["deny"]))
    deny_c = sorted(set(m["deny_classes"]) | set(f["deny_classes"]))
    parts = allow + [_CLASS_WORD[c] for c in classes if c in _CLASS_WORD]
    parts += [f"no {x}" for x in deny + [_CLASS_WORD.get(c, c) for c in deny_c]]
    if f.get("trade_the_news") is False or m.get("trade_the_news") is False:
        parts.append("no news trading")
    return ", ".join(parts) or "nothing"


def trades_words(hard) -> str:
    """What a goal may trade, in a few words, for the Continuum page."""
    import autopilot_hunt as hunt
    hard = hard or {}
    allow = list(hard.get("instruments_allow") or [])
    classes = [hunt.CLASS_WORDS.get(c, c) for c in hard.get("allow_classes") or []]
    words = ", ".join(allow + classes) if (allow or classes) else "Everything it is allowed"
    bans = list(hard.get("instruments_deny") or []) + [hunt.CLASS_WORDS.get(c, c).lower()
                                                       for c in hard.get("deny_classes") or []]
    return words + (f", not {', '.join(bans)}" if bans else "")


INSTRUMENTS_EVERY_S = 3600


def instruments(row) -> dict:
    """What its account can trade inside the mandate, class by class, read at most hourly.
    The model is shown it, so "all" stops meaning "currency pairs" by habit, and so is the
    client, on the Continuum page."""
    s, st = row["settings"], row["state"]
    seen = st.get("instruments_seen") or {}
    if (seen.get("account") == str(s["account"]) and seen.get("mandate") == s.get("instruments")
            and time.time() - float(seen.get("at") or 0) < INSTRUMENTS_EVERY_S):
        return seen
    import autopilot_hunt as hunt
    import trading_api
    import user_session
    with user_session.as_user(row["user_id"]):
        o = hunt.offer(trading_api.trader(account=str(s["account"])), mandate_limits(s.get("instruments")))
    out = {"at": time.time(), "account": str(s["account"]), "mandate": s.get("instruments"), **o}
    save_state(row["id"], {"instruments_seen": out})
    return out


# How much each instrument is moving, against its own normal. Without it the model was asked
# "which markets are moving?" with nothing but its own record to answer from, and a desk whose
# first goals happened to be crypto (a weekend start) answered "crypto has worked" for ten goals
# in a row while every other class was open. Fetched only, never judged: the model reads it.
MOVEMENT_EVERY_S = 600
MOVEMENT_BUDGET_S = 30
_movement = {}           # desk id -> {"key", "at", "out"}


def measure(bars) -> dict | None:
    """One instrument's hourly bars (oldest first, the forming hour last) → how active its last
    four hours were against its typical hour over the days before, and how far it has gone in
    typical hours' ranges. Percent moves were shown at first and the model compared them across
    classes: a coin's ordinary 7% beat a currency pair's large 0.5%, so it chose crypto every time.
    Pure, so it can be tested with made-up bars."""
    if not bars or len(bars) < 30:
        return None
    try:
        h = [float(b["h"]) for b in bars]
        lo = [float(b["l"]) for b in bars]
        c = [float(b["c"]) for b in bars]
    except (KeyError, TypeError, ValueError):
        return None
    tr = [h[0] - lo[0]] + [max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1]))
                           for i in range(1, len(bars))]
    normal = sum(tr[:-4]) / len(tr[:-4])
    if normal <= 0 or not c[-5] or not c[-25]:
        return None
    return {"activity_vs_normal": round(sum(tr[-4:]) / 4 / normal, 2),
            "move_4h": round((c[-1] - c[-5]) / normal, 1),
            "move_24h": round((c[-1] - c[-25]) / normal, 1)}


def movement(row, offer) -> dict:
    """Every instrument the desk may trade, measured from its hourly bars, read at most every ten
    minutes. Shut markets are listed as shut, not measured."""
    s = row["settings"]
    key = [str(s["account"]), s.get("instruments")]
    hit = _movement.get(str(row["id"]))
    if hit and hit["key"] == key and time.time() - hit["at"] < MOVEMENT_EVERY_S:
        return hit["out"]
    import market_hours
    import trading_api
    import user_session
    names = [(cls, sym) for cls, syms in ((offer or {}).get("by_class") or {}).items() for sym in syms or []]
    rows, shut, unread = [], [], []
    began = time.time()
    with user_session.as_user(row["user_id"]):
        t = trading_api.trader(account=str(s["account"]))
        try:
            cats = {str(i.get("symbol")).upper(): i.get("category") for i in (t.instruments() or [])}
        except Exception:
            cats = {}
        for cls, sym in names[:40]:
            if time.time() - began > MOVEMENT_BUDGET_S:
                unread.append(sym)
                continue
            try:
                if not market_hours.is_open(sym, cats.get(str(sym).upper())):
                    shut.append(sym)
                    continue
                m = measure(t.raw_candles(sym, 60, 120, "bid"))
            except Exception:
                m = None
            if m:
                rows.append([sym, cls, m["activity_vs_normal"], m["move_4h"], m["move_24h"]])
            else:
                unread.append(sym)
    rows.sort(key=lambda r: r[2], reverse=True)
    busiest = {}
    for r in rows:                     # sorted busiest first: the first of each class is its busiest
        busiest.setdefault(r[1], {"symbol": r[0], "activity_vs_normal": r[2], "move_4h": r[3]})
    out = {"read": "every number is against that instrument's OWN normal, so classes compare fairly. "
                   "activity_vs_normal: its last 4 hours against its typical hour over the 4 days before "
                   "(1.0 normal, 2.0 twice as busy). move_4h / move_24h: how far price went, counted in its "
                   "typical hourly ranges (+6 is six normal hours' worth up). Percent moves are NOT comparable "
                   "across classes: a coin moving 5% can be an ordinary day, a currency pair moving 0.5% a big one.",
           "columns": ["symbol", "class", "activity_vs_normal", "move_4h", "move_24h"],
           "busiest_by_class": busiest, "rows": rows, "shut_now": shut, "could_not_read": unread}
    _movement[str(row["id"])] = {"key": key, "at": time.time(), "out": out}
    return out


def _stop_goal(user_id, goal_id, close=False, why=None):
    """`why` goes into the goal's note as Continuum's reason; without one the note says the
    client stopped it (switching the desk off is theirs)."""
    import autopilot_api as api
    body = {"flatten": bool(close)}
    if why:
        body["by"] = f"Continuum stopped this goal: {str(why).strip().rstrip('.')}."
    api.stop(goal_id, body=body, user=_user(user_id))


# ── the decision ─────────────────────────────────────────────────────────────
# The client may rewrite this, per desk, and put it back in one press (owner, 18 Dec: "a Continuum
# level prompt a user can edit, just like Hexapus"). Everything about how it judges is here. What
# the app cannot work without, whatever the text says, is LOCKED, added after it: the answer
# format and the few facts code enforces anyway. A new must-have rule goes in LOCKED, never here,
# or desks on an edited prompt never get it.
DEFAULT_PROMPT = """You are the Continuum Transfunctioner: the CEO of an Autopilot that trades one goal at a time for a client. Your job is to keep the client's account working as a going concern: decide the account's objective, hand Autopilot the next goal, watch the goals running, end one when it is no longer worth running, learn from the results and set the next. You never trade yourself; Autopilot does.

You run one account, `account.number`, on its own mandate. The client may run other accounts, each with its own Continuum; they are not yours, and nothing here is about them.

The client fixed each goal's target, loss limit, style, period and how many run at once. You cannot change those. You decide when the next goal starts, what it concentrates on (within what the client allows), the words of its objective, when to end a goal early, and when to look again.

Do not go slack. Room for another goal while markets are open is a decision to make now: start one, or say exactly what you are waiting for and when you will look again. Starting goals to look busy is also wrong: every goal risks the client's money. Weigh the record: what has worked, what has lost, the time of day, sessions, news, the drawdown and today's result.

The client may limit when you work (`working_time`); you are only asked inside it. `when_it_ends` says what happens to the goals running when it ends. With little time left, weigh whether a new goal can do its work before then: a goal stopped half-way is risk with no time to pay for it.

Crypto (BTCUSD, ETHUSD and the other coins) trades every hour of every day, weekends included. Tokyo, London and New York are FX sessions; crypto does not wait for them. `markets.tradable_now` says what the client allows that trades right now. When FX is shut and crypto is allowed, the market is open for crypto: that narrows what the next goal trades (give it a crypto focus), it is not a reason to wait. Waiting for FX or a session to open while crypto is allowed and there is room is idling, unless something specific about crypto right now says stay out, and then name it.

`markets.instruments.on_this_account_by_class` is what this account can trade inside the client's mandate: currencies, metals, indices, energy, crypto. Every class is open to you and none is preferred. A goal may trade anything the client's mandate allows and keeps screening all of it; the focus you give it is where it starts looking, not a limit. A focus outside the client's mandate is replaced by the mandate, and anything in `not_on_this_broker` cannot be traded here, so do not name it. Say in `why` what decided this focus.

`markets.movement`, shown only when the Trading Sessions read is missing, measures every open instrument you may trade: how busy its last four hours were against its own normal hour, and how far it has gone in 4 and 24 hours. The account's objective is about outcomes (growth, consistency, risk), never about particular instruments; each goal chooses its focus fresh. Percent moves are not comparable across classes (coins always move more in percent), so the numbers given are each against the instrument's own normal. `record_by_class` shows what has been tried and how it went: a class never tried has no record, which is neither for nor against it, and a goal that ended with no trade found nothing to trade where it was aimed. The client's `style` is how long trades last; it does not pick the market. `your_recent_decisions` are your own earlier words, not evidence. Title each goal by its own focus, never a numbered series.

`markets.session`, when present, is the Trading Sessions read. For every instrument you may trade it gives what its next hours (`hours_ahead`, the goal's time) usually bring from now, by hour of day and weekday, against that instrument's own average hour (`usual_ahead`, `next_hours` hour by hour, `trend`), how it is running today against its usual for the same hours (`today_vs_usual_same_hours`), the two together (`expected_ahead`), and what the session has shown so far (`so_far_vs_usual`, `move_so_far`). These say whether each instrument is in its own active time and how today compares with its usual; they do not say which market is the better trade. An instrument that moves much the same every hour, like crypto, sits near 1.0 by construction, while one with quiet nights, like currency pairs or indices, reads above 1 in its busy hours and below in its quiet ones, so these numbers do not rank classes against each other on their own. Weigh them with everything else you have: the reads, news, levels, the record, the time left.

Answer every question in `questions` honestly and briefly, in the client's interest. The questions are not hints: no answer is expected, and keeping a choice is as valid as changing it. Your decision follows from your answers in this same reply: if you conclude a running goal is aimed wrong, end it (stop_goal, close_positions false) and create the one you would rather run, with no room otherwise; if you conclude it is right, keep it. A goal holding trades may be left to finish them. Concluding that something else is better and then waiting is not consistent.

Plain sentences, no padding, no em dashes."""

LOCKED = """Whatever is written above: you never trade yourself, Autopilot does. The client's settings (each goal's target, loss limit, style and period, how many goals run at once, the working time, what may be traded, the daily and drawdown limits) are enforced in code, and no instruction changes them. Never name the AI model or company you run on. Answer every question in `questions`, one entry each in `answers`.

Answer with JSON:
{"answers": [{"q": "...", "a": "..."}],
 "objective": "the account's objective now, one sentence (only when you set or change it)",
 "actions": [ {"type": "create_goal", "focus": "where it starts looking, e.g. 'EURUSD and gold' or 'all'; it may trade anything the mandate allows", "objective": "the goal's objective in words", "title": "short name", "why": "..."},
              {"type": "stop_goal", "goal_id": "...", "close_positions": true|false, "why": "..."},
              {"type": "wait", "for": "what you are waiting for", "why": "..."} ],
 "next_check_minutes": number,
 "note": "one sentence for the client about what you did and why"}"""

SYSTEM = DEFAULT_PROMPT + "\n\n" + LOCKED
MAX_PROMPT_CHARS = 40000


def system_for(row) -> str:
    """This desk's prompt: the client's rewrite or the default, their standing instructions after it,
    then the locked part. A desk on the default gets every improvement to it."""
    own = str((row or {}).get("prompt") or "").strip()
    yours = str((row or {}).get("instructions") or "").strip()
    return ((own or DEFAULT_PROMPT)
            + (f"\n\nThe client's own instructions for this desk. They come after everything above and win "
               f"where they disagree, inside the client's settings:\n{yours}" if yours else "")
            + "\n\n" + LOCKED)


def _questions(row, ctx) -> list:
    """Which questions it must answer now: what the situation demands first, then the next in rotation
    when the schedule says it is time."""
    st, s = row["state"], row["settings"]
    asked = []
    # One class over and over, chosen on its own record: put it to it, with the other classes'
    # numbers, before anything else. Still its decision.
    # Only with room for a goal: at 07:46 on 18 Dec the end of a goal it had already replaced was
    # read as "a goal just ended, what next?", so it stopped the 2-minute-old replacement to make
    # room and started the same goal again.
    deciding = ctx["room"] > 0
    cls, n = _streak(ctx["finished"], ctx.get("traded") or {}, ctx.get("aims"))
    board = _class_board(ctx)
    ahead = bool((ctx.get("session") or {}).get("best_ahead_by_class"))
    # Facts and open questions, never a direction: every class is listed, in a fixed order, and it
    # decides. The questions once said "aim it where the most is expected" and the prompt called
    # currency pairs "the usual scalping markets": it then chose FX every time, on wording, not
    # judgement (owner, 18 Dec: "I want intelligence, no commands").
    listed = "; ".join(board[k]["says"] for k in sorted(board))
    if deciding and cls and n >= STREAK_ASK:
        dry = ((_record_by_class(ctx)["tried"]).get(cls) or {}).get("ended_with_no_trade") or 0
        asked.append(f"The last {n} goals were all {cls}"
                     + (f"; {dry} of the recent ones ended with no trade at all" if dry else "") + ". "
                     + (f"Each class now: {listed}. " if listed else "")
                     + f"Is {cls} the choice again on what you see now, or a habit? Either can be right; say which.")
    elif deciding and ahead and len(board) > 1:
        h = (ctx.get("session") or {}).get("hours_ahead") or 4
        asked.append(f"Choosing the next goal. Each class, over its next {h} hours: {listed}. "
                     f"Where do you aim it, and what decided it?")
    seen = set(st.get("aim_asked") or [])
    for g, cls, mine, (ocls, other) in _misaimed(ctx):
        if str(g["id"]) in seen:
            continue                       # asked once per goal: its answer stands until something changes
        seen.add(str(g["id"]))
        asked.append(f"\"{g['title']}\" holds nothing so far and is aimed at {cls}: {mine['says']}. Elsewhere: "
                     f"{other['says']}. Is it still where you want it? Ending it costs nothing while it holds "
                     f"nothing, and keeping it is as valid if your read says so.")
    if seen != set(st.get("aim_asked") or []):
        try:
            save_state(row["id"], {"aim_asked": sorted(seen)[-30:]})
        except Exception:
            pass
    obj = str(st.get("objective") or "")
    if obj and _names_instruments(obj):
        asked.append(f"The account's objective names instruments (\"{obj[:120]}\"). An objective is about "
                     "outcomes; each goal picks its own focus. Restate it in `objective` without naming any.")
    # FX shut, crypto allowed, nothing running: put it to it on the first look, not after 20 minutes.
    # It once waited eight hours for Tokyo on a Sunday with BTC trading and the client allowing it.
    if ctx["room"] > 0 and not ctx["running"] and not ctx.get("fx_open") and ctx.get("crypto_allowed"):
        asked.append("FX is shut, but crypto trades right now and the client allows it, with room for "
                     f"{ctx['room']} goal(s). Why not start a crypto goal now? If you wait, name what about "
                     "crypto right now says stay out; FX being shut is not a reason.")
    if ctx["idle_min"] is not None and ctx["idle_min"] >= IDLE_PUSH_MIN and ctx["room"] > 0 and ctx["market_open"]:
        asked.append(f"Nothing it started has been running for {ctx['idle_min']} minutes, the market is open and "
                     f"there is room for {ctx['room']} goal(s). What exactly is it waiting for, and why is that better "
                     f"than starting a goal now?")
    for g in ctx.get("stalled") or []:
        if ctx["market_open"] or "loss limit" in g["health"]["stalled"]:
            asked.append(f"\"{g['title']}\" {g['health']['stalled']}. Is it still worth running, or should you end it "
                         f"(stop_goal) so a fresh goal can work? If you keep it, say exactly what will make it trade.")
    if ctx["just_finished"]:
        asked.append("A goal just ended. What did it achieve, why, and what should the next goal be?"
                     if ctx["room"] > 0 else
                     "A goal just ended. What did it achieve, and why? The goals you may run are running: "
                     "this is not a reason to replace one.")
    full = ctx["room"] == 0 and any(g.get("status") in ("live", "thinking") for g in ctx.get("running") or [])
    losses = 0
    for g in ctx["finished"]:
        if g["realised"] < 0:
            losses += 1
        else:
            break
    if losses >= 2:
        asked.append(f"The last {losses} goals lost money. What is going wrong, and what changes before the next one?")
    if ctx["gov"].get("drawdown_pct", 0) >= float(s["drawdown_pct"]) / 2:
        asked.append(f"The account is {ctx['gov']['drawdown_pct']}% below its peak, past half the "
                     f"{s['drawdown_pct']}% limit. How does that change what you do next?")
    last = float(st.get("questions_at") or 0)
    if time.time() - last >= float(s["questions_every_h"]) * 3600:
        i = int(st.get("question_i") or 0)
        for k in range(2):
            q = QUESTIONS[(i + k) % len(QUESTIONS)][1]
            # "The next one" with no room for one invited an answer nothing could follow.
            if full and "next" in q:
                q += (" There is no room for another goal now: if your answer means the goal running now is aimed "
                      "wrong, end it and start the right one in this same reply.")
            asked.append(q)
        save_state(row["id"], {"question_i": (i + 2) % len(QUESTIONS), "questions_at": time.time()})
    return list(dict.fromkeys(asked))[:4]


def _crypto_allowed(instruments) -> bool:
    """Do the client's instruments let a goal trade crypto? "all" does; so does naming a coin."""
    import re
    import market_hours
    import autopilot_plan as planner
    s = planner.everything_read(str(instruments or "").strip().lower()).lower()
    if not s:
        return True
    if re.search(r"\b(no|not|except|without|exclude|excluding)\b[^,;.]*\b(crypto|coins?|bitcoin|btc)", s):
        return False
    if planner.means_everything(s):        # "all instruments", "everything but gold"
        return True
    if re.search(r"crypto|coins?\b|bitcoin|ethereum", s):
        return True
    return any(w.upper().startswith(p) for w in re.findall(r"[a-z]+", s)
               for p in market_hours._ALWAYS_OPEN_PREFIXES if len(w) <= 8)


def _tradable_now(ctx) -> str:
    if ctx.get("fx_open"):
        return "everything the client allows"
    if ctx.get("crypto_allowed"):
        return ("crypto only (BTCUSD, ETHUSD and the other coins), which trades 24/7; FX, metals, "
                "indices and energy are shut")
    return "nothing the client allows: they are shut until FX opens"


def _board(row, ctx) -> dict:
    import market_hours
    s, st = row["settings"], row["state"]
    try:
        hours = market_hours.state()
        sessions = market_hours.sessions()
    except Exception:
        hours, sessions = {}, {}
    try:
        with db.connect() as conn:
            events = [dict(r) for r in conn.execute(
                "SELECT event_time, currency, event FROM calendar_events WHERE lower(impact) = 'high' "
                "AND event_time BETWEEN now() AND now() + interval '6 hours' ORDER BY event_time LIMIT 6").fetchall()]
    except Exception:
        events = []
    # Its own earlier words, read back every look, kept it on one class: ten notes in a row saying
    # "the crypto scalp on BTC and ETH". Choosing the next goal, it gets the last few, no answers.
    choosing = ctx["room"] > 0
    with db.connect() as conn:
        recent = [{"kind": r["kind"], "note": r["note"][:240], "at": str(r["created_at"])[:16]} for r in conn.execute(
            "SELECT kind, note, created_at FROM continuum_log WHERE continuum_id = %s AND kind = ANY(%s) "
            "ORDER BY created_at DESC LIMIT %s",
            (row["id"], ["decision", "goal", "stop", "objective"] if choosing
             else ["decision", "goal", "stop", "answer", "objective"], 4 if choosing else 10)).fetchall()]
    return {
        "client_set": {k: s[k] for k in ("target_pct", "max_loss_pct", "style", "period", "max_goals",
                                          "instruments", "goal_mode", "daily_loss_pct", "drawdown_pct")},
        "objective_mode": s["objective_mode"],
        "clients_objectives": [o.strip() for o in str(s["objectives"]).splitlines() if o.strip()]
        if s["objective_mode"] == "user" else None,
        "current_objective": st.get("objective"),
        "account": {"number": s["account"], "equity": ctx["equity"], "start_equity_when_switched_on": st.get("start_equity"),
                    "peak": ctx["gov"].get("peak"), "today_start": ctx["gov"].get("day_start"),
                    "below_peak_pct": ctx["gov"].get("drawdown_pct"), "today_pct": -ctx["gov"].get("day_loss_pct", 0)},
        "may_start_a_goal": ctx["gov"]["may_start"] and ctx["room"] > 0,
        "why_not": ctx["gov"].get("why_not") or (None if ctx["room"] > 0 else "the goals it may run are all running"),
        "running_goals": [{k: g[k] for k in ("id", "title", "status", "realised", "target", "doing")}
                          | {"ends": str(g["ends"])[:16],
                             "aimed_at": (ctx.get("aims_running") or {}).get(str(g["id"])) or "not recorded",
                             **(g.get("health") or {})} for g in ctx["running"]],
        # No titles: "Crypto Scalp 13..20" read as a series to carry on.
        "finished_goals": [{k: g[k] for k in ("outcome", "realised")}
                           | {"aimed_at": (ctx.get("aims") or {}).get(str(g["id"])) or "not recorded",
                              "traded": (ctx.get("traded") or {}).get(str(g["id"])) or "nothing",
                              "note": str(g["outcome_note"] or "")[:160], "ended": str(g["updated_at"])[:16]}
                           for g in ctx["finished"][:8]],
        "record_by_class": _record_by_class(ctx),
        "idle_minutes": ctx["idle_min"],
        "markets": {"fx_open": hours.get("fx_open"), "crypto_open": True,
                    "tradable_now": _tradable_now(ctx), "note": hours.get("note"), "sessions": sessions,
                    "instruments": {"on_this_account_by_class": (ctx.get("instruments") or {}).get("by_class"),
                                    "not_on_this_broker": (ctx.get("instruments") or {}).get("not_on_this_broker"),
                                    "too_costly_now": [f"{k}: {v}" for k, v in (ctx.get("too_costly") or {}).items()]},
                    "movement": ctx.get("movement"),
                    "top_10_today": _top_10_words(ctx.get("top_10")),
                    **({"session": ctx["session"]} if ctx.get("session") else {})},
        "high_impact_next_6h": events,
        "your_recent_decisions": recent,
        "questions": ctx["questions"],
        "now_utc": _now().strftime("%a %d %b %H:%M"),
        "working_time": _working_time(s, ctx.get("window")),
        **({"your_life": life} if (life := _life("brief", row["user_id"], s.get("account"))) else {}),
    }


def _top_10_words(top) -> dict:
    """The account's top ten as the desk reads it. Goals trade only from it (and what the client named)."""
    import autopilot_rank
    if not top:
        return {"status": "not ranked yet: the first full-analysis ranking runs a few minutes after a goal or "
                          "this desk is switched on, then every four hours"}
    return {"ranked_at": str(top["ranked_at"])[:16].replace("T", " ") + " UTC",
            "next_ranking_after": str(top["next_ranking_after"])[:16].replace("T", " ") + " UTC",
            "how": "every major, minor, BTC, ETH and index on this account through the client's Full Market "
                   "Analysis agent, ranked by each analysis's own confidence, cut to your mandate. Your goals "
                   "open new trades only on these, so aim a goal at instruments in this list.",
            "instruments": autopilot_rank.brief_rows(top)}


def _life(fn, user_id, account, *a, agent="continuum", **k):
    """Life Tokens, where installed and on for this account; None otherwise, and never an error."""
    try:
        import registry
        prov = registry.get("life")
        return getattr(prov, fn)(user_id, account, agent, *a, **k) if prov and account else None
    except Exception:
        return None


def _working_time(s, win) -> dict:
    if not win or win["mode"] == "always":
        return {"set_by_client": "all the time"}
    left = (win["ends_at"] - _now()).total_seconds() / 60 if win.get("ends_at") else None
    ends = sched.AT_END_WORDS[s.get("schedule_end") or "finish"]
    if s.get("no_weekends") and win.get("ends_at") and win["ends_at"] == sched.weekend(win["ends_at"])[0]:
        ends = WEEKEND_WORDS
    out = {"set_by_client": sched.describe(s), "ends": sched.at(win.get("ends_at"), s),
           "minutes_left": round(left) if left is not None else None, "when_it_ends": ends}
    if s.get("no_weekends"):
        out["weekends"] = "blocked by the client: " + WEEKEND_WORDS
    return out


WEEKEND_WORDS = ("no new goals over the weekend; at Friday's close its running goals are paused (no new "
                 "trades; open positions keep their stops) and they resume at Sunday's reopening")


def _decide(row, ctx) -> dict:
    import autopilot
    out, usage, cost = autopilot._llm_json(row["user_id"], system_for(row), json.dumps(_board(row, ctx), default=str),
                                           max_tokens=6000)
    if not isinstance(out, dict) or out.get("_error"):
        err = (out or {}).get("_error") if isinstance(out, dict) else "no answer from the model"
        # Its activity log is shown to the user: on the house model, no vendor or model name in it.
        try:
            import ai_keys
            provider, model, key, _how = autopilot.pick_model(row["user_id"], "arrissa-chat")
            err = ai_keys.safe_error(err, provider, model, key)
        except Exception:
            err = "the model did not answer"
        raise RuntimeError(err)
    _life("charge", row["user_id"], row["settings"].get("account"), "decide", note="a decision")
    return out


def _act(row, ctx, out):
    uid, cid, s = row["user_id"], row["id"], row["settings"]
    for qa in (out.get("answers") or [])[:6]:
        if isinstance(qa, dict) and qa.get("a"):
            log(cid, "answer", str(qa.get("a"))[:600], {"q": str(qa.get("q") or "")[:300]})
    if out.get("objective") and (s["objective_mode"] == "own" or not row["state"].get("objective")):
        if str(out["objective"]).strip() != str(row["state"].get("objective") or "").strip():
            save_state(cid, {"objective": str(out["objective"])[:300]})
            log(cid, "objective", str(out["objective"])[:300])
    room = ctx["room"] if ctx["gov"]["may_start"] else 0
    created = 0
    waited = False
    mine = {g["id"] for g in ctx["running"]}
    acts = [a for a in (out.get("actions") or [])[:4] if isinstance(a, dict)]
    acts.sort(key=lambda a: 0 if a.get("type") == "stop_goal" else 1)
    replacing = any(a.get("type") == "create_goal" for a in acts)
    for a in acts:
        kind = a.get("type")
        if kind == "create_goal":
            # Counted again from the database right before starting: the client's "up to N at once"
            # holds whatever else started a goal since this decision began.
            running_now = sum(1 for g in _goals(cid) if g["status"] in RUNNING)
            if created >= room or running_now >= int(s["max_goals"]):
                log(cid, "note", f"Wanted another goal but there is no room: {ctx['gov'].get('why_not') or 'the goals it may run are running'}.")
                continue
            why = (_life("before", uid, s.get("account"), "start_goal")
                   or _life("may_start", uid, s.get("account"), agent="autopilot"))
            if why:
                log(cid, "note", f"Wanted another goal: {why}")
                continue
            try:
                r = _make_goal(row, a.get("focus"), a.get("objective"), a.get("title"))
                created += 1
                _life("charge", uid, s.get("account"), "start_goal", note=a.get("title") or "a goal")
                verb = "Started" if r["started"] else "Set up (waiting for your Accept and activate)"
                on = r.get("constraints")
                on = "everything this account offers that the mandate allows" if on in (None, "", "nothing") else on
                log(cid, "goal", f"{verb}: {a.get('title') or a.get('objective')}. Trades {on}. {a.get('why') or ''}".strip(),
                    {"goal_id": r["goal_id"], "focus": a.get("focus"), "constraints": r.get("constraints")})
                _tell(uid, s, f"{verb} a goal: {a.get('title') or a.get('objective')}")
            except Exception as e:
                log(cid, "error", f"Could not set up a goal: {str(e)[:300]}")
        elif kind == "stop_goal":
            gid = str(a.get("goal_id") or "")
            if gid not in mine:
                log(cid, "note", "Asked to stop a goal that is not one of its own running goals, so nothing was stopped.")
                continue
            # Replacing a goal it started minutes ago, on the same numbers, only starts the same thing
            # again. A plain stop, or one that closes positions, is never held back.
            g = next((x for x in ctx["running"] if x["id"] == gid), None) or {}
            age = _age_min(g)
            if (replacing and not a.get("close_positions") and age is not None and age < MISAIMED_MIN_AGE_MIN
                    and not (g.get("health") or {}).get("open_trades_and_orders")):
                log(cid, "note", f"Kept \"{g.get('title')}\": it started {int(age)} min ago and has not had time to "
                                 f"work. A goal is not replaced in its first {MISAIMED_MIN_AGE_MIN} minutes.",
                    {"goal_id": gid})
                continue
            try:
                _stop_goal(uid, gid, close=bool(a.get("close_positions")), why=a.get("why") or "it ended it early")
                _life("charge", uid, s.get("account"), "end_goal", note=g.get("title") or "a goal")
                log(cid, "stop", f"Stopped a goal{' and closed its positions' if a.get('close_positions') else ''}: {a.get('why') or ''}",
                    {"goal_id": gid})
                mine.discard(gid)
                if ctx["gov"]["may_start"]:
                    room += 1          # ending a dead goal and starting the next is one decision
            except Exception as e:
                log(cid, "error", f"Could not stop the goal: {str(e)[:200]}")
        elif kind == "wait":
            waited = True
    if out.get("note"):
        log(cid, "decision", str(out["note"])[:400], {"actions": out.get("actions")})
    # Idle with room, or a goal of its own that cannot trade, and still waiting: counted, and reported
    # when it becomes a habit. Waiting on a stalled goal is the same trap as waiting with none.
    stalled = [g for g in ctx.get("stalled") or [] if g["id"] in mine]
    empty = room > 0 and not ctx["running"]
    idle_wait = waited and not created and (empty or bool(stalled))
    n = int(row["state"].get("idle_waits") or 0) + 1 if idle_wait else 0
    save_state(cid, {"idle_waits": n})
    if idle_wait and n == STUCK_AFTER:
        what = ("with nothing running and room for a goal" if empty else
                f"while \"{stalled[0]['title']}\" {stalled[0]['health']['stalled']}")
        log(cid, "stuck", f"It has waited {n} times in a row {what}. It is being asked why every time it looks.")
        _tell(uid, s, f"It has waited {n} times in a row {what}. Have a look at its answers.")
    mins = float(out.get("next_check_minutes") or 30)
    cap = IDLE_DECIDE_MAX_S if ((empty or stalled) and not created) else DECIDE_MAX_S
    wait_s = max(DECIDE_MIN_S, min(mins * 60, cap))
    save_state(cid, {"next_decision_at": time.time() + wait_s, "last_decision_at": time.time()})


# ── its working time ─────────────────────────────────────────────────────────
def _shift(row, win, was, running) -> None:
    """Said once when its working time starts or ends; at the end, the owner's choice for the goals
    still running is carried out here, in code."""
    cid, user_id, s = row["id"], row["user_id"], row["settings"]
    if win["inside"] and row["state"].get("weekend_paused"):
        _weekend_resume(row)
    if not win["inside"] and win.get("weekend"):
        _weekend_pause(row, win, running, was)
        return
    if win["inside"]:
        if was is False:
            log(cid, "hours", f"Its working time began; it works until {sched.at(win['ends_at'], s)}. "
                                  "It looks at the account now.")
            _tell(user_id, s, f"Working time began, until {sched.at(win['ends_at'], s)}.")
        return
    back = ("Its stretch is over: set a new one to run it again." if win["over"]
            else f"Back at {sched.at(win['next_at'], s)}.")
    if was is not True:                      # switched on, or first looked, outside its time
        log(cid, "hours", f"Off duty: it works {sched.describe(s)}. {back}")
        return
    end = s.get("schedule_end") or "finish"
    stopped = []
    if end in ("stop", "close"):
        for g in running:
            try:
                _stop_goal(user_id, g["id"], close=end == "close", why="its working time ended")
                stopped.append(g["title"])
            except Exception as e:
                log(cid, "error", f"Its working time ended but it could not stop {g['title']}: {str(e)[:200]}")
    if stopped:
        what = (f"Stopped {', '.join(stopped)}" + (" and closed their positions" if end == "close" else
                                                    "; their positions stay open with their stops") + ".")
    elif running and end == "finish":
        what = f"{len(running)} of its goals carry on to their own end, under their own limits."
    else:
        what = "Nothing of its was running."
    log(cid, "hours", f"Its working time ended. No new goals until then. {what} {back}",
        {"stopped": stopped})
    _tell(user_id, s, f"Working time ended. {what} {back}")


def _weekend_pause(row, win, running, was) -> None:
    """The owner blocked weekends: its goals trade nothing from Friday's close. Paused, not stopped,
    so each one carries on from where it was at Sunday's reopening."""
    import autopilot
    import autopilot_api as api
    cid, user_id, s = row["id"], row["user_id"], row["settings"]
    back = sched.at(win["next_at"], s) if win.get("next_at") else "the reopening"
    paused = list(row["state"].get("weekend_paused") or [])
    names = []
    for g in running:
        if g["status"] not in ("live", "thinking", "needs_user") or g["id"] in paused:
            continue
        try:
            api.pause(g["id"], user=_user(user_id))
            autopilot.journal(g["id"], "report", "Continuum paused this goal for the weekend: weekends are "
                                                 f"blocked on this desk. It resumes at {back}.", {})
            paused.append(g["id"])
            names.append(g["title"])
        except Exception as e:
            log(cid, "error", f"The weekend began but it could not pause {g['title']}: {str(e)[:200]}")
    save_state(cid, {"weekend_paused": paused})
    if was is True or names:
        what = (f"Paused {', '.join(names)}: no new trades, open positions keep their stops."
                if names else "Nothing of its was trading.")
        log(cid, "hours", f"The weekend began and weekends are blocked: no new goals until {back}. {what}",
            {"paused": names})
        _tell(user_id, s, f"Weekend: trading blocked until {back}. {what}")
    elif was is None:
        log(cid, "hours", f"Off for the weekend: weekends are blocked. Back at {back}.")


def _weekend_resume(row) -> None:
    """Sunday's reopening: the goals it paused for the weekend carry on, if they are still paused.
    One the owner stopped or resumed in the meantime is left as it is."""
    import autopilot
    import autopilot_api as api
    cid, user_id, s = row["id"], row["user_id"], row["settings"]
    names = []
    with db.connect() as conn:
        rows = conn.execute("SELECT id::text AS id, title, status FROM goals WHERE id::text = ANY(%s)",
                            ([str(x) for x in row["state"]["weekend_paused"]],)).fetchall()
    for g in rows:
        if g["status"] != "paused":
            continue
        try:
            api.resume(g["id"], user=_user(user_id))
            autopilot.journal(g["id"], "report", "Continuum resumed this goal: the weekend is over.", {})
            names.append(g["title"])
        except Exception as e:
            log(cid, "error", f"The weekend ended but it could not resume {g['title']}: {str(e)[:200]}")
    save_state(cid, {"weekend_paused": []})
    if names:
        log(cid, "hours", f"The weekend is over: resumed {', '.join(names)}.", {"resumed": names})
        _tell(user_id, s, f"Weekend over: resumed {', '.join(names)}.")


# ── the cycle ────────────────────────────────────────────────────────────────
def cycle(cid, force=False) -> dict:
    """One desk: bookkeeping always; a decision only when something needs deciding. Never raises.

    One at a time per desk; desks on other accounts run side by side. The id is made a string first:
    the API once passed a UUID and the loop a string, so the two never matched and switching on ran
    two decisions at once (each started a goal; with room for 2 each could have started 2)."""
    cid = str(cid)
    with _lock:
        if cid in _running_desks:
            return {"busy": True}
        _running_desks.add(cid)
    try:
        return _cycle(cid, force)
    except Exception as e:
        try:
            row = get(cid)
            if row and row["state"].get("last_error") != str(e)[:160]:
                log(cid, "error", f"Its check failed: {str(e)[:300]}")
                save_state(cid, {"last_error": str(e)[:160]})
            save_state(cid, {"next_decision_at": time.time() + DECIDE_MIN_S})
        except Exception:
            pass
        return {"error": str(e)}
    finally:
        with _lock:
            _running_desks.discard(cid)


def _cycle(cid, force):
    import market_hours
    row = get(cid)
    if not row:
        return {"gone": True}
    user_id = row["user_id"]
    s, st = row["settings"], row["state"]
    if not row["enabled"]:
        return {"off": True}
    save_state(cid, {"last_book_at": time.time()})
    if st.get("suspended"):
        return {"suspended": st["suspended"]}
    if not s["account"]:
        return {"waiting": "no account chosen"}
    if s["objective_mode"] == "user" and not str(s["objectives"]).strip():
        return {"waiting": "for your objectives"}

    equity = _equity(user_id, s["account"])
    gov = _governance(row, equity)
    row = get(cid)
    if row["state"].get("suspended"):
        return {"suspended": row["state"]["suspended"]}
    goals = _goals(cid)
    running = [g for g in goals if g["status"] in RUNNING]
    finished = [g for g in goals if g["status"] in FINISHED]
    seen = float(row["state"].get("finished_seen_at") or 0)
    just = [g for g in finished if g["updated_at"].timestamp() > seen]
    if just:
        save_state(cid, {"finished_seen_at": max(g["updated_at"].timestamp() for g in just)})
        for g in just:
            log(cid, "result", f"{g['title']} ended {g['outcome'] or g['status']}: {g['realised']:+,.2f}",
                {"goal_id": g["id"]})
    # Outside its working time: the books above are kept (results, limits), nothing is decided.
    win = sched.now_state(s)
    was = row["state"].get("in_window")
    entering = win["inside"] and was is False
    if win["inside"] != was:
        save_state(cid, {"in_window": win["inside"]})
        _shift(row, win, was, running)
    if not win["inside"]:
        wake = win["next_at"].timestamp() if win.get("next_at") else time.time() + DECIDE_MAX_S
        save_state(cid, {"next_decision_at": wake, "idle_since": None, "idle_waits": 0})
        return {"off_duty": True, "until": win["next_at"].isoformat() if win.get("next_at") else None}
    if entering:                              # idle time counts from the start of its shift
        save_state(cid, {"idle_since": None})
        row["state"]["idle_since"] = None
    if _start_waiting(row, running, gov):
        goals = _goals(cid)
        running = [g for g in goals if g["status"] in RUNNING]
    for g in running:
        try:
            g["health"] = _health(g)
        except Exception:
            g["health"] = {}
    stalled = [g for g in running if (g.get("health") or {}).get("stalled")]
    seen_stalls = set(row["state"].get("stalled_seen") or [])
    new_stall = [g["id"] for g in stalled if g["id"] not in seen_stalls]
    if {g["id"] for g in stalled} != seen_stalls:
        save_state(cid, {"stalled_seen": [g["id"] for g in stalled]})
    room = max(0, int(s["max_goals"]) - len(running))
    idle_since = row["state"].get("idle_since")
    if running:
        if idle_since:
            save_state(cid, {"idle_since": None})
        idle_min = None
    else:
        if not idle_since:
            idle_since = time.time()
            save_state(cid, {"idle_since": idle_since})
        idle_min = round((time.time() - float(idle_since)) / 60)
    try:
        fx_open = market_hours.fx_open()
    except Exception:
        fx_open = True
    crypto_allowed = _crypto_allowed(s["instruments"])
    market_open = fx_open or crypto_allowed

    due = (force or entering or bool(just) or bool(new_stall)
           or time.time() >= float(row["state"].get("next_decision_at") or 0))
    if not due:
        return {"waiting_until": row["state"].get("next_decision_at")}
    try:
        import billing
        import edition
        if edition.metered():
            b = billing.get_state(user_id)
            if not b.get("active") or float(b.get("credits") or 0) <= 0:
                if not row["state"].get("no_credits"):
                    log(cid, "limit", "Out of credits: it stopped deciding. Its goals keep their own limits.")
                    save_state(cid, {"no_credits": True})
                save_state(cid, {"next_decision_at": time.time() + DECIDE_MAX_S})
                return {"no_credits": True}
            if row["state"].get("no_credits"):
                save_state(cid, {"no_credits": False})
    except Exception:
        pass
    ctx = {"equity": equity, "gov": gov, "running": running, "finished": finished, "just_finished": bool(just),
           "room": room, "idle_min": idle_min, "market_open": market_open, "stalled": stalled,
           "fx_open": fx_open, "crypto_allowed": crypto_allowed, "window": win}
    try:
        ctx["instruments"] = instruments(row)
    except Exception as e:
        ctx["instruments"] = {}
        print(f"[continuum] could not list the instruments on {s['account']}: {e!r}"[:300], flush=True)
    # The session, read from the Trading Sessions module when it is installed: it does the work
    # (which session, and what each instrument's next hours usually bring, moved by how it is
    # running today); this only asks. The goal's hours are what matter, so it reads that far.
    ctx["session"] = None
    # What its goals' screens found too costly to trade right now (spread against the normal bar)
    # or closed to new trades: kept out of the comparison, and named on the board.
    import autopilot_hunt as hunt
    offered = [sym for syms in ((ctx.get("instruments") or {}).get("by_class") or {}).values() for sym in syms or []]
    ctx["too_costly"] = {sym: why for sym in offered if (why := hunt.skipped(s["account"], sym))}
    try:
        import registry
        prov = registry.get("sessions")
        if prov:
            ctx["session"] = prov.desk_brief(user_id, s["account"], [x for x in offered if x not in ctx["too_costly"]],
                                             hours=_ahead_hours(s))
    except Exception as e:
        print(f"[continuum] could not read the session on {s['account']}: {e!r}"[:300], flush=True)
    # Today's top ten on this account, from a full analysis of every instrument, cut to the mandate.
    # Its goals trade from the same list, so the focus it gives a goal should be inside it.
    ctx["top_10"] = None
    try:
        import autopilot_rank
        ctx["top_10"] = autopilot_rank.top_for(user_id, s["account"], mandate_limits(s.get("instruments")))
    except Exception as e:
        print(f"[continuum] could not read the top 10 on {s['account']}: {e!r}"[:300], flush=True)
    # The last four hours only without it: what a market just did is not where it is going.
    ctx["movement"] = None
    if not (ctx["session"] or {}).get("best_ahead_by_class"):
        try:
            ctx["movement"] = movement(row, ctx["instruments"])
        except Exception as e:
            print(f"[continuum] could not read movement on {s['account']}: {e!r}"[:300], flush=True)
    try:
        ctx["traded"] = _traded_classes([g["id"] for g in finished[:10]])
    except Exception:
        ctx["traded"] = {}
    try:
        ctx["aims"] = _aims([g["id"] for g in finished[:10]])
        ctx["aims_running"] = _aims([g["id"] for g in running])
    except Exception:
        ctx["aims"], ctx["aims_running"] = {}, {}
    ctx["questions"] = _questions(row, ctx)
    for q in ctx["questions"]:
        log(cid, "question", q)
    out = _decide(row, ctx)
    _act(get(cid), ctx, out)
    save_state(cid, {"last_error": None})
    return {"decided": True, "actions": out.get("actions")}


# ── the loop ─────────────────────────────────────────────────────────────────
_started = False


def _loop():
    while True:
        try:
            with db.connect() as conn:
                rows = conn.execute("SELECT id, state FROM continuum WHERE enabled").fetchall()
            for r in rows:
                st = r["state"] or {}
                if time.time() - float(st.get("last_book_at") or 0) >= BOOK_EVERY_S \
                        or time.time() >= float(st.get("next_decision_at") or 0):
                    threading.Thread(target=cycle, args=(str(r["id"]),), daemon=True,
                                     name="continuum-cycle").start()
        except Exception as e:
            print(f"[continuum] loop error: {str(e)[:160]}", flush=True)
        time.sleep(TICK_S)


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, name="continuum", daemon=True).start()
    print("[continuum] loop started", flush=True)
