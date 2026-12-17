"""The Continuum Transfunctioner's page: switch, settings, what it is doing and what it was asked."""
from fastapi import APIRouter, Body, Depends, HTTPException

import continuum as ct
import continuum_schedule as sched
import db
from deps import current_user

router = APIRouter(prefix="/api/continuum", tags=["continuum"])


def _status(row) -> dict:
    st, s = row["state"], row["settings"]
    if not row["enabled"]:
        return {"key": "off", "words": "Off"}
    if st.get("suspended"):
        return {"key": "suspended", "words": f"Suspended: {st['suspended']}"}
    if not s["account"]:
        return {"key": "waiting", "words": "Choose the account it runs"}
    if s["objective_mode"] == "user" and not str(s["objectives"]).strip():
        return {"key": "waiting", "words": "Waiting for your objectives"}
    if st.get("no_credits"):
        return {"key": "paused", "words": "Out of credits: not deciding"}
    import datetime as _d
    if st.get("paused_day") == _d.datetime.now(_d.timezone.utc).strftime("%Y-%m-%d"):
        return {"key": "paused", "words": "Daily loss limit reached: new goals wait for tomorrow"}
    win = sched.now_state(s)
    if not win["inside"]:
        return {"key": "resting", "words": sched.status_words(s, win)}
    if win["mode"] != "always":
        return {"key": "on", "words": f"Running until {sched.at(win['ends_at'], s)}"}
    return {"key": "on", "words": "Running"}


def _view(user_id) -> dict:
    import autopilot_api as api
    row = ct.get(user_id)
    with db.connect() as conn:
        log = [{"kind": r["kind"], "note": r["note"], "detail": r["detail"], "at": r["created_at"]} for r in conn.execute(
            "SELECT kind, note, detail, created_at FROM continuum_log WHERE user_id = %s ORDER BY created_at DESC LIMIT 80",
            (user_id,)).fetchall()]
    try:
        # Unknown counts as real money, as in Autopilot: the cost of being wrong runs one way.
        accounts = [{"account": str(a.get("account")),
                     "real": a["real"] if isinstance(a.get("real"), bool) else "demo" not in str(a.get("type") or "").lower()}
                    for a in api._user_accounts(user_id)]
    except Exception:
        accounts = []
    try:
        tg = api._telegram_status(user_id)
    except Exception:
        tg = None
    st = row["state"]
    start, eq = st.get("start_equity"), st.get("equity")
    win = sched.now_state(row["settings"])
    return {"enabled": row["enabled"], "settings": row["settings"], "status": _status(row),
            "progress": {"objective": st.get("objective"), "start_equity": start, "equity": eq,
                         "since_on": round(eq - start, 2) if start and eq else None,
                         "peak": st.get("peak_equity"), "day_start": st.get("day_start_equity"),
                         "next_decision_at": st.get("next_decision_at"), "idle_since": st.get("idle_since"),
                         "suspended": st.get("suspended")},
            "working_time": {"mode": win["mode"], "inside": win["inside"], "over": win["over"],
                             "ends_at": win["ends_at"], "next_at": win["next_at"],
                             "words": sched.describe(row["settings"]),
                             "now": sched.status_words(row["settings"], win)},
            "goals": [{k: g[k] for k in ("id", "title", "status", "mode", "outcome", "realised", "doing")}
                      | {"created_at": g["created_at"], "ends": g["ends"]} for g in ct._goals(user_id)],
            "log": log, "accounts": accounts, "telegram": tg, "defaults": ct.DEFAULTS}


def _clean(body: dict, current: dict) -> dict:
    import autopilot_plan as planner
    out = dict(current)
    def num(k, lo, hi, label):
        if k in body:
            try:
                v = float(str(body[k]).replace("%", "").strip())
            except ValueError:
                raise HTTPException(422, f"{label} needs to be a number.")
            if not lo <= v <= hi:
                raise HTTPException(422, f"{label} needs to be between {lo:g} and {hi:g}.")
            out[k] = v
    num("target_pct", 0.1, 50, "Target per goal")
    num("max_loss_pct", 0.1, 50, "Most each goal can lose")
    num("daily_loss_pct", 0.5, 50, "The daily loss limit")
    num("drawdown_pct", 1, 60, "The drawdown limit")
    num("questions_every_h", 0.5, 24, "How often it is asked questions")
    if "max_goals" in body:
        try:
            n = int(body["max_goals"])
        except (TypeError, ValueError):
            raise HTTPException(422, "Goals at once needs to be a whole number.")
        if not 1 <= n <= 5:
            raise HTTPException(422, "Goals at once needs to be between 1 and 5.")
        out["max_goals"] = n
    if "style" in body:
        st = planner.parse_style(body["style"])
        if not st:
            raise HTTPException(422, "Choose a style: scalping, intraday, swing or position.")
        out["style"] = st
    if "period" in body:
        if not planner.readable_period(body["period"]):
            raise HTTPException(422, "Write how long each goal runs, like 4 hours, today or 3 days.")
        out["period"] = str(body["period"]).strip()[:40]
    if "instruments" in body:
        raw = str(body["instruments"] or "").strip()
        if raw.lower() not in ("", "all", "anything") and planner.unread_instruments(raw):
            raise HTTPException(422, f"Could not read {', '.join(planner.unread_instruments(raw))} as instruments.")
        out["instruments"] = raw or "all"
    for k, allowed in (("objective_mode", ("own", "user")), ("approval_mode", ("full autonomy", "approve each trade")),
                       ("goal_mode", ("live", "shadow")), ("updates", ("app", "telegram")), ("start_goals", ("auto", "ask"))):
        if k in body:
            if body[k] not in allowed:
                raise HTTPException(422, f"That is not a choice for {k.replace('_', ' ')}.")
            out[k] = body[k]
    if "objectives" in body:
        out["objectives"] = str(body["objectives"] or "")[:2000]
    if "account" in body:
        out["account"] = str(body["account"] or "").strip()
    try:
        out.update(sched.clean(body, out))
    except ValueError as e:
        raise HTTPException(422, str(e))
    return out


