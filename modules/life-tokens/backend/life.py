"""Life Tokens: a persistent incentive for the agents.

The owner gives Autopilot and the Continuum life on each account they choose. Every action costs life,
every dollar lost costs life, profits and reached targets give some back, and an agent whose life runs
out dies on that account: its goals stop and it trades nothing there until the owner revives it. The
agents are told all of this, their life, each body part's health and what they may still spend today,
before they act, so it weighs on every decision.

Nothing here runs unless the owner switched it on for that account. Core asks through the registry
(`life` provider) and behaves exactly as before when this module is not installed.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

import db

AGENTS = ("autopilot", "continuum")

# The body. Each part holds a share of the agent's life and pays for one kind of action; a part that
# is empty passes its costs to the heart. Losses always strike the heart. Healing fills the heart
# first, then the other parts.
PARTS = {
    "heart": {"share": 0.40, "pays_for": "money lost on trades, and anything a spent part cannot pay"},
    "brain": {"share": 0.20, "pays_for": "thinking: each decision and each analysis run"},
    "arms": {"share": 0.30, "pays_for": "acting: opening, changing and closing trades, starting and ending goals"},
    "eyes": {"share": 0.10, "pays_for": "watching: price watches and alerts set"},
}

# What each action costs, by agent, and which part pays. Defaults, the owner changes them.
ACTIONS = {
    "autopilot": {
        "sit_down": ("brain", 0.5, "each full decision (a sitting)"),
        "glance": ("brain", 0.05, "each quick look between sittings"),
        "analysis": ("brain", 2.0, "each analysis agent run"),
        "open_trade": ("arms", 5.0, "each market order"),
        "pending_order": ("arms", 3.0, "each pending order"),
        "modify": ("arms", 1.0, "each change to stops, targets or an order"),
        "close": ("arms", 1.0, "each position closed by hand"),
        "cancel": ("arms", 0.5, "each pending order cancelled"),
        "watch": ("eyes", 0.5, "each price watch set"),
    },
    "continuum": {
        "decide": ("brain", 1.0, "each decision it makes"),
        "start_goal": ("arms", 10.0, "each goal it starts"),
        "end_goal": ("arms", 5.0, "each goal it ends early"),
    },
}

# Actions that reduce risk are never refused, whatever the agent's state: refusing a close to save
# life would be the opposite of what the incentive is for. They are still charged.
NEVER_REFUSED = {"close", "cancel", "modify", "end_goal"}

DEFAULTS = {
    "autopilot": {"life": 5000.0, "death_loss_pct": 10.0, "daily_allowance": 500.0, "heal_pct": 50.0,
                  "target_bonus": 25.0, "failure_penalty": 25.0, "mistake_penalty": 20.0, "mistake_multiplier": 1.0},
    "continuum": {"life": 5000.0, "death_loss_pct": 15.0, "daily_allowance": 500.0, "heal_pct": 50.0,
                  "target_bonus": 40.0, "failure_penalty": 40.0, "mistake_penalty": 30.0, "mistake_multiplier": 1.0},
}
LIMITS = {"life": (10, 1_000_000), "death_loss_pct": (0.5, 100), "daily_allowance": (0, 1_000_000),
          "heal_pct": (0, 100), "target_bonus": (0, 100_000), "failure_penalty": (0, 100_000),
          "mistake_penalty": (0, 100_000), "mistake_multiplier": (0, 10)}

# A proven mistake: the agent closed a trade at a loss (Autopilot by hand, the Continuum by ending its
# goal and closing), and price then went on to that trade's own take-profit before its stop-loss. The
# agent threw a win away. It pays `mistake_penalty` plus the loss counted again `mistake_multiplier`
# times. Judged only on the levels the trade had when it was closed, within MISTAKE_HOURS after.
MISTAKE_HOURS = 48
JUDGE_EVERY = 10        # loops of 30 s: candles are read every 5 minutes, not every pass

# Which tool is which action. analysis_* is any analysis agent.
TOOL_ACTION = {
    "place_order": "open_trade", "pending_order": "pending_order",
    "modify_position": "modify", "break_even": "modify", "lock_profit": "modify", "delete_sltp": "modify",
    "close": "close", "cancel_orders": "cancel",
    "watch_and_act": "watch", "watch": "watch",
}

_lock = threading.Lock()


def _now():
    return datetime.now(timezone.utc)


def _today():
    return _now().date()


WHO = {"autopilot": "Autopilot", "continuum": "The Continuum"}
LOW_AT = (50, 25)       # a notice the first time each day its health falls below these


def _notify(user_id, key, title, body, sound="notice"):
    """A notice on the bell and as a card, kind "life", opening the Life Tokens page. Never an error."""
    try:
        import market_alerts
        market_alerts.notify_user(str(user_id), key, "life", title, body, url="/life-tokens", sound=sound)
    except Exception as e:
        print(f"[life-tokens] notice not sent: {e!r}", flush=True)


def action_of(tool: str) -> str | None:
    if str(tool).startswith("analysis_"):
        return "analysis"
    return TOOL_ACTION.get(str(tool))


# ── settings ─────────────────────────────────────────────────────────────────
def default_settings() -> dict:
    out = {}
    for agent in AGENTS:
        out[agent] = {**DEFAULTS[agent],
                      "costs": {k: v[1] for k, v in ACTIONS[agent].items()}}
    return out


def clean(raw: dict, current: dict | None = None) -> dict:
    """The owner's settings, checked. Raises ValueError in words for the owner."""
    base = current or default_settings()
    out = {}
    for agent in AGENTS:
        # Settings saved before a newer setting existed get its default.
        a = {**default_settings()[agent], **(base.get(agent) or {})}
        given = (raw or {}).get(agent) or {}
        for k, (lo, hi) in LIMITS.items():
            if k in given:
                try:
                    v = float(given[k])
                except (TypeError, ValueError):
                    raise ValueError(f"{agent.capitalize()}: {k.replace('_', ' ')} must be a number.")
                if not lo <= v <= hi:
                    raise ValueError(f"{agent.capitalize()}: {k.replace('_', ' ')} must be between {lo:g} and {hi:g}.")
                a[k] = v
        costs = dict(a.get("costs") or {})
        for k, v in (given.get("costs") or {}).items():
            if k not in ACTIONS[agent]:
                continue
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{agent.capitalize()}: the cost of {k.replace('_', ' ')} must be a number.")
            if not 0 <= v <= 100_000:
                raise ValueError(f"{agent.capitalize()}: the cost of {k.replace('_', ' ')} must be 0 or more.")
            costs[k] = v
        for k, v in ACTIONS[agent].items():
            costs.setdefault(k, v[1])
        a["costs"] = costs
        out[agent] = a
    return out


