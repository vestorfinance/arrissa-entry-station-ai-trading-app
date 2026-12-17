"""The Continuum Transfunctioner: the CEO of Autopilot.

Autopilot pursues one goal. This keeps the account working as a going concern: it sets the objective,
hands goals to Autopilot, watches them, ends them, learns from them and sets the next, without stopping.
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
_running_users: set = set()


# ── storage ───────────────────────────────────────────────────────────────────
def _now():
    return datetime.now(timezone.utc)


def get(user_id) -> dict:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM continuum WHERE user_id = %s", (user_id,)).fetchone()
        if not r:
            conn.execute("INSERT INTO continuum (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING", (user_id,))
            conn.commit()
            r = conn.execute("SELECT * FROM continuum WHERE user_id = %s", (user_id,)).fetchone()
    return {"user_id": str(r["user_id"]), "enabled": r["enabled"],
            "settings": {**DEFAULTS, **(r["settings"] or {})}, "state": dict(r["state"] or {})}


def save_state(user_id, patch: dict):
    with db.connect() as conn:
        conn.execute("UPDATE continuum SET state = COALESCE(state, '{}'::jsonb) || %s::jsonb, updated_at = now() "
                     "WHERE user_id = %s", (json.dumps(patch, default=str), user_id))
        conn.commit()


def log(user_id, kind, note, detail=None):
    note = str(note or "").replace(" — ", ", ").replace("—", ", ")[:600]
    with db.connect() as conn:
        conn.execute("INSERT INTO continuum_log (user_id, kind, note, detail) VALUES (%s, %s, %s, %s)",
                     (user_id, kind, note, json.dumps(detail or {}, default=str)))
        conn.commit()


def _tell(user_id, settings, text):
    """Key moments go to Telegram too when the owner chose it. Never in the way of anything."""
    if settings.get("updates") != "telegram":
        return
    try:
        import registry
        ch = registry.get("telegram:goals")
        if ch:
            ch.send(user_id, f"*Continuum*\n{text}")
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


def _goals(user_id) -> list:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT g.id, g.title, g.status, g.mode, g.outcome, g.outcome_note, g.created_at, g.updated_at, "
            "g.horizon_end, g.view->>'doing' AS doing, g.plan->'hard'->'target_money' AS target, "
            "(SELECT COALESCE(SUM(realised), 0) FROM goal_positions p WHERE p.goal_id = g.id "
            " AND p.realised IS NOT NULL) AS realised "
            "FROM goals g WHERE g.user_id = %s AND g.origin = 'continuum' ORDER BY g.created_at DESC LIMIT 30",
            (user_id,)).fetchall()
    return [{"id": str(r["id"]), "title": r["title"], "status": r["status"], "mode": r["mode"],
             "outcome": r["outcome"], "outcome_note": r["outcome_note"], "realised": float(r["realised"] or 0),
             "target": float(r["target"]) if r["target"] is not None else None, "doing": r["doing"],
             "created_at": r["created_at"], "updated_at": r["updated_at"], "ends": r["horizon_end"]} for r in rows]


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
def _governance(user_id, row, equity) -> dict:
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
    save_state(user_id, patch)
    st.update(patch)

    dd = (peak - equity) / peak * 100 if peak else 0
    day_loss = (day_start - equity) / day_start * 100 if day_start else 0
    out.update(drawdown_pct=round(dd, 2), day_loss_pct=round(day_loss, 2), peak=peak, day_start=day_start)
    if dd >= float(s["drawdown_pct"]):
        _suspend(user_id, row, f"the account is {dd:.1f}% below its peak of {peak:,.2f}, past the "
                                f"{s['drawdown_pct']}% limit")
        return {**out, "may_start": False, "why_not": "suspended at the drawdown limit"}
    if day_loss >= float(s["daily_loss_pct"]):
        if st.get("paused_day") != today:
            save_state(user_id, {"paused_day": today})
            log(user_id, "limit", f"Down {day_loss:.1f}% today, past the {s['daily_loss_pct']}% daily limit. "
                                  "No new goals until tomorrow (UTC); running goals keep their own limits.")
            _tell(user_id, s, f"Down {day_loss:.1f}% today. No new goals until tomorrow.")
        return {**out, "may_start": False, "why_not": "the daily loss limit is reached; new goals wait for tomorrow"}
    return out


def _suspend(user_id, row, why):
    """Capital preservation: stop its goals, close their positions, and wait for the owner."""
    if row["state"].get("suspended"):
        return
    save_state(user_id, {"suspended": why, "suspended_at": _now().isoformat()})
    stopped = []
    for g in _goals(user_id):
        if g["status"] in RUNNING:
            try:
                _stop_goal(user_id, g["id"], close=True)
                stopped.append(g["title"])
            except Exception:
                pass
    log(user_id, "suspend", f"Suspended: {why}. Stopped its goals and closed their positions"
                            + (f" ({', '.join(stopped)})" if stopped else "") + ". Resume it when you are ready.",
        {"stopped": stopped})
    _tell(user_id, row["settings"], f"Suspended: {why}. Its goals are stopped. Resume it from its page.")


# ── acting through Autopilot ─────────────────────────────────────────────────
def _user(user_id):
    with db.connect() as conn:
        r = conn.execute("SELECT id, email FROM users WHERE id = %s", (user_id,)).fetchone()
    return {"id": str(r["id"]), "email": r["email"]}


def _make_goal(user_id, s, focus, objective, title) -> dict:
    """A goal on the owner's parameters, through Autopilot's own intake, then started through its own
    approval when the owner chose that. Never replaces or touches the owner's own goals."""
    import autopilot_api as api
    from fastapi import HTTPException
    user = _user(user_id)
    target, loss = f"{float(s['target_pct']):g}%", f"{float(s['max_loss_pct']):g}%"
    constraints = "nothing" if str(focus or "all").strip().lower() in ("", "all", "anything") else str(focus)
    words = str(objective or "").strip() or f"make {target}"
    if target not in words:
        words = f"{words} (target {target})"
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
        conn.execute("UPDATE goals SET origin = 'continuum' WHERE id = %s", (gid,))
        g = conn.execute("SELECT plan_hash, status FROM goals WHERE id = %s", (gid,)).fetchone()
        conn.commit()
    started = False
    if s["start_goals"] == "auto":
        try:
            api.approve(gid, body={"hash": g["plan_hash"], "mode": s["goal_mode"]}, user=user)
            started = True
        except HTTPException as e:
            log(user_id, "error", f"Set up a goal but could not start it: {e.detail}", {"goal_id": gid})
    return {"goal_id": gid, "started": started}


