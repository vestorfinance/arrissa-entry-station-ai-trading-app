"""Autopilot, as the chat assistant sees it.

The assistant and Autopilot trade the same accounts, and until now the assistant had
no idea Autopilot existed. Asked "how is my autopilot doing?" it could only guess;
asked to close a position a goal was managing, it closed it without a word; asked to
"trade for me today" it started placing trades itself instead of setting up the thing
built for exactly that. And because the Telegram bot talks to the assistant, a goal's
question could not be answered from Telegram either.

So the assistant gets three things here:

  a short block in its system prompt naming the goals that are running, what each is
  doing and which positions are theirs, read from the database only (no broker call);

  tools to read a goal properly, to act on one (look now, pause, resume, stop, answer
  its question, change a limit, approve, go live) and to set one up from the
  conversation;

  rules about the overlap, in the prompt block.

Everything goes through the same functions the Autopilot page calls, so the checks are
the same ones: ownership, plan limits, the approval hash, the live-money gate. Costs in
money and model names are never included, for the same reason the page strips them.

ONLY THE USER STARTS TRADING. A goal puts orders on an account, so starting one is the
user's own act, like placing an order: they press Accept and activate in a dialog, which
sends the plan version it showed, on their session. The assistant has no tool that reaches
that. Asked to start, resume, start early or go live, it returns `activation`, and the app
opens the dialog. Stopping and pausing it can still do itself: those only ever reduce risk.
"""
from datetime import datetime, timezone

import db

RUNNING = ("live", "thinking", "needs_user")
# Refusals that mean something was broken, not that the trade was wrong.
FAULTS = {"stale_quote", "unreadable", "no_goal"}
OPEN_STATES = RUNNING + ("paused", "scheduled", "proposed", "draft")

TOOLS = [
    {"name": "autopilot_goals",
     "description": "The user's Autopilot goals: what each is doing now, time left, profit, its open "
                    "positions, and anything waiting on the user. Call it whenever the user asks about "
                    "Autopilot, a goal, 'my bot', or a position they did not open themselves.",
     "input_schema": {"type": "object", "properties": {
         "include_finished": {"type": "boolean", "description": "Also list goals that have ended."}}}},
    {"name": "autopilot_goal",
     "description": "One Autopilot goal in depth: plan and limits, open positions, its read on each "
                    "instrument and why, what it is waiting for, what it passed on, its recent journal, "
                    "trade record and lessons. Use it to explain what a goal did or why it is idle; "
                    "answer from this, never guess.",
     "input_schema": {"type": "object", "properties": {
         "goal": {"type": "string", "description": "The goal's id, the start of it, or part of its title. "
                                                   "Omit when there is only one running."}}}},
    {"name": "autopilot_control",
     "description": "Act on a goal for the user. action: look_now (sit down now; put what to look at in "
                    "`note`), pause, resume, stop (flatten=true also closes its positions), answer (its "
                    "waiting question, in `answer`), change_limits (`limits`: target, max_loss, daily_loss, as "
                    "amounts or percentages like '2%'; risk_per_trade_pct, max_positions; style: scalping, "
                    "intraday, swing or position; add_instruments like 'gold' to add to what it trades, "
                    "remove_instruments to take one off, or instruments to replace the list; horizon like "
                    "'3 days'. A running goal revisits its plan after any of these), go_paper (move a running goal onto the paper book), stop (also "
                    "cancels a scheduled goal), change_updates (`updates`: 'telegram' or 'only here'), "
                    "change_approval (`approval_mode`: 'full autonomy', 'approve each trade', 'ask above 1 lot', "
                    "when the user asks to change how much it may do without asking: making it more careful "
                    "happens at once, giving it more freedom puts a button in front of them). These start trading, so you cannot do them, only the user "
                    "can, by pressing a button in a dialog the app opens when you call them: approve (a goal "
                    "set up and not started, as soon as they say yes in any words), resume, start_now (a "
                    "scheduled goal, now instead of at its time), go_live (only when they explicitly asked "
                    "for real trading). After those, nothing has started until they press it.",
     "input_schema": {"type": "object", "properties": {
         "goal": {"type": "string"},
         "action": {"type": "string", "enum": ["look_now", "pause", "resume", "stop", "answer",
                                               "change_limits", "change_approval", "change_updates",
                                               "approve", "start_now", "go_live", "go_paper"]},
         "note": {"type": "string"}, "answer": {"type": "string"},
         "flatten": {"type": "boolean"}, "limits": {"type": "object"},
         "approval_mode": {"type": "string"}, "updates": {"type": "string"},
         "mode": {"type": "string", "enum": ["paper", "live"],
                  "description": "For approve. Leave it out: the dialog then offers real orders on a "
                                 "demo account, and paper first on a real-money one. paper only if the "
                                 "user asked for paper, live only if they explicitly asked for "
                                 "real-money trading."}},
         "required": ["action"]}},
    {"name": "autopilot_start",
     "description": "Set up an Autopilot goal from the conversation, for 'trade for me today', 'grow this "
                    "account 5% this week', 'run my account while I sleep', and to schedule one for later: "
                    "'trade for me tomorrow from the London open', 'run Monday to Friday next week'. Ask the "
                    "user only for what they have not said: which account (if more than one), what success "
                    "is, the most they will lose, and the period. It returns the plan, and the app opens an "
                    "Accept and activate dialog for the user; nothing trades until they press it. Call this "
                    "once per goal: when one is already set up, the user's yes is autopilot_control approve, "
                    "not this. A goal with `starts` waits for that time once they have accepted it.",
     "input_schema": {"type": "object", "properties": {
         "account": {"type": "string"},
         "objective": {"type": "string", "description": "In the user's words, including any instrument they named, which "
                                                      "limits the goal to it: 'make 20%', '$500', 'make 2% trading bitcoin', "
                                                      "'just trade my edge'."},
         "target": {"type": "string", "description": "The profit target, an amount or a percentage of the account: "
                                                     "'2%', '$200'. Every goal must have one. If the user asked you to "
                                                     "choose ('a reasonable goal'), choose a sensible one yourself, "
                                                     "about twice max_loss, and say what you chose."},
         "max_loss": {"type": "string", "description": "Amount or percentage, as the user said it."},
         "horizon": {"type": "string", "description": "'today', '3 days', 'this week', 'until I stop it'. "
                                                      "Counted from the start, so 'today' on a goal "
                                                      "starting tomorrow is tomorrow's session."},
         "starts": {"type": "string", "description": "Only when it should start later, not on approval. "
                                                     "An exact time in ISO 8601 with its UTC offset, worked "
                                                     "out from what the user said and the current time "
                                                     "given in your instructions (e.g. 2026-11-09T07:00:00+00:00 "
                                                     "for the London open on Monday), or 'in 3 hours'. If they "
                                                     "named a clock time and you do not know their time zone, "
                                                     "ask. Up to 60 days ahead."},
         "constraints": {"type": "string", "description": "What is off limits, in their words: 'only gold', "
                                                          "'no crypto', 'stay out of the news'."},
         "style": {"type": "string", "description": "Trading style ONLY if the user named one: scalping, intraday, "
                                                    "swing or position. Leave it out unless they said one: the app then asks them, with their "
                                                    "usual style chosen. When they answer that with a style, pass it here."},
         "approval_mode": {"type": "string", "description": "How much freedom it has, ONLY as the user said it: "
                                                            "'full autonomy', 'approve each trade', 'ask above 1 "
                                                            "lot'. Leave it out if they have not said: the app "
                                                            "asks them. Never choose for them."},
         "updates": {"type": "string", "description": "Where it updates them and asks for approvals, ONLY as they "
                                                      "said it: 'telegram' or 'only here'. Leave it out if they "
                                                      "have not said."},
         "manage_existing": {"type": "string", "enum": ["yes", "no"],
                             "description": "Whether it also manages positions already open. Default no."},
         "title": {"type": "string"}},
         "required": ["objective", "target", "max_loss", "horizon"]}},
    {"name": "continuum",
     "description": "The Continuum Transfunctioner, the CEO of Autopilot. One per account, each with its own "
                    "mandate; the user may run it on several accounts at once. Switched on, it keeps that account "
                    "working: it sets the objective (its own, or the user's), creates Autopilot goals on the "
                    "mandate, watches them, ends them and starts the next, and is asked questions about running "
                    "the account so it never sits idle. action: status (the default: on or off, its mandate, "
                    "objective, results since switched on, its goals, its latest decisions and its answers to the "
                    "questions; without account, every account's), check_now (make it decide now), switch_off "
                    "(stop_goals=true also stops the goals it set, close_positions=true closes their positions). "
                    "account: which account's Continuum; needed for check_now and switch_off when more than one "
                    "is on. Switching it on, adding an account, resuming it after a suspension and changing its "
                    "mandate or when it works (all the time, set times each week, or one stretch) are the user's "
                    "own, on the Continuum page (/continuum): you cannot do them.",
     "input_schema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["status", "check_now", "switch_off"]},
         "account": {"type": "string", "description": "The account number its Continuum runs."},
         "stop_goals": {"type": "boolean"}, "close_positions": {"type": "boolean"}}}},
]
NAMES = {t["name"] for t in TOOLS}

