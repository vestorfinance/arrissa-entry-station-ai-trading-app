"""Intake, and the plan the user approves.

Two ideas carry this file.

READ FIRST, ASK SECOND. An intake that asks eleven questions when nine of the
answers are already in the database is a form, not a product. `read_account`
gathers everything the system can already know, balances, the user's own risk
rules, what is tradable, what they have told us before, what their plan allows,
and the agent then TELLS the user what it found rather than asking. Only five
things genuinely cannot be inferred, and those are the questions.

THE PLAN IS A CONTRACT, SPLIT IN TWO. `hard` is what the user approved and what
`autopilot_guard` enforces as arithmetic; changing any of it needs a fresh yes.
`soft` is what the agent may tune on its own, provided it says why. The split is
the difference between an agent with discretion and an agent with permission to
do anything: and the hash is what makes "approved" a fact rather than a memory.
"""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

import db

TURN_CREDITS = 150      # a sitting at the desk, with an analysis run in some of them
GLANCE_CREDITS = 3      # a look by the cheap model at what has changed

# Five questions, in the order a person would actually ask them. Each one is
# here because it CANNOT be read from the account; everything else is read.
QUESTIONS = [
    {"key": "objective", "ask": "What is the goal, and its target? An amount or a percentage of the "
                                "account, like make 2% trading gold, or $500."},
    {"key": "max_loss_money", "ask": "What is the most you are willing to lose on this? "
                                     "An amount, or a percentage of the account."},
    {"key": "horizon", "ask": "Over what period? Today, this week, or until you stop it?"},
    {"key": "style", "ask": "Which trading style should it use?"},
    {"key": "constraints", "ask": "Anything off limits? Instruments to avoid, trading "
                                  "through news, holding over the weekend."},
    {"key": "approval_mode", "ask": "How much freedom should it have? Full autonomy, approve each "
                                    "trade, or ask above a size?"},
]

HARD_KEYS = (
    "max_loss_money", "currency", "accounts", "instruments_allow", "instruments_deny",
    "allow_classes", "deny_classes", "max_concurrent_positions", "max_risk_per_trade_pct",
    "daily_loss_stop_money", "approval_mode", "approval_threshold_lots", "hold_over_weekend",
    "trade_the_news", "on_breach", "manage_existing", "target_money", "on_end",
)


def questions_for(snapshot) -> list:
    """The questions for THIS account. Positions already open are the one thing worth
    a sixth question, because the answer changes what the goal is responsible for."""
    # Set to always the same: asking would be asking for an answer they have already given.
    qs = [q for q in QUESTIONS if not (q["key"] == "approval_mode" and (snapshot or {}).get("default_approval"))]
    # The style is always asked, with their usual one first and already chosen.
    usual = (snapshot or {}).get("default_style") or "scalp"
    qs = [{**q, "default": usual, "choices": [
        {"value": k, "label": STYLE_WORDS[k] + (" (your default)" if k == usual else ""), "sub": STYLE_SUB[k]}
        for k in sorted(STYLE_WORDS, key=lambda k: k != usual)]} if q["key"] == "style" else q for q in qs]
    pos = (snapshot or {}).get("positions") or {}
    n = len((pos.get("positions") if isinstance(pos, dict) else pos) or [])
    if n:
        qs.insert(len(qs) - 1, {
            "key": "manage_existing",
            "ask": f"You have {n} position{'s' if n != 1 else ''} open already. Should it manage "
                   f"{'them' if n != 1 else 'it'} too, or leave {'them' if n != 1 else 'it'} to you?",
            "choices": [{"value": "no", "label": "Leave them to me"},
                        {"value": "yes", "label": "Manage them too"}]})
    # Only when there is a bot to use. Last, because it is about how you hear from it.
    if (snapshot or {}).get("telegram"):
        qs.append({"key": "updates",
                   "ask": "Your Telegram bot is connected. Should it update you and ask for "
                          "approvals there as well as here?",
                   "choices": [{"value": "telegram", "label": "Telegram and the app"},
                               {"value": "app", "label": "Only in the app"}]})
    return qs


# ── reading what somebody actually wrote ──────────────────────────────────────
# These answers are free text, and they were being dropped: "only XAUUSD" and "avoid
# crypto" went into a note that nothing read, so the plan came back as "trading
# anything tradable", which is the opposite of what was asked for.
_NAMES = {"GOLD": "XAUUSD", "SILVER": "XAGUSD", "BITCOIN": "BTCUSD", "BTC": "BTCUSD",
          "ETHER": "ETHUSD", "ETHEREUM": "ETHUSD", "ETH": "ETHUSD", "NASDAQ": "USTEC",
          "NAS100": "USTEC", "SP500": "US500", "SPX": "US500", "DOW": "US30", "DAX": "DE30",
          "OIL": "USOIL", "WTI": "USOIL", "BRENT": "UKOIL", "EURO": "EURUSD", "CABLE": "GBPUSD",
          "YEN": "USDJPY",
          # Other brokers' names for the same instruments, so a limit typed in them is kept.
          "US100": "USTEC", "SPX500": "US500", "WS30": "US30", "DJ30": "US30", "GER40": "DE40",
          "GER30": "DE30", "FTSE": "UK100", "NIKKEI": "JP225", "CAC": "FR40", "XTIUSD": "USOIL",
          "XBRUSD": "UKOIL"}
_CLASSES = {"CRYPTO": "crypto", "CRYPTOS": "crypto", "COINS": "crypto", "METALS": "metals",
            "METAL": "metals", "INDICES": "indices", "INDEX": "indices", "ENERGY": "energy",
            "FX": "fx", "FOREX": "fx", "CURRENCIES": "fx", "PAIRS": "fx"}
_NEGATIVE = ("NO", "NOT", "AVOID", "EXCEPT", "WITHOUT", "NEVER", "DONT", "DON'T", "EXCLUDE",
             "SKIP", "STAY", "NOTHING")
_ONLY = ("ONLY", "JUST", "SOLELY", "STRICTLY")


