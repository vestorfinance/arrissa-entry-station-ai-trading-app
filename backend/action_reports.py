"""Scheduled actions report back when they have run.

A scheduled action runs on the server long after the chat turn that set it up
has ended, so nobody was told whether the trade went through. Now each one
remembers where it was set up (`scheduled_actions.origin`), and once it, and
anything else that chat scheduled for the same moment, has run:

    · the assistant writes what happened into that chat, as a message of its
      own (one for the batch, not one per account)
    · Telegram gets the same words when that is where it was asked for
    · the user gets a notice, a card while the app is open and a line on the bell

The model only writes the words, from the results it is handed, with no tools,
so a report can never place, change or close anything. A plain summary written
by code stands in when no model can run (no key, no credits, an error).

Rows are claimed (`reported_at`) before the report is written, so a restart or a
second worker never reports the same run twice. Rows from before this existed
have no origin and are left alone, and so are Autopilot's, which keeps its own
journal.
"""
import json
import threading
import uuid
from datetime import datetime, timezone

import db
from psycopg.types.json import Json

TICK_S = 2.0
SETTLE_S = 2.0        # wait this long after the last of a batch ran
SOON_S = 10           # a sibling due within this many seconds is waited for
LATE_S = 3600         # something that ran over an hour ago (the server was down) is not news
CHAT_WAIT_S = 120     # a new chat is saved after its first reply finishes; wait for it

_stop = threading.Event()
_started = False
_lock = threading.Lock()


# ── where it was set up ───────────────────────────────────────────────────────
def origin_for(ctx) -> dict:
    """What execute_tool knows about who asked, stored on the row."""
    ctx = ctx or {}
    asked = str(ctx.get("last_user") or "")[:400]
    if ctx.get("goal_id"):
        return {"via": "goal"}
    cid = _uuid(ctx.get("chat_id"))
    if cid:
        return {"via": "chat", "chat_id": cid, "asked": asked}
    if ctx.get("report_to") == "telegram":
        return {"via": "telegram", "asked": asked}
    return {"via": "app"}


def _uuid(v):
    try:
        return str(uuid.UUID(str(v))) if v else None
    except (ValueError, TypeError, AttributeError):
        return None


# ── the loop ──────────────────────────────────────────────────────────────────
def start():
    global _started
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_loop, name="action-reports", daemon=True).start()


def stop():
    _stop.set()


def _loop():
    while not _stop.is_set():
        try:
            run_once()
        except Exception as e:
            print(f"[action-reports] {type(e).__name__}: {str(e)[:200]}", flush=True)
        _stop.wait(TICK_S)


def _key(row):
    o = row.get("origin") or {}
    return (str(row["user_id"]), o.get("via") or "app", o.get("chat_id") or "")