TO_START = ("Set up and not started. Only the user can start it, by pressing Accept and activate in the "
            "dialog the app opens. When they say yes in any words ('go', 'approve', 'start', 'run it'), "
            "call autopilot_control action=approve, which opens that dialog again, and tell them to press "
            "it. Never say it is running until a later message shows it is. Do not set it up again.")
ASK_NOTE = ("Nothing has started. A button is being put in front of the user, a dialog in the app or a "
            "message on Telegram, and only their press starts it. Tell them to press it, in a sentence, "
            "and stop.")


def _metered() -> bool:
    """Credits exist only on a metered edition; Community runs on the owner's key."""
    try:
        import edition
        return edition.metered()
    except Exception:
        return True


class _Err(Exception):
    pass


def _user(user_id):
    with db.connect() as conn:
        u = conn.execute("SELECT id, email FROM users WHERE id = %s", (user_id,)).fetchone()
    return {"id": u["id"], "email": u["email"]} if u else {"id": user_id, "email": ""}


def _call(fn, *a, **kw):
    """The page's own handler, with its refusals turned into an answer the model can read."""
    from fastapi import HTTPException
    try:
        return fn(*a, **kw)
    except HTTPException as e:
        raise _Err(str(e.detail))


def _reads(phrase: str) -> str:
    """What the trader reads, naming the optional sources installed here (Central Banks)."""
    import autopilot_brief
    return autopilot_brief.with_optional(phrase, "Fed Watch, yields")


def _now():
    return datetime.now(timezone.utc)


def _left(end):
    if not end:
        return "until stopped"
    mins = (end - _now()).total_seconds() / 60
    if mins <= 0:
        return "time is up"
    return f"{mins / 60:.1f} hours left" if mins >= 90 else f"{round(mins)} minutes left"


def _status_words(g) -> str:
    if g["status"] == "scheduled" and g.get("starts_at"):
        return f"scheduled, starts {g['starts_at'].astimezone(timezone.utc):%a %d %b %H:%M} UTC"
    return {"live": "running", "thinking": "running (thinking now)", "needs_user": "waiting on the user",
            "paused": "paused", "scheduled": "scheduled", "proposed": "set up, not started (waiting for the user to press Accept and activate)",
            "draft": "being set up", "succeeded": "finished, succeeded", "failed": "finished, failed",
            "aborted": "stopped", "expired": "finished, time ran out"}.get(g["status"], g["status"])


def _book(g) -> str:
    """Where its orders go, in words that do not call a demo account real."""
    try:
        import autopilot_plan as planner
        real = planner._is_real((g.get("intake") or {}).get("snapshot") or {}, _account(g))
    except Exception:
        real = None
    if g.get("status") == "proposed":
        # What approving will do. A goal waiting on a demo account read as "paper book" here,
        # because every goal set up from chat is stored that way until it starts.
        return "once started: real orders on the demo account" if real is False else \
               "once started: the paper book first (nothing reaches the broker)"
    if g["mode"] != "live":
        return "paper book (nothing reaches the broker)"
    return {True: "live orders on a real-money account", False: "live orders on a demo account"}.get(
        real, "live orders on the broker account")


def _account(g):
    accts = ((g.get("plan") or {}).get("hard") or {}).get("accounts") or []
    return str(accts[0]) if accts else str((g.get("intake") or {}).get("account") or "")


