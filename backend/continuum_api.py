"""The Continuum Transfunctioner's page: switch, settings, what it is doing and what it was asked.

One Continuum per account ("desk"), each with its own mandate. Every route takes `?desk=<id>`; without
it, the user's first desk, which is what pages opened before there could be several still send."""
import json
import threading
import time

from fastapi import APIRouter, Body, Depends, HTTPException, Query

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


def _desk(user_id, desk=None) -> dict:
    row = ct.desk_of(user_id, desk)
    if not row:
        raise HTTPException(404, "That Continuum is not one of yours.")
    return row


def _accounts(user_id) -> list:
    import autopilot_api as api
    try:
        # Unknown counts as real money, as in Autopilot: the cost of being wrong runs one way.
        return [{"account": str(a.get("account")),
                 "real": a["real"] if isinstance(a.get("real"), bool) else "demo" not in str(a.get("type") or "").lower(),
                 "broker": a.get("broker"), "logo": a.get("logo")}
                for a in api._user_accounts(user_id)]
    except Exception:
        return []


def _view(user_id, desk=None) -> dict:
    """One desk in full, with the list of all of them for the switcher."""
    import autopilot_api as api
    every = ct.desks(user_id)
    row = next((r for r in every if r["id"] == str(desk)), None) if desk else every[0]
    if not row:
        raise HTTPException(404, "That Continuum is not one of yours.")
    with db.connect() as conn:
        log = [{"kind": r["kind"], "note": r["note"], "detail": r["detail"], "at": r["created_at"]} for r in conn.execute(
            "SELECT kind, note, detail, created_at FROM continuum_log WHERE continuum_id = %s "
            "ORDER BY created_at DESC LIMIT 80", (row["id"],)).fetchall()]
    used = {str(r["settings"]["account"]): r["id"] for r in every if r["settings"]["account"]}
    accounts = [{**a, "desk": used.get(a["account"])} for a in _accounts(user_id)]
    real = {a["account"]: a["real"] for a in accounts}
    try:
        tg = api._telegram_status(user_id)
    except Exception:
        tg = None
    st = row["state"]
    start, eq = st.get("start_equity"), st.get("equity")
    win = sched.now_state(row["settings"])
    return {"id": row["id"], "enabled": row["enabled"], "settings": row["settings"], "status": _status(row),
            "progress": {"objective": st.get("objective"), "start_equity": start, "equity": eq,
                         "since_on": round(eq - start, 2) if start and eq else None,
                         "peak": st.get("peak_equity"), "day_start": st.get("day_start_equity"),
                         "next_decision_at": st.get("next_decision_at"), "idle_since": st.get("idle_since"),
                         "suspended": st.get("suspended")},
            "working_time": {"mode": win["mode"], "inside": win["inside"], "over": win["over"],
                             "ends_at": win["ends_at"], "next_at": win["next_at"],
                             "words": sched.describe(row["settings"]),
                             "now": sched.status_words(row["settings"], win)},
            "instruments": {k: (st.get("instruments_seen") or {}).get(k) for k in ("by_class", "not_on_this_broker", "at")}
            if st.get("instruments_seen") else None,
            "goals": [{k: g[k] for k in ("id", "title", "status", "mode", "outcome", "realised", "doing", "trades")}
                      | {"created_at": g["created_at"], "ends": g["ends"]} for g in ct._goals(row["id"])],
            "desks": [{"id": r["id"], "account": r["settings"]["account"], "real": real.get(str(r["settings"]["account"])),
                       "enabled": r["enabled"], "status": _status(r)} for r in every],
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
def read(desk: str | None = Query(None), user: dict = Depends(current_user)):
    return _view(user["id"], desk)


def _prompt_view(row) -> dict:
    return {"desk": row["id"], "account": row["settings"].get("account"),
            "prompt": row["prompt"] or ct.DEFAULT_PROMPT, "default_prompt": ct.DEFAULT_PROMPT,
            "edited": bool(row["prompt"]), "instructions": row["instructions"],
            "locked": ct.LOCKED.split("\n\nAnswer with JSON:")[0], "max_chars": ct.MAX_PROMPT_CHARS}


@router.get("/prompt")
def read_prompt(desk: str | None = Query(None), user: dict = Depends(current_user)):
    """The prompt this desk works from, whether it is the default, the default itself, and the
    client's standing instructions, so the page can show them and put the default back."""
    return _prompt_view(_desk(user["id"], desk))


@router.put("/prompt")
def save_prompt(body: dict = Body(...), desk: str | None = Query(None), user: dict = Depends(current_user)):
    """Save the client's rewrite of this desk's prompt, their instructions, or put the default back.
    Text matching the default is stored as no edit, so later improvements still reach this desk.
    Applies from its next look."""
    row = _desk(user["id"], desk)
    body = body or {}
    sets, args = [], []
    if body.get("instructions") is not None:
        sets.append("instructions = %s"); args.append(str(body["instructions"]).strip()[:8000] or None)
    if body.get("reset_prompt"):
        sets.append("prompt = NULL")
    elif body.get("prompt") is not None:
        text = str(body["prompt"]).strip()
        if not text:
            raise HTTPException(422, "An empty prompt would leave Continuum with no instructions. "
                                     "Use Reset to default to put the original back.")
        if len(text) > ct.MAX_PROMPT_CHARS:
            raise HTTPException(422, f"That prompt is {len(text):,} characters. The most it can be is "
                                     f"{ct.MAX_PROMPT_CHARS:,}.")
        sets.append("prompt = %s"); args.append(None if text == ct.DEFAULT_PROMPT.strip() else text)
    if sets:
        with db.connect() as conn:
            conn.execute(f"UPDATE continuum SET {', '.join(sets)}, updated_at = now() WHERE id = %s AND user_id = %s",
                         (*args, row["id"], user["id"]))
            conn.commit()
        what = ("put its prompt back to the default" if body.get("reset_prompt") else
                "changed its prompt" if body.get("prompt") is not None else "changed your instructions to it")
        ct.log(row["id"], "switch", f"You {what}. It applies from its next look.")
    return _prompt_view(ct.get(row["id"]))


@router.post("/desks")
def add(body: dict = Body(...), user: dict = Depends(current_user)):
    """One more account, with its own mandate, starting from the defaults and switched off."""
    account = str((body or {}).get("account") or "").strip()
    if account not in {a["account"] for a in _accounts(user["id"])}:
        raise HTTPException(422, "That account is not one of yours.")
    try:
        row = ct.add_desk(user["id"], account)
    except ValueError as e:
        raise HTTPException(409, str(e))
    ct.log(row["id"], "switch", f"You added account {account}, with its own mandate. It is off until you switch it on.")
    return _view(user["id"], row["id"])


@router.delete("/desks/{cid}")
def remove(cid: str, user: dict = Depends(current_user)):
    """Only when off and none of its goals are running: nothing it started is left without it."""
    row = _desk(user["id"], cid)
    if len(ct.desks(user["id"])) < 2:
        raise HTTPException(409, "This is your only Continuum. Change its account under Its mandate instead.")
    if row["enabled"]:
        raise HTTPException(409, "Switch it off first.")
    running = [g["title"] for g in ct._goals(row["id"]) if g["status"] in ct.RUNNING]
    if running:
        raise HTTPException(409, f"Its goals are still running ({', '.join(running[:3])}). Stop them or let them end first.")
    with db.connect() as conn:
        conn.execute("DELETE FROM continuum_log WHERE continuum_id = %s", (row["id"],))
        conn.execute("DELETE FROM continuum WHERE id = %s AND user_id = %s AND NOT enabled", (row["id"], user["id"]))
        conn.commit()
    return _view(user["id"])


@router.put("/settings")
def settings(body: dict = Body(...), desk: str | None = Query(None), user: dict = Depends(current_user)):
    row = _desk(user["id"], desk)
    cid = row["id"]
    new = _clean(body or {}, row["settings"])
    old_acct, acct = str(row["settings"]["account"] or ""), str(new["account"] or "")
    if acct != old_acct:
        if acct and acct not in {a["account"] for a in _accounts(user["id"])}:
            raise HTTPException(422, "That account is not one of yours.")
        if acct and any(str(r["settings"]["account"]) == acct for r in ct.desks(user["id"]) if r["id"] != cid):
            raise HTTPException(409, f"Account {acct} already has its own Continuum. Pick it at the top of the page.")
        if row["enabled"]:
            raise HTTPException(409, "Switch it off before moving it to another account, or add the other account "
                                     "as its own Continuum.")
        running = [g["title"] for g in ct._goals(cid) if g["status"] in ct.RUNNING]
        if running:
            raise HTTPException(409, f"Its goals on account {old_acct} are still running. Stop them or let them end "
                                     "first, or add the other account as its own Continuum.")
    with db.connect() as conn:
        conn.execute("UPDATE continuum SET settings = %s::jsonb, updated_at = now() WHERE id = %s",
                     (json.dumps(new), cid))
        conn.commit()
    changed = [k for k in new if new[k] != row["settings"].get(k)]
    if changed:
        rest = [k for k in changed if k not in sched.KEYS]
        if rest:
            ct.log(cid, "note", "You changed its settings: " + ", ".join(k.replace("_", " ") for k in rest))
        if any(k in sched.KEYS and k != "schedule_tz" for k in changed):
            ct.log(cid, "hours", f"You set when it works: {sched.describe(new)}. At the end of its time, "
                                 f"{sched.AT_END_WORDS[new['schedule_end']]}.")
        if row["enabled"]:
            ct.save_state(cid, {"next_decision_at": 0})        # it looks again under the new settings
    return _view(user["id"], cid)


@router.post("/on")
def switch_on(desk: str | None = Query(None), user: dict = Depends(current_user)):
    """The owner's press: the mandate for every goal it creates while on, on this account only."""
    row = _desk(user["id"], desk)
    cid, s = row["id"], row["settings"]
    if not s["account"]:
        raise HTTPException(422, "Choose the account it runs first.")
    if sched.now_state(s)["over"]:
        raise HTTPException(422, "Its stretch has already ended. Set a new one under When it works first.")
    try:
        import registry
        life = registry.get("life")
        why = life.may_start(user["id"], s["account"], "continuum") if life else None
    except Exception:
        why = None
    if why:
        raise HTTPException(409, why)
    with db.connect() as conn:
        conn.execute("UPDATE continuum SET enabled = TRUE, state = %s::jsonb, updated_at = now() WHERE id = %s",
                     (json.dumps({"switched_on_at": time.time(), "next_decision_at": 0,
                                  "objective": None if s["objective_mode"] == "own" else row["state"].get("objective")}),
                      cid))
        conn.commit()
    ct.log(cid, "switch", f"You switched it on: account {s['account']}, goals of {s['target_pct']:g}% target and "
                          f"{s['max_loss_pct']:g}% most lost, {s['style']}, {s['period']} each, up to {s['max_goals']} at once"
                          + ("." if s.get("schedule_mode", "always") == "always" and not s.get("no_weekends")
                             else f", working {sched.describe(s)}."))
    threading.Thread(target=ct.cycle, args=(cid, True), daemon=True).start()
    return _view(user["id"], cid)


@router.post("/off")
def switch_off(body: dict = Body(default={}), desk: str | None = Query(None), user: dict = Depends(current_user)):
    row = _desk(user["id"], desk)
    cid = row["id"]
    with db.connect() as conn:
        conn.execute("UPDATE continuum SET enabled = FALSE, updated_at = now() WHERE id = %s", (cid,))
        conn.commit()
    stopped = []
    if (body or {}).get("stop_goals"):
        for g in ct._goals(cid):
            if g["status"] in ct.RUNNING:
                try:
                    ct._stop_goal(user["id"], g["id"], close=bool(body.get("close_positions")))
                    stopped.append(g["title"])
                except Exception:
                    pass
    ct.log(cid, "switch", "You switched it off." + (f" Stopped: {', '.join(stopped)}." if stopped
                                                     else " Its running goals carry on under their own limits."))
    return _view(user["id"], cid)


@router.post("/resume")
def resume(desk: str | None = Query(None), user: dict = Depends(current_user)):
    row = _desk(user["id"], desk)
    cid = row["id"]
    if not row["state"].get("suspended"):
        return _view(user["id"], cid)
    ct.save_state(cid, {"suspended": None, "suspended_at": None, "peak_equity": row["state"].get("equity"),
                        "next_decision_at": 0})
    ct.log(cid, "switch", "You resumed it. Its peak starts again from today's equity.")
    return _view(user["id"], cid)


@router.post("/check")
def check_now(desk: str | None = Query(None), user: dict = Depends(current_user)):
    row = _desk(user["id"], desk)
    if not row["enabled"]:
        raise HTTPException(409, "It is off.")
    threading.Thread(target=ct.cycle, args=(row["id"], True), daemon=True).start()
    return _view(user["id"], row["id"])
