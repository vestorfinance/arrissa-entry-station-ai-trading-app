"""The loop that distrusts the loop.

Every other guarantee in Autopilot assumes its own code runs. This one assumes
it does not. It runs in its own thread, holds no state, imports almost nothing,
and its whole job is to notice a goal that has stopped making sense and do
something about it.

Why a separate loop at all: the failure being defended against is "the brain is
wedged". A check inside the brain cannot see that. So this is deliberately the
dumbest file in the feature, nothing here calls a model, nothing here trades,
and a bug in `autopilot.py` cannot take it down.

The subtle one is PROGRESS, not ticks. A goal can be perfectly healthy by every
mechanical measure: status live, wake times being written, no errors, and
still be achieving nothing, because it keeps deciding to sleep. Ticking is not
evidence of working, so `_no_progress` is the check that actually answers the
question the user cares about.
"""
import json
import threading
from datetime import datetime, timedelta, timezone

import db

TICK = 60
BOOT_DELAY = 70

OVERDUE_S = 15 * 60          # live, but its wake time came and went
NO_PROGRESS_H = 12           # live and ticking, but nothing has happened
MAX_ERRORS = 5               # reliably broken
MAX_RECOVERED_PER_H = 3      # crash loop

RUNNING = "('scheduled','live','thinking','needs_user')"

_stop = threading.Event()
_last_run = None
_last_error = None
_counts = {}


def _journal(conn, goal_id, note, detail=None):
    conn.execute(
        "INSERT INTO goal_journal (goal_id, kind, note, detail) "
        "VALUES (%s, 'watchdog', %s, %s)",
        (goal_id, str(note)[:400], json.dumps(detail or {}, default=str)))


def _pause(conn, goal_id, note):
    """Paused, and SAID. A silent pause is the failure dressed up as a state,
    the user believes the goal is running and it is not."""
    conn.execute(
        "UPDATE goals SET status = 'paused', next_wake_at = NULL, outcome_note = %s, "
        "updated_at = now() WHERE id = %s", (note[:2000], goal_id))
    _journal(conn, goal_id, note)


def _notify(goal_id, user_id, title, body):
    try:
        import autopilot_guard
        autopilot_guard.notify({"id": goal_id}, user_id, title, body)
    except Exception:
        pass


def _enforce_plans() -> list:
    """An account running more goals than its plan allows: pause the newest until it fits.

    Checking when a goal starts is not enough, because the plan can change under goals
    already running: moved down from Elite, or the subscription ended. The oldest keep
    going, because they are the ones the person has been relying on longest. Pausing
    closes nothing: stops and targets stay on the broker, and it is said out loud.

    If billing cannot answer, nothing happens. A database hiccup must never stop someone's
    live goals, so not knowing leaves them running until the next pass.
    """
    import billing
    acted = []
    with db.connect() as conn:
        users = conn.execute(f"SELECT DISTINCT user_id FROM goals WHERE status IN {RUNNING}").fetchall()
    for u in users:
        uid = u["user_id"]
        try:
            cap = billing.goal_limit(uid)
        except Exception as e:
            print(f"[autopilot/watchdog] plan unknown for {uid}, left alone: {e!r}", flush=True)
            continue
        with db.connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"goals:{uid}",))
            rows = conn.execute(
                f"SELECT id, title FROM goals WHERE user_id = %s AND status IN {RUNNING} "
                "ORDER BY COALESCE(approved_at, created_at), created_at, id", (uid,)).fetchall()
            extra = rows[max(cap, 0):]
            why = ("Your subscription is no longer active" if cap <= 0 else
                   f"Your plan allows {cap} goal{'s' if cap != 1 else ''} at once")
            for g in extra:
                _pause(conn, g["id"], f"{why}, so this goal was paused. Stops and targets on its "
                                      "open positions stay in place, but nothing is managing them.")
            conn.commit()
        for g in extra:
            _notify(g["id"], uid, "Autopilot paused a goal",
                    f"{why}, so \u201c{g['title']}\u201d was paused. Stops and targets on its open "
                    "positions stay in place, but nothing is managing them until you resume it.")
            acted.append(("plan_limit", str(g["id"])))
    return acted