def _find(user_id, ref=None, running_only=False):
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM goals WHERE user_id = %s ORDER BY "
            "CASE WHEN status IN ('live','thinking','needs_user') THEN 0 "
            "WHEN status IN ('paused','proposed','draft') THEN 1 ELSE 2 END, updated_at DESC LIMIT 40",
            (user_id,)).fetchall()
    if running_only:
        rows = [r for r in rows if r["status"] in OPEN_STATES]
    ref = str(ref or "").strip().lower()
    if ref:
        hit = [r for r in rows if str(r["id"]).startswith(ref)] or \
              [r for r in rows if ref in str(r["title"] or "").lower()]
        if not hit:
            raise _Err(f"No goal matches '{ref}'. Call autopilot_goals to see them.")
        return hit[0]
    live = [r for r in rows if r["status"] in OPEN_STATES]
    if len(live) == 1:
        return live[0]
    if not live:
        raise _Err("There is no goal running. Call autopilot_goals to see past ones.")
    raise _Err("More than one goal is running: " + "; ".join(
        f"{r['title']} ({str(r['id'])[:8]})" for r in live) + ". Say which.")


def _same_terms(a, b) -> bool:
    """Two plans that are one contract: the same hard limits and the same period. The
    approval hash does not cover the period, so "today" and "this week" with the same
    limits hash alike. A period counted from now differs by the seconds between asking
    twice, which is not a different goal."""
    import autopilot_plan as planner
    a, b = a or {}, b or {}
    if planner.plan_hash(a) != planner.plan_hash(b):
        return False
    if a.get("updates") != b.get("updates"):
        return False
    if (a.get("soft") or {}).get("style") != (b.get("soft") or {}).get("style"):
        return False
    for key in ("horizon_end", "starts_at"):
        x, y = a.get(key), b.get(key)
        if not x and not y:
            continue
        if not x or not y:
            return False
        try:
            if abs((datetime.fromisoformat(str(x)) - datetime.fromisoformat(str(y))).total_seconds()) > 1800:
                return False
        except (TypeError, ValueError):
            if str(x) != str(y):
                return False
    return True


def _proposed(user_id, ref=None):
    """The goal a yes refers to: one that is set up and not started. A title the model
    paraphrased, or none at all, must not get in the way when only one could be meant."""
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM goals WHERE user_id = %s AND status = 'proposed' "
                            "ORDER BY updated_at DESC", (user_id,)).fetchall()
    ref = str(ref or "").strip().lower()
    if ref:
        hit = [r for r in rows if str(r["id"]).startswith(ref)] or \
              [r for r in rows if ref in str(r["title"] or "").lower()]
        if hit:
            return hit[0]
    if not rows:
        g = _find(user_id, ref or None)     # says what state it is in, or that there is none
        raise _Err(f'"{g["title"]}" is {_status_words(g)}, so there is nothing to approve.')
    # Copies of one contract on one account are one goal.
    if all(_account(r) == _account(rows[0]) and _same_terms(r.get("plan"), rows[0].get("plan")) for r in rows):
        return rows[0]
    raise _Err("More than one goal is set up and not started: " + "; ".join(
        f'"{r["title"]}" ({str(r["id"])[:8]}, account {_account(r)})' for r in rows) + ". Ask which.")


def _ask(g, kind, mode=None, value=None, **extra) -> dict:
    """Ask the user to start something. This is all the assistant can do about it: the app
    opens the dialog from `activation`, and the press is what acts."""
    return {"ok": True, "started": False,
            "activation": {"goal_id": str(g["id"]), "kind": kind, "mode": mode, "title": g["title"],
                           **({"value": value} if value else {})},
            "page": f"/goals/{g['id']}", "note": ASK_NOTE, **extra}


def _change_approval(g, user, value) -> dict:
    """How much it may do without asking. More careful applies now. More freedom means trades
    going out without the user seeing them first, so that is their press, like starting: a
    goal not yet started is covered by the press that starts it."""
    import autopilot_api as api
    import autopilot_plan as planner
    mode, lots = planner.parse_approval(value)
    hard = (g.get("plan") or {}).get("hard") or {}
    cur, cur_lots = hard.get("approval_mode") or "auto", float(hard.get("approval_threshold_lots") or 0)
    rank = {"confirm_all": 0, "auto_below_size": 1, "auto": 2}
    looser = rank[mode] > rank.get(cur, 2) or (mode == cur == "auto_below_size" and float(lots or 0) > cur_lots)
    plain = "auto" if mode == "auto" else "confirm_all" if mode == "confirm_all" else f"above {lots or cur_lots or 0.2}"
    if looser and g["status"] != "proposed":
        return _ask(g, "clearance", value=plain)
    r = _call(api.set_limits, str(g["id"]), body={"approval_mode": plain}, user=user)
    return {"ok": True, "changed": r.get("changed"), "plan_in_words": r.get("prose"),
            "note": "Done, from its next trade."}


def _drop_unstarted(user_id, goal_ids):
    """Goals set up and never started: nothing traded, nothing watched, no record to lose.
    By id, and only while they are still unstarted."""
    if not goal_ids:
        return
    with db.connect() as conn:
        conn.execute("DELETE FROM goals WHERE id = ANY(%s) AND user_id = %s AND status = 'proposed' "
                     "AND approved_hash IS NULL", (list(goal_ids), user_id))
        conn.commit()


def _positions(g):
    """Its open positions and P/L, from the book it actually trades."""
    import autopilot
    import autopilot_guard as guard
    pl = guard.settle(g, g["user_id"])
    if not pl.get("ok"):
        return {"could_not_read": pl.get("error")}, pl
    rows = [{k: v for k, v in d.items() if k in ("id", "symbol", "side", "volume", "profit", "entry",
                                                  "price", "sl", "tp", "r", "age_hours", "no_stop")}
            for d in autopilot._manage(g, pl)]
    return rows, pl


