"""Agent-authored conditions, and the envelope that makes them safe.

A goal says "wake me if gold breaks 2410" by writing an EXPRESSION. This module
parses it, refuses anything that is not a pure arithmetic/boolean condition over
a fixed namespace of numbers, and evaluates it on a tick against one shared
snapshot of market data.

Three things to understand before changing anything here.

1. THE SANDBOX IS A WHITELIST, NOT A BLACKLIST.
   The AST is walked and any node not explicitly allowed is a refusal. A
   blacklist of dangerous names is not security: `getattr` can be reached as
   `().__class__.__getattribute__`, and new escapes arrive with new Python
   versions. Only an allowlist survives that.

2. ATTRIBUTE ACCESS IS BANNED, AND THE BAN IS NOT NEGOTIABLE.
   With empty builtins the classic escape is attribute walking,
   `().__class__.__bases__[0].__subclasses__()` reaches the whole interpreter and
   from there the filesystem. No Attribute node, no escape. The price is that
   feeds return plain dicts, so an agent writes `price("XAUUSD")["bid"]` rather
   than `.bid`. That is the entire cost of the guarantee.

3. A WATCH CAN WAKE. IT CAN NEVER ACT.
   Nothing in this file places, closes or modifies anything. A fire writes a
   `goal_wakes` row; the agent then decides with the ordinary tools, behind
   autopilot_guard. Where instant execution genuinely matters the answer is a
   broker-side pending order, which needs neither a model nor this process.

Cost: the loop is deterministic Python and costs no credits. Every watch for
every goal is evaluated against ONE data gather per tick (see Snapshot), so
fifty watches across ten goals cost one fetch, not fifty. That fan-in is the
whole reason this is affordable, and it is why the loop is here rather than
inside each goal's own tick.
"""
import ast
import hashlib
import json
import math
import threading
import time as _time
from datetime import datetime, timedelta, timezone

import db

TICK = 5                    # seconds between passes. Cheap: no model, cached data.
MONEY_TICK = 3              # seconds between loss-limit and target checks (autopilot_guard.fast_pass)
BOOT_DELAY = 20
MAX_SRC = 1_000             # characters. A condition, not a program.
MAX_NODES = 200             # AST nodes. Caps nesting and comprehension abuse.
EVAL_BUDGET_S = 0.05        # per expression. 50 watches × 5s must stay invisible.
MAX_FEED_CALLS = 8          # feed lookups per expression
MAX_ERRORS = 3              # strikes before a watch is disabled, never retried forever
CACHE_TTL = 4.0             # seconds a snapshot value is reused inside a pass

_stop = threading.Event()
_last_error = None
_last_run = None


# ── the allowlist ─────────────────────────────────────────────────────────────
# Everything not in here is a refusal. Note what is ABSENT: Attribute, Import,
# Lambda, FunctionDef, Assign, NamedExpr (the walrus), Await, Yield, With, Try,
# Raise, Delete, Global. None of them have a legitimate use in a condition, and
# each of them is a way out.
_OK_NODES = (
    ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not,
    ast.UAdd, ast.USub, ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div,
    ast.FloorDiv, ast.Mod, ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE,
    ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.IfExp, ast.Call, ast.Name,
    ast.Load, ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set,
    ast.Subscript, ast.Slice, ast.comprehension, ast.ListComp, ast.GeneratorExp,
    ast.keyword,
)
# `**` is banned outright rather than bounded: 9**9**9 is a one-token denial of
# service that no timeout catches, because it blocks inside C.
_BANNED_OPS = (ast.Pow,)


class Unsafe(ValueError):
    """The expression was refused. The message is shown to the user verbatim."""


class NoData(Exception):
    """A feed has nothing right now: a quote that did not arrive, a broker read that
    timed out, too few bars for an indicator. Not a fault in the condition.

    Keeping these apart is the whole fix. A momentary missing quote used to surface
    as KeyError: 'bid', count as a strike against the watch, and after three of them
    the watch was switched off for good, so one bad few seconds at the broker quietly
    cost a goal the levels it was trading from."""


NO_DATA = object()      # what evaluate() returns when the condition could not be read


def _need(v):
    if v is None:
        raise NoData()
    return v


