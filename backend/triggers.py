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
                  watch keeps going for trades opened later until it expires
    price         the symbol's bid price

`above` true means "reaches value or more", false "falls to value or less"
(a loss is total_profit below -20). total_profit and price fire once and end.
"""
import threading
import time as _time
from datetime import datetime, timedelta

import db
from psycopg.types.json import Json

CONDITIONS = ("total_profit", "trade_profit", "price")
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


def create(user_id, *, account, condition, value, above=True, symbol=None,
           action="close", params=None, expires=None, origin=None) -> dict:
    """Validate and store a watch. Returns what the assistant should tell the
    user, or {"error"} saying exactly what to fix."""
    import agent
    import timewords
    if condition not in CONDITIONS:
        return {"error": f"condition must be one of {', '.join(CONDITIONS)}"}
    try:
        value = float(value)
    except (TypeError, ValueError):
        return {"error": "value must be a number: money for a profit condition, a price for price"}
    if action not in agent.SCHEDULABLE_ACTIONS:
        return {"error": f"cannot run '{action}' from a watch"}
    params = params or {}
    if not isinstance(params, dict):
        return {"error": "params must be an object"}
    if condition == "trade_profit" and action not in PER_TRADE:
        return {"error": f"trade_profit runs its action on each trade, so the action must be one of "
                         f"{', '.join(sorted(PER_TRADE))}"}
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

    now = datetime.now().astimezone()
    try:
        until = timewords.parse(expires, now) if str(expires or "").strip() else now + DEFAULT_LIFE
    except ValueError as e:
        return {"error": f"expires: {e}"}
    trig = {"type": condition, "above": above, "value": value, "symbol": symbol}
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
    return {"ok": True, "id": str(row["id"]), "watching": _fmt(condition, above, value, symbol),
            "then": action, "params": params, "account": account,
            "checked_every_seconds": CHECK_EVERY_S, "expires_at": until.isoformat(),
            "note": ("Watched on the server, so it runs even when this chat is closed. It shows on the "
                     "Scheduled Actions page, where it can be cancelled."
                     + (" It acts on EACH trade that gets there, including trades opened later, until "
                        "it expires." if condition == "trade_profit" else " It fires once, then ends."))}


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


def _pass():
    with db.connect() as conn:
        conn.execute("UPDATE scheduled_actions SET status = 'expired', executed_at = now() "
                     "WHERE status = 'scheduled' AND trigger_on IS NOT NULL AND expires_at <= now()")
        conn.commit()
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


def _check(row, cache):
    t = row["trigger_on"] or {}
    cond, above, value, symbol = t.get("type"), bool(t.get("above", True)), float(t.get("value")), t.get("symbol")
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
              if not symbol or str(p.get("instrument") or "").upper() == symbol.upper()]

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
        args = {**(row["params"] or {}), "position_id": pid, "account": row["account"]}
        args.pop("symbol", None)
        try:
            res = agent.execute_tool(row["action"], args, row["user_id"])
        except Exception as e:
            res = {"error": str(e)}
        fired[pid] = {"profit": p.get("profit"), "at": datetime.now().astimezone().isoformat(),
                      "result": res}
        cache.pop((str(row["user_id"]), row["account"], "positions", None), None)
    _note(row, {"fired": fired, "open_trades": len(trades)})


def _note(row, info):
    """Keep what the watch last saw on the row, so the list can show it."""
    res = dict(row.get("result") or {})
    res.update(info or {})
    res["checked_at"] = datetime.now().astimezone().isoformat()
    with db.connect() as conn:
        conn.execute("UPDATE scheduled_actions SET result = %s WHERE id = %s AND status = 'scheduled'",
                     (Json(res), row["id"]))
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
