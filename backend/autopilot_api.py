"""HTTP for Autopilot.

The intake is deliberately a conversation held over several requests rather than
one POST with a body full of fields. `POST /api/goals` reads the account and
returns the first question; each answer comes back and either asks the next one
or, when there are no more, builds the plan and returns it in prose for
approval. That shape is what lets the agent say "you already have a 1% rule, I
will work inside it" instead of asking for a number the database already holds.
"""
import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from psycopg.types.json import Json

import db
import autopilot
import autopilot_brief as brief
import autopilot_guard as guard
import autopilot_plan as planner
import autopilot_watch as watcher
import autopilot_watchdog as watchdog
from deps import current_user

router = APIRouter(prefix="/api/goals", tags=["autopilot"])

OPEN = "('draft','proposed','scheduled','live','thinking','needs_user','paused')"
RUNNING = "('scheduled','live','thinking','needs_user')"


def _limit(user_id) -> int:
    """How many goals this account may have. If it cannot tell, none: a new goal can wait."""
    try:
        import billing
        return billing.goal_limit(user_id)
    except Exception:
        return 0


def _hold_goals(conn, user_id):
    """Take turns on one account's goals until this transaction ends.

    Counting and then writing are two steps, and starting a goal reads the broker in
    between. Without this, several requests at once each count, each find room, and each
    write, which walks straight through the limit.
    """
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"goals:{user_id}",))


def _refuse_over_limit(cap, n, verb):
    if cap <= 0:
        raise HTTPException(402, "Autopilot needs an active plan.")
    if n >= cap:
        raise HTTPException(409, f"Your plan allows {cap} goal{'s' if cap != 1 else ''} at once. "
                                 f"{verb} one first.")


def _require_room(user_id, conn=None):
    """Room for a NEW goal. Every open goal counts, a draft or a paused one included."""
    cap = _limit(user_id)
    sql = f"SELECT count(*) AS c FROM goals WHERE user_id = %s AND status IN {OPEN}"
    if conn is not None:
        n = conn.execute(sql, (user_id,)).fetchone()["c"]
    else:
        with db.connect() as c:
            n = c.execute(sql, (user_id,)).fetchone()["c"]
    _refuse_over_limit(cap, n, "Finish or stop")


def _require_running_room(user_id, goal_id, conn=None):
    """Room for THIS goal to run. Approving, resuming and starting early all put a goal to
    work without creating one, and someone who has moved to a smaller plan can hold more
    open goals than it allows, so counting at creation alone would not hold."""
    cap = _limit(user_id)
    sql = (f"SELECT count(*) AS c FROM goals WHERE user_id = %s AND id <> %s AND status IN {RUNNING}")
    if conn is not None:
        n = conn.execute(sql, (user_id, goal_id)).fetchone()["c"]
    else:
        with db.connect() as c:
            n = c.execute(sql, (user_id, goal_id)).fetchone()["c"]
    _refuse_over_limit(cap, n, "Pause or stop")
    _life_gate(user_id, goal_id, conn)


def _life_gate(user_id, goal_id, conn=None):
    """Life Tokens, where installed: a goal does not start on an account where Autopilot has died."""
    import registry
    life = registry.get("life")
    if life is None:
        return
    sql = "SELECT plan FROM goals WHERE id = %s"
    if conn is not None:
        g = conn.execute(sql, (goal_id,)).fetchone()
    else:
        with db.connect() as c:
            g = c.execute(sql, (goal_id,)).fetchone()
    accts = (((g or {}).get("plan") or {}).get("hard") or {}).get("accounts") or []
    try:
        why = life.may_start(user_id, str(accts[0]), "autopilot") if accts else None
    except Exception:
        why = None
    if why:
        raise HTTPException(409, why)


def _own(goal_id, user_id):
    with db.connect() as conn:
        g = conn.execute("SELECT * FROM goals WHERE id = %s AND user_id = %s",
                         (goal_id, user_id)).fetchone()
    if not g:
        raise HTTPException(404, "No such goal")
    return g


def _owner(user) -> bool:
    """The usage line (tokens, cost, which model) is owner-only and stripped here, not
    merely hidden in the page. The test is `capabilities()["owner"]`, which is true for
    someone running Community on their own machine, unlike `admin`."""
    try:
        import billing
        import edition
        return bool(edition.capabilities(user.get("email") or "", billing.get_state(user["id"])).get("owner"))
    except Exception:
        return False


def _strip_usage(row: dict) -> dict:
    for k in ("cost_usd", "tokens_in", "tokens_out"):
        row.pop(k, None)
    d = row.get("detail")
    if isinstance(d, dict):
        row["detail"] = {k: v for k, v in d.items() if k not in ("model", "ran_on", "usage")}
    return row


def _ser(g, extra=None) -> dict:
    out = {
        "id": str(g["id"]), "title": g["title"], "status": g["status"], "mode": g["mode"],
        "plan": g["plan"], "plan_version": g["plan_version"],
        "approved": bool(g["approved_hash"] and g["approved_hash"] == g["plan_hash"]),
        "horizon_end": _iso(g["horizon_end"]), "starts_at": _iso(g.get("starts_at")),
        "next_wake_at": _iso(g["next_wake_at"]), "wake_reason": g["wake_reason"],
        "last_tick_at": _iso(g["last_tick_at"]), "last_progress_at": _iso(g["last_progress_at"]),
        "errors": g["consecutive_errors"], "recovered": g["recovered"],
        "next_review_at": _iso(g.get("next_review_at")), "looks": g.get("looks") or 0,
        "start_equity": float(g["start_equity"]) if g.get("start_equity") is not None else None,
        "credits_spent": g["credits_spent"], "credit_budget": g["credit_budget"],
        "outcome": g["outcome"], "outcome_note": g["outcome_note"],
        "created_at": _iso(g["created_at"]),
        "origin": g.get("origin"),                # 'continuum' when the Continuum Transfunctioner set it
    }
    out.update(extra or {})
    return out


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v else None)


# ── intake ────────────────────────────────────────────────────────────────────
@router.post("")
def create(body: dict = Body(default={}), user: dict = Depends(current_user)):
    """Start a goal. Reads the account first, then asks the first question."""
    _require_room(user["id"])
    # The user chooses. This used to take whichever account happened to be active in the
    # interface, which is no way to decide where an autonomous trader puts money. And it
    # is checked against their own list: the broker layer alone would accept any number.
    account = str(body.get("account") or "").strip()
    if not account:
        raise HTTPException(422, "Choose the account this goal should trade.")
    if account not in {str(a.get("account")) for a in _user_accounts(user["id"])}:
        raise HTTPException(422, "That is not one of your connected accounts.")
    snap = planner.read_account(user["id"], account)
    with db.connect() as conn:
        _hold_goals(conn, user["id"])
        _require_room(user["id"], conn)  # again, now that nobody else can be counting
        r = conn.execute(
            "INSERT INTO goals (user_id, title, status, mode, intake) "
            "VALUES (%s, %s, 'draft', %s, %s) RETURNING *",
            (user["id"], str(body.get("title") or "Untitled goal")[:120],
             "live" if body.get("mode") == "live" else "shadow",
             Json({"account": account, "snapshot": snap, "answers": {}}))).fetchone()
        conn.commit()
    qs = planner.questions_for(snap)
    return {"goal": _ser(r), "read": _summarise(snap, account), "question": qs[0],
            "remaining": len(qs), "account": account}


