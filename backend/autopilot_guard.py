"""The brake between a goal deciding something and it happening.

Autopilot is a language model with the trading tools, so the loss limit cannot live
in its prompt. "The system prompt told it not to" is not a control system. Every
limit the user approved is arithmetic that runs before the order does.

Where it sits
-------------
`agent.execute_tool` is the one place every tool call goes through, including the
concurrent ones and the ones an analysis flow makes on the goal's behalf. When a call
carries a goal in its ctx, `before()` runs first and can refuse. There is one way in.
Scheduling is the one thing that could have got round it, since a scheduled action
runs later with no goal attached, so a goal does not get to schedule anything: it has
watches and pending orders for that.

The limit is measured at the STOP
---------------------------------
The original check looked at realised plus floating. That only notices a loss after
it has happened: with a $150 limit a goal could open a trade risking $1,000, and the
limit would wake up once the money had gone. So what a new trade could lose is added
to what every open trade could lose at its own stop, and the order is refused if the
total passes the limit. That is the only reading under which "the most this can lose"
is a true sentence. (A gap through a stop can still lose more, and the plan says so.)

Attribution
-----------
An account has manual trades too, so every position is recorded in `goal_positions`
at placement and stamped with a tag in the order's comment. On MT5 that comment
round-trips onto the position, the resting order and the closing deal, so a crash
between placing and recording can be reconciled from the broker's side. Settlement
uses the broker's own figure for a closed position rather than inferring it from
balances, which on a mixed account is guesswork and cannot tell a stop from a target.
"""
import hashlib
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import db
import autopilot_paper as paper

# One claim per thread: a turn's tool calls run concurrently on a pool and share one
# ctx, so a slot on ctx would let two orders overwrite each other's idempotency key.
_local = threading.local()

OPENING_TOOLS = {"place_order", "pending_order"}
MANAGE_TOOLS = {"close", "break_even", "lock_profit", "delete_sltp", "modify_position",
                "cancel_orders"}
WRITE_TOOLS = OPENING_TOOLS | MANAGE_TOOLS
# Reads that should default to the goal's account, not whichever is active in the UI.
_ACCOUNT_READS = {"positions", "orders", "account_stats", "price", "candles", "symbol_info",
                  "list_symbols", "search_symbols", "history", "closed_trades", "risk_status",
                  "risk_plan", "auto_sltp", "calc_sltp"}

# A stale quote and a quiet market look identical from a price. Trading on the first
# is how an unattended system sells a gap it cannot see.
MAX_QUOTE_AGE_S = 90
NEWS_BEFORE_MIN, NEWS_AFTER_MIN = 10, 5
WEEKEND_CUTOFF_MIN = 15

# An analysis agent costs about as much as a sitting. Six in one go on a first sitting came
# to three times the model's own bill, on instruments it was nowhere near trading.
MAX_AGENT_RUNS_PER_SITTING = 3

# How long a read on an instrument stands. Past this it has to look again before trading.
READ_MINUTES = {"scalp": 45, "intraday": 120, "swing": 480, "position": 1440}


class Refused(dict):
    """Returned, not raised: it goes back to the model as a tool result so it can
    choose differently, which is the point of telling it the reason."""

    def __init__(self, code, reason, **extra):
        super().__init__(error=reason, refused_by="autopilot", code=code, **extra)


def _refuse(goal_id, name, args, code, reason, **extra):
    """A refused trade is a decision worth seeing. It answers "why did nothing open"
    in the one place somebody will look."""
    if name in OPENING_TOOLS:
        _journal(goal_id, "guard", f"Refused {_trade_words(args)}: {reason}",
                 {"code": code, "args": _trim(args)})
    return Refused(code, reason, **extra)


def tag_prefix(goal_id) -> str:
    return "AP-" + str(goal_id).replace("-", "")[:12]


def tag_for(goal_id, ctag="") -> str:
    """The stamp in the order's comment. 32 characters is the MT5 limit and a truncated
    tag matches nothing, so it fits: goal, then the decision."""
    return f"{tag_prefix(goal_id)}-{str(ctag)[:6]}" if ctag else tag_prefix(goal_id)


def decision_tag(goal_id, step, args) -> str:
    """An idempotency key for one decision.

    The likeliest real failure is not a runaway model, it is a timeout on an order that
    actually went through, where the retry opens a second position. A five-minute bucket
    keeps a retry on the same key while leaving a genuine later trade of the same size
    alone: without it, once a goal had bought 0.01 gold it could never do so again until
    its plan changed.
    """
    seed = json.dumps({
        "s": str(args.get("symbol") or "").upper(),
        "d": str(args.get("side") or ""),
        "v": round(float(args.get("volume") or 0), 4),
        "p": round(float(args.get("price") or 0), 6),
        "sl": round(float(args.get("sl") or 0), 6),
        "b": int(time.time() // 300),
        # Paper and real are different books. Without this the first real order after
        # going live was refused as a duplicate of the paper trade it replaced.
        "book": step,
    }, sort_keys=True)
    return hashlib.sha256(seed.encode()).hexdigest()[:20]


# ── the ledger ────────────────────────────────────────────────────────────────
def claim_decision(goal_id, client_tag) -> bool:
    """Reserve a decision before placing. False means it is already placed. The unique
    index on (goal_id, client_tag) is what stops two workers both winning it."""
    with db.connect() as conn:
        got = conn.execute(
            "INSERT INTO goal_positions (broker, account, position_id, goal_id, client_tag) "
            "VALUES ('', 0, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING position_id",
            (f"pending:{client_tag}", goal_id, client_tag)).fetchone()
        conn.commit()
    return bool(got)


def release_decision(goal_id, client_tag):
    with db.connect() as conn:
        conn.execute("DELETE FROM goal_positions WHERE goal_id = %s AND client_tag = %s "
                     "AND position_id = %s", (goal_id, client_tag, f"pending:{client_tag}"))
        conn.commit()


def _trader(goal):
    import trading_api
    return trading_api.trader(account=_account(goal) or None)


def _adopt(goal, row, baseline=True):
    """Bring a broker position into the ledger: one found carrying this goal's tag
    after a crash, or one the plan told it to run. `baseline` is the P/L it already
    had, so the goal is only credited or charged for what happens on its watch."""
    intent = {"symbol": row.get("instrument"),
              "side": "buy" if int(row.get("type") or 0) % 2 == 0 else "sell",
              "volume": row.get("volume"), "adopted": True,
              "baseline": float(row.get("profit") or 0) if baseline else 0.0}
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO goal_positions (broker, account, position_id, goal_id, intent) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            ("adopted", int(_account(goal) or 0), str(row.get("position_id")), goal["id"],
             json.dumps(intent, default=str)))
        conn.commit()


LIVE_PL_MAX_AGE_S = 120
_live_pl: dict = {}


def _remember_pl(goal_id, pl):
    """The last good read of a goal's money, for the goals list. The fast pass settles every
    goal holding something every few seconds, so the list can say what is running without a
    broker read of its own. Its card used to say 0.00 realised while a trade ran in profit,
    which read as nothing happening."""
    if isinstance(pl, dict) and pl.get("ok"):
        _live_pl[str(goal_id)] = {"floating": pl.get("floating"), "open": pl.get("open"),
                                  "at": time.monotonic()}


def live_pl(goal_id) -> dict | None:
    """What is running on a goal now, if it was read in the last two minutes."""
    r = _live_pl.get(str(goal_id))
    if r and time.monotonic() - r["at"] <= LIVE_PL_MAX_AGE_S:
        return r
    return None


def settle(goal, user_id) -> dict:
    """Reconcile the ledger against the broker (or the paper book) and return the
    goal's P/L, with its open rows. "I cannot see" and "there is nothing" must never
    resolve to the same number in a risk check, so a failed read says so."""
    import user_session
    goal_id = goal["id"]
    try:
        with user_session.as_user(user_id):
            t = _trader(goal)
            if paper.is_paper(goal):
                out = _tell_closed(goal, user_id, _settle_paper(goal, t))
            else:
                out = _tell_closed(goal, user_id, _settle_live(goal, t))
        _remember_pl(goal_id, out)
        return out
    except Exception as e:
        return {"ok": False, "error": f"could not read the account: {str(e)[:160]}",
                "realised": None, "floating": None, "total": None, "open": None,
                "rows": [], "working": [], "closed_now": []}