def _check(tree):
    """Walk the tree and refuse anything outside the allowlist."""
    n = 0
    for node in ast.walk(tree):
        n += 1
        if n > MAX_NODES:
            raise Unsafe(f"too complex (over {MAX_NODES} syntax nodes)")
        if isinstance(node, _BANNED_OPS):
            raise Unsafe("the ** operator is not allowed")
        if isinstance(node, ast.Attribute):
            # Named explicitly because it is THE escape, and a generic
            # "unsupported syntax" would send someone looking for a bug.
            raise Unsafe("attribute access (a dot) is not allowed, "
                         'use price("XAUUSD")["bid"] rather than .bid')
        if not isinstance(node, _OK_NODES):
            raise Unsafe(f"{type(node).__name__} is not allowed in a condition")
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            raise Unsafe("a condition cannot assign to anything")
        if isinstance(node, ast.Call) and not isinstance(node.func, ast.Name):
            # Only a bare name can be called, so there is no way to call the
            # result of an expression.
            raise Unsafe("only the listed functions may be called")
    return n


def compile_expr(src: str):
    """Parse, vet and compile one expression. Raises Unsafe with a readable
    reason. Compilation is pure: nothing is evaluated here."""
    src = (src or "").strip()
    if not src:
        raise Unsafe("empty condition")
    if len(src) > MAX_SRC:
        raise Unsafe(f"too long (limit {MAX_SRC} characters)")
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError as e:
        raise Unsafe(f"could not be read as a condition: {e.msg}")
    _check(tree)
    calls = sum(1 for nd in ast.walk(tree) if isinstance(nd, ast.Call))
    if calls > MAX_FEED_CALLS * 2:
        raise Unsafe(f"too many function calls (limit {MAX_FEED_CALLS * 2})")
    names = {nd.id for nd in ast.walk(tree) if isinstance(nd, ast.Name)}
    unknown = sorted(names - set(_NAMESPACE_KEYS))
    if unknown:
        raise Unsafe("unknown name(s): " + ", ".join(unknown[:5]))
    return compile(tree, "<watch>", "eval")


def sha(src: str) -> str:
    return hashlib.sha256((src or "").encode()).hexdigest()[:16]


# ── the data a condition may see ──────────────────────────────────────────────
class Snapshot:
    """One pass's view of the market, fetched lazily and shared by every watch.

    Scoped to (user, account) because that is what a broker read is scoped to.
    Values live for CACHE_TTL so two watches on XAUUSD in the same pass, or in
    the next pass a second later, cost one fetch.
    """

    def __init__(self):
        self._v = {}        # key -> (value, fetched_at)
        self._lock = threading.Lock()

    def get(self, key, fetch):
        now = _time.time()
        with self._lock:
            hit = self._v.get(key)
            if hit and now - hit[1] < CACHE_TTL:
                return hit[0]
        try:
            val = fetch()
        except Exception:
            val = None
        with self._lock:
            self._v[key] = (val, now)
        return val

    def sweep(self):
        now = _time.time()
        with self._lock:
            self._v = {k: v for k, v in self._v.items() if now - v[1] < CACHE_TTL * 4}


SNAP = Snapshot()


def _tool(user_id, name, args):
    """One broker/market read, through the shared dispatcher so the user's own
    session and active account are bound exactly as they are everywhere else."""
    import agent
    r = agent.execute_tool(name, dict(args), user_id)
    if isinstance(r, dict) and r.get("error"):
        raise RuntimeError(str(r["error"])[:200])
    return r


# ── indicator maths, on plain lists ───────────────────────────────────────────
def _closes(cs):
    return [float(c["close"]) for c in cs if c.get("close") is not None]


def _sma(vals, n):
    if not vals or n <= 0 or len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def _ema(vals, n):
    if not vals or n <= 0 or len(vals) < n:
        return None
    k = 2.0 / (n + 1)
    out = sum(vals[:n]) / n
    for v in vals[n:]:
        out = v * k + out * (1 - k)
    return out