def _summary(g, live_read=True) -> dict:
    import autopilot
    view = g.get("view") or {}
    hard = (g.get("plan") or {}).get("hard") or {}
    out = {"id": str(g["id"]), "title": g["title"], "status": _status_words(g),
           "trades": _book(g), "account": _account(g),
           # In UTC: the database answers in its own zone, and these said "UTC" two hours out.
           "starts": g["starts_at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
           if g["status"] == "scheduled" and g.get("starts_at") else None,
           "ends": g["horizon_end"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
           if g.get("horizon_end") else None,
           "time": _left(g.get("horizon_end")),
           "limits": {"loss": hard.get("max_loss_money"), "target": autopilot._target(g),
                      "currency": hard.get("currency")},
           # No credits on Community (own AI key): nothing to report, so nothing said.
           **({"credits_used": g["credits_spent"]} if _metered() else {}),
           "page": f"/goals/{g['id']}"}
    if g.get("origin") == "continuum":
        out["set_by"] = ("the Continuum Transfunctioner. It ends this goal and starts the next by itself while it "
                         "is on; stopping this one does not stop it setting another (see the continuum tool).")
    if g["status"] in OPEN_STATES:
        out.update(doing=view.get("doing"), waiting_for=view.get("waiting_for") or None)
        with db.connect() as conn:
            q = conn.execute("SELECT question, options, deadline, default_ans FROM goal_questions "
                             "WHERE goal_id = %s AND answered_at IS NULL ORDER BY created_at DESC LIMIT 1",
                             (g["id"],)).fetchone()
        if q:
            out["waiting_on_user"] = {"question": q["question"], "options": q["options"],
                                      "if_no_answer_by": q["deadline"].astimezone(timezone.utc).strftime("%H:%M UTC"),
                                      "it_will": q["default_ans"]}
        if (g.get("intake") or {}).get("proposed"):
            out["wants_a_limit_change"] = (g["intake"]["proposed"] or {}).get("diff")
    if g["status"] == "proposed" and g.get("plan"):
        import autopilot_plan as planner
        out["plan_in_words"] = planner.describe(g["plan"])
        out["to_start"] = TO_START
    # A scheduled goal has nothing at the broker yet, so no broker read for it.
    if live_read and g["status"] in OPEN_STATES and g["status"] != "scheduled" and g.get("plan"):
        rows, pl = _positions(g)
        out["open_positions"] = rows
        if pl.get("ok"):
            out["profit"] = {"total": pl.get("total"), "realised": pl.get("realised"),
                             "floating": pl.get("floating")}
    elif g["status"] not in OPEN_STATES:
        out["outcome"] = g.get("outcome_note")
    return out


# ── the tools ─────────────────────────────────────────────────────────────────
def execute(name, args, user_id) -> dict:
    try:
        if name == "autopilot_goals":
            return _goals(user_id, bool(args.get("include_finished")))
        if name == "autopilot_goal":
            return _goal(user_id, args.get("goal"))
        if name == "autopilot_control":
            return _control(user_id, args)
        if name == "autopilot_start":
            return _start(user_id, args)
        if name == "continuum":
            return _continuum(user_id, args)
    except _Err as e:
        return {"error": str(e)}
    return {"error": f"unknown tool {name}"}


CT_SHOWN = ("switch", "objective", "decision", "goal", "stop", "result", "limit", "suspend", "stuck", "error",
            "hours")


def _continuum(user_id, args) -> dict:
    """The Continuum as the assistant reads it: the page's own view, without costs or model names. One per
    account. Switching it off only ever reduces risk, so the assistant may; switching on is the user's press."""
    import continuum as ct
    act = args.get("action") or "status"
    every = ct.desks(user_id)
    named = str(args.get("account") or "").strip()
    if named:
        rows = [r for r in every if str(r["settings"]["account"]) == named]
        if not rows:
            have = [str(r["settings"]["account"]) for r in every if r["settings"]["account"]]
            raise _Err(f"There is no Continuum on account {named}."
                       + (f" It is set up on {', '.join(have)}." if have else "")
                       + " The user adds an account on the Continuum page (/continuum).")
    elif act == "status":
        rows = every
    else:
        on = [r for r in every if r["enabled"]]
        if len(on) > 1:
            raise _Err("The Continuum is on for accounts " + ", ".join(str(r["settings"]["account"]) for r in on)
                       + ". Ask the user which account, then pass it as account.")
        rows = on or every[:1]
    if len(rows) == 1:
        return _continuum_one(user_id, rows[0], act, args)
    return {"accounts": [_continuum_one(user_id, r, act, args, brief=True) for r in rows],
            "note": "One Continuum per account, each on its own mandate."}


def _continuum_one(user_id, row, act, args, brief=False) -> dict:
    import threading
    import continuum as ct
    import continuum_api as cta
    cid = row["id"]
    if act == "check_now":
        if not row["enabled"]:
            raise _Err(f"The Continuum on account {row['settings']['account']} is off. Only the user can switch it "
                       "on, on the Continuum page (/continuum).")
        threading.Thread(target=ct.cycle, args=(cid, True), daemon=True).start()
        v = cta._view(user_id, cid)
        v["note"] = "It is deciding now. What it decides shows on the Continuum page and in this tool within a minute or two."
    elif act == "switch_off":
        if not row["enabled"]:
            raise _Err(f"The Continuum on account {row['settings']['account']} is already off.")
        v = cta.switch_off(body={"stop_goals": bool(args.get("stop_goals")),
                                 "close_positions": bool(args.get("close_positions"))}, desk=cid, user=_user(user_id))
        v["note"] = ("Switched off. " + ("The goals it set are stopped." if args.get("stop_goals")
                                         else "The goals it set carry on under their own limits until they end."))
    else:
        v = cta._view(user_id, cid)
    s, p = v["settings"], v["progress"]
    when = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M UTC") if t else None  # noqa: E731
    out = {"on": v["enabled"], "status": v["status"]["words"], "page": "/continuum",
           "mandate": {"account": s.get("account"), "objectives_from": "the user" if s.get("objective_mode") == "user" else "itself",
                       "user_objectives": s.get("objectives") or None,
                       "each_goal": {"target": f"{s.get('target_pct'):g}%", "max_loss": f"{s.get('max_loss_pct'):g}%",
                                     "style": s.get("style"), "runs_for": s.get("period"), "trades": s.get("instruments"),
                                     "on": "the account" if s.get("goal_mode") == "live" else "paper",
                                     "approval": s.get("approval_mode")},
                       "goals_at_once": s.get("max_goals"),
                       "goals_start": "by themselves" if s.get("start_goals") == "auto" else "when the user accepts each",
                       "daily_loss_limit": f"{s.get('daily_loss_pct'):g}%", "stops_everything_at": f"{s.get('drawdown_pct'):g}% below its peak",
                       "works": (v.get("working_time") or {}).get("words") or "all the time"},
           "objective": p.get("objective"), "since_switched_on": p.get("since_on"), "equity": p.get("equity"),
           "peak": p.get("peak"), "next_check": when(p.get("next_decision_at")), "suspended": p.get("suspended"),
           "its_goals": [{"title": g["title"], "status": g["status"], "profit": g.get("realised"),
                          "page": f"/goals/{g['id']}"} for g in (v.get("goals") or [])[:3 if brief else 6]],
           "latest": [{"kind": l["kind"], "said": l["note"], "at": l["at"].astimezone(timezone.utc).strftime("%a %H:%M UTC")}
                      for l in v["log"] if l["kind"] in CT_SHOWN][:4 if brief else 10],
           "its_answers": [{"asked": (l.get("detail") or {}).get("q"), "answered": l["note"]}
                           for l in v["log"] if l["kind"] == "answer"][:2 if brief else 4]}
    if v.get("note"):
        out["note"] = v["note"]
    if not v["enabled"]:
        out["to_switch_on"] = ("Only the user can, on the Continuum page (/continuum): they check its mandate there "
                               "and press Switch on. Tell them so; never say it is on until this tool shows it is.")
    return out


def _goals(user_id, include_finished=False) -> dict:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM goals WHERE user_id = %s AND (status = ANY(%s) OR %s) "
            "ORDER BY created_at DESC LIMIT 12", (user_id, list(OPEN_STATES), include_finished)).fetchall()
    if not rows:
        return {"goals": [], "note": "No Autopilot goals" + ("" if include_finished else " running")
                                     + ". One can be set up with autopilot_start, or on the Autopilot page."}
    return {"goals": [_summary(g) for g in rows]}


def _goal(user_id, ref) -> dict:
    import autopilot
    import autopilot_plan as planner
    g = _find(user_id, ref)
    view = g.get("view") or {}
    plan = g.get("plan") or {}
    out = _summary(g)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT created_at, kind, note FROM goal_journal WHERE goal_id = %s "
            "AND kind NOT IN ('noop', 'glance') ORDER BY created_at DESC LIMIT 15", (g["id"],)).fetchall()
        n = conn.execute("SELECT count(*) FILTER (WHERE tier = 2) AS sittings, "
                         "count(*) FILTER (WHERE kind = 'glance') AS glances "
                         "FROM goal_journal WHERE goal_id = %s", (g["id"],)).fetchone()
    out.update({
        "plan_in_words": planner.describe(plan) if plan else None,
        "objective": plan.get("objective"), "approach": plan.get("soft"), "steps": plan.get("steps"),
        "its_reads": autopilot._my_reads(g),
        "overall_view": view.get("bias"), "passed_on": view.get("passed") or None,
        "last_quick_look": (view.get("last_glance") or {}).get("why"),
        "data_it_could_read": view.get("sources"),
        "times_at_the_desk": n["sittings"], "quick_looks": n["glances"],
        "trade_record": autopilot._trade_stats(g["id"]),
        "lessons": autopilot._lessons(g["id"], user_id),
        "journal_newest_first": [f"{r['created_at'].astimezone(timezone.utc):%H:%M} UTC {r['kind']}: {r['note']}" for r in rows],
    })
    with db.connect() as conn:
        refused = conn.execute(
            "SELECT created_at, note, detail->>'code' AS code FROM goal_journal WHERE goal_id = %s "
            "AND kind = 'guard' AND created_at > now() - interval '6 hours' "
            "ORDER BY created_at DESC LIMIT 6", (g["id"],)).fetchall()
    if refused:
        out["recent_refusals"] = [
            {"at": f"{r['created_at'].astimezone(timezone.utc):%H:%M} UTC", "what": r["note"],
             "kind": "a fault in the data or connection, not a market reason" if r["code"] in FAULTS
             else "the goal's own rules or the user's limits"} for r in refused]
    out["how_to_answer"] = (
        "Answer from this record. If a trade was refused, explain why in those words; do not offer "
        "to place it, or a manual version of it, yourself: the goal is trading this account and "
        "will retry on its own. If the user wants it to look again now, use autopilot_control "
        "look_now.")
    return out