def _ledger_realised(goal_id, on_paper):
    """Paper and real money are never added together. A goal promoted from paper starts
    its real P/L and its loss limit from zero, whatever it made or lost on paper."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT realised, intent FROM goal_positions WHERE goal_id = %s "
            "AND position_id NOT LIKE 'pending:%%' AND realised IS NOT NULL "
            f"AND broker {'=' if on_paper else '<>'} 'paper'",
            (goal_id,)).fetchall()
    return sum(float(r["realised"]) - float((r["intent"] or {}).get("baseline") or 0)
               for r in rows)


def _settle_paper(goal, t) -> dict:
    s = paper.sweep(goal, t)
    floating = sum(float(r.get("profit") or 0) for r in s["open"])
    realised = _ledger_realised(goal["id"], True)
    return {"ok": True, "paper": True, "realised": round(realised, 2),
            "floating": round(floating, 2), "total": round(realised + floating, 2),
            "open": len(s["open"]), "rows": s["open"], "working": s["working"],
            "closed_now": s["closed_now"]}


FIGURE_GIVE_UP_DAYS = 14
_figure_tried: dict = {}


def _figure_due(goal_id, pid, closed_at) -> bool:
    """Is it time to ask the broker again for what a closed trade came to? At once, then on
    every pass for two minutes, every 30 seconds to two hours, then every ten minutes for two
    weeks. It used to stop asking after two hours, so a broker slow to show a close (an MT5
    server on a clock two hours ahead of UTC was exactly that late) left the trade at a dash
    on the Trades page for good, and out of Won, Lost and Net."""
    if closed_at is None:
        return True
    age = (datetime.now(timezone.utc) - closed_at).total_seconds()
    if age > FIGURE_GIVE_UP_DAYS * 86400:
        return False
    gap = 0 if age < 120 else 30 if age < 7200 else 600
    key = (str(goal_id), str(pid))
    last = _figure_tried.get(key)
    if last is not None and time.monotonic() - last < gap:
        return False
    if len(_figure_tried) > 5000:
        _figure_tried.clear()
    _figure_tried[key] = time.monotonic()
    return True


def _settle_live(goal, t, sweep=False) -> dict:
    """`sweep` is the catch-up for a goal that is no longer running: it records what its
    trades came to and nothing else. It adopts nothing (a stopped goal must not take on the
    user's own trades) and sends no notices."""
    goal_id = goal["id"]
    hard = (goal.get("plan") or {}).get("hard") or {}
    live = t.positions() or []
    orders = t.orders() or []
    by_id = {str(p.get("position_id")): p for p in live}
    order_ids = {str(o.get("ticket_id") or o.get("order_id")) for o in orders}

    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM goal_positions WHERE goal_id = %s AND position_id NOT LIKE 'pending:%%' "
            "AND broker <> 'paper'", (goal_id,)).fetchall()
    if _find_fills(goal, t, rows, by_id, order_ids):
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM goal_positions WHERE goal_id = %s AND position_id NOT LIKE 'pending:%%' "
                "AND broker <> 'paper'", (goal_id,)).fetchall()
    known = {str(r["position_id"]) for r in rows}

    # Anything carrying this goal's tag is this goal's, whatever the ledger missed.
    # And a goal told to run the whole account takes on whatever is open on it.
    prefix = tag_prefix(goal_id)
    adopted = False
    for pid, p in by_id.items():
        if sweep or pid in known:
            continue
        if str(p.get("comment") or "").startswith(prefix):
            _adopt(goal, p, baseline=False)
            adopted = True
        elif hard.get("manage_existing"):
            _adopt(goal, p, baseline=True)
            adopted = True
    if adopted:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM goal_positions WHERE goal_id = %s "
                "AND position_id NOT LIKE 'pending:%%' AND broker <> 'paper'", (goal_id,)).fetchall()

    floating, own, working, closed_now, unsettled = 0.0, [], [], [], 0
    for r in rows:
        pid = str(r["position_id"])
        intent = r["intent"] or {}
        if pid in by_id:
            p = by_id[pid]
            pl = (float(p.get("profit") or 0) + float(p.get("swap") or 0)
                  + float(p.get("commission") or 0) - float(intent.get("baseline") or 0))
            floating += pl
            # The stop it was opened with: R is measured against the risk actually
            # taken, not a stop that has since been moved to break-even.
            own.append({**p, "profit": round(pl, 2), "initial_sl": _num(intent.get("sl"))})
            # The stop and target as they stand now (moved stops included), so when it closes the
            # goal can be told whether its stop or its target took it.
            now_sl, now_tp = _num(p.get("sl")), _num(p.get("tp"))
            if (now_sl, now_tp) != (_num(intent.get("last_sl")), _num(intent.get("last_tp"))):
                with db.connect() as conn:
                    conn.execute("UPDATE goal_positions SET intent = intent || %s::jsonb "
                                 "WHERE goal_id = %s AND position_id = %s",
                                 (json.dumps({"last_sl": now_sl, "last_tp": now_tp}), goal_id, pid))
                    conn.commit()
            if r["closed_at"] is not None or intent.get("kind") == "pending":
                # A resting order that filled: same id, now a position.
                with db.connect() as conn:
                    conn.execute(
                        "UPDATE goal_positions SET closed_at = NULL, intent = %s "
                        "WHERE goal_id = %s AND position_id = %s",
                        (json.dumps({**intent, "kind": "market"}, default=str), goal_id, pid))
                    conn.commit()
                if intent.get("kind") == "pending" and not sweep:
                    _order_filled(goal, pid, intent)
            continue
        if pid in order_ids:
            o = next((x for x in orders if str(x.get("ticket_id") or x.get("order_id")) == pid), {})
            working.append(o)
            continue
        if r["realised"] is not None:
            continue
        # Not asked on every pass once it has waited a while, but never given up on early.
        if not _figure_due(goal_id, pid, r["closed_at"]):
            unsettled += 1
            continue
        got = _closed_figure(t, r)
        if got:
            _figure_tried.pop((str(goal_id), pid), None)
            got = {**got, "closed_by": _how_it_closed(goal_id, pid, intent, got)}
            closed_now.append({"position_id": pid, "profit": got.get("profit"),
                               "closed_by": got.get("closed_by"),
                               "symbol": intent.get("symbol")})
            with db.connect() as conn:
                # closed_by is NOT derivable from prices, and it is what makes "my
                # stops are too tight" a fact rather than a feeling.
                conn.execute(
                    "UPDATE goal_positions SET closed_at = COALESCE(closed_at, now()), "
                    "realised = %s, closed_by = %s WHERE goal_id = %s AND position_id = %s",
                    (float(got.get("profit") or 0), str(got.get("closed_by") or "")[:20],
                     goal_id, pid))
                conn.commit()
        elif intent.get("kind") == "pending":
            # Gone from the book. On a broker whose fills take a new number it may have FILLED:
            # _find_fills asks, and it is only called cancelled once a minute has gone by
            # without the broker naming a position for it.
            gone = _num(intent.get("gone_at"))
            if getattr(t, "filled_position", None) and (not gone or time.time() - gone < FILL_WAIT_S):
                if not gone:
                    with db.connect() as conn:
                        conn.execute("UPDATE goal_positions SET intent = intent || %s::jsonb "
                                     "WHERE goal_id = %s AND position_id = %s",
                                     (json.dumps({"gone_at": time.time()}), goal_id, pid))
                        conn.commit()
                continue
            # Never traded: cancelled or expired.
            with db.connect() as conn:
                conn.execute(
                    "UPDATE goal_positions SET closed_at = now(), realised = 0, closed_by = 'cancelled', "
                    "intent = intent || '{\"fill_checked\": true}'::jsonb "
                    "WHERE goal_id = %s AND position_id = %s", (goal_id, pid))
                conn.commit()
        else:
            # Gone, and the broker has not said what it came to yet. Flagged, because
            # silently treating that as zero would hide a loss from the limit.
            unsettled += 1
            with db.connect() as conn:
                conn.execute(
                    "UPDATE goal_positions SET closed_at = COALESCE(closed_at, now()) "
                    "WHERE goal_id = %s AND position_id = %s", (goal_id, pid))
                conn.commit()
    realised = _ledger_realised(goal_id, False)
    counts = {}
    for p in live:
        k = str(p.get("symbol") or p.get("instrument") or "").upper()
        counts[k] = counts.get(k, 0) + 1
    return {"ok": True, "paper": False, "realised": round(realised, 2),
            "floating": round(floating, 2), "total": round(realised + floating, 2),
            "open": len(own), "rows": own, "working": working, "closed_now": closed_now,
            "unsettled": unsettled, "symbol_counts": counts}


FILL_WAIT_S = 60          # how long a vanished order waits for its fill to be named
FILL_CHECK_EVERY_S = 10
_fill_checked: dict = {}


def _find_fills(goal, t, rows, by_id, order_ids) -> bool:
    """Resting orders gone from the book, on a broker that gives a filled order's position a
    number of its own (the Exness API does). Asked of the broker before an order is ever called
    cancelled, and once for an order already called cancelled before this existed.

    17 Dec 2026: a GBPUSD sell limit filled seven seconds after it was placed. The goal saw the
    order vanish, no position under its number, recorded it cancelled, placed it again, and held
    0.36 lots instead of 0.18; its Trades page showed both as cancelled and Made 0.00 while they
    ran. The ledger row now takes the position's number, so the goal holds, limits and reports it.
    True when the ledger changed."""
    fn = getattr(t, "filled_position", None)
    if not fn:
        return False
    goal_id, changed = goal["id"], False
    for r in rows:
        intent = r["intent"] or {}
        pid = str(r["position_id"])
        if intent.get("kind") != "pending" or pid in by_id or pid in order_ids or intent.get("fill_checked"):
            continue
        if r["closed_at"] is not None and r["closed_by"] != "cancelled":
            continue
        key = (str(goal_id), pid)
        if time.monotonic() - _fill_checked.get(key, -1e9) < FILL_CHECK_EVERY_S:
            continue
        _fill_checked[key] = time.monotonic()
        try:
            new = fn(pid, since_ms=int(r["opened_at"].timestamp() * 1000))
        except Exception as e:
            print(f"[autopilot] did order {pid} fill? {e!r}"[:300], flush=True)
            continue
        new = str(new) if new not in (None, "") else None
        with db.connect() as conn:
            if new and new != pid:
                taken = conn.execute("SELECT goal_id FROM goal_positions WHERE broker = %s AND account = %s "
                                     "AND position_id = %s", (r["broker"], r["account"], new)).fetchone()
                if taken and str(taken["goal_id"]) == str(goal_id):
                    # Already held under its own number (taken on by its tag): the order row goes.
                    conn.execute("DELETE FROM goal_positions WHERE goal_id = %s AND position_id = %s",
                                 (goal_id, pid))
                elif taken:
                    conn.execute("UPDATE goal_positions SET closed_at = COALESCE(closed_at, now()), realised = 0, "
                                 "closed_by = 'filled', intent = intent || %s::jsonb "
                                 "WHERE goal_id = %s AND position_id = %s",
                                 (json.dumps({"fill_checked": True, "filled_as": new}), goal_id, pid))
                else:
                    conn.execute("UPDATE goal_positions SET position_id = %s, closed_at = NULL, realised = NULL, "
                                 "closed_by = NULL, intent = intent || %s::jsonb "
                                 "WHERE goal_id = %s AND position_id = %s",
                                 (new, json.dumps({"order_id": pid, "fill_checked": True}), goal_id, pid))
                    _journal(goal_id, "report", f"Order {pid} filled as position {new}",
                             {"order_id": pid, "position_id": new, "symbol": intent.get("symbol")})
                changed = True
                _fill_checked.pop(key, None)
            elif r["closed_by"] == "cancelled":
                # Called cancelled before this check existed: asked once, and it really was.
                conn.execute("UPDATE goal_positions SET intent = intent || '{\"fill_checked\": true}'::jsonb "
                             "WHERE goal_id = %s AND position_id = %s", (goal_id, pid))
            conn.commit()
    return changed


def _how_it_closed(goal_id, pid, intent, got) -> str:
    """'sl', 'tp', 'agent' (the goal closed it) or 'other'. The broker's own answer first. When it
    has none, the goal's own close is in its journal, and a fill at the last stop or target seen
    for the position (within a hair of the price, for slippage) is that stop or target."""
    said = str(got.get("closed_by") or "")
    if said in ("sl", "tp"):
        return said
    try:
        with db.connect() as conn:
            mine = conn.execute("SELECT 1 FROM goal_journal WHERE goal_id = %s AND kind = 'act' AND note = %s "
                                "AND created_at > now() - interval '1 day' LIMIT 1",
                                (goal_id, f"Closed position {pid}")).fetchone()
        if mine:
            return "agent"
    except Exception:
        pass
    px = _num(got.get("close_price"))
    if px:
        tol = abs(px) * 0.0005
        sl = _num(intent.get("last_sl")) or _num(intent.get("sl"))
        tp = _num(intent.get("last_tp")) or _num(intent.get("tp"))
        if sl and abs(px - sl) <= tol:
            return "sl"
        if tp and abs(px - tp) <= tol:
            return "tp"
    return said or "other"


def _closed_figure(t, row):
    """What a closed position came to, from the broker. MT5 answers per position; a
    broker that cannot is asked for its closed trades instead."""
    pid = str(row["position_id"])
    since = row["opened_at"]
    since_ms = int(since.timestamp() * 1000) if since else None
    fn = getattr(t, "closed_position", None)
    if fn:
        try:
            got = fn(pid, since_ms)
            if got:
                return got
        except Exception as e:
            # Said in the log: a lookup that fails in silence looks exactly like a broker
            # that has not settled yet, and a trade sat at a dash with nothing to go on.
            print(f"[autopilot] closed result for {pid}: {e!r}"[:300], flush=True)
    try:
        # A day either side: some brokers stamp history in their own server time.
        rows = t.closed_trades(max(0, (since_ms or 0) - 86400000), int(time.time() * 1000) + 86400000,
                               limit=200)
        for x in (rows.get("trades") if isinstance(rows, dict) else rows) or []:
            if str(x.get("position_id")) == pid:
                why = str(x.get("close_reason") or x.get("reason") or "")
                return {"profit": x.get("profit"),
                        "closed_by": {"stop_loss": "sl", "take_profit": "tp"}.get(why, "other")}
    except Exception as e:
        print(f"[autopilot] closed trades for {pid}: {e!r}"[:300], flush=True)
    return None