def _stop_goal(user_id, goal_id, close=False):
    import autopilot_api as api
    api.stop(goal_id, body={"flatten": bool(close)}, user=_user(user_id))


# ── the decision ─────────────────────────────────────────────────────────────
SYSTEM = """You are the Continuum Transfunctioner: the CEO of an Autopilot that trades one goal at a time for a client. Your job is to keep the client's account working as a going concern: decide the account's objective, hand Autopilot the next goal, watch the goals running, end one when it is no longer worth running, learn from the results and set the next. You never trade yourself; Autopilot does.

The client fixed each goal's target, loss limit, style, period and how many run at once. You cannot change those. You decide when the next goal starts, what it concentrates on (within what the client allows), the words of its objective, when to end a goal early, and when to look again.

Do not go slack. Room for another goal while markets are open is a decision to make now: start one, or say exactly what you are waiting for and when you will look again. Starting goals to look busy is also wrong: every goal risks the client's money. Weigh the record: what has worked, what has lost, the time of day, sessions, news, the drawdown and today's result.

The client may limit when you work (`working_time`); you are only asked inside it. `when_it_ends` says what happens to the goals running when it ends. With little time left, weigh whether a new goal can do its work before then: a goal stopped half-way is risk with no time to pay for it.

Crypto (BTCUSD, ETHUSD and the other coins) trades every hour of every day, weekends included. Tokyo, London and New York are FX sessions; crypto does not wait for them. `markets.tradable_now` says what the client allows that trades right now. When FX is shut and crypto is allowed, the market is open for crypto: that narrows what the next goal trades (give it a crypto focus), it is not a reason to wait. Waiting for FX or a session to open while crypto is allowed and there is room is idling, unless something specific about crypto right now says stay out, and then name it.

Answer every question in `questions` honestly and briefly, in the client's interest, and let the answers drive the decision.

Plain sentences, no padding, no em dashes.

Answer with JSON:
{"answers": [{"q": "...", "a": "..."}],
 "objective": "the account's objective now, one sentence (only when you set or change it)",
 "actions": [ {"type": "create_goal", "focus": "what to trade, e.g. 'EURUSD and gold' or 'all'", "objective": "the goal's objective in words", "title": "short name", "why": "..."},
              {"type": "stop_goal", "goal_id": "...", "close_positions": true|false, "why": "..."},
              {"type": "wait", "for": "what you are waiting for", "why": "..."} ],
 "next_check_minutes": number,
 "note": "one sentence for the client about what you did and why"}"""