def _control(user_id, args) -> dict:
    import autopilot_api as api
    user = _user(user_id)
    action = str(args.get("action") or "")
    if action == "approve":
        return _approve(user_id, args)
    g = _find(user_id, args.get("goal"), running_only=action != "resume")
    gid = str(g["id"])
    if action == "look_now":
        _call(api.nudge, gid, body={"note": args.get("note") or "the user asked from chat"}, user=user)
        return {"ok": True, "note": "It will sit down within a few seconds. Its journal will say what it did."}
    if action == "pause":
        _call(api.pause, gid, user=user)
        return {"ok": True, "note": "Paused. Open positions keep their stops but nothing manages them."}
    if action == "resume":
        return _ask(g, "resume")
    if action == "stop":
        r = _call(api.stop, gid, body={"flatten": bool(args.get("flatten"))}, user=user)
        return {"ok": True, "closed": r.get("closed"), "still_open": r.get("still_open"),
                "profit": (r.get("pl") or {}).get("total")}
    if action == "answer":
        if not args.get("answer"):
            raise _Err("Give the answer.")
        _call(api.answer, gid, body={"answer": args["answer"]}, user=user)
        return {"ok": True, "note": "Answered. It has been woken to act on it."}
    if action == "change_limits":
        if not isinstance(args.get("limits"), dict) or not args["limits"]:
            raise _Err("Give the limits to change.")
        limits = dict(args["limits"])
        # Never through here: more freedom has to be the user's press.
        wanted = limits.pop("approval_mode", None) or limits.pop("approval", None)
        if not limits:
            return _change_approval(g, user, wanted) if wanted else {"ok": True}
        # More room on a goal already going is the same kind of decision as starting it: they
        # press it. Less room, or a different style, is just done.
        if g["status"] != "proposed":
            import autopilot_plan as planner
            new, errors = planner.apply_limits(g.get("plan") or {}, limits, api._equity_of(g))
            if errors:
                raise _Err(" ".join(errors))
            more = planner.loosens(g.get("plan") or {}, new)
            if more:
                changes = {**limits, **({"approval_mode": wanted} if wanted else {})}
                diff = planner.diff_terms(g.get("plan") or {}, planner.apply_limits(g.get("plan") or {}, changes, api._equity_of(g))[0])
                api.ask_for_terms(g, changes, diff)
                return _ask(g, "terms", changes=diff, gives_it_room_to=more)
        r = _call(api.set_limits, gid, body=limits, user=user)
        if wanted:
            return {**_change_approval(_find(user_id, gid), user, wanted), "also_changed": r.get("changed")}
        out = {"ok": True, "changed": r.get("changed"), "plan_in_words": r.get("prose")}
        if not r.get("changed"):
            out["note"] = "Nothing changed: it could already do that. Tell them so."
        elif r.get("revisiting"):
            out["note"] = "Done, and it is revisiting its plan under the new terms now. It has not finished yet, so do not describe its new plan."
        # A new version needs its own press, and the dialog shows this one.
        return {**_ask(g, "activate"), **out} if g["status"] == "proposed" else out
    if action == "change_approval":
        if not str(args.get("approval_mode") or "").strip():
            raise _Err("Say what to change it to.")
        return _change_approval(g, user, args["approval_mode"])
    if action == "change_updates":
        r = _call(api.set_limits, gid, body={"updates": args.get("updates")}, user=user)
        return {"ok": True, "changed": r.get("changed")}
    if action == "start_now":
        return _ask(g, "start_now")
    if action == "go_live":
        return _ask(g, "go_live", "live")
    if action == "go_paper":
        _call(api.set_mode, gid, body={"mode": "shadow"}, user=user)
        return {"ok": True, "trades": _book({**g, "mode": "shadow"})}
    raise _Err(f"Unknown action {action}.")


