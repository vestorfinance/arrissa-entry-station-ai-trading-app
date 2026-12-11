"""
Run an action when a condition is met, watched on the server.

The assistant was asked "close all trades if profit goes to $10" and answered
"I will monitor your positions" while calling nothing: it had no way to watch
anything. A chat turn ends; only the server is still awake when the profit
gets there. So a watch is a row in scheduled_actions with a `trigger_on`, and a
loop here reads the account every few seconds and runs the action when the
condition holds, through the same agent.execute_tool everything else uses.

Conditions:
    total_profit  the open trades' floating profit added up (one symbol if given)
    trade_profit  each open trade's own floating profit: the action runs on
                  every trade that gets there, with its position_id, and the
                  watch keeps going for trades opened later until it expires.
                  With a position_id in params it is about THAT trade only.
    price         the symbol's bid price
    ai            nothing measured here: the assistant looks every N minutes
                  and judges the user's words itself (a candle close, news, a
                  pattern, a time of day, anything)

`above` true means "reaches value or more", false "falls to value or less"
(a loss is total_profit below -20). total_profit and price fire once.

Code measures and acts fast; the assistant decides. Each watch keeps the user's
own words (`trigger_on.instruction`). Whenever it fires, the trade it is about
closes by any means, it expires, or its regular look is due, the assistant is
woken in the chat it came from with those words and its tools (watch_ai.py). It
decides whether the job is done (end_watch), goes on, or changes (update_watch),
does whatever else is needed, and tells the user. A watch set from the API has
no chat and behaves as before.
"""
import threading
import time as _time
from datetime import datetime, timedelta

import db
from psycopg.types.json import Json

CONDITIONS = ("total_profit", "trade_profit", "price", "ai")
# No action of its own: what happens when it fires is the assistant's decision.
DECIDE = "decide"
MIN_LOOK_MINUTES = 2
# Actions that act on ONE trade when given its position_id.
PER_TRADE = {"close", "break_even", "lock_profit", "delete_sltp", "modify_position"}
DEFAULT_LIFE = timedelta(days=7)
CHECK_EVERY_S = 3

_started = False


def _fmt(cond, above, value, symbol):
    what = {"total_profit": "total open profit", "trade_profit": "a trade's profit",
            "price": f"{symbol} bid price"}[cond]
    if cond == "total_profit" and symbol:
        what = f"total open profit on {symbol}"
    if cond == "trade_profit" and symbol:
        what = f"a {symbol} trade's profit"
    num = f"{value:,.5f}".rstrip("0").rstrip(".")      # 10, 3,700.5, 1,000,000: never 1e+06
    return f"{what} {'reaches' if above else 'falls to'} {num} {'or more' if above else 'or less'}"


def _validate(user_id, account, condition, value, above, symbol, action, params, every_minutes):
    """(trigger, action, params) or {"error"}. Shared by create and update."""
    import agent
    if condition not in CONDITIONS:
        return {"error": f"condition must be one of {', '.join(CONDITIONS)}"}
    every = None
    if every_minutes not in (None, "", 0):
        try:
            every = max(MIN_LOOK_MINUTES, int(round(float(every_minutes))))
        except (TypeError, ValueError):
            return {"error": "check_every_minutes must be a number of minutes"}
    if condition == "ai":
        if not every:
            return {"error": "condition ai needs check_every_minutes: how often to look and judge it"}
        value = None
    else:
        try:
            value = float(value)
        except (TypeError, ValueError):
            return {"error": "value must be a number: money for a profit condition, a price for price"}
    action = action or DECIDE
    if action != DECIDE and action not in agent.SCHEDULABLE_ACTIONS:
        return {"error": f"cannot run '{action}' from a watch; use action decide to choose when it fires"}
    params = params or {}
    if not isinstance(params, dict):
        return {"error": "params must be an object"}
    if condition == "trade_profit" and action not in PER_TRADE and action != DECIDE:
        return {"error": f"trade_profit runs its action on each trade, so the action must be one of "
                         f"{', '.join(sorted(PER_TRADE))} or decide"}
    if condition == "price" and not symbol:
        return {"error": "a price condition needs a symbol"}
    above = str(above).lower() not in ("false", "0", "no", "below")

    # Resolve the symbol now ("gold" -> XAUUSDm), so a typo is an error here
    # and not a watch that can never fire.
    if symbol:
        r = agent.execute_tool("price", {"account": account, "symbol": symbol}, user_id)
        if not isinstance(r, dict) or r.get("error") or not r.get("symbol"):
            return {"error": f"could not read {symbol} on account {account}: "
                             f"{(r or {}).get('error') if isinstance(r, dict) else r}"}
        symbol = r["symbol"]
    # "close gold when gold's profit hits $10" closes gold, not every trade.
    if condition == "total_profit" and symbol and action in PER_TRADE \
            and "symbol" not in params and "position_id" not in params:
        params = {**params, "symbol": symbol}
    trig = {"type": condition, "above": above, "value": value, "symbol": symbol,
            "every_minutes": every}
    return trig, action, params


