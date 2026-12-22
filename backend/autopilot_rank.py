"""Today's top 10: what Autopilot trades, chosen by a full analysis of every instrument.

Goals used to choose what to look at from movement alone: a rotating screen of prices and
ranges. The owner (21 Dec): "make the autopilot find trading instruments by asking Hexapus to
full analyse all the instruments first and find say top 10 instruments to trade today, then it
must trade those ... the recheck must be done regularly, maybe within each 4 hour interval".

So, once per account and shared by every goal and the Continuum desk on it:

  * every tradable instrument in the scan (the majors, the minors, BTC and ETH, the indices) is
    run through the user's own Full Market Analysis agent, the one Hexapus uses;
  * each analysis is read for its direction and its own "Confidence: N/5" (no extra model call:
    the Respond node is always told to end with it), and ranked;
  * again every four hours, while a goal or a Continuum desk is on for that account.

Each goal then re-ranks that one shared scan through its own limits (the categories or
instruments the client allowed) and keeps its best ten. Nothing here decides a trade: the goal
still reads the market and chooses; it just chooses from these.
"""
from __future__ import annotations

import re
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Json

import db

EVERY_S = 4 * 3600          # a fresh ranking every four hours
FRESH_S = 6 * 3600          # older than this and goals go back to the plain screen
RETRY_S = 30 * 60           # after a failed run
STUCK_S = 3600              # a run still "running" after this was cut off (a restart)
CHECK_S = 30                # how often the worker looks: a goal switched on is ranked within this
JUST_ON_S = 10 * 60          # a ranking begun this recently is enough for an account just switched on
TOP = 10
THREADS = 4                 # analyses at once, per account
ACCOUNTS_AT_ONCE = 2        # accounts ranked at once, across the instance
KEEP = 30                   # rankings kept per account

_MAJORS = ("EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDJPY", "USDCHF", "USDCAD")
_MINORS = ("EURGBP", "EURJPY", "EURCHF", "EURAUD", "EURCAD", "EURNZD", "GBPJPY", "GBPCHF",
           "GBPAUD", "GBPCAD", "GBPNZD", "AUDJPY", "AUDCHF", "AUDCAD", "AUDNZD", "NZDJPY",
           "NZDCHF", "NZDCAD", "CADJPY", "CADCHF", "CHFJPY")
_CRYPTO = ("BTCUSD", "ETHUSD")
_INDICES = ("US30", "US500", "USTEC", "DE30", "UK100", "JP225", "AUS200", "FR40", "HK50", "STOXX50")
SCAN = ([(n, "majors") for n in _MAJORS] + [(n, "minors") for n in _MINORS]
        + [(n, "crypto") for n in _CRYPTO] + [(n, "indices") for n in _INDICES])

GROUP_WORDS = {"majors": "Major pair", "minors": "Minor pair", "crypto": "Crypto", "indices": "Index"}

_lock = threading.Lock()
_running: set = set()
_BOOT = datetime.now(timezone.utc)    # runs begun before this were cut off by a restart
_slots = threading.BoundedSemaphore(ACCOUNTS_AT_ONCE)


# ── reading one analysis ──────────────────────────────────────────────────────
_CONF = re.compile(r"confidence[^0-9\n]{0,16}([0-5])(?:\s*(?:/|out of)\s*5)?", re.I)
_BIAS = re.compile(r"bias[\s*:_\-]{0,8}(bullish|bearish|neutral)", re.I)
_CONV = re.compile(r"(?:conviction[^a-z\n]{0,12}(low|medium|high))|(?:\b(low|medium|high)[\s\-]+conviction)", re.I)
_SETUP = re.compile(r"trade setup", re.I)
_LONG = re.compile(r"\b(buy|long)\b", re.I)
_SHORT = re.compile(r"\b(sell|short)\b", re.I)
_NO_TRADE = re.compile(r"\bno trade\b", re.I)
CONVICTION = {"high": 3, "medium": 2, "low": 1}


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_#`>]+", "", text or "")).strip()


def read_of(text: str) -> dict:
    """An analysis's own verdict: direction, its Confidence N/5, its conviction, and the trade
    setup in a line. From the text the Respond node is told to write; never a model call."""
    t = text or ""
    confs = _CONF.findall(t)
    conf = int(confs[-1]) if confs else None
    b = _BIAS.search(t)
    bias = b.group(1).lower() if b else None
    c = _CONV.search(t)
    conviction = (c.group(1) or c.group(2)).lower() if c else None
    m = _SETUP.search(t)
    setup = t[m.end():] if m else t[-700:]
    if _NO_TRADE.search(setup):
        direction = "none"
    else:
        lo, sh = _LONG.search(setup), _SHORT.search(setup)
        if lo and (not sh or lo.start() < sh.start()):
            direction = "buy"
        elif sh:
            direction = "sell"
        else:
            direction = {"bullish": "buy", "bearish": "sell"}.get(bias or "", "none")
    if direction == "none" and conf is not None:
        conf = min(conf, 1)
    return {"direction": direction, "confidence": conf, "conviction": conviction, "bias": bias,
            "setup": _plain(setup)[:320]}