CATCH_UP_S = 300
_caught_up_at = 0.0
_catch_up_failed: dict = {}


def catch_up(force=False) -> dict:
    """What the trades of goals no longer running came to.

    The fast pass and the looks only settle a RUNNING goal with something open. So a goal
    stopped with its trades left on the account, a goal Continuum ended the same way, and a
    goal that finished while the broker had not yet given its last figure were never asked
    again: their trades sat as open, or closed at a dash, on the Trades page for good, out
    of Won, Lost and Net, and out of the day's loss that Continuum counts.

    Every five minutes, on the money loop. Results only: nothing is adopted, nothing closed,
    no notices. An open trade is followed for 30 days after its goal ended, a missing figure
    for two weeks after the close."""
    global _caught_up_at
    if not force and time.monotonic() - _caught_up_at < CATCH_UP_S:
        return {}
    _caught_up_at = time.monotonic()
    import user_session
    with db.connect() as conn:
        goals = conn.execute(
            "SELECT g.* FROM goals g WHERE g.status NOT IN ('live', 'thinking') AND EXISTS ("
            "  SELECT 1 FROM goal_positions p WHERE p.goal_id = g.id "
            "  AND p.position_id NOT LIKE 'pending:%%' AND p.broker <> 'paper' AND ("
            "    (p.closed_at IS NULL AND g.updated_at > now() - interval '30 days') OR "
            "    (p.closed_at IS NOT NULL AND p.realised IS NULL "
            "     AND p.closed_at > now() - make_interval(days => %s))))",
            (FIGURE_GIVE_UP_DAYS,)).fetchall()
    out = {"goals": len(goals), "settled": 0, "failed": 0}
    for g in goals:
        gid = str(g["id"])
        last = _catch_up_failed.get(gid)
        if last is not None and time.monotonic() - last < 3600:
            continue            # an account that could not be read is tried again hourly
        try:
            with user_session.as_user(g["user_id"]):
                s = _settle_live(g, _trader(g), sweep=True)
            out["settled"] += len(s.get("closed_now") or [])
            _catch_up_failed.pop(gid, None)
        except Exception as e:
            _catch_up_failed[gid] = time.monotonic()
            out["failed"] += 1
            print(f"[autopilot] catch-up for goal {gid}: {e!r}"[:300], flush=True)
    return out


ENDED = ("succeeded", "failed", "aborted", "expired")
ANNOUNCE_S = 10
_announced_at = 0.0


def _end_words(r) -> tuple:
    """Title and sound for a goal that ended, from how it ended."""
    title = r["title"] or "Goal"
    outcome = str(r["outcome"] or r["status"] or "")
    if outcome == "succeeded":
        return f"Target reached: {title}", "notice"
    if outcome == "loss_cap":
        return f"Loss limit hit: {title}", "alert"
    if outcome == "expired" or r["status"] == "expired":
        return f"Time is up: {title}", "notice"
    if outcome == "failed" or r["status"] == "failed":
        return f"Goal ended: {title}", "alert"
    return f"Goal stopped: {title}", "notice"


def announce_ends(force=False) -> int:
    """Every goal that ends becomes a notification: a card if the app is open, and on the bell.

    One sweep for every way a goal ends (its target, its loss limit, its time, the model, the
    client, Continuum), so a way of ending added later is not missed. The UPDATE claims each
    goal once. Only goals ended in the last ten minutes, so the column arriving on an install
    does not announce its whole history. Every ten seconds, on the money loop."""
    global _announced_at
    if not force and time.monotonic() - _announced_at < ANNOUNCE_S:
        return 0
    _announced_at = time.monotonic()
    with db.connect() as conn:
        rows = conn.execute(
            "UPDATE goals SET end_noticed_at = now() WHERE end_noticed_at IS NULL AND status = ANY(%s) "
            "AND updated_at > now() - interval '10 minutes' "
            "RETURNING id, user_id, title, status, outcome, outcome_note, origin",
            (list(ENDED),)).fetchall()
        conn.commit()
    import market_alerts
    for r in rows:
        title, sound = _end_words(r)
        body = str(r["outcome_note"] or "").strip()
        if r["origin"] == "continuum" and not body.startswith("Continuum"):
            body = ("A Continuum goal. " + body).strip()
        try:
            market_alerts.notify_user(r["user_id"], f"goal-end:{r['id']}", "goal", title, body,
                                      url=f"/goals/{r['id']}", sound=sound)
        except Exception as e:
            print(f"[autopilot] could not announce the end of goal {r['id']}: {e!r}"[:300], flush=True)
    return len(rows)


def realised_today(goal_id, on_paper=False) -> float:
    with db.connect() as conn:
        r = conn.execute(
            "SELECT COALESCE(SUM(realised), 0) AS s FROM goal_positions "
            "WHERE goal_id = %s AND closed_at >= date_trunc('day', now()) "
            f"AND broker {'=' if on_paper else '<>'} 'paper'",
            (goal_id,)).fetchone()
    return float(r["s"] or 0)


def _account(goal):
    accts = ((goal.get("plan") or {}).get("hard") or {}).get("accounts") or []
    return str(accts[0]) if accts else ""


def _order_filled(goal, pid, intent):
    """A resting order just became a position. Whatever else is resting may no longer make sense,
    above all the other side of a breakout, so it looks now. Never in the way of settling."""
    try:
        import autopilot
        what = _trade_words(intent)
        autopilot.wake(goal["id"], "filled", {"what": what}, dedupe=f"filled:{pid}")
        tell(goal, goal.get("user_id"), "Autopilot's order filled", what)
    except Exception:
        pass


def _room_left(ctx, pl, room):
    """What the next trade may risk: the goal's room, less what this sitting has just placed that
    the broker's list does not show yet. Two orders in one breath both saw the whole room and
    could pass the limit together. The calculator and the check both use this, so a size the
    calculator gives is a size the check accepts."""
    best = (room or {}).get("max_next_trade_risk")
    placed = (ctx or {}).get("_placed_risk") or {}
    if best is not None and placed:
        seen = {str(r.get(k)) for r in [*(pl.get("rows") or []), *(pl.get("working") or [])]
                for k in ("ticket_id", "order_id", "position_id", "id") if r.get(k)}
        best = max(0.0, best - sum(v for pid, v in placed.items() if pid not in seen))
    return best


def _room_words(room, best) -> str:
    """How much of the loss limit is left, and what holds the rest, so "10.42 more" is never read as
    the whole budget: it is 226.42, with 216 of it at the stop of an order already working."""
    cap = (room or {}).get("loss_limit")
    one = (room or {}).get("per_trade_limit")
    if one is not None and best >= one - 0.005:
        return (f"one trade may risk at most {one:,.2f} ({(room or {}).get('per_trade_basis') or 'the per-trade limit'}"
                f"{f' of {cap:,.2f}' if cap and (room or {}).get('per_trade_basis') == 'a quarter of the loss limit' else ''})")
    if not cap or best >= cap:
        return f"this goal can only put {best:,.2f} more at risk"
    held = []
    at_stops = -float(room.get("open_at_stops") or 0)
    lost = -min(0.0, float(room.get("realised") or 0))
    if at_stops > 0.005:
        held.append(f"{at_stops:,.2f} at the stops of its open trades and working orders")
    if lost > 0.005:
        held.append(f"{lost:,.2f} already lost")
    unseen = float(room.get("max_next_trade_risk") or 0) - best
    if unseen > 0.005:
        held.append(f"{unseen:,.2f} in orders placed a moment ago")
    return (f"this goal's loss limit is {cap:,.2f}, of which {cap - best:,.2f} is already taken"
            f"{' (' + ', '.join(held) + ')' if held else ''}, so only {best:,.2f} more can be put at risk")


def _fit(t, sym, per_lot, best):
    """(lots that fit, smallest lot) for this much room at this stop: whole steps, rounded down."""
    ins = t.instrument(sym) or {}
    smallest = float(ins.get("volume_min") or 0.01)
    step = float(ins.get("volume_step") or smallest)
    fits = round(int(best / per_lot / step + 1e-9) * step, 8) if per_lot > 0 and step > 0 else 0.0
    return fits, smallest


def _size_for_goal(ctx, goal, args):
    """risk_plan inside a goal asks for the goal's room, never more, so the volume it answers with
    is one the order check will take. Remembered for `after`, which rounds it down to fit."""
    import user_session
    _local.rp_room = None
    try:
        with user_session.as_user(ctx.get("user_id")):
            t = _trader(goal)
            pl = settle(goal, ctx.get("user_id"))
            if not pl.get("ok"):
                return None
            best = _room_left(ctx, pl, risk_room(goal, pl, t))
    except Exception:
        return None
    if best is None:
        return None
    if best <= 0:
        return Refused("no_room", "This goal has no room left for another trade: its open positions and "
                                  "working orders already use its loss limit at their stops. Manage or "
                                  "cancel one first.")
    _local.rp_room = best
    if args.get("volume") is None:
        asked = _num(args.get("risk_money"))
        if not asked and _num(args.get("risk_pct")):
            try:
                with user_session.as_user(ctx.get("user_id")):
                    b = _trader(goal).balance() or {}
                asked = float(b.get("equity") or b.get("balance") or 0) * _num(args["risk_pct"]) / 100.0
            except Exception:
                asked = None
        if not asked:
            # Nothing presets how much a trade risks, so nothing here guesses it either.
            return Refused("say_risk", f"Say how much this trade should risk, as risk_money. It is your call "
                                       f"each time: {best:,.2f} of room is left in all, and every order you have "
                                       f"working or place now comes out of it. Weigh how sure you are, how many "
                                       f"more chances the time left gives you, and what is already won or lost.")
        args["risk_money"] = round(min(asked, best), 2)
        args.pop("risk_pct", None)
        _local.rp_cap = args["risk_money"]
    return None


def _on_instrument(goal_id, pid, args) -> dict:
    """What this goal now has on the instrument it just traded, so it sees it before its next
    order. Nothing is refused here: two trades on one instrument are often right. Two opened
    minutes apart the same way with the same stop and target are one trade split in two, and it
    is told so plainly, so it can tell a deliberate second trade from a repeat."""
    sym = str(args.get("symbol") or "").upper()
    with db.connect() as conn:
        rows = conn.execute("SELECT position_id, intent, opened_at FROM goal_positions WHERE goal_id = %s "
                            "AND closed_at IS NULL AND position_id NOT LIKE 'pending:%%' "
                            "AND upper(intent->>'symbol') = %s ORDER BY opened_at", (goal_id, sym)).fetchall()
    have = [{"id": str(r["position_id"]), "side": (r["intent"] or {}).get("side"),
             "volume": (r["intent"] or {}).get("volume"), "sl": (r["intent"] or {}).get("sl"),
             "tp": (r["intent"] or {}).get("tp"), "opened": str(r["opened_at"])[11:16]} for r in rows]
    out = {"on_this_instrument_now": have}
    buy = str(args.get("side") or "").startswith("buy")
    sl, tp = _num(args.get("sl")), _num(args.get("tp"))
    near = lambda a, b: a and b and abs(float(a) - float(b)) <= abs(float(b)) * 0.001  # noqa: E731
    twins = [r for r in rows if str(r["position_id"]) != str(pid)
             and str((r["intent"] or {}).get("side") or "").startswith("buy") == buy
             and near((r["intent"] or {}).get("sl"), sl) and near((r["intent"] or {}).get("tp"), tp)
             and (datetime.now(timezone.utc) - r["opened_at"]).total_seconds() < 15 * 60]
    if twins:
        out["same_idea_twice"] = (f"You now hold {sym} {'long' if buy else 'short'} more than once with the same stop and "
                                  f"target, opened minutes apart ({', '.join(str(r['position_id']) for r in twins)} and "
                                  f"{pid}). That is one trade split in two. If you meant one trade, close one; next "
                                  f"time place it once at the size you want.")
    return out