def per_dollar(s: dict, basis: float | None) -> float | None:
    """Life each dollar lost costs: losing `death_loss_pct` of the balance would, on its own, take all
    of its life. So the same settings weigh more on a small account than on a large one."""
    if not basis or basis <= 0:
        return None
    return float(s["life"]) / (float(basis) * float(s["death_loss_pct"]) / 100.0)


# ── storage ──────────────────────────────────────────────────────────────────
def account_row(user_id, account) -> dict | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM life_accounts WHERE user_id = %s AND account = %s",
                         (str(user_id), str(account))).fetchone()
    return dict(r) if r else None


def _full_parts(life: float) -> dict:
    return {p: round(life * v["share"], 4) for p, v in PARTS.items()}


def _state(conn, user_id, account, agent, life: float, lock=False) -> dict:
    r = conn.execute("SELECT * FROM life_state WHERE user_id = %s AND account = %s AND agent = %s"
                     + (" FOR UPDATE" if lock else ""), (str(user_id), str(account), agent)).fetchone()
    if not r:
        conn.execute("INSERT INTO life_state (user_id, account, agent, parts, alive, day, used_today) "
                     "VALUES (%s, %s, %s, %s::jsonb, TRUE, %s, 0) ON CONFLICT DO NOTHING",
                     (str(user_id), str(account), agent, _json(_full_parts(life)), _today()))
        r = conn.execute("SELECT * FROM life_state WHERE user_id = %s AND account = %s AND agent = %s"
                         + (" FOR UPDATE" if lock else ""), (str(user_id), str(account), agent)).fetchone()
    st = dict(r)
    if st.get("day") != _today():
        st["day"], st["used_today"] = _today(), 0
    st["parts"] = {p: float((st.get("parts") or {}).get(p, 0)) for p in PARTS}
    return st


def _json(v):
    import json
    return json.dumps(v)


def _save(conn, user_id, account, agent, st):
    conn.execute("UPDATE life_state SET parts = %s::jsonb, alive = %s, died_at = %s, day = %s, used_today = %s, "
                 "updated_at = now() WHERE user_id = %s AND account = %s AND agent = %s",
                 (_json({p: round(v, 4) for p, v in st["parts"].items()}), st["alive"], st.get("died_at"),
                  st["day"], round(float(st["used_today"]), 4), str(user_id), str(account), agent))


def _event(conn, user_id, account, agent, kind, action, amount, part, left, note):
    conn.execute("INSERT INTO life_events (user_id, account, agent, kind, action, amount, part, life_after, note) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (str(user_id), str(account), agent, kind, action, round(float(amount), 4), part,
                  round(float(left), 4), (note or "")[:300]))


def master_on(user_id) -> bool:
    """The owner's one switch for every account. Off until they switch it on."""
    with db.connect() as conn:
        r = conn.execute("SELECT enabled FROM life_user WHERE user_id = %s", (str(user_id),)).fetchone()
    return bool(r["enabled"]) if r else False


def set_master(user_id, on: bool) -> None:
    """Off: no account counts life, each keeps its own setting. Back on: each account counts from now,
    so trades closed while it was off are not charged afterwards."""
    with db.connect() as conn:
        r = conn.execute("SELECT enabled FROM life_user WHERE user_id = %s", (str(user_id),)).fetchone()
        was = bool(r["enabled"]) if r else False
        conn.execute("INSERT INTO life_user (user_id, enabled, updated_at) VALUES (%s, %s, now()) "
                     "ON CONFLICT (user_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = now()",
                     (str(user_id), bool(on)))
        if on and not was:
            conn.execute("UPDATE life_accounts SET enabled_at = now() WHERE user_id = %s AND enabled",
                         (str(user_id),))
        conn.commit()


def active(user_id, account, master=True) -> dict | None:
    """The account's life settings when the owner switched Life Tokens on for it (and the one switch for
    every account is on), else None."""
    if account in (None, ""):
        return None
    try:
        row = account_row(user_id, account)
        if not row or not row.get("enabled") or (master and not master_on(user_id)):
            return None
    except Exception:
        return None
    row["settings"] = clean({}, row.get("settings") or default_settings())
    return row