def run_once(background=True) -> int:
    """Report every finished batch that is ready. Returns how many batches went."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, user_id, account, action, params, status, result, origin, run_at, "
            "       executed_at, trigger_on, "
            "       extract(epoch FROM now() - executed_at) AS age "
            "FROM scheduled_actions "
            "WHERE reported_at IS NULL AND origin IS NOT NULL "
            "  AND coalesce(origin->>'via', '') <> 'goal' "
            "  AND status IN ('executed', 'failed') AND user_id IS NOT NULL "
            # a chat's or Telegram's watch is the assistant's to report (watch_ai.py)
            "  AND (trigger_on IS NULL OR coalesce(origin->>'via', '') NOT IN ('chat', 'telegram')) "
            "  AND executed_at > now() - make_interval(secs => %s) "
            "ORDER BY executed_at", (LATE_S,)).fetchall()
    groups = {}
    for r in rows:
        groups.setdefault(_key(r), []).append(r)
    sent = 0
    for (user_id, via, chat_id), batch in groups.items():
        if min(float(r["age"] or 0) for r in batch) < SETTLE_S:
            continue                       # one of them only just ran: others may follow
        if _siblings_pending(user_id, via, chat_id):
            continue
        chat_ok = True
        if chat_id:
            chat_ok = _chat_exists(chat_id, user_id)
            if not chat_ok and max(float(r["age"] or 0) for r in batch) < CHAT_WAIT_S:
                continue                   # a new chat not saved yet
        mine = _claim([r["id"] for r in batch])
        batch = [r for r in batch if r["id"] in mine]
        if not batch:
            continue
        sent += 1
        if background:
            threading.Thread(target=_report_safely, args=(batch, chat_ok),
                             name="action-report", daemon=True).start()
        else:
            _report_safely(batch, chat_ok)
    return sent


def _siblings_pending(user_id, via, chat_id) -> bool:
    """Anything from the same place still running, or due in a moment. Watches are
    not waited for: they may never fire."""
    if chat_id:
        cond, arg = "origin->>'chat_id' = %s", chat_id
    else:
        cond, arg = "origin->>'via' = %s AND origin->>'chat_id' IS NULL", via
    with db.connect() as conn:
        row = conn.execute(
            f"SELECT 1 FROM scheduled_actions WHERE user_id = %s AND {cond} "
            "AND (status = 'executing' OR (status = 'scheduled' AND trigger_on IS NULL "
            "     AND run_at <= now() + make_interval(secs => %s))) LIMIT 1",
            (user_id, arg, SOON_S)).fetchone()
    return bool(row)


def _chat_exists(chat_id, user_id) -> bool:
    with db.connect() as conn:
        return bool(conn.execute("SELECT 1 FROM chats WHERE id = %s AND user_id = %s",
                                 (chat_id, user_id)).fetchone())


def _claim(ids) -> set:
    with db.connect() as conn:
        got = conn.execute(
            "UPDATE scheduled_actions SET reported_at = now() "
            "WHERE id = ANY(%s) AND reported_at IS NULL RETURNING id", (list(ids),)).fetchall()
        conn.commit()
    return {r["id"] for r in got}


# ── one report ────────────────────────────────────────────────────────────────
def _report_safely(batch, chat_ok):
    try:
        report(batch, chat_ok)
    except Exception as e:
        print(f"[action-reports] report failed: {type(e).__name__}: {str(e)[:200]}", flush=True)


def _outcome(row):
    """(what the action returned, what set it off) for a time-scheduled row or a watch."""
    res = row.get("result")
    if row.get("trigger_on") and isinstance(res, dict) and "result" in res:
        return res.get("result"), res.get("triggered")
    return res, None


def _failed(row, out):
    return row["status"] == "failed" or (isinstance(out, dict) and bool(out.get("error")))


def _names(user_id, accounts):
    """account -> its name, as the chat's account chips call it."""
    try:
        import agent
        import user_session
        with user_session.as_user(user_id):
            rows = agent._complete_accounts([{"account": a} for a in accounts if a is not None], user_id)
        return {str(r.get("account")): r for r in rows if isinstance(r, dict)}
    except Exception:
        return {}


def _trim(v, limit=1200):
    try:
        s = json.dumps(v, default=str)
        return json.loads(s) if len(s) <= limit else s[:limit]
    except Exception:
        return str(v)[:limit]