# With no per-trade limit set by the client, one trade may risk at most this share of the goal's
# loss limit. FX Scalp Active (18 Dec) put 1,108 of its 1,111.74 limit on one EURUSD sell at
# conviction 3 of 5: a single stop-out would have ended the goal. A quarter means four straight
# losers, not one, reach the limit. The client's own per-trade % replaces it.
ONE_TRADE_SHARE = 0.25


def risk_room(goal, pl, t) -> dict:
    """How much more this goal may put at risk, measured at the stops.

    Realised, plus what every open trade would come to at its own stop. A stop already
    past entry counts in the goal's favour, so protecting a trade frees up room to take
    the next one, which is how a trader actually thinks about it. One trade never takes
    more than the client's per-trade limit, or a quarter of the loss limit without one."""
    hard = (goal.get("plan") or {}).get("hard") or {}
    cap, day = _money(hard.get("max_loss_money")), _money(hard.get("daily_loss_stop_money"))
    at_stops, unbounded = 0.0, False
    for r in pl.get("rows") or []:
        sl, entry = _num(r.get("sl")), _num(r.get("open_price"))
        if not sl or not entry:
            unbounded = True
            continue
        try:
            d = 1.0 if int(r.get("type") or 0) % 2 == 0 else -1.0
            mpu = float(t.point_value(r.get("instrument"), float(r.get("volume")))["money_per_price_unit"])
            at_stops += (sl - entry) * d * mpu
        except Exception:
            unbounded = True
    for o in pl.get("working") or []:
        sl, price = _num(o.get("sl")), _num(o.get("price"))
        if sl and price:
            try:
                mpu = float(t.point_value(o.get("instrument"), float(o.get("volume")))["money_per_price_unit"])
                at_stops -= abs(price - sl) * mpu
            except Exception:
                pass
    realised = float(pl.get("realised") or 0)
    room = cap + realised + at_stops if cap else None
    day_room = day + realised_today(goal["id"], bool(pl.get("paper"))) + at_stops if day else None
    per_trade = None
    pct = _num(hard.get("max_risk_per_trade_pct"))
    try:
        if pct:
            b = t.balance() or {}
            per_trade = float(b.get("equity") or b.get("balance") or 0) * pct / 100.0
    except Exception:
        pass
    if per_trade is None and cap:
        per_trade = cap * ONE_TRADE_SHARE
    limits = [x for x in (room, day_room, per_trade) if x is not None]
    best = max(0.0, min(limits)) if limits else None
    return {"loss_limit": cap, "day_limit": day, "realised": round(realised, 2),
            "open_at_stops": round(at_stops, 2),
            "room": round(max(room, 0), 2) if room is not None else None,
            "day_room": round(max(day_room, 0), 2) if day_room is not None else None,
            "per_trade_limit": round(per_trade, 2) if per_trade is not None else None,
            "per_trade_basis": ("the client's per-trade limit" if pct else
                                "a quarter of the loss limit" if per_trade is not None else None),
            "max_next_trade_risk": round(best, 2) if best is not None else None,
            "open_position_without_stop": unbounded}


# ── the checks ────────────────────────────────────────────────────────────────
def before(ctx, name, args) -> dict | None:
    """Returns a dict to answer the call without running it (a refusal, or a paper
    fill), or None to let it through."""
    goal_id = ctx.get("goal_id")
    if not goal_id:
        return None
    _local.claim = None
    _local.note = None
    _local.sized = None
    _local.risk = None
    _local.rp_room = None
    _local.rp_cap = None
    # Not offered to a goal, and refused if a model invents the call anyway: a
    # scheduled action runs later with no goal attached, past every check below.
    if name == "schedule_action":
        return Refused("no_scheduling", "A goal cannot schedule actions. Use a watch to wake "
                                        "yourself at a level, or a pending order to act at one.")
    if str(name).startswith("autopilot_"):
        return Refused("not_for_goals", "A goal cannot act on goals.")
    if name == "calc_basket" and args.get("apply"):
        return Refused("no_basket_apply", "Set levels position by position with modify_position.")
    if str(name).startswith("analysis_"):
        ctx["_agent_runs"] = int(ctx.get("_agent_runs") or 0) + 1
        if ctx["_agent_runs"] > MAX_AGENT_RUNS_PER_SITTING:
            return Refused("agent_limit", f"You have run {MAX_AGENT_RUNS_PER_SITTING} analysis agents this "
                                          f"sitting. Pick the instruments you are closest to trading; "
                                          f"the rest can wait until they matter.")
    if name not in WRITE_TOOLS and name not in _ACCOUNT_READS:
        return None

    user_id = ctx.get("user_id")
    with db.connect() as conn:
        goal = conn.execute("SELECT * FROM goals WHERE id = %s", (goal_id,)).fetchone()
    if not goal:
        return Refused("no_goal", "This goal no longer exists.")
    acct = _account(goal)
    # A goal trades the account the user approved, not whichever one is active in the
    # interface right now, and not one the model names.
    if acct:
        given = args.get("account")
        if given not in (None, "") and str(given) != acct:
            return Refused("wrong_account", f"This goal only runs account {acct}.")
        args["account"] = acct

    if name not in WRITE_TOOLS:
        if name == "risk_plan":
            return _size_for_goal(ctx, goal, args)
        if name in ("positions", "orders") and paper.is_paper(goal):
            pl = settle(goal, user_id)
            key = "rows" if name == "positions" else "working"
            return {"paper": True, name: pl.get(key) or [],
                    "note": "Shadow mode: this is your paper book. Your real account is not "
                            "being traded by this goal."}
        return None

    if goal["status"] not in ("live", "thinking"):
        return Refused("not_live", f"This goal is {goal['status']}, so it cannot trade.")
    if name in MANAGE_TOOLS:
        return _before_manage(ctx, goal, name, args)
    return _before_open(ctx, goal, name, args)


def _before_manage(ctx, goal, name, args):
    """Closing and protecting are never blocked by the loss limit: a goal at its limit
    has more reason to manage what it holds, not less."""
    import user_session
    goal_id, user_id = goal["id"], ctx.get("user_id")
    hard = (goal["plan"] or {}).get("hard") or {}
    target = args.get("position_id") or args.get("ticket")
    with db.connect() as conn:
        mine = {str(x["position_id"]) for x in conn.execute(
            "SELECT position_id FROM goal_positions WHERE goal_id = %s AND closed_at IS NULL "
            "AND position_id NOT LIKE 'pending:%%'", (goal_id,)).fetchall()}
    # An instruction with no id means "all of them", or "all on this symbol", and on an
    # account with trades placed by hand that reaches those too.
    if target is None:
        return Refused("name_it", "Name the position_id. Acting on every position at once could "
                                  "reach trades that are not this goal's.")
    if str(target) not in mine and not hard.get("manage_existing"):
        return Refused("not_my_position", f"Position {target} was not opened by this goal, and "
                                          f"this goal only manages its own trades.")
    # Every position keeps a stop. It is what makes the limit real.
    if name == "delete_sltp":
        return Refused("keeps_levels", "A goal's position keeps its stop and its target. Move "
                                       "them with modify_position instead of removing them.")
    cur, rows, pl = None, [], {}
    # Cancelling an order that has already filled does nothing, and the goal believed it had.
    if name == "cancel_orders":
        try:
            with user_session.as_user(user_id):
                pl = settle(goal, user_id)
            held = next((r for r in pl.get("rows") or [] if str(r.get("position_id")) == str(target)), None)
        except Exception:
            held = None
        if held:
            return Refused("already_filled",
                           f"{target} is not a resting order any more: it filled and is an open "
                           f"{held.get('instrument')} position. Close it with close, or change it with "
                           f"modify_position.")
    if name in ("modify_position", "close"):
        try:
            with user_session.as_user(user_id):
                pl = settle(goal, user_id)
                rows = pl.get("rows") or []
                cur = next((r for r in rows if str(r.get("position_id")) == str(target)), None)
        except Exception:
            cur = None
        # It names the symbol as well as the id, and the two must agree. With five
        # positions open it sent GBPUSD's stop to the ETHUSD position and ETHUSD's target
        # to GBPUSD's; the broker refused both, but a close by the wrong id would not be.
        said = str(args.pop("symbol", "") or "").upper()
        if said and cur:
            actual = str(cur.get("instrument") or "").upper()
            if not (actual.startswith(said) or said.startswith(actual)):
                right = [str(r.get("position_id")) for r in rows
                         if str(r.get("instrument") or "").upper().startswith(said)
                         and str(r.get("position_id")) in mine]
                return Refused("wrong_position",
                               f"Position {target} is {actual}, not {said}."
                               + (f" Your {said} position{'s are' if len(right) > 1 else ' is'} "
                                  f"{', '.join(right)}." if right else f" This goal holds no {said}."))
    if name == "modify_position" and cur:
        # A level on the wrong side of the price is refused by the broker at best, and is
        # what a level meant for another instrument looks like.
        buy = int(cur.get("type") or 0) % 2 == 0
        px, side = _num(cur.get("current_price")), "buy" if buy else "sell"
        sl, tp = _num(args.get("sl")), _num(args.get("tp"))
        where = f"Position {target} is {cur.get('instrument')} {side}, now at {px}."
        if px and sl and (sl >= px if buy else sl <= px):
            return Refused("wrong_side", f"{where} A {side}'s stop goes {'below' if buy else 'above'} "
                                         f"the price; {sl} is not. Check the position and the level.")
        if px and tp and (tp <= px if buy else tp >= px):
            return Refused("wrong_side", f"{where} A {side}'s target goes {'above' if buy else 'below'} "
                                         f"the price; {tp} is not. Check the position and the level.")
        # The right side and still another instrument's number: GBPUSD at 1.34 was given a
        # stop of 2255, which the broker accepted, and the position had no stop at all.
        for lvl, what in ((sl, "stop"), (tp, "target")):
            if px and lvl and abs(lvl - px) / px > 0.3:
                return Refused("implausible_level",
                               f"{where} A {what} of {lvl} is {abs(lvl - px) / px * 100:,.0f}% from the "
                               f"price, which is not a level for this instrument. Check the position "
                               f"and the level.")
        # Managing is never blocked by the loss limit, but moving a stop further away is
        # taking more risk, and that is measured against it like any new trade.
        old = _num(cur.get("sl"))
        if sl and old and (sl < old if buy else sl > old):
            try:
                with user_session.as_user(user_id):
                    t = _trader(goal)
                    room = risk_room(goal, pl, t)
                    mpu = float(t.point_value(cur.get("instrument"), float(cur.get("volume")))
                                ["money_per_price_unit"])
                left = [x for x in (room.get("room"), room.get("day_room")) if x is not None]
                extra = abs(sl - old) * mpu
                if left and extra > min(left):
                    return Refused("past_limit",
                                   f"{where} Moving the stop from {old} to {sl} adds {extra:,.2f} of risk; "
                                   f"the goal has {min(left):,.2f} left before its loss limit.")
            except Exception:
                pass
        # Where the new stop sits against the price and the bars, in the result. It moved two
        # gold stops up one point, 4032 to 4033 with the price two away, "to reduce loss
        # risk", and both were taken within six minutes.
        if px and sl and sl != old:
            try:
                with user_session.as_user(user_id):
                    a = atr_of(goal, _trader(goal), cur.get("instrument"))
                gap = abs(px - sl)
                _local.note = (f"The stop is {gap:.5g} from the price ({px})"
                               + (f", {gap / a['value']:.2f} of the {a['timeframe']} ATR ({a['value']})"
                                  if a else "") + ".")
            except Exception:
                pass
    if name == "modify_position":
        # The broker call writes both levels, so a call naming only one would silently
        # wipe the other. Filled in from the position as it stands.
        if cur:
            # Sending target 0 takes the target off. At 14:02 and 17:41 it sent "target 0"
            # with stop changes, which left positions with no way out but the stop.
            if args.get("tp") not in (None, "") and not _num(args.get("tp")) and _num(cur.get("tp")):
                return Refused("keeps_target",
                               f"Position {target} has a target at {cur.get('tp')}, and target 0 "
                               f"would remove it. Leave tp out to keep it, or give a new price.")
            if args.get("sl") in (None, ""):
                args["sl"] = cur.get("sl") or 0
            if args.get("tp") in (None, ""):
                args["tp"] = cur.get("tp") or 0
        if not args.get("sl"):
            return Refused("keeps_stop", "A goal's position must keep a stop. Give the sl.")
        # The model "tightened" stops by re-sending the ones already set, and wrote that it
        # was protecting profit. Nothing would change, so nothing is sent, and it is told so.
        if cur and _num(args.get("sl")) == _num(cur.get("sl")) and \
                (_num(args.get("tp")) or None) == (_num(cur.get("tp")) or None):
            return {"ok": False, "unchanged": True,
                    "note": f"Nothing changed: the stop is already {cur.get('sl')} and the target "
                            f"{cur.get('tp') or 'none'}. Do not report this as managing the position."}

    if paper.is_paper(goal):
        if str(target).startswith("paper-"):
            with user_session.as_user(user_id):
                out = paper.manage(goal, _trader(goal), name, args)
            _journal(goal_id, "act", _action_words(name, args, out) + " (paper)",
                     {"args": _trim(args), "result": _trim(out), "shadow": True})
            _progress(goal_id)
            return out
        _journal(goal_id, "act", f"Would have run {name} on your position {target}",
                 {"args": _trim(args), "shadow": True})
        return {"ok": True, "shadow": True, "note": "Shadow mode: recorded, your real position "
                                                    "was not touched."}
    return None