# ── the arithmetic ───────────────────────────────────────────────────────────
def _take(parts: dict, part: str, amount: float) -> list:
    """Take `amount` from `part`; what it cannot pay comes from the heart, and what the heart cannot
    pay from the other parts, largest first. Returns [(part, taken)]."""
    taken, left = [], amount
    order = [part] + (["heart"] if part != "heart" else []) + \
        sorted((p for p in PARTS if p not in (part, "heart")), key=lambda p: -parts[p])
    for p in order:
        if left <= 0:
            break
        got = min(parts[p], left)
        if got > 0:
            parts[p] -= got
            taken.append((p, got))
            left -= got
    return taken


def _give(parts: dict, amount: float, life: float) -> float:
    """Heal: the heart first, then the other parts by what they are missing. Returns what was given."""
    full = _full_parts(life)
    given, left = 0.0, amount
    need = max(0.0, full["heart"] - parts["heart"])
    got = min(need, left)
    parts["heart"] += got
    given += got
    left -= got
    others = {p: max(0.0, full[p] - parts[p]) for p in PARTS if p != "heart"}
    missing = sum(others.values())
    if left > 0 and missing > 0:
        share = min(left, missing)
        for p, m in others.items():
            parts[p] += share * m / missing
        given += share
    return given


def _health(st, life) -> dict:
    full = _full_parts(life)
    left = sum(st["parts"].values())
    return {"life_left": round(left, 2), "life_total": round(life, 2),
            "health_pct": round(100.0 * left / life, 1) if life else 0.0,
            "parts": {p: {"left": round(st["parts"][p], 2), "of": round(full[p], 2),
                          "health_pct": round(100.0 * st["parts"][p] / full[p], 1) if full[p] else 0.0,
                          "pays_for": PARTS[p]["pays_for"]} for p in PARTS}}


# ── what the agents and core call ────────────────────────────────────────────
def before(user_id, account, agent, action) -> str | None:
    """Why this action may not happen now, or None. Only ever refuses something the agent chose to do
    (never a close, a cancel or a change of levels)."""
    row = active(user_id, account)
    if not row or action is None:
        return None
    s = row["settings"][agent]
    with db.connect() as conn:
        st = _state(conn, user_id, account, agent, s["life"])
    if not st["alive"]:
        return (f"You are dead on account {account}: your life ran out. Nothing can be done here until the "
                f"client revives you on the Life Tokens page.")
    if action in NEVER_REFUSED:
        return None
    cost = float(s["costs"].get(action, 0))
    left = sum(st["parts"].values())
    if cost and cost >= left:
        return (f"Not done: it costs {cost:g} life and you have {left:.1f} left. Doing it would kill you.")
    allowance = float(s["daily_allowance"])
    if allowance and float(st["used_today"]) + cost > allowance:
        return (f"Not done: you have used {float(st['used_today']):.1f} of the {allowance:g} life you may spend "
                f"today, and this costs {cost:g}. You can act again from 00:00 UTC. Closing, cancelling and "
                f"protecting positions are still allowed.")
    return None


def charge(user_id, account, agent, action, note=None, amount=None, kind="action") -> dict | None:
    """Take life for an action (its cost) or a loss (`amount` given, struck at the heart). Returns what
    it did, with `died` True the moment life ran out."""
    row = active(user_id, account)
    if not row:
        return None
    s = row["settings"][agent]
    if amount is None:
        part = ACTIONS[agent].get(action, ("heart",))[0]
        amount = float(s["costs"].get(action, 0))
    else:
        part = "heart"
    if amount <= 0:
        return None
    died = False
    with _lock, db.connect() as conn:
        st = _state(conn, user_id, account, agent, s["life"], lock=True)
        if not st["alive"]:
            return {"cost": 0, "dead": True}
        was_left, was_used = sum(st["parts"].values()), float(st["used_today"])
        taken = _take(st["parts"], part, float(amount))
        paid = sum(t for _p, t in taken)
        if kind == "action":
            st["used_today"] = float(st["used_today"]) + paid
        left = sum(st["parts"].values())
        if left <= 0.0001:
            st["alive"], st["died_at"], died = False, _now(), True
        _save(conn, user_id, account, agent, st)
        _event(conn, user_id, account, agent, kind, action, -paid,
               "+".join(p for p, _t in taken) or part, left, note)
        if died:
            _event(conn, user_id, account, agent, "death", action, 0, "heart", 0,
                   f"Died: life ran out ({note or action}).")
        conn.commit()
    if died:
        _on_death(user_id, account, agent, note or action)
    else:
        _warn(user_id, account, agent, s, was_left, left, was_used, float(st["used_today"]), kind)
    if kind == "mistake" and paid > 0:
        _notify(user_id, f"life-mistake:{user_id}:{account}:{agent}:{int(_now().timestamp())}",
                f"{WHO[agent]} lost {paid:,.0f} life for a mistake on {account}",
                f"{note or ''} {left:,.0f} of {float(s['life']):,.0f} life left.".strip())
    return {"cost": round(paid, 2), "paid_by": [p for p, _t in taken], "left": round(left, 2),
            "total": s["life"], "used_today": round(float(st["used_today"]), 2),
            "allowance": s["daily_allowance"], "died": died}