def run_once() -> dict:
    """One pass. Every branch either fixes the goal or stops it and says why;
    none of them leave it as it was."""
    global _last_run
    acted = []

    # Separately caught: a failure here must not cost the checks below their pass.
    try:
        acted += _enforce_plans()
    except Exception as e:
        print(f"[autopilot/watchdog] plan check failed: {e!r}", flush=True)

    with db.connect() as conn:
        # 1. A worker died mid-step. The lease expired, so the goal is nobody's.
        #    Returned to live and woken now, rather than waiting for a lease that
        #    is never coming back.
        for r in conn.execute(
                "SELECT id, user_id, recovered FROM goals WHERE status = 'thinking' "
                "AND leased_until IS NOT NULL AND leased_until < now()").fetchall():
            conn.execute(
                "UPDATE goals SET status = 'live', next_wake_at = now(), "
                "wake_reason = 'watchdog', leased_until = NULL, lease_owner = NULL, "
                "recovered = recovered + 1, updated_at = now() WHERE id = %s", (r["id"],))
            _journal(conn, r["id"], "A worker stopped mid-step; the goal was recovered.")
            acted.append(("recovered", str(r["id"])))

        # 2. Live, but its wake came and went. Either the brain is wedged or this
        #    row was skipped. Either way the clock is the fallback, so make it tick.
        for r in conn.execute(
                "SELECT id, user_id, next_wake_at FROM goals WHERE status = 'live' "
                "AND next_wake_at < now() - make_interval(secs => %s)",
                (OVERDUE_S,)).fetchall():
            conn.execute(
                "UPDATE goals SET next_wake_at = now(), wake_reason = 'watchdog', "
                "updated_at = now() WHERE id = %s", (r["id"],))
            _journal(conn, r["id"], f"A look was overdue by more than {OVERDUE_S // 60} "
                                    f"minutes, so it was forced.", {"was_due": str(r["next_wake_at"])})
            acted.append(("overdue", str(r["id"])))
            print(f"[autopilot/watchdog] goal {r['id']} wake overdue: forced", flush=True)

        # 3. A live goal with no wake time at all. The schema's CHECK makes this
        #    impossible, so reaching it means the constraint is gone or the row
        #    was written around it. Treated as corruption, not as a nap.
        for r in conn.execute(
                "SELECT id, user_id FROM goals WHERE status IN ('live', 'thinking') "
                "AND next_wake_at IS NULL").fetchall():
            _pause(conn, r["id"], "This goal was live with no next wake time, which should "
                                  "not be possible. Paused rather than left asleep forever. "
                                  "Please report it.")
            acted.append(("no_wake", str(r["id"])))
            print(f"[autopilot/watchdog] CORRUPTION: goal {r['id']} live with no wake",
                  flush=True)
            _notify(r["id"], r["user_id"], "Autopilot paused",
                    "A goal was found with no scheduled wake and has been paused.")

        # 4. Reliably broken. Stop, and hand over the last error, never spin.
        for r in conn.execute(
                "SELECT id, user_id, consecutive_errors FROM goals "
                "WHERE status IN ('live', 'thinking') AND consecutive_errors >= %s",
                (MAX_ERRORS,)).fetchall():
            last = conn.execute(
                "SELECT note FROM goal_journal WHERE goal_id = %s AND kind = 'error' "
                "ORDER BY created_at DESC LIMIT 1", (r["id"],)).fetchone()
            why = (last or {}).get("note") or "repeated failures"
            _pause(conn, r["id"], f"Paused after {r['consecutive_errors']} failures in a row. "
                                  f"Last error: {why}")
            acted.append(("errors", str(r["id"])))
            _notify(r["id"], r["user_id"], "Autopilot paused", f"Last error: {why}")

        # 5. A crash loop. Recovering is fine; recovering repeatedly is not, and
        #    retrying it forever would just burn the account's credits.
        for r in conn.execute(
                "SELECT id, user_id, recovered FROM goals WHERE status IN ('live', 'thinking') "
                "AND recovered >= %s", (MAX_RECOVERED_PER_H,)).fetchall():
            n = conn.execute(
                "SELECT count(*) AS c FROM goal_journal WHERE goal_id = %s AND kind = 'watchdog' "
                "AND created_at > now() - interval '1 hour'", (r["id"],)).fetchone()["c"]
            if n >= MAX_RECOVERED_PER_H:
                _pause(conn, r["id"], f"Paused after recovering {n} times in an hour: "
                                      f"something is crashing rather than failing.")
                acted.append(("crash_loop", str(r["id"])))
                _notify(r["id"], r["user_id"], "Autopilot paused",
                        "A goal kept crashing mid-step and has been paused.")

        # 6. THE IMPORTANT ONE. Alive, ticking, and achieving nothing.
        #    Everything above checks the machinery; this checks the job. A goal
        #    that has written no plan, taken no action and sent no report in half
        #    a day is not working, however healthy it looks.
        for r in conn.execute(
                "SELECT id, user_id, last_progress_at, created_at, mode FROM goals "
                " WHERE status = 'live' "
                "   AND COALESCE(last_progress_at, created_at) < "
                "       now() - make_interval(hours => %s)", (NO_PROGRESS_H,)).fetchall():
            # Not an error, and not a pause: it may genuinely be a quiet week.
            # So it is forced to ASSESS, loudly enough to appear in the journal,
            # and the user is told once.
            conn.execute(
                "UPDATE goals SET next_wake_at = now(), wake_reason = 'watchdog-progress', "
                "last_progress_at = now(), updated_at = now() WHERE id = %s", (r["id"],))
            _journal(conn, r["id"],
                     f"No progress in {NO_PROGRESS_H} hours, so it was sent back to the desk.")
            acted.append(("no_progress", str(r["id"])))
            _notify(r["id"], r["user_id"], "Autopilot has been quiet",
                    f"Your goal has made no progress in {NO_PROGRESS_H} hours. It is being "
                    f"re-assessed now. If the market has been quiet this is expected.")

        # 7. Questions past their deadline, when the goal is not otherwise due.
        #    tier0 handles this on a wake; this is for a goal whose wake somehow
        #    is not coming.
        for r in conn.execute(
                "SELECT g.id FROM goals g JOIN goal_questions q ON q.goal_id = g.id "
                " WHERE g.status = 'needs_user' AND q.answered_at IS NULL "
                "   AND q.deadline < now() - interval '2 minutes'").fetchall():
            conn.execute(
                "UPDATE goals SET status = 'live', next_wake_at = now(), "
                "wake_reason = 'watchdog-question', updated_at = now() WHERE id = %s",
                (r["id"],))
            acted.append(("question_timeout", str(r["id"])))

        # 8. Past its horizon and still live: wake it to close out and report.
        for r in conn.execute(
                "SELECT id FROM goals WHERE status = 'live' AND horizon_end IS NOT NULL "
                "AND horizon_end < now() AND (next_wake_at IS NULL OR "
                "next_wake_at > now() + interval '5 minutes')").fetchall():
            conn.execute(
                "UPDATE goals SET next_wake_at = now(), wake_reason = 'horizon' "
                "WHERE id = %s", (r["id"],))
            acted.append(("horizon", str(r["id"])))

        # 9. Housekeeping: the dedupe tables grow forever otherwise, and both are
        #    only ever consulted about the recent past.
        conn.execute("DELETE FROM goal_watch_fired WHERE at < now() - interval '7 days'")
        conn.execute("DELETE FROM goal_wakes WHERE consumed_at IS NOT NULL "
                     "AND consumed_at < now() - interval '14 days'")
        conn.commit()

    _last_run = datetime.now(timezone.utc)
    return {"acted": acted}


def _loop():
    _stop.wait(BOOT_DELAY)
    while not _stop.is_set():
        global _last_error
        try:
            out = run_once()
            if out["acted"]:
                print(f"[autopilot/watchdog] {out['acted']}", flush=True)
            _last_error = None
        except Exception as e:
            _last_error = repr(e)[:300]
            print(f"[autopilot/watchdog] pass failed: {e!r}", flush=True)
        _stop.wait(TICK)


def start():
    _stop.clear()
    threading.Thread(target=_loop, name="autopilot-watchdog", daemon=True).start()
    print("[autopilot] watchdog started", flush=True)


def stop():
    _stop.set()


def status() -> dict:
    return {"running": not _stop.is_set(),
            "last_run": _last_run.isoformat() if _last_run else None,
            "last_error": _last_error, "tick_s": TICK,
            "checks": ["lease expiry", "overdue wake", "missing wake", "error streak",
                       "crash loop", "no progress", "question timeout", "horizon"]}