def _user_accounts(user_id) -> list:
    """Every account the user can trade, at every installed broker: what the chat's account chips
    offer (archived ones, and ones the user made unavailable on the Accounts page, left out). This
    once listed only the ACTIVE broker's, so a goal or a Continuum could never be put on an account
    at another broker. Every call a goal makes is pinned to its own account (autopilot_guard), and
    trading_api.trader resolves each account to the broker that owns it."""
    import brokers
    import user_session
    out, seen = [], set()
    try:
        with user_session.as_user(user_id):
            for bid, p in brokers.providers().items():
                fn = getattr(p, "accounts_view", None)
                if not fn:
                    continue
                try:
                    view = fn(user_id) or {}
                    avail = brokers.available(user_id, bid)
                except Exception:
                    continue
                avail = None if avail is None else {str(x) for x in avail}
                for a in view.get("accounts") or []:
                    n = str(a.get("account_number") or "").strip()
                    if not n or n in seen or a.get("is_archived") or (avail is not None and n not in avail):
                        continue
                    seen.add(n)
                    out.append({"account": n, "type": a.get("account_type"), "real": a.get("is_real"),
                                "currency": a.get("currency"), "broker": bid, "logo": a.get("logo")})
    except Exception:
        out = []
    if out:
        return out
    import agent                    # the old way, the active broker's, if the brokers could not be asked
    try:
        rows = agent.execute_tool("list_accounts", {}, user_id)
    except Exception:
        return []
    rows = rows.get("accounts") if isinstance(rows, dict) else rows
    return [a for a in (rows or []) if isinstance(a, dict) and a.get("account")]


def _summarise(snap, account=None) -> dict:
    """What we found, for the agent to state rather than ask about."""
    stats = snap.get("stats") or {}
    rs = snap.get("risk_settings") or {}
    pos = snap.get("positions") or {}
    n = len((pos.get("positions") if isinstance(pos, dict) else pos) or [])
    return {
        "account": account,
        "is_demo": not planner._is_real(snap, account),
        "currency": stats.get("account_currency") or stats.get("currency"),
        "equity": stats.get("equity"), "balance": stats.get("balance"),
        "free_margin": stats.get("free_margin"),
        "open_positions": n,
        "your_rules": {"risk_per_trade_pct": rs.get("risk_pct"),
                       "reward_rr": rs.get("reward_rr"),
                       "style": rs.get("trade_style"),
                       "max_daily_dd_pct": rs.get("max_daily_dd_pct")},
        "can_trade_now": (snap.get("risk") or {}).get("can_trade_now"),
        "credits": (snap.get("plan") or {}).get("credits"),
        "could_not_read": snap.get("errors") or {},
    }


@router.post("/{goal_id}/intake")
def intake(goal_id: str, body: dict = Body(...), user: dict = Depends(current_user)):
    """Answer one intake question; get the next, or the finished plan."""
    g = _own(goal_id, user["id"])
    if g["status"] not in ("draft", "proposed"):
        raise HTTPException(409, "This goal has already been set up.")
    taken = dict((g["intake"] or {}).get("answers") or {})
    key = str(body.get("key") or "")
    snap = (g["intake"] or {}).get("snapshot") or {}
    account = (g["intake"] or {}).get("account")
    stats = snap.get("stats") or {}
    equity = planner._num(stats.get("equity")) or planner._num(stats.get("balance"))
    # Asked again rather than guessed at: this number decides what can be lost.
    if key == "max_loss_money" and not planner.parse_amount(body.get("value"), equity):
        raise HTTPException(422, "I could not read that as a limit. Try an amount like 500, "
                                 "or a percentage of the account like 5%.")
    # Every goal has a target. Asked again rather than planned without one.
    if key == "target" and not planner.stated_target({"target": body.get("value")}, equity).get("target_money"):
        raise HTTPException(422, "I could not read that as a target. Try an amount like 500, or a "
                                 "percentage of the account like 2%.")
    if key == "objective" and not planner.stated_target({**taken, "objective": body.get("value")}, equity).get("target_money"):
        raise HTTPException(422, "Every goal needs a target. Say what it is, as an amount like $500 or a "
                                 "percentage of the account like make 2%.")
    if key == "horizon" and str(body.get("value") or "").strip() and not planner.readable_period(body.get("value")):
        raise HTTPException(422, "I could not read that as a period. Try today, 3 days, this week or "
                                 "until I stop it.")
    if key == "style":
        if not planner.parse_style(body.get("value")):
            raise HTTPException(422, "Choose a style: scalping, intraday, swing or position.")
        body = {**body, "value": planner.parse_style(body.get("value"))}
    if key == "starts_at":
        try:
            planner.parse_start(body.get("value"))
        except ValueError:
            raise HTTPException(422, "I could not read that as a start time. Give an exact time with "
                                     "its UTC offset, like 2026-11-09T07:00:00+00:00, or 'in 3 hours'.")
    try:
        base = planner.parse_start(body.get("value") if key == "starts_at" else taken.get("starts_at"))
    except ValueError:
        base = None
    heard = planner.understood(key, body.get("value"), snap, base) if key else None
    if key:
        taken[key] = body.get("value")

    questions = planner.questions_for(snap)
    nxt = next((q for q in questions if q["key"] not in taken), None)
    with db.connect() as conn:
        conn.execute(
            "UPDATE goals SET intake = jsonb_set(intake, '{answers}', %s::jsonb, true), "
            "updated_at = now() WHERE id = %s", (json.dumps(taken), goal_id))
        conn.commit()
    if nxt:
        return {"question": nxt, "answered": sorted(taken), "understood": heard,
                "remaining": len(questions) - len(taken)}

    plan = planner.build(user["id"], taken, snap, account)
    refuse = planner.refusals(user["id"], plan, snap, g["mode"])
    with db.connect() as conn:
        conn.execute(
            "UPDATE goals SET plan = %s, plan_version = 1, plan_hash = %s, "
            "horizon_end = %s, status = 'proposed', title = COALESCE(NULLIF(title, "
            "'Untitled goal'), %s), updated_at = now() WHERE id = %s",
            (Json(plan), planner.plan_hash(plan), plan["horizon_end"],
             str(plan["objective"])[:120], goal_id))
        conn.commit()
    return {"plan": plan, "prose": planner.describe(plan), "hash": planner.plan_hash(plan),
            "cost": planner.estimate_credits(plan), "refusals": refuse,
            "reality": planner.reality(plan, snap), "can_start": not refuse,
            "understood": heard, "is_demo": not planner._is_real(snap, account)}