_CCY = {"USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "ZAR"}
_BASES = _CCY | {"XAU", "XAG", "XPT", "XPD", "BTC", "ETH", "XRP", "SOL", "ADA", "LTC", "BNB", "DOG"}
_INDEX_NAMES = {"US30", "US500", "USTEC", "DE30", "DE40", "UK100", "JP225", "USOIL", "UKOIL", "STOXX50",
                "FR40", "AUS200", "HK50", "XNGUSD"}


def _is_symbol(w) -> bool:
    """A real instrument code rather than any six-letter word, or "CRYPTO" and
    "AROUND" get treated as instruments."""
    return w in _INDEX_NAMES or (len(w) == 6 and w[:3] in _BASES and w[3:] in _CCY)


def parse_constraints(text) -> dict:
    """"only gold and silver" / "avoid crypto, no news trading" -> what the guard needs.

    Deterministic on purpose. A limit somebody states should not depend on a model
    reading it the same way twice, and the plan shows what was understood before
    anything starts, so a misreading is caught by reading it."""
    import re
    out = {"allow": [], "deny": [], "allow_classes": [], "deny_classes": []}
    if isinstance(text, dict):
        return {**out, **text}
    raw = str(text or "")
    out["note"] = raw[:300]
    up = raw.upper().replace("/", "")
    for clause in re.split(r"[,.;\n]|\bBUT\b|\bAND NO\b", up):
        words = re.findall(r"[A-Z0-9']+", clause)
        if not words:
            continue
        neg = any(w in _NEGATIVE for w in words)
        only = any(w in _ONLY for w in words)
        # "news" and "weekend" are behaviours, not instruments.
        if "NEWS" in words or "RELEASES" in words or "NFP" in words or "CPI" in words:
            if "TRADE" in words and not neg:
                out["trade_the_news"] = True
            elif neg:
                out["trade_the_news"] = False
        if "WEEKEND" in words or "WEEKENDS" in words:
            out["hold_over_weekend"] = not neg
        # How they want it traded is an answer too. "trade like a scalper" was dropped.
        for w in words:
            if w in ("SCALP", "SCALPER", "SCALPING", "SCALPS"):
                out["style"] = "scalp"
            elif w in ("DAYTRADE", "DAYTRADER", "INTRADAY"):
                out["style"] = "intraday"
            elif w in ("SWING", "SWINGS", "SWINGTRADE"):
                out["style"] = "swing"
        for w in words:
            sym = _NAMES.get(w)
            if not sym and _is_symbol(w):
                sym = w
            cls = _CLASSES.get(w)
            if sym:
                (out["deny"] if neg and not only else out["allow"]).append(sym)
            if cls:
                (out["deny_classes"] if neg and not only else out["allow_classes"]).append(cls)
    for k in ("allow", "deny", "allow_classes", "deny_classes"):
        out[k] = sorted(set(out[k]))
    return out


def default_approval(user_id):
    """What the user set for every new goal, or None to be asked each time."""
    try:
        import db
        with db.connect() as conn:
            row = conn.execute("SELECT autopilot_approval FROM user_prefs WHERE user_id = %s",
                               (user_id,)).fetchone()
        return (row or {}).get("autopilot_approval") or None
    except Exception:
        return None


def default_style(user_id) -> str:
    """The style new goals get unless one names its own: the user's setting, else scalping."""
    try:
        import db
        with db.connect() as conn:
            row = conn.execute("SELECT autopilot_style FROM user_prefs WHERE user_id = %s",
                               (user_id,)).fetchone()
        return parse_style((row or {}).get("autopilot_style")) or "scalp"
    except Exception:
        return "scalp"


def parse_approval(value):
    """(mode, lots) from what somebody said, or None lots when no size was named.

    From chat this arrives as words, and anything that was not one of the three codes
    silently became "ask above 0.2 lots": "trade on its own" produced a plan that asked, at
    a size nobody chose. Something unreadable now means asking every time, which is the
    careful reading, and the plan says what was understood before anything starts."""
    raw = str(value or "").strip().lower()
    if not raw:
        return "auto_below_size", None
    if raw in ("auto", "confirm_all", "auto_below_size"):
        return raw, None
    import re
    lots = re.search(r"(\d+(?:\.\d+)?)\s*(?:lots?\b)?", raw)
    if lots and re.search(r"\b(above|over|bigger|larger|more than|greater)\b", raw):
        return "auto_below_size", float(lots.group(1))
    # Before the words below, or "no approval needed" and "don't ask me" read as their opposite.
    if re.search(r"\b(no|without|don'?t|do not|never|not)\s+(need\s+)?(any\s+)?(approval|approve|approving|ask|asking|confirm|confirming|permission)\b", raw):
        return "auto", None
    if re.search(r"\b(each|every|all|confirm|approve|approval|ask|permission|before)\b", raw) \
            and "autonom" not in raw:
        return "confirm_all", None
    if re.search(r"autonom|on its own|own|100|full|freedom|without asking|no approval", raw):
        return "auto", None
    return "confirm_all", None


def parse_updates(value, has_telegram=True) -> str:
    """Where a goal reports and asks: 'telegram' (and the app) or 'app' alone."""
    raw = str(value or "").strip().lower()
    if not has_telegram or not raw:
        return "app"
    if raw == "telegram":
        return raw
    import re
    if re.search(r"\b(only (here|in the app|the app)|just (here|the app)|no telegram|not on telegram|app only|here only)\b", raw):
        return "app"
    return "telegram" if re.search(r"telegram|\btg\b|\bbot\b|\byes\b", raw) else "app"


def stated_limits(answers) -> dict:
    """The instrument limits they gave, wherever they gave them.

    "Make 2% trading bitcoin" with nothing under constraints came back as "trading
    whatever is moving on the account": a goal asked for one coin, free to trade
    anything. An instrument named in the objective is a limit like any other, and the
    plan says it back before anything starts, so a misreading is caught by reading it.
    What the constraints name wins over what the objective names; a "never" from
    either one always stands."""
    cons = parse_constraints(answers.get("constraints"))
    said = parse_constraints(answers.get("objective"))
    if not (cons.get("allow") or cons.get("allow_classes")):
        cons["allow"], cons["allow_classes"] = said["allow"], said["allow_classes"]
    for k in ("deny", "deny_classes"):
        cons[k] = sorted(set(cons.get(k) or []) | set(said[k]))
    return cons


def parse_amount(value, equity=None):
    """"20%", "20 percent", "$500", "1,500", "2k" -> {money, pct}. None if unreadable.

    A percentage is a percentage of the account. The intake used to strip everything but
    the digits before this point, so "20%" arrived as 20 and a 20% loss limit became $20,
    with the daily limit worked out from that. A number this consequential is either read
    correctly and said back, or refused. It is never guessed at."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return {"money": abs(float(value)), "pct": None} if value else None
    s = str(value).strip().lower().replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(%|percent|pct)", s)
    if m:
        pct = float(m.group(1))
        if not equity or pct <= 0:
            return None
        return {"money": round(equity * pct / 100.0, 2), "pct": pct}
    m = re.search(r"(\d+(?:\.\d+)?)\s*(k\b)?", s)
    if m:
        money = float(m.group(1)) * (1000 if m.group(2) else 1)
        return {"money": money, "pct": None} if money > 0 else None
    return None


def amount_words(amount, ccy="") -> str:
    """Said back in full, so a misreading is caught before anything starts."""
    if not amount:
        return ""
    out = f"{ccy} {amount['money']:,.2f}".strip()
    return f"{out} ({amount['pct']:g}% of the account)" if amount.get("pct") else out


def understood(key, value, snapshot, base=None) -> str | None:
    """What an answer was taken to mean, shown straight back. `base` is a scheduled
    start, which the period is counted from."""
    stats = (snapshot or {}).get("stats") or {}
    equity = _num(stats.get("equity")) or _num(stats.get("balance"))
    ccy = stats.get("account_currency") or stats.get("currency") or ""
    if key == "max_loss_money":
        return "Most it can lose: " + amount_words(parse_amount(value, equity), ccy)
    if key == "objective":
        t = parse_objective(value, equity)
        if t.get("target_money"):
            return f"Target: {ccy} {t['target_money']:,.2f}" + (
                f" ({t['target_pct']:g}% of the account)" if t.get("target_pct") else "")
        return "No figure as a target: it trades for the period."
    if key == "horizon":
        return "Runs until " + _horizon(value, base).strftime("%Y-%m-%d %H:%M UTC")
    if key == "starts_at":
        try:
            d = parse_start(value)
        except ValueError:
            return None
        return f"Starts {d:%a %d %b %H:%M} UTC" if d else "Starts as soon as you approve it"
    if key == "approval_mode":
        mode, lots = parse_approval(value)
        return {"auto": "Understood: full autonomy, inside your limits",
                "confirm_all": "Understood: it asks you before every trade"}.get(
            mode, f"Understood: on its own up to {lots or 0.2} lots, and it asks above that")
    if key == "style":
        return f"Understood: {STYLE_WORDS.get(parse_style(value), 'Scalping').lower()}"
    if key == "updates":
        return ("Understood: updates and approvals on Telegram as well as here"
                if parse_updates(value) == "telegram" else "Understood: updates in the app only")
    if key == "constraints":
        c = parse_constraints(value)
        bits = []
        if c.get("allow") or c.get("allow_classes"):
            bits.append("only " + ", ".join(c["allow"] + c["allow_classes"]))
        if c.get("deny") or c.get("deny_classes"):
            bits.append("never " + ", ".join(c["deny"] + c["deny_classes"]))
        if c.get("style"):
            bits.append(f"{c['style']} style")
        if c.get("trade_the_news") is True:
            bits.append("may trade through the news")
        if c.get("trade_the_news") is False:
            bits.append("stays out around high-impact releases")
        if c.get("hold_over_weekend"):
            bits.append("may hold over the weekend")
        return "Understood: " + "; ".join(bits) if bits else "No restrictions taken from that."
    return None


def apply_limits(plan, changes, equity) -> tuple:
    """The user changing a limit themselves. Returns (plan, errors). Nothing else in the
    plan moves, and a value that cannot be read is refused rather than guessed at."""
    plan = json.loads(json.dumps(plan))
    h = plan.setdefault("hard", {})
    errors = []
    # The names the plan itself uses mean the same thing. A model reads those, and asking
    # for target_money here used to do nothing at all, and say nothing about it.
    aliases = {"target_money": "target", "max_loss_money": "max_loss", "daily_loss_stop_money": "daily_loss",
               "daily_loss_money": "daily_loss", "max_risk_per_trade_pct": "risk_per_trade_pct",
               "risk_pct": "risk_per_trade_pct", "max_concurrent_positions": "max_positions",
               "trading_style": "style", "add_instrument": "add_instruments",
               "remove_instrument": "remove_instruments", "instruments_allow": "instruments"}
    changes = {aliases.get(k, k): v for k, v in (changes or {}).items()}
    for k in ("instruments", "add_instruments", "remove_instruments"):
        if isinstance(changes.get(k), (list, tuple)):     # ["ALL"] read as text was "['ALL']"
            changes[k] = ", ".join(str(x) for x in changes[k])
    known = {"target", "max_loss", "daily_loss", "risk_per_trade_pct", "max_positions", "style",
             "approval_mode", "updates", "instruments", "add_instruments", "remove_instruments", "horizon"}
    for k in changes:
        if k not in known:
            errors.append(f"There is no limit called {k}.")
    adjusted = []
    for field, money_key, pct_key in (("max_loss", "max_loss_money", "max_loss_pct"),
                                      ("daily_loss", "daily_loss_stop_money", "daily_loss_pct"),
                                      ("target", "target_money", "target_pct")):
        if field not in changes:
            continue
        raw = changes[field]
        if field == "daily_loss" and str(raw if raw is not None else "").strip().lower() in ("", "none", "no limit", "no cap"):
            h[money_key], h[pct_key] = None, None      # no separate daily limit: its own judgement
            continue
        if field == "target" and str(raw).strip().lower() in ("", "none", "0", "null"):
            errors.append("Every goal needs a target. Give an amount like 500, or a percentage like 2%.")
            continue
        amt = parse_amount(raw, equity)
        if not amt:
            errors.append(f"Could not read {raw!r}. Try an amount like 500, or a percentage like 5%.")
            continue
        h[money_key], h[pct_key] = round(amt["money"], 2), amt["pct"]
    if "risk_per_trade_pct" in changes and str(changes["risk_per_trade_pct"] if changes["risk_per_trade_pct"]
                                                   is not None else "").strip().lower() in ("", "none", "no limit", "no cap"):
        h["max_risk_per_trade_pct"] = None             # sized each time, inside the overall limit
    elif "risk_per_trade_pct" in changes:
        v = _num(str(changes["risk_per_trade_pct"]).replace("%", "").strip())
        if not v or v <= 0 or v > 100:
            errors.append("Risk per trade needs to be a percentage above zero.")
        else:
            h["max_risk_per_trade_pct"] = v
    if "max_positions" in changes:
        raw = str(changes["max_positions"] if changes["max_positions"] is not None else "").strip().lower()
        v = _num(raw)
        if raw in ("", "none", "no cap", "no limit", "unlimited", "any"):
            h["max_concurrent_positions"] = None        # no cap: the loss limit does the limiting
        elif not v or v < 1:
            errors.append("Positions at once needs to be at least 1, or blank for no cap.")
        else:
            h["max_concurrent_positions"] = int(v)
    if "style" in changes:
        style = parse_style(changes["style"])
        if style:
            # Theirs now: the goal can change its approach, not how they said to trade.
            plan.setdefault("soft", {}).update(style=style, style_by_client=True)
        else:
            errors.append(f"There is no style called {changes['style']!r}. Try scalping, intraday, swing or position.")
    # How much it may do without asking, and where it reports. It takes effect on the next
    # trade: the guard reads this from the plan each time.
    if "instruments" in changes:
        raw = everything_read(str(changes["instruments"] or "").strip())
        # "all" anywhere in the list means no list; a ban named beside it ("all, no crypto") stays.
        anything = not raw.strip() or means_everything(raw)
        cons = parse_constraints(raw)
        unread = unread_instruments(raw)
        if unread:
            errors.append(f"Could not read {', '.join(unread)} as instruments. Try all, BTCUSD, gold and silver, or no crypto.")
        else:
            h["instruments_allow"] = [] if anything else [s.upper() for s in cons.get("allow") or []]
            h["instruments_deny"] = [s.upper() for s in cons.get("deny") or []]
            h["allow_classes"] = [] if anything else cons.get("allow_classes") or []
            h["deny_classes"] = cons.get("deny_classes") or []
    if "add_instruments" in changes:
        raw = everything_read(str(changes["add_instruments"] or "").strip())
        cons = parse_constraints(raw)
        unread = unread_instruments(raw) if raw else ["nothing"]
        if unread:
            errors.append(f"Could not read {', '.join(unread)} as instruments. Try all, BTCUSD, gold or forex.")
        else:
            if means_everything(raw):
                # Adding everything is dropping the list.
                h["instruments_allow"], h["allow_classes"] = [], []
            # On a goal that trades anything there is no list to add to, so only a ban can lift.
            if h.get("instruments_allow") or h.get("allow_classes"):
                h["instruments_allow"] = sorted({*(h.get("instruments_allow") or []), *cons["allow"]})
                h["allow_classes"] = sorted({*(h.get("allow_classes") or []), *cons["allow_classes"]})
            h["instruments_deny"] = sorted(({*(h.get("instruments_deny") or [])} - {*cons["allow"]}) | {*cons["deny"]})
            h["deny_classes"] = sorted(({*(h.get("deny_classes") or [])} - {*cons["allow_classes"]}) | {*cons["deny_classes"]})
    if "remove_instruments" in changes:
        raw = str(changes["remove_instruments"] or "").strip()
        cons = parse_constraints(raw)
        syms = {*cons["allow"], *cons["deny"]}
        classes = {*cons["allow_classes"], *cons["deny_classes"]}
        unread = unread_instruments(raw) if raw else ["nothing"]
        if unread:
            errors.append(f"Could not read {', '.join(unread)} as instruments. Try BTCUSD, gold or forex.")
        elif means_everything(raw):
            errors.append("That would leave it nothing to trade. Say what it should trade instead.")
        elif h.get("instruments_allow") or h.get("allow_classes"):
            allow = [s for s in h.get("instruments_allow") or [] if s not in syms]
            kept = [c for c in h.get("allow_classes") or [] if c not in classes]
            if not allow and not kept:
                errors.append("That would leave it nothing to trade. Say what it should trade instead.")
            else:
                h["instruments_allow"], h["allow_classes"] = allow, kept
        else:   # It trades anything, so taking one away means never that one.
            h["instruments_deny"] = sorted({*(h.get("instruments_deny") or []), *syms})
            h["deny_classes"] = sorted({*(h.get("deny_classes") or []), *classes})
    if not errors and changes.keys() & {"instruments", "add_instruments", "remove_instruments"}:
        import autopilot_hunt as hunt
        for s in h.get("instruments_allow") or []:
            if not hunt.allowed(s, h):
                errors.append(f"{s} is ruled out by this goal's own limits. Take that limit off first.")
        if len(h.get("instruments_allow") or []) > hunt.MAX_SYMBOLS:
            errors.append(f"It can keep {hunt.MAX_SYMBOLS} instruments on its screen at once. Pick the ones that matter most.")
    if "horizon" in changes:
        raw = str(changes["horizon"] or "").strip()
        try:
            base = parse_start(plan.get("starts_at"))
        except ValueError:
            base = None
        if not readable_period(raw):
            errors.append(f"Could not read {raw!r} as a period. Try today, 3 days, this week or until I stop it.")
        else:
            end = _horizon(raw, base)
            if end <= (base or datetime.now(timezone.utc)) + timedelta(minutes=15):
                errors.append("That period has already ended. Give it one that is still to come.")
            else:
                plan["horizon_end"], plan["horizon_text"] = end.isoformat(), raw
    if "approval_mode" in changes:
        mode, lots = parse_approval(changes["approval_mode"])
        h["approval_mode"] = mode
        if lots:
            h["approval_threshold_lots"] = lots
    if "updates" in changes:
        plan["updates"] = parse_updates(changes["updates"])
    if h.get("max_loss_money") and h.get("daily_loss_stop_money") \
            and h["daily_loss_stop_money"] > h["max_loss_money"]:
        # Nobody should have to work out which limit is bigger. A day can never lose more than the
        # whole goal, so the day's figure comes down to the overall one, and they are told.
        h["daily_loss_stop_money"], h["daily_loss_pct"] = h["max_loss_money"], h.get("max_loss_pct")
        adjusted.append(f"The daily limit is now {h['max_loss_money']:,.2f}, the same as the most it can lose "
                        f"overall, since a day cannot lose more than the whole goal.")
    # The goal's own words should not contradict a target just changed: "make 2%" over a 4% target.
    if "target" in changes and not errors and str(changes["target"]).strip():
        plan["objective"] = retarget_text(plan.get("objective"), changes["target"])
    plan["version"] = int(plan.get("version") or 1) + 1
    if adjusted:
        plan["_adjusted"] = adjusted
    return plan, errors


# "all", "everything", "all instruments", "any market": no list at all, which is what an
# empty list already means. Read word by word they named no instrument, so "all" was
# refused as one it could not find, and "gold, all" could not be saved either.
_EVERYTHING = re.compile(
    r"^(?:trade\s+|on\s+)?(?:all|any|anything|everything|every)"
    r"(?:\s+(?:of\s+them|instruments?|symbols?|markets?|assets?|tickers?|available|tradable|tradeable|"
    r"you\s+can|it\s+can|there\s+is))*$"
    r"|^whatever(?:\s+is)?(?:\s+moving)?$|^no\s+limits?$|^unlimited$|^anything\s+goes$",
    re.I)
# "everything but gold" is a ban on gold, not a request for it.
_EVERYTHING_BUT = re.compile(
    r"\b(?:all|everything|anything|any)\b(?:\s+(?:instruments?|symbols?|markets?|assets?))?\s+"
    r"(?:but|except(?:\s+for)?|apart\s+from|other\s+than|besides|excluding)\s+", re.I)


def _list_parts(raw) -> list:
    return [p.strip(" .!") for p in re.split(r"[,;\n]|\band\b", str(raw or ""), flags=re.I) if p.strip(" .!")]


def everything_read(raw) -> str:
    """'everything but gold' -> 'all, no gold', so the rest of the reading needs no new rules."""
    return _EVERYTHING_BUT.sub("all, no ", str(raw or ""))


def means_everything(raw) -> bool:
    """Does the list let it trade anything? Bans named alongside still stand."""
    return any(_EVERYTHING.match(p) for p in _list_parts(everything_read(raw)))


def unread_instruments(raw) -> list:
    """The parts of a list that name no instrument. `parse_constraints` keeps what it knows and
    drops the rest, which is right for a sentence and wrong for a list somebody just typed:
    "BTCUSD, banana" would quietly lose the banana, and a typo with it."""
    parts = [p for p in _list_parts(everything_read(raw)) if not _EVERYTHING.match(p)]
    keys = ("allow", "deny", "allow_classes", "deny_classes")
    return [p for p in parts if not any(parse_constraints(p).get(k) for k in keys)]


STYLE_WORDS = {"scalp": "Scalping", "intraday": "Intraday", "swing": "Swing", "position": "Position"}
STYLE_SUB = {"scalp": "Quick trades, minutes to about an hour.",
             "intraday": "Trades held for hours, closed by the end of the day.",
             "swing": "Trades held for days.", "position": "Trades held for days to weeks."}
# What the style means at the desk, in the timeframes the screens and the guard already use
# (autopilot_hunt.STYLE_TF). The goal's agent is handed this, not just the word.
STYLE_MEANS = {
    "scalp": "Scalping: entries on M5, direction from M15. Quick trades held minutes to about an hour, "
             "several a session when the market moves, and out fast when a trade stalls. Stops go beyond "
             "the M5 noise and well clear of the spread, targets where price can get within the hour. "
             "Do not sit in a trade for hours hoping.",
    "intraday": "Intraday: entries on M15, direction from H1. Trades held for hours and closed before the "
                "day ends. Stops and targets sized on the M15 to H1 ATR.",
    "swing": "Swing: entries on H1, direction from H4. Trades held for days through normal pullbacks. "
             "Wider stops and targets sized on the H4 ATR, few trades.",
    "position": "Position: entries on H4, direction from D1. Trades held for days to weeks on the bigger "
                "trend. Wide stops, very few trades.",
}


def parse_style(value) -> str | None:
    """How somebody says it to the plan's name for it. None if it is none of them."""
    s = str(value or "").strip().lower()
    if "scalp" in s:
        return "scalp"
    if "intra" in s or "day" in s:
        return "intraday"
    if "swing" in s:
        return "swing"
    if "position" in s or "long term" in s or "long-term" in s:
        return "position"
    return None


def retarget_text(text, target) -> str:
    """Text naming a target, with the new one in its place. Unchanged if it names none."""
    import re
    s, new = str(text or ""), str(target).strip()
    return re.sub(r"\d+(?:\.\d+)?\s*(?:%|percent|pct)|[$£€]\s?\d[\d,]*(?:\.\d+)?", new, s, count=1, flags=re.I)


def readable_period(raw) -> bool:
    """Is this a period `_horizon` understands? It falls back to a day for anything else,
    which is fine for a default and wrong for what somebody just typed."""
    import re
    s = str(raw or "").strip().lower()
    if not s:
        return False
    if re.search(r"\d+(?:\.\d+)?\s*(min|minute|hour|hr|h\b|day|d\b|week|wk|month)", s) \
            or re.search(r"today|tomorrow|week|month|stop|until|ongoing|\bday\b", s):
        return True
    try:
        datetime.fromisoformat(s.replace("z", "+00:00"))
        return True
    except ValueError:
        return False


def stated_target(answers, equity) -> dict:
    """The profit target: named on its own, or in the objective. {} if neither gives one."""
    raw = answers.get("target")
    if raw not in (None, ""):
        amt = parse_amount(raw, equity)
        if amt and amt.get("money"):
            return {"target_money": round(abs(amt["money"]), 2), "target_pct": amt.get("pct")}
    return parse_objective(answers.get("objective"), equity)


def parse_objective(text, equity) -> dict:
    """A target as money, if the objective states one. "20%" or "$500"."""
    import re
    s = str(text or "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent|pct)", s, re.I)
    if m and equity:
        pct = float(m.group(1))
        return {"target_pct": pct, "target_money": round(equity * pct / 100.0, 2)}
    m = re.search(r"(?:[$£€]|R|USD|ZAR|GBP|EUR)\s?(\d[\d,]*(?:\.\d+)?)", s) \
        or re.search(r"(\d[\d,]*(?:\.\d+)?)\s?(?:USD|ZAR|GBP|EUR|DOLLARS|BUCKS)", s, re.I)
    if m:
        return {"target_money": float(m.group(1).replace(",", ""))}
    return {}


def reality(plan, snapshot) -> list:
    """What a trader would say looking at this plan, before it starts. Not refusals,
    it is their call, but they should be told, in numbers, not find out by watching
    a goal that cannot do what it was asked."""
    h = plan.get("hard") or {}
    out = []
    cap, target = _num(h.get("max_loss_money")), _num(h.get("target_money"))
    ccy = h.get("currency") or ""
    if cap and target:
        ratio = target / cap
        if ratio >= 8:
            out.append(f"The target is {ratio:.0f} times the most you will let it lose "
                       f"({ccy} {target:,.0f} against {ccy} {cap:,.0f}). A normal trade makes 2 to "
                       f"3 times what it risks, so this needs a long unbroken run of winners. "
                       f"Expect it to run out of room or time first.")
    try:
        hours = (datetime.fromisoformat(plan["horizon_end"])
                 - (start_of(plan) or datetime.now(timezone.utc))).total_seconds() / 3600
    except Exception:
        hours = None
    equity = _num((snapshot.get("stats") or {}).get("equity")) or 0
    if target and equity and hours and hours <= 48 and target / equity >= 0.05:
        out.append(f"{target / equity * 100:.0f}% of the account in {hours:.0f} hours is far beyond "
                   f"what careful risk can make. It will look for good trades rather than force them.")
    pct = _num(h.get("max_risk_per_trade_pct"))
    rr = _num((plan.get("soft") or {}).get("target_rr")) or 2.0
    if target and equity and pct:
        wins = target / (equity * pct / 100.0 * rr)
        if wins >= 5:
            out.append(f"At {pct:g}% a trade aiming for {rr:g} to 1, the target takes about "
                       f"{wins:.0f} winning trades with no losers. You can change the risk per "
                       f"trade below.")
    if cap and equity and cap / equity > 0.5:
        out.append(f"A {ccy} {cap:,.0f} limit is more than half the account.")
    if cap and equity and cap / equity < 0.003:
        out.append(f"A {ccy} {cap:,.0f} limit is very small for a {ccy} {equity:,.0f} account. Many "
                   f"instruments cannot be traded at their smallest size with a sensible stop inside it.")
    return out


def plan_hash(plan) -> str:
    """A hash over the HARD half only.

    Deliberately not over the whole plan: the agent is expected to retune `soft`
    constantly, and if that invalidated the approval the user would be asked to
    re-approve several times a day and would stop reading it. An approval that is
    always being asked for is an approval nobody gives attention to.
    """
    hard = {k: (plan.get("hard") or {}).get(k) for k in HARD_KEYS}
    return hashlib.sha256(json.dumps(hard, sort_keys=True, default=str).encode()).hexdigest()[:16]


def read_account(user_id, account=None) -> dict:
    """Everything that does not need asking. Every failure is recorded rather
    than swallowed, because an intake that silently saw no positions is an
    intake that will plan around positions it does not know about."""
    import agent
    out, errors = {}, {}

    def grab(key, tool, args=None):
        try:
            r = agent.execute_tool(tool, dict(args or {}), user_id)
            if isinstance(r, dict) and r.get("error"):
                errors[key] = str(r["error"])[:200]
            else:
                out[key] = r
        except Exception as e:
            errors[key] = f"{type(e).__name__}: {e}"[:200]

    acct = {"account": str(account)} if account else {}
    grab("accounts", "list_accounts")
    # The goal's own account, from whichever broker holds it. list_accounts answers for the
    # ACTIVE broker only, so a goal Continuum set up in the background on an MT5 demo found
    # its account missing, counted it as real money (unknown is real), and held every goal
    # for a paper run and the client's press.
    if account:
        try:
            import autopilot_api
            mine = next((a for a in autopilot_api._user_accounts(user_id)
                         if str(a.get("account")) == str(account)), None)
        except Exception:
            mine = None
        if mine:
            rows = out.get("accounts")
            rows = rows.get("accounts") if isinstance(rows, dict) else rows
            rows = [r for r in (rows or []) if isinstance(r, dict)
                    and str(r.get("account") or r.get("login") or "") != str(account)]
            rows.append({"account": str(account), "type": mine.get("type"), "real": mine.get("real"),
                         "currency": mine.get("currency")})
            out["accounts"] = rows
            errors.pop("accounts", None)
    grab("stats", "account_stats", acct)
    grab("positions", "positions", acct)
    grab("orders", "orders", acct)
    grab("risk", "risk_status", acct)
    grab("history", "history", dict(range="last_month", **acct))

    try:
        import risk_gate
        out["risk_settings"] = risk_gate.settings_for(user_id, str(account or ""))
    except Exception as e:
        errors["risk_settings"] = str(e)[:200]
    try:
        out["memory"] = (agent.read_memory(user_id) or "")[:2000]
    except Exception:
        pass
    out["default_approval"] = default_approval(user_id)
    out["default_style"] = default_style(user_id)
    try:
        import connections
        out["telegram"] = any(c["kind"] == "telegram" and c["enabled"] for c in connections.listing(user_id))
    except Exception:
        out["telegram"] = False
    try:
        import billing
        st = billing.get_state(user_id)
        import edition
        out["plan"] = {"key": st.get("plan"), "active": st.get("active"),
                       # None on Community: no credits exist, so none can run short.
                       "credits": billing.balance(user_id) if edition.metered() else None,
                       "limits": (st.get("limits") or {})}
    except Exception as e:
        errors["plan"] = str(e)[:200]
    try:
        # Which data sources this instance actually has. The agent plans around
        # what is installed rather than assuming a module exists and failing on
        # the tool call, which is the rule everywhere else in core.
        import edition
        out["modules"] = sorted(edition._active_modules())
    except Exception:
        out["modules"] = []

    out["read_at"] = datetime.now(timezone.utc).isoformat()
    if errors:
        out["errors"] = errors
    # The snapshot is stored on the draft as JSON. A saved risk rule brings its row's
    # user_id (UUID) and updated_at (datetime), and a broker can hand back a Decimal:
    # plain json.dumps refused them, the INSERT raised, and anyone with their own risk
    # rules saw "JSON.parse: unexpected character" on every account they picked.
    return json.loads(json.dumps(out, default=_json_safe))


def _json_safe(v):
    from decimal import Decimal
    if isinstance(v, Decimal):
        return float(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "replace")
    if isinstance(v, (set, frozenset, tuple)):
        return list(v)
    return str(v)


def _is_real(snapshot, account) -> bool:
    """Is the account a live one? Unknown counts as REAL, because the cost of
    being wrong runs one way only."""
    accts = ((snapshot.get("accounts") or {}).get("accounts")
             if isinstance(snapshot.get("accounts"), dict) else snapshot.get("accounts")) or []
    for a in accts:
        if str(a.get("account") or a.get("login") or "") == str(account):
            # The account row says so outright. Reading the broker's label for "demo"
            # missed it (this demo's type is "Entry Station"), so every demo counted
            # as real money and could only ever start in shadow.
            if isinstance(a.get("real"), bool):
                return a["real"]
            t = str(a.get("type") or a.get("kind") or "").lower()
            return "demo" not in t
    return True


def _sources(phrase: str) -> str:
    """What the trader reads, naming the optional sources installed here (Central Banks)."""
    import autopilot_brief
    return autopilot_brief.with_optional(phrase, "Fed Watch, yields")


def build(user_id, answers, snapshot, account=None) -> dict:
    """Turn five answers plus what we read into a contract.

    The user's own `risk_settings` are folded in as ceilings, and where the two
    disagree the TIGHTER wins. Somebody who wrote down a 1% rule and then told
    Autopilot 3% has contradicted themselves, and resolving that in the riskier
    direction would be indefensible.
    """
    rs = snapshot.get("risk_settings") or {}
    stats = snapshot.get("stats") or {}
    ccy = stats.get("account_currency") or stats.get("currency") or "USD"
    equity = _num(stats.get("equity")) or _num(stats.get("balance")) or 0.0

    cons = stated_limits(answers)
    # Exactly what they said. This used to be quietly capped at half the account, and
    # the prose then reported a limit they had never given.
    loss = parse_amount(answers.get("max_loss_money"), equity) or {"money": 0.0, "pct": None}
    cap = abs(loss["money"])

    # How much a trade risks, how many it holds and how much a day may cost are decided as it
    # trades, by the model, inside the overall limit. Nothing is preset unless they set it for
    # this goal: a fixed "1% a trade" or "3 at once" was a guess that could fail the target.
    per_trade = _num(answers.get("max_risk_per_trade_pct"))

    try:
        start = parse_start(answers.get("starts_at"))
    except ValueError:
        start = None
    # No period named: 24 hours (the owner's default, 17 Dec 2026), not "until today's close".
    period = str(answers.get("horizon") or "").strip() or "24 hours"
    horizon = _horizon(period, start)
    hours = (horizon - (start or datetime.now(timezone.utc))).total_seconds() / 3600
    day_stop = _num(answers.get("daily_loss_stop_money"))
    day_stop = min(day_stop, cap) if (day_stop and cap) else day_stop
    target = stated_target(answers, equity)
    # Scalping unless they say otherwise for this goal (the owner's rule, 7 Nov 2026). They change
    # it on the goal's page or in chat; the goal itself cannot.
    style = parse_style(answers.get("style")) or cons.get("style") or default_style(user_id)
    accounts = [int(account)] if account else []

    mode, said_lots = parse_approval(answers.get("approval_mode") or snapshot.get("default_approval"))

    updates = parse_updates(answers.get("updates"), bool(snapshot.get("telegram")))

    plan = {
        "updates": updates,
        "version": 1,
        "horizon_text": period,
        "objective": str(answers.get("objective") or "Trade the account's edge for the period"),
        "starts_at": start.isoformat() if start else None,
        "horizon_end": horizon.isoformat(),
        "hard": {
            "max_loss_money": round(cap, 2),
            "max_loss_pct": loss.get("pct"),
            "currency": ccy,
            "accounts": accounts,
            "instruments_allow": [s.upper() for s in (cons.get("allow") or [])],
            "instruments_deny": [s.upper() for s in (cons.get("deny") or [])],
            "allow_classes": cons.get("allow_classes") or [],
            "deny_classes": cons.get("deny_classes") or [],
            "constraints_note": cons.get("note") or "",
            "target_money": target.get("target_money"),
            "target_pct": target.get("target_pct"),
            # What happens at the end. A goal with a deadline finishes flat unless told.
            "on_end": (answers.get("on_end") or "flatten"),
            # Only if they set one. It used to be 3 when they had not: a number nobody chose, with
            # no evidence behind it, refusing trades the loss limit (counted at the stops) allowed.
            "max_concurrent_positions": int(_num(answers.get("max_concurrent_positions")))
            if _num(answers.get("max_concurrent_positions")) else None,
            "max_risk_per_trade_pct": round(per_trade, 2) if per_trade else None,
            "daily_loss_stop_money": round(day_stop, 2) if day_stop else None,
            "approval_mode": mode,
            "approval_threshold_lots": said_lots or _num(answers.get("approval_threshold_lots")) or 0.2,
            "hold_over_weekend": bool(cons.get("hold_over_weekend", False)),
            # Whether to be in the market for a release is the model's call, with the calendar
            # in front of it. Only if the client said to stay out does code enforce that.
            "trade_the_news": bool(cons.get("trade_the_news", True)),
            # Freeze, not flatten, is the default: every Autopilot position is
            # required to carry a stop (autopilot_guard §6), so frozen
            # positions are bounded ones, and flattening realises the whole
            # loss at the single worst moment, which is the moment the cap broke.
            "on_breach": (answers.get("on_breach") or "freeze").lower(),
            # Off by default: the loss cap counts the goal's OWN trades, and a
            # cap fed by positions the user opened by hand would abort a goal
            # for somebody else's loss. On, the goal manages every position on
            # the account: which is what you want when its job is the account
            # rather than its own trades.
            "manage_existing": str(answers.get("manage_existing") or "").lower() in ("yes", "true", "1"),
        },
        "soft": {
            "style": style,
            "style_by_client": True,
            "target_rr": _num(rs.get("reward_rr")) or 2.0,
            "watch_instruments": [s.upper() for s in (cons.get("watch") or [])],
            "analysts": [],
        },
        "steps": [],
        "abort_if": ["the loss limit is reached", "the broker session cannot be restored",
                     "the user says stop", "two consecutive guard breaches"],
    }
    plan["version"] = 1
    return plan


def refusals(user_id, plan, snapshot, mode="shadow", real_ok=False) -> list:
    """Reasons not to start at all. Returned as sentences for the user.

    `real_ok`: the client already said yes to live goals on this account, by switching on a
    Continuum set to start its goals itself on the account (its dialog says so). Then a
    real-money account is no reason to go to paper first or to wait for a press."""
    out = []
    hard = plan.get("hard") or {}
    stats = snapshot.get("stats") or {}
    equity = _num(stats.get("equity")) or _num(stats.get("balance")) or 0.0

    if not (snapshot.get("accounts") or snapshot.get("stats")):
        out.append("No broker account could be read. Connect one on the Accounts page first.")
    if not hard.get("accounts"):
        out.append("No account was chosen for this goal.")
    start = start_of(plan)
    if start:
        if start > datetime.now(timezone.utc) + timedelta(days=60):
            out.append("A goal can be scheduled up to 60 days ahead.")
        try:
            if datetime.fromisoformat(plan["horizon_end"]) <= start + timedelta(minutes=15):
                out.append("It would end before it had started. Give it a period after its start.")
        except (KeyError, TypeError, ValueError):
            pass
    cap = _num(hard.get("max_loss_money")) or 0
    if cap <= 0:
        out.append("A loss limit is required. Autopilot will not trade without one.")
    if (_num(hard.get("target_money")) or 0) <= 0:
        out.append("This goal has no target, and every goal needs one. Say what it should be in the "
                   "chat, or set it on the goal's page.")
    risk = snapshot.get("risk") or {}
    if isinstance(risk, dict) and risk.get("can_trade_now") is False:
        # Not a refusal: it is normal to set a goal up outside your own hours.
        pass
    pl = snapshot.get("plan") or {}
    # Metered editions only. A goal keeps the snapshot it was set up with, so one made on
    # Community before credits stopped applying there still carries a balance (-34).
    if _metered() and pl.get("credits") is not None and int(pl["credits"]) < 500:
        out.append(f"Only {pl['credits']} credits left, which will not cover a day of "
                   f"running. Top up first.")
    if mode == "live" and not real_ok and _is_real(snapshot, (hard.get("accounts") or [None])[0]):
        out.append("This is a real-money account, so the first goal on it must be a "
                   "shadow run. Promote it to live once you have seen a scorecard.")
    return out


def describe(plan) -> str:
    """The contract in sentences. This is what the user approves, so it is prose with a
    short list of limits, not a rendering of the JSON."""
    h = plan.get("hard") or {}
    so = plan.get("soft") or {}
    ccy = h.get("currency") or ""
    end = str(plan.get("horizon_end") or "")[:16].replace("T", " ")
    classes = {"crypto": "crypto", "metals": "metals", "indices": "indices", "energy": "energy",
               "fx": "forex"}
    allow = list(h.get("instruments_allow") or []) + [classes.get(c, c) for c in h.get("allow_classes") or []]
    deny = list(h.get("instruments_deny") or []) + [classes.get(c, c) for c in h.get("deny_classes") or []]
    what = ", ".join(allow) if allow else "whatever is moving on the account"
    target = h.get("target_money")
    lines = [
        f"**What I am trying to do.** {plan.get('objective')}"
        + (f" (a target of {ccy} {float(target):,.2f}"
           + (f", {float(h['target_pct']):g}% of the account" if h.get("target_pct") else "") + "). "
           "When I reach it, I close what is open to keep it, cancel what is waiting, and stop."
           if target else "."),
        *([f"**Starts.** {str(plan['starts_at'])[:16].replace('T', ' ')} UTC. Until then it is "
           f"scheduled: nothing is watched, traded or charged."] if plan.get("starts_at") else []),
        f"**Until.** {end} UTC. I hunt for trades the whole time the market is open, and "
        + ("I close anything still open at the end." if h.get("on_end", "flatten") == "flatten"
           else "I leave open trades in place at the end.") + "",
        f"**On.** Account {', '.join(str(a) for a in (h.get('accounts') or []))}, trading {what}."
        + (f" Never {', '.join(deny)}." if deny else ""),
        f"**The most this can lose.** {ccy} {float(h.get('max_loss_money') or 0):,.2f}"
        + (f" ({float(h['max_loss_pct']):g}% of the account)" if h.get("max_loss_pct") else "")
        + f", measured at the stops: I will "
        f"not open a trade that could take it past that. Only a gap straight through a stop "
        f"could lose more. If it is ever reached I stop and "
        + ("close everything" if h.get("on_breach") == "flatten"
           else "leave open positions to the stops they already have") + ".",
        *([f"**A day's worst case.** {ccy} {float(h.get('daily_loss_stop_money') or 0):,.2f}."]
          if h.get("daily_loss_stop_money") and h.get("daily_loss_stop_money") != h.get("max_loss_money") else []),
        (f"**Per trade.** At most {h.get('max_risk_per_trade_pct')}% of the account"
         if h.get("max_risk_per_trade_pct") else
         "**Per trade.** How much each trade risks, and how many I hold, I decide as I go, inside the limit above")
        + (f", {h.get('max_concurrent_positions')} positions at once" if h.get("max_concurrent_positions") else "")
        + ", and every one carries a stop.",
        f"**How I work.** {so.get('style')} style. Every decision is mine, made on all the data here: "
        + _sources("news, the calendar, Fed Watch, yields, positioning, political posts and your analysis ")
        + f"agents. A trade needs a read across those, not just a chart. Break-even, trailing and "
        f"exits are my judgment on each trade, not a fixed rule. A cheap check watches between "
        f"sittings, so {'credits go' if _metered() else 'model calls go'} on real decisions.",
        ("**Trades you already have.** I run these too."
         if h.get("manage_existing") else "**Trades you already have.** I leave them alone."),
        ("**News.** Whether to be in the market for a release is my call." if h.get("trade_the_news")
         else "**News.** I stay out for ten minutes before a high-impact release and five after."),
        ("**The weekend.** I may hold over it." if h.get("hold_over_weekend")
         else "**The weekend.** I am out before Friday's close."),
    ]
    mode = h.get("approval_mode")
    if mode == "confirm_all":
        lines.append("**Approval.** I ask you before every trade.")
    elif mode == "auto_below_size":
        lines.append(f"**Approval.** I trade on my own up to "
                     f"{h.get('approval_threshold_lots')} lots and ask above that.")
    else:
        lines.append("**Approval.** I trade on my own, inside the limits above.")
    if plan.get("updates") == "telegram":
        lines.append("**Updates.** I tell you what I do on Telegram as well as here, and you can "
                     "approve from there.")
    if plan.get("steps"):
        lines.append("**Plan.**\n" + "\n".join(
            f"{i + 1}. {st.get('what')}" for i, st in enumerate(plan["steps"])))
    return "\n\n".join(lines)


def diff_hard(old, new) -> list:
    """What changed in the half that needs re-approval, as sentences."""
    o, n = (old or {}).get("hard") or {}, (new or {}).get("hard") or {}
    out = []
    words = {"auto": "full autonomy", "confirm_all": "approve each trade", "auto_below_size": "ask above a size"}
    labels = {"max_loss_money": "most it can lose", "target_money": "target",
              "daily_loss_stop_money": "most it can lose in a day", "max_risk_per_trade_pct": "risk per trade (%)",
              "max_concurrent_positions": "positions at once", "instruments_allow": "only trades",
              "allow_classes": "only trades", "instruments_deny": "never trades", "deny_classes": "never trades"}
    show = lambda v: (", ".join(str(x) for x in v) or "no limit") if isinstance(v, list) else ("none" if v is None else v)  # noqa: E731
    for k in HARD_KEYS:
        a, b = o.get(k), n.get(k)
        if a != b and not (isinstance(a, (list, type(None))) and isinstance(b, (list, type(None))) and not a and not b):
            if k == "approval_mode":
                out.append(f"approval: {words.get(a, a)} → {words.get(b, b)}")
            else:
                out.append(f"{labels.get(k, k.replace('_', ' '))}: {show(a)} → {show(b)}")
    return out


def diff_terms(old, new) -> list:
    """Everything the client can see change, as sentences: the limits, how it trades, how long."""
    out = diff_hard(old, new)
    a, b = ((old or {}).get("soft") or {}).get("style"), ((new or {}).get("soft") or {}).get("style")
    if a != b:
        out.append(f"style: {STYLE_WORDS.get(a, a)} → {STYLE_WORDS.get(b, b)}")
    if (old or {}).get("updates") != (new or {}).get("updates"):
        out.append("updates: " + ("on Telegram as well as here" if (new or {}).get("updates") == "telegram" else "in the app only"))
    if (old or {}).get("horizon_end") != (new or {}).get("horizon_end"):
        out.append(f"until: {str((new or {}).get('horizon_end'))[:16].replace('T', ' ')} UTC")
    return out


def loosens(old, new) -> list:
    """What this change gives a started goal more room to do. The user's press, never the
    assistant's say-so: they are the same kind of decision as starting it."""
    o, n = (old or {}).get("hard") or {}, (new or {}).get("hard") or {}
    out = []
    for key, label in (("max_loss_money", "lose more"), ("daily_loss_stop_money", "lose more in a day"),
                       ("max_risk_per_trade_pct", "risk more on a trade"),
                       ("max_concurrent_positions", "hold more positions")):
        a, b = _num(o.get(key)), _num(n.get(key))
        if a is not None and (b is None or b > a):
            out.append(label)
    was = {*(o.get("instruments_allow") or []), *(o.get("allow_classes") or [])}
    now = {*(n.get("instruments_allow") or []), *(n.get("allow_classes") or [])}
    if (was and not now) or (was and now - was) \
            or ({*(o.get("instruments_deny") or [])} - {*(n.get("instruments_deny") or [])}) \
            or ({*(o.get("deny_classes") or [])} - {*(n.get("deny_classes") or [])}):
        out.append("trade more instruments")
    try:
        if datetime.fromisoformat(str(new["horizon_end"])) > datetime.fromisoformat(str(old["horizon_end"])):
            out.append("keep trading for longer")
    except (KeyError, ValueError, TypeError):
        pass
    return out


def _metered() -> bool:
    try:
        import edition
        return edition.metered()
    except Exception:
        return True


def estimate_credits(plan) -> dict:
    """What a day of this will cost, before the user says yes. Watching and glancing are
    next to nothing; a sitting is a model turn, and more when it runs an analysis agent."""
    style = (plan.get("soft") or {}).get("style") or "intraday"
    sittings = {"scalp": 5, "intraday": 3, "swing": 1, "position": 0.3}.get(style, 3)
    glances = {"scalp": 12, "intraday": 6, "swing": 2, "position": 0.5}.get(style, 6)
    hours = 22
    try:
        left = (datetime.fromisoformat(plan["horizon_end"])
                - (start_of(plan) or datetime.now(timezone.utc))).total_seconds() / 3600
        hours = max(1, min(hours, left))
    except Exception:
        pass
    turns = int(sittings * hours)
    import edition
    if not edition.metered():
        # Community runs on the owner's own AI key: there is no credit figure to quote.
        return {"per_day": None, "turns": turns,
                "note": "Runs on your own AI key. Watching the market makes no model calls; "
                        "the model is called when it sits down to decide."}
    return {"per_day": int(turns * TURN_CREDITS + glances * hours * GLANCE_CREDITS), "turns": turns,
            "note": "Watching the market is free. Credits are spent when it sits down to decide."}


def parse_start(v) -> datetime | None:
    """When a goal should start, if not now: an ISO time with its offset, or "in 3 hours".
    None means start on approval. A time within two minutes of now is now. Raises
    ValueError for something that is not a time, so it is asked again, not guessed."""
    s = str(v or "").strip().lower()
    if s in ("", "now", "immediately", "straight away", "right away", "none", "null"):
        return None
    now = datetime.now(timezone.utc)
    m = re.fullmatch(r"in\s+(\d+(?:\.\d+)?)\s*(min|minute|minutes|mins|hour|hours|hr|hrs|h|day|days|d)", s)
    if m:
        n, unit = float(m.group(1)), m.group(2)
        d = now + timedelta(seconds=n * (60 if unit.startswith("m") else 3600 if unit[0] == "h" else 86400))
    else:
        d = datetime.fromisoformat(s.upper().replace("Z", "+00:00"))
        d = (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    return d if d > now + timedelta(minutes=2) else None


def start_of(plan) -> datetime | None:
    """A plan's scheduled start, if it has one still to come."""
    try:
        d = datetime.fromisoformat(str((plan or {}).get("starts_at")))
        return d if d > datetime.now(timezone.utc) else None
    except (TypeError, ValueError):
        return None


def _horizon(v, base=None) -> datetime:
    """When the goal ends. Counted from `base`, its start, which is now unless it is
    scheduled: "today" on a goal starting tomorrow means tomorrow's session."""
    now = base or datetime.now(timezone.utc)
    s = str(v or "").strip().lower()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(min|minute|hour|hr|h\b|day|d\b|week|wk|month)", s)
    if m:
        n, unit = float(m.group(1)), m.group(2)
        secs = (60 if unit.startswith("min") else 3600 if unit[0] == "h"
                else 86400 if unit[0] == "d" else 604800 if unit[0] == "w" else 2592000)
        return now + timedelta(seconds=n * secs)
    if not s or "today" in s or s in ("day", "the day"):
        import market_hours
        close_h = market_hours.rollover_hour_utc(now)
        end = now.replace(hour=close_h, minute=0, second=0, microsecond=0)
        return end if end > now + timedelta(hours=1) else end + timedelta(days=1)
    if "tomorrow" in s:
        return now.replace(hour=21, minute=0, second=0, microsecond=0) + timedelta(days=1)
    if "week" in s:
        return now + timedelta(days=7)
    if "month" in s:
        return now + timedelta(days=30)
    if "stop" in s or "until" in s or "ongoing" in s:
        return now + timedelta(days=30)   # an open-ended goal still gets an end
    try:
        d = datetime.fromisoformat(s.replace("z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return now + timedelta(days=1)


def _num(v):
    try:
        if v in (None, "", False):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None