def score(row: dict) -> float:
    """Its own confidence first, then its conviction, then whether it has a side at all, then
    where the side-by-side comparison put it (`cmp`, 0 to just under 1): most analyses grade a
    decent setup 3 of 5, and without it the ties fell in alphabetical order."""
    if row.get("error"):
        return -1.0
    return ((row.get("confidence") or 0) * 10 + CONVICTION.get(row.get("conviction") or "", 0)
            + (1 if row.get("direction") in ("buy", "sell") else 0) + float(row.get("cmp") or 0))


_COMPARE_SYSTEM = (
    "You compare trade setups, each from a separate full analysis of one instrument (price, "
    "indicators, news, calendar, central banks, positioning), to choose what to trade today. Order "
    "ALL the symbols you are given from the best trade to take now to the worst: weigh how clear and "
    "ripe the setup is, its reward against its risk, and how well the evidence agrees. A 'no trade' "
    'goes last. Answer as JSON: {"order": ["SYMBOL", ...]} with every symbol exactly once.')


def compare(ctx, rows: list) -> tuple[dict, float]:
    """One cheap call that reads every setup side by side and orders them. Returns
    ({symbol: cmp in [0, 1)}, cost). Nothing when it fails: the ranking stands without it."""
    import analysis_agent
    import billing
    import random
    ok = [r for r in rows if not r.get("error")]
    if len(ok) < 2:
        return {}, 0.0
    shown = ok[:]
    random.shuffle(shown)                 # the order they are listed in must not be the order chosen
    lines = "\n".join(f"{r['symbol']} | {r.get('direction')} | confidence {r.get('confidence')}/5 | "
                      f"conviction {r.get('conviction') or '?'} | {r.get('setup') or ''}" for r in shown)
    c = dict(ctx, _usage={"in": 0, "out": 0, "cache_hit": 0, "calls": 0})
    try:
        out = analysis_agent._llm(c, {}, _COMPARE_SYSTEM, lines, want_json=True) or {}
    except Exception:
        out = {}
    cost = 0.0
    try:
        cost = billing.cost_of(c.get("_usage"), c.get("_usage_model") or c.get("model")) if c.get("_usage") else 0.0
    except Exception:
        pass
    have = {r["symbol"].upper(): r["symbol"] for r in ok}
    order = [have[str(x).upper()] for x in (out.get("order") or []) if str(x).upper() in have]
    order = list(dict.fromkeys(order))
    n = len(ok)
    return {sym: round((n - i) / (n + 1), 4) for i, sym in enumerate(order)}, float(cost or 0)


def rank(rows: list) -> list:
    out = sorted(rows, key=lambda r: (-score(r), r.get("name") or ""))
    for i, r in enumerate(out, 1):
        r["rank"] = i
        r["score"] = score(r)
    return out


# ── storage ───────────────────────────────────────────────────────────────────
def latest(user_id, account, done_only=True) -> dict | None:
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM instrument_rankings WHERE user_id = %s AND account = %s"
            + (" AND status = 'done'" if done_only else "") + " ORDER BY started_at DESC LIMIT 1",
            (str(user_id), str(account))).fetchone()


def _start_row(user_id, account) -> str:
    with db.connect() as conn:
        r = conn.execute("INSERT INTO instrument_rankings (user_id, account) VALUES (%s, %s) RETURNING id",
                         (str(user_id), str(account))).fetchone()
        conn.commit()
    return str(r["id"])


def _finish(rid, status, rows=None, considered=0, skipped=None, cost=0.0, note=None, user_id=None, account=None):
    with db.connect() as conn:
        conn.execute(
            "UPDATE instrument_rankings SET status = %s, rows = %s, considered = %s, skipped = %s, "
            "cost_usd = %s, note = %s, finished_at = now() WHERE id = %s",
            (status, Json(rows or []), considered, Json(skipped or []), round(float(cost or 0), 6), note, rid))
        if user_id and account:
            conn.execute(
                "DELETE FROM instrument_rankings WHERE user_id = %s AND account = %s AND id NOT IN "
                "(SELECT id FROM instrument_rankings WHERE user_id = %s AND account = %s "
                " ORDER BY started_at DESC LIMIT %s)",
                (str(user_id), str(account), str(user_id), str(account), KEEP))
        conn.commit()