@router.post("/{goal_id}/limits")
def set_limits(goal_id: str, body: dict = Body(...), user: dict = Depends(current_user)):
    """The user changing a limit, before starting or while it runs. Amounts or
    percentages. It takes effect at once, because they are the one approving it."""
    g = _own(goal_id, user["id"])
    if g["status"] in ("succeeded", "failed", "aborted", "expired"):
        raise HTTPException(409, f"This goal has finished ({g['status']}).")
    snap = (g["intake"] or {}).get("snapshot") or {}
    plan, errors = planner.apply_limits(g["plan"] or {}, body or {}, _equity_of(g))
    if errors:
        raise HTTPException(422, " ".join(errors))
    adjusted = plan.pop("_adjusted", [])
    unknown = _not_offered(g, plan)
    if unknown:
        raise HTTPException(422, f"This account does not offer {', '.join(unknown)}.")
    diff = planner.diff_terms(g["plan"] or {}, plan)
    h = planner.plan_hash(plan)
    title = planner.retarget_text(g["title"], body["target"]) if str(body.get("target") or "").strip() \
        and str(body["target"]).strip().lower() != "none" and "target" in (body or {}) else g["title"]
    with db.connect() as conn:
        conn.execute(
            "UPDATE goals SET plan = %s, plan_version = %s, plan_hash = %s, title = %s, "
            "horizon_end = COALESCE(%s, horizon_end), "
            "approved_hash = CASE WHEN approved_hash IS NULL THEN NULL ELSE %s END, "
            "updated_at = now() WHERE id = %s",
            (Json(plan), plan.get("version") or 1, h, (title or "")[:120] or g["title"], plan.get("horizon_end"), h, goal_id))
        conn.commit()
    if g["approved_hash"] and diff:
        autopilot.journal(goal_id, "report", "You changed its terms: " + "; ".join(diff)[:320], {"diff": diff})
    # What it planned under the old terms is out of date. Who gets asked and where it reports
    # do not touch the plan, and a goal yet to start will plan under the new terms anyway.
    material = [d for d in diff if not d.startswith(("approval", "updates"))]
    revisiting = bool(material and g["status"] in ("live", "thinking", "needs_user", "paused"))
    if revisiting:
        autopilot.revisit_plan(goal_id, material)
    return {"plan": plan, "prose": planner.describe(plan), "hash": h,
            "reality": planner.reality(plan, snap), "changed": diff, "revisiting": revisiting, "adjusted": adjusted,
            "credits_per_day": (planner.estimate_credits(plan) or {}).get("per_day")}


def _equity_of(g):
    snap = (g.get("intake") or {}).get("snapshot") or {}
    stats = snap.get("stats") or {}
    return (planner._num(stats.get("equity")) or planner._num(stats.get("balance"))
            or planner._num(g.get("start_equity")))


def _not_offered(g, plan) -> list:
    """Instruments just added that this account does not have, so it would never trade them and
    never say why. Asking the broker is best effort: if it cannot answer, the change stands, and
    an order on a missing symbol is still refused when it is tried."""
    old, new = ((g.get("plan") or {}).get("hard") or {}), ((plan or {}).get("hard") or {})
    added = [s for s in new.get("instruments_allow") or [] if s not in (old.get("instruments_allow") or [])]
    if not added:
        return []
    import agent
    import user_session

    def ask():
        with user_session.as_user(g["user_id"]):
            t = guard._trader(g)
            have = {str(i.get("symbol")).upper() for i in t.instruments()}
            if not have:
                return []
            missing = []
            for s in added:
                try:
                    r = str(agent._resolve_symbol(t, s)).upper()
                except Exception:
                    r = ""
                if r not in have:
                    missing.append(s)
            return missing
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(ask).result(timeout=6)
    except Exception:
        return []
    finally:
        pool.shutdown(wait=False)


def ask_for_terms(g, changes, diff):
    """Hold a change that gives a started goal more room until the user presses. One at a time,
    used once, and shown on the goal's page as well, so it cannot be lost with the chat."""
    with db.connect() as conn:
        conn.execute("UPDATE goals SET intake = jsonb_set(COALESCE(intake, '{}'::jsonb), '{proposed}', %s::jsonb, true), "
                     "updated_at = now() WHERE id = %s",
                     (json.dumps({"changes": changes, "diff": diff, "why": "You asked for this in chat."}), g["id"]))
        conn.commit()


def _telegram_status(user_id):
    """Whether a bot is connected and linked to the user's own chat, or None with no module."""
    import registry
    ch = registry.get("telegram:goals")
    try:
        return {"connected": bool(ch.connected(user_id)), "linked": bool(ch.linked(user_id))} if ch else None
    except Exception:
        return None


# ── pressed on Telegram ───────────────────────────────────────────────────────
# The module has already checked the press came from the user's linked chat. These are the
# same acts as the buttons in the app, and return a sentence to say back.
START_KINDS = {"a": "activate", "p": "activate_paper", "g": "go_live", "s": "start_now", "r": "resume"}


def start_offer(user_id, ask) -> tuple:
    """(text, buttons) putting Accept and activate in front of them on Telegram, for what
    the assistant asked to start. The same facts as the dialog, and the same plan version."""
    gid = str(ask.get("goal_id"))
    d = activation(gid, user={"id": user_id})
    kind = str(ask.get("kind") or "activate")
    if kind == "terms":
        lines = (d.get("proposed") or {}).get("diff") or []
        return (f"*Change {d['title']}?*\n" + "\n".join(str(x) for x in lines)
                + "\nThis gives it more room. It revisits its plan straight after.",
                [[{"text": "Accept", "callback_data": f"p:{gid}:1"},
                  {"text": "Decline", "callback_data": f"p:{gid}:0"}]])
    if kind == "clearance":
        value = str(ask.get("value") or "auto")
        words = ("it places trades by itself, without asking you, inside its limits" if value == "auto"
                 else f"it trades by itself up to {planner.parse_approval(value)[1]} lots and asks you above that")
        return (f"*More freedom for {d['title']}?*\nFrom now on {words}.",
                [[{"text": "Accept", "callback_data": f"a:c:{gid}:{value}"},
                  {"text": "Cancel", "callback_data": "x"}]])
    l, mode = d["limits"], ("live" if kind == "go_live" else
                            {"live": "live", "shadow": "shadow"}.get(ask.get("mode")) or d["recommended_mode"])
    where = ((f"Real orders on your demo account {d['account']}." if d["is_demo"]
              else f"Real money. Real orders on account {d['account']}.")
             if mode == "live" else "On paper. Nothing reaches your broker.")
    ccy = l.get("currency") or ""
    allow = ", ".join((l.get("instruments_allow") or []) + (l.get("allow_classes") or [])) or "Whatever is moving"
    lines = [f"*Accept and activate: {d['title']}*", where,
             f"The most it can lose: {ccy} {float(l.get('max_loss_money') or 0):,.2f}"]
    if l.get("target_money"):
        lines.append(f"Target: {ccy} {float(l['target_money']):,.2f}")
    lines += [f"Trades: {allow}", f"Until: {str(d.get('ends') or 'you stop it')[:16].replace('T', ' ')} UTC",
              "It opens, manages and closes trades by itself inside these limits until the goal ends."]
    code = {"activate": "p" if ask.get("mode") == "shadow" else "a", "go_live": "g",
            "start_now": "s", "resume": "r"}.get(kind, "a")
    press = {"a": "Accept and activate", "p": "Accept and activate", "g": "Accept and go live",
             "s": "Accept and start now", "r": "Accept and resume"}[code]
    return "\n".join(lines), [[{"text": press, "callback_data": f"a:{code}:{gid}:{d['hash']}"},
                               {"text": "Cancel", "callback_data": "x"}]]


def press_start(user_id, code, goal_id, plan_hash) -> str:
    user = {"id": user_id, "email": ""}
    try:
        d = activation(goal_id, user=user)
        if code in ("a", "p"):
            mode = "shadow" if code == "p" else d["recommended_mode"]
            r = approve(goal_id, body={"hash": plan_hash, "mode": mode}, user=user)
            if r.get("status") == "scheduled":
                return f"Accepted. {d['title']} starts by itself at its time. Stop it any time."
            return f"{d['title']} is running. Stop it any time."
        if code == "c":
            set_limits(goal_id, body={"approval_mode": plan_hash}, user=user)
            return f"Done. {d['title']} has its new freedom from the next trade."
        if code == "g":
            set_mode(goal_id, body={"mode": "live"}, user=user)
            return f"{d['title']} is live."
        if code == "s":
            start_now(goal_id, user=user)
            return f"{d['title']} has started."
        if code == "r":
            resume(goal_id, user=user)
            return f"{d['title']} has resumed."
    except HTTPException as e:
        return str(e.detail)
    return "That button is not recognised, so nothing was done."


