"""How a goal gets better at its job.

An agent that makes the same mistake on Thursday that it made on Monday is not
autonomous, it is just unattended. This file is the difference.

The design rests on one decision: THE ARITHMETIC IS DETERMINISTIC AND THE
SENTENCE IS NOT. Win rate by symbol, by session, by side; how often a stop was
hit versus a target; average R; whether the stops are systematically too tight,
all of that is counted in Python, costs nothing, and cannot be hallucinated. A
model is asked only to turn those numbers into one actionable sentence, and only
when there is something new to say. Asking a model "how am I doing?" and letting
it answer from memory would produce confident fiction, and fiction that then
steers trades.

Three loops of improvement, in order of how much they are worth:

1. TRADE POST-MORTEM. Every closed position is reviewed exactly once, using the
   broker's own `closed_by` ('sl' | 'tp' | 'other'), which is not derivable
   from prices and is the single most useful field here. "My stops are too
   tight" is only knowable from it.

2. SELF REVIEW. The agent's own machinery: what fraction of wakes did nothing,
   which watches never fire, what a decision costs. An agent that can see it
   woke 40 times to find nothing can widen its own cadence, and one that can see
   a watch has never fired can delete it. This is the agent improving its own
   efficiency rather than its trading, and it is the part nobody builds.

3. LESSONS AS EVIDENCE, NOT FOLKLORE. A lesson carries its sample count and a
   confidence that grows on agreement and is cut on contradiction. Below a floor
   it is retired. Without that, the first three trades become a permanent belief.

Lessons are fed back by being put in front of the model on every tier-2 turn,
in confidence order, capped, and the high-confidence, cross-goal ones are
promoted into the user's long-term memory so the NEXT goal starts knowing them.
"""
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import db

MIN_SAMPLES_TO_TRUST = 4        # below this a pattern is an anecdote
RETIRE_BELOW = 0.15             # confidence floor; under it, the lesson is wrong
PROMOTE_ABOVE = 0.7             # and this much, with samples, is worth remembering
MAX_LESSONS_IN_CONTEXT = 12     # the model gets the best ones, not all of them