def report(batch, chat_ok=True):
    user_id = str(batch[0]["user_id"])
    origin = batch[0].get("origin") or {}
    via, chat_id = origin.get("via") or "app", origin.get("chat_id")
    names = _names(user_id, sorted({r["account"] for r in batch if r.get("account") is not None}))

    facts, cards, symbols = [], [], []
    for r in batch:
        out, why = _outcome(r)
        params = dict(r.get("params") or {})
        acct = r.get("account")
        info = names.get(str(acct)) or {}
        facts.append({"account": acct, "account_name": info.get("type"),
                      "demo": (info.get("real") is False) or None,
                      "action": r["action"], "params": params,
                      "ok": not _failed(r, out), "result": _trim(out),
                      **({"triggered_by": _trim(why, 400)} if why else {})})
        cards.append({"id": f"sched-{r['id']}", "name": r["action"],
                      "input": {**params, **({"account": acct} if acct is not None else {})},
                      "result": out if isinstance(out, (dict, list)) else {"result": out}})
        sym = params.get("symbol") or (out.get("symbol") if isinstance(out, dict) else None)
        if sym and sym not in symbols:
            symbols.append(sym)

    text = write(user_id, origin.get("asked") or "", facts)
    ok = sum(1 for f in facts if f["ok"])
    bad = len(facts) - ok
    rid = uuid.uuid4().hex

    if via == "chat" and chat_id and chat_ok:
        msg = {"role": "assistant", "id": f"report-{rid}", "report": True, "text": text,
               "thinking": "", "actions": cards, "memory": [], "error": None, "done": True,
               "at": datetime.now(timezone.utc).isoformat()}
        try:
            with db.connect() as conn:
                conn.execute("UPDATE chats SET messages = messages || %s::jsonb, updated_at = now() "
                             "WHERE id = %s AND user_id = %s", (Json([msg]), chat_id, user_id))
                conn.commit()
        except Exception as e:
            print(f"[action-reports] chat not updated: {str(e)[:160]}", flush=True)
            chat_ok = False

    if via == "telegram":
        try:
            import registry
            ch = registry.get("telegram:goals")
            if ch:
                ch.send(user_id, text)
        except Exception as e:
            print(f"[action-reports] telegram not sent: {str(e)[:160]}", flush=True)

    title = ("Scheduled action done" if not bad else
             "Scheduled action failed" if not ok else
             f"Scheduled actions: {ok} done, {bad} failed")
    if len(facts) > 1 and not bad:
        title = f"Scheduled actions done ({len(facts)})"
    try:
        import market_alerts
        market_alerts.notify_user(
            user_id, f"report:{rid}", "action", title, _short(text), symbols=symbols[:3],
            url=f"/dashboard/{chat_id}" if (via == "chat" and chat_id and chat_ok) else "/scheduled-actions",
            sound="alert" if bad else "notice")
    except Exception as e:
        print(f"[action-reports] notice not stored: {str(e)[:160]}", flush=True)
    return text


def _short(text, limit=280):
    t = " ".join(str(text or "").split())
    return t if len(t) <= limit else t[:limit].rsplit(" ", 1)[0] + "..."


# ── the words ─────────────────────────────────────────────────────────────────
SYSTEM = (
    "You are Hexapus, the trading assistant in EntryStation. Earlier, the user asked you to "
    "schedule actions on their trading accounts, and you did. They have now run on the server, "
    "and you are writing the chat message that tells the user how it went.\n"
    "Use only the results given. For each account say what happened: what was opened, closed or "
    "changed, the symbol, side, size, fill price, stop and target when the result has them, and "
    "the position or order number. If it failed, give the reason in plain words. Name each "
    "account by its name and number, and say demo when it is one. Accounts with the same outcome "
    "can share a sentence. If a watch set it off, say what was reached.\n"
    "Keep it short: a few plain sentences, no headings, no tables, no em dashes. Write in the "
    "language the user wrote in. You cannot do anything in this message, so do not offer to, and "
    "never say you will do something next. Never invent a number that is not in the results."
)


def write(user_id, asked, facts) -> str:
    """The model's report, or the plain one when no model can run."""
    plain = plain_text(facts)
    try:
        import edition
        import billing
        if edition.metered():
            st = billing.get_state(user_id)
            if not st.get("active") or (st.get("credits") or 0) <= 0:
                return plain
        provider, model, key = _model(user_id)
        if not key:
            return plain
        prompt = (f"The user asked: {asked or '(not recorded)'}\n\n"
                  f"Results, one per scheduled action:\n{json.dumps(facts, default=str)}")
        text, usage = _ask(provider, model, key, SYSTEM, prompt)
        if usage:
            try:
                cost = billing.cost_of(usage, model)
                if cost:
                    billing.charge_cost(user_id, cost, "chat", provider=provider)
            except Exception:
                pass
        text = _clean(text)
        return text or plain
    except Exception as e:
        print(f"[action-reports] model did not write it: {type(e).__name__}", flush=True)
        return plain


def _model(user_id):
    """The model this user's chat runs on, the same pick the Telegram bot makes."""
    import ai_keys
    import billing
    try:
        provider, model, key = ai_keys.resolve(user_id, ai_keys.default_alias(user_id)
                                               or billing.DEFAULT_MODEL)
    except Exception:
        provider = model = key = None
    if not key:
        try:
            import autopilot
            provider, model, key, _how = autopilot.pick_model(user_id)
        except Exception:
            return None, None, None
    return provider, model, key