def _warn(user_id, account, agent, s, was_left, left, was_used, used, kind):
    """Falling below half and a quarter, and running out of today's allowance: each told once a day."""
    total, day = float(s["life"]), _today().isoformat()
    for at in LOW_AT:
        line = total * at / 100.0
        if was_left > line >= left:
            _notify(user_id, f"life-low:{user_id}:{account}:{agent}:{at}:{day}",
                    f"{WHO[agent]} is below {at}% life on {account}",
                    f"{left:,.0f} of {total:,.0f} life left. At 0 it dies on this account and stops until you "
                    f"revive it.", sound="alert" if at <= 25 else "notice")
    allowance = float(s["daily_allowance"] or 0)
    if kind == "action" and allowance and was_used < allowance <= used + 1e-9:
        _notify(user_id, f"life-allow:{user_id}:{account}:{agent}:{day}",
                f"{WHO[agent]} has spent today's life on {account}",
                f"It used all {allowance:,.0f} life it may spend today. Until 00:00 UTC it cannot open trades, run "
                f"analysis or start goals there; closing, cancelling and protecting positions still work.")


def heal(user_id, account, agent, amount, action, note=None) -> dict | None:
    row = active(user_id, account)
    if not row or amount <= 0:
        return None
    s = row["settings"][agent]
    with _lock, db.connect() as conn:
        st = _state(conn, user_id, account, agent, s["life"], lock=True)
        if not st["alive"]:
            return None
        given = _give(st["parts"], float(amount), float(s["life"]))
        if given <= 0:
            conn.commit()
            return {"healed": 0}
        left = sum(st["parts"].values())
        _save(conn, user_id, account, agent, st)
        _event(conn, user_id, account, agent, "heal", action, given, "heart", left, note)
        conn.commit()
    return {"healed": round(given, 2), "left": round(left, 2)}


def may_start(user_id, account, agent="autopilot") -> str | None:
    """Why a goal may not start on this account (dead), or None."""
    row = active(user_id, account)
    if not row:
        return None
    with db.connect() as conn:
        st = _state(conn, user_id, account, agent, row["settings"][agent]["life"])
    if not st["alive"]:
        who = "Autopilot" if agent == "autopilot" else "The Continuum"
        return (f"{who} is dead on account {account}: its life ran out. Revive it on the Life Tokens page "
                f"before it can start again.")
    return None


def status(user_id, account, agent, master=True) -> dict | None:
    """Its life now. `master=False` reads it even while the one switch is off (the owner's page)."""
    row = active(user_id, account, master=master)
    if not row:
        return None
    s = row["settings"][agent]
    with db.connect() as conn:
        st = _state(conn, user_id, account, agent, s["life"])
    out = {"alive": st["alive"], "died_at": st["died_at"].isoformat() if st.get("died_at") else None,
           **_health(st, s["life"]),
           "used_today": round(float(st["used_today"]), 2), "daily_allowance": s["daily_allowance"],
           "left_today": round(max(0.0, float(s["daily_allowance"]) - float(st["used_today"])), 2)
           if s["daily_allowance"] else None}
    return out


def health(user_id) -> dict:
    """Every agent on every account where Life Tokens counts, in a few numbers: the floating window."""
    out = {"enabled": master_on(user_id), "agents": []}
    if not out["enabled"]:
        return out
    with db.connect() as conn:
        accts = [r["account"] for r in conn.execute(
            "SELECT account FROM life_accounts WHERE user_id = %s AND enabled ORDER BY account", (str(user_id),)).fetchall()]
    for acct in accts:
        for agent in AGENTS:
            st = status(user_id, acct, agent)
            if not st:
                continue
            out["agents"].append({"account": acct, "agent": agent, "who": WHO[agent], "alive": st["alive"],
                                  "died_at": st["died_at"], "health_pct": st["health_pct"],
                                  "life_left": st["life_left"], "life_total": st["life_total"],
                                  "left_today": st["left_today"], "daily_allowance": st["daily_allowance"],
                                  "parts": {p: v["health_pct"] for p, v in st["parts"].items()}})
    return out


def brief(user_id, account, agent) -> dict | None:
    """What the agent is told about its own life before it decides. Facts, no advice."""
    row = active(user_id, account)
    if not row:
        return None
    s = row["settings"][agent]
    st = status(user_id, account, agent)
    pd = per_dollar(s, float(row.get("basis_balance") or 0))
    heal_pd = pd * float(s["heal_pct"]) / 100.0 if pd else None
    goals = "goals you run" if agent == "autopilot" else "goals you start"
    out = {
        "alive": st["alive"],
        "life": f"{st['life_left']:.1f} of {st['life_total']:g} ({st['health_pct']:.0f}%)",
        "body": {p: f"{v['left']:.1f} of {v['of']:.1f} ({v['health_pct']:.0f}%): pays for {v['pays_for']}"
                 for p, v in st["parts"].items()},
        "today": (f"used {st['used_today']:.1f} of the {s['daily_allowance']:g} you may spend today, "
                  f"{st['left_today']:.1f} left until 00:00 UTC") if s["daily_allowance"] else "no daily limit",
        "costs": {k: f"{float(s['costs'].get(k, v[1])):g} from your {v[0]}: {v[2]}"
                  for k, v in ACTIONS[agent].items()},
        "money": (f"each $1 lost on the {goals} costs {pd:.2f} life from your heart; each $1 won gives back "
                  f"{heal_pd:.2f}. Losing {s['death_loss_pct']:g}% of the account (${float(row['basis_balance']) * s['death_loss_pct'] / 100:,.0f}) "
                  f"would on its own take all your life") if pd else "money lost or won does not count yet: no balance set",
        "goals": (f"a goal that reaches its target gives back {s['target_bonus']:g}; one that fails (hits its loss limit, runs out of time or gives up) costs "
                  f"{s['failure_penalty']:g}"),
        "mistakes": (f"if you close a trade at a loss ({'by hand' if agent == 'autopilot' else 'by ending its goal and closing its positions'}) "
                     f"and price then reaches that trade's take-profit before its stop-loss within {MISTAKE_HOURS} hours, "
                     f"that is a proven mistake: it costs {s['mistake_penalty']:g} plus the loss counted again"
                     + (f" {s['mistake_multiplier']:g} times" if s['mistake_multiplier'] != 1 else "")
                     + ". Closing at a loss when price would have gone on to the stop is not a mistake."),
        "rules": ("A part that is empty passes its costs to your heart. Healing fills your heart first, then the "
                  "other parts. Past today's allowance you cannot open trades, run analysis or start goals "
                  "until 00:00 UTC; closing, cancelling and protecting positions are always allowed. If your "
                  f"life reaches 0 you die on account {account}: your goals there stop, their positions keep "
                  f"their stops, and you can do nothing on this account until the client revives you."),
    }
    mistakes = _recent_mistakes(user_id, account, agent)
    if mistakes:
        out["your_recent_mistakes"] = mistakes
    # The feedback: what has been taking its life, why, and what gave some back. Facts from its own ledger.
    out.update(feedback(user_id, account, agent, float(s["life"])))
    traj = trajectory(user_id, account, agent, float(s["life"]), float(st["life_left"]))
    if traj:
        out["your_life_trajectory"] = traj
    if not st["alive"]:
        out["dead"] = "You are dead on this account. Only the client can revive you."
    return out