# ── 1. the arithmetic (free, deterministic, un-hallucinable) ──────────────────
def stats(goal_id) -> dict:
    """Everything countable about this goal's trades. No model, no credits."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM goal_positions WHERE goal_id = %s AND closed_at IS NOT NULL "
            "AND position_id NOT LIKE 'pending:%%' ORDER BY closed_at", (goal_id,)).fetchall()
    # An order cancelled or expired before it filled was never a trade: counting it as one made
    # the record read 3 won, 5 lost on a goal that had lost once.
    closed = [r for r in rows if r["realised"] is not None
              and str(r.get("closed_by") or "") not in ("cancelled", "expired")]
    if not closed:
        return {"trades": 0}

    wins = [r for r in closed if float(r["realised"]) > 0]
    losses = [r for r in closed if float(r["realised"]) < 0]
    gross_win = sum(float(r["realised"]) for r in wins)
    gross_loss = abs(sum(float(r["realised"]) for r in losses))

    by = defaultdict(lambda: {"n": 0, "win": 0, "pl": 0.0})
    for r in closed:
        intent = r["intent"] or {}
        pl = float(r["realised"])
        for key, val in (("symbol", str(intent.get("symbol") or "?").upper()),
                         ("side", str(intent.get("side") or "?").lower()),
                         ("hour", f"{r['opened_at']:%H}:00" if r["opened_at"] else "?")):
            b = by[f"{key}:{val}"]
            b["n"] += 1
            b["win"] += 1 if pl > 0 else 0
            b["pl"] = round(b["pl"] + pl, 2)

    reasons = defaultdict(int)
    for r in closed:
        reasons[str(r["closed_by"] or "unknown")] += 1
    known = sum(v for k, v in reasons.items() if k in ("sl", "tp", "other", "agent"))

    return {
        "trades": len(closed),
        "wins": len(wins), "losses": len(losses),
        "win_rate": round(len(wins) / len(closed) * 100, 1),
        "net": round(gross_win - gross_loss, 2),
        "gross_win": round(gross_win, 2), "gross_loss": round(gross_loss, 2),
        # Profit factor is the one ratio that says whether an edge exists at all,
        # independently of how often it wins.
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "avg_win": round(gross_win / len(wins), 2) if wins else 0,
        "avg_loss": round(gross_loss / len(losses), 2) if losses else 0,
        "closed_by": dict(reasons),
        "stop_hit_rate": round(reasons["sl"] / known * 100, 1) if known else None,
        "target_hit_rate": round(reasons["tp"] / known * 100, 1) if known else None,
        "by": {k: {**v, "win_rate": round(v["win"] / v["n"] * 100, 1)}
               for k, v in by.items() if v["n"] >= 2},
    }


def self_review(goal_id) -> dict:
    """The agent's own efficiency. Also free.

    This is what lets a goal improve its machinery rather than its trading: a
    wake that found nothing is a wake it should not have scheduled, and a watch
    that has never fired is either wrong or pointless.
    """
    with db.connect() as conn:
        g = conn.execute("SELECT looks FROM goals WHERE id = %s", (goal_id,)).fetchone()
        j = conn.execute(
            "SELECT count(*) AS wakes, "
            "       count(*) FILTER (WHERE tier = 2) AS deep, "
            "       count(*) FILTER (WHERE kind = 'act') AS acts, "
            "       count(*) FILTER (WHERE kind = 'error') AS errors, "
            "       COALESCE(SUM(cost_usd), 0) AS usd "
            "  FROM goal_journal WHERE goal_id = %s", (goal_id,)).fetchone()
        w = conn.execute(
            "SELECT id, source, note, last_fired, errors, created_at FROM goal_watches "
            " WHERE goal_id = %s AND enabled AND note NOT LIKE 'auto:%%'", (goal_id,)).fetchall()
        reasons = conn.execute(
            "SELECT wake_reason, count(*) AS n FROM goal_journal WHERE goal_id = %s "
            "AND wake_reason IS NOT NULL GROUP BY 1 ORDER BY 2 DESC", (goal_id,)).fetchall()

    # Looks are counted on the goal rather than journalled: at one a minute they would
    # bury the journal. A look that led to no turn is what "free" means.
    deep = int(j["deep"] or 0)
    wakes = int((g or {}).get("looks") or 0)
    noops = max(0, wakes - deep)
    acts = int(j["acts"] or 0)
    cold = []
    for x in w:
        age_h = (datetime.now(timezone.utc) - _utc(x["created_at"])).total_seconds() / 3600
        if not x["last_fired"] and age_h > 24:
            cold.append({"id": str(x["id"]), "expression": x["source"],
                         "note": x["note"], "age_hours": round(age_h)})
    return {
        "wakes": wakes, "free_wakes": noops,
        # The number the cost model lives or dies by. High is GOOD: it means the
        # cheap tier is absorbing the noise.
        "free_wake_ratio": round(noops / wakes * 100, 1) if wakes else None,
        "deep_turns": int(j["deep"] or 0), "actions": acts, "errors": int(j["errors"] or 0),
        "cost_usd": round(float(j["usd"] or 0), 4),
        "cost_per_action": round(float(j["usd"] or 0) / acts, 4) if acts else None,
        "watches_never_fired": cold,
        "woke_because": {r["wake_reason"]: r["n"] for r in reasons},
    }


# ── 2. lessons ────────────────────────────────────────────────────────────────
def record(user_id, goal_id, topic, subject, lesson, evidence=None, *,
           won=None, scope="goal", source="postmortem", confidence=0.35):
    """Add or reinforce one lesson.

    An observation about something already learned UPDATES the evidence rather
    than standing beside it as a second claim, which is enforced by a unique
    index, not by remembering to check. Confidence moves toward 1 on agreement
    and is cut on contradiction, and a lesson that falls through the floor is
    retired with the reason kept.
    """
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM goal_lessons WHERE COALESCE(goal_id, "
            "'00000000-0000-0000-0000-000000000000'::uuid) = COALESCE(%s, "
            "'00000000-0000-0000-0000-000000000000'::uuid) AND topic = %s AND subject = %s",
            (goal_id, topic, subject)).fetchone()
        if not row:
            conn.execute(
                "INSERT INTO goal_lessons (goal_id, user_id, scope, topic, subject, lesson, "
                "   evidence, samples, wins, losses, confidence, source) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s)",
                (goal_id, user_id, scope, topic, subject, lesson[:500],
                 json.dumps(evidence or {}, default=str),
                 1 if won else 0, 1 if won is False else 0, confidence, source))
            conn.commit()
            return {"created": True}

        samples = int(row["samples"]) + 1
        wins = int(row["wins"]) + (1 if won else 0)
        losses = int(row["losses"]) + (1 if won is False else 0)
        # Agreement nudges up, contradiction cuts harder than agreement builds.
        # Asymmetric on purpose: a belief that keeps being wrong should die
        # faster than one that keeps being right becomes certain.
        same = lesson[:500].strip().lower() == str(row["lesson"]).strip().lower()
        conf = float(row["confidence"])
        conf = min(0.95, conf + 0.12) if same else max(0.0, conf - 0.25)
        active = conf >= RETIRE_BELOW

        # A CONTRADICTED belief keeps its own wording until it is actually
        # disproven. Overwriting it on the first disagreement looked right and
        # was not: the new claim then collected the next few agreements and
        # climbed back to high confidence, so a lesson could be replaced by its
        # own opposite without either version ever being tested properly. A
        # belief has to fall through the floor before something else takes the
        # slot, which is what makes "repeated contradiction retires it" true.
        text = lesson[:500] if (same or not row["active"]) else str(row["lesson"])
        if not row["active"] and not same:
            # ALREADY retired on the way in, so the slot is free and the
            # replacement starts over at a beginner's confidence rather than
            # inheriting the dead claim's.
            #
            # Keyed on the row's state at entry, not on the confidence computed
            # above: doing it the other way retired and replaced in one call, so
            # the retirement never existed as a state anybody could see. "It
            # used to believe this and stopped" is often the most informative
            # thing on the page, and it has to survive a tick to be shown.
            conn.execute(
                "UPDATE goal_lessons SET lesson = %s, evidence = %s, samples = 1, "
                "wins = %s, losses = %s, confidence = %s, active = TRUE, "
                "retired_why = NULL, updated_at = now() WHERE id = %s",
                (lesson[:500], json.dumps(evidence or {}, default=str),
                 1 if won else 0, 1 if won is False else 0, confidence, row["id"]))
            conn.commit()
            return {"replaced": True, "confidence": confidence, "samples": 1,
                    "note": "the previous lesson was disproven and has been replaced"}

        conn.execute(
            "UPDATE goal_lessons SET lesson = %s, evidence = %s, samples = %s, wins = %s, "
            "losses = %s, confidence = %s, active = %s, retired_why = %s, updated_at = now() "
            "WHERE id = %s",
            (text, json.dumps(evidence or row["evidence"] or {}, default=str),
             samples, wins, losses, conf, active,
             None if active else "contradicted by later trades", row["id"]))
        conn.commit()
    return {"updated": True, "confidence": round(conf, 2), "samples": samples,
            "agreed": same}


def lessons_for(goal_id, user_id, limit=MAX_LESSONS_IN_CONTEXT) -> list:
    """What the model should be told, best first.

    Both this goal's own lessons and the durable cross-goal ones, so a new goal
    starts out knowing what the last one learned. Capped: a prompt carrying
    forty beliefs is a prompt that follows none of them.
    """
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT topic, subject, lesson, samples, wins, losses, confidence, scope "
            "  FROM goal_lessons "
            " WHERE active AND user_id = %s AND (goal_id = %s OR scope = 'user') "
            " ORDER BY confidence DESC, samples DESC LIMIT %s",
            (user_id, goal_id, limit)).fetchall()
    return [{"topic": r["topic"], "about": r["subject"], "lesson": r["lesson"],
             "from": f"{r['samples']} observation{'s' if r['samples'] != 1 else ''}"
                     + (f", {r['wins']}W/{r['losses']}L" if (r["wins"] or r["losses"]) else ""),
             "confidence": round(float(r["confidence"]), 2),
             "scope": r["scope"]} for r in rows]


def retire(lesson_id, why="no longer true"):
    with db.connect() as conn:
        conn.execute("UPDATE goal_lessons SET active = FALSE, retired_why = %s, "
                     "updated_at = now() WHERE id = %s", (why[:200], lesson_id))
        conn.commit()


# ── 3. the post-mortem ────────────────────────────────────────────────────────
LESSON_SYSTEM = (
    "You review a trading autopilot's own closed trades and write what to do "
    "differently. You are given COUNTED facts; do not dispute them, do not invent "
    "any, and do not restate them. Write lessons that change a future decision: "
    "'stop GBPUSD longs before the London fix' beats 'be more careful'. Say nothing "
    "rather than pad. Answer with "
    "{\"lessons\":[{\"topic\":\"entry|exit|sizing|timing|instrument|cadence|cost\","
    "\"subject\":\"the symbol/session it is about, or ''\","
    "\"lesson\":\"one actionable sentence\",\"scope\":\"goal|user\"}]}. "
    "scope 'user' ONLY for something true of this trader whatever they are trading. "
    "At most 3 lessons, and fewer is better."
)


def postmortem(goal, user_id, force=False) -> dict:
    """Review every closed, unreviewed position exactly once.

    The model is called only when there is fresh material, so a quiet day costs nothing.
    """
    import autopilot
    gid = goal["id"]
    with db.connect() as conn:
        fresh = conn.execute(
            "SELECT * FROM goal_positions WHERE goal_id = %s AND closed_at IS NOT NULL "
            "AND reviewed_at IS NULL AND position_id NOT LIKE 'pending:%%' "
            "AND COALESCE(closed_by, '') NOT IN ('cancelled', 'expired')",   # nothing traded, nothing to learn
            (gid,)).fetchall()
    if not fresh and not force:
        return {"reviewed": 0}

    s = stats(gid)

    # Code counts and the model concludes. This used to write its own lessons from fixed
    # thresholds ("stops are too tight", "stop taking these"), which is a rule dressed up as
    # something learned, so a run of three bad trades could permanently steer the goal.
    written = []
    if fresh:
        payload = {
            "objective": (goal["plan"] or {}).get("objective"),
            "counted": s,
            "just_closed": [{"symbol": (p["intent"] or {}).get("symbol"),
                             "side": (p["intent"] or {}).get("side"),
                             "volume": (p["intent"] or {}).get("volume"),
                             "realised": float(p["realised"]) if p["realised"] is not None else None,
                             "closed_by": p["closed_by"],
                             "held_minutes": _held(p)} for p in fresh][:20],
            "already_learned": lessons_for(gid, user_id, 8),
        }
        out, usage, cost = autopilot._llm_json(
            user_id, LESSON_SYSTEM, json.dumps(payload, default=str)[:8000], cheap=True)
        autopilot._charge(gid, cost, credits=(usage or {}).get("credits"))
        for L in ((out or {}).get("lessons") or [])[:3]:
            if not str(L.get("lesson") or "").strip():
                continue
            scope = "user" if str(L.get("scope")) == "user" else "goal"
            record(user_id, gid if scope == "goal" else None,
                   str(L.get("topic") or "general")[:20], str(L.get("subject") or "")[:60],
                   str(L["lesson"]), evidence={"from": "postmortem"}, scope=scope,
                   source="postmortem", confidence=0.35)
            written.append(L["lesson"])
        autopilot.journal(gid, "postmortem",
                          f"Reviewed {len(fresh)} closed trade(s)"
                          + (f"; {len(written)} lesson(s)" if written else ""),
                          {"stats": _slim(s), "lessons": written},
                          tier=1, usage=usage, cost=cost)

    with db.connect() as conn:
        for p in fresh:
            conn.execute(
                "UPDATE goal_positions SET reviewed_at = now() WHERE goal_id = %s "
                "AND position_id = %s", (gid, p["position_id"]))
        conn.commit()
    promote(user_id)
    return {"reviewed": len(fresh), "lessons": written, "stats": s}


def _held(p):
    try:
        return round((_utc(p["closed_at"]) - _utc(p["opened_at"])).total_seconds() / 60)
    except Exception:
        return None


# ── 4. promotion to long-term memory ──────────────────────────────────────────
def promote(user_id) -> list:
    """Move the durable, well-evidenced lessons into the user's memory.

    Only `scope='user'` and only above the confidence floor with real samples,
    because `user_memory` is read by the ordinary assistant in every chat: one
    week's experiment must not permanently colour how it sees a person. Each
    lesson is promoted once.
    """
    import agent
    out = []
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, lesson, subject, samples FROM goal_lessons "
            " WHERE user_id = %s AND scope = 'user' AND active AND promoted_at IS NULL "
            "   AND confidence >= %s AND samples >= %s LIMIT 3",
            (user_id, PROMOTE_ABOVE, MIN_SAMPLES_TO_TRUST)).fetchall()
    for r in rows:
        note = f"From Autopilot ({r['samples']} observations): {r['lesson']}"
        try:
            agent.append_memory(user_id, note)
            with db.connect() as conn:
                conn.execute("UPDATE goal_lessons SET promoted_at = now() WHERE id = %s",
                             (r["id"],))
                conn.commit()
            out.append(r["lesson"])
        except Exception:
            pass
    return out


# ── 5. the agent improving its own machinery ──────────────────────────────────
SELF_SYSTEM = (
    "You review a trading autopilot's own OPERATION, not its trades. You are given "
    "counted facts about how often it woke, how often that was wasted, what it cost, "
    "and which of its own conditions have never once fired. Say what it should change "
    "about how it runs: widen or tighten its cadence, delete a condition that never "
    "fires, replace repeated manual checks with a condition, build an analyst for a "
    "read it keeps redoing. Answer with {\"lessons\":[{\"topic\":\"cadence|cost\","
    "\"subject\":\"\",\"lesson\":\"one actionable sentence\",\"scope\":\"goal\"}], "
    "\"drop_watches\":[\"id\", ...]}. At most 2 lessons."
)


def review_self(goal, user_id) -> dict:
    """Look at how the goal is RUNNING and change it.

    A free-wake ratio near 100% means the cadence is too tight and nothing is being
    missed; near 0% means every wake found work, which usually means it is waking too
    rarely to keep up. The model reads the counts and says what to change.
    """
    import autopilot
    gid = goal["id"]
    r = self_review(gid)
    if not r["watches_never_fired"] and not (r.get("cost_per_action") and r["cost_per_action"] > 0.25):
        # Nothing the counts can point at. Asking a model anyway ran a paid call on every
        # new goal, with nothing to review, the moment it was approved.
        autopilot.journal(gid, "postmortem", "Reviewed how it is running: nothing to change",
                          {"operation": r}, tier=0)
        return {"operation": r, "lessons": [], "dropped_watches": []}

    out, usage, cost = autopilot._llm_json(
        user_id, SELF_SYSTEM, json.dumps({"operation": r}, default=str)[:6000], cheap=True)
    autopilot._charge(gid, cost, credits=(usage or {}).get("credits"))
    written = []
    for L in ((out or {}).get("lessons") or [])[:2]:
        if str(L.get("lesson") or "").strip():
            record(user_id, gid, str(L.get("topic") or "cadence")[:20], "",
                   str(L["lesson"]), confidence=0.35, source="self_review")
            written.append(L["lesson"])
    # The agent may retire its own dead conditions, but only ones that genuinely
    # never fired: it does not get to delete a watch that is doing its job.
    dropped = []
    cold = {w["id"] for w in r["watches_never_fired"]}
    for wid in ((out or {}).get("drop_watches") or [])[:5]:
        if str(wid) in cold:
            with db.connect() as conn:
                conn.execute("DELETE FROM goal_watches WHERE id = %s AND goal_id = %s",
                             (wid, gid))
                conn.commit()
            dropped.append(str(wid))
    autopilot.journal(gid, "postmortem", "Reviewed its own operation",
                      {"operation": r, "lessons": written, "dropped_watches": dropped},
                      tier=1, usage=usage, cost=cost)
    return {"operation": r, "lessons": written, "dropped_watches": dropped}


def _utc(dt):
    if dt is None:
        return datetime.now(timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _slim(s):
    return {k: v for k, v in (s or {}).items() if k != "by"}
