"""A watch's decisions are the assistant's, not the code's.

The code behind a watch only measures (a price, a profit) and acts at once when
the number is reached, because money cannot wait for a model. Everything after
that is judgement: is what the user asked for now done, should the watch go on,
does something else need doing, what should they be told. So whenever a watch
fires, the trade it is about closes by any means, it expires, or its regular look
is due, the assistant is woken here, in the chat the watch came from, with the
user's own words, what happened, and all its usual tools. It ends the watch
(end_watch), changes it (update_watch), acts, or leaves it running, and writes
the user a message: into the chat with its tool cards, to Telegram when that is
where it was asked, and as a notice.

A regular look that finds nothing to do says NOTHING and disturbs nobody.

One wake at a time per watch: events that arrive while it is thinking are
handed to it together on its next turn.
"""
import json
import threading
import uuid
from datetime import datetime, timezone

import db
from psycopg.types.json import Json

MAX_TURNS = 6
HISTORY = 12

_lock = threading.Lock()
_pending = {}       # watch id -> [events]
_running = set()


def wake(row, event):
    o = (row or {}).get("origin") or {}
    if o.get("via") not in ("chat", "telegram"):
        return
    wid = str(row["id"])
    with _lock:
        _pending.setdefault(wid, []).append({**event, "at": datetime.now(timezone.utc).isoformat()})
        if wid in _running:
            return
        _running.add(wid)
    threading.Thread(target=_drain, args=(wid,), name="watch-wake", daemon=True).start()


def _drain(wid):
    while True:
        with _lock:
            events = _pending.pop(wid, [])
            if not events:
                _running.discard(wid)
                return
        try:
            think(wid, events)
        except Exception as e:
            print(f"[watch-ai] {wid[:8]} failed: {type(e).__name__}: {str(e)[:200]}", flush=True)


# ── what the assistant is told ────────────────────────────────────────────────
def _row(wid):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM scheduled_actions WHERE id = %s", (wid,)).fetchone()


def _short(v, limit=700):
    try:
        s = json.dumps(v, default=str)
    except Exception:
        s = str(v)
    return s if len(s) <= limit else s[:limit] + "..."


def _event_words(ev, row) -> str:
    k = ev.get("kind")
    action = row.get("action")
    if k == "fired":
        seen = ev.get("seen") or ({"position_id": ev.get("position_id"), "profit": ev.get("profit")}
                                  if ev.get("position_id") else {})
        if action == "decide":
            return (f"It fired ({_short(seen, 300)}). It had no action of its own: what to do now is "
                    f"your decision, from the user's words.")
        return (f"It fired ({_short(seen, 300)}) and the app ran {action} straight away, which "
                f"returned: {_short(ev.get('result'))}.")
    if k == "position_gone":
        f = ev.get("fired")
        if f:
            return (f"Position {ev.get('position_id')} it is about is closed. The watch closed it earlier "
                    f"at a profit of {f.get('profit')} ({_short(f.get('result'), 300)}).")
        return (f"Position {ev.get('position_id')} it is about is no longer open, and the watch did not "
                f"close it: its stop or target, the user, or something else did. history can tell you how.")
    if k == "expired":
        return "It has reached its end time and stopped."
    if k == "look":
        every = (row.get("trigger_on") or {}).get("every_minutes")
        return (f"It is time for your regular look (every {every} minutes). Judge the user's request "
                f"against the market and the account now, with your tools.")
    return _short(ev)


def note(row, events) -> str:
    import triggers
    t = row.get("trigger_on") or {}
    wid = str(row["id"])
    asked = t.get("instruction") or (row.get("origin") or {}).get("asked") or "(not recorded)"
    looks_only = all(e.get("kind") == "look" for e in events)
    then = "decide yourself" if row.get("action") == "decide" else \
        f"{row.get('action')} {json.dumps(row.get('params') or {})}"
    lines = [
        "[Sent by the app, not typed by the user] A watch you set needs your judgement.",
        f'The user asked: "{asked}"',
        f"The watch {wid} on account {row.get('account')}: when {triggers.describe(t)}, {then}. "
        f"Status now: {row.get('status')}. Ends {row.get('expires_at')}.",
        "What happened:",
        *[f"- {_event_words(e, row)}" for e in events],
        "",
        "Decide what the user's request needs now and do it with your tools. If it is fully done or "
        f'can no longer apply, call end_watch with id "{wid}" and say why. If it should go on, leave it '
        "running, or change it with update_watch. Then write the user a short message: what happened, "
        "what you did, and whether the watch is still on.",
    ]
    if looks_only:
        lines.append("If nothing has changed that matters and nothing needs doing, call no tools and "
                     "reply with the single word NOTHING. The user will not be disturbed.")
    return "\n".join(lines)


def _history(chat_id, user_id):
    if not chat_id:
        return []
    try:
        with db.connect() as conn:
            row = conn.execute("SELECT messages FROM chats WHERE id = %s AND user_id = %s",
                               (chat_id, user_id)).fetchone()
    except Exception:
        return []
    out = []
    for m in ((row or {}).get("messages") or [])[-HISTORY:]:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        text = (m.get("text") or "").strip()
        out.append({"role": m["role"], "content": text or "(completed actions)"})
    # A conversation must start with the user and alternate; the note is the
    # user's turn at the end.
    while out and out[0]["role"] != "user":
        out.pop(0)
    merged = []
    for m in out:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1]["content"] += "\n\n" + m["content"]
        else:
            merged.append(dict(m))
    if merged and merged[-1]["role"] == "user":
        merged.append({"role": "assistant", "content": "(noted)"})
    return merged