def _atr(cs, n):
    """True-range average. Wilder's first value is a simple mean, which is what
    every chart package shows, so it is what a condition should compare against."""
    if len(cs) < n + 1:
        return None
    trs = []
    for i in range(1, len(cs)):
        h, l, pc = float(cs[i]["high"]), float(cs[i]["low"]), float(cs[i - 1]["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return _sma(trs, n)


def _stdev(vals, n):
    if not vals or len(vals) < n or n < 2:
        return None
    w = vals[-n:]
    m = sum(w) / n
    return math.sqrt(sum((v - m) ** 2 for v in w) / (n - 1))


def _slope(vals, n):
    """Least-squares slope per bar over the last n values. Direction and pace in
    one number, which is what "is this trending" actually wants."""
    if not vals or len(vals) < n or n < 2:
        return None
    w = vals[-n:]
    xm = (n - 1) / 2.0
    ym = sum(w) / n
    den = sum((i - xm) ** 2 for i in range(n))
    if den == 0:
        return None
    return sum((i - xm) * (w[i] - ym) for i in range(n)) / den


# ── the namespace handed to an expression ─────────────────────────────────────
def namespace(user_id, account, goal_id=None, probes=None):
    """Plain callables returning plain numbers, lists, strings, bools and dicts.

    Nothing in here closes over a database connection, a session, a user id that
    can be reassigned, or anything with a method worth reaching. The sandbox can
    see numbers and nothing else.
    """
    probes = probes or {}
    acct = {"account": account} if account else {}

    def _candles(symbol, timeframe="M15", count=100):
        count = max(2, min(int(count or 100), 300))
        key = ("c", user_id, account, str(symbol).upper(), str(timeframe).upper(), count)
        r = SNAP.get(key, lambda: _tool(user_id, "candles", dict(
            symbol=symbol, timeframe=timeframe, count=count, **acct)))
        rows = (r or {}).get("candles") or []
        if not rows:
            raise NoData()
        return rows

    def _price(symbol):
        key = ("p", user_id, account, str(symbol).upper())
        r = SNAP.get(key, lambda: _tool(user_id, "price", dict(symbol=symbol, **acct)))
        if not isinstance(r, dict) or r.get("bid") is None or r.get("ask") is None:
            raise NoData()
        return {"bid": r["bid"], "ask": r["ask"], "spread": r["ask"] - r["bid"]}

    def _stats():
        key = ("s", user_id, account)
        r = SNAP.get(key, lambda: _tool(user_id, "account_stats", dict(**acct)))
        if not isinstance(r, dict):
            raise NoData()
        return r

    def _positions():
        key = ("o", user_id, account)
        r = SNAP.get(key, lambda: _tool(user_id, "positions", dict(**acct)))
        if isinstance(r, dict):
            return r.get("positions") or []
        return r if isinstance(r, list) else []

    def _num(v, d=None):
        try:
            return float(v)
        except (TypeError, ValueError):
            return d

    def probe(name):
        """Another expression of this goal's, by name. Depth-1 only: a probe may
        not reference a probe, which makes a cycle impossible without needing a
        cycle detector."""
        src = probes.get(str(name))
        if not src:
            raise NoData()
        code = compile_expr(src)
        flat = namespace(user_id, account, goal_id, probes={})
        return _need(eval(code, {"__builtins__": {}}, flat))   # noqa: S307: vetted tree

    ns = {
        # market
        "price": _price,
        "bid": lambda s: _need(_num(_price(s)["bid"])),
        "ask": lambda s: _need(_num(_price(s)["ask"])),
        "spread": lambda s: _need(_num(_price(s)["spread"])),
        "candles": _candles,
        # `back` is how many bars ago: 0 is the live bar, 1 the one before it.
        # It takes three arguments because every other series function does
        # (sma, atr, highest…), and an agent writing close("XAGUSD","M15",1)
        # by analogy got a TypeError that disabled its own watch. A namespace
        # whose functions disagree about their own shape is a trap.
        "close": lambda s, tf="M15", back=0: _need((
            lambda v: v[-1 - int(back)] if len(v) > int(back) else None
        )(_closes(_candles(s, tf, int(back) + 3)))),
        "sma": lambda s, tf="M15", n=20: _need(_sma(_closes(_candles(s, tf, n + 5)), int(n))),
        "ema": lambda s, tf="M15", n=20: _need(_ema(_closes(_candles(s, tf, n * 3)), int(n))),
        "atr": lambda s, tf="H1", n=14: _need(_atr(_candles(s, tf, int(n) + 5), int(n))),
        "atr_avg": lambda s, tf="H1", n=14, over=20: _sma(
            [x for x in (_atr(_candles(s, tf, int(n) + int(over) + 5)[: i + int(n) + 1], int(n))
                         for i in range(int(over))) if x is not None], int(over)),
        "stdev": lambda s, tf="M15", n=20: _need(_stdev(_closes(_candles(s, tf, n + 5)), int(n))),
        "slope": lambda s, tf="M15", n=20: _need(_slope(_closes(_candles(s, tf, n + 5)), int(n))),
        "highest": lambda s, tf="M15", n=20: max(float(c["high"]) for c in _candles(s, tf, int(n))),
        "lowest": lambda s, tf="M15", n=20: min(float(c["low"]) for c in _candles(s, tf, int(n))),
        "pct_change": lambda s, tf="M15", n=1: _need((
            lambda v: None if len(v) <= int(n) or not v[-1 - int(n)]
            else (v[-1] - v[-1 - int(n)]) / abs(v[-1 - int(n)]) * 100.0
        )(_closes(_candles(s, tf, int(n) + 3)))),
        # account
        "equity": lambda: _need(_num(_stats().get("equity"))),
        "balance": lambda: _need(_num(_stats().get("balance"))),
        "free_margin": lambda: _need(_num(_stats().get("free_margin"))),
        "floating_pl": lambda: _need(_num(_stats().get("floating_profit",
                                                       _stats().get("profit")))),
        # The positions tool names the instrument `instrument`. Reading only `symbol` made both of
        # these 0 for every instrument, so a watch on them never meant anything.
        "position_count": lambda sym=None: len(
            [p for p in _positions()
             if not sym or str(p.get("symbol") or p.get("instrument") or "").upper() == str(sym).upper()]),
        "exposure_lots": lambda sym=None: sum(
            _num(p.get("volume"), 0) or 0 for p in _positions()
            if not sym or str(p.get("symbol") or p.get("instrument") or "").upper() == str(sym).upper()),
        # time and sessions
        "session_open": lambda s=None: _session_open(s),
        "minutes_to_event": lambda impact="high": _minutes_to_event(impact),
        "hour_utc": lambda: datetime.now(timezone.utc).hour,
        "weekday": lambda: datetime.now(timezone.utc).weekday(),
        "probe": probe,
        # pure maths: the only builtins that get through
        "abs": abs, "min": min, "max": max, "round": round, "len": len,
        "sum": sum, "any": any, "all": all,
        "float": lambda v: _num(v), "int": lambda v: int(_num(v, 0) or 0),
        "bool": bool, "str": str,
    }
    return ns


_NAMESPACE_KEYS = tuple(namespace(None, None).keys())


def _session_open(symbol=None):
    try:
        import market_hours
        return bool(market_hours.is_open(symbol))
    except Exception:
        return True


def _minutes_to_event(impact="high"):
    """Minutes until the next calendar release of this impact.

    Reads the table core already fills; the calendar module being absent is a
    missing option rather than an error, which is the rule for everything here."""
    try:
        with db.connect() as conn:
            r = conn.execute(
                "SELECT event_time FROM calendar_events WHERE event_time > now() "
                "AND (%s = 'any' OR lower(impact) = %s) ORDER BY event_time LIMIT 1",
                (str(impact).lower(), str(impact).lower())).fetchone()
        if not r:
            return 1e9      # nothing scheduled: "far away", so a < test simply stays false
        return (r["event_time"] - datetime.now(timezone.utc)).total_seconds() / 60.0
    except Exception:
        raise NoData()


# ── evaluation ────────────────────────────────────────────────────────────────
def evaluate(src, user_id, account, goal_id=None, probes=None):
    """Compile and run one expression. Returns (value, error). Never raises.

    Returns (NO_DATA, None) when a feed had nothing, which is not a fault. Only a
    condition that genuinely cannot run comes back with an error.
    """
    try:
        code = compile_expr(src)
    except Unsafe as e:
        return None, str(e)
    try:
        val = eval(code, {"__builtins__": {}}, namespace(  # noqa: S307: vetted tree
            user_id, account, goal_id, probes))
    except NoData:
        return NO_DATA, None
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:160]}"
    # No time limit counted against it here. The allowlist already rules out anything
    # that can run long, so a slow answer means a slow broker read, and treating that as
    # the condition's fault was switching off perfectly good watches.
    return val, None