# ── one ranking ───────────────────────────────────────────────────────────────
def _agent(user_id):
    """The user's own Full Market Analysis agent (the one Hexapus has), else the shipped one."""
    import default_agents
    tpl = default_agents._template()
    with db.connect() as conn:
        r = conn.execute("SELECT id, flow FROM analysis_agents WHERE user_id = %s AND name = %s "
                         "ORDER BY created_at LIMIT 1", (str(user_id), tpl["name"])).fetchone()
    if r and (r["flow"] or {}).get("nodes"):
        return r["flow"], str(r["id"])
    return default_agents.fit(tpl["flow"]), None


def _todo(t, scan=None) -> tuple[list, list]:
    """(instruments to analyse now, the ones left out and why), as this broker names them. `scan`
    is a part of SCAN ((name, group) pairs); the whole of it by default."""
    import autopilot_hunt as hunt
    import market_hours
    rows = t.instruments() or []
    cats = {str(i.get("symbol")).upper(): i.get("category") for i in rows}
    todo, skipped = [], []
    for name, group in (scan or SCAN):
        sym = hunt.resolve(t, name, rows)
        if not sym:
            skipped.append({"name": name, "why": "not offered on this account"})
            continue
        if not market_hours.is_open(sym, cats.get(str(sym).upper())):
            skipped.append({"name": sym, "why": "its market is closed"})
            continue
        why = hunt.untradable(t, sym)
        if why:
            skipped.append({"name": sym, "why": why})
            continue
        todo.append((name, sym, group))
    return todo, skipped


def run(user_id, account, log=print) -> dict | None:
    """Rank everything for one account now. None when a run for it is already going."""
    key = (str(user_id), str(account))
    with _lock:
        if key in _running:
            return None
        _running.add(key)
    try:
        with _slots:
            return _run(user_id, account, log)
    finally:
        with _lock:
            _running.discard(key)


def _run(user_id, account, log):
    import analysis_agent
    import autopilot
    import billing
    import trading_api
    import user_session
    rid = _start_row(user_id, account)
    began = _time.time()
    try:
        with user_session.as_user(user_id):
            todo, skipped = _todo(trading_api.trader(account=str(account)))
    except Exception as e:
        _finish(rid, "failed", note=f"could not read the account's instruments: {str(e)[:200]}")
        return None
    if not todo:
        _finish(rid, "failed", skipped=skipped, note="nothing in the scan is open to trade right now")
        return None
    provider, model, key, how = autopilot.pick_model(user_id)
    if not (provider and model and key):
        _finish(rid, "failed", skipped=skipped, note=how)
        return None
    base = {"provider": provider, "api_key": key, "model": model, "user_id": str(user_id), "agent_tools": {}}
    base.update(autopilot._analyst_ctx(user_id, provider, model) or {})
    flow, agent_id = _agent(user_id)
    day = datetime.now(timezone.utc).strftime("%A %d %B %Y")

    def one(item):
        name, sym, group = item
        request = (f"{name}: full analysis for trading today ({day} UTC). Is there a trade worth "
                   f"taking on {name} now, and how good is it?")
        ctx = dict(base, last_user=request)
        row = {"symbol": sym, "name": name, "group": group, "at": datetime.now(timezone.utc).isoformat()}
        try:
            with user_session.as_user(user_id):
                res = analysis_agent.run_flow(flow, request, ctx, agent_id=agent_id, source="ranking")
        except Exception as e:
            return {**row, "error": str(e)[:200]}, 0.0
        cost = float(res.get("cost_usd") or 0)
        if res.get("error") and not res.get("response"):
            return {**row, "error": str(res["error"])[:200]}, cost
        return {**row, **read_of(res.get("response") or "")}, cost

    with ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="rank") as ex:
        done = list(ex.map(one, todo))
    rows = [r for r, _ in done]
    cost = sum(c for _, c in done)
    places, extra = compare(base, rows)
    cost += extra
    for r in rows:
        if r["symbol"] in places:
            r["cmp"] = places[r["symbol"]]
    rows = rank(rows)
    try:
        if cost:
            billing.charge_cost(user_id, cost, "autopilot-ranking", provider=provider)
    except Exception:
        pass
    ok = [r for r in rows if not r.get("error")]
    if not ok:
        _finish(rid, "failed", rows=rows, considered=len(todo), skipped=skipped, cost=cost,
                note=f"every analysis failed, the first: {rows[0].get('error') if rows else 'none ran'}",
                user_id=user_id, account=account)
        return None
    _finish(rid, "done", rows=rows, considered=len(todo), skipped=skipped, cost=cost,
            note=f"{len(ok)} of {len(todo)} analysed in {round(_time.time() - began)}s",
            user_id=user_id, account=account)
    log(f"[ranking] {account}: {len(ok)} of {len(todo)} ranked, top "
        f"{', '.join(r['symbol'] for r in ok[:TOP])} (${cost:.4f})")
    return latest(user_id, account)


