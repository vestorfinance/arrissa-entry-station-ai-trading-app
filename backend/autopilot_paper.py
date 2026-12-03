"""Shadow mode as an actual paper account.

Shadow used to record "would have placed X" and stop there. So the next wake found
no position, had nothing to manage, could place the same trade again, and produced a
scorecard with no result on it: a shadow goal could never show a trade, a stop being
moved, or a number. It proved nothing about the part that matters.

Here a shadow trade is a real row on a paper book, filled at the live quote, marked
to the live quote, stopped and taken out at its own levels, and settled into the same
ledger a live goal uses. The agent manages it with the same tools, so everything from
the guard to the post-mortem runs exactly as it would with money on it.

Fills are at the quote with no slippage, which flatters a fast market. A shadow result
is evidence the process works, not a promise of the same P/L.
"""
import json
import uuid
from datetime import datetime, timezone

import db


def is_paper(goal) -> bool:
    return (goal.get("mode") or "shadow") != "live"


def _rows(goal_id, include_closed=False):
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM goal_positions WHERE goal_id = %s AND broker = 'paper' "
            + ("" if include_closed else "AND closed_at IS NULL ")
            + "ORDER BY opened_at", (goal_id,)).fetchall()


def _save_intent(goal_id, pid, intent):
    with db.connect() as conn:
        conn.execute("UPDATE goal_positions SET intent = %s WHERE goal_id = %s AND position_id = %s",
                     (json.dumps(intent), goal_id, pid))
        conn.commit()


def _mpu(t, symbol, volume) -> float:
    return float(t.point_value(symbol, float(volume))["money_per_price_unit"])


def _quote(t, symbol):
    return float(t.price(symbol, "bid")), float(t.price(symbol, "ask"))


def _pnl(t, it, exit_price) -> float:
    d = 1.0 if it["side"] == "buy" else -1.0
    return (float(exit_price) - float(it["entry"])) * d * _mpu(t, it["symbol"], it["volume"])


def _close(goal_id, pid, realised, closed_by):
    with db.connect() as conn:
        conn.execute(
            "UPDATE goal_positions SET closed_at = now(), realised = %s, closed_by = %s "
            "WHERE goal_id = %s AND position_id = %s AND closed_at IS NULL",
            (round(float(realised), 2), closed_by, goal_id, pid))
        conn.commit()


def sweep(goal, t) -> dict:
    """Mark the book. Fills pending orders that have traded, takes out anything whose
    stop or target has been reached, and returns what is open and what just closed.
    The row shape matches a broker adapter's `positions()`."""
    gid = goal["id"]
    now_s = datetime.now(timezone.utc).timestamp()
    open_rows, working, closed_now = [], [], []
    for r in _rows(gid):
        it = dict(r["intent"] or {})
        pid = str(r["position_id"])
        try:
            bid, ask = _quote(t, it["symbol"])
        except Exception:
            # No quote this pass. Report it as it stands rather than pretending to know.
            if it.get("kind") == "pending":
                working.append(_order_row(pid, it))
            else:
                open_rows.append(_pos_row(pid, it, r, float(it["entry"]), 0.0))
            continue

        if it.get("kind") == "pending":
            if it.get("expires_at") and now_s >= float(it["expires_at"]):
                _close(gid, pid, 0.0, "expired")
                continue
            trig, otype = float(it["trigger"]), it.get("order")
            hit = ((otype == "buy_limit" and ask <= trig) or (otype == "buy_stop" and ask >= trig)
                   or (otype == "sell_limit" and bid >= trig) or (otype == "sell_stop" and bid <= trig))
            if not hit:
                working.append(_order_row(pid, it))
                continue
            it.update(kind="market", entry=trig)
            _save_intent(gid, pid, it)

        mark = bid if it["side"] == "buy" else ask
        sl, tp = it.get("sl"), it.get("tp")
        out = None
        if it["side"] == "buy":
            if sl and bid <= float(sl):
                out = ("sl", min(float(sl), bid))
            elif tp and bid >= float(tp):
                out = ("tp", float(tp))
        else:
            if sl and ask >= float(sl):
                out = ("sl", max(float(sl), ask))
            elif tp and ask <= float(tp):
                out = ("tp", float(tp))
        if out:
            realised = _pnl(t, it, out[1])
            _close(gid, pid, realised, out[0])
            closed_now.append({"position_id": pid, "profit": round(realised, 2),
                               "closed_by": out[0], "symbol": it["symbol"]})
            continue
        open_rows.append(_pos_row(pid, it, r, mark, _pnl(t, it, mark)))
    return {"open": open_rows, "working": working, "closed_now": closed_now}


def _pos_row(pid, it, r, mark, profit) -> dict:
    opened = r.get("opened_at")
    return {"position_id": pid, "instrument": it["symbol"],
            "type": 0 if it["side"] == "buy" else 1, "volume": float(it["volume"]),
            "open_price": float(it["entry"]), "current_price": float(mark),
            "sl": float(it["sl"]) if it.get("sl") else None,
            "initial_sl": float(it["initial_sl"]) if it.get("initial_sl") else None,
            "tp": float(it["tp"]) if it.get("tp") else None,
            "profit": round(float(profit), 2), "swap": 0.0, "commission": 0.0,
            "comment": "paper", "paper": True,
            "open_time": int(opened.timestamp() * 1000) if opened else None}


def _order_row(pid, it) -> dict:
    return {"order_id": pid, "ticket_id": pid, "instrument": it["symbol"], "paper": True,
            "order": it.get("order"), "volume": float(it["volume"]),
            "price": float(it["trigger"]), "sl": it.get("sl"), "tp": it.get("tp")}