def _before_open(ctx, goal, name, args):
    import user_session
    goal_id, user_id = goal["id"], ctx.get("user_id")
    plan = goal["plan"] or {}
    hard = plan.get("hard") or {}
    now = datetime.now(timezone.utc)

    if goal["horizon_end"] and now >= goal["horizon_end"]:
        return _refuse(goal_id, name, args, "horizon",
                       "This goal's time is up, so it can close positions but not open new ones.")

    with user_session.as_user(user_id):
        t = _trader(goal)
        pl = settle(goal, user_id)
        if not pl.get("ok"):
            return _refuse(goal_id, name, args, "unreadable",
                           "Could not read the account to check this goal's limits, so nothing "
                           "was sent.")
        cap = _money(hard.get("max_loss_money"))
        if cap and pl["total"] <= -abs(cap):
            _breach(goal, user_id, pl, cap)
            return Refused("loss_cap", f"This goal has reached its loss limit ({pl['total']:.2f} "
                                       f"against {-abs(cap):.2f}). It has been stopped.")
        target = _num(hard.get("target_money"))
        if target and pl["total"] >= target:
            return _refuse(goal_id, name, args, "target_hit",
                           f"The target of {target:.2f} is reached, so this goal is done: what is open "
                           f"is being closed to keep it and nothing new opens.")

        # What the instrument is. Everything below needs the broker's own name for it.
        import agent
        import autopilot_hunt as hunt
        import market_hours
        sym = str(agent._resolve_symbol(t, args.get("symbol")) or "").upper()
        if not sym:
            return _refuse(goal_id, name, args, "no_symbol", "No symbol given.")
        args["symbol"] = sym
        if not hunt.allowed(sym, hard):
            return _refuse(goal_id, name, args, "not_allowed_symbol",
                           f"{sym} is outside what this goal may trade.")

        if not hard.get("hold_over_weekend") and not market_hours.always_open(sym) \
                and market_hours.minutes_to_week_close() <= WEEKEND_CUTOFF_MIN:
            return _refuse(goal_id, name, args, "weekend",
                           "The market closes for the weekend within the hour and this goal "
                           "does not hold over it.")
        if not hard.get("trade_the_news"):
            ev = _news_block(sym)
            if ev:
                return _refuse(goal_id, name, args, "news",
                               f"{ev['event']} ({ev['currency']}) is due around now and this goal "
                               f"does not trade through high-impact releases.")

        # A trade rests on a read across everything the platform knows, not on a chart. This
        # does not decide anything: it refuses to let the model skip the thinking.
        read = ((goal.get("view") or {}).get("reads") or {}).get(sym)
        minutes = None
        if read:
            minutes = (now.timestamp() - float(read.get("at") or 0)) / 60
        if not read or minutes > read_ttl(goal):
            return _refuse(goal_id, name, args, "no_read",
                           f"You have no current read on {sym}"
                           + (f" (the last is {round(minutes)} minutes old)" if read else "")
                           + f". Run an analysis agent on {sym}, weigh it against market_intel and "
                             f"call record_read, then place this.")
        wanted = "long" if str(args.get("side") or "").startswith("buy") else "short"
        # Only a market order can contradict a read. A resting order trades only if price gets
        # there, and a neutral read has not picked a side, so orders either side of a range fit
        # it. This used to refuse both: a breakout could never be placed, and the model recorded
        # "short, conviction 4" then "long, conviction 4" two seconds apart to get round it.
        if name == "place_order" and read.get("direction") != wanted:
            return _refuse(goal_id, name, args, "against_read",
                           f"Your read on {sym} is {read.get('direction')} and this order is {wanted}. "
                           f"If your view has changed, record it first.")

        maxpos = hard.get("max_concurrent_positions")
        if maxpos and (pl.get("open") or 0) + len(pl.get("working") or []) >= int(maxpos):
            return _refuse(goal_id, name, args, "max_positions",
                           f"This goal already holds {maxpos} positions or orders, its limit.")

        # Every position carries a stop, and the limit is measured at it.
        side = str(args.get("side") or "")
        buy = side.startswith("buy")
        pending = name == "pending_order"
        entry = _num(args.get("price")) if pending else None
        if pending and not entry:
            return _refuse(goal_id, name, args, "no_price", "A pending order needs a price.")
        # A resting order priced where the market already is fills the moment it lands: it is a
        # market order the model believes is still waiting. A BTCUSD buy limit at the price did
        # exactly that, the goal "cancelled" it and placed it again, and held the trade twice.
        if pending:
            try:
                ask, bid = float(t.price(sym, "ask")), float(t.price(sym, "bid"))
            except Exception:
                ask = bid = None
            kind = side.replace("buy_", "").replace("sell_", "")
            now_px = ask if buy else bid
            fills_now = now_px is not None and (
                (buy and kind == "limit" and entry >= ask) or (buy and kind == "stop" and entry <= ask)
                or (not buy and kind == "limit" and entry <= bid) or (not buy and kind == "stop" and entry >= bid))
            if fills_now:
                better = "below" if (buy and kind == "limit") else "above" if buy else \
                         "above" if kind == "limit" else "below"
                return _refuse(goal_id, name, args, "fills_now",
                               f"{sym} is at {now_px} now. A {side.replace('_', ' ')} at {entry} is already "
                               f"reached, so it would fill at once (or be rejected), not rest. To get in now, use "
                               f"place_order. To wait for a price, put it {better} {now_px}.")
        args.pop("scale_in", None)
        if not pending and side not in ("buy", "sell"):
            return _refuse(goal_id, name, args, "bad_side", "side must be buy or sell.")
        if entry is None:
            entry = float(t.price(sym, "ask" if buy else "bid"))
        sl = _num(args.get("sl"))
        if not sl and _num(args.get("sl_points")):
            pt = t.point_size(sym)
            sl = entry - float(args["sl_points"]) * pt if buy else entry + float(args["sl_points"]) * pt
        if not sl:
            return _refuse(goal_id, name, args, "no_stop",
                           "An Autopilot trade must have a stop loss. Give sl as a price; "
                           "risk_plan or auto_sltp will work it out.")
        if (buy and sl >= entry) or (not buy and sl <= entry):
            return _refuse(goal_id, name, args, "bad_stop",
                           f"A {'long' if buy else 'short'} from {entry} cannot have its stop at {sl}.")
        # A long closes at the bid and a short at the ask. A stop inside the spread is hit the
        # moment the trade opens: that is a fact about the order, not a judgement about it.
        if not pending:
            try:
                other = float(t.price(sym, "bid" if buy else "ask"))
                if (buy and sl >= other) or (not buy and sl <= other):
                    return _refuse(goal_id, name, args, "stop_in_spread",
                                   f"{sym} is {t.price(sym, 'bid')} bid, {t.price(sym, 'ask')} ask. A "
                                   f"{'long' if buy else 'short'} closes at the {'bid' if buy else 'ask'}, so a "
                                   f"stop at {sl} is hit the moment it opens.")
            except Exception:
                pass
        # And a target. Two DE30 shorts and a BTCUSD short went out with a stop only, so
        # the only ways out were the stop or the goal's clock running out.
        tp = _num(args.get("tp"))
        if not tp and _num(args.get("tp_points")):
            pt = t.point_size(sym)
            tp = entry + float(args["tp_points"]) * pt if buy else entry - float(args["tp_points"]) * pt
        if not tp:
            return _refuse(goal_id, name, args, "no_target",
                           "An Autopilot trade must have a target. Give tp as a price, one this "
                           "trade can reach in the time the goal has left; risk_plan with rr "
                           "works it out from the stop.")
        if (buy and tp <= entry) or (not buy and tp >= entry):
            return _refuse(goal_id, name, args, "bad_target",
                           f"A {'long' if buy else 'short'} from {entry} cannot have its target at {tp}.")
        volume = _num(args.get("volume")) or 0.0
        if volume <= 0:
            return _refuse(goal_id, name, args, "no_volume", "No volume given.")
        volume, _adj = t._normalize_volume(sym, volume)
        args["volume"] = volume
        lot_value = float(t.point_value(sym, 1.0)["money_per_price_unit"])
        risk = abs(entry - sl) * lot_value * volume
        room = risk_room(goal, pl, t)
        if room.get("open_position_without_stop"):
            return _refuse(goal_id, name, args, "unbounded",
                           "An open position has no stop, so the limit cannot be measured. Put "
                           "a stop on it before opening anything else.")
        best = _room_left(ctx, pl, room)
        placed = ctx.get("_placed_risk") or {}
        if best is not None and risk > best * 1.02:
            per_lot = abs(entry - sl) * lot_value
            # Whole steps, rounded down. The hint used to round up: 0.0574 lots said "0.06 fits",
            # and 0.06 was refused as well.
            fits, smallest = _fit(t, sym, per_lot, best)
            if fits < smallest:
                kinds = {2: "buy limit", 3: "sell limit", 4: "buy stop", 5: "sell stop"}
                holders = [f"the {str(o.get('side') or '').replace('_', ' ') or kinds.get(int(_num(o.get('type')) or 0), 'order')} "
                           f"{o.get('instrument') or o.get('symbol')} {o.get('volume')} lots"
                           f"{' at ' + str(o.get('price')) if o.get('price') else ''} "
                           f"({o.get('ticket_id') or o.get('order_id') or o.get('id')})"
                           for o in pl.get("working") or []] + [f"order {k}, placed a moment ago" for k in placed
                                                                if k not in str(pl.get("working"))]
                taken = (f" The room is held by {', '.join(holders[:3])}. That order is in place and fine as it is. "
                         f"If you want this one as well, cancel it and place both again sized so that together "
                         f"they fit, for example half each; otherwise leave it." if holders else "")
                return _refuse(goal_id, name, args, "too_much_risk",
                               f"{volume} lots {sym} with a stop at {sl} risks {risk:.2f}, and {_room_words(room, best)}. "
                               f"Even {smallest} lots, the smallest {sym} "
                               f"allows, risks {smallest * per_lot:.2f} at this stop, so a closer stop or a "
                               f"different instrument is the only way to trade within the limit.{taken}",
                               max_risk=best, risk=round(risk, 2))
            # The stop and the trade are the model's. The size is arithmetic against the client's
            # limit, so it is taken down to what fits and said so, rather than losing the trade.
            _local.sized = (f"Sized down to {fits} lots: {volume} lots with a stop at {sl} would have risked "
                            f"{risk:.2f}, and {_room_words(room, best)}.")
            if volume and fits / volume < 0.5:
                # 1.93 lots of ETHUSD went out as 0.12, risking 14 for a 7 target, because another trade
                # had just taken the rest of the room. A trade that small may not be the one it meant.
                _local.sized += (f" That is {fits / volume:.0%} of the size you chose. If a trade this small is "
                                 f"not worth having, close it; next time size the trades of one sitting together.")
            volume, risk = fits, per_lot * fits
            args["volume"] = volume
        _local.risk = round(risk, 2)

        # The user's own rules, unchanged and underneath everything.
        if name == "place_order":
            try:
                import risk_gate
                g = risk_gate.check(user_id, _account(goal), sym, side, volume, sl=sl,
                                    tp=args.get("tp"))
                blocks = [i for i in (g.get("issues") or []) if i.get("severity") == "block"]
                if blocks:
                    return _refuse(goal_id, name, args, "risk_rules",
                                   f"{blocks[0].get('title')}: {blocks[0].get('reason')}",
                                   suggestion=g.get("suggestion"))
            except Exception:
                pass    # advice here; the limits above are the guarantee

        age = _quote_age(t, sym)
        if age is not None and age > MAX_QUOTE_AGE_S:
            return _refuse(goal_id, name, args, "stale_quote",
                           f"The last {sym} tick is {age:.0f}s old, too stale to trade on unattended.")

        # No resting order outlives the goal that placed it.
        if pending and goal["horizon_end"]:
            end_s = int(goal["horizon_end"].timestamp())
            want = int(_num(args.get("expires_at")) or end_s)
            args["expires_at"] = min(want, end_s)

        mode = hard.get("approval_mode") or "auto"
        thresh = float(hard.get("approval_threshold_lots") or 0)
        wants_yes = name in OPENING_TOOLS and (
            mode == "confirm_all" or (mode == "auto_below_size" and thresh and volume > thresh))

        ctag = decision_tag(goal_id, "paper" if paper.is_paper(goal) else "live", args)
        if paper.is_paper(goal):
            # Not asked in shadow: waking somebody at 03:00 to approve a trade that is not
            # happening teaches them to ignore the next one.
            try:
                out = paper.place(goal, t, name, args, _account(goal), ctag)
            except Exception as e:
                if "idx_goal_client_tag" in str(e):
                    return Refused("duplicate", "This exact trade was just placed. Not placing it twice.")
                return {"error": f"paper fill failed: {str(e)[:160]}"}
            out["would_need_approval"] = bool(wants_yes)
            tell(goal, user_id, "Autopilot opened a paper trade", _trade_words(args))
            _journal(goal_id, "act", f"{_trade_words(args)} (paper)",
                     {"args": _trim(args), "result": _trim(out), "shadow": True, "risk": round(risk, 2)})
            _progress(goal_id)
            return out

        if wants_yes and not _approved(goal_id, sym, side, volume):
            return _ask(goal, name, args, sym, side, volume, risk)

        if not claim_decision(goal_id, ctag):
            return Refused("duplicate", "This exact trade was just placed. Not placing it twice.",
                           client_tag=ctag)
        _local.claim = ctag
        args["tag"] = tag_for(goal_id, ctag)
        args["emergency"] = False       # the margin check is never skipped unattended
    return None