# What each ledger line is, in words for the agent.
CAUSE = {("loss", "loss"): "money lost on closed trades", ("loss", "goal_failed"): "goals that failed",
         ("mistake", "mistake"): "proven mistakes (losing closes that would have reached their target)",
         ("heal", "profit"): "money made on closed trades", ("heal", "target_reached"): "goals that reached their target"}
FEEDBACK_DAYS = 7


def _cause(agent, kind, action) -> str:
    if (kind, action) in CAUSE:
        return CAUSE[(kind, action)]
    if kind == "action" and action in ACTIONS.get(agent, {}):
        return ACTIONS[agent][action][2]
    return str(action or kind)


def feedback(user_id, account, agent, total: float, days=FEEDBACK_DAYS) -> dict:
    """What took its life over the last `days`, by cause and largest first, its biggest single hits with
    their reasons, and what gave life back. So every decision is made knowing what has been costing it."""
    try:
        with db.connect() as conn:
            groups = conn.execute(
                "SELECT kind, action, SUM(amount) AS amount, COUNT(*) AS n FROM life_events WHERE user_id = %s "
                "AND account = %s AND agent = %s AND kind IN ('action','loss','mistake','heal') "
                "AND at > now() - make_interval(days => %s) GROUP BY kind, action",
                (str(user_id), str(account), agent, days)).fetchall()
            hits = conn.execute(
                "SELECT kind, action, amount, note, at FROM life_events WHERE user_id = %s AND account = %s "
                "AND agent = %s AND amount < 0 AND kind IN ('loss','mistake') "
                "AND at > now() - make_interval(days => %s) ORDER BY amount ASC LIMIT 5",
                (str(user_id), str(account), agent, days)).fetchall()
    except Exception:
        return {}
    took = sorted(((r for r in groups if float(r["amount"]) < 0)), key=lambda r: float(r["amount"]))
    gave = sorted(((r for r in groups if float(r["amount"]) > 0)), key=lambda r: -float(r["amount"]))
    if not took and not gave:
        return {}
    lost = -sum(float(r["amount"]) for r in took)
    out = {}
    if took:
        out["what_took_your_life"] = {
            "period": f"the last {days} days",
            "total": f"{lost:,.1f} life ({100.0 * lost / total:.0f}% of your {total:,.0f})" if total else f"{lost:,.1f} life",
            "by_cause": [f"{-float(r['amount']):,.1f} ({100.0 * -float(r['amount']) / lost:.0f}%): "
                         f"{_cause(agent, r['kind'], r['action'])}, {r['n']} time{'s' if r['n'] != 1 else ''}"
                         for r in took],
        }
    if hits:
        out["biggest_hits"] = [f"{-float(h['amount']):,.1f} on {h['at'].strftime('%a %d %b %H:%M')} UTC: "
                               f"{h['note'] or _cause(agent, h['kind'], h['action'])}" for h in hits]
    if gave:
        out["what_gave_life_back"] = [f"{float(r['amount']):,.1f}: {_cause(agent, r['kind'], r['action'])}, "
                                      f"{r['n']} time{'s' if r['n'] != 1 else ''}" for r in gave]
    return out


TRAJECTORY_DAYS = 14


def _series(rows, start_life: float, current: float, today, days: int) -> list:
    """[(day, life at its end)] for the last `days` days up to today, a quiet day carrying the last value."""
    from datetime import timedelta
    by_day = {r["day"]: float(r["life_after"]) for r in rows}
    out, last = [], start_life
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        last = by_day.get(d, last)
        out.append((d, last))
    if out:
        out[-1] = (out[-1][0], current)          # today ends where it stands now
    return out