# ── one wake ──────────────────────────────────────────────────────────────────
CHANGES = {"place_order", "pending_order", "close", "break_even", "lock_profit", "delete_sltp",
           "modify_position", "cancel_orders", "schedule_action", "watch_and_act",
           "end_watch", "update_watch", "send_telegram"}


def think(wid, events):
    row = _row(wid)
    if not row:
        return
    user_id = str(row["user_id"])
    origin = row.get("origin") or {}
    via, chat_id = origin.get("via"), origin.get("chat_id")
    looks_only = all(e.get("kind") == "look" for e in events)

    import action_reports
    if not _may_spend(user_id):
        if not looks_only:
            _post(row, via, chat_id, _plain(row, events), [], failed=False)
        return
    provider, model, key = action_reports._model(user_id)
    if not key:
        if not looks_only:
            _post(row, via, chat_id, _plain(row, events), [], failed=False)
        return

    import agent
    import billing
    messages = _history(chat_id, user_id) + [{"role": "user", "content": note(row, events)}]
    memory = agent.read_memory(user_id) or ""
    meter, text, cards = {}, [], []
    for ev in agent.run_agent(provider, model, key, messages, [{"account": row["account"]}], memory,
                              user_id, meter=meter, max_turns=MAX_TURNS,
                              ctx_extra={"chat_id": chat_id, "watch_id": wid,
                                         "all_accounts_rule": False,
                                         **({"report_to": "telegram"} if via == "telegram" else {})}):
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "text":
            text.append(ev.get("text") or "")
        elif ev.get("type") == "tool_call":
            cards.append({"id": ev.get("id"), "name": ev.get("name"), "input": ev.get("input"),
                          "result": None})
        elif ev.get("type") == "tool_result":
            c = next((c for c in cards if c["id"] == ev.get("id")), None)
            if c:
                c["result"] = ev.get("result")
    try:
        cost = billing.cost_of(meter, model) + float(meter.get("extra_cost_usd", 0))
        if cost:
            billing.charge_cost(user_id, cost, "chat", provider=provider)
    except Exception:
        pass

    words = action_reports._clean("".join(text))
    acted = any(c["name"] in CHANGES for c in cards)
    seen = {"last_wake": {"at": datetime.now(timezone.utc).isoformat(),
                          "kinds": sorted({e.get("kind") for e in events}),
                          "said": action_reports._short(words, 200)}}
    if looks_only and not acted and (not words or words.strip().upper().startswith("NOTHING")):
        _remember(wid, seen)                     # a look that found nothing: nobody disturbed
        return
    if not words:
        words = _plain(row, events)
    _post(row, via, chat_id, words, cards,
          failed=any(isinstance(c.get("result"), dict) and c["result"].get("error") for c in cards))
    # After the message is in the chat: a card that sees this change goes to read it.
    _remember(wid, seen)


def _may_spend(user_id) -> bool:
    try:
        import edition
        import billing
        if not edition.metered():
            return True
        st = billing.get_state(user_id)
        return bool(st.get("active")) and (st.get("credits") or 0) > 0
    except Exception:
        return False


def _plain(row, events) -> str:
    """When no model can run: what happened, in plain words."""
    import triggers
    out = []
    for e in events:
        k = e.get("kind")
        if k == "fired":
            res = e.get("result")
            bad = isinstance(res, dict) and res.get("error")
            out.append(f"Your watch ({triggers.describe(row.get('trigger_on'))}) fired"
                       + (f" and {row.get('action')} failed: {res.get('error')}." if bad else
                          f" and ran {row.get('action')}." if row.get("action") != "decide" else "."))
        elif k == "position_gone":
            out.append(f"Position {e.get('position_id')} that your watch was about is closed.")
        elif k == "expired":
            out.append("Your watch has reached its end time and stopped.")
    return " ".join(out) or "Your watch has news."


def _remember(wid, info):
    try:
        with db.connect() as conn:
            conn.execute("UPDATE scheduled_actions SET result = coalesce(result, '{}'::jsonb) || %s::jsonb "
                         "WHERE id = %s", (Json(info), wid))
            conn.commit()
    except Exception:
        pass


def _post(row, via, chat_id, words, cards, failed=False):
    """Into the chat (with the tool cards), to Telegram, and as a notice."""
    import action_reports
    import market_alerts
    user_id = str(row["user_id"])
    rid = uuid.uuid4().hex
    url = "/scheduled-actions"
    if via == "chat" and chat_id:
        msg = {"role": "assistant", "id": f"report-{rid}", "report": True, "watch": str(row["id"]),
               "text": words, "thinking": "", "actions": cards, "memory": [], "error": None,
               "done": True, "at": datetime.now(timezone.utc).isoformat()}
        try:
            with db.connect() as conn:
                got = conn.execute("UPDATE chats SET messages = messages || %s::jsonb, updated_at = now() "
                                   "WHERE id = %s AND user_id = %s RETURNING id",
                                   (Json([msg]), chat_id, user_id)).fetchone()
                conn.commit()
            if got:
                url = f"/dashboard/{chat_id}"
        except Exception as e:
            print(f"[watch-ai] chat not updated: {str(e)[:160]}", flush=True)
    if via == "telegram":
        try:
            import registry
            ch = registry.get("telegram:goals")
            if ch:
                ch.send(user_id, words)
        except Exception as e:
            print(f"[watch-ai] telegram not sent: {str(e)[:160]}", flush=True)
    sym = (row.get("trigger_on") or {}).get("symbol") or (row.get("params") or {}).get("symbol")
    try:
        market_alerts.notify_user(user_id, f"watch:{rid}", "action", "Watch update",
                                  action_reports._short(words), symbols=[sym] if sym else [],
                                  url=url, sound="alert" if failed else "notice")
    except Exception as e:
        print(f"[watch-ai] notice not stored: {str(e)[:160]}", flush=True)