def answer_question(user_id, question_id, index) -> str:
    """One of a question's set answers, pressed. That question, not whichever is newest:
    an old button must not answer a newer question."""
    with db.connect() as conn:
        q = conn.execute(
            "SELECT q.id, q.goal_id, q.options, q.answer, q.answered_at, q.by_default FROM goal_questions q "
            "JOIN goals g ON g.id = q.goal_id WHERE q.id = %s AND g.user_id = %s",
            (question_id, user_id)).fetchone()
        if not q:
            return "That question is gone."
        if q["answered_at"]:
            how = "It went with its default" if q["by_default"] else "You already answered"
            return f"Too late to change: {how}: {q['answer']}."
        options = list(q["options"] or [])
        if not (0 <= int(index) < len(options)):
            return "That answer is no longer on offer."
        answer = str(options[int(index)])[:200]
        conn.execute("UPDATE goal_questions SET answer = %s, answered_at = now() "
                     "WHERE id = %s AND answered_at IS NULL", (answer, q["id"]))
        conn.commit()
    autopilot.journal(q["goal_id"], "assess", f"You answered on Telegram: {answer}", {})
    autopilot.wake(q["goal_id"], "answer", {"answer": answer})
    return f"Got it: {answer}."


def press_proposal(user_id, goal_id, accept) -> str:
    try:
        r = decide_proposal(goal_id, body={"accept": bool(accept)}, user={"id": user_id, "email": ""})
    except HTTPException as e:
        return str(e.detail)
    if not accept:
        return "Declined: the limits stay as they were."
    return "Accepted: the new terms apply, and it is revisiting its plan." if r.get("revisiting") \
        else "Accepted: the new limits apply."


@router.post("/setup")
def setup_from_prompt(body: dict = Body(...), user: dict = Depends(current_user)):
    """The answers from the app's prompt: set the goal up straight away, with no second trip
    through the model. It only sets up; starting is still Accept and activate."""
    import autopilot_chat as chat
    given = body.get("args") or {}
    args = {k: given[k] for k in ("account", "objective", "target", "max_loss", "horizon", "starts",
                                  "constraints", "manage_existing", "title", "approval_mode", "updates", "style")
            if given.get(k) not in (None, "")}
    for k in ("approval_mode", "updates"):
        if body.get(k):
            args[k] = body[k]
    # The prompt always shows the style with their usual one chosen, so a missing one is that.
    if not planner.parse_style(args.get("style")):
        args["style"] = planner.default_style(user["id"])
    if args.get("horizon") and not planner.readable_period(args["horizon"]):
        raise HTTPException(422, f"Could not read {str(args['horizon'])[:40]!r} as a period. "
                                 "Try today, 3 days, this week or until I stop it.")
    r = chat.execute("autopilot_start", args, user["id"])
    if r.get("error"):
        raise HTTPException(409, r["error"])
    return r


@router.get("/status/clearance")
def get_clearance(user: dict = Depends(current_user)):
    """What new goals get without asking: approval 'auto', 'confirm_all', or None to ask each
    time; and the trading style they start with."""
    return {"approval": planner.default_approval(user["id"]), "style": planner.default_style(user["id"])}


@router.put("/status/clearance")
def set_clearance(body: dict = Body(...), user: dict = Depends(current_user)):
    """Either or both. One sent alone leaves the other as it was."""
    body = body or {}
    sets = []
    if "approval" in body:
        want = body.get("approval")
        want = None if want in (None, "", "ask") else str(want)
        if want not in (None, "auto", "confirm_all"):
            raise HTTPException(422, "That is not a setting Autopilot has.")
        sets.append(("autopilot_approval", want))
    if "style" in body:
        style = planner.parse_style(body.get("style"))
        if not style:
            raise HTTPException(422, "There is no such style. It is scalping, intraday, swing or position.")
        sets.append(("autopilot_style", style))
    if not sets:
        raise HTTPException(422, "Nothing to change.")
    with db.connect() as conn:
        conn.execute("INSERT INTO user_prefs (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING", (user["id"],))
        for col, val in sets:
            conn.execute(f"UPDATE user_prefs SET {col} = %s, updated_at = now() WHERE user_id = %s", (val, user["id"]))
        conn.commit()
    return {"approval": planner.default_approval(user["id"]), "style": planner.default_style(user["id"])}


@router.get("/status/running")
def running_count(user: dict = Depends(current_user)):
    """How many goals are working right now, for the counter in the menu. One count from
    the database: the menu asks on every page, so no broker read belongs here."""
    with db.connect() as conn:
        n = conn.execute("SELECT count(*) AS c FROM goals WHERE user_id = %s AND status = ANY(%s)",
                         (user["id"], ["live", "thinking", "needs_user"])).fetchone()["c"]
    return {"running": n}


@router.get("/{goal_id}/activation")
def activation(goal_id: str, user: dict = Depends(current_user)):
    """What the Accept and activate dialog shows, and the plan version it will send back.

    Starting a goal puts orders on an account, so it is the user's own act: a press in this
    dialog, on their session. The assistant can only ask for it (autopilot_chat), it has no
    tool that reaches approve. Database only, so the dialog opens at once."""
    g = _own(goal_id, user["id"])
    plan = g["plan"] or {}
    hard = plan.get("hard") or {}
    snap = (g["intake"] or {}).get("snapshot") or {}
    account = (hard.get("accounts") or [(g["intake"] or {}).get("account")])[0]
    real = planner._is_real(snap, account)
    return {"id": str(g["id"]), "title": g["title"], "status": g["status"], "mode": g["mode"],
            "account": account, "is_demo": not real,
            "recommended_mode": "shadow" if real else "live",
            "hash": planner.plan_hash(plan), "prose": planner.describe(plan) if plan else "",
            "equity": planner._num((snap.get("stats") or {}).get("equity"))
            or planner._num((snap.get("stats") or {}).get("balance")),
            "style": (plan.get("soft") or {}).get("style"), "horizon_text": plan.get("horizon_text") or "",
            "proposed": ((g["intake"] or {}).get("proposed") or {}) or None,
            "limits": {k: hard.get(k) for k in (
                "max_loss_money", "max_loss_pct", "target_money", "target_pct", "currency",
                "max_risk_per_trade_pct", "max_concurrent_positions", "daily_loss_stop_money", "daily_loss_pct",
                "instruments_allow", "instruments_deny", "allow_classes", "deny_classes")},
            "starts_at": plan.get("starts_at"), "ends": plan.get("horizon_end"),
            "approval_mode": hard.get("approval_mode"),
            "approval_threshold_lots": hard.get("approval_threshold_lots"),
            "updates": plan.get("updates"),
            "telegram": _telegram_status(user["id"]),
            "credits_per_day": (planner.estimate_credits(plan) or {}).get("per_day") if plan else None,
            "reality": planner.reality(plan, snap) if plan else [],
            "refusals": {m: planner.refusals(user["id"], plan, snap, m, real_ok=_desk_said_yes(g))
                         for m in ("live", "shadow")}
            if plan else {"live": [], "shadow": []}}