def create(user_id, *, account, condition, value=None, above=True, symbol=None,
           action="close", params=None, expires=None, origin=None, instruction=None,
           every_minutes=None) -> dict:
    """Validate and store a watch. Returns what the assistant should tell the
    user, or {"error"} saying exactly what to fix."""
    import timewords
    got = _validate(user_id, account, condition, value, above, symbol, action, params, every_minutes)
    if isinstance(got, dict):
        return got
    trig, action, params = got
    trig["instruction"] = str(instruction or (origin or {}).get("asked") or "")[:600]

    now = datetime.now().astimezone()
    try:
        until = timewords.parse(expires, now) if str(expires or "").strip() else now + DEFAULT_LIFE
    except ValueError as e:
        return {"error": f"expires: {e}"}
    with db.connect() as conn:
        row = conn.execute(
            """INSERT INTO scheduled_actions (user_id, account, action, params, run_at, trigger_on,
                                              expires_at, origin)
               VALUES (%s,%s,%s,%s,now(),%s,%s,%s) RETURNING id""",
            (user_id, account, action, Json(params), Json(trig), until,
             Json(origin) if origin else None),
        ).fetchone()
        conn.commit()
    start()
    return {"ok": True, "id": str(row["id"]), "watching": describe(trig),
            "then": action, "params": params, "account": account,
            "checked_every_seconds": CHECK_EVERY_S, "expires_at": until.isoformat(),
            "note": _note_for(trig, params)}


def describe(trig) -> str:
    t = trig or {}
    if t.get("type") == "ai":
        return f"you look every {t.get('every_minutes')} minutes and judge it"
    out = _fmt(t.get("type"), bool(t.get("above", True)), float(t.get("value") or 0), t.get("symbol"))
    if t.get("every_minutes"):
        out += f", and you look every {t['every_minutes']} minutes"
    return out


def _note_for(trig, params) -> str:
    one = (params or {}).get("position_id")
    s = ("Watched on the server, so it runs even when this chat is closed; it shows on the Scheduled "
         "Actions page, where it can be cancelled. You are woken with the user's words whenever it "
         "fires, the trade it is about closes for any reason, or it expires")
    if (trig or {}).get("every_minutes"):
        s += f", and every {trig['every_minutes']} minutes to judge it yourself"
    s += ". Then you decide: end it when the request is done, change it, or let it go on."
    if trig.get("type") == "trade_profit":
        s += (f" It is about position {one} only." if one else
              " It acts on EACH trade that gets there, including trades opened later.")
    return s


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="triggers").start()


def _loop():
    while True:
        try:
            _pass()
        except Exception as e:
            print(f"[triggers] pass failed: {e!r}", flush=True)
        _time.sleep(CHECK_EVERY_S)


def _wake(row, event):
    """Hand the event to the assistant (chat and Telegram watches)."""
    try:
        import watch_ai
        watch_ai.wake(row, event)
    except Exception as e:
        print(f"[triggers] wake failed: {e!r}", flush=True)


def _pass():
    with db.connect() as conn:
        gone = conn.execute("UPDATE scheduled_actions SET status = 'expired', executed_at = now() "
                            "WHERE status = 'scheduled' AND trigger_on IS NOT NULL AND expires_at <= now() "
                            "RETURNING *").fetchall()
        conn.commit()
    for row in gone:
        _wake(row, {"kind": "expired"})
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM scheduled_actions WHERE status = 'scheduled' "
                            "AND trigger_on IS NOT NULL ORDER BY created_at LIMIT 200").fetchall()
    # One read of an account's trades per pass, however many watches are on it.
    cache = {}
    for row in rows:
        try:
            _check(row, cache)
        except Exception as e:
            _note(row, {"last_error": str(e)[:300]})


def _read(row, cache, what, symbol=None):
    import agent
    key = (str(row["user_id"]), row["account"], what, symbol)
    if key not in cache:
        args = {"account": row["account"]}
        if symbol:
            args["symbol"] = symbol
        cache[key] = agent.execute_tool(what, args, row["user_id"])
    return cache[key]