def _ask(provider, model, key, system, prompt):
    """One non-streaming call, no tools. Returns (text, usage)."""
    import ai_keys
    usage = {}
    if provider == "anthropic":
        import anthropic
        c = anthropic.Anthropic(api_key=key, timeout=ai_keys.LLM_TIMEOUT)
        # Generous: on a model that thinks, the ceiling covers the thinking too.
        m = c.messages.create(model=model, max_tokens=4000, system=system,
                              messages=[{"role": "user", "content": prompt}])
        text = "".join(b.text for b in m.content if getattr(b, "type", "") == "text")
        u = getattr(m, "usage", None)
        if u:
            usage = {"in": getattr(u, "input_tokens", 0), "out": getattr(u, "output_tokens", 0),
                     "cache_hit": getattr(u, "cache_read_input_tokens", 0) or 0}
        return text, usage
    import analysis_agent
    from openai import OpenAI
    c = OpenAI(api_key=key, base_url=ai_keys.base_url(provider),
               timeout=ai_keys.LLM_TIMEOUT, max_retries=1)
    r = c.chat.completions.create(model=model, messages=[{"role": "system", "content": system},
                                                         {"role": "user", "content": prompt}])
    text = r.choices[0].message.content or ""
    u = getattr(r, "usage", None)
    if u:
        usage = {"in": getattr(u, "prompt_tokens", 0), "out": getattr(u, "completion_tokens", 0),
                 "cache_hit": analysis_agent.cached_tokens(u)}
    return text, usage


def _clean(text):
    t = str(text or "").strip()
    return t.replace(" — ", ", ").replace("—", ", ").replace(" – ", ", ")


def _what(action, params):
    p = params or {}
    sym, side, vol = p.get("symbol"), p.get("side"), p.get("volume")
    if action == "place_order":
        return " ".join(str(x) for x in (side, vol, sym) if x) or "market order"
    if action == "pending_order":
        bits = " ".join(str(x) for x in (side, vol, sym) if x)
        return (bits + (f" at {p['price']}" if p.get("price") else "")) or "pending order"
    if action == "close":
        if p.get("position_id"):
            return f"close position {p['position_id']}"
        return f"close {sym}" if sym else "close all trades"
    what = str(action or "action").replace("_", " ")
    return f"{what} {sym}" if sym else what


def plain_text(facts) -> str:
    """What happened, written by code: the report when no model can run."""
    lines = []
    for f in facts:
        acct = f.get("account")
        who = f"{f.get('account_name')} ({acct})" if f.get("account_name") else f"account {acct}"
        what = _what(f.get("action"), f.get("params"))
        res = f.get("result") if isinstance(f.get("result"), dict) else {}
        if isinstance(res.get("order"), dict):          # an order comes back as {order: {...}}
            res = {**res, **res["order"]}
        if not f.get("ok"):
            why = (res or {}).get("error") or "no reason was given"
            lines.append(f"The scheduled {what} on {who} failed: {why}.")
            continue
        extra = []
        pid = res.get("position_id") or res.get("ticket") or res.get("ticket_id") or res.get("order_id")
        if pid and not isinstance(pid, (dict, list)):
            extra.append(f"number {pid}")
        price = res.get("price") or res.get("open_price")
        if price:
            extra.append(f"at {price}")
        lines.append(f"The scheduled {what} on {who} went through"
                     + (f", {', '.join(extra)}" if extra else "") + ".")
    return " ".join(lines) or "Your scheduled action has run."


# ── chats keep their reports ──────────────────────────────────────────────────
def keep_reports(chat_id, user_id, incoming):
    """A chat is saved whole by the browser. A report written into it while that
    browser was mid-turn would be wiped by the save that ends the turn, so any
    report the stored chat has and the incoming copy lacks is put back."""
    if not isinstance(incoming, list):
        return incoming
    try:
        with db.connect() as conn:
            row = conn.execute("SELECT messages FROM chats WHERE id = %s AND user_id = %s",
                               (chat_id, user_id)).fetchone()
    except Exception:
        return incoming
    stored = (row or {}).get("messages") or []
    have = {m.get("id") for m in incoming if isinstance(m, dict) and m.get("id")}
    lost = [m for m in stored if isinstance(m, dict) and m.get("report") and m.get("id")
            and m["id"] not in have]
    return incoming + lost if lost else incoming