def read_ttl(goal) -> int:
    style = ((goal.get("plan") or {}).get("soft") or {}).get("style") or "intraday"
    return READ_MINUTES.get(style, 120)


def atr_of(goal, t, sym):
    """The instrument's ATR on the goal's entry timeframe: off the board when it is there,
    else from the broker's bars. {"value", "timeframe"} or None."""
    import autopilot_hunt as hunt
    style = ((goal.get("plan") or {}).get("soft") or {}).get("style") or "intraday"
    etf = hunt.STYLE_TF.get(style, hunt.STYLE_TF["intraday"])[0]
    tf = hunt.TF_NAME.get(etf, str(etf))
    sym = str(sym or "").upper()
    for b in (goal.get("view") or {}).get("board") or []:
        if str(b.get("symbol") or "").upper() == sym and _num(b.get("atr")):
            return {"value": float(b["atr"]), "timeframe": tf, "minutes": etf}
    try:
        a = hunt.atr((t.raw_candles(sym, etf, 40, "bid") or [])[:-1])
    except Exception:
        a = None
    return {"value": float(f"{a:.5g}"), "timeframe": tf, "minutes": etf} if a else None


def symbol_facts(goal, t, sym) -> dict:
    """What the desk knows about one instrument right now, put into the results of the calls
    a trade is built from. Facts only. A goal wrote a gold read "holding above 4036" with gold
    at 4032.9, five minutes after its two gold longs were stopped at 4033 and seconds after
    writing itself the lesson "stop taking buy trades on XAUUSD", then sized a 3-point stop
    at seven times its usual lots, because none of it was in front of it when it decided."""
    import autopilot_learn
    sym = str(sym or "").upper()
    out = {}
    try:
        out["price_now"] = {"bid": float(t.price(sym, "bid")), "ask": float(t.price(sym, "ask"))}
    except Exception:
        pass
    a = atr_of(goal, t, sym)
    if a:
        out["atr"] = a
    now = datetime.now(timezone.utc)
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT intent, realised, closed_by, closed_at FROM goal_positions WHERE goal_id = %s "
                "AND closed_at > now() - interval '2 hours' AND upper(intent->>'symbol') = %s "
                "ORDER BY closed_at DESC LIMIT 5", (goal["id"], sym)).fetchall()
        if rows:
            out["closed_here_last_2h"] = [
                {"side": (r["intent"] or {}).get("side"), "volume": (r["intent"] or {}).get("volume"),
                 "profit": float(r["realised"]) if r["realised"] is not None else None,
                 "closed_by": r["closed_by"],
                 "minutes_ago": round((now - r["closed_at"]).total_seconds() / 60)} for r in rows]
    except Exception:
        pass
    try:
        mine = [l["lesson"] for l in autopilot_learn.lessons_for(goal["id"], goal["user_id"])
                if _mentions(f"{l.get('about') or ''} {l.get('lesson') or ''}", sym)]
        if mine:
            out["your_lessons_on_it"] = mine
    except Exception:
        pass
    return out


def _fit_result(ctx, goal_id, result, room, cap=None):
    """The calculator's volume, taken down to what fits the goal's room in whole steps, and said
    plainly, so the model places a size that will not be refused for size."""
    import user_session
    if room is None:
        return result
    per_lot_mpu = _num((result.get("per_lot") or {}).get("money_per_price_unit"))
    dist = _num((result.get("sl") or {}).get("distance_price"))
    vol = _num(result.get("volume"))
    if not per_lot_mpu or not dist or vol is None:
        return result
    per_lot = per_lot_mpu * dist
    with db.connect() as conn:
        goal = conn.execute("SELECT * FROM goals WHERE id = %s", (goal_id,)).fetchone()
    with user_session.as_user(ctx.get("user_id")):
        # Down to what it asked to risk, as well as to the room: rounding to the nearest step
        # quietly risked more than it chose.
        fits, smallest = _fit(_trader(goal), str(result.get("symbol") or ""), per_lot, min(room, cap or room))
    if fits < smallest:
        return {**result, "fits_the_goal": False, "goal_room": round(room, 2),
                "use_volume": None,
                "error": (f"No size fits: even {smallest} lots risks {smallest * per_lot:,.2f} at this stop, "
                          f"and this goal has {room:,.2f} of room. Use a closer stop or another instrument.")}
    if vol > fits + 1e-9 or vol <= 0:
        vol = fits
        result = {**result, "volume": vol, "risk": {**(result.get("risk") or {}), "money": round(per_lot * vol, 2)}}
    used = per_lot * vol
    left = max(0.0, room - used)
    # Two sizings in one sitting each saw the whole room: BTCUSD came back at 216 of 226 and ETHUSD
    # at 226, and whichever went second was cut to scraps. What it has already sized here and not
    # yet placed is named, with the sum, so it can split the room on purpose.
    sym = str(result.get("symbol") or "").upper()
    planned = ctx.setdefault("_planned_risk", {}) if isinstance(ctx, dict) else {}
    others = {k: v for k, v in planned.items() if k != sym}
    planned[sym] = round(used, 2)
    together = ""
    if others and used + sum(others.values()) > room * 1.02:
        total = used + sum(others.values())
        together = (f" In this sitting you have also sized {', '.join(f'{k} to risk {v:,.2f}' for k, v in others.items())}, "
                    f"not placed yet. Together that is {total:,.2f} against {room:,.2f} of room, so placed as they are, "
                    f"whichever goes second is cut down to what is left. If you mean to place them all, ask again for "
                    f"each so they add up to at most {room:,.2f}, for example {room / (len(others) + 1):,.2f} each, "
                    f"or choose the one you want most.")
    # It said "will not be refused for size" to both sides of a breakout, each sized to the whole
    # room. True for one order alone, false for two, and the second was refused. Said plainly now.
    share = ("" if left > room * 0.25 else
             f" That is all but {left:,.2f} of the room. Any other order you place now, the other side of a "
             f"breakout included, shares the same {room:,.2f}: size them together so they fit, for example "
             f"half each, or this one alone takes it.")
    return {**result, "fits_the_goal": True, "goal_room": round(room, 2), "use_volume": vol,
            "room_left_after": round(left, 2),
            "note_on_size": (f"Use volume {vol}. On its own it risks {used:,.2f} of the {room:,.2f} this goal has "
                             f"room for, so it fits.{together or share}")}