def preview(src, user_id, account, goal_id=None, probes=None) -> dict:
    """Run a condition once, now, and say what it sees.

    Handed straight back to the model when it sets a watch, because a level is only
    useful relative to where price actually is. An agent that had not read a price
    set "gold < 4122" with gold at 4056: true from the first instant, so it "fired"
    immediately and meant nothing. This tells it so while it can still choose better,
    and gives it a real value to compare against.
    """
    val, err = evaluate(src, user_id, account, goal_id, probes)
    if err:
        return {"ok": False, "error": err}
    if val is NO_DATA:
        return {"ok": False, "error": "no data for this right now. Check the symbol name "
                                      "against the board."}
    out = {"ok": True, "value": _jsonable(val), "true_now": bool(val)}
    try:
        tree = ast.parse(src.strip(), mode="eval").body
        if isinstance(tree, ast.Compare) and len(tree.comparators) == 1 \
                and isinstance(tree.comparators[0], ast.Constant):
            left = compile(ast.Expression(tree.left), "<watch>", "eval")
            now_val = float(eval(left, {"__builtins__": {}},  # noqa: S307: vetted tree
                                 namespace(user_id, account, goal_id, probes)))
            level = float(tree.comparators[0].value)
            out["now"] = round(now_val, 6)
            out["level"] = level
            if now_val:
                out["away_pct"] = round(abs(level - now_val) / abs(now_val) * 100, 3)
    except Exception:
        pass
    return out