def _desk_said_yes(g) -> bool:
    """A Continuum goal on a desk the client set to start its goals itself, on the account.
    Switching that desk on was their yes to every goal it starts ("Switching it on is your
    yes to every goal it starts"), real money included: no paper run first, no press."""
    if g.get("origin") != "continuum" or not g.get("continuum_id"):
        return False
    with db.connect() as conn:
        r = conn.execute("SELECT settings FROM continuum WHERE id = %s AND user_id = %s",
                         (g["continuum_id"], g["user_id"])).fetchone()
    s = (r or {}).get("settings") or {}
    return s.get("start_goals") == "auto" and s.get("goal_mode") == "live"


@router.post("/{goal_id}/approve")
def approve(goal_id: str, body: dict = Body(default={}), user: dict = Depends(current_user)):
    """Approve the plan by hash and start the goal.

    The hash is required, and it is checked: approving "the plan" when the plan
    has moved on since the user read it would make approval meaningless.
    """
    g = _own(goal_id, user["id"])
    want = str(body.get("hash") or "")
    have = planner.plan_hash(g["plan"] or {})
    # Two different things, and saying the first as the second told a user four times
    # in a row that a plan had changed when it had not moved at all.
    if not want:
        raise HTTPException(400, "No plan version was given, so nothing was approved.")
    if want != have:
        raise HTTPException(409, "The plan has changed since you read it. "
                                 "Please read it again and approve that version.")
    snap = (g["intake"] or {}).get("snapshot") or {}
    mode = "live" if body.get("mode") == "live" else g["mode"]
    refuse = planner.refusals(user["id"], g["plan"] or {}, snap, mode, real_ok=_desk_said_yes(g))
    if refuse:
        raise HTTPException(409, " ".join(refuse))
    _require_running_room(user["id"], goal_id)

    budget = body.get("credit_budget")
    # A goal set up to run later is approved now and waits: nothing watched, traded or
    # charged until its start, when the loop starts it (autopilot.start_scheduled).
    start = planner.start_of(g["plan"] or {})
    if start:
        with db.connect() as conn:
            _hold_goals(conn, user["id"])
            _require_running_room(user["id"], goal_id, conn)
            conn.execute(
                "UPDATE goals SET status = 'scheduled', starts_at = %s, mode = %s, approved_hash = %s, "
                "approved_at = now(), credit_budget = %s, next_wake_at = NULL, consecutive_errors = 0, "
                "updated_at = now() WHERE id = %s",
                (start, mode, have, int(budget) if budget else None, goal_id))
            conn.commit()
        autopilot.journal(goal_id, "plan", f"Approved in {mode} mode. Starts {start:%a %d %b %H:%M} UTC",
                          {"hash": have, "starts_at": start.isoformat()})
        return {"ok": True, "status": "scheduled", "mode": mode, "starts_at": _iso(start)}
    first = autopilot.set_next_wake(goal_id, 5, "approved")
    with db.connect() as conn:
        _hold_goals(conn, user["id"])
        _require_running_room(user["id"], goal_id, conn)
        conn.execute(
            "UPDATE goals SET status = 'live', mode = %s, approved_hash = %s, "
            "approved_at = now(), credit_budget = %s, last_progress_at = now(), "
            "consecutive_errors = 0, updated_at = now() WHERE id = %s",
            (mode, have, int(budget) if budget else None, goal_id))
        conn.commit()
    autopilot.journal(goal_id, "plan", f"Approved and started in {mode} mode", {"hash": have})
    return {"ok": True, "status": "live", "mode": mode, "first_wake": _iso(first)}


@router.post("/{goal_id}/start-now")
def start_now(goal_id: str, user: dict = Depends(current_user)):
    """Start a scheduled goal now instead of at its time. Its end stays where it was."""
    g = _own(goal_id, user["id"])
    if g["status"] != "scheduled":
        raise HTTPException(409, "Only a scheduled goal can be started early.")
    _require_running_room(user["id"], goal_id)
    r = autopilot.start_scheduled(goal_id, early=True)
    if not r.get("started"):
        raise HTTPException(409, r.get("why") or "It could not start.")
    return {"ok": True, "status": "live"}


@router.post("/{goal_id}/propose/decide")
def decide_proposal(goal_id: str, body: dict = Body(...), user: dict = Depends(current_user)):
    """Accept or reject a hard-limit change the agent asked for."""
    g = _own(goal_id, user["id"])
    prop = ((g["intake"] or {}).get("proposed") or {})
    if not prop:
        raise HTTPException(404, "Nothing is waiting for approval.")
    if not body.get("accept"):
        with db.connect() as conn:
            conn.execute("UPDATE goals SET intake = intake - 'proposed' WHERE id = %s",
                         (goal_id,))
            conn.commit()
        autopilot.journal(goal_id, "plan", "You declined the proposed limit change", prop)
        return {"ok": True, "accepted": False}
    if prop.get("changes"):     # What they asked for in chat, read again now and applied the usual way.
        r = set_limits(goal_id, body=prop["changes"], user=user)
        with db.connect() as conn:
            conn.execute("UPDATE goals SET intake = intake - 'proposed' WHERE id = %s", (goal_id,))
            conn.commit()
        return {"ok": True, "accepted": True, "plan": r["plan"], "revisiting": r["revisiting"], "changed": r["changed"]}
    plan = dict(g["plan"] or {})
    plan["hard"] = prop.get("hard") or plan.get("hard")
    plan["version"] = int(plan.get("version") or 1) + 1
    h = planner.plan_hash(plan)
    with db.connect() as conn:
        conn.execute(
            "UPDATE goals SET plan = %s, plan_version = %s, plan_hash = %s, "
            "approved_hash = %s, approved_at = now(), intake = intake - 'proposed', "
            "updated_at = now() WHERE id = %s",
            (Json(plan), plan["version"], h, h, goal_id))
        conn.commit()
    autopilot.journal(goal_id, "plan", "You approved the limit change", prop)
    return {"ok": True, "accepted": True, "plan": plan}


# ── reading ───────────────────────────────────────────────────────────────────
@router.get("")
def list_goals(user: dict = Depends(current_user)):
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM goals WHERE user_id = %s ORDER BY "
            "  CASE WHEN status IN ('live','thinking','needs_user') THEN 0 ELSE 1 END, "
            "  updated_at DESC LIMIT 50", (user["id"],)).fetchall()
        out = []
        for g in rows:
            last = conn.execute(
                "SELECT note, kind, created_at FROM goal_journal WHERE goal_id = %s "
                "ORDER BY created_at DESC LIMIT 1", (g["id"],)).fetchone()
            pl = conn.execute(
                "SELECT COALESCE(SUM(realised),0) AS realised, "
                "       count(*) FILTER (WHERE closed_at IS NULL) AS open "
                "  FROM goal_positions WHERE goal_id = %s "
                "   AND position_id NOT LIKE 'pending:%%'", (g["id"],)).fetchone()
            # What is running now, from the money loop's last read: no broker call here.
            now = guard.live_pl(g["id"]) if pl["open"] else None
            out.append(_ser(g, {
                "last": {"note": last["note"], "kind": last["kind"],
                         "at": _iso(last["created_at"])} if last else None,
                "why": autopilot.why_idle(g),
                "realised": float(pl["realised"] or 0), "open_positions": pl["open"],
                "running": round(float(now["floating"]), 2) if now and now.get("floating") is not None else None}))
    return {"goals": out, "limit": _limit(user["id"])}