def _risk_plan_facts(ctx, goal_id, args, result):
    """risk_plan sizes from whatever entry it is handed. Handed 4036 with gold at 4032.9, it
    sized a 3-point stop that a market order could not carry, at 0.35 lots against the 0.03
    and 0.05 before it. What that stop is at the market, and against the bars, goes first."""
    import user_session
    try:
        with db.connect() as conn:
            goal = conn.execute("SELECT * FROM goals WHERE id = %s", (goal_id,)).fetchone()
        sym = str(result.get("symbol") or args.get("symbol") or "").upper()
        with user_session.as_user(ctx.get("user_id")):
            facts = symbol_facts(goal, _trader(goal), sym)
    except Exception:
        return result
    buy = result.get("side") == "buy"
    px = (facts.get("price_now") or {}).get("ask" if buy else "bid")
    entry = _num(result.get("entry"))
    sl = _num((result.get("sl") or {}).get("price"))
    mpu = _num(result.get("money_per_price_unit"))
    words = []
    if px and _num(args.get("entry")) is None:
        words.append(f"Sized from the market price {px}. For a resting order, ask again with entry set to "
                     f"the order's price: the distance to the stop is what sets the size.")
    if px and entry and abs(entry - px) > 1e-9 and _num(args.get("entry")) is not None:
        words.append(f"This was sized from entry {entry}; a market order fills at {px} now.")
        if sl and (sl >= px if buy else sl <= px):
            words.append(f"At {px} the stop {sl} is on the wrong side of the price, so a market "
                         f"order with it would be refused.")
        elif sl and mpu:
            words.append(f"At {px} this stop is {abs(px - sl):.5g} away and risks "
                         f"{abs(px - sl) * mpu:,.2f}, not {abs(entry - sl) * mpu:,.2f}.")
    spread = None
    try:
        spread = float(facts["price_now"]["ask"]) - float(facts["price_now"]["bid"])
    except Exception:
        pass
    if sl and entry and spread and spread > 0:
        words.append(f"The spread is {spread:.5g}, so the stop is {abs(entry - sl) / spread:.1f} spreads from entry.")
    a = facts.get("atr") or {}
    if sl and entry and a.get("value"):
        d = abs(entry - sl)
        words.append(f"The stop is {d:.5g} from entry, {d / a['value']:.2f} of the {a['timeframe']} "
                     f"ATR ({a['value']}).")
    # The target against the clock. A BTCUSD short went out with its target at 58000, 23%
    # below the price, on a goal with five hours left: a target in name only.
    tp = _num((result.get("tp") or {}).get("price"))
    end = goal.get("horizon_end")
    if tp and entry and a.get("value"):
        d = abs(tp - entry)
        line = f"The target is {d:.5g} from entry, {d / a['value']:.1f} of the {a['timeframe']} ATR"
        if end:
            mins = max(0.0, (end - datetime.now(timezone.utc)).total_seconds() / 60)
            line += (f", with {mins / 60:.1f} hours left in the goal (about "
                     f"{int(mins // (a.get('minutes') or 15))} {a['timeframe']} bars)")
        words.append(line + ".")
    elif entry and not tp:
        words.append("No target given: an Autopilot trade needs one, so add tp or rr.")
    if words:
        facts["in_words"] = " ".join(words)
    # First, so a long result cut short for the model never cuts these.
    return {"at_the_desk": facts, **result}


def _mentions(about, symbol) -> bool:
    """Does an analysis request name this instrument, in the broker's name or a common one?"""
    import agent
    text, sym = str(about or "").upper(), str(symbol or "").upper()
    if sym and sym in text:
        return True
    for word, terms in agent.SYMBOL_ALIASES.items():
        if word in text and any(term in sym for term in terms):
            return True
    return False


def has_analysis(goal, symbol) -> bool:
    now = time.time()
    ttl = read_ttl(goal) * 60
    return any(now - float(a.get("at") or 0) <= ttl and _mentions(a.get("about"), symbol)
               for a in (goal.get("view") or {}).get("analysis") or [])


def _note_analysis(goal_id, name, args, result):
    """Remember that an analysis agent ran and on what, so a read can be checked against it
    and the model can see not to pay for the same run twice."""
    about = " ".join(str(v) for v in (args or {}).values() if isinstance(v, (str, int, float)))
    entry = {"tool": name, "about": about[:160], "at": time.time()}
    if not isinstance(result, dict) or result.get("error") or not result.get("response"):
        entry["failed"] = True
    try:
        with db.connect() as conn:
            conn.execute(
                "UPDATE goals SET view = COALESCE(view, '{}'::jsonb) || jsonb_build_object('analysis', "
                "(CASE WHEN jsonb_array_length(COALESCE(view->'analysis', '[]'::jsonb)) >= 20 "
                "THEN (view->'analysis') - 0 ELSE COALESCE(view->'analysis', '[]'::jsonb) END) "
                "|| %s::jsonb) WHERE id = %s", (json.dumps([entry]), goal_id))
            conn.commit()
    except Exception:
        pass


def after(ctx, name, args, result):
    """Record what actually happened."""
    goal_id = ctx.get("goal_id")
    if goal_id and str(name).startswith("analysis_"):
        _note_analysis(goal_id, name, args, result)
        return result
    if goal_id and name == "risk_plan" and isinstance(result, dict) and not result.get("error"):
        room, _local.rp_room = getattr(_local, "rp_room", None), None
        cap, _local.rp_cap = getattr(_local, "rp_cap", None), None
        try:
            result = _fit_result(ctx, goal_id, result, room, cap)
        except Exception:
            pass
        return _risk_plan_facts(ctx, goal_id, args, result)
    if not goal_id or name not in WRITE_TOOLS:
        return result
    ctag = getattr(_local, "claim", None)
    _local.claim = None
    note, _local.note = getattr(_local, "note", None), None
    sized, _local.sized = getattr(_local, "sized", None), None
    took, _local.risk = getattr(_local, "risk", None), None
    failed = not isinstance(result, dict) or result.get("error")
    if note and not failed and name == "modify_position":
        result = {**result, "stop_now": note}

    if name in OPENING_TOOLS and ctag:
        pid = None
        if not failed:
            order = result.get("order") or result
            pid = order.get("position_id") or order.get("ticket_id")
        else:
            # The dangerous case: an error back, but did the order go out? The stamp
            # says. Only a confirmed miss releases the key for a retry.
            pid = _find_by_tag(ctx, tag_for(goal_id, ctag), args.get("account"))
            if pid:
                failed = False
        if pid:
            _record_open(ctx, goal_id, ctag, pid, name, args)
            ctx.setdefault("_placed_risk", {})[str(pid)] = float(took or 0)
            (ctx.get("_planned_risk") or {}).pop(str(args.get("symbol") or "").upper(), None)
            try:
                result = {**result, **_on_instrument(goal_id, pid, args)} if isinstance(result, dict) else result
            except Exception:
                pass
            if sized:
                result = {**result, "sized_down": sized} if isinstance(result, dict) else result
                _journal(goal_id, "assess", sized, {"args": _trim(args)})
            tell({"id": goal_id}, ctx.get("user_id"), "Autopilot placed an order" if name == "pending_order"
                 else "Autopilot opened a trade", _trade_words(args))
        else:
            release_decision(goal_id, ctag)

    note = (_trade_words(args) if name in OPENING_TOOLS else _action_words(name, args, result))
    _journal(goal_id, "error" if failed else "act",
             (f"{note}, but the broker said: {str(result.get('error'))[:160]}"
              if failed and isinstance(result, dict) else note),
             {"args": _trim(args), "result": _trim(result if isinstance(result, dict) else {})})
    if not failed:
        _progress(goal_id)
    return result


def _record_open(ctx, goal_id, ctag, pid, name, args):
    import trading_api
    broker = ""
    try:
        broker = trading_api.resolve_broker(ctx.get("user_id"), args.get("account")) or ""
    except Exception:
        pass
    intent = {**_trim(args), "kind": "pending" if name == "pending_order" else "market"}
    with db.connect() as conn:
        conn.execute(
            "UPDATE goal_positions SET position_id = %s, broker = %s, account = %s, intent = %s "
            "WHERE goal_id = %s AND client_tag = %s",
            (str(pid), str(broker), int(_num(args.get("account")) or 0),
             json.dumps(intent, default=str), goal_id, ctag))
        conn.commit()


def _find_by_tag(ctx, tag, account):
    import trading_api
    import user_session
    try:
        with user_session.as_user(ctx.get("user_id")):
            t = trading_api.trader(account=account)
            for p in t.positions() or []:
                if str(p.get("comment") or "").startswith(tag):
                    return p.get("position_id")
            for o in t.orders() or []:
                if str(o.get("comment") or "").startswith(tag):
                    return o.get("ticket_id") or o.get("order_id")
    except Exception:
        pass
    return None


def _trade_words(args) -> str:
    side = str(args.get("side") or "trade").replace("_", " ")
    bits = [f"{side.capitalize()} {args.get('volume')} {args.get('symbol')}"]
    if args.get("price"):
        bits.append(f"at {args['price']}")
    if args.get("sl"):
        bits.append(f"stop {args['sl']}")
    if args.get("tp"):
        bits.append(f"target {args['tp']}")
    return ", ".join(bits)


def _action_words(name, args, result) -> str:
    pid = args.get("position_id") or args.get("ticket") or ""
    if name == "close":
        return f"Closed position {pid}"
    if name == "break_even":
        return f"Moved position {pid} to break-even"
    if name == "lock_profit":
        return f"Locked {args.get('percent')}% of the profit on position {pid}"
    if name == "modify_position":
        return f"Set position {pid} to stop {args.get('sl')}, target {args.get('tp')}"
    if name == "cancel_orders":
        return f"Cancelled order {pid}"
    if name == "delete_sltp":
        return f"Removed the target on position {pid}"
    return name


def _news_block(symbol):
    """A high-impact release touching this instrument, about now."""
    s = str(symbol).upper()
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT event, currency, instruments FROM calendar_events "
                "WHERE lower(impact) = 'high' AND event_time BETWEEN "
                "now() - make_interval(mins => %s) AND now() + make_interval(mins => %s) "
                "ORDER BY event_time LIMIT 10", (NEWS_AFTER_MIN, NEWS_BEFORE_MIN)).fetchall()
    except Exception:
        return None
    for r in rows:
        ins = [str(i).upper() for i in (r["instruments"] or [])]
        if s in ins or (r["currency"] and str(r["currency"]).upper() in s):
            return dict(r)
    return None


def _progress(goal_id):
    with db.connect() as conn:
        conn.execute("UPDATE goals SET last_progress_at = now() WHERE id = %s", (goal_id,))
        conn.commit()