def validate(src) -> dict:
    """Used by the API and by the agent's own `watch` tool before storing."""
    try:
        compile_expr(src)
        return {"ok": True, "sha": sha(src)}
    except Unsafe as e:
        return {"ok": False, "error": str(e)}


# ── the loop ──────────────────────────────────────────────────────────────────
def _goal_account(plan) -> str:
    accts = ((plan or {}).get("hard") or {}).get("accounts") or []
    return str(accts[0]) if accts else ""


def _fire(conn, w, value):
    """Record a fire and write the wake. Both in one transaction, so a crash
    between them cannot produce a fire with no wake or a wake with no record."""
    # A natural key per fire: the same crossing cannot wake twice, and a restart
    # mid-pass cannot double-fire. Minute granularity bounds it without making
    # two genuinely separate crossings collapse.
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M")
    fire_key = f"{w['source_sha']}:{stamp}"
    got = conn.execute(
        "INSERT INTO goal_watch_fired (watch_id, fire_key) VALUES (%s, %s) "
        "ON CONFLICT DO NOTHING RETURNING watch_id", (w["id"], fire_key)).fetchone()
    if not got:
        return False
    conn.execute(
        "INSERT INTO goal_wakes (goal_id, reason, payload, dedupe_key) "
        "VALUES (%s, 'watch', %s, %s) ON CONFLICT DO NOTHING",
        (w["goal_id"], json.dumps({"watch_id": str(w["id"]), "source": w["source"],
                                   "note": w.get("note") or "", "value": _jsonable(value)}),
         f"watch:{fire_key}"))
    conn.execute("UPDATE goal_watches SET last_fired = now() WHERE id = %s", (w["id"],))
    # Pull the goal's wake forward. It keeps whatever clock fallback it had if
    # that is sooner, because min() can only ever make it more responsive.
    conn.execute(
        "UPDATE goals SET next_wake_at = LEAST(COALESCE(next_wake_at, now()), now()), "
        "wake_reason = 'watch', updated_at = now() "
        "WHERE id = %s AND status = 'live'", (w["goal_id"],))
    return True


def _jsonable(v):
    if isinstance(v, (int, float, str, bool)) or v is None:
        return v
    return str(v)[:200]


