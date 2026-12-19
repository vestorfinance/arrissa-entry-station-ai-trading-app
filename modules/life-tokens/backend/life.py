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
    "autopilot": {"life": 1000.0, "death_loss_pct": 10.0, "daily_allowance": 300.0, "heal_pct": 50.0,
                  "target_bonus": 25.0, "failure_penalty": 25.0},
    "continuum": {"life": 1000.0, "death_loss_pct": 15.0, "daily_allowance": 300.0, "heal_pct": 50.0,
                  "target_bonus": 40.0, "failure_penalty": 40.0},
}
LIMITS = {"life": (10, 1_000_000), "death_loss_pct": (0.5, 100), "daily_allowance": (0, 1_000_000),
          "heal_pct": (0, 100), "target_bonus": (0, 100_000), "failure_penalty": (0, 100_000)}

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
        a = dict(base.get(agent) or default_settings()[agent])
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
    """The owner's one switch for every account. On unless they switched it off."""
    with db.connect() as conn:
        r = conn.execute("SELECT enabled FROM life_user WHERE user_id = %s", (str(user_id),)).fetchone()
    return bool(r["enabled"]) if r else True


def set_master(user_id, on: bool) -> None:
    """Off: no account counts life, each keeps its own setting. Back on: each account counts from now,
    so trades closed while it was off are not charged afterwards."""
    with db.connect() as conn:
        r = conn.execute("SELECT enabled FROM life_user WHERE user_id = %s", (str(user_id),)).fetchone()
        was = bool(r["enabled"]) if r else True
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
        _on_death(user_id, account, agent)
    return {"cost": round(paid, 2), "paid_by": [p for p, _t in taken], "left": round(left, 2),
            "total": s["life"], "used_today": round(float(st["used_today"]), 2),
            "allowance": s["daily_allowance"], "died": died}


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
        "rules": ("A part that is empty passes its costs to your heart. Healing fills your heart first, then the "
                  "other parts. Past today's allowance you cannot open trades, run analysis or start goals "
                  "until 00:00 UTC; closing, cancelling and protecting positions are always allowed. If your "
                  f"life reaches 0 you die on account {account}: your goals there stop, their positions keep "
                  f"their stops, and you can do nothing on this account until the client revives you."),
    }
    if not st["alive"]:
        out["dead"] = "You are dead on this account. Only the client can revive you."
    return out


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
def _on_death(user_id, account, agent) -> None:
    """Carried out in code the moment life runs out."""
    threading.Thread(target=_bury, args=(str(user_id), str(account), agent), daemon=True,
                     name="life-death").start()


def _user(user_id):
    with db.connect() as conn:
        r = conn.execute("SELECT id, email FROM users WHERE id = %s", (user_id,)).fetchone()
    return {"id": str(r["id"]), "email": r["email"]} if r else {"id": user_id, "email": ""}


def _bury(user_id, account, agent) -> None:
    try:
        if agent == "autopilot":
            import autopilot_api as api
            with db.connect() as conn:
                goals = conn.execute(
                    "SELECT id::text AS id FROM goals WHERE user_id = %s AND status IN "
                    "('live','thinking','needs_user','paused','scheduled','proposed') "
                    "AND (plan->'hard'->'accounts'->>0) = %s", (user_id, account)).fetchall()
            for g in goals:
                try:
                    api.stop(g["id"], body={"flatten": False,
                                            "by": "Life Tokens: Autopilot's life ran out on this account. "
                                                  "Positions keep their stops."}, user=_user(user_id))
                except Exception as e:
                    print(f"[life-tokens] could not stop goal {g['id']}: {e!r}", flush=True)
        else:
            import continuum as ct
            with db.connect() as conn:
                desks = conn.execute("SELECT id::text AS id FROM continuum WHERE user_id = %s AND enabled "
                                     "AND settings->>'account' = %s", (user_id, account)).fetchall()
                for d in desks:
                    conn.execute("UPDATE continuum SET enabled = FALSE, updated_at = now() WHERE id = %s", (d["id"],))
                conn.commit()
            for d in desks:
                ct.log(d["id"], "switch", "Its life ran out (Life Tokens): it is dead on this account and switched "
                                          "off. Its goals carry on under their own limits. Revive it on the Life "
                                          "Tokens page to switch it on again.")
    except Exception as e:
        print(f"[life-tokens] death on {account} not carried out: {e!r}", flush=True)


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
                             "WHERE a.enabled AND NOT EXISTS (SELECT 1 FROM life_user u WHERE u.user_id = a.user_id "
                             "AND NOT u.enabled)").fetchall()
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


# ── background ───────────────────────────────────────────────────────────────
_stop = threading.Event()
_started = False


def _loop():
    while not _stop.wait(30):
        try:
            settle()
        except Exception as e:
            print(f"[life-tokens] settling failed: {e!r}", flush=True)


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