# ── reactions ─────────────────────────────────────────────────────────────────
def flatten(goal, user_id, closed_by="other", positions=True) -> dict:
    """Close what THIS GOAL owns and cancel its resting orders. Only that.

    Stop, cancel and a limit breach all used to send a bare `close` for the account,
    which closes every position on it, including trades the user placed by hand."""
    import user_session
    out = {"closed": [], "cancelled": [], "errors": []}
    try:
        with user_session.as_user(user_id):
            t = _trader(goal)
            if paper.is_paper(goal):
                if positions:
                    out["closed"] = paper.close_all(goal, t, closed_by)
                return out
            pl = settle(goal, user_id)
            for o in pl.get("working") or []:
                tid = o.get("ticket_id") or o.get("order_id")
                try:
                    t.cancel_orders(ticket=tid)
                    out["cancelled"].append(tid)
                except Exception as e:
                    out["errors"].append(f"order {tid}: {str(e)[:120]}")
            if positions:
                for r in pl.get("rows") or []:
                    pid = r.get("position_id")
                    try:
                        t.close(position_id=pid)
                        out["closed"].append({"position_id": pid, "symbol": r.get("instrument"),
                                              "profit": r.get("profit")})
                    except Exception as e:
                        out["errors"].append(f"position {pid}: {str(e)[:120]}")
    except Exception as e:
        out["errors"].append(str(e)[:200])
    return out


def _breach(goal, user_id, pl, cap, extra=""):
    """The limit is gone. Stop, and do what the plan said to do with the positions. A
    resting order is cancelled either way: a goal at its limit must not be able to open
    new risk an hour later."""
    hard = (goal["plan"] or {}).get("hard") or {}
    action = (hard.get("on_breach") or "freeze").lower()
    res = flatten(goal, user_id, "other", positions=action == "flatten")
    held = pl.get("open") or pl.get("working")
    note = (f"Loss limit reached: {pl['total']:.2f} against a floor of {-abs(cap):.2f}.{extra}"
            + (f" Positions were {'closed' if action == 'flatten' else 'left to their stops'}." if held else ""))
    if res["errors"]:
        note += " Some could not be actioned: " + "; ".join(res["errors"])[:200]
    with db.connect() as conn:
        conn.execute(
            "UPDATE goals SET status = 'aborted', outcome = 'loss_cap', outcome_note = %s, "
            "next_wake_at = NULL, updated_at = now() WHERE id = %s", (note, goal["id"]))
        conn.commit()
    _journal(goal["id"], "guard", note, {"pl": _slim_pl(pl), "cap": cap, "action": action})
    notify(goal, user_id, "Autopilot stopped", note)


TARGET_RETRY_S = 30            # a target close the broker refused is tried again after this
_target_failed_at: dict = {}


def fast_pass() -> dict:
    """The loss limit AND the target, every few seconds, for every goal holding something
    (a position or a resting order). Runs on its own loop so it does not depend on a model
    turn finishing or on the goal's next look, which can be many minutes away. On a paper
    book this is also what takes out stops and targets on time.

    The target used to be checked only in the look, so a goal could sit past its target
    with everything still open until it next woke: the client watched trades reach the
    number and stay open. Now it closes out within seconds of the total getting there."""
    import autopilot
    with db.connect() as conn:
        goals = conn.execute(
            "SELECT g.* FROM goals g WHERE g.status IN ('live', 'thinking') AND EXISTS ("
            "  SELECT 1 FROM goal_positions p WHERE p.goal_id = g.id AND p.closed_at IS NULL "
            "  AND p.position_id NOT LIKE 'pending:%%')").fetchall()
    out, reached = [], []
    for g in goals:
        # One goal's trouble never stops the check for the others.
        try:
            gid = str(g["id"])
            pl = settle(g, g["user_id"])
            if not pl.get("ok"):
                continue
            cap = _money(((g["plan"] or {}).get("hard") or {}).get("max_loss_money"))
            p_ace = autopilot.pace(g, pl, {})
            if cap and pl["total"] <= -abs(cap):
                _breach(g, g["user_id"], pl, cap)
                out.append(gid)
            elif p_ace.get("reached"):
                last = _target_failed_at.get(gid)
                if last and time.monotonic() - last < TARGET_RETRY_S:
                    continue
                res = autopilot._target_close(g, pl, p_ace)
                if res.get("stopped"):
                    _target_failed_at.pop(gid, None)
                    reached.append(gid)
                else:
                    _target_failed_at[gid] = time.monotonic()
            elif pl.get("closed_now"):
                with db.connect() as conn:
                    conn.execute("UPDATE goals SET next_wake_at = now() WHERE id = %s "
                                 "AND status = 'live'", (g["id"],))
                    conn.commit()
        except Exception as e:
            print(f"[autopilot] fast pass failed for goal {g.get('id')}: {e!r}", flush=True)
    return {"checked": len(goals), "breached": out, "target_reached": reached}


def _approved(goal_id, symbol, side, volume) -> bool:
    """Has the user said yes to this trade? Consumed on use. Without this the question
    could never be answered: the retry after "approve" simply asked again, so a goal on
    any approval setting could not place a single trade that needed one."""
    with db.connect() as conn:
        r = conn.execute(
            "SELECT id, payload FROM goal_questions WHERE goal_id = %s AND used_at IS NULL "
            "AND payload IS NOT NULL AND lower(answer) LIKE 'approve%%' AND by_default = FALSE "
            "AND answered_at > now() - interval '20 minutes' "
            "AND payload->>'symbol' = %s AND payload->>'side' = %s "
            "ORDER BY answered_at DESC LIMIT 1", (goal_id, symbol, side)).fetchone()
        if not r or float((r["payload"] or {}).get("volume") or 0) < float(volume):
            return False
        conn.execute("UPDATE goal_questions SET used_at = now() WHERE id = %s", (r["id"],))
        conn.commit()
    return True


def _ask(goal, name, args, symbol, side, volume, risk):
    """Hand one decision back. Everything else carries on: a question about the next
    trade is no reason to stop protecting the last one. Nothing is asked twice."""
    gid = goal["id"]
    with db.connect() as conn:
        open_q = conn.execute(
            "SELECT id FROM goal_questions WHERE goal_id = %s AND answered_at IS NULL "
            "AND payload->>'symbol' = %s AND payload->>'side' = %s LIMIT 1",
            (gid, symbol, side)).fetchone()
        if open_q:
            return Refused("needs_approval", "Still waiting for the user to approve this.")
        q = (f"{_trade_words(args)}. Risk at the stop {risk:.2f}. Approve?")
        conn.execute(
            "INSERT INTO goal_questions (goal_id, question, options, deadline, default_ans, payload) "
            "VALUES (%s, %s, %s, now() + interval '15 minutes', 'skip', %s) RETURNING id",
            (gid, q, json.dumps(["approve", "skip"]),
             json.dumps({"symbol": symbol, "side": side, "volume": volume, "tool": name})))
        qid = conn.execute("SELECT id FROM goal_questions WHERE goal_id = %s AND answered_at IS NULL "
                           "AND payload->>'symbol' = %s AND payload->>'side' = %s "
                           "ORDER BY created_at DESC LIMIT 1", (gid, symbol, side)).fetchone()["id"]
        conn.commit()
    notify(goal, goal["user_id"], "Autopilot wants to trade", q, question_buttons(qid, ["approve", "skip"]))
    return Refused("needs_approval", "This trade needs the user's approval. Asked. You will be "
                                     "woken when they answer; carry on with everything else.")


def question_buttons(question_id, options) -> list:
    """Buttons for a question with set answers, to press on Telegram. The press goes to
    autopilot_api.answer_question, from the user's linked chat and no other."""
    row, rows = [], []
    for i, opt in enumerate(list(options or [])[:8]):
        row.append({"text": str(opt)[:40].capitalize(), "callback_data": f"q:{question_id}:{i}"})
        if len(row) == 2:
            rows.append(row); row = []
    if row:
        rows.append(row)
    return rows


def _updates(goal):
    """Where this goal was told to report: 'telegram', 'app', or None for a goal from
    before that was a choice. The watchdog passes only an id, so it is read when missing."""
    plan = goal.get("plan")
    if plan is None and goal.get("id"):
        try:
            with db.connect() as conn:
                r = conn.execute("SELECT plan FROM goals WHERE id = %s", (goal["id"],)).fetchone()
            plan = (r or {}).get("plan")
        except Exception:
            plan = None
    return (plan or {}).get("updates")


def _push(goal, user_id, text, buttons=None):
    where = _updates(goal)
    if where == "app":
        return
    if where == "telegram":
        # Only ever the chat the user linked. Not linked yet: it stays in the app.
        import registry
        ch = registry.get("telegram:goals")
        if ch and ch.send(user_id, text, buttons) is False:
            print(f"[autopilot] goal update not sent, the bot is not linked: {str(goal.get('id'))[:8]}", flush=True)
        return
    import agent
    agent.execute_tool("send_telegram", {"text": text}, user_id)


def notify(goal, user_id, title, body, buttons=None):
    """Tell the user something happened. In-app the journal is the feed. Telegram is the
    module's, because core may never import a module, so an uninstalled one is one fewer
    channel rather than an error."""
    _journal(goal["id"], "report", title, {"body": body})
    try:
        _push(goal, user_id, f"*{title}*\n{body}", buttons)
    except Exception:
        pass


def tell(goal, user_id, title, body):
    """Trade news, for a goal reporting on Telegram. The journal already has it, and it
    must not hold up a trade or a settle, so it goes on its own thread."""
    try:
        if _updates(goal) != "telegram":
            return
    except Exception:
        return

    def go():
        try:
            _push(goal, user_id, f"*{title}*\n{body}")
        except Exception as e:
            print(f"[autopilot] goal update failed: {str(e)[:160]}", flush=True)
    threading.Thread(target=go, daemon=True, name="goal-tell").start()


def _tell_closed(goal, user_id, out):
    for c in out.get("closed_now") or []:
        why = {"sl": "its stop", "tp": "its target", "stop_loss": "its stop", "take_profit": "its target"}.get(
            str(c.get("closed_by") or ""), "")
        profit = float(c.get("profit") or 0)
        tell(goal, user_id, f"Autopilot closed {c.get('symbol')}",
             f"{'+' if profit > 0 else ''}{profit:.2f}" + (f", at {why}" if why else ""))
    return out


_notify = notify


# ── small helpers ─────────────────────────────────────────────────────────────
def _quote_age(t, symbol):
    try:
        fn = getattr(t, "quote_age", None)
        return fn(symbol) if fn else None
    except Exception:
        return None


def _money(v):
    try:
        return abs(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _slim_pl(pl):
    return {k: v for k, v in (pl or {}).items() if k not in ("rows", "working")}


def _trim(d, limit=1200):
    try:
        s = json.dumps(d, default=str)
        return json.loads(s) if len(s) <= limit else {"_": s[:limit]}
    except Exception:
        return {"_": str(d)[:limit]}


def _journal(goal_id, kind, note, detail):
    try:
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO goal_journal (goal_id, kind, note, detail) VALUES (%s, %s, %s, %s)",
                (goal_id, kind, str(note)[:400], json.dumps(detail or {}, default=str)))
            conn.commit()
    except Exception:
        pass