def _questions(row, ctx) -> list:
    """Which questions it must answer now: what the situation demands first, then the next in rotation
    when the schedule says it is time."""
    st, s = row["state"], row["settings"]
    asked = []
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
        asked.append("A goal just ended. What did it achieve, why, and what should the next goal be?")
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
            asked.append(QUESTIONS[(i + k) % len(QUESTIONS)][1])
        save_state(row["user_id"], {"question_i": (i + 2) % len(QUESTIONS), "questions_at": time.time()})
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
    with db.connect() as conn:
        recent = [{"kind": r["kind"], "note": r["note"], "at": str(r["created_at"])[:16]} for r in conn.execute(
            "SELECT kind, note, created_at FROM continuum_log WHERE user_id = %s AND kind IN "
            "('decision', 'goal', 'stop', 'answer', 'objective') ORDER BY created_at DESC LIMIT 10",
            (row["user_id"],)).fetchall()]
    return {
        "client_set": {k: s[k] for k in ("target_pct", "max_loss_pct", "style", "period", "max_goals",
                                          "instruments", "goal_mode", "daily_loss_pct", "drawdown_pct")},
        "objective_mode": s["objective_mode"],
        "clients_objectives": [o.strip() for o in str(s["objectives"]).splitlines() if o.strip()]
        if s["objective_mode"] == "user" else None,
        "current_objective": st.get("objective"),
        "account": {"equity": ctx["equity"], "start_equity_when_switched_on": st.get("start_equity"),
                    "peak": ctx["gov"].get("peak"), "today_start": ctx["gov"].get("day_start"),
                    "below_peak_pct": ctx["gov"].get("drawdown_pct"), "today_pct": -ctx["gov"].get("day_loss_pct", 0)},
        "may_start_a_goal": ctx["gov"]["may_start"] and ctx["room"] > 0,
        "why_not": ctx["gov"].get("why_not") or (None if ctx["room"] > 0 else "the goals it may run are all running"),
        "running_goals": [{k: g[k] for k in ("id", "title", "status", "realised", "target", "doing")}
                          | {"ends": str(g["ends"])[:16], **(g.get("health") or {})} for g in ctx["running"]],
        "finished_goals": [{k: g[k] for k in ("title", "outcome", "realised")}
                           | {"note": str(g["outcome_note"] or "")[:160], "ended": str(g["updated_at"])[:16]}
                           for g in ctx["finished"][:8]],
        "idle_minutes": ctx["idle_min"],
        "markets": {"fx_open": hours.get("fx_open"), "crypto_open": True,
                    "tradable_now": _tradable_now(ctx), "note": hours.get("note"), "sessions": sessions},
        "high_impact_next_6h": events,
        "your_recent_decisions": recent,
        "questions": ctx["questions"],
        "now_utc": _now().strftime("%a %d %b %H:%M"),
        "working_time": _working_time(s, ctx.get("window")),
    }