@router.get("/accounts")
def goal_accounts(user: dict = Depends(current_user)):
    """The accounts a goal could trade, with what is on them, to choose from."""
    import agent
    out = []
    for a in _user_accounts(user["id"]):
        row = {"account": str(a.get("account")), "type": a.get("type"),
               "real": a.get("real") is not False, "currency": a.get("currency")}
        try:
            st = agent.execute_tool("account_stats", {"account": row["account"]}, user["id"])
            if isinstance(st, dict) and not st.get("error"):
                row.update(equity=st.get("equity"), balance=st.get("balance"),
                           currency=st.get("account_currency") or row["currency"])
        except Exception:
            pass
        out.append(row)
    return {"accounts": out}


def _top_10(g) -> dict | None:
    """The goal's top ten from the account's latest full-analysis ranking, for the goal page; or
    whether one is still being made. None when the goal has no account."""
    try:
        import autopilot_hunt as hunt
        import autopilot_rank
        top = hunt.top_10(g)
        if top:
            return top
        acct = (((g.get("plan") or {}).get("hard") or {}).get("accounts") or [None])[0]
        if not acct:
            return None
        last = autopilot_rank.latest(g["user_id"], acct, done_only=False)
        return {"top": [], "status": (last or {}).get("status"), "note": (last or {}).get("note"),
                "started_at": _iso(last["started_at"]) if last else None}
    except Exception:
        return None