@router.get("")
def read(user: dict = Depends(current_user)):
    return _view(user["id"])


@router.put("/settings")
def settings(body: dict = Body(...), user: dict = Depends(current_user)):
    import autopilot_api as api
    row = ct.get(user["id"])
    new = _clean(body or {}, row["settings"])
    if new["account"] and new["account"] not in [str(a.get("account")) for a in api._user_accounts(user["id"])]:
        raise HTTPException(422, "That account is not one of yours.")
    with db.connect() as conn:
        conn.execute("UPDATE continuum SET settings = %s::jsonb, updated_at = now() WHERE user_id = %s",
                     (__import__("json").dumps(new), user["id"]))
        conn.commit()
    changed = [k for k in new if new[k] != row["settings"].get(k)]
    if changed:
        rest = [k for k in changed if k not in sched.KEYS]
        if rest:
            ct.log(user["id"], "note", "You changed its settings: " + ", ".join(k.replace("_", " ") for k in rest))
        if any(k in sched.KEYS and k != "schedule_tz" for k in changed):
            ct.log(user["id"], "hours", f"You set when it works: {sched.describe(new)}. At the end of its time, "
                                        f"{sched.AT_END_WORDS[new['schedule_end']]}.")
        if row["enabled"]:
            ct.save_state(user["id"], {"next_decision_at": 0})        # it looks again under the new settings
    return _view(user["id"])


@router.post("/on")
def switch_on(user: dict = Depends(current_user)):
    """The owner's press: the mandate for every goal it creates while on."""
    row = ct.get(user["id"])
    if not row["settings"]["account"]:
        raise HTTPException(422, "Choose the account it runs first.")
    if sched.now_state(row["settings"])["over"]:
        raise HTTPException(422, "Its stretch has already ended. Set a new one under When it works first.")
    with db.connect() as conn:
        conn.execute("UPDATE continuum SET enabled = TRUE, state = %s::jsonb, updated_at = now() WHERE user_id = %s",
                     (__import__("json").dumps({"switched_on_at": __import__("time").time(), "next_decision_at": 0,
                                                "objective": None if row["settings"]["objective_mode"] == "own"
                                                else row["state"].get("objective")}), user["id"]))
        conn.commit()
    s = row["settings"]
    ct.log(user["id"], "switch", f"You switched it on: account {s['account']}, goals of {s['target_pct']:g}% target and "
                                 f"{s['max_loss_pct']:g}% most lost, {s['style']}, {s['period']} each, up to {s['max_goals']} at once"
                                 + ("." if s.get("schedule_mode", "always") == "always"
                                    else f", working {sched.describe(s)}."))
    import threading
    threading.Thread(target=ct.cycle, args=(user["id"], True), daemon=True).start()
    return _view(user["id"])


@router.post("/off")
def switch_off(body: dict = Body(default={}), user: dict = Depends(current_user)):
    with db.connect() as conn:
        conn.execute("UPDATE continuum SET enabled = FALSE, updated_at = now() WHERE user_id = %s", (user["id"],))
        conn.commit()
    stopped = []
    if (body or {}).get("stop_goals"):
        for g in ct._goals(user["id"]):
            if g["status"] in ct.RUNNING:
                try:
                    ct._stop_goal(user["id"], g["id"], close=bool(body.get("close_positions")))
                    stopped.append(g["title"])
                except Exception:
                    pass
    ct.log(user["id"], "switch", "You switched it off." + (f" Stopped: {', '.join(stopped)}." if stopped
                                                            else " Its running goals carry on under their own limits."))
    return _view(user["id"])


@router.post("/resume")
def resume(user: dict = Depends(current_user)):
    row = ct.get(user["id"])
    if not row["state"].get("suspended"):
        return _view(user["id"])
    ct.save_state(user["id"], {"suspended": None, "suspended_at": None, "peak_equity": row["state"].get("equity"),
                               "next_decision_at": 0})
    ct.log(user["id"], "switch", "You resumed it. Its peak starts again from today's equity.")
    return _view(user["id"])


@router.post("/check")
def check_now(user: dict = Depends(current_user)):
    row = ct.get(user["id"])
    if not row["enabled"]:
        raise HTTPException(409, "It is off.")
    import threading
    threading.Thread(target=ct.cycle, args=(user["id"], True), daemon=True).start()
    return _view(user["id"])