def _met(above, measured, value):
    return measured >= value if above else measured <= value


def _look_due(row, t) -> bool:
    """The assistant's regular look, for what no number here can measure."""
    every = t.get("every_minutes")
    if not every:
        return False
    nxt = (row.get("result") or {}).get("next_look_at")
    now = datetime.now().astimezone()
    try:
        due = datetime.fromisoformat(nxt) <= now if nxt else True
    except ValueError:
        due = True
    if due:
        _note(row, {"next_look_at": (now + timedelta(minutes=int(every))).isoformat()})
    return due


def _end(row, reason):
    end(row["user_id"], str(row["id"]), reason, quiet=True)


def _check(row, cache):
    t = row["trigger_on"] or {}
    cond, above, symbol = t.get("type"), bool(t.get("above", True)), t.get("symbol")
    value = float(t["value"]) if t.get("value") is not None else None
    if _look_due(row, t):
        _wake(row, {"kind": "look"})
    if cond == "ai":
        return
    one = str((row.get("params") or {}).get("position_id") or "") or None
    if one:
        # About ONE trade. Once it is gone the watch can never fire again: if it
        # fired on it, the assistant has already been told; if something else
        # closed it, the assistant is told now and decides.
        r = _read(row, cache, "positions")
        if isinstance(r, dict) and not r.get("error") and isinstance(r.get("positions"), list):
            if not any(str(p.get("position_id")) == one for p in r["positions"]):
                res = row.get("result") or {}
                if ((res.get("fired") or {}).get(one) or {}).get("woken"):
                    return _end(row, f"position {one} is closed")
                if not res.get("gone_woken"):
                    _note(row, {"gone_woken": True})
                    return _wake(row, {"kind": "position_gone", "position_id": one,
                                       "fired": (res.get("fired") or {}).get(one)})
                return
    if cond == "price":
        r = _read(row, cache, "price", symbol)
        if not isinstance(r, dict) or r.get("error") or r.get("bid") is None:
            return _note(row, {"last_error": (r or {}).get("error") if isinstance(r, dict) else str(r)})
        measured = float(r["bid"])
        if _met(above, measured, value):
            return _fire(row, {"measured": measured})
        return _note(row, {"measured": measured})

    r = _read(row, cache, "positions")
    if not isinstance(r, dict) or r.get("error"):
        return _note(row, {"last_error": (r or {}).get("error") if isinstance(r, dict) else str(r)})
    trades = [p for p in (r.get("positions") or [])
              if (not symbol or str(p.get("instrument") or "").upper() == symbol.upper())
              and (not one or str(p.get("position_id")) == one)]

    if cond == "total_profit":
        if not trades:
            return _note(row, {"measured": None, "open_trades": 0})
        measured = round(sum(float(p.get("profit") or 0) for p in trades), 2)
        if _met(above, measured, value):
            return _fire(row, {"measured": measured, "open_trades": len(trades)})
        return _note(row, {"measured": measured, "open_trades": len(trades)})

    # trade_profit: each trade that gets there, once.
    fired = dict(((row.get("result") or {}).get("fired") or {}))
    for p in trades:
        pid = str(p.get("position_id"))
        if pid in fired or not _met(above, float(p.get("profit") or 0), value):
            continue
        import agent
        res = None
        if row["action"] != DECIDE:
            args = {**(row["params"] or {}), "position_id": pid, "account": row["account"]}
            args.pop("symbol", None)
            try:
                res = agent.execute_tool(row["action"], args, row["user_id"])
            except Exception as e:
                res = {"error": str(e)}
        fired[pid] = {"profit": p.get("profit"), "at": datetime.now().astimezone().isoformat(),
                      "result": res, "woken": True}
        cache.pop((str(row["user_id"]), row["account"], "positions", None), None)
        _note(row, {"fired": fired})
        _wake(row, {"kind": "fired", "position_id": pid, "profit": p.get("profit"), "result": res})
    _note(row, {"fired": fired, "open_trades": len(trades)})


def _note(row, info):
    """Keep what the watch last saw on the row, so the list can show it. Merged,
    so what the assistant wrote there meanwhile is kept."""
    info = dict(info or {})
    info["checked_at"] = datetime.now().astimezone().isoformat()
    res = dict(row.get("result") or {})
    res.update(info)
    row["result"] = res
    with db.connect() as conn:
        conn.execute("UPDATE scheduled_actions SET result = coalesce(result, '{}'::jsonb) || %s::jsonb "
                     "WHERE id = %s AND status = 'scheduled'", (Json(info), row["id"]))
        conn.commit()