def _unpriced(p) -> dict:
    """An open position as the goal's own ledger has it, for when the broker cannot be read."""
    it = p["intent"] or {}

    def num(v):
        try:
            return float(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None
    return {"id": str(p["position_id"]), "symbol": it.get("symbol"), "side": it.get("side"),
            "volume": it.get("volume"), "profit": None, "entry": None, "price": None,
            "sl": num(it.get("last_sl")) or num(it.get("sl")), "tp": num(it.get("last_tp")) or num(it.get("tp")),
            "unpriced": True}


@router.get("/{goal_id}")
def get_goal(goal_id: str, user: dict = Depends(current_user)):
    g = _own(goal_id, user["id"])
    with db.connect() as conn:
        watches = conn.execute(
            "SELECT id, kind, source, note, enabled, errors, last_error, cooldown_s, "
            "       last_fired, expires_at, authored_by, created_at "
            "  FROM goal_watches WHERE goal_id = %s ORDER BY created_at", (goal_id,)).fetchall()
        probes = conn.execute(
            "SELECT name, source, created_at FROM goal_probes WHERE goal_id = %s "
            "ORDER BY name", (goal_id,)).fetchall()
        pos = conn.execute(
            "SELECT * FROM goal_positions WHERE goal_id = %s "
            "AND position_id NOT LIKE 'pending:%%' ORDER BY opened_at DESC LIMIT 50",
            (goal_id,)).fetchall()
        qs = conn.execute(
            "SELECT * FROM goal_questions WHERE goal_id = %s ORDER BY created_at DESC LIMIT 10",
            (goal_id,)).fetchall()
    # The live figure, which costs a broker read, so it is on the detail route only.
    pl = guard.settle(g, user["id"])
    view = g.get("view") or {}
    clk = autopilot.clock(g)
    room = None
    if pl.get("ok"):
        try:
            import user_session
            with user_session.as_user(user["id"]):
                room = guard.risk_room(g, pl, guard._trader(g))
        except Exception:
            room = None
    try:
        sources = brief.sources_now(g)
    except Exception:
        sources = view.get("sources") or []
    open_rows = autopilot._manage(g, pl)
    if not pl.get("ok"):
        # The broker could not be read this time. An empty list here said "nothing open"
        # while trades were open; its own record says what it holds, without live prices.
        open_rows = [_unpriced(p) for p in pos
                     if p["closed_at"] is None and (p["intent"] or {}).get("kind") != "pending"]
    return {
        "goal": _ser(g, {"pl": guard._slim_pl(pl), "why": autopilot.why_idle(g)}),
        "desk": {"clock": clk, "pace": autopilot.pace(g, pl, clk), "risk_room": room,
                 "open": open_rows, "read_error": None if pl.get("ok") else (pl.get("error") or "could not read the account"),
                 "universe": view.get("universe"), "not_trading": view.get("not_trading") or [],
                 "top_10": _top_10(g),
                 "working": pl.get("working") or [],
                 "board": view.get("board") or [], "tf": view.get("tf"), "htf": view.get("htf"),
                 "reads": autopilot._my_reads(g), "analysis_runs": autopilot._analysis_runs(g),
                 "sources": sources, "last_glance": view.get("last_glance"),
                 "scanned_at": view.get("scanned_at"), "paper": bool(pl.get("paper"))},
        "prose": planner.describe(g["plan"] or {}),
        "hash": planner.plan_hash(g["plan"] or {}),
        "telegram": _telegram_status(user["id"]),
        "proposed": (g["intake"] or {}).get("proposed"),
        "read": _summarise((g["intake"] or {}).get("snapshot") or {},
                           (g["intake"] or {}).get("account")),
        "watches": [{**{k: _iso(v) if hasattr(v, "isoformat") else v for k, v in w.items()
                        if k != "authored_by"},
                     "id": str(w["id"]), "auto": str(w.get("note") or "").startswith("auto:")}
                    for w in watches],
        "probes": [{"name": p["name"], "source": p["source"],
                    "created_at": _iso(p["created_at"])} for p in probes],
        "positions": [{"position_id": p["position_id"], "intent": p["intent"],
                       "opened_at": _iso(p["opened_at"]), "closed_at": _iso(p["closed_at"]),
                       "realised": float(p["realised"]) if p["realised"] is not None else None,
                       "closed_by": p.get("closed_by"), "paper": p.get("broker") == "paper"}
                      for p in pos],
        "questions": [{"id": str(q["id"]), "question": q["question"], "options": q["options"],
                       "deadline": _iso(q["deadline"]), "default": q["default_ans"],
                       "answer": q["answer"], "by_default": q["by_default"],
                       "answered_at": _iso(q["answered_at"])} for q in qs],
    }


@router.get("/{goal_id}/journal")
def journal(goal_id: str, limit: int = Query(80, le=400), before: str = Query(None),
            user: dict = Depends(current_user)):
    _own(goal_id, user["id"])
    # Glances are counted, not listed. At one every few minutes they would push everything
    # that actually happened off the page.
    q = ("SELECT * FROM goal_journal WHERE goal_id = %s AND kind NOT IN ('noop', 'glance')"
         + (" AND created_at < %s" if before else "")
         + " ORDER BY created_at DESC LIMIT %s")
    args = [goal_id] + ([before] if before else []) + [limit]
    with db.connect() as conn:
        rows = conn.execute(q, tuple(args)).fetchall()
        totals = conn.execute(
            "SELECT count(*) FILTER (WHERE tier = 2) AS sittings, "
            "count(*) FILTER (WHERE kind = 'glance') AS glances, "
            "COALESCE(SUM(cost_usd), 0) AS usd FROM goal_journal WHERE goal_id = %s", (goal_id,)).fetchone()
    owner = _owner(user)
    out = [{
        "id": str(r["id"]), "kind": r["kind"], "tier": r["tier"], "note": r["note"],
        "detail": r["detail"], "wake_reason": r["wake_reason"],
        "tokens_in": r["tokens_in"], "tokens_out": r["tokens_out"],
        "cost_usd": float(r["cost_usd"]) if r["cost_usd"] is not None else None,
        "created_at": _iso(r["created_at"])} for r in rows]
    return {"journal": out if owner else [_strip_usage(x) for x in out], "owner": owner,
            "totals": {"sittings": totals["sittings"], "glances": totals["glances"],
                       **({"usd": float(totals["usd"])} if owner else {})}}


# ── control ───────────────────────────────────────────────────────────────────
@router.post("/{goal_id}/answer")
def answer(goal_id: str, body: dict = Body(...), user: dict = Depends(current_user)):
    """Answer an in-flight question, and wake the goal immediately."""
    g = _own(goal_id, user["id"])
    with db.connect() as conn:
        q = conn.execute(
            "SELECT id FROM goal_questions WHERE goal_id = %s AND answered_at IS NULL "
            "ORDER BY created_at DESC LIMIT 1", (goal_id,)).fetchone()
        if not q:
            raise HTTPException(404, "Nothing is waiting on you.")
        conn.execute(
            "UPDATE goal_questions SET answer = %s, answered_at = now() WHERE id = %s",
            (str(body.get("answer"))[:200], q["id"]))
        conn.commit()
    autopilot.journal(goal_id, "assess", f"You answered: {body.get('answer')}", {})
    autopilot.wake(goal_id, "answer", {"answer": str(body.get("answer"))[:200]})
    return {"ok": True}


@router.post("/{goal_id}/pause")
def pause(goal_id: str, user: dict = Depends(current_user)):
    _own(goal_id, user["id"])
    with db.connect() as conn:
        conn.execute("UPDATE goals SET status = 'paused', next_wake_at = NULL, "
                     "updated_at = now() WHERE id = %s AND status IN "
                     "('live','thinking','needs_user')", (goal_id,))
        conn.commit()
    autopilot.journal(goal_id, "report", "You paused this goal", {})
    return {"ok": True}


@router.post("/{goal_id}/resume")
def resume(goal_id: str, user: dict = Depends(current_user)):
    g = _own(goal_id, user["id"])
    if g["status"] != "paused":
        raise HTTPException(409, f"This goal is {g['status']}.")
    if not g["approved_hash"]:
        raise HTTPException(409, "This goal was never approved.")
    with db.connect() as conn:
        _hold_goals(conn, user["id"])
        _require_running_room(user["id"], goal_id, conn)
        # The wake time has to arrive with the status. Pausing clears it, and the database
        # refuses a live goal without one, so this used to fail on every resume.
        conn.execute(
            "UPDATE goals SET status = 'live', next_wake_at = now(), consecutive_errors = 0, "
            "recovered = 0, last_progress_at = now(), updated_at = now() WHERE id = %s", (goal_id,))
        conn.commit()
    autopilot.set_next_wake(goal_id, 5, "resumed")
    with db.connect() as conn:
        conn.execute("UPDATE goals SET next_review_at = NULL, next_scan_at = NULL WHERE id = %s", (goal_id,))
        conn.commit()
    autopilot.journal(goal_id, "report", "You resumed this goal", {})
    return {"ok": True}


@router.post("/{goal_id}/stop")
def stop(goal_id: str, body: dict = Body(default={}), user: dict = Depends(current_user)):
    """Stop for good. `flatten` also closes everything the goal owns.

    Stopping never silently leaves positions open without saying so, the
    response states what is still on the account.
    """
    g = _own(goal_id, user["id"])
    # This goal's own positions and orders, nothing else. It used to send a bare close
    # for the account, which also closed every trade the user had placed by hand.
    closed = guard.flatten(g, user["id"], "other", positions=bool(body.get("flatten")))
    pl = guard.settle(g, user["id"])
    # Who stopped it: Continuum says so with its reason; otherwise it was the client. The
    # result only when the broker gave one ("P/L None" used to be shown on the card).
    note = str(body.get("by") or "").strip()[:400] or "You stopped this goal."
    if pl.get("total") is not None:
        note += f" Result {float(pl['total']):+,.2f}."
    with db.connect() as conn:
        conn.execute(
            "UPDATE goals SET status = 'aborted', outcome = 'stopped', next_wake_at = NULL, "
            "outcome_note = %s, updated_at = now() WHERE id = %s",
            (note, goal_id))
        conn.commit()
    autopilot.journal(goal_id, "report", note.split(" Result ")[0].rstrip("."),
                      {"pl": pl, "closed": closed})
    return {"ok": True, "pl": pl, "closed": closed,
            "still_open": pl.get("open") if not body.get("flatten") else 0}


@router.delete("/{goal_id}")
def cancel(goal_id: str, flatten: bool = Query(False), force: bool = Query(False),
           user: dict = Depends(current_user)):
    """Cancel a goal and remove it.

    Every other row for the goal cascades, so this also removes its journal,
    its watches and its ledger. That is the right behaviour for the common case
an intake somebody abandoned, and it is why a goal that actually TRADED
    needs `force`: deleting it throws away the record of what it did, and
    nobody should be able to do that by misclicking a bin icon.

    A running goal is stopped first rather than refused. "Cancel" meaning
    "refuse, go and press Stop, then come back" is a worse answer than doing
    what was asked.

    POSITIONS ARE NEVER SILENTLY ORPHANED. Deleting the ledger means nothing is
    tracking these trades any more, so the reply says exactly what is still open
    on the account, and `flatten` closes them if that is what was wanted.
    """
    g = _own(goal_id, user["id"])
    traded = False
    with db.connect() as conn:
        traded = conn.execute(
            "SELECT count(*) AS c FROM goal_positions WHERE goal_id = %s "
            "AND position_id NOT LIKE 'pending:%%'", (goal_id,)).fetchone()["c"] > 0
    if traded and not force:
        raise HTTPException(
            409, "This goal has placed trades, so deleting it would throw away the "
                 "record of what it did. Stop it instead, or confirm to delete anyway.")

    closed, pl = None, None
    if g["status"] in ("live", "thinking", "needs_user", "paused"):
        closed = guard.flatten(g, user["id"], "other", positions=flatten)
        pl = guard.settle(g, user["id"])

    with db.connect() as conn:
        conn.execute("DELETE FROM goals WHERE id = %s AND user_id = %s",
                     (goal_id, user["id"]))
        conn.commit()
    still = 0 if flatten else ((pl or {}).get("open") or 0)
    return {"ok": True, "deleted": goal_id, "closed": closed, "still_open": still,
            "note": (f"{still} position(s) are still open on your account and nothing is "
                     f"managing them now." if still else "Nothing was left open.")}


@router.post("/{goal_id}/nudge")
def nudge(goal_id: str, body: dict = Body(default={}), user: dict = Depends(current_user)):
    """Wake it now: "go and look at this"."""
    g = _own(goal_id, user["id"])
    if g["status"] not in ("live", "thinking", "needs_user"):
        raise HTTPException(409, f"This goal is {g['status']}.")
    autopilot.wake(goal_id, "user", {"note": str(body.get("note") or "")[:400]},
                   dedupe=f"user:{datetime.now(timezone.utc):%Y%m%dT%H%M%S}")
    return {"ok": True}


@router.post("/{goal_id}/mode")
def set_mode(goal_id: str, body: dict = Body(...), user: dict = Depends(current_user)):
    """Promote a shadow goal to live, or demote a live one.

    Promotion is deliberately a separate, explicit act rather than a field on
    approval: a shadow run that has produced a scorecard is the only evidence
    anybody has that the thing works.
    """
    g = _own(goal_id, user["id"])
    want = "live" if body.get("mode") == "live" else "shadow"
    snap = (g["intake"] or {}).get("snapshot") or {}
    acct = ((g["plan"] or {}).get("hard") or {}).get("accounts") or [None]
    if want == "live" and planner._is_real(snap, acct[0]):
        # Real money needs evidence first. A demo has nothing to protect, so it does not.
        with db.connect() as conn:
            n = conn.execute("SELECT count(*) AS c FROM goal_journal WHERE goal_id = %s "
                             "AND kind = 'act'", (goal_id,)).fetchone()["c"]
        if n < 1:
            raise HTTPException(409, "This goal has not done anything in shadow mode yet, "
                                     "so there is nothing to judge it on.")
    if want == "live" and g["mode"] != "live":
        # The paper book does not carry over to a real account.
        guard.flatten(g, user["id"], "other")
    with db.connect() as conn:
        # Sits down straight away: the desk it has just been handed is a real one.
        conn.execute("UPDATE goals SET mode = %s, next_review_at = NULL, next_scan_at = NULL, "
                     "next_wake_at = CASE WHEN status = 'live' THEN now() ELSE next_wake_at END, "
                     "updated_at = now() WHERE id = %s", (want, goal_id))
        conn.commit()
    autopilot.journal(goal_id, "report", f"Mode changed to {want}", {})
    return {"ok": True, "mode": want}


@router.get("/{goal_id}/scorecard")
def scorecard(goal_id: str, user: dict = Depends(current_user)):
    """What a shadow run would have come to, the only honest answer to "does
    this work" that does not cost money to obtain."""
    g = _own(goal_id, user["id"])
    owner = _owner(user)
    with db.connect() as conn:
        acts = conn.execute(
            "SELECT note, detail, created_at FROM goal_journal WHERE goal_id = %s "
            "AND kind = 'act' ORDER BY created_at", (goal_id,)).fetchall()
        spend = conn.execute(
            "SELECT COALESCE(SUM(cost_usd),0) AS usd, COALESCE(SUM(tokens_in),0) AS tin, "
            "       COALESCE(SUM(tokens_out),0) AS tout, count(*) FILTER (WHERE tier = 2) AS wakes "
            "  FROM goal_journal WHERE goal_id = %s", (goal_id,)).fetchone()
    import autopilot_learn
    would = [a for a in acts if (a["detail"] or {}).get("shadow")]
    out = {"mode": g["mode"], "decisions": len(acts), "paper_decisions": len(would),
           "record": autopilot_learn.stats(goal_id),
           "looks": g.get("looks") or 0, "turns": spend["wakes"],
           "credits_spent": g["credits_spent"]}
    if owner:
        out.update(cost_usd=float(spend["usd"] or 0), tokens={"in": spend["tin"], "out": spend["tout"]})
    return out


# ── watches, which the user may always read and delete ────────────────────────
@router.post("/validate-watch")
def validate_watch(body: dict = Body(...), user: dict = Depends(current_user)):
    """Check a condition without storing it. Also what the UI uses to explain a
    refusal, so the sandbox's reasons are visible rather than mysterious."""
    return watcher.validate(str(body.get("expression") or ""))


@router.delete("/{goal_id}/watches/{watch_id}")
def delete_watch(goal_id: str, watch_id: str, user: dict = Depends(current_user)):
    """The user can always delete something their agent wrote. An
    agent-authored condition the user cannot remove would not be acceptable."""
    _own(goal_id, user["id"])
    with db.connect() as conn:
        conn.execute("DELETE FROM goal_watches WHERE goal_id = %s AND id = %s",
                     (goal_id, watch_id))
        conn.commit()
    return {"ok": True}


@router.post("/{goal_id}/watches/{watch_id}/test")
def test_watch(goal_id: str, watch_id: str, user: dict = Depends(current_user)):
    """Evaluate one watch now and show what it sees."""
    g = _own(goal_id, user["id"])
    with db.connect() as conn:
        w = conn.execute("SELECT * FROM goal_watches WHERE id = %s AND goal_id = %s",
                         (watch_id, goal_id)).fetchone()
        probes = {r["name"]: r["source"] for r in conn.execute(
            "SELECT name, source FROM goal_probes WHERE goal_id = %s", (goal_id,)).fetchall()}
    if not w:
        raise HTTPException(404, "No such watch")
    acct = ((g["plan"] or {}).get("hard") or {}).get("accounts") or []
    val, err = watcher.evaluate(w["source"], user["id"], str(acct[0]) if acct else "",
                               goal_id, probes)
    return {"source": w["source"], "value": val, "error": err}


@router.get("/{goal_id}/lessons")
def lessons(goal_id: str, all: bool = Query(False), user: dict = Depends(current_user)):
    """What it has learned, with the evidence behind each claim.

    Retired lessons are available too, because "it used to believe this and
    stopped" is often the most interesting thing on the page.
    """
    _own(goal_id, user["id"])
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM goal_lessons WHERE user_id = %s AND (goal_id = %s OR scope = 'user') "
            + ("" if all else "AND active ")
            + "ORDER BY active DESC, confidence DESC, samples DESC LIMIT 100",
            (user["id"], goal_id)).fetchall()
    import autopilot_learn
    return {
        "lessons": [{"id": str(r["id"]), "scope": r["scope"], "topic": r["topic"],
                     "subject": r["subject"], "lesson": r["lesson"],
                     "samples": r["samples"], "wins": r["wins"], "losses": r["losses"],
                     "confidence": round(float(r["confidence"]), 2), "active": r["active"],
                     "retired_why": r["retired_why"], "source": r["source"],
                     "promoted": bool(r["promoted_at"]),
                     "updated_at": _iso(r["updated_at"])} for r in rows],
        "record": autopilot_learn.stats(goal_id),
        "operation": (autopilot_learn.self_review(goal_id) if _owner(user) else {
            k: v for k, v in autopilot_learn.self_review(goal_id).items()
            if k not in ("cost_usd", "cost_per_action")}),
    }