# ── what a goal, or a desk, trades from ───────────────────────────────────────
def top_for(user_id, account, limits: dict | None = None, n: int = TOP) -> dict | None:
    """The account's latest ranking re-ranked through these limits (a goal's `hard`, or a desk's
    mandate): only what they allow, best first, at most `n`. None when there is no ranking fresh
    enough, or nothing in it is allowed, so the caller falls back to its plain screen."""
    import autopilot_hunt as hunt
    r = latest(user_id, account)
    if not r or not r["finished_at"]:
        return None
    age = (datetime.now(timezone.utc) - r["finished_at"]).total_seconds()
    if age > FRESH_S:
        return None
    limits = limits or {}
    rows = [x for x in (r["rows"] or []) if not x.get("error") and hunt.allowed(x.get("symbol"), limits)]
    if not rows:
        return None
    rows = rank([dict(x) for x in rows])[:n]
    nxt = r["finished_at"] + timedelta(seconds=EVERY_S)
    return {"ranked_at": r["finished_at"].isoformat(), "next_ranking_after": nxt.isoformat(),
            "considered": r["considered"], "top": rows}


def for_goal(goal) -> dict | None:
    hard = (goal.get("plan") or {}).get("hard") or {}
    acct = (hard.get("accounts") or [None])[0]
    if not acct:
        return None
    try:
        return top_for(goal["user_id"], acct, hard)
    except Exception:
        return None


def brief_rows(top: dict | None) -> list:
    """The top ten as the model reads them: one short line of facts each."""
    return [{"rank": i, "symbol": x.get("symbol"), "group": GROUP_WORDS.get(x.get("group"), x.get("group")),
             "direction": x.get("direction"), "confidence_of_5": x.get("confidence"),
             "conviction": x.get("conviction"), "setup": x.get("setup"), "analysed_at": str(x.get("at"))[11:16]}
            for i, x in enumerate((top or {}).get("top") or [], 1)]


# ── the schedule ──────────────────────────────────────────────────────────────
def _reopened(last) -> bool:
    """Was this ranking made while markets were shut that are open now? Only what can be traded
    is analysed (closed markets are skipped, so a weekend ranks only BTC and ETH), and when the FX
    week reopens that weekend list is replaced at once rather than up to four hours later."""
    import market_hours
    shut = any((s or {}).get("why") == "its market is closed" for s in (last.get("skipped") or []))
    return shut and market_hours.fx_open()


def active() -> set:
    """(user, account) pairs trading is on for: a goal running on it, or a Continuum desk on."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT user_id, plan->'hard'->'accounts'->>0 AS account FROM goals "
            "WHERE status IN ('live', 'thinking', 'needs_user') "
            "UNION SELECT DISTINCT user_id, settings->>'account' FROM continuum "
            "WHERE enabled AND COALESCE(settings->>'account', '') <> ''").fetchall()
    return {(str(r["user_id"]), str(r["account"])) for r in rows if r["account"]}


def due(on: set, just_on: set = frozenset()) -> list:
    """Which of the accounts trading is on for need a ranking now. Nothing runs for an account
    with trading off (owner, 21 Dec: "the run should only be made if trading is enabled"). One
    just switched on is ranked at once, whatever an older ranking from before says, unless one
    began in the last few minutes; the others every four hours."""
    out, now = [], datetime.now(timezone.utc)
    for uid, acct in sorted(on):
        last = latest(uid, acct, done_only=False)
        if last:
            since = (now - last["started_at"]).total_seconds()
            if last["status"] == "running" and since < STUCK_S:
                continue
            if (uid, acct) in just_on:
                if since < JUST_ON_S:
                    continue
            elif last["status"] == "done" and since < EVERY_S and not _reopened(last):
                continue
            elif last["status"] == "failed" and since < RETRY_S:
                continue
        out.append((uid, acct))
    return out


def _loop():
    _time.sleep(90)                       # let the app finish booting
    try:
        with db.connect() as conn:
            # Only runs begun before this process started: one started since (a goal switched on,
            # or the admin's run-now in the first minute and a half) is alive and must be left be.
            conn.execute("UPDATE instrument_rankings SET status = 'failed', finished_at = now(), "
                         "note = 'cut off by a restart' WHERE status = 'running' AND started_at < %s",
                         (_BOOT,))
            conn.commit()
    except Exception:
        pass
    before = None                         # what was on at the last look; None until the first
    while True:
        try:
            on = active()
            just_on = (on - before) if before is not None else set()
            before = on
            for uid, acct in due(on, just_on):
                with _lock:
                    busy = (uid, acct) in _running
                if not busy:
                    threading.Thread(target=run, args=(uid, acct), daemon=True, name="ranking").start()
        except Exception as e:
            print(f"[ranking] schedule check failed: {e!r}", flush=True)
        _time.sleep(CHECK_S)


def start():
    threading.Thread(target=_loop, daemon=True, name="ranking-schedule").start()