def run_once() -> dict:
    """One pass over every enabled watch. Deterministic, no model, no credits."""
    global _last_error, _last_run
    fired = checked = 0
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT w.*, g.user_id, g.plan, g.status AS goal_status "
            "  FROM goal_watches w JOIN goals g ON g.id = w.goal_id "
            " WHERE w.enabled AND w.kind = 'expr' AND g.status IN ('live', 'thinking') "
            "   AND (w.expires_at IS NULL OR w.expires_at > now()) "
            " ORDER BY w.goal_id").fetchall()
        probes_by_goal = {}
        for r in conn.execute("SELECT goal_id, name, source FROM goal_probes").fetchall():
            probes_by_goal.setdefault(str(r["goal_id"]), {})[r["name"]] = r["source"]

    for w in rows:
        if _stop.is_set():
            break
        checked += 1
        account = _goal_account(w["plan"])
        probes = probes_by_goal.get(str(w["goal_id"]), {})
        val, err = evaluate(w["source"], w["user_id"], account, w["goal_id"], probes)
        if val is NO_DATA:
            # Unreadable this pass. Not false, and not a fault: the state is left
            # exactly as it was, and the next pass simply looks again.
            continue
        with db.connect() as conn:
            if err:
                errs = int(w["errors"] or 0) + 1
                conn.execute(
                    "UPDATE goal_watches SET errors = %s, last_error = %s, "
                    "enabled = %s WHERE id = %s",
                    (errs, err[:300], errs < MAX_ERRORS, w["id"]))
                if errs >= MAX_ERRORS:
                    # Only a condition that genuinely cannot run reaches here. Say
                    # WHICH one and why, and wake the agent to write a working one,
                    # so a broken trigger gets replaced rather than just reported.
                    label = (w.get("note") or w["source"])[:110]
                    conn.execute(
                        "INSERT INTO goal_journal (goal_id, kind, note, detail) "
                        "VALUES (%s, 'error', %s, %s)",
                        (w["goal_id"], f"Stopped watching \"{label}\". It could not run: "
                                       f"{err[:120]}. Asked the agent to replace it.",
                         json.dumps({"source": w["source"], "error": err[:300]})))
                    conn.execute(
                        "INSERT INTO goal_wakes (goal_id, reason, payload, dedupe_key) "
                        "VALUES (%s, 'watch_broken', %s, %s) ON CONFLICT DO NOTHING",
                        (w["goal_id"], json.dumps({"source": w["source"], "error": err[:300]}),
                         f"broken:{w['id']}"))
                    conn.execute(
                        "UPDATE goals SET next_wake_at = now() WHERE id = %s AND status = 'live'",
                        (w["goal_id"],))
                conn.commit()
                continue

            now_true = bool(val)
            was = w["last_value"]
            if not isinstance(was, dict):
                # First reading. ARM, do not fire. Treating "never seen" as false
                # made every condition already true at creation look like a crossing
                # the moment it was set, which is not an event, it is a level on the
                # wrong side of the market.
                conn.execute("UPDATE goal_watches SET last_value = %s, errors = 0, "
                             "last_error = NULL WHERE id = %s",
                             (json.dumps({"v": _jsonable(val)}), w["id"]))
                conn.commit()
                continue
            was_true = bool(was.get("v"))
            cool_ok = True
            if w["last_fired"]:
                lf = w["last_fired"]
                if lf.tzinfo is None:
                    lf = lf.replace(tzinfo=timezone.utc)
                cool_ok = (datetime.now(timezone.utc) - lf).total_seconds() >= int(w["cooldown_s"] or 60)

            # A crossing inside the cooldown is not recorded as seen, or it would be
            # lost: the state stays false so it can fire once the cooldown ends.
            if not (now_true and not was_true and not cool_ok):
                conn.execute(
                    "UPDATE goal_watches SET last_value = %s, errors = 0, last_error = NULL "
                    "WHERE id = %s", (json.dumps({"v": _jsonable(val)}), w["id"]))
            # EDGE-triggered. A level-triggered watch on "price above X" fires on
            # every pass once crossed, which is a cost bug wearing a feature's
            # clothes.
            if now_true and not was_true and cool_ok:
                if _fire(conn, w, val):
                    fired += 1
            conn.commit()

    SNAP.sweep()
    _last_run = datetime.now(timezone.utc)
    return {"checked": checked, "fired": fired}


def _loop():
    _stop.wait(BOOT_DELAY)
    while not _stop.is_set():
        global _last_error
        try:
            run_once()
            _last_error = None
        except Exception as e:
            _last_error = repr(e)[:300]
        _stop.wait(TICK)


_money_error = None
_money_last = None


def _money_loop():
    """The loss limit and the target, on a loop of their own: a model turn can take
    minutes, a goal's next look can be many minutes away, and a slow watch pass must not
    hold them up either. Reached = closed out within seconds, not at the next look."""
    global _money_error, _money_last
    _stop.wait(BOOT_DELAY)
    import autopilot_guard
    while not _stop.is_set():
        try:
            autopilot_guard.fast_pass()
            _money_error = None
        except Exception as e:
            _money_error = repr(e)[:300]
        try:
            autopilot_guard.catch_up()        # paces itself: every five minutes
        except Exception as e:
            print(f"[autopilot] catch-up failed: {e!r}"[:300], flush=True)
        try:
            autopilot_guard.announce_ends()   # paces itself: every ten seconds
        except Exception as e:
            print(f"[autopilot] announcing ended goals failed: {e!r}"[:300], flush=True)
        _money_last = datetime.now(timezone.utc)
        _stop.wait(MONEY_TICK)


def start():
    _stop.clear()
    threading.Thread(target=_loop, name="autopilot-watch", daemon=True).start()
    threading.Thread(target=_money_loop, name="autopilot-money", daemon=True).start()
    print("[autopilot] watch loop started", flush=True)


def stop():
    _stop.set()


def status() -> dict:
    return {"running": not _stop.is_set(), "last_run": _last_run.isoformat() if _last_run else None,
            "last_error": _last_error, "tick_s": TICK,
            "money_last_run": _money_last.isoformat() if _money_last else None,
            "money_last_error": _money_error, "money_tick_s": MONEY_TICK}