def trajectory(user_id, account, agent, total: float, current: float, days=TRAJECTORY_DAYS) -> dict:
    """The path its life is on: where it ended each day, the change over the last week and the daily
    pace, and where that pace leads. Facts from its own ledger."""
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT ON ((at AT TIME ZONE 'UTC')::date) (at AT TIME ZONE 'UTC')::date AS day, life_after "
                "FROM life_events WHERE user_id = %s AND account = %s AND agent = %s AND life_after IS NOT NULL "
                "AND at > now() - make_interval(days => %s) "
                "ORDER BY (at AT TIME ZONE 'UTC')::date, at DESC", (str(user_id), str(account), agent, days)).fetchall()
            before = conn.execute(
                "SELECT life_after FROM life_events WHERE user_id = %s AND account = %s AND agent = %s "
                "AND life_after IS NOT NULL AND at <= now() - make_interval(days => %s) ORDER BY at DESC LIMIT 1",
                (str(user_id), str(account), agent, days)).fetchone()
    except Exception:
        return {}
    if not rows:
        return {}
    start = float(before["life_after"]) if before else total
    series = _series(rows, start, current, _today(), days)
    # Only from the first day it had life here: the days before are not part of its story.
    first = min(r["day"] for r in rows)
    if not before:
        series = [(d, v) for d, v in series if d >= first]
    by_day, prev = [], (start if before else (total if series else current))
    for d, v in series:
        by_day.append(f"{d.strftime('%a %d %b')}: {v:,.0f} ({v - prev:+,.0f})")
        prev = v
    week = series[-8:] if len(series) >= 8 else series
    base = week[0][1] if len(week) > 1 else (start if before else total)
    span = max(1, len(week) - 1) if len(week) > 1 else 1
    change = current - base
    pace = change / span
    out = {"by_day": by_day,
           "last_7_days": f"{change:+,.0f} (from {base:,.0f} to {current:,.0f}), about {pace:+,.0f} a day"}
    if pace < -0.5:
        left_days = current / -pace
        out["if_this_pace_holds"] = (f"your life runs out in about {left_days:,.0f} day{'s' if round(left_days) != 1 else ''}"
                                     if left_days < 365 else "your life lasts more than a year at this pace")
    elif pace > 0.5:
        room = max(0.0, total - current)
        out["if_this_pace_holds"] = (f"your life grows about {pace:,.0f} a day"
                                     + (f", full again in about {room / pace:,.0f} days" if room > 0 else ", already full"))
    else:
        out["if_this_pace_holds"] = "your life is about level"
    return out


def _recent_mistakes(user_id, account, agent, days=7, n=3) -> list:
    try:
        with db.connect() as conn:
            rows = conn.execute("SELECT note FROM life_events WHERE user_id = %s AND account = %s AND agent = %s "
                                "AND kind = 'mistake' AND at > now() - make_interval(days => %s) "
                                "ORDER BY at DESC LIMIT %s", (str(user_id), str(account), agent, days, n)).fetchall()
        return [r["note"] for r in rows]
    except Exception:
        return []


def line(result: dict | None) -> str | None:
    """One line for a tool result: what that action cost and what is left."""
    if not result or not result.get("cost"):
        return None
    if result.get("died"):
        return f"This cost {result['cost']:g} life and your life ran out: you are dead on this account."
    return (f"This cost {result['cost']:g} life ({'+'.join(result.get('paid_by') or [])}). "
            f"{result['left']:.1f} of {result['total']:g} left; {result['used_today']:.1f} of "
            f"{result['allowance']:g} used today.")


# ── death and revival ────────────────────────────────────────────────────────
def _on_death(user_id, account, agent, cause=None) -> None:
    """Carried out in code the moment life runs out."""
    threading.Thread(target=_bury, args=(str(user_id), str(account), agent, cause), daemon=True,
                     name="life-death").start()


def _user(user_id):
    with db.connect() as conn:
        r = conn.execute("SELECT id, email FROM users WHERE id = %s", (user_id,)).fetchone()
    return {"id": str(r["id"]), "email": r["email"]} if r else {"id": user_id, "email": ""}


def _bury(user_id, account, agent, cause=None) -> None:
    done = "nothing else needed stopping"
    try:
        if agent == "autopilot":
            import autopilot_api as api
            with db.connect() as conn:
                goals = conn.execute(
                    "SELECT id::text AS id FROM goals WHERE user_id = %s AND status IN "
                    "('live','thinking','needs_user','paused','scheduled','proposed') "
                    "AND (plan->'hard'->'accounts'->>0) = %s", (user_id, account)).fetchall()
            stopped = 0
            for g in goals:
                try:
                    stopped += 1
                    api.stop(g["id"], body={"flatten": False,
                                            "by": "Life Tokens: Autopilot's life ran out on this account. "
                                                  "Positions keep their stops."}, user=_user(user_id))
                except Exception as e:
                    stopped -= 1
                    print(f"[life-tokens] could not stop goal {g['id']}: {e!r}", flush=True)
            if stopped:
                done = (f"its {stopped} goal{'s' if stopped != 1 else ''} on this account "
                        f"{'were' if stopped != 1 else 'was'} stopped; open positions keep their stops")
        else:
            import continuum as ct
            with db.connect() as conn:
                desks = conn.execute("SELECT id::text AS id FROM continuum WHERE user_id = %s AND enabled "
                                     "AND settings->>'account' = %s", (user_id, account)).fetchall()
                for d in desks:
                    conn.execute("UPDATE continuum SET enabled = FALSE, updated_at = now() WHERE id = %s", (d["id"],))
                conn.commit()
            if desks:
                done = "it was switched off on this account; the goals it started carry on under their own limits"
            for d in desks:
                ct.log(d["id"], "switch", "Its life ran out (Life Tokens): it is dead on this account and switched "
                                          "off. Its goals carry on under their own limits. Revive it on the Life "
                                          "Tokens page to switch it on again.")
    except Exception as e:
        done = "stopping it did not complete, check its goals"
        print(f"[life-tokens] death on {account} not carried out: {e!r}", flush=True)
    _notify(user_id, f"life-death:{user_id}:{account}:{agent}:{int(_now().timestamp())}",
            f"{WHO[agent]} died on account {account}",
            f"Its life ran out {_cause_words(agent, cause)}. "
            f"{done[0].upper() + done[1:]}. It can do nothing on this account until you revive it on the Life "
            f"Tokens page.", sound="alert")