def _working_time(s, win) -> dict:
    if not win or win["mode"] == "always":
        return {"set_by_client": "all the time"}
    left = (win["ends_at"] - _now()).total_seconds() / 60 if win.get("ends_at") else None
    return {"set_by_client": sched.describe(s), "ends": sched.at(win.get("ends_at"), s),
            "minutes_left": round(left) if left is not None else None,
            "when_it_ends": sched.AT_END_WORDS[s.get("schedule_end") or "finish"]}


def _decide(row, ctx) -> dict:
    import autopilot
    out, usage, cost = autopilot._llm_json(row["user_id"], SYSTEM, json.dumps(_board(row, ctx), default=str),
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
    return out


def _act(row, ctx, out):
    uid, s = row["user_id"], row["settings"]
    for qa in (out.get("answers") or [])[:6]:
        if isinstance(qa, dict) and qa.get("a"):
            log(uid, "answer", str(qa.get("a"))[:600], {"q": str(qa.get("q") or "")[:300]})
    if out.get("objective") and (s["objective_mode"] == "own" or not row["state"].get("objective")):
        if str(out["objective"]).strip() != str(row["state"].get("objective") or "").strip():
            save_state(uid, {"objective": str(out["objective"])[:300]})
            log(uid, "objective", str(out["objective"])[:300])
    room = ctx["room"] if ctx["gov"]["may_start"] else 0
    created = 0
    waited = False
    mine = {g["id"] for g in ctx["running"]}
    for a in (out.get("actions") or [])[:4]:
        if not isinstance(a, dict):
            continue
        kind = a.get("type")
        if kind == "create_goal":
            # Counted again from the database right before starting: the client's "up to N at once"
            # holds whatever else started a goal since this decision began.
            running_now = sum(1 for g in _goals(uid) if g["status"] in RUNNING)
            if created >= room or running_now >= int(s["max_goals"]):
                log(uid, "note", f"Wanted another goal but there is no room: {ctx['gov'].get('why_not') or 'the goals it may run are running'}.")
                continue
            try:
                r = _make_goal(uid, s, a.get("focus"), a.get("objective"), a.get("title"))
                created += 1
                verb = "Started" if r["started"] else "Set up (waiting for your Accept and activate)"
                log(uid, "goal", f"{verb}: {a.get('title') or a.get('objective')}. {a.get('why') or ''}".strip(),
                    {"goal_id": r["goal_id"], "focus": a.get("focus")})
                _tell(uid, s, f"{verb} a goal: {a.get('title') or a.get('objective')}")
            except Exception as e:
                log(uid, "error", f"Could not set up a goal: {str(e)[:300]}")
        elif kind == "stop_goal":
            gid = str(a.get("goal_id") or "")
            if gid not in mine:
                log(uid, "note", "Asked to stop a goal that is not one of its own running goals, so nothing was stopped.")
                continue
            try:
                _stop_goal(uid, gid, close=bool(a.get("close_positions")))
                log(uid, "stop", f"Stopped a goal{' and closed its positions' if a.get('close_positions') else ''}: {a.get('why') or ''}",
                    {"goal_id": gid})
                mine.discard(gid)
                if ctx["gov"]["may_start"]:
                    room += 1          # ending a dead goal and starting the next is one decision
            except Exception as e:
                log(uid, "error", f"Could not stop the goal: {str(e)[:200]}")
        elif kind == "wait":
            waited = True
    if out.get("note"):
        log(uid, "decision", str(out["note"])[:400], {"actions": out.get("actions")})
    # Idle with room, or a goal of its own that cannot trade, and still waiting: counted, and reported
    # when it becomes a habit. Waiting on a stalled goal is the same trap as waiting with none.
    stalled = [g for g in ctx.get("stalled") or [] if g["id"] in mine]
    empty = room > 0 and not ctx["running"]
    idle_wait = waited and not created and (empty or bool(stalled))
    n = int(row["state"].get("idle_waits") or 0) + 1 if idle_wait else 0
    save_state(uid, {"idle_waits": n})
    if idle_wait and n == STUCK_AFTER:
        what = ("with nothing running and room for a goal" if empty else
                f"while \"{stalled[0]['title']}\" {stalled[0]['health']['stalled']}")
        log(uid, "stuck", f"It has waited {n} times in a row {what}. It is being asked why every time it looks.")
        _tell(uid, s, f"It has waited {n} times in a row {what}. Have a look at its answers.")
    mins = float(out.get("next_check_minutes") or 30)
    cap = IDLE_DECIDE_MAX_S if ((empty or stalled) and not created) else DECIDE_MAX_S
    wait_s = max(DECIDE_MIN_S, min(mins * 60, cap))
    save_state(uid, {"next_decision_at": time.time() + wait_s, "last_decision_at": time.time()})


# ── its working time ─────────────────────────────────────────────────────────
def _shift(user_id, s, win, was, running) -> None:
    """Said once when its working time starts or ends; at the end, the owner's choice for the goals
    still running is carried out here, in code."""
    if win["inside"]:
        if was is False:
            log(user_id, "hours", f"Its working time began; it works until {sched.at(win['ends_at'], s)}. "
                                  "It looks at the account now.")
            _tell(user_id, s, f"Working time began, until {sched.at(win['ends_at'], s)}.")
        return
    back = ("Its stretch is over: set a new one to run it again." if win["over"]
            else f"Back at {sched.at(win['next_at'], s)}.")
    if was is not True:                      # switched on, or first looked, outside its time
        log(user_id, "hours", f"Off duty: it works {sched.describe(s)}. {back}")
        return
    end = s.get("schedule_end") or "finish"
    stopped = []
    if end in ("stop", "close"):
        for g in running:
            try:
                _stop_goal(user_id, g["id"], close=end == "close")
                stopped.append(g["title"])
            except Exception as e:
                log(user_id, "error", f"Its working time ended but it could not stop {g['title']}: {str(e)[:200]}")
    if stopped:
        what = (f"Stopped {', '.join(stopped)}" + (" and closed their positions" if end == "close" else
                                                    "; their positions stay open with their stops") + ".")
    elif running and end == "finish":
        what = f"{len(running)} of its goals carry on to their own end, under their own limits."
    else:
        what = "Nothing of its was running."
    log(user_id, "hours", f"Its working time ended. No new goals until then. {what} {back}",
        {"stopped": stopped})
    _tell(user_id, s, f"Working time ended. {what} {back}")


# ── the cycle ────────────────────────────────────────────────────────────────
def cycle(user_id, force=False) -> dict:
    """Bookkeeping always; a decision only when something needs deciding. Never raises.

    One at a time per user. The id is made a string first: the API passes the users row's UUID and
    the loop a string, so the two never matched and switching on ran two decisions at once (each
    started a goal; with room for 2 each could have started 2)."""
    user_id = str(user_id)
    with _lock:
        if user_id in _running_users:
            return {"busy": True}
        _running_users.add(user_id)
    try:
        return _cycle(user_id, force)
    except Exception as e:
        try:
            row = get(user_id)
            if row["state"].get("last_error") != str(e)[:160]:
                log(user_id, "error", f"Its check failed: {str(e)[:300]}")
                save_state(user_id, {"last_error": str(e)[:160]})
            save_state(user_id, {"next_decision_at": time.time() + DECIDE_MIN_S})
        except Exception:
            pass
        return {"error": str(e)}
    finally:
        with _lock:
            _running_users.discard(user_id)


def _cycle(user_id, force):
    import market_hours
    row = get(user_id)
    s, st = row["settings"], row["state"]
    if not row["enabled"]:
        return {"off": True}
    save_state(user_id, {"last_book_at": time.time()})
    if st.get("suspended"):
        return {"suspended": st["suspended"]}
    if not s["account"]:
        return {"waiting": "no account chosen"}
    if s["objective_mode"] == "user" and not str(s["objectives"]).strip():
        return {"waiting": "for your objectives"}

    equity = _equity(user_id, s["account"])
    gov = _governance(user_id, row, equity)
    row = get(user_id)
    if row["state"].get("suspended"):
        return {"suspended": row["state"]["suspended"]}
    goals = _goals(user_id)
    running = [g for g in goals if g["status"] in RUNNING]
    finished = [g for g in goals if g["status"] in FINISHED]
    seen = float(row["state"].get("finished_seen_at") or 0)
    just = [g for g in finished if g["updated_at"].timestamp() > seen]
    if just:
        save_state(user_id, {"finished_seen_at": max(g["updated_at"].timestamp() for g in just)})
        for g in just:
            log(user_id, "result", f"{g['title']} ended {g['outcome'] or g['status']}: {g['realised']:+,.2f}",
                {"goal_id": g["id"]})
    # Outside its working time: the books above are kept (results, limits), nothing is decided.
    win = sched.now_state(s)
    was = row["state"].get("in_window")
    entering = win["inside"] and was is False
    if win["inside"] != was:
        save_state(user_id, {"in_window": win["inside"]})
        _shift(user_id, s, win, was, running)
    if not win["inside"]:
        wake = win["next_at"].timestamp() if win.get("next_at") else time.time() + DECIDE_MAX_S
        save_state(user_id, {"next_decision_at": wake, "idle_since": None, "idle_waits": 0})
        return {"off_duty": True, "until": win["next_at"].isoformat() if win.get("next_at") else None}
    if entering:                              # idle time counts from the start of its shift
        save_state(user_id, {"idle_since": None})
        row["state"]["idle_since"] = None
    for g in running:
        try:
            g["health"] = _health(g)
        except Exception:
            g["health"] = {}
    stalled = [g for g in running if (g.get("health") or {}).get("stalled")]
    seen_stalls = set(row["state"].get("stalled_seen") or [])
    new_stall = [g["id"] for g in stalled if g["id"] not in seen_stalls]
    if {g["id"] for g in stalled} != seen_stalls:
        save_state(user_id, {"stalled_seen": [g["id"] for g in stalled]})
    room = max(0, int(s["max_goals"]) - len(running))
    idle_since = row["state"].get("idle_since")
    if running:
        if idle_since:
            save_state(user_id, {"idle_since": None})
        idle_min = None
    else:
        if not idle_since:
            idle_since = time.time()
            save_state(user_id, {"idle_since": idle_since})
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
                    log(user_id, "limit", "Out of credits: it stopped deciding. Its goals keep their own limits.")
                    save_state(user_id, {"no_credits": True})
                save_state(user_id, {"next_decision_at": time.time() + DECIDE_MAX_S})
                return {"no_credits": True}
            if row["state"].get("no_credits"):
                save_state(user_id, {"no_credits": False})
    except Exception:
        pass
    ctx = {"equity": equity, "gov": gov, "running": running, "finished": finished, "just_finished": bool(just),
           "room": room, "idle_min": idle_min, "market_open": market_open, "stalled": stalled,
           "fx_open": fx_open, "crypto_allowed": crypto_allowed, "window": win}
    ctx["questions"] = _questions(row, ctx)
    for q in ctx["questions"]:
        log(user_id, "question", q)
    out = _decide(row, ctx)
    _act(get(user_id), ctx, out)
    save_state(user_id, {"last_error": None})
    return {"decided": True, "actions": out.get("actions")}


# ── the loop ─────────────────────────────────────────────────────────────────
_started = False


def _loop():
    while True:
        try:
            with db.connect() as conn:
                rows = conn.execute("SELECT user_id, state FROM continuum WHERE enabled").fetchall()
            for r in rows:
                st = r["state"] or {}
                if time.time() - float(st.get("last_book_at") or 0) >= BOOK_EVERY_S \
                        or time.time() >= float(st.get("next_decision_at") or 0):
                    threading.Thread(target=cycle, args=(str(r["user_id"]),), daemon=True,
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