def _approve(user_id, args) -> dict:
    """The user said yes: put the dialog in front of them. It does not start anything."""
    import autopilot_plan as planner
    g = _proposed(user_id, args.get("goal"))
    plan = g.get("plan") or {}
    want = args.get("mode")
    mode = "live" if want == "live" else "shadow" if want == "paper" else None
    refuse = planner.refusals(user_id, plan, (g.get("intake") or {}).get("snapshot") or {},
                              mode or "shadow")
    if refuse:
        raise _Err(" ".join(refuse))
    # Copies of this contract on this account, from before setting up twice was safe.
    with db.connect() as conn:
        twins = [x["id"] for x in conn.execute(
            "SELECT id, plan, intake FROM goals WHERE user_id = %s AND status = 'proposed' "
            "AND id <> %s", (user_id, g["id"])).fetchall()
            if _account(x) == _account(g) and _same_terms(x.get("plan"), plan)]
    _drop_unstarted(user_id, twins)
    return _ask(g, "activate", {"live": "live", "paper": "shadow"}.get(want),
                plan_in_words=planner.describe(plan))


def _plan_reply(g_id, result, heard=None, **extra) -> dict:
    """A finished plan, as the model is given it."""
    plan = result["plan"]
    hard = plan.get("hard") or {}
    real = not result.get("is_demo")
    return {
        "goal_id": g_id, "page": f"/goals/{g_id}",
        "plan_in_words": result["prose"],
        "understood": heard or [],
        "limits": {k: hard.get(k) for k in ("max_loss_money", "target_money", "daily_loss_stop_money",
                                           "max_risk_per_trade_pct", "max_concurrent_positions",
                                           "currency", "instruments_allow", "instruments_deny",
                                           "allow_classes", "deny_classes")},
        "starts": plan.get("starts_at") or "as soon as the user approves it",
        "ends": plan.get("horizon_end"),
        **({"expected_credits_per_day": (result.get("cost") or {}).get("per_day")} if _metered()
           else {"cost": "runs on the user's own AI key, no credits"}),
        "is_demo_account": result.get("is_demo"),
        "reality_check": result.get("reality"),
        "cannot_start_because": result.get("refusals") or None,
        "next": ("Show the user the plan in words and the limits, exactly"
                 + (", and when it starts" if plan.get("starts_at") else "")
                 + (". This is a real-money account, so it runs on the paper book first, nothing reaches "
                    "the broker. " if real else ". On this demo account it places real orders on the demo. ")
                 + "The app is opening an Accept and activate dialog: tell them to press it. "
                 + TO_START
                 + (" Once accepted, it waits and starts by itself at that time." if plan.get("starts_at") else ""))
                if result.get("can_start") else "It cannot start. Tell the user why.",
        **({"activation": {"goal_id": g_id, "kind": "activate", "mode": None,
                           "title": plan.get("objective")}} if result.get("can_start") else {}),
        **extra,
    }


def _same_contract(user_id, answers, account):
    """Unstarted goals on this account: the one this exact request would produce, if any,
    and the rest. A second set-up used to be a second goal: "go!" made a copy, and the
    user was then asked which of two identical goals they meant."""
    import autopilot_plan as planner
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM goals WHERE user_id = %s AND status = 'proposed' "
                            "AND approved_hash IS NULL ORDER BY updated_at DESC", (user_id,)).fetchall()
    rows = [r for r in rows if _account(r) == account]
    same, others = None, []
    asked = {k: v for k, v in answers.items() if v not in (None, "")}
    for r in rows:
        snap = (r.get("intake") or {}).get("snapshot") or {}
        try:
            cand = planner.build(user_id, asked, snap, account)
        except Exception:
            cand = None
        if same is None and cand and _same_terms(cand, r.get("plan")):
            same = r
        else:
            others.append(r)
    return same, others


def _has_telegram(user_id) -> bool:
    try:
        import connections
        return any(c["kind"] == "telegram" and c["enabled"] for c in connections.listing(user_id))
    except Exception:
        return False


def _ask_first(user_id, args):
    """How much freedom it gets, and where it reports, are the user's to say, and nothing is
    set up until they have. One question with every combination as a button, so answering
    both takes one press. The model does not get to guess: leaving these out lands here."""
    import autopilot_plan as planner
    # A target first. Worked out on a pretend account because this only asks whether one was
    # named: "trade bitcoin today" names none, and came out as a goal with nothing to reach.
    if not str(args.get("target") or "").strip() \
            and not planner.parse_objective(args.get("objective"), 1000.0).get("target_money"):
        return {"needs_answer": True, "created": False,
                "next": "Nothing has been set up yet. Every goal must have a profit target. If the user asked "
                        "you to choose (a reasonable goal), choose one, about twice the most it can lose, and "
                        "call autopilot_start again with it in `target`, saying what you chose. Otherwise ask "
                        "them for it, as an amount or a percentage."}
    need_approval = not str(args.get("approval_mode") or "").strip() and not planner.default_approval(user_id)
    need_updates = _has_telegram(user_id) and not str(args.get("updates") or "").strip()
    # The style is always the user's to confirm, with their usual one already chosen.
    need_style = not planner.parse_style(args.get("style"))
    if not need_approval and not need_updates and not need_style:
        return None
    usual = planner.default_style(user_id)
    # Telegram gets one question at a time as buttons; the app draws all of them at once.
    if need_approval and need_updates:
        options = ["Full autonomy, on Telegram", "Approve each trade, on Telegram",
                   "Full autonomy, only here", "Approve each trade, only here"]
    elif need_approval:
        options = ["Full autonomy", "Approve each trade"]
    elif need_updates:
        options = ["On Telegram", "Only here"]
    else:
        options = [planner.STYLE_WORDS[k] for k in sorted(planner.STYLE_WORDS, key=lambda k: k != usual)]
    keep = ("account", "objective", "target", "max_loss", "horizon", "starts", "constraints",
            "manage_existing", "title", "approval_mode", "updates", "style")
    # The app draws this itself. Asking the model to end its message with one exact line of
    # buttons worked until the day it worded it differently and the user got plain text.
    return {"needs_answer": True, "created": False,
            "prompt": {"kind": "goal_setup", "ask_approval": need_approval, "ask_updates": need_updates,
                       "ask_style": need_style, "default_style": usual,
                       "options": options, "args": {k: args[k] for k in keep if args.get(k) not in (None, "")}},
            "next": "Nothing is set up yet. The app is showing the user a prompt with the question and its "
                    "buttons. Do NOT write the question or the choices yourself. In one short sentence, say "
                    "what you have prepared (the target, the most it can lose and the period) and that they "
                    "should answer the prompt. Then stop."}