def _cause_words(agent, cause) -> str:
    if not cause:
        return "on this account"
    if cause in ACTIONS.get(agent, {}):
        return f"paying for {ACTIONS[agent][cause][2]}"
    return f"on this: {cause}"


def revive(user_id, account, agent) -> None:
    """The owner's press: full life again, today's allowance unused."""
    row = account_row(user_id, account)
    life = clean({}, (row or {}).get("settings") or default_settings())[agent]["life"]
    with _lock, db.connect() as conn:
        st = _state(conn, user_id, account, agent, life, lock=True)
        was_dead = not st["alive"]
        st.update(parts=_full_parts(life), alive=True, died_at=None, day=_today(), used_today=0)
        _save(conn, user_id, account, agent, st)
        _event(conn, user_id, account, agent, "revive", None, life, "all", life,
               "Revived by the client." if was_dead else "Life refilled by the client.")
        conn.commit()


# ── the money and the outcomes, read from the goals ──────────────────────────
def _seen(conn, key) -> bool:
    return conn.execute("INSERT INTO life_seen (key) VALUES (%s) ON CONFLICT DO NOTHING", (key,)).rowcount == 0


def settle(log=print) -> int:
    """Closed trades and finished goals since last time, on accounts with Life Tokens on. Each counted
    once. Losses strike the heart, wins heal; a target reached heals, a failed goal hurts. A goal the
    Continuum started counts for it too."""
    done = 0
    with db.connect() as conn:
        accts = conn.execute("SELECT a.user_id::text AS user_id, a.account, a.enabled_at FROM life_accounts a "
                             "WHERE a.enabled AND EXISTS (SELECT 1 FROM life_user u WHERE u.user_id = a.user_id "
                             "AND u.enabled)").fetchall()
    for a in accts:
        uid, acct = a["user_id"], a["account"]
        since = a["enabled_at"]
        with db.connect() as conn:
            closed = conn.execute(
                "SELECT p.broker, p.account, p.position_id, p.realised, g.id::text AS goal_id, g.title, "
                "g.continuum_id FROM goal_positions p JOIN goals g ON g.id = p.goal_id "
                "WHERE g.user_id = %s AND p.account::text = %s AND p.closed_at IS NOT NULL "
                "AND p.realised IS NOT NULL AND p.closed_at >= %s", (uid, acct, since)).fetchall()
            ended = conn.execute(
                "SELECT id::text AS id, title, status, outcome, continuum_id FROM goals WHERE user_id = %s "
                "AND (plan->'hard'->'accounts'->>0) = %s AND (status IN ('succeeded','failed') "
                "OR outcome IN ('loss_cap','expired')) AND updated_at >= %s", (uid, acct, since)).fetchall()
        for p in closed:
            with db.connect() as conn:
                fresh = not _seen(conn, f"pos:{p['broker']}:{p['account']}:{p['position_id']}")
                conn.commit()
            if not fresh:
                continue
            r = float(p["realised"])
            agents = ["autopilot"] + (["continuum"] if p["continuum_id"] else [])
            for agent in agents:
                row = active(uid, acct)
                if not row:
                    continue
                pd = per_dollar(row["settings"][agent], float(row.get("basis_balance") or 0))
                if not pd:
                    continue
                note = f"{p['title']}: trade {'lost' if r < 0 else 'made'} ${abs(r):,.2f}"
                if r < 0:
                    charge(uid, acct, agent, "loss", note=note, amount=-r * pd, kind="loss")
                elif r > 0:
                    heal(uid, acct, agent, r * pd * row["settings"][agent]["heal_pct"] / 100.0, "profit", note=note)
            done += 1
        for g in ended:
            with db.connect() as conn:
                fresh = not _seen(conn, f"goal:{g['id']}")
                conn.commit()
            if not fresh:
                continue
            agents = ["autopilot"] + (["continuum"] if g["continuum_id"] else [])
            for agent in agents:
                row = active(uid, acct)
                if not row:
                    continue
                s = row["settings"][agent]
                if g["status"] == "succeeded":
                    heal(uid, acct, agent, s["target_bonus"], "target_reached", note=f"{g['title']} reached its target")
                else:
                    why = {"loss_cap": "hit its loss limit", "expired": "ran out of time"}.get(g.get("outcome"), "failed")
                    charge(uid, acct, agent, "goal_failed", note=f"{g['title']} {why}",
                           amount=s["failure_penalty"], kind="loss")
            done += 1
    return done