@router.delete("/{goal_id}/lessons/{lesson_id}")
def retire_lesson(goal_id: str, lesson_id: str, user: dict = Depends(current_user)):
    """The user overrules a lesson. Retired rather than deleted, so the agent
    cannot immediately relearn it from the same evidence."""
    _own(goal_id, user["id"])
    import autopilot_learn
    with db.connect() as conn:
        r = conn.execute("SELECT id FROM goal_lessons WHERE id = %s AND user_id = %s",
                         (lesson_id, user["id"])).fetchone()
    if not r:
        raise HTTPException(404, "No such lesson")
    autopilot_learn.retire(lesson_id, "you overruled it")
    return {"ok": True}


@router.post("/{goal_id}/review")
def review(goal_id: str, user: dict = Depends(current_user)):
    """Force a post-mortem and a self-review now."""
    g = _own(goal_id, user["id"])
    import autopilot_learn
    return {"trades": autopilot_learn.postmortem(g, user["id"], force=True),
            "operation": autopilot_learn.review_self(g, user["id"])}


@router.post("/ranking/run")
def ranking_run(body: dict = Body(default={}), user: dict = Depends(current_user)):
    """Admin only: rank one of the caller's own accounts now instead of waiting for the schedule.
    It runs about forty full analyses, so it is not offered to everyone."""
    from admin_api import require_admin
    require_admin(user)
    import threading
    import autopilot_rank
    acct = str((body or {}).get("account") or "").strip()
    if not acct:
        raise HTTPException(400, "Say which account.")
    threading.Thread(target=autopilot_rank.run, args=(user["id"], acct), daemon=True, name="ranking").start()
    return {"started": True, "account": acct}


@router.get("/status/workers")
def worker_status(user: dict = Depends(current_user)):
    """Are the three loops alive? Shown in the UI because "is my autopilot
    actually running" must be answerable without reading a log."""
    return {"loop": {k: v for k, v in autopilot.status().items() if k != "worker"},
            "watch": watcher.status(), "watchdog": watchdog.status()}