def _start(user_id, args) -> dict:
    import autopilot_api as api
    import autopilot_plan as planner
    user = _user(user_id)
    accounts = [str(a.get("account")) for a in api._user_accounts(user_id)]
    account = str(args.get("account") or "").strip()
    if not account:
        if len(accounts) != 1:
            raise _Err("Ask which account it should trade: " + ", ".join(accounts) + ".")
        account = accounts[0]
    first = _ask_first(user_id, args)
    if first:
        # No asking about a goal that could not be made anyway. An unstarted one on this
        # account does not count: this one replaces it, which frees its place.
        with db.connect() as conn:
            waiting = conn.execute("SELECT plan, intake FROM goals WHERE user_id = %s AND status = 'proposed'",
                                   (user_id,)).fetchall()
        if not any(_account(w) == account for w in waiting):
            _call(api._require_room, user_id)
        return first
    answers = {"objective": args.get("objective"), "max_loss_money": args.get("max_loss"),
               "horizon": args.get("horizon"), "constraints": args.get("constraints") or "nothing",
               "target": args.get("target"), "style": args.get("style"),
               "approval_mode": args.get("approval_mode") or planner.default_approval(user_id),
               "updates": args.get("updates") or "app",
               "manage_existing": args.get("manage_existing") or "no"}
    if str(args.get("starts") or "").strip():
        answers["starts_at"] = args["starts"]
    same, others = _same_contract(user_id, answers, account)
    if same:
        # Already set up. Not a second goal, whatever it was called this time.
        plan = same["plan"]
        snap = (same.get("intake") or {}).get("snapshot") or {}
        _drop_unstarted(user_id, [o["id"] for o in others])
        refuse = planner.refusals(user_id, plan, snap, same["mode"])
        return _plan_reply(str(same["id"]), {
            "plan": plan, "prose": planner.describe(plan), "cost": planner.estimate_credits(plan),
            "reality": planner.reality(plan, snap), "refusals": refuse, "can_start": not refuse,
            "is_demo": not planner._is_real(snap, account)},
            already_set_up=("This goal is already set up, and nothing new was created. The app is "
                            "opening its Accept and activate dialog again."))
    # A different goal for the same account replaces an unstarted one, or changing their
    # mind leaves two waiting, and on a one-goal plan the new one could not even be made.
    replaced = [o["title"] for o in others]
    _drop_unstarted(user_id, [o["id"] for o in others])
    created = _call(api.create, body={"account": account, "title": args.get("title") or "",
                                      "mode": "shadow"}, user=user)
    gid = created["goal"]["id"]
    heard, q, result = [], created["question"], None
    if str(args.get("target") or "").strip():
        try:
            r0 = _call(api.intake, gid, body={"key": "target", "value": args["target"]}, user=user)
        except _Err:
            with db.connect() as conn:
                conn.execute("DELETE FROM goals WHERE id = %s AND user_id = %s AND status = 'draft'", (gid, user_id))
                conn.commit()
            raise
        if r0.get("understood"):
            heard.append(r0["understood"])
        q = r0.get("question") or q
    # A style they named. Not a question the intake asks, because goals scalp unless told.
    if str(args.get("style") or "").strip():
        style = planner.parse_style(args["style"])
        if not style:
            with db.connect() as conn:
                conn.execute("DELETE FROM goals WHERE id = %s AND user_id = %s AND status = 'draft'", (gid, user_id))
                conn.commit()
            raise _Err(f"There is no style called {args['style']!r}. It is scalping, intraday, swing or position.")
        _call(api.intake, gid, body={"key": "style", "value": style}, user=user)
    # Said for this goal, and their always-setting would otherwise skip the question: what
    # they said about this one wins.
    if str(args.get("approval_mode") or "").strip() and planner.default_approval(user_id):
        r0 = _call(api.intake, gid, body={"key": "approval_mode", "value": args["approval_mode"]}, user=user)
        if r0.get("understood"):
            heard.append(r0["understood"])
        q = r0.get("question") or q
    try:
        # The start first, so the period is counted from it.
        if str(args.get("starts") or "").strip():
            r0 = _call(api.intake, gid, body={"key": "starts_at", "value": args["starts"]}, user=user)
            if r0.get("understood"):
                heard.append(r0["understood"])
            q = r0.get("question") or q
        for _ in range(10):
            value = answers.get(q["key"])
            if value in (None, ""):
                raise _Err(f"Ask the user: {q['ask']}")
            result = _call(api.intake, gid, body={"key": q["key"], "value": value}, user=user)
            if result.get("understood"):
                heard.append(result["understood"])
            if result.get("plan"):
                break
            q = result["question"]
    except _Err:
        # A half set-up goal left behind would count against their plan's allowance.
        with db.connect() as conn:
            conn.execute("DELETE FROM goals WHERE id = %s AND user_id = %s AND status IN ('draft','proposed')",
                         (gid, user_id))
            conn.commit()
        raise
    extra = {"replaced_unstarted": replaced,
             "say_too": "Say this replaced the earlier goal, which had not started."} if replaced else {}
    return _plan_reply(gid, result, heard, **extra)


# ── the system prompt ─────────────────────────────────────────────────────────
def _continuum_line(user_id) -> str:
    """One line per account whose Continuum is on, from the database only: nothing when none is."""
    try:
        import continuum as ct
        import continuum_api as cta
        import continuum_schedule as sched
        with db.connect() as conn:
            rows = conn.execute("SELECT * FROM continuum WHERE user_id = %s AND enabled ORDER BY created_at",
                                (user_id,)).fetchall()
        out = ""
        for r in rows:
            row = ct._row(r)
            st, s = cta._status(row)["words"], row["settings"]
            obj = row["state"].get("objective")
            out += (f"\nThe Continuum Transfunctioner is ON for account {s.get('account')} ({st}): goals of "
                    f"{s.get('target_pct'):g}% target and {s.get('max_loss_pct'):g}% most loss, {s.get('style')}, "
                    f"{s.get('period')} each, up to {s.get('max_goals')} at once"
                    + (f"; it works {sched.describe(s)}" if s.get("schedule_mode", "always") != "always" else "")
                    + (f"; its objective: {str(obj)[:160]}" if obj else "") + ".")
        return out
    except Exception:
        return ""