def _fire(row, seen):
    import agent
    with db.connect() as conn:
        got = conn.execute("UPDATE scheduled_actions SET status = 'executing' "
                           "WHERE id = %s AND status = 'scheduled' RETURNING id", (row["id"],)).fetchone()
        conn.commit()
    if not got:
        return
    args = dict(row["params"] or {})
    if row.get("account") is not None:
        args["account"] = row["account"]
    if row["action"] == DECIDE:
        res, status = None, "executed"           # the assistant decides what to do
    else:
        try:
            res = agent.execute_tool(row["action"], args, row["user_id"])
            status = "failed" if isinstance(res, dict) and res.get("error") else "executed"
        except Exception as e:
            res, status = {"error": str(e)}, "failed"
    with db.connect() as conn:
        conn.execute("UPDATE scheduled_actions SET status = %s, result = %s, executed_at = now() "
                     "WHERE id = %s",
                     (status, Json({"triggered": {**seen, "at": datetime.now().astimezone().isoformat()},
                                    "result": res}), row["id"]))
        conn.commit()
    _wake({**row, "status": status}, {"kind": "fired", "seen": seen, "result": res})


# ── the assistant's hands on a watch ──────────────────────────────────────────
def _own(user_id, wid):
    try:
        with db.connect() as conn:
            return conn.execute("SELECT * FROM scheduled_actions WHERE id = %s AND user_id = %s "
                                "AND trigger_on IS NOT NULL", (str(wid), user_id)).fetchone()
    except Exception:
        return None


def end(user_id, wid, reason="", quiet=False) -> dict:
    """Stop a watch: what it was for is done, no longer applies, or the user said so."""
    row = _own(user_id, wid)
    if not row:
        return {"error": f"no watch {wid} on this account"}
    if row["status"] not in ("scheduled", "executing", "executed"):
        return {"ok": True, "id": str(wid), "status": row["status"], "note": "it had already ended"}
    ended = {"reason": str(reason or "")[:300], "at": datetime.now().astimezone().isoformat(),
             "by": "app" if quiet else "assistant"}
    with db.connect() as conn:
        conn.execute("UPDATE scheduled_actions SET status = 'executed', "
                     "executed_at = coalesce(executed_at, now()), "
                     "result = coalesce(result, '{}'::jsonb) || %s::jsonb WHERE id = %s",
                     (Json({"ended": ended}), row["id"]))
        conn.commit()
    return {"ok": True, "id": str(wid), "ended": ended}


def update(user_id, wid, changes) -> dict:
    """Change a watch, or re-arm one that fired. Only what is given changes."""
    import timewords
    row = _own(user_id, wid)
    if not row:
        return {"error": f"no watch {wid} on this account"}
    t = dict(row["trigger_on"] or {})
    c = {k: v for k, v in (changes or {}).items() if v is not None}
    got = _validate(user_id, row["account"], c.get("condition", t.get("type")),
                    c.get("value", t.get("value")), c.get("above", t.get("above", True)),
                    c.get("symbol", t.get("symbol")), c.get("action", row["action"]),
                    c.get("params", row["params"]),
                    c.get("check_every_minutes", t.get("every_minutes")))
    if isinstance(got, dict):
        return got
    trig, action, params = got
    trig["instruction"] = str(c.get("instruction") or t.get("instruction") or "")[:600]
    until = row.get("expires_at")
    if c.get("expires"):
        try:
            until = timewords.parse(c["expires"], datetime.now().astimezone())
        except ValueError as e:
            return {"error": f"expires: {e}"}
    if not until or until <= datetime.now().astimezone():
        until = datetime.now().astimezone() + DEFAULT_LIFE
    # Re-armed after firing: a fresh start. Still running: keep what it saw.
    fresh = row["status"] != "scheduled"
    with db.connect() as conn:
        conn.execute("UPDATE scheduled_actions SET trigger_on = %s, action = %s, params = %s, "
                     "expires_at = %s, status = 'scheduled', executed_at = NULL, reported_at = NULL, "
                     "result = CASE WHEN %s THEN %s::jsonb ELSE coalesce(result, '{}'::jsonb) END "
                     "WHERE id = %s",
                     (Json(trig), action, Json(params), until, fresh,
                      Json({"rearmed_at": datetime.now().astimezone().isoformat()}), row["id"]))
        conn.commit()
    start()
    return {"ok": True, "id": str(wid), "watching": describe(trig), "then": action,
            "params": params, "expires_at": until.isoformat(), "note": _note_for(trig, params)}