# ── proven mistakes ──────────────────────────────────────────────────────────
def _f(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def verdict(side, sl, tp, bars) -> str | None:
    """'tp' when price reached the take-profit before the stop, 'sl' the other way, None while neither
    (or when one bar touched both, which cannot be told apart: no proof, no penalty). `bars` are the
    candles after the close, oldest first, on the price the position would have closed at."""
    buy = str(side).lower().startswith("buy")
    for b in bars:
        hi, lo = _f(b.get("high")), _f(b.get("low"))
        if hi is None or lo is None:
            continue
        hit_tp = hi >= tp if buy else lo <= tp
        hit_sl = lo <= sl if buy else hi >= sl
        if hit_tp and hit_sl:
            return "both"
        if hit_tp:
            return "tp"
        if hit_sl:
            return "sl"
    return None


def _bars_after(user_id, account, symbol, side, closed_at):
    import agent as core_agent
    mins = max(1.0, (_now() - closed_at).total_seconds() / 60.0)
    tf, tf_min = ("M5", 5) if mins <= 2400 else ("M15", 15)
    count = min(500, int(mins / tf_min) + 3)
    r = core_agent.execute_tool("candles", {"symbol": symbol, "timeframe": tf, "count": count, "account": account,
                                            "price": "bid" if str(side).lower().startswith("buy") else "ask"},
                                user_id)
    if not isinstance(r, dict) or r.get("error"):
        raise RuntimeError(str((r or {}).get("error") or "no candles")[:200])
    start = closed_at.timestamp() * 1000
    return [c for c in r.get("candles") or [] if float(c.get("epoch_ms") or 0) > start]


def _who_closed(p) -> str | None:
    """Which agent chose this close: Autopilot closing by hand, or the Continuum ending the goal with
    its positions closed. A close by the client, a stop or a target is nobody's mistake."""
    if p["closed_by"] == "agent":
        return "autopilot"
    if p["closed_by"] == "other" and p["continuum_id"] and \
            str(p.get("outcome_note") or "").startswith("Continuum stopped this goal"):
        return "continuum"
    return None


def judge(log=print, bars_fn=None) -> int:
    """Losing closes the agents chose, checked against what price did next. Each judged once: on the
    first touch of its target or stop, or with no penalty after MISTAKE_HOURS."""
    bars_fn = bars_fn or _bars_after
    found = 0
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT p.broker, p.account::text AS account, p.position_id, p.realised, p.closed_at, p.closed_by, "
            "p.intent, g.user_id::text AS user_id, g.title, g.continuum_id, g.outcome_note, a.enabled_at "
            "FROM goal_positions p JOIN goals g ON g.id = p.goal_id "
            "JOIN life_accounts a ON a.user_id = g.user_id AND a.account = p.account::text AND a.enabled "
            "JOIN life_user u ON u.user_id = g.user_id AND u.enabled "
            "WHERE p.closed_at IS NOT NULL AND p.realised < 0 AND p.closed_by IN ('agent','other') "
            "AND p.closed_at >= a.enabled_at AND p.closed_at > now() - make_interval(hours => %s) "
            "AND NOT EXISTS (SELECT 1 FROM life_seen s WHERE s.key = 'mistake:' || p.broker || ':' || "
            "p.account::text || ':' || p.position_id)", (MISTAKE_HOURS + 24,)).fetchall()
    for p in rows:
        key = f"mistake:{p['broker']}:{p['account']}:{p['position_id']}"
        who = _who_closed(p)
        it = p["intent"] or {}
        sl = _f(it.get("last_sl")) or _f(it.get("sl"))
        tp = _f(it.get("last_tp")) or _f(it.get("tp"))
        side, symbol = it.get("side"), it.get("symbol")
        if not who or not sl or not tp or not side or not symbol or not active(p["user_id"], p["account"]):
            _done(key)
            continue
        try:
            v = verdict(side, sl, tp, bars_fn(p["user_id"], p["account"], symbol, side, p["closed_at"]))
        except Exception as e:
            log(f"[life-tokens] could not judge {symbol} {p['position_id']}: {e!r}")
            continue
        over = (_now() - p["closed_at"]).total_seconds() > MISTAKE_HOURS * 3600
        if v is None and not over:
            continue                     # not yet decided: look again later
        _done(key)
        if v != "tp":
            continue
        row = active(p["user_id"], p["account"])
        s = row["settings"][who]
        pd = per_dollar(s, float(row.get("basis_balance") or 0)) or 0.0
        loss = -float(p["realised"])
        cost = float(s["mistake_penalty"]) + loss * pd * float(s["mistake_multiplier"])
        when = p["closed_at"].strftime("%d %b %H:%M UTC")
        how = "closed it" if who == "autopilot" else "ended the goal and closed it"
        note = (f"Proven mistake: you {how} ({symbol} {side}, {p['title']}) at -${loss:,.2f} on {when}; price then "
                f"reached its take-profit {tp:g} before its stop-loss {sl:g}.")
        charge(p["user_id"], p["account"], who, "mistake", note=note, amount=cost, kind="mistake")
        found += 1
    return found


def _done(key):
    with db.connect() as conn:
        _seen(conn, key)
        conn.commit()


# ── background ───────────────────────────────────────────────────────────────
_stop = threading.Event()
_started = False


def _loop():
    n = 0
    while not _stop.wait(30):
        try:
            settle()
        except Exception as e:
            print(f"[life-tokens] settling failed: {e!r}", flush=True)
        n += 1
        if n % JUDGE_EVERY == 0:
            try:
                judge()
            except Exception as e:
                print(f"[life-tokens] judging failed: {e!r}", flush=True)


def start():
    global _started
    if _started:
        return
    _started = True
    _stop.clear()
    threading.Thread(target=_loop, daemon=True, name="life-tokens").start()


def stop():
    global _started
    _stop.set()
    _started = False