def prompt_block(user_id) -> str:
    """What the assistant should know about Autopilot on every turn. Database only, so it
    costs no broker call, and short, because it is sent with every message."""
    if not user_id:
        return ""
    import autopilot
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT id, title, status, mode, plan, intake, horizon_end, starts_at, view, origin FROM goals "
                "WHERE user_id = %s AND status = ANY(%s) ORDER BY created_at DESC LIMIT 5",
                (user_id, list(OPEN_STATES))).fetchall()
            mine = {}
            if rows:
                for p in conn.execute(
                        "SELECT goal_id, position_id, intent FROM goal_positions WHERE goal_id = ANY(%s) "
                        "AND closed_at IS NULL AND position_id NOT LIKE 'pending:%%'",
                        ([r["id"] for r in rows],)).fetchall():
                    it = p["intent"] or {}
                    mine.setdefault(p["goal_id"], []).append(
                        f"{p['position_id']} {it.get('symbol')} {it.get('side')} {it.get('volume')}")
                waiting = {r["goal_id"]: r["question"] for r in conn.execute(
                    "SELECT goal_id, question FROM goal_questions WHERE goal_id = ANY(%s) "
                    "AND answered_at IS NULL", ([r["id"] for r in rows],)).fetchall()}
    except Exception:
        return ""
    lines = []
    for g in rows:
        view = g["view"] or {}
        bits = [f'"{g["title"]}" (goal {str(g["id"])[:8]}): {_status_words(g)}', _book(g),
                f"account {_account(g)}", _left(g["horizon_end"])]
        if g.get("origin") == "continuum":
            bits.append("set by the Continuum")
        if view.get("doing"):
            bits.append(f"doing: {autopilot._summary(view['doing'], 180)}")
        if mine.get(g["id"]):
            bits.append("its open positions: " + "; ".join(mine[g["id"]][:6]))
        if waiting.get(g["id"]):
            bits.append(f"WAITING ON THE USER: {str(waiting[g['id']])[:160]}")
        lines.append("- " + ", ".join(bits))
    goals = ("\nThe user's goals now:\n" + "\n".join(lines)) if lines else "\nThe user has no goal running."
    goals += _continuum_line(user_id)
    now = _now()
    return (
        "\n\nAUTOPILOT: this platform's autonomous trader. A goal is given an account, what success "
        "is, the most it may lose and a period, and then trades on its own, inside limits enforced "
        "in code, until it ends. "
        + _reads("It reads news, the calendar, Fed Watch, yields, sentiment and the ")
        + 
        "user's analysis agents before every trade, and writes a journal of what it did and why."
        f"\nThe time now is {now:%A %Y-%m-%d %H:%M} UTC."
        + goals +
        "\nHow to work with it:"
        "\n- About a goal (how it is doing, why it did or did not trade): call autopilot_goal and "
        "answer from its journal and reads. Never guess what it was thinking."
        "\n- A position whose comment starts with \"AP-\", or listed above, belongs to a goal. Before "
        "closing or changing one, tell the user which goal is managing it; do it if they still want "
        "it, and the goal will see the change."
        "\n- A goal on a real account counts the user's own trades on that account as part of its "
        "risk. Mention a running goal when placing trades on the same account."
        "\n- 'Trade for me', 'run my account today', 'grow this by X%' is what Autopilot is for. Set "
        "it up with autopilot_start rather than trading it yourself, asking only for what the user "
        "has not said."
        "\n- Every goal has a profit target and a most it can lose, in code. Never say a goal has no "
        "target, works without one, or that a target is not standard: each trade's stop and target are "
        "a different thing. If one is missing or they want it changed, set it with autopilot_control "
        "change_limits limits={target: '2%'} and show the new plan, without asking whether they want it."
        "\n- Setting a goal up: how much freedom it gets (full autonomy or approving each trade) and "
        "whether it reports on their Telegram bot are theirs to choose. Never choose for them; leave "
        "approval_mode and updates out of autopilot_start until they have said: the app then puts a prompt in "
        "front of them, so never write those choices out yourself. "
        "They can change either on a running goal: use change_approval or change_updates. Never say you "
        "have prepared or set up a goal unless autopilot_start was called in this turn and said so."
        "\n- ONLY THE USER STARTS TRADING. You cannot start, resume or take a goal live: they do it by "
        "pressing a button, like confirming an order: a dialog in the app, or a message on Telegram. When a "
        "goal is set up and they say yes in any words ('go', 'approve', 'start', 'run it', 'do it'), call "
        "autopilot_control action=approve, which puts the button in front of them, and tell them to press "
        "Accept and activate. Never say a goal is running until the list above shows it is. Never call "
        "autopilot_start again for a goal already set up. If they ask to set one up and run it in the "
        "same message, set it up: the dialog opens by itself. On a demo account it places real orders "
        "on the demo; a real-money account starts on paper."
        "\n- A goal can be scheduled to run later ('trade for me tomorrow from the London open', "
        "'run next week'): give autopilot_start `starts` as an exact time worked out from the time "
        "now. Once they accept it, it waits, costs nothing, and starts by itself; start_now asks them "
        "to start it early and stop cancels it."
        "\n- A goal's refusals are the user's limits or a fault, never an obstacle. Do not offer to "
        "place a trade a goal refused, or a manual version of a trade it is waiting on, on the "
        "account it is trading: say why it refused, and if it was a fault, say so plainly. To make "
        "it look again now, use autopilot_control look_now."
        "\n- THE CONTINUUM TRANSFUNCTIONER (page /continuum) is the CEO of Autopilot. Switched on by the user, it "
        "keeps an account working: it sets the objective, creates goals on the user's mandate, watches and ends them "
        "and starts the next, without stopping. It runs one per account, each on its own mandate, so a user may "
        "run several accounts at once. Read it with the continuum tool. Before stopping or changing a goal "
        "set by the Continuum, say the Continuum runs it and will set another while it is on. When the user wants "
        "the account run continuously ('keep trading for me', 'run my account non-stop'), tell them about it: only "
        "they can switch it on, on its page. You may check it now or switch it off when they ask."
        "\n- A goal waiting on the user: tell them, and answer it with autopilot_control if they "
        "reply. Pause, stop, look now and limit changes go through autopilot_control; resume asks them "
        "to press the button, like starting.")