def _levels(t, symbol, side, ref, args):
    """sl/tp as prices, from whichever form the call used."""
    pt = t.point_size(symbol)
    buy = side == "buy"
    sl, tp = args.get("sl"), args.get("tp")
    if not sl and args.get("sl_points"):
        sl = ref - float(args["sl_points"]) * pt if buy else ref + float(args["sl_points"]) * pt
    if not tp and args.get("tp_points"):
        tp = ref + float(args["tp_points"]) * pt if buy else ref - float(args["tp_points"]) * pt
    return (float(sl) if sl else None), (float(tp) if tp else None)


def place(goal, t, name, args, account, client_tag) -> dict:
    """Open on the paper book. The guard has already passed it."""
    import agent
    symbol = agent._resolve_symbol(t, args["symbol"])
    volume, _adj = t._normalize_volume(symbol, float(args["volume"]))
    bid, ask = _quote(t, symbol)
    pid = "paper-" + uuid.uuid4().hex[:10]
    if name == "pending_order":
        order = str(args["side"])
        side = "buy" if order.startswith("buy") else "sell"
        ref = float(args["price"])
        sl, tp = _levels(t, symbol, side, ref, args)
        intent = {"symbol": symbol, "side": side, "volume": volume, "kind": "pending",
                  "order": order, "trigger": ref, "entry": ref, "sl": sl, "initial_sl": sl, "tp": tp,
                  "expires_at": args.get("expires_at") or None}
        price = ref
    else:
        side = str(args["side"])
        ref = ask if side == "buy" else bid
        sl, tp = _levels(t, symbol, side, ref, args)
        intent = {"symbol": symbol, "side": side, "volume": volume, "kind": "market",
                  "entry": ref, "sl": sl, "initial_sl": sl, "tp": tp}
        price = ref
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO goal_positions (broker, account, position_id, goal_id, client_tag, intent) "
            "VALUES ('paper', %s, %s, %s, %s, %s)",
            (int(account or 0), pid, goal["id"], client_tag, json.dumps(intent)))
        conn.commit()
    return {"paper": True, "order": {"position_id": pid, "ticket_id": pid, "price": price,
                                     "volume": volume, "sl": sl, "tp": tp},
            "note": "Paper trade: filled on the paper book at the live quote. It is managed "
                    "with the same tools as a real one."}


def manage(goal, t, name, args) -> dict:
    """Close, move a stop, break even, trail or cancel, on the paper book."""
    gid = goal["id"]
    rows = {str(r["position_id"]): r for r in _rows(gid)}
    target = args.get("position_id") or args.get("ticket")
    picked = [rows[str(target)]] if target is not None and str(target) in rows else []
    if target is None:
        sym = str(args.get("symbol") or "").upper()
        picked = [r for r in rows.values()
                  if not sym or str((r["intent"] or {}).get("symbol")).upper() == sym]
    if not picked:
        return {"error": f"no paper position or order matches {target or args.get('symbol') or 'that'}"}
    done = []
    for r in picked:
        it, pid = dict(r["intent"] or {}), str(r["position_id"])
        pending = it.get("kind") == "pending"
        if name == "cancel_orders":
            if pending:
                _close(gid, pid, 0.0, "cancelled")
                done.append({"cancelled": pid})
            continue
        if pending:
            continue
        bid, ask = _quote(t, it["symbol"])
        mark = bid if it["side"] == "buy" else ask
        if name == "close":
            profit = _pnl(t, it, mark)
            if args.get("only") == "profit" and profit <= 0:
                continue
            if args.get("only") == "loss" and profit >= 0:
                continue
            _close(gid, pid, profit, "other")
            done.append({"closed": pid, "price": mark, "profit": round(profit, 2)})
        elif name == "modify_position":
            if "sl" in args and args["sl"]:
                it["sl"] = float(args["sl"])
            if "tp" in args:
                it["tp"] = float(args["tp"]) if args["tp"] else None
            _save_intent(gid, pid, it)
            done.append({"modified": pid, "sl": it.get("sl"), "tp": it.get("tp")})
        elif name == "break_even":
            if _pnl(t, it, mark) <= 0:
                done.append({"skipped": pid, "why": "not in profit"})
                continue
            it["sl"] = float(it["entry"])
            _save_intent(gid, pid, it)
            done.append({"modified": pid, "sl": it["sl"]})
        elif name == "lock_profit":
            pct = float(args.get("percent") or 50) / 100.0
            move = mark - float(it["entry"])
            if (it["side"] == "buy" and move <= 0) or (it["side"] == "sell" and move >= 0):
                done.append({"skipped": pid, "why": "not in profit"})
                continue
            it["sl"] = float(it["entry"]) + move * pct
            _save_intent(gid, pid, it)
            done.append({"modified": pid, "sl": it["sl"]})
        elif name == "delete_sltp":
            if args.get("which") in ("tp",):
                it["tp"] = None
                _save_intent(gid, pid, it)
                done.append({"modified": pid, "tp": None})
    return {"paper": True, "result": done}


def close_all(goal, t, closed_by="other") -> list:
    """Flatten the paper book and cancel its resting orders."""
    gid, out = goal["id"], []
    for r in _rows(gid):
        it, pid = dict(r["intent"] or {}), str(r["position_id"])
        if it.get("kind") == "pending":
            _close(gid, pid, 0.0, "cancelled")
            continue
        try:
            bid, ask = _quote(t, it["symbol"])
            mark = bid if it["side"] == "buy" else ask
            profit = _pnl(t, it, mark)
        except Exception:
            profit = 0.0
        _close(gid, pid, profit, closed_by)
        out.append({"position_id": pid, "symbol": it.get("symbol"), "profit": round(profit, 2)})
    return out
