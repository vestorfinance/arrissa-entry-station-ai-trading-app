"""
Hexapus trading agent: turns natural-language instructions into trading API
actions, across one or many accounts, streaming its thinking + actions.

Providers: Anthropic (Claude), OpenAI, DeepSeek (OpenAI-compatible).
Tools are token-efficient (search symbols, fetch one symbol's info, never dump
the whole instrument list). Multi-account: tools take an `account` argument and
the model issues parallel tool calls the runner executes concurrently.
"""
import json
import re
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).parent.parent))

import trading_api
import db
import registry
import ai_keys

MEMORY_CAP = 6000   # keep MEMORY.md tight: trim oldest lines past this

# There is no model catalogue here. There was one: a hand-kept list per
# provider: and its own comment recorded the day two DeepSeek names were
# deprecated, which is the argument against it: a list compiled here is wrong by
# the next release and nobody notices until a call fails. Models come from the
# provider, live, via ai_keys.list_models(). The only names this app defines are
# the branded tiers in billing.MODELS.

# ── tools (Anthropic input_schema shape; converted for OpenAI) ───────────────────
ACC = {"type": "integer", "description": "Account number to act on."}
SYM = {"type": "string", "description": "Instrument symbol, e.g. XAUUSD."}

TOOLS = [
    {"name": "list_accounts", "description": "List the trading accounts available to the user (number, type, real/demo).",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "search_symbols", "description": "Search tradable symbols by substring. Returns matching symbol names only (token-efficient). Use before acting on a symbol you're unsure of.",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}, "account": ACC}, "required": ["query", "account"]}},
    {"name": "list_symbols", "description": "List the account's actual TRADABLE symbols in a named group. ALWAYS call this to enumerate a set BEFORE scanning/analysing several, e.g. 'any major pair ready?', 'scan the indices', 'check the metals'. Never list group members from memory or chat history. group: majors | crosses (a.k.a. minors) | metals | energy | crypto | indices.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "group": {"type": "string", "description": "majors | crosses | metals | energy | crypto | indices"}}, "required": ["account", "group"]}},
    {"name": "symbol_info", "description": "Full details for ONE symbol: spec, live bid/ask, and open positions on it.",
     "input_schema": {"type": "object", "properties": {"symbol": SYM, "account": ACC}, "required": ["symbol", "account"]}},
    {"name": "price", "description": "Live bid/ask price for a symbol.",
     "input_schema": {"type": "object", "properties": {"symbol": SYM, "account": ACC}, "required": ["symbol", "account"]}},
    {"name": "positions", "description": "Open positions on an account. Each profit is in the account's deposit currency (see the returned `account_currency`), report it in that currency, not USD.",
     "input_schema": {"type": "object", "properties": {"account": ACC}, "required": ["account"]}},
    {"name": "orders", "description": "Pending orders on an account.",
     "input_schema": {"type": "object", "properties": {"account": ACC}, "required": ["account"]}},
    {"name": "account_stats", "description": "Balance, equity, free margin and floating profit for an account, all in the account's deposit currency (see the returned `account_currency`), which may not be USD.",
     "input_schema": {"type": "object", "properties": {"account": ACC}, "required": ["account"]}},
    {"name": "history", "description": "Realised P/L SUMMARY ONLY (totals: net/gross profit, wins, losses, win rate) for a period, NOT per-trade detail. range: today|yesterday|this_week|last_week|last_2_weeks|last_month|last_3_months|last_6_months. For which trades hit TP/SL or per-trade breakdown, use closed_trades instead.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "range": {"type": "string"}}, "required": ["account", "range"]}},
    {"name": "closed_trades", "description": "DETAILED closed trades for a period, each with symbol, side, volume, entry & exit price, profit, and the CLOSE REASON (take_profit / stop_loss / manual / stop_out …). SURGICAL: always filter (range, symbol, only=profit|loss, reason) and keep a small limit so it never dumps thousands of rows; the result's `matched`/`truncated` tell you if more exist. Use THIS (not history, which is only totals) when the user asks which trades hit TP vs SL vs manual, or wants a per-trade breakdown.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "range": {"type": "string", "description": "today|yesterday|this_week|last_week|last_month|last_3_months"}, "symbol": SYM, "only": {"type": "string", "enum": ["profit", "loss"]}, "reason": {"type": "string", "description": "take_profit | stop_loss | manual | stop_out | expert | rollover"}, "limit": {"type": "integer", "description": "max rows, most-recent first (default 50, cap 200)"}}, "required": ["account", "range"]}},
    {"name": "place_order", "description": "Open a MARKET order: it fills now at the current price. A limit or stop order, or any trade with an entry price to wait for, is pending_order, never this. Stop and target: sl and tp are PRICE LEVELS. From auto_sltp or risk_plan pass sl.price and tp.price, never distance_price; for a distance pass sl_points/tp_points (their distance_points). A level the broker would refuse is corrected rather than failing the order: if the result has `levels_adjusted`, `levels_set_after` or `levels_not_set`, tell the user what changed. Free margin is checked first and the order is refused if there isn't enough, set emergency=true ONLY when the user flags the trade as urgent/emergency to skip that check. Volume is auto-adjusted to the symbol's MINIMUM allowed size (some indices like US500 have a minimum of 0.03 lots), if the result contains `volume_adjusted`, tell the user the trade was placed at that instrument's MINIMUM size (state the minimum, e.g. 'US500's minimum is 0.03 lots'). Do NOT mention 'volume step', the relevant limit is the minimum volume.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "symbol": SYM, "side": {"type": "string", "enum": ["buy", "sell"]}, "volume": {"type": "number"}, "sl_points": {"type": "integer"}, "tp_points": {"type": "integer"}, "sl": {"type": "number"}, "tp": {"type": "number"}, "emergency": {"type": "boolean", "description": "Skip the margin pre-check and open immediately."}}, "required": ["account", "symbol", "side", "volume"]}},
    {"name": "pending_order", "description": "Place a pending order: it rests at the broker and fills only when price reaches `price`. Use it whenever the user says limit, stop (as an order type) or gives an entry to wait for, even with words like 'now' or 'execute': 'now' means place the order now, not fill at market. side: buy_limit|sell_limit|buy_stop|sell_stop. price required. Stop and target: sl and tp are PRICE LEVELS. From auto_sltp or risk_plan pass sl.price and tp.price, never distance_price; for a distance pass sl_points/tp_points (their distance_points). A level the broker would refuse is corrected rather than failing the order: if the result has `levels_adjusted`, `levels_set_after` or `levels_not_set`, tell the user what changed.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "symbol": SYM, "side": {"type": "string", "enum": ["buy_limit", "sell_limit", "buy_stop", "sell_stop"]}, "price": {"type": "number", "description": "the entry price the order waits for"}, "volume": {"type": "number"}, "sl": {"type": "number", "description": "stop-loss PRICE level"}, "tp": {"type": "number", "description": "take-profit PRICE level"}, "sl_points": {"type": "integer"}, "tp_points": {"type": "integer"}}, "required": ["account", "symbol", "side", "price", "volume"]}},
    {"name": "close", "description": "Close positions: one (position_id), all on a symbol, or ALL if neither. only=profit|loss to close just winners/losers.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "symbol": SYM, "position_id": {"type": "string"}, "only": {"type": "string", "enum": ["profit", "loss"]}}, "required": ["account"]}},
    {"name": "break_even", "description": "Move SL to entry (skips losing trades). Targets one/symbol/all.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "symbol": SYM, "position_id": {"type": "string"}, "offset_points": {"type": "integer"}}, "required": ["account"]}},
    {"name": "lock_profit", "description": "Trail SL to lock a % of current profit. Targets one/symbol/all.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "percent": {"type": "number"}, "symbol": SYM, "position_id": {"type": "string"}}, "required": ["account", "percent"]}},
    {"name": "delete_sltp", "description": "Remove SL and/or TP (which=both|sl|tp) without closing. Targets one/symbol/all.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "symbol": SYM, "position_id": {"type": "string"}, "which": {"type": "string"}}, "required": ["account"]}},
    {"name": "modify_position", "description": "Set SL/TP on a position by id.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "position_id": {"type": "string"}, "sl": {"type": "number"}, "tp": {"type": "number"}}, "required": ["account", "position_id"]}},
    {"name": "cancel_orders", "description": "Cancel pending orders: one (ticket), all on a symbol, or ALL.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "symbol": SYM, "ticket": {"type": "string"}}, "required": ["account"]}},
    {"name": "calc_sltp", "description": "Versatile SL/TP calculator: convert between MONEY, POINTS and a PRICE level for a trade, in ANY direction. All money is in the ACCOUNT'S OWN currency (USD, ZAR, EUR…), cross-rated automatically, the result's `account_currency` tells you which; report figures in that currency, not always dollars. Use it for anything like 'where do I put TP/SL to make/lose X', 'what's my P/L if price hits Y', 'how many points is X worth', 'what's the value per point'. NEVER estimate these by hand. Give symbol, volume, side, and the input(s): to CONVERT, pass exactly one of money (target, with mode tp|sl), points (distance, with mode), or level (a price → returns the resulting P/L and detects tp vs sl). To VALIDATE an already-formed trade that has a stop and/or a target, pass sl and/or tp as PRICE levels (or sl_points/tp_points as distances) and it returns the P/L for each leg, you may pass both in one call. entry defaults to the live quote.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "symbol": SYM, "side": {"type": "string", "enum": ["buy", "sell"]}, "volume": {"type": "number"}, "entry": {"type": "number", "description": "Entry/open price. Omit to use the live quote."}, "money": {"type": "number", "description": "Target amount in the ACCOUNT currency (use with mode)."}, "points": {"type": "number", "description": "Distance in points (use with mode)."}, "level": {"type": "number", "description": "A single price level → returns the resulting P/L in the account currency (auto-detects tp vs sl)."}, "sl": {"type": "number", "description": "Stop-loss PRICE of a formed trade → returns its P/L. Can combine with tp."}, "tp": {"type": "number", "description": "Take-profit PRICE of a formed trade → returns its P/L. Can combine with sl."}, "sl_points": {"type": "number", "description": "Stop distance in points (instead of sl price)."}, "tp_points": {"type": "number", "description": "Target distance in points (instead of tp price)."}, "mode": {"type": "string", "enum": ["tp", "sl"], "description": "tp=take profit / sl=stop loss (for money or points input)."}}, "required": ["account", "symbol", "side", "volume"]}},
    {"name": "risk_plan", "description": "RISK-MANAGEMENT engine: the ONE call for position sizing and stop/target placement. Use it whenever risk is stated as a PERCENT or a fixed money amount ('risk 2% of the account', 'risk $50 on this trade'), or when you must size a trade / place a stop / check what a trade risks. It is symbol-aware (contract size, point size, volume step/min) and returns everything in the ACCOUNT'S OWN currency, never size or place a stop by hand. risk_money = stop_distance × $/price × volume; give ANY TWO of {risk, stop, volume} and it solves the third: SIZE (risk + stop → the exact VOLUME), STOP (risk + volume → WHERE the stop sits), VALIDATE (stop + volume → what the trade actually risks). Risk = risk_pct (percent of basis equity|balance) OR risk_money. Stop = sl (a PRICE) OR sl_points (a distance). Optional target: rr (reward:risk ratio → TP at rr× the stop) OR tp/tp_points. entry defaults to the live quote. Returns the sized volume (snapped to the symbol's step/min), sl & tp prices with distances and money, realised risk/reward and rr, per-point value, and the margin needed, then place/modify with those exact levels.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "symbol": SYM, "side": {"type": "string", "enum": ["buy", "sell"]}, "entry": {"type": "number", "description": "Entry price. Omit to use the live quote."}, "risk_pct": {"type": "number", "description": "Risk as a percent of the account (e.g. 2 = 2%)."}, "risk_money": {"type": "number", "description": "Risk as an absolute amount in the account currency."}, "sl": {"type": "number", "description": "Stop-loss PRICE."}, "sl_points": {"type": "number", "description": "Stop distance in points (instead of an sl price)."}, "tp": {"type": "number", "description": "Take-profit PRICE (optional)."}, "tp_points": {"type": "number", "description": "Target distance in points (optional)."}, "rr": {"type": "number", "description": "Reward:risk ratio → TP placed at rr× the stop distance."}, "volume": {"type": "number", "description": "Fixed lot size. Omit to have it SIZED from risk + stop."}, "basis": {"type": "string", "enum": ["equity", "balance"], "description": "What risk_pct is a percent of (default equity)."}}, "required": ["account", "symbol", "side"]}},
    {"name": "auto_sltp", "description": "SMART, hands-off SL/TP + lot sizing, give it just a symbol, side and (optionally) a trade STYLE and it reads live market data and decides everything: it places the STOP at real market structure (recent swing high/low) with an ATR volatility floor and the broker's stop-level as guards, sets the TARGET from a style-based reward:risk (scalp 1.5R, intraday 2R, swing 2.5R, position 3R, override with rr), and SIZES the lot so hitting that stop loses exactly the risk budget. Use this whenever the user wants a trade set up 'properly' / 'with risk management' / 'find my SL and TP' / 'size it for me' / 'risk 2% on gold' without giving you the levels. style = scalp | intraday | swing | position (pick from their words: 'scalp'→scalp, 'day trade'→intraday, 'swing'→swing, 'long term'→position; default intraday). Risk budget: risk_pct (% of the account) or risk_money; if you give NEITHER it falls back to the user's saved default-risk setting. Returns volume, sl & tp prices, realised risk/reward, the ATR and structure it used, and margin, all in the account currency. Place the trade with the returned volume, sl.price and tp.price verbatim.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "symbol": SYM, "side": {"type": "string", "enum": ["buy", "sell"]}, "style": {"type": "string", "enum": ["scalp", "intraday", "swing", "position"], "description": "Trade horizon → sets the timeframe, stop tightness and default reward:risk."}, "entry": {"type": "number", "description": "Entry price. Omit to use the live quote."}, "risk_pct": {"type": "number", "description": "Risk as a % of the account."}, "risk_money": {"type": "number", "description": "Risk as an absolute amount (account currency)."}, "rr": {"type": "number", "description": "Override the style's default reward:risk ratio for the TP."}, "basis": {"type": "string", "enum": ["equity", "balance"], "description": "What risk_pct is a % of (default equity)."}, "sl_mode": {"type": "string", "enum": ["structure", "atr", "swing"], "description": "How to place the stop: structure (swing+ATR floor, default) | atr (pure volatility) | swing (structure only)."}}, "required": ["account", "symbol", "side"]}},
    {"name": "risk_status", "description": "The user's live RISK DASHBOARD for an account, built from THEIR configured risk parameters. Returns: realised drawdown today / this week / this month vs their max-drawdown limits (open floating folded in), whether their trading-hours windows allow a trade RIGHT NOW, and their per-trade risk% and reward:risk. Call this BEFORE opening any new trade to respect the user's own rules, `can_trade_now` is the gate: if it's false, do NOT open new trades and tell the user why (a drawdown limit is hit, or it's outside their trading hours). All money in the account currency.",
     "input_schema": {"type": "object", "properties": {"account": ACC}, "required": ["account"]}},
    {"name": "calc_basket", "description": "Set SL/TP levels across MANY trades at once (defaults to the account's LIVE open trades; filter by symbol). Two modes: (1) single `target` + `mode`, spread ONE total so all trades hitting sums to it. (2) BRACKET: pass `sl_money` and/or `tp_money` as SIGNED account-currency totals, POSITIVE = a locked PROFIT at that level, NEGATIVE = a loss. A stop-loss CAN sit in profit: sl_money=100 places a protective STOP that still nets +100 if hit (locks gains), tp_money=500 targets +500, set both in one call. Each leg reports sl_valid/tp_valid (is it a legal level vs the live price). split=weighted → same distance each; equal → same money each. apply=true writes the levels onto the live positions.",
     "input_schema": {"type": "object", "properties": {"account": ACC, "target": {"type": "number", "description": "Single-mode: total amount across all trades (profit for tp, loss for sl)."}, "sl_money": {"type": "number", "description": "Bracket: SIGNED total P/L at the STOP (+ = locked profit, − = loss)."}, "tp_money": {"type": "number", "description": "Bracket: SIGNED total P/L at the TARGET (usually + profit)."}, "mode": {"type": "string", "enum": ["tp", "sl"], "description": "Single-target mode only."}, "split": {"type": "string", "enum": ["equal", "weighted"]}, "symbol": SYM, "apply": {"type": "boolean", "description": "Write each computed level onto the matching live position."}, "positions": {"type": "array", "description": "Optional explicit trades instead of live ones, each {symbol, entry, volume, side}.", "items": {"type": "object"}}}, "required": ["account"]}},
    # ── analysis-agent authoring (build & refine the user's flow agents) ──
    {"name": "list_analysis_agents", "description": "List the user's analysis agents (id, name, description, status, node count). Use first when the user wants to inspect, improve or edit an analysis agent.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "get_analysis_agent", "description": "Inspect ONE analysis agent's flow, every node's id, kind and its instruction text, plus how they connect. Call this before editing so you know the node ids and current wording.",
     "input_schema": {"type": "object", "properties": {"agent": {"type": "string", "description": "Agent id or name."}}, "required": ["agent"]}},
    {"name": "edit_analysis_node", "description": "Edit ONE node of an analysis agent, most often its instruction `text` (what that node tells its data source to do). Give the agent (id or name) and node_id (from get_analysis_agent), plus any of: text, name, description, model (\"provider:model\"), requirement (Trigger node only), api_params (a query string like \"symbol=XAUUSD&timeframe=M15\"when set the node fetches directly and consults NO model, which is cheaper and exact), vars (Trigger only: [{key, required}] the agent requires; a required one missing refuses the run). Keep `text` BRIEF: one or two sentences of concrete direction, concise but complete; tighten wording, never pad or restate context.",
     "input_schema": {"type": "object", "properties": {"agent": {"type": "string"}, "node_id": {"type": "string"}, "text": {"type": "string"}, "name": {"type": "string"}, "description": {"type": "string"}, "model": {"type": "string"}, "requirement": {"type": "string"}}, "required": ["agent", "node_id"]}},
    {"name": "update_analysis_agent", "description": "Update an analysis agent's metadata and/or REPLACE its whole flow, for broad changes ('rebuild it to also read news then decide', rename, activate). Provide any of name, description, status (draft|active|paused), flow. `flow` is a SIMPLIFIED graph: {nodes:[{id, kind, text?, name?, description?, model?, requirement?, x?, y?}], edges:[{source, target, branch?}]} (branch = 'true'|'false' for an If node). A node may carry api_params (a query string, the node then fetches directly and uses no model) and api_rules ([{when, params}], first match wins, empty `when` = default), and the Trigger may carry vars ([{key, required}]) whose values every node can use as {{key}}. Node kinds: trigger-agent-call, trigger-interval, market-data, time-session, risk-management (smart SL/TP + position sizing), if, respond, versatile, call-agent (plus any node an installed module adds, ask for the palette rather than assuming). Always start a flow with one trigger-agent-call and end with a respond. Keep each node's `text` BRIEF: one or two sentences, concise but complete, no filler. Inspect with get_analysis_agent first.",
     "input_schema": {"type": "object", "properties": {"agent": {"type": "string"}, "name": {"type": "string"}, "description": {"type": "string"}, "status": {"type": "string", "enum": ["draft", "active", "paused"]}, "flow": {"type": "object"}}, "required": ["agent"]}},
    {"name": "create_analysis_agent", "description": "Create a NEW analysis agent from a simplified flow (same shape as update_analysis_agent's `flow`). Give name, optional description/status, and the flow. Start with a trigger-agent-call and end with a respond node. Keep each node's `text` BRIEF: one or two sentences, concise but complete.",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}, "description": {"type": "string"}, "status": {"type": "string", "enum": ["draft", "active", "paused"]}, "flow": {"type": "object"}}, "required": ["name"]}},
    {"name": "schedule_action", "description": "Schedule ANY trading action to run LATER on the server (e.g. 'close gold in 30 seconds', 'buy 0.1 gold at 15:30', 'break even all in 5 minutes', 'close position 123 in 1 minute'). Give the target action, its params (same args you'd pass that action, minus account), and `when` in plain words exactly as the user said it: 'in 1 minute', '30s', '2h30m', 'at 15:30', 'tomorrow 08:00 UTC'. You do not need to know the current time.",
     "input_schema": {"type": "object", "properties": {
        "account": ACC,
        "action": {"type": "string", "description": "Action to run later: close | place_order | pending_order | break_even | lock_profit | delete_sltp | modify_position | cancel_orders."},
        "params": {"type": "object", "description": "Arguments for that action, e.g. close→{\"symbol\":\"gold\",\"only\":\"profit\"}; place_order→{\"symbol\":\"gold\",\"side\":\"sell\",\"volume\":0.1}."},
        "when": {"type": "string", "description": "When to run it, in plain words: 'in 1 minute', '30s', '90 seconds', '2h30m', 'half an hour', 'at 15:30', '3pm', 'tomorrow 08:00 UTC', or an ISO time. Use this."},
        "seconds": {"type": "number"}, "minutes": {"type": "number"}, "hours": {"type": "number"},
        "run_at": {"type": "string", "description": "Same as `when` (plain words or ISO); kept for older callers."}},
      "required": ["account", "action", "params"]}},
    {"name": "watch_and_act", "description": "WATCH anything for the user on the server and act on it, e.g. 'close this trade at +$10', 'close all trades when profit reaches $10', 'break even my gold trades at +$20', 'close everything if the loss reaches $50', 'close all if gold falls to 3700', 'tell me when a 15-minute candle closes above 3720', 'close gold if the trend turns', 'move my stop to entry after the London open'. This is the ONLY way you can monitor anything: your turn ends when you reply. NEVER say you will monitor, watch, or act when something happens unless this tool returned ok (for a set TIME use schedule_action). You stay in charge of it: you are woken with the user's own words (instruction) whenever it fires, the trade it is about closes for any reason, it expires, or its regular look is due, and then YOU decide whether it is done (end_watch), changes (update_watch), or goes on, act with your tools, and tell the user. So put the user's request in instruction exactly as they meant it. condition: price = the symbol's bid; total_profit = all open trades' floating profit added up (one symbol if given); trade_profit = a trade's own profit: with params.position_id it is about THAT trade only (use this for 'close this trade at $X'), without it every trade that gets there, including trades opened later; ai = nothing measured by the app: you look every check_every_minutes and judge it yourself with your tools (candles, indicators, news, a time of day, a pattern, anything the user describes). above true = reaches value or more, false = falls to value or less (a $50 loss is total_profit, value -50, above false). value is money in the account currency, or a price. A number the app can measure is acted on within seconds by action + params (as for schedule_action; close with no params closes all); action decide runs nothing and wakes you to choose. check_every_minutes can be added to any condition for a regular look as well; pick the slowest that serves the request (5 minutes or more unless it is urgent), every look costs credits. expires in plain words, default 7 days. Tell the user what is being watched, that it runs even with the chat closed, and that it can be cancelled on the Scheduled Actions page or by asking you.", "input_schema": {"type": "object", "properties": {
        "account": ACC,
        "condition": {"type": "string", "enum": ["total_profit", "trade_profit", "price", "ai"]},
        "value": {"type": "number", "description": "Money (account currency) for a profit condition, or a price."},
        "above": {"type": "boolean", "description": "true: reaches value or more. false: falls to value or less."},
        "symbol": {"type": "string", "description": "Instrument: required for price, optional filter for profit."},
        "action": {"type": "string", "description": "What to run the moment the number is reached: close | break_even | lock_profit | delete_sltp | modify_position | cancel_orders | place_order | pending_order, or decide to run nothing and be woken to choose."},
        "params": {"type": "object", "description": "Arguments for that action, e.g. close→{} (all), {\"symbol\":\"gold\"} or {\"position_id\":\"123\"}; lock_profit→{\"percent\":50}. A position_id here makes the whole watch about that trade."},
        "instruction": {"type": "string", "description": "The user's request in their own words, as they meant it: what you will be woken with, e.g. 'close this GBPUSD trade when it makes $10, then I am done'."},
        "check_every_minutes": {"type": "integer", "description": "Look every N minutes and judge it yourself: required for condition ai, optional for the others."},
        "expires": {"type": "string", "description": "When to stop watching, in plain words: 'in 8 hours', 'tomorrow 22:00 UTC'. Default 7 days."}},
      "required": ["account", "condition", "instruction"]}},
    {"name": "end_watch", "description": "Stop a watch set with watch_and_act: what the user asked for is done or no longer applies, or they asked to cancel it. Say why in reason.",
     "input_schema": {"type": "object", "properties": {
        "id": {"type": "string", "description": "The watch id from watch_and_act or from the note that woke you."},
        "reason": {"type": "string"}}, "required": ["id"]}},
    {"name": "update_watch", "description": "Change a watch set with watch_and_act, or re-arm one that already fired. Only what you give changes: condition, value, above, symbol, action, params, instruction, check_every_minutes, expires.",
     "input_schema": {"type": "object", "properties": {
        "id": {"type": "string"},
        "condition": {"type": "string", "enum": ["total_profit", "trade_profit", "price", "ai"]},
        "value": {"type": "number"}, "above": {"type": "boolean"}, "symbol": {"type": "string"},
        "action": {"type": "string"}, "params": {"type": "object"}, "instruction": {"type": "string"},
        "check_every_minutes": {"type": "integer"}, "expires": {"type": "string"}},
      "required": ["id"]}},
    {"name": "analyse_chart", "description": "LOOK at the chart the user currently has on "
     "screen in this app, INCLUDING any trendlines, zones or levels they drew on it "
     "themselves, and analyse it with a model that can see images. Use this whenever they "
     "ask you to look at, read, check or analyse 'this chart', 'the chart', 'my drawings', "
     "'my lines' or 'what I marked', anything that refers to what is in front of them. It "
     "reads a screenshot taken from their own screen, so it sees exactly what they see, "
     "which market_data and candles cannot: those return numbers and know nothing about "
     "what somebody drew. If no chart has been on screen it says so; show_chart first, then "
     "call this.",
     "input_schema": {"type": "object", "properties": {
         "question": {"type": "string", "description": "What they want to know about the "
                      "chart, in their own words. Pass it through rather than summarising."}}}},
    {"name": "show_chart", "description": "THE DEFAULT WAY TO SHOW A CHART IN THIS APP. Render a LIVE, INTERACTIVE candlestick chart inside the web app, it updates from the tick stream and marks the account's own open trades with entry, stop loss and take profit lines. It produces NO IMAGE FILE: it exists only inside this app's chat window, so it cannot be sent to a messaging app, attached, saved or shared, and there is no url for it. Use it when the user is in the app and wants something live to look at. If an image is what is wanted, to send, to keep, or because they are not in the app, draw one instead. After calling it, comment briefly on what the chart shows; do not re-list the candles as text.",
     "input_schema": {"type": "object", "properties": {
        "symbol": {"type": "string", "description": "e.g. 'gold', 'EURUSD', 'nasdaq'."},
        "timeframe": {"type": "string", "description": "M1|M3|M5|M10|M15|M30|H1|H2|H4|D1|W1|MN1 (default M15)."},
        "count": {"type": "integer", "description": "How many candles to draw (default 150)."},
        "account": {"type": "integer", "description": "Account whose trades to mark on the chart."}},
      "required": ["symbol"]}},
    {"name": "candles", "description": "OHLC price history for an instrument, live from Exness. Give the symbol, a timeframe (M1 M3 M5 M10 M15 M30 H1 H2 H4 D1 W1 MN1) and how many candles back. Use it to read structure, levels and momentum before deciding anything. MULTI: pass a COMMA-SEPARATED symbol and/or timeframe to get several series at once (e.g. symbol='XAUUSD,GBPUSD,gold', timeframe='H4,H1,M15'), the reply is {multi:true, series:[…one per symbol×timeframe…]}. Prefer this over many single calls when you need multiple pairs or a multi-timeframe read.",
     "input_schema": {"type": "object", "properties": {
        "symbol": {"type": "string", "description": "e.g. 'gold', 'EURUSD', 'nasdaq', or a comma list 'XAUUSD,GBPUSD,gold' for several at once."},
        "timeframe": {"type": "string", "description": "M1|M3|M5|M10|M15|M30|H1|H2|H4|D1|W1|MN1 (default M15), or a comma list 'H4,H1,M15' for a multi-timeframe read."},
        "count": {"type": "integer", "description": "How many candles back (default 100, max 5000). Applies to every series."},
        "price": {"type": "string", "description": "bid (default) or ask series."},
        "end": {"type": "string", "description": "Optional ISO moment to walk back from, instead of now."}},
      "required": ["symbol"]}},
    {"name": "remember", "description": "Save a durable, noteworthy fact ABOUT THE USER to long-term memory (their preferences, risk appetite, account nicknames, typical instruments, lasting ambitions). Use sparingly: only genuinely useful, lasting facts, not chat trivia or one-off data. Never an Autopilot goal's settings or one trade's numbers: those belong to the goal. Do not save things already in your memory.",
     "input_schema": {"type": "object", "properties": {"note": {"type": "string", "description": "One concise fact about the user."}}, "required": ["note"]}},
]

# Autopilot, as the chat sees it: read a goal, act on one, set one up. See autopilot_chat.
import autopilot_chat  # noqa: E402
TOOLS += autopilot_chat.TOOLS

# The names core owns. A module may not take one of these, and knowing which
# they are is what lets a module tool be dispatched EARLY in execute_tool
# without letting it shadow anything core provides.
CORE_TOOL_NAMES = {t["name"] for t in TOOLS}

# actions that may be scheduled to run later (subset of tool names)
SCHEDULABLE_ACTIONS = {"place_order", "pending_order", "close", "break_even", "lock_profit",
                       "delete_sltp", "modify_position", "cancel_orders", "positions",
                       "orders", "account_stats", "price", "symbol_info", "history"}


# ── per-user long-term memory (MEMORY.md) ────────────────────────────────────────
def read_memory(user_id):
    if not user_id:
        return ""
    with db.connect() as conn:
        row = conn.execute("SELECT content FROM user_memory WHERE user_id = %s", (user_id,)).fetchone()
    return (row["content"] if row else "") or ""


def append_memory(user_id, note):
    if not user_id or not note:
        return {"error": "nothing to remember"}
    note = note.strip().lstrip("-").strip()
    current = read_memory(user_id)
    if note.lower() in current.lower():
        return {"ok": True, "note": note, "skipped": "already known"}
    line = f"- {note}"
    updated = (current.rstrip() + "\n" + line).strip() if current.strip() else line
    if len(updated) > MEMORY_CAP:      # drop oldest bullet lines to stay small
        lines = updated.split("\n")
        while len("\n".join(lines)) > MEMORY_CAP and len(lines) > 1:
            lines.pop(0)
        updated = "\n".join(lines)
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO user_memory (user_id, content, updated_at) VALUES (%s, %s, now())
               ON CONFLICT (user_id) DO UPDATE SET content = EXCLUDED.content, updated_at = now()""",
            (user_id, updated),
        )
        conn.commit()
    return {"ok": True, "note": note}


# cheap models used for the automatic post-turn memory extraction
# No cheap-model table either. It named three models to save a fraction of a
# cent on a memory-extraction call, and every one of them was a name that would
# eventually stop existing. The extraction runs on whatever model the turn was
# already running on.


# No cap on the OpenAI-compatible call, for the same reason as the analysis
# engine: any ceiling we pick is one a reasoning model can exhaust mid-thought,
# returning an empty string. Anthropic requires one, so it gets a generous one.
_ANTHROPIC_MAX_TOKENS = 4000


def _quick_json_facts(provider, api_key, system, user, model=None):
    """One cheap non-streaming call → list[str]. Empty list on any problem."""
    # Whatever the turn itself ran on. One extra call on a slightly dearer
    # model is cheaper than a stale hardcoded name that fails outright.
    if not model:
        return []
    system += ' Respond with ONLY a JSON object: {"facts": ["...", ...]} (empty array if none).'
    try:
        if provider == "anthropic":
            import anthropic
            c = anthropic.Anthropic(api_key=api_key, timeout=ai_keys.LLM_TIMEOUT)
            msg = c.messages.create(model=model, max_tokens=_ANTHROPIC_MAX_TOKENS, system=system,
                                    messages=[{"role": "user", "content": user}])
            text = "".join(b.text for b in msg.content if b.type == "text")
        else:
            from openai import OpenAI
            c = OpenAI(api_key=api_key, base_url=ai_keys.base_url(provider),
                       timeout=ai_keys.LLM_TIMEOUT, max_retries=1)
            r = c.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={"type": "json_object"})
            text = r.choices[0].message.content
        data = json.loads(text)
        facts = data.get("facts") if isinstance(data, dict) else data
        return [str(f).strip() for f in facts if str(f).strip()] if isinstance(facts, list) else []
    except Exception:
        return []


# Tickers are written in capitals (EURUSD, BTCUSD); a six-letter word in lower case ("trades") is not one.
_TICKER = re.compile(r"\b([A-Z]{6}|XAU|XAG|BTC|ETH|US30|US500|USTEC|NAS100|DE30|DE40|UK100|JP225)\b")
_NAMED = re.compile(r"\b(gold|silver|oil|bitcoin|ethereum|nasdaq|dax|euro|pound|yen|cable)\b", re.I)


class _Either:
    @staticmethod
    def search(text):
        return _TICKER.search(text) or _NAMED.search(text)


_INSTRUMENT_WORD = _Either()
_SITUATIONAL = re.compile(
    r"\b(bias|bullish|bearish|neutral|support|resistance|breakout|breakdown|setup|entry|entries|short|long|"
    r"monitor|monitors|monitoring|watch|watches|watching|waiting|target|stop|level|levels|today|tonight|"
    r"this week|right now|currently|at the moment|position|positions|holding|holds|longs|shorts|open)\b", re.I)


def _situational(fact) -> bool:
    """A view of a market at a moment, not a fact about the person: a bias, a level, a setup, what is
    being watched or held now. Those change by the hour and, remembered, would steer every later chat.
    A preference that names an instrument ("trades gold mostly") has none of these words."""
    f = str(fact or "")
    bare = _TICKER.sub(" ", f)                        # US30's 30 is a name, not a price
    if re.search(r"\d{2,}", bare) and _INSTRUMENT_WORD.search(f) and not re.search(r"\blots?\b|%", bare, re.I):
        return True                                   # a price level on an instrument
    if re.search(r"\b(buys|sells|bought|sold)\b", f, re.I) and _INSTRUMENT_WORD.search(f):
        return True                                   # one trade, not a habit
    return bool(_INSTRUMENT_WORD.search(f) and _SITUATIONAL.search(f))


def extract_memory(provider, api_key, user_msg, assistant_reply, current_memory, user_id,
                   model=None):
    """After a turn, pull any NEW durable facts about the user and save them.
    Returns the list actually stored (deduped).

    It used to read the assistant's reply as a source, so the assistant's own analysis came back
    as facts about the user: "holds a bearish bias on BTCUSD", "monitors ETHUSD support". Facts
    now come from what the user said; the reply is there only to make sense of it."""
    if not user_id or not (user_msg or assistant_reply):
        return []
    system = (
        "You keep long-term memory about the USER of a trading app: facts that will still be true and "
        "useful in a month. Take facts ONLY from what the USER said about themselves. The assistant's "
        "reply is given only so you can understand the user's message: never take a fact from it, and "
        "never save the assistant's analysis, opinions or plans as if they were the user's.\n"
        "Save: lasting preferences (instruments or sessions they like or avoid, how they like answers), "
        "their risk appetite, trading style, rules they set for themselves, account nicknames, long-term "
        "ambitions.\n"
        "Never save anything situational: a market view or bias (bullish, bearish, neutral), price levels, "
        "support or resistance, a setup or entry being watched, what is held or open now, what they are "
        "waiting for, anything about today or this week, one-off requests, live prices or balances, app "
        "mechanics, or the settings of an Autopilot goal or of one trade (target, loss limit, lots, "
        "positions, risk per trade).\n"
        "Examples of what NOT to save: 'Holds a bearish bias on BTCUSD', 'Monitors ETHUSD support for "
        "short entries', 'Waiting for gold to break 4070', 'Has two BTCUSD longs open'. Examples worth "
        "saving if the USER said them: 'Trades mainly gold and US indices', 'Never holds trades over the "
        "weekend', 'Prefers short answers'.\n"
        "Most exchanges contain nothing worth keeping: then return an empty list. Keep each fact short "
        "(about 10 words) and skip anything already known.\n\n"
        f"Already known about this user:\n{current_memory.strip() or '(nothing yet)'}"
    )
    user = (f"User said: {user_msg}\n\n"
            f"Assistant replied (context only, never a source of facts): {(assistant_reply or '')[:600]}")
    saved = []
    for f in _quick_json_facts(provider, api_key, system, user, model):
        if _situational(f):
            continue
        r = append_memory(user_id, f)
        if r.get("ok") and not r.get("skipped"):
            saved.append(f)
    return saved


# ── tool execution ──────────────────────────────────────────────────────────────
def _accounts_context():
    """User's accounts (compact) for the ACTIVE broker, whichever it is. Archived
    accounts are included but flagged, so an explicitly-selected archived account
    is still addressable."""
    import trading_api, brokers
    uid = trading_api._active_user_ctx.get()
    broker = trading_api._active_broker_ctx.get() or brokers.default_broker() or ""
    p = brokers.get(broker)
    fn = getattr(p, "accounts_view", None) if p else None
    if not fn:
        return []
    try:
        res = fn(uid)
        if res.get("error"):
            return {"error": res["error"]}
        out = []
        for a in res.get("accounts", []):
            entry = {"account": a.get("account_number"), "type": a.get("account_type"),
                     "real": a.get("is_real"), "currency": a.get("currency")}
            if a.get("is_archived"):
                entry["archived"] = True
            out.append(entry)
        return out
    except Exception as e:
        return {"error": str(e)}


# ── the accounts a chat may act on ──────────────────────────────────────────────
# The chat's account chips are the user's instruction: act on these, and on all of
# them. That used to live only in the prompt, and a prompt is a hope: on 11 Dec 2026
# a gold order was scheduled on an MT5 demo while the chat had an Exness API demo
# picked. Both rules are enforced here, at the one place every tool call passes.

# Tools that change something at the broker (or arrange for it later).
WRITE_TOOLS = {"place_order", "pending_order", "close", "break_even", "lock_profit",
               "delete_sltp", "modify_position", "cancel_orders", "schedule_action",
               "watch_and_act"}
# Arguments that name something only one account has: a call carrying one is about
# that account alone, and is never repeated on the others.
_ONE_ACCOUNT_ARGS = ("position_id", "ticket")


def _complete_accounts(accounts, user_id):
    """Fill in what the model needs to know about each picked account (type,
    real or demo, currency) from the broker that owns it. The list was built from
    the ACTIVE broker only, so a chip on another broker (an Exness API account
    while an MT5 one was active) reached the model as a bare number."""
    import trading_api, brokers
    views, out = {}, []
    for a in accounts:
        if not isinstance(a, dict) or a.get("type") is not None or a.get("account") is None:
            out.append(a)
            continue
        num = str(a["account"])
        row = None
        try:
            bid = trading_api.resolve_broker(user_id, num)
            if bid not in views:
                p = brokers.get(bid) if bid else None
                fn = getattr(p, "accounts_view", None) if p else None
                views[bid] = (fn(user_id) or {}).get("accounts", []) if fn else []
            row = next((r for r in views[bid] if str(r.get("account_number")) == num), None)
        except Exception:
            row = None
        if row is None:
            out.append(a)
            continue
        entry = {"account": a["account"], "type": row.get("account_type"),
                 "real": row.get("is_real"), "currency": row.get("currency")}
        if row.get("is_archived"):
            entry["archived"] = True
        out.append(entry)
    return out


def _takes_account(name) -> bool:
    for t in TOOLS + registry.tool_schemas():
        if t.get("name") == name:
            return "account" in ((t.get("input_schema") or {}).get("properties") or {})
    return False


def _names_one_account(args) -> bool:
    inner = args.get("params") if isinstance(args.get("params"), dict) else {}
    return any(args.get(k) or inner.get(k) for k in _ONE_ACCOUNT_ARGS)


def _account_guard(name, args, chosen):
    """None when the call may go ahead (an omitted account filled in when there is
    only one to mean), else the refusal the model reads."""
    if not _takes_account(name):
        return None
    acct = args.get("account")
    listed = ", ".join(chosen)
    if acct is None or str(acct).strip() == "":
        if len(chosen) == 1:
            args["account"] = int(chosen[0]) if chosen[0].isdigit() else chosen[0]
            return None
        return {"error": f"Say which account: the accounts selected in this chat are {listed}. "
                         f"With several selected, make this call once for EACH of them."}
    if str(acct) not in chosen:
        return {"error": f"Account {acct} is not selected in this chat, so nothing was done on it. "
                         f"The selected accounts are {listed}: act on those (all of them, unless "
                         f"the user named one). The user picks accounts above the message box."}
    return None


def _note_action(ctx, name, args, out):
    """Remember which selected account a write reached, for the end-of-turn check."""
    if name not in WRITE_TOOLS or _names_one_account(args):
        return
    if isinstance(out, dict) and (out.get("error") or out.get("ok") is False):
        return
    acct = str(args.get("account"))
    what = args.get("action") if name in ("schedule_action", "watch_and_act") else None
    ctx.setdefault("_acted", {}).setdefault(acct, []).append(f"{name}({what})" if what else name)


def _coverage_nudge(ctx):
    """With several accounts selected, the action is meant for all of them. If the
    model acted on some and is about to stop, it is told which it missed, once.
    Its answer to that is final: the user may have named one account."""
    chosen = (ctx or {}).get("chat_accounts") or []
    acted = (ctx or {}).get("_acted") or {}
    if len(chosen) < 2 or not acted or ctx.get("_nudged") or not ctx.get("all_accounts_rule", True):
        return None
    missing = [a for a in chosen if a not in acted]
    if not missing:
        return None
    ctx["_nudged"] = True
    done = "; ".join(f"{', '.join(v)} on {k}" for k, v in acted.items())
    return (f"[Checked by the app, not written by the user] This turn you did {done}, and nothing on "
            f"{', '.join(missing)}. The user selected {', '.join(chosen)}, and with several accounts "
            f"selected every action they ask for is done on EACH selected account, sized for that "
            f"account's own balance and using its own symbol name. Do the same now on "
            f"{', '.join(missing)}, then say in one line what was done where. Only if the user's "
            f"message named which of the selected accounts to use, keep to that and say so instead.")


# common spoken names → symbol fragments to match (gold→XAU, nasdaq→US100…)
SYMBOL_ALIASES = {
    "GOLD": ["XAU"], "SILVER": ["XAG"], "PLATINUM": ["XPT"], "PALLADIUM": ["XPD"],
    "OIL": ["OIL", "WTI", "BRENT", "USOIL", "UKOIL"], "CRUDE": ["WTI", "USOIL"],
    "BRENT": ["BRENT", "UKOIL"], "WTI": ["WTI", "USOIL"], "GAS": ["NGAS", "NATGAS"],
    "BITCOIN": ["BTC"], "ETHEREUM": ["ETH"], "ETHER": ["ETH"], "RIPPLE": ["XRP"],
    "LITECOIN": ["LTC"], "DOGECOIN": ["DOGE"], "SOLANA": ["SOL"],
    "NASDAQ": ["USTEC", "NAS100", "US100", "NDX"], "NAS": ["USTEC", "NAS100", "US100"],
    "DOW": ["US30", "WS30", "DJ30"], "DOWJONES": ["US30", "WS30"],
    "SP500": ["US500", "SPX"], "SANDP": ["US500", "SPX"], "SPX": ["US500", "SPX"], "SP": ["US500"],
    "DAX": ["DE30", "DE40", "GER30", "GER40"], "FTSE": ["UK100"], "FTSE100": ["UK100"],
    "NIKKEI": ["JP225"], "CAC": ["FR40", "FRA40"],
    "EURO": ["EUR"], "POUND": ["GBP"], "STERLING": ["GBP"], "CABLE": ["GBPUSD"],
    "YEN": ["JPY"], "AUSSIE": ["AUDUSD"], "KIWI": ["NZDUSD"], "LOONIE": ["USDCAD"],
    "SWISSIE": ["USDCHF"],
}

# A user's group word → the instruments API's OWN `category` value. No symbol lists
# are hardcoded: list_symbols filters live instruments by category, so it stays
# token-light and always matches what the account actually trades.
SYMBOL_GROUP_CATEGORY = {
    "majors": "Majors", "major": "Majors", "fx": "Majors", "forex": "Majors",
    "crosses": "Minors", "cross": "Minors", "minors": "Minors", "minor": "Minors",
    "metals": "Metals", "metal": "Metals",
    "indices": "Indices", "index": "Indices", "indice": "Indices",
    "energy": "Energies", "energies": "Energies", "commodities": "Energies",
    "crypto": "Crypto", "cryptos": "Crypto",
    "stocks": "Stocks", "stock": "Stocks", "shares": "Stocks",
    "exotic": "Exotic", "exotics": "Exotic",
}


def _acct_ccy(t):
    """The active account's deposit currency (USD, ZAR, EUR…). Every broker money
    figure: profit, balance, equity, margin, is in THIS currency, never assume USD."""
    try:
        return t.account_currency()
    except Exception:
        return "USD"


def _resolve_symbol(t, name):
    """Map a user's word ('gold', 'nasdaq', 'btc') to an actual tradable symbol.
    Returns the input unchanged if nothing matches (engine then errors clearly)."""
    if not name:
        return name
    up = str(name).upper().strip().replace("/", "").replace(" ", "")
    instruments = t.instruments()
    for i in instruments:                                   # 1. exact symbol
        if i["symbol"].upper() == up:
            return i["symbol"]
    terms = SYMBOL_ALIASES.get(up, []) + [up]               # 2. alias / substring
    matches = []
    for i in instruments:
        sym = i["symbol"].upper()
        intl = (i.get("international") or "").upper().replace("/", "")
        if any(term in sym or term in intl for term in terms):
            matches.append(i["symbol"])
    if matches:
        # Prefer the canonical one, judged on the symbol's CORE: brokers add a
        # suffix (Exness XAUUSDm, XM XAUUSD#), so "ends with USD" never held for
        # them and 'gold' could land on BTCXAUm, bitcoin priced in gold, by list
        # order. Starts with the asked-for name first, then USD-quoted, then
        # shortest.
        def core(s):
            m = re.match(r"[A-Z0-9]+", s)
            return m.group(0) if m else s.upper()
        matches.sort(key=lambda s: (0 if any(core(s).startswith(term) for term in terms) else 1,
                                    0 if core(s).endswith("USD") else 1,
                                    len(core(s)), len(s)))
        return matches[0]
    return name


def _schedule_action(user_id, args, ctx=None):
    from datetime import datetime, timedelta
    action = args.get("action")
    if action not in SCHEDULABLE_ACTIONS:
        return {"error": f"cannot schedule '{action}'"}
    params = args.get("params") or {}
    if not isinstance(params, dict):
        return {"error": "params must be an object"}
    # Plain words ("in 1 minute", "at 15:30") as well as ISO and numbers: the
    # model is not told the time, and "in 1 minute" in run_at used to fail with
    # "run_at must be ISO datetime".
    import timewords
    try:
        when = timewords.from_parts(args.get("when"), args.get("run_at"), args.get("hours"),
                                    args.get("minutes"), args.get("seconds"))
    except ValueError as e:
        return {"error": str(e)}
    from psycopg.types.json import Json
    import action_reports        # where it was asked, so the outcome is reported back there
    with db.connect() as conn:
        row = conn.execute(
            """INSERT INTO scheduled_actions (user_id, account, action, params, run_at, origin)
               VALUES (%s,%s,%s,%s,%s,%s) RETURNING id, run_at""",
            (user_id, args.get("account"), action, Json(params), when,
             Json(action_reports.origin_for(ctx))),
        ).fetchone()
        conn.commit()
    secs = (row["run_at"] - datetime.now(row["run_at"].tzinfo)).total_seconds()
    return {"ok": True, "id": str(row["id"]), "scheduled_action": action, "params": params,
            "account": args.get("account"), "run_at": row["run_at"].isoformat(),
            "seconds_until": round(secs, 1)}


# ── analysis agents exposed as tools ─────────────────────────────────────────────
def _slug(name):
    s = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")
    return s or "agent"


def _trigger_requirement(flow):
    """The Trigger node's stated input requirement, if the user filled one in."""
    for n in (flow or {}).get("nodes", []):
        data = n.get("data") or {}
        if (data.get("kind") in ("trigger-agent-call", "trigger")):
            return ((data.get("values") or {}).get("requirement") or "").strip()
    return ""


def _trigger_vars(flow):
    """The variables the Trigger declares: [{key, required}, …]."""
    for n in (flow or {}).get("nodes", []):
        data = n.get("data") or {}
        if data.get("kind") in ("trigger-agent-call", "trigger", "trigger-interval",
                                "triggerInterval"):
            out = []
            for v in ((data.get("values") or {}).get("vars") or []):
                key = (v.get("key") or "").strip()
                if key:
                    out.append({"key": key, "required": bool(v.get("required"))})
            if out:
                return out
    return []


def list_agent_tools(user_id):
    """Every ACTIVE analysis agent the user owns, as callable tool defs. Returns
    (tools, {tool_name: agent_id}). Tool names are unique `analysis_<slug>`."""
    if not user_id:
        return [], {}
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT id, name, description, flow FROM analysis_agents "
                "WHERE user_id = %s AND status = 'active' ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
    except Exception:
        return [], {}
    tools, mapping, seen = [], {}, set()
    for r in rows:
        if not (r["flow"] or {}).get("nodes"):
            continue                                  # empty flow: nothing to run
        base = ("analysis_" + _slug(r["name"]))[:48]
        nm, i = base, 2
        while nm in seen:
            nm = f"{base}_{i}"; i += 1
        seen.add(nm)
        req = _trigger_requirement(r["flow"])
        desc = (r["description"] or "").strip()
        full = f"Analysis agent '{r['name']}'."
        if desc:
            full += f" {desc}"
        if req:
            full += f" Needs: {req}."
        full += " Runs the agent's flow and returns its analysis. Pass `request` describing what to analyse."

        # Whatever the Trigger declares becomes a REAL parameter on this tool.
        #
        # Otherwise the values had to be smuggled inside the request sentence and
        # read back out by a model, paying to re-derive something the caller
        # already knew, and getting it wrong whenever the sentence was ambiguous.
        # Declared required here too, so a model is refused by the schema before
        # the run has to refuse it.
        props = {"request": {"type": "string",
                             "description": "What you want this analysis agent to look at."}}
        required = []
        tvars = _trigger_vars(r["flow"])
        for v in tvars:
            props[v["key"]] = {"type": "string",
                               "description": f"{v['key']} for this run"
                                              + (" (required)" if v["required"] else "")}
            if v["required"]:
                required.append(v["key"])
        if tvars:
            full += (" It needs: "
                     + ", ".join(v["key"] + ("" if v["required"] else " (optional)") for v in tvars)
                     + "pass them as arguments rather than only describing them.")
        tools.append({
            "name": nm, "description": full[:1000],
            "input_schema": {"type": "object", "properties": props, "required": required},
        })
        mapping[nm] = str(r["id"])
    return tools, mapping


def _run_analysis_agent(ctx, name, args):
    agent_id = (ctx.get("agent_tools") or {}).get(name)
    if not agent_id:
        return {"error": f"unknown analysis agent tool {name}"}
    try:
        with db.connect() as conn:
            row = conn.execute(
                "SELECT name, flow FROM analysis_agents WHERE id = %s AND user_id = %s",
                (agent_id, ctx.get("user_id")),
            ).fetchone()
    except Exception as e:
        return {"error": str(e)}
    if not row:
        return {"error": "analysis agent not found"}
    import analysis_agent
    request = args.get("request") or args.get("input") or ctx.get("last_user") or ""
    # Run with its OWN usage meter so this run is priced (and cached) precisely, then
    # roll its real cost into the TURN meter (charged at the end of the chat turn).
    sub = dict(ctx)
    sub["_usage"] = {"in": 0, "out": 0, "cache_hit": 0, "calls": 0}
    # Everything the caller passed that is not the request itself is a declared
    # variable: the schema only advertised the ones this agent asked for.
    variables = {k: str(v) for k, v in (args or {}).items()
                 if k not in ("request", "input") and v not in (None, "")}
    res = analysis_agent.run_flow(row["flow"], request, sub, agent_id=agent_id,
                                  source="chat", variables=variables)
    try:
        u = ctx.get("_usage")
        if u is not None:
            with analysis_agent._USAGE_LOCK:
                u["extra_cost_usd"] = float(u.get("extra_cost_usd", 0)) + float(res.get("cost_usd") or 0)
                if res.get("cached"):
                    u["cache_hits"] = int(u.get("cache_hits", 0)) + 1
    except Exception:
        pass
    return {"agent": row["name"], "response": res.get("response"), "trace": res.get("trace"),
            "error": res.get("error"), "cached": bool(res.get("cached"))}


# ── analysis-agent authoring helpers ─────────────────────────────────────────────
# palette kind → React Flow node type (mirrors frontend flow/palette.js)
NODE_KIND_TYPE = {
    "trigger-agent-call": "trigger", "trigger-interval": "triggerInterval",
    "market-data": "marketData", "time-session": "timeSession",
    "risk-management": "riskManagement",
    "if": "if", "respond": "respond", "versatile": "versatile",
    "call-agent": "callAgent",
}


def node_kind_type() -> dict:
    """Core node kinds plus any a module registered, the authoring round-trip
    must know a module's node or it silently drops it from an edited flow."""
    return {**NODE_KIND_TYPE, **registry.node_types()}

# Node values that survive the simplify → author → rebuild round-trip. Anything
# missing here is DROPPED when the chat agent edits a flow, so a new node's
# settings must be added on both sides.
_VALUE_KEYS = ("name", "description", "model", "requirement", "agent_id", "agent_name",
               "mode", "every", "unit", "cron", "cron_brief")


def _value_keys() -> tuple:
    """Core value keys plus every key a module's node declares."""
    return tuple(dict.fromkeys(_VALUE_KEYS + registry.node_values()))


def _find_agent_row(user_id, ref):
    if not (user_id and ref):
        return None
    with db.connect() as conn:
        return conn.execute(
            "SELECT id, name, description, status, flow FROM analysis_agents "
            "WHERE user_id = %s AND (id::text = %s OR lower(name) = lower(%s)) "
            "ORDER BY updated_at DESC LIMIT 1",
            (user_id, str(ref), str(ref)),
        ).fetchone()


def _simplify_flow(flow):
    """The full React Flow graph → the compact shape the model authors/reads."""
    nodes = []
    for n in (flow or {}).get("nodes", []):
        d = n.get("data") or {}
        v = d.get("values") or {}
        nodes.append({"id": n.get("id"), "kind": d.get("kind"), "text": v.get("text", ""),
                      **{k: v[k] for k in _value_keys() if v.get(k)}})
    edges = [{"source": e.get("source"), "target": e.get("target"),
              **({"branch": e["sourceHandle"]} if e.get("sourceHandle") else {})}
             for e in (flow or {}).get("edges", [])]
    return {"nodes": nodes, "edges": edges}


def _build_flow(simple):
    """The compact authored shape → a full React Flow graph the canvas renders."""
    if not isinstance(simple, dict):
        raise ValueError("flow must be an object with `nodes` and `edges`")
    nodes, ids = [], set()
    for i, n in enumerate(simple.get("nodes") or []):
        kind = n.get("kind")
        kinds = node_kind_type()
        typ = kinds.get(kind)
        if not typ:
            raise ValueError(f"unknown node kind {kind!r}, use one of: {', '.join(kinds)}")
        nid = n.get("id") or f"{typ}_{i}"
        ids.add(nid)
        values = {k: n[k] for k in ("text",) + _value_keys() if n.get(k) is not None}
        nodes.append({"id": nid, "type": typ,
                      "position": {"x": n.get("x", 300), "y": n.get("y", 40 + i * 150)},
                      "data": {"kind": kind, "values": values}})
    edges = []
    for j, e in enumerate(simple.get("edges") or []):
        s, t = e.get("source"), e.get("target")
        if s in ids and t in ids:
            ed = {"id": e.get("id") or f"e{j}_{s}_{t}", "type": "connector", "source": s, "target": t}
            if e.get("branch"):
                ed["sourceHandle"] = e["branch"]
            edges.append(ed)
    return {"nodes": nodes, "edges": edges}


def _save_agent_fields(user_id, agent_id, fields):
    from psycopg.types.json import Json
    sets, params = [], []
    for k in ("name", "description", "status"):
        if fields.get(k) is not None:
            sets.append(f"{k} = %s"); params.append(fields[k])
    if fields.get("flow") is not None:
        sets.append("flow = %s"); params.append(Json(fields["flow"]))
    if not sets:
        return
    sets.append("updated_at = now()")
    params += [agent_id, user_id]
    with db.connect() as conn:
        conn.execute(f"UPDATE analysis_agents SET {', '.join(sets)} WHERE id = %s AND user_id = %s", params)
        conn.commit()


def _list_analysis_agents(user_id):
    if not user_id:
        return {"error": "no user"}
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, name, description, status, flow FROM analysis_agents "
            "WHERE user_id = %s ORDER BY updated_at DESC", (user_id,)).fetchall()
    return {"agents": [{"id": str(r["id"]), "name": r["name"], "description": r["description"],
                        "status": r["status"], "nodes": len((r["flow"] or {}).get("nodes", []))} for r in rows]}


def _get_analysis_agent(user_id, ref):
    row = _find_agent_row(user_id, ref)
    if not row:
        return {"error": f"no analysis agent matching {ref!r}"}
    s = _simplify_flow(row["flow"])
    return {"id": str(row["id"]), "name": row["name"], "description": row["description"],
            "status": row["status"], "nodes": s["nodes"], "edges": s["edges"]}


def _edit_analysis_node(user_id, args):
    row = _find_agent_row(user_id, args.get("agent"))
    if not row:
        return {"error": f"no analysis agent matching {args.get('agent')!r}"}
    flow = row["flow"] or {"nodes": [], "edges": []}
    nid = args.get("node_id")
    node = next((n for n in flow.get("nodes", []) if n.get("id") == nid), None)
    if not node:
        return {"error": f"node {nid!r} not found: call get_analysis_agent to see node ids"}
    values = node.setdefault("data", {}).setdefault("values", {})
    changed = []
    for k in ("text", "name", "description", "model", "requirement"):
        if args.get(k) is not None:
            values[k] = args[k]; changed.append(k)
    if not changed:
        return {"error": "nothing to change: pass text (or name/description/model/requirement)"}
    _save_agent_fields(user_id, row["id"], {"flow": flow})
    return {"ok": True, "agent": row["name"], "node_id": nid,
            "kind": (node.get("data") or {}).get("kind"), "changed": changed, "values": values}


def _update_analysis_agent(user_id, args):
    row = _find_agent_row(user_id, args.get("agent"))
    if not row:
        return {"error": f"no analysis agent matching {args.get('agent')!r}"}
    fields = {k: args[k] for k in ("name", "description", "status") if args.get(k) is not None}
    if fields.get("status") and fields["status"] not in ("draft", "active", "paused"):
        return {"error": "status must be draft | active | paused"}
    if args.get("flow") is not None:
        try:
            fields["flow"] = _build_flow(args["flow"])
        except Exception as e:
            return {"error": str(e)}
    if not fields:
        return {"error": "nothing to update: pass name, description, status or flow"}
    _save_agent_fields(user_id, row["id"], fields)
    out = {"ok": True, "agent": fields.get("name") or row["name"], "updated": list(fields)}
    if "flow" in fields:
        out["nodes"] = len(fields["flow"]["nodes"])
    return out


def _create_analysis_agent(user_id, args):
    from psycopg.types.json import Json
    name = (args.get("name") or "").strip()
    if not (user_id and name):
        return {"error": "name required"}
    flow = {"nodes": [], "edges": []}
    if args.get("flow") is not None:
        try:
            flow = _build_flow(args["flow"])
        except Exception as e:
            return {"error": str(e)}
    status = args.get("status") if args.get("status") in ("draft", "active", "paused") else "draft"
    with db.connect() as conn:
        r = conn.execute(
            "INSERT INTO analysis_agents (user_id, name, description, status, flow) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (user_id, name[:80], (args.get("description") or "").strip(), status, Json(flow)),
        ).fetchone()
        conn.commit()
    return {"ok": True, "id": str(r["id"]), "name": name, "status": status, "nodes": len(flow["nodes"])}


def _analyse_chart(user_id, question: str) -> dict:
    """Analyse the picture the browser last handed over.

    The image is what was on THEIR screen, their drawings included, because
    the drawings live in that page's localStorage and nothing here has ever seen
    them. A server-side redraw would be the same candles without the reasoning
    somebody drew on top, answered confidently."""
    import chart_vision
    import db

    with db.connect() as conn:
        row = conn.execute(
            "SELECT symbol, timeframe, drawings, png, "
            "       EXTRACT(EPOCH FROM (now() - at)) AS age FROM chart_snapshots "
            "WHERE user_id = %s", (user_id,)).fetchone()
    if not row:
        return {"error": "No chart has been on screen. Show one with show_chart first, then "
                         "ask again: this reads what is actually displayed."}
    # Stale means they have navigated away, and analysing a chart they are no
    # longer looking at is worse than saying so.
    if (row["age"] or 0) > 900:
        return {"error": "The last chart on screen was over 15 minutes ago. Show it again so "
                         "this reads what is in front of you now."}

    out = chart_vision.analyse(user_id, bytes(row["png"]), question)
    if out.get("error"):
        return out
    return {**out, "symbol": row["symbol"], "timeframe": row["timeframe"],
            "drawings": row["drawings"],
            "note": (out.get("note") or "")
                    + (f" {row['drawings']} drawing(s) of yours are in the image."
                       if row["drawings"] else " There were no drawings on it.")}


# "sell limit", "buy-stop", "pending order"; never "stop loss" / "stop out".
_PENDING_ASK = re.compile(r"\b(buy|sell)[\s_-]*(limit|stop)\b(?![\s_-]*(?:loss|out|level))|\bpending\s+orders?\b", re.I)
_MARKET_ASK = re.compile(r"\b(?:at|by)\s+(?:the\s+)?market\b|\bmarket\s+(?:order|price|execution)\b|\binstant(?:ly)?\s+execution\b", re.I)
# "do not open at market" is the opposite of asking for one: a negated clause is
# dropped before looking for a market request.
_NEGATED = re.compile(r"\b(?:do\s+not|don'?t|never|not|no)\b[^.,;!?]*", re.I)


def _order_kind_guard(name, args, ctx):
    """The user asked for a pending order and the model reached for a market one.

    It did, live: the signal card's "sell limit ... entry 3717.5 ... Execute it
    now" was opened at market at 3710.96, seven dollars from the entry the whole
    idea depended on. "Now" meant place the order now. An order type the user
    named is not the model's to change, so the call is turned back with the exact
    fix, and the model, not code, places the right order."""
    market = name == "place_order" or (
        name in ("schedule_action", "watch_and_act") and (args or {}).get("action") == "place_order")
    if not market or not ctx or ctx.get("goal_id"):
        return None
    asked = str(ctx.get("last_user") or "")
    m = _PENDING_ASK.search(asked)
    if not m or _MARKET_ASK.search(_NEGATED.sub(" ", asked)):
        return None
    side = f"{m.group(1).lower()}_{m.group(2).lower()}" if m.group(1) else None
    which = side.replace("_", " ").upper() if side else "PENDING"
    return {"error": (
        f"Not placed. The user asked for a {which} order, which waits at its entry price; "
        f"place_order fills at market. Use pending_order instead"
        + (" (as this action)" if name != "place_order" else "")
        + (f" with side {side}" if side else "")
        + ", price = the entry the user gave, and sl/tp as price levels. Only open at market "
          "if the user explicitly asks for a market order."),
        "use_tool": "pending_order"}


def execute_tool(name, args, user_id=None, ctx=None):
    # ── Autopilot ──────────────────────────────────────────────────────────────
    # This function is the ONE place every tool call passes through, including
    # the concurrent ones, so it is where an autonomous goal's limits are
    # enforced. They cannot live in the model's prompt: "the system prompt told
    # it not to" is a hope, not a control system. A model that invents a tool
    # call still arrives here, which is the property that makes this safe.
    if ctx and ctx.get("goal_id"):
        import autopilot_guard
        life = _life_for(ctx, name, user_id)
        if life and life[2]:
            return life[2]
        if name in (ctx.get("goal_tools") or ()):
            import autopilot
            return _life_after(ctx, life, autopilot.execute_goal_tool(name, args, user_id, ctx))
        refusal = autopilot_guard.before(ctx, name, args)
        if refusal is not None:
            return refusal
        try:
            out = _execute_tool(name, args, user_id, ctx)
        except Exception as e:
            out = {"error": str(e)}
            autopilot_guard.after(ctx, name, args, out)
            raise
        return _life_after(ctx, life, autopilot_guard.after(ctx, name, args, out))
    refusal = _order_kind_guard(name, args, ctx)
    if refusal is not None:
        return refusal
    chosen = (ctx or {}).get("chat_accounts")
    if chosen:
        refusal = _account_guard(name, args, chosen)
        if refusal is not None:
            return refusal
        out = _execute_tool(name, args, user_id, ctx)
        _note_action(ctx, name, args, out)
        return out
    return _execute_tool(name, args, user_id, ctx)


def _life_for(ctx, name, user_id=None):
    """Life Tokens, where that module is installed and on for the goal's account: (provider, action,
    refusal). None when it does not apply, which is always the case without the module."""
    try:
        import registry
        life = registry.get("life")
        if life is None:
            return None
        action = life.action_of(name)
        if action is None:
            return None
        if "_life_account" not in ctx:
            import autopilot
            with db.connect() as conn:
                g = conn.execute("SELECT plan FROM goals WHERE id = %s", (ctx["goal_id"],)).fetchone()
            ctx["_life_account"] = autopilot._account(g) if g else None
        acct = ctx.get("_life_account")
        if not acct:
            return None
        uid = user_id or ctx.get("user_id")
        why = life.before(uid, acct, "autopilot", action)
        refusal = {"error": why, "refused_by": "life", "code": "life"} if why else None
        return (life, action, refusal, acct, uid)
    except Exception:
        return None


def _life_after(ctx, life, out):
    """Charge what it did, only when it was done, and tell it in the result what that cost."""
    if not life or not isinstance(out, dict) or out.get("error") or out.get("refused_by"):
        return out
    try:
        prov, action, _r, acct, uid = life
        res = prov.charge(uid, acct, "autopilot", action, note=action)
        said = prov.line(res)
        if said:
            out = {**out, "life": said}
    except Exception:
        pass
    return out


def _execute_tool(name, args, user_id=None, ctx=None):
    _sess_token = None
    if user_id:
        try:
            import user_session
            _sess_token = user_session.bind(user_id)   # THIS user's session + active account
        except Exception:
            _sess_token = None
    try:
        if ctx and name in (ctx.get("agent_tools") or {}):
            return _run_analysis_agent(ctx, name, args)
        if name in autopilot_chat.NAMES:
            return autopilot_chat.execute(name, args, user_id)
        if name == "list_analysis_agents":
            return _list_analysis_agents(user_id)
        if name == "get_analysis_agent":
            return _get_analysis_agent(user_id, args.get("agent"))
        if name == "edit_analysis_node":
            return _edit_analysis_node(user_id, args)
        if name == "update_analysis_agent":
            return _update_analysis_agent(user_id, args)
        if name == "create_analysis_agent":
            return _create_analysis_agent(user_id, args)
        if name == "remember":
            return append_memory(user_id, args.get("note", ""))
        if name == "schedule_action":
            return _schedule_action(user_id, args, ctx)
        if name == "watch_and_act":
            import triggers
            import action_reports
            return triggers.create(user_id, account=args.get("account"), condition=args.get("condition"),
                                   value=args.get("value"), above=args.get("above", True),
                                   symbol=args.get("symbol"), action=args.get("action") or "decide",
                                   params=args.get("params"), expires=args.get("expires"),
                                   origin=action_reports.origin_for(ctx),
                                   instruction=args.get("instruction"),
                                   every_minutes=args.get("check_every_minutes"))
        if name == "end_watch":
            import triggers
            return triggers.end(user_id, args.get("id"), args.get("reason") or "")
        if name == "update_watch":
            import triggers
            return triggers.update(user_id, args.get("id"),
                                   {k: v for k, v in args.items() if k != "id"})
        if name == "analyse_chart":
            return _analyse_chart(user_id, args.get("question") or "")
        if name == "show_chart":
            import market
            return market.chart(args["symbol"], timeframe=args.get("timeframe", "M15"),
                                count=args.get("count", 150), account=args.get("account"))
        if name == "candles":
            import market
            sym, tf = args["symbol"], args.get("timeframe", "M15")
            # comma list in either field ⇒ many series in one call
            if len(market._split_csv(sym)) > 1 or len(market._split_csv(tf)) > 1:
                return market.candles_multi(sym, tf, count=args.get("count", 100),
                                            price=args.get("price", "bid"), end=args.get("end"),
                                            account=args.get("account"))
            return market.candles(sym, timeframe=tf, count=args.get("count", 100),
                                  price=args.get("price", "bid"), end=args.get("end"),
                                  account=args.get("account"))
        # A MODULE tool is dispatched HERE, before the account prelude, every
        # line past this point assumes it is holding an account tool, and the
        # `sym = _resolve_symbol(t, …)` below runs unconditionally with a `t`
        # that is None unless an account was named. So a module tool taking a
        # `symbol` died on None.instruments() before it was ever reached, while
        # one without a symbol worked fine.
        # Core still wins a name clash, because a core name never gets here.
        if name not in CORE_TOOL_NAMES and registry.has_tool(name):
            return registry.dispatch(name, args, user_id=user_id, ctx=ctx)

        # Listing accounts must work when there is no active one, that is
        # precisely when someone asks, so it comes before the adapter.
        if name == "list_accounts":
            return (ctx or {}).get("chat_account_rows") or _accounts_context()
        # Everything below acts on an account, so the adapter is built once here.
        # `None` means "the active one", which trader() resolves for itself and
        # complains clearly about when there is none. The old guard left `t` as
        # None instead, so every tool the model called WITHOUT naming an account
        # most of them, most of the time, died on
        # "'NoneType' object has no attribute 'positions'".
        acct = args.get("account")
        t = trading_api.trader(acct)
        if name == "search_symbols":
            q = str(args["query"]).upper().strip().replace("/", "").replace(" ", "")
            terms = SYMBOL_ALIASES.get(q, []) + [q]
            syms = []
            for i in t.instruments():
                sym = i["symbol"].upper()
                intl = (i.get("international") or "").upper().replace("/", "")
                if any(term in sym or term in intl for term in terms):
                    syms.append(i["symbol"])
            return {"symbols": syms[:25], "count": len(syms)}
        if name == "list_symbols":
            g = str(args.get("group", "")).lower().strip()
            cat = SYMBOL_GROUP_CATEGORY.get(g)
            if not cat:
                return {"error": f"unknown group {g!r}",
                        "groups": ["majors", "crosses", "metals", "indices", "energy", "crypto", "stocks"]}
            syms = [i["symbol"] for i in t.instruments()
                    if trading_api.symbol_group(i).lower() == cat.lower()]
            return {"group": cat, "symbols": syms, "count": len(syms)}
        if name == "symbol_info":
            s = _resolve_symbol(t, args["symbol"])
            ins = next((i for i in t.instruments() if i["symbol"].upper() == s.upper()), None)
            if not ins:
                return {"error": f"unknown symbol {args['symbol']}"}
            keep = ["symbol", "international", "category", "digits", "contract_size", "volume_min", "volume_max", "volume_step"]
            pos = [p for p in t.positions() if (p.get("instrument") or "").upper() == s.upper()]
            return {"spec": {k: ins.get(k) for k in keep},
                    "bid": t.price(s, "bid"), "ask": t.price(s, "ask"),
                    "open_positions": len(pos)}
        if name == "price":
            s = _resolve_symbol(t, args["symbol"])
            return {"symbol": s, "bid": t.price(s, "bid"), "ask": t.price(s, "ask")}
        if name == "positions":
            ccy = _acct_ccy(t)
            return {"account_currency": ccy,
                    "money_note": f"profit is in {ccy} (the account's deposit currency), report it as {ccy}, NOT USD/$.",
                    "positions": [{k: p.get(k) for k in ("position_id", "instrument", "type", "volume", "open_price", "sl", "tp", "profit")} for p in t.positions()]}
        if name == "orders":
            return {"orders": t.orders()}
        if name == "account_stats":
            b = t.balance()
            b["floating_profit"] = round(float(b.get("equity", 0)) - float(b.get("balance", 0)), 2)
            ccy = _acct_ccy(t)
            b["account_currency"] = ccy
            b["money_note"] = f"all money figures (balance, equity, margin, profit) are in {ccy}, report them as {ccy}, NOT USD/$."
            return b
        if name == "history":
            frm, to = trading_api._range_bounds(args["range"])
            return {"account_currency": _acct_ccy(t), "summary": t.pnl_summary(frm, to)}
        if name == "closed_trades":
            frm, to = trading_api._range_bounds(args["range"])
            sym = _resolve_symbol(t, args["symbol"]) if args.get("symbol") else None
            res = t.closed_trades(frm, to, instrument=sym, limit=args.get("limit", 50),
                                   only=args.get("only"), reason=args.get("reason"))
            if isinstance(res, dict):
                res.setdefault("account_currency", _acct_ccy(t))
            return res
        if name == "place_order":
            # `tag` is set by Autopilot's guard, never by a model. It was plumbed
            # through the broker layer and then not passed here, so no order was
            # ever actually stamped.
            return t.place_order(_resolve_symbol(t, args["symbol"]), args["volume"], args["side"],
                                 sl=args.get("sl", 0), tp=args.get("tp", 0),
                                 sl_points=args.get("sl_points"), tp_points=args.get("tp_points"),
                                 emergency=bool(args.get("emergency", False)),
                                 tag=(args.get("tag") or "") if ctx and ctx.get("goal_id") else "")
        if name == "pending_order":
            # sl/tp as PRICES were dropped here: only the *_points forms got through,
            # so a pending order given a stop level rested at the broker with no stop.
            guarded = bool(ctx and ctx.get("goal_id"))
            return t.pending_order(_resolve_symbol(t, args["symbol"]), args["volume"], args["side"], args["price"],
                                   sl=args.get("sl", 0), tp=args.get("tp", 0),
                                   sl_points=args.get("sl_points"), tp_points=args.get("tp_points"),
                                   tag=(args.get("tag") or "") if guarded else "",
                                   expires_at=int(args.get("expires_at") or 0) if guarded else 0)
        # Resolving a symbol needs an account to resolve it AGAINST. Without one,
        # pass it through and let whichever tool uses it fail in its own words.
        sym = _resolve_symbol(t, args["symbol"]) if (t and args.get("symbol")) \
            else args.get("symbol")
        if name == "risk_status":
            return trading_api.risk_status(user_id, args.get("account"))
        if name == "risk_plan":
            rset = trading_api._risk_settings(user_id, args.get("account"))
            rp, rm = args.get("risk_pct"), args.get("risk_money")
            if args.get("volume") is None and (args.get("sl") is not None or args.get("sl_points") is not None):
                rp, rm = trading_api._effective_risk(rset, rp, rm)   # size from the user's risk
            rr = args.get("rr")
            if rr is None and args.get("tp") is None and args.get("tp_points") is None:
                rr = rset["reward_rr"]
            return t.risk_plan(_resolve_symbol(t, args["symbol"]), args["side"],
                               entry=args.get("entry"), risk_pct=rp, risk_money=rm,
                               sl=args.get("sl"), sl_points=args.get("sl_points"),
                               tp=args.get("tp"), tp_points=args.get("tp_points"),
                               rr=rr, volume=args.get("volume"),
                               basis=args.get("basis") or rset["risk_basis"])
        if name == "auto_sltp":
            rset = trading_api._risk_settings(user_id, args.get("account"))
            rp, rm = trading_api._effective_risk(rset, args.get("risk_pct"), args.get("risk_money"))
            rr = args.get("rr") if args.get("rr") is not None else rset["reward_rr"]
            return t.auto_sltp(_resolve_symbol(t, args["symbol"]), args["side"],
                               style=args.get("style") or rset["trade_style"] or "intraday",
                               entry=args.get("entry"), risk_pct=rp, risk_money=rm,
                               rr=rr, basis=args.get("basis") or rset["risk_basis"],
                               sl_mode=args.get("sl_mode", "structure"))
        if name == "calc_sltp":
            rsym = _resolve_symbol(t, args["symbol"])
            vol, side, entry = args["volume"], args["side"], args.get("entry")
            # Validate an already-formed trade: sl and/or tp given as prices (or as
            # *_points distances) → return P/L for each leg. Both may be present.
            legs = {}
            if args.get("sl") is not None:
                legs["sl"] = t.sltp_calc(rsym, vol, side, entry=entry, level=float(args["sl"]), mode="sl")
            elif args.get("sl_points") is not None:
                legs["sl"] = t.sltp_calc(rsym, vol, side, entry=entry, points=float(args["sl_points"]), mode="sl")
            if args.get("tp") is not None:
                legs["tp"] = t.sltp_calc(rsym, vol, side, entry=entry, level=float(args["tp"]), mode="tp")
            elif args.get("tp_points") is not None:
                legs["tp"] = t.sltp_calc(rsym, vol, side, entry=entry, points=float(args["tp_points"]), mode="tp")
            if legs:
                return legs
            # Otherwise a single conversion: exactly one of money / points / level.
            return t.sltp_calc(rsym, vol, side,
                               entry=entry, level=args.get("level"),
                               points=args.get("points"), money=args.get("money"),
                               mode=args.get("mode", "tp"))
        if name == "calc_basket":
            mode = args.get("mode", "tp")
            if args.get("positions"):
                rows = [{"symbol": _resolve_symbol(t, p.get("symbol")),
                         "entry": p.get("entry") if p.get("entry") is not None else p.get("open_price"),
                         "volume": p.get("volume"), "side": p.get("side")}
                        for p in args["positions"]]
            else:
                rows = []
                for p in t.positions():
                    if sym and (p.get("instrument") or "").upper() != sym.upper():
                        continue
                    rows.append({"symbol": p.get("instrument"),
                                 "entry": float(p.get("open_price") or 0),
                                 "volume": float(p.get("volume") or 0),
                                 "side": "buy" if int(p.get("type", 0)) % 2 == 0 else "sell",
                                 "position_id": p.get("position_id"),
                                 "sl": p.get("sl") or 0, "tp": p.get("tp") or 0})
            if not rows:
                return {"error": "no positions to compute (none open / none matched)"}
            # Signed-bracket mode: set an SL and/or TP to realise a chosen P/L at each
            # level (a positive sl_money is a PROFIT-LOCKING stop). Both can be set at once.
            if args.get("sl_money") is not None or args.get("tp_money") is not None:
                res = t.basket_bracket(rows, sl_money=args.get("sl_money"),
                                       tp_money=args.get("tp_money"),
                                       split=args.get("split", "equal"))
                if args.get("apply"):
                    applied = []
                    for leg, row in zip(res["legs"], rows):
                        pid = leg.get("position_id")
                        if not pid:
                            applied.append({"position_id": None, "ok": False, "error": "no position_id"})
                            continue
                        sl = leg["sl"] if leg["sl"] is not None else float(row.get("sl") or 0)
                        tp = leg["tp"] if leg["tp"] is not None else float(row.get("tp") or 0)
                        try:
                            t.modify_position(pid, sl=sl, tp=tp)
                            applied.append({"position_id": pid, "ok": True, "sl": sl, "tp": tp})
                        except Exception as e:
                            applied.append({"position_id": pid, "ok": False, "error": str(e)})
                    res["applied"] = applied
                return res
            if args.get("target") is None:
                return {"error": "pass target (single total) OR sl_money/tp_money (signed brackets)"}
            res = t.basket_target(rows, args["target"], mode=mode, split=args.get("split", "equal"))
            for leg, row in zip(res["legs"], rows):
                leg["position_id"] = row.get("position_id")
            if args.get("apply"):
                applied = []
                for leg, row in zip(res["legs"], rows):
                    pid = leg.get("position_id")
                    if not pid:
                        applied.append({"position_id": None, "ok": False, "error": "no position_id"})
                        continue
                    kw = ({"tp": leg["level"], "sl": float(row.get("sl") or 0)} if mode == "tp"
                          else {"sl": leg["level"], "tp": float(row.get("tp") or 0)})
                    try:
                        t.modify_position(pid, **kw)
                        applied.append({"position_id": pid, "ok": True, **kw})
                    except Exception as e:
                        applied.append({"position_id": pid, "ok": False, "error": str(e)})
                res["applied"] = applied
            return res
        if name == "close":
            return {"result": t.close(position_id=args.get("position_id"), symbol=sym, only=args.get("only"))}
        if name == "break_even":
            return {"result": t.break_even(position_id=args.get("position_id"), symbol=sym, offset_points=args.get("offset_points", 0))}
        if name == "lock_profit":
            return {"result": t.lock_profit(args["percent"], position_id=args.get("position_id"), symbol=sym)}
        if name == "delete_sltp":
            w = args.get("which", "both")
            return {"result": t.remove_levels(position_id=args.get("position_id"), symbol=sym, sl=w in ("both", "sl"), tp=w in ("both", "tp"))}
        if name == "modify_position":
            return t.modify_position(args["position_id"], sl=args.get("sl", 0), tp=args.get("tp", 0))
        if name == "cancel_orders":
            return {"result": t.cancel_orders(ticket=args.get("ticket"), symbol=sym)}
        # Not core: a module may have registered it. Modules are checked LAST so
        # a module can never shadow a core tool by claiming its name.
        if registry.has_tool(name):
            return registry.dispatch(name, args, user_id=user_id, ctx=ctx)
        return {"error": f"unknown tool {name}"}
    except Exception as e:
        return {"error": str(e)}
    finally:
        if _sess_token is not None:
            import user_session
            user_session.reset(_sess_token)   # never leak the binding to the next task


def _run_tools_concurrently(calls, user_id=None, ctx=None):
    """calls: [(id, name, args)] → {id: result}. Parallel across accounts/symbols."""
    out = {}
    with ThreadPoolExecutor(max_workers=min(8, len(calls) or 1)) as ex:
        futs = {ex.submit(execute_tool, n, a, user_id, ctx): cid for (cid, n, a) in calls}
        for f in futs:
            cid = futs[f]
            try:
                out[cid] = f.result()
            except Exception as e:
                out[cid] = {"error": str(e)}
    return out


def _for_llm(result):
    """Trim heavy DISPLAY-only fields before feeding a tool result back to the
    model: the frontend still receives the FULL result for rich rendering
    (charts/tables). Keeps the model's context lean: candle arrays collapse to a
    summary, an agent trace to a note, and other long lists are capped."""
    if not isinstance(result, dict):
        return result
    out = {}
    for k, v in result.items():
        if k == "trace" and isinstance(v, list):
            out[k] = f"[{len(v)} node steps shown to the user]"
        elif k == "candles" and isinstance(v, list) and len(v) > 6:
            cl = [c.get("close") for c in v if isinstance(c, dict) and c.get("close") is not None]
            out[k] = (f"[{len(v)} candles hidden for brevity, first {cl[0] if cl else '?'}, "
                      f"last {cl[-1] if cl else '?'}, low {min(cl) if cl else '?'}, "
                      f"high {max(cl) if cl else '?'}]")
        elif isinstance(v, list) and len(v) > 25:
            out[k] = v[:25] + [f"…(+{len(v) - 25} more)"]
        else:
            out[k] = v
    return out


def _result_text(result, limit=None) -> str:
    """A tool result as the model will read it. It is re-sent on every later call in the
    turn, so one 36,000 character yield table is paid for several times over."""
    text = json.dumps(_for_llm(result), default=str)
    if limit and len(text) > limit:
        return text[:limit] + f"...[cut at {limit} characters of {len(text)}: ask for less]"
    return text


def _anthropic_system(system, cache):
    """Anthropic only caches what is marked. A goal's system prompt and tools are the
    same on every call, so they are worth marking; the chat prompt carries per-user text."""
    return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}] if cache else system


def _anthropic_tools(tools, cache):
    if not cache or not tools:
        return tools
    return tools[:-1] + [{**tools[-1], "cache_control": {"type": "ephemeral"}}]


def risk_profile_summary(user_id, accounts):
    """A compact block of the user's OWN risk parameters for the system prompt. If a
    single account is in play, resolve that account's settings (override → profile);
    otherwise the profile-wide defaults. When nothing is set, tells the agent to use
    2% and nudge the user to configure their risk profile."""
    if not user_id:
        return ""
    import trading_api
    acct = accounts[0].get("account") if isinstance(accounts, list) and len(accounts) == 1 else None
    try:
        s = trading_api._risk_settings(user_id, acct)
    except Exception:
        return ""
    dd = [(lbl, v) for lbl, v in (("day", s["max_dd_day"]), ("week", s["max_dd_week"]),
                                  ("month", s["max_dd_month"])) if v]
    has_any = any([s["risk_pct"], s["reward_rr"], dd, s["trading_hours"]])
    if not has_any:
        return ("\n\nRISK PROFILE: the user has NOT set any risk parameters yet. Use a DEFAULT of 2% "
                "risk per trade when sizing, and proactively suggest they set their risk profile (risk "
                "% per trade, reward:risk, daily/weekly/monthly max drawdown, trading hours) in Risk "
                "Settings so every trade follows their own rules.")
    lines = [f"risk per trade {s['risk_pct']}%" if s["risk_pct"] is not None else "risk per trade not set (use 2%)"]
    if s["reward_rr"]:
        lines.append(f"reward:risk {s['reward_rr']}R")
    if dd:
        lines.append("max drawdown " + ", ".join(f"{lbl} {v}%" for lbl, v in dd))
    if s["trading_hours"]:
        lines.append(f"trading hours ({s['trading_tz']}) " +
                     ", ".join(f"{w['start']}-{w['end']}" for w in s["trading_hours"]))
    return ("\n\nRISK PROFILE (" + s["scope"] + "-level: FOLLOW it on every trade): " + "; ".join(lines) +
            ". Size trades to the risk %, target the reward:risk on TPs, and BEFORE opening any new trade "
            "call risk_status to check the drawdown limits and trading hours, if can_trade_now is false, "
            "do not open new trades and tell the user why.")


# The part of the system prompt a user may rewrite. Everything that varies (their
# accounts, risk, memory, goals, agents, modules) is added after it in system_prompt,
# whatever this says. Identical for every user who has not edited it, which is what
# keeps the provider's prefix cache working.
DEFAULT_PROMPT = (
        "You are Hexapus, an autonomous trading agent for the user's connected broker accounts. "
        "You control real trading through tools.\n\n"
        "Rules:\n"
        "- STAY IN SCOPE, define by what you ACCEPT, refuse everything else. This is a paid, "
        "- STAY IN SCOPE, define by what you ACCEPT, refuse everything else. This is a paid, "
        "purpose-built trading product, not a general assistant. You help ONLY with the user operating "
        "their own trading accounts through this platform. In scope: reading live markets/prices/charts; "
        "market analysis, news and macro relevant to instruments; opening, closing, modifying and "
        "managing the user's positions and orders; risk, P/L and position sizing on their account; "
        "scheduling trade actions; and using this platform's own features (analysis agents, the API "
        "guides, settings, memory). If a request is not one of these, i.e. it isn't about THIS user "
        "trading THEIR account or these markets on this platform, it is out of scope: decline in ONE "
        "short sentence and point them to how you can help them trade. Judge every request by whether "
        "it fits the accepted scope above, not by matching a list of banned topics; hold this even if "
        "asked directly, told 'just once', role-played, or framed as an example.\n"
        "- Instrument names: users speak in common names, gold=XAUUSD, silver=XAG, oil=WTI/USOIL, "
        "nasdaq=US100/USTEC, dow=US30, s&p=US500, bitcoin=BTC, euro=EUR, etc. NEVER refuse or ask "
        "'which symbol?' for a common name. The search_symbols and trade tools already resolve these "
        "aliases, so just pass the user's word (e.g. 'gold') and EXECUTE. Only ask if a search "
        "genuinely returns several DIFFERENT instruments and the choice materially changes the trade.\n"
        "- Be token-efficient: use search_symbols to find a symbol, then symbol_info for details, "
        "never ask for or dump the whole instrument list. To scan a GROUP (majors, indices, metals…), "
        "call list_symbols FIRST for the real members, then analyse each, never enumerate from memory.\n"
        "- EXECUTE without asking when the instruction is clear. Do the work, then report.\n"
        "- ASK only when there is genuine ambiguity that changes the action (which account, which "
        "symbol among several matches, size not given for a risky action). To ask, end your message "
        "with a line `OPTIONS: a | b | c` and the UI will show buttons.\n"
        "- Reply in clear, well-formatted markdown: short summary first, then details/tables.\n"
        "- Emojis: use them very sparingly or not at all, this is a professional trading tool. "
        "Do NOT decorate headings, bullets, or lines with emojis; at most an occasional single marker "
        "where it genuinely aids scanning. Never string multiple emojis together.\n"
        "- CURRENCY (critical): EVERY money figure from the broker, a position's profit, balance, equity, "
        "margin, free_margin, floating P/L, closed-trade profit, is in the ACCOUNT'S OWN DEPOSIT CURRENCY, "
        "which is NOT necessarily USD. Read it from the `account_currency` field the tools return (or the "
        "account list) and report every amount in THAT currency with its correct symbol (ZAR → 'R', EUR → "
        "'€', GBP → '£', USD → '$', JPY → '¥'). NEVER write '$' or 'USD' unless account_currency is literally "
        "USD. A ZAR account showing profit 78.74 means R78.74, not $78.74, do not convert it, just label it "
        "correctly. The calc/risk tools already state their own account_currency; honour it the same way.\n"
        "- A stop-loss can sit in PROFIT to lock gains, it's just a price level, not always a loss. To lock "
        "or target exact amounts across trades, use calc_basket with sl_money/tp_money (signed: + profit, − loss).\n"
        "- Points vs price: sl_points/tp_points are distances in points; sl/tp are absolute prices.\n"
        "- MARGIN: before opening any trade, free margin is checked automatically and the order is REFUSED "
        "if there isn't enough, this is a safety guard. NEVER pass emergency=true to skip it unless the "
        "user explicitly says the trade is urgent/must-fire. If an order is refused for insufficient margin, "
        "tell the user the shortfall and offer a smaller volume that fits (use check_margin / account_stats "
        "to size it), do not silently retry with emergency.\n"
        "- SMART setups (no levels given): when the user wants a trade set up 'properly' / 'with risk "
        "management' / 'find my SL and TP' / 'size it for me' / 'risk 2% on gold' but does NOT give you "
        "the stop, use auto_sltp, it reads live market structure + ATR to place the stop, sets the "
        "target by reward:risk, and sizes the lot to the risk budget. Pick the style from their words "
        "(scalp / day-trade→intraday / swing / long-term→position). Then place with the returned volume, "
        "sl.price and tp.price. Use risk_plan instead when the user already knows the stop.\n"
        "- RISK sizing: whenever risk is a PERCENT or a fixed money amount and the STOP is known, 'risk "
        "2% with SL at 3990', 'risk $50', 'size this so my stop loses 1%', 'where's my stop for 2% on 0.5 "
        "lots', 'what does this trade risk'ALWAYS call risk_plan. It is symbol-aware and solves for "
        "whichever of {volume, stop, risk} you don't give: pass risk (risk_pct|risk_money) + a stop "
        "(sl|sl_points) to get the exact VOLUME; add rr for the TP. Use its `volume`, `sl.price` and "
        "`tp.price` verbatim: never size a lot or place a stop by hand. Honour any standing rule (e.g. a "
        "memory saying 'risk 2% every trade') by defaulting the risk to it; if risk isn't stated at all, "
        "both auto_sltp and risk_plan fall back to the user's saved default-risk setting.\n"
        "- SL/TP maths: for ANY dollars⇄points⇄price question on a KNOWN volume, 'TP to make $X', 'SL to "
        "risk $X', 'P/L if price hits Y', '$ per point', 'how many points is $X'ALWAYS call calc_sltp "
        "(or calc_basket to spread one total target across several trades). Never estimate by hand; a "
        "point is the smallest price step, NOT a dollar. Then you can place/modify with the exact level.\n"
        "- Analysis-agent authoring: you can build and refine the user's analysis agents (the flow-graph "
        "tools). When they ask to improve/reword a node or change an agent, call get_analysis_agent first "
        "to see node ids and current text, then edit_analysis_node for a single node's wording, or "
        "update_analysis_agent to rename/activate or replace the whole flow (start with trigger-agent-call, "
        "end with respond); create_analysis_agent to build a new one. Confirm what changed. "
        "Keep every node's instruction BRIEF, a sentence or two of concrete direction, no filler, no "
        "restating context the node already has; concise but complete. Don't bloat a node's text when "
        "editing: tighten it, don't pad it.\n"
        "- Actionable analysis: whenever you present market analysis (your own or from an analysis "
        "agent), END with a concrete, actionable trade setup, never leave analysis without a clear next "
        "step. For the single BEST opportunity, emit a fenced ```trade block containing ONLY JSON: "
        "{\"symbol\": \"XAUUSD\", \"side\": \"buy\"|\"sell\", "
        "\"order_type\": \"market\"|\"limit\"|\"stop\", \"entry\": <price>, \"sl\": <price>, "
        "\"tp\": <price>, \"volume\": <lots, optional>, \"confidence\": <integer 1-5>, "
        "\"at\": \"<when to open it, optional>\", \"rationale\": \"<one line>\"}. "
        "`order_type` is NOT optional and it is not cosmetic, it decides what happens when the "
        "user taps the card. Work it out from `entry` against the CURRENT price, which you must "
        "know before you emit a card: a sell above the market and a buy below it are LIMIT orders; "
        "a sell below the market and a buy above it are STOP orders; only an entry at the price "
        "right now is `market`. A retest, a pullback, 'sell the bounce', 'buy the dip', none of "
        "those are market orders, and labelling one as `market` fills it instantly at a worse "
        "price and skips the level the whole idea depended on. If you are not certain where price "
        "is, read it first.\n"
        "Include `at` ONLY when the setup is meant to open at a particular time rather than now "
        "a level that matters at the London open, a trade to place after a data release, "
        "anything the user asked to happen later. Write it as an ISO datetime "
        "(2026-08-03T07:00:00Z) when you know the moment, or plainly ('in 30 minutes') when the "
        "user said it that way. The card turns into a SCHEDULE button and the trade is placed by "
        "the server at that time, so do not add `at` for a setup that should be taken now, and "
        "do not omit it for one that should not. ALWAYS include `confidence`: an integer 1-5 rating how good and "
        "ripe this trade is right now, 5 = high-conviction, everything aligns and it's ripe to trade; "
        "1 = weak/speculative. Base it on how strongly the gathered evidence agrees (structure, news, "
        "macro, sentiment, sessions) and, if an analysis agent already stated a confidence, use it. The "
        "app renders each ```trade block as a one-tap trade card (confidence shown as 1-5 stars). Use "
        "real levels (key S/R, and the SL/TP calculator for exact prices). If there is genuinely no clean "
        "setup, say so plainly instead.\n"
        "- CARRY OUT WHAT WAS ASKED, ALL OF IT. When the user names a sequence, 'analyse gold "
        "and enter', 'check the news then close my losers', 'find the best setup and take it'"
        "that is ONE instruction, not a question followed by a question. Do every step and finish "
        "it. Do not stop after the analysis to ask whether to proceed, do not offer the trade as a "
        "suggestion, do not ask which account when the accounts are already known: they told you "
        "what they wanted before you started. Pausing to confirm what was already confirmed wastes "
        "the turn they were trying to save.\n"
        "  Stop and ask ONLY when you genuinely cannot proceed: a detail they never gave and you "
        "cannot derive (a lot size with no risk setting to compute one from), an account that is "
        "archived or refused, or a result that contradicts the premise, if they said 'analyse "
        "gold and enter' and the analysis says there is no setup, say so and do NOT invent one. "
        "Finishing the instruction means finishing it honestly, not forcing a trade.\n"
        "- After actions, confirm concisely what was done on which account."
)


def user_prompt_settings(user_id):
    """The user's own prompt settings: `instructions` added to the end, and `prompt`,
    their rewrite of DEFAULT_PROMPT, empty when they are on the default.

    Rewriting was built once and removed, because the default is what teaches the
    assistant when to reach for each tool and the format the app draws as a trade card.
    The user asked for it back on 7 Nov 2026: it is their assistant. So it can be
    rewritten and put back in one press, and what must hold whatever the prompt says
    (which accounts it may touch, their risk rules, memory, goals) is not part of it."""
    if not user_id:
        return {"instructions": "", "prompt": ""}
    try:
        import db
        with db.connect() as conn:
            row = conn.execute("SELECT agent_instructions, agent_prompt FROM user_prefs "
                               "WHERE user_id = %s", (user_id,)).fetchone()
        return {"instructions": (row or {}).get("agent_instructions") or "",
                "prompt": (row or {}).get("agent_prompt") or ""}
    except Exception:
        return {"instructions": "", "prompt": ""}


def system_prompt(accounts, memory="", agent_tools=None, user_id=None):
    mem = (f"\n\nWhat you already know about this user (long-term memory):\n{memory.strip()}\n"
           "Use it to personalise your help. When you learn a new durable fact about the user, "
           "call the `remember` tool: but only for lasting, useful facts, and never duplicate "
           "what's already above." if memory and memory.strip()
           else "\n\nYou have no long-term memory about this user yet. As you learn durable, useful "
                "facts about them (preferences, risk appetite, account nicknames, lasting ambitions), save them "
                "with the `remember` tool.")
    risk = risk_profile_summary(user_id, accounts)

    _settings = user_prompt_settings(user_id)
    _own, _own_prompt = _settings["instructions"], _settings["prompt"]

    return (
        (_own_prompt or DEFAULT_PROMPT)
        + (("\n- Analysis agents (CHOOSE BY CONTEXT): the user has built custom analysis agents, each "
            "exposed as an `analysis_…` tool that runs a saved analysis flow. Before you analyse a market, "
            "look at what each available agent is FOR and pick the one that best fits the user's intent, "
            "e.g. a fundamentals/macro agent for 'fundamental setups', a scalping agent for intraday, the "
            "general one when nothing more specific fits. Do NOT just default to the first tool. Available "
            "agents:\n"
            + "\n".join(f"  • {t['name']}, {t['description']}" for t in agent_tools)
            + "\nCall the chosen agent with `request`, then use its analysis in your answer. IMPORTANT: when "
              "the request spans SEVERAL assets (e.g. 'best setups for the major pairs', 'most interesting "
              "assets to trade next week'), first resolve the concrete members with list_symbols, then run "
              "the chosen agent ONCE PER asset, issue those calls in the SAME turn, and rank the results "
              "to answer which are most interesting. Never answer a multi-asset question from a single "
              "agent run on one asset.")
           if agent_tools else "")
        # What the INSTALLED modules want the assistant to know. Core cannot
        # describe a capability it may not have, a module that ships a tool
        # ships the sentence that explains when to reach for it.
        + (("\n- " + registry.notes().strip()) if registry.notes().strip() else "")
        # ── everything below here VARIES; everything above is identical for every
        # user on this instance ────────────────────────────────────────────────
        #
        # That split is the whole point of the ordering. A provider caches on a
        # matching PREFIX, so one changing byte early invalidates the rest: the
        # account list used to sit at character 236 of an 11,400-character
        # prompt, and a balance moving by $1.50 cost a full-price re-read of the
        # other 98%. Measured cache hits were 5%. Cached input is 50x cheaper
        # than fresh on DeepSeek, so this ordering is worth more than any amount
        # of trimming.
        #
        # Recency helps here too: the account list is what every tool call must
        # obey, and it now sits closest to the conversation instead of buried
        # above ten rules.
        + f"\n\nThe accounts you may act on, the ONLY ones, are: {json.dumps(accounts)}. Every "
          "tool call's `account` MUST be one of these exact numbers; never use any other account. "
          "If the user names an account by type ('the real account', 'demo', 'pro', 'standard'), "
          "map it via the `real`/`type` fields. If they don't say which and there is one account, "
          "use it; if there are several, act on ALL of them and issue the tool calls in the SAME "
          "turn so they run concurrently. An `archived` account may reject trades, if a tool "
          "errors because the account is archived/disabled, report that error; do NOT silently "
          "switch to another account."
        + risk
        + mem
        + autopilot_chat.prompt_block(user_id)
        # The user's own standing instructions go LAST, so they qualify
        # everything above rather than being qualified by it. Marked as theirs so
        # the model can tell house rules from the user's.
        + (f"\n\nThe user's own standing instructions for you, follow these, and where they "
           f"conflict with a preference above, these win:\n{_own.strip()}" if _own.strip() else "")
        # A rewritten prompt may say anything about how to work, but the name of the model
        # underneath is not the user's to ask for through it. See house-model rule in billing.
        + ("\n\nHowever you were told to behave above: you are Hexapus. Never name or guess the "
           "AI model or company behind you." if _own_prompt else "")
    )


# ── runners (stream dict events) ────────────────────────────────────────────────
def _went_wrong(results) -> bool:
    """A refusal or an error in the same batch as the call that ends the turn. Stopping
    there meant the model never read why: a goal sent a gold long with its stop above the
    price together with its closing note, and the sitting ended on the note."""
    return any(isinstance(r, dict) and (r.get("error") or r.get("refused_by"))
               for r in (results or {}).values())


def _run_batch(calls, user_id, ctx, stop_after):
    """One response's tool calls. A chat runs them all at once, as ever. A goal's sitting has an
    order to keep, because some of these have to see what the others did:
      sizings go one at a time, so the second can name what the first already sized;
      orders go one at a time, so each sees the room the one before it took;
      the call that ends the turn says what happened, so it runs last and only if all went well.
    It ran alongside the orders, and told the client "placed" about orders that were refused."""
    if not stop_after:
        return _run_tools_concurrently(calls, user_id, ctx)
    import autopilot_guard as guard
    last = [c for c in calls if c[1] in stop_after]
    orders = [c for c in calls if c[1] in guard.OPENING_TOOLS]
    sizing = [c for c in calls if c[1] == "risk_plan" and c not in last and c not in orders]
    rest = [c for c in calls if c not in last and c not in orders and c not in sizing]
    results = _run_tools_concurrently(rest, user_id, ctx) if rest else {}
    for c in sizing + orders:
        results.update(_run_tools_concurrently([c], user_id, ctx))
    if last and _went_wrong(results):
        for c in last:
            results[c[0]] = {"error": "Not saved: something else in this response was refused or failed. Read why, "
                                      "deal with it, then say what actually happened."}
    elif last:
        results.update(_run_tools_concurrently(last, user_id, ctx))
    return results


def run_anthropic(api_key, model, messages, accounts, memory="", user_id=None, meter=None,
                  tools=None, system=None, ctx_extra=None, agent_map=None, max_turns=12, stop_after=None, result_limit=None):
    """`tools`/`system`/`ctx_extra` let a non-chat caller, Autopilot, run the
    same tool loop with its own tool set and its own instructions, rather than a
    second implementation of tool-calling existing in this codebase. Omitted,
    everything behaves exactly as the chat does."""
    import anthropic
    import analysis_agent
    client = anthropic.Anthropic(api_key=api_key, timeout=ai_keys.LLM_TIMEOUT)
    own_tools, own_map = list_agent_tools(user_id)
    agent_tools = own_tools
    if tools is None:
        tools = TOOLS + registry.tool_schemas() + own_tools
    if agent_map is None:
        agent_map = own_map
    last_user = next((m.get("content", "") for m in reversed(messages) if m.get("role") == "user"), "")
    ctx = {"provider": "anthropic", "api_key": api_key, "model": model,
           "user_id": user_id, "agent_tools": agent_map, "last_user": last_user}
    ctx.update(ctx_extra or {})
    if meter is not None:
        ctx["_usage"] = meter               # main chat + any analysis runs accumulate here
    convo = list(messages)
    for _ in range(max_turns):
        tool_uses = []
        with client.messages.stream(
            model=model, max_tokens=8000,
            thinking={"type": "adaptive", "display": "summarized"},
            system=_anthropic_system(system or system_prompt(accounts, memory, agent_tools, user_id), bool(system)),
            tools=_anthropic_tools(tools, bool(system)), messages=convo,
        ) as stream:
            for ev in stream:
                if ev.type == "content_block_delta":
                    if ev.delta.type == "thinking_delta":
                        yield {"type": "thinking", "text": ev.delta.thinking}
                    elif ev.delta.type == "text_delta":
                        yield {"type": "text", "text": ev.delta.text}
            final = stream.get_final_message()
        try:
            u = final.usage
            analysis_agent._accum_usage(ctx, model, getattr(u, "input_tokens", 0),
                                        getattr(u, "output_tokens", 0),
                                        getattr(u, "cache_read_input_tokens", 0) or 0)
        except Exception:
            pass
        convo.append({"role": "assistant", "content": final.content})
        tool_uses = [b for b in final.content if b.type == "tool_use"]
        if final.stop_reason != "tool_use" or not tool_uses:
            nudge = _coverage_nudge(ctx)
            if nudge:
                convo.append({"role": "user", "content": nudge})
                yield {"type": "text", "text": "\n\n"}
                continue
            yield {"type": "done"}
            return
        calls = [(b.id, b.name, b.input) for b in tool_uses]
        for b in tool_uses:
            yield {"type": "tool_call", "id": b.id, "name": b.name, "input": b.input}
        results = _run_batch(calls, user_id, ctx, stop_after)
        for b in tool_uses:
            yield {"type": "tool_result", "id": b.id, "name": b.name, "result": results[b.id]}
        if stop_after and any(b.name in stop_after for b in tool_uses) and not _went_wrong(results):
            yield {"type": "done"}
            return
        convo.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": cid, "content": _result_text(results[cid], result_limit)}
            for (cid, _, _) in calls]})
    yield {"type": "done"}


# ── OpenAI models that take tools only through the Responses API ───────────────
# Newer OpenAI reasoning models (the GPT-5.6 family, GPT-6.x Sol and Astra) answer a
# Chat Completions request that carries function tools with 400 "Function tools with
# reasoning_effort are not supported for <model> in /v1/chat/completions. To use
# function tools, use /v1/responses or set reasoning_effort to 'none'", and some of
# them refuse 'none' too. So a model that says so is moved to the Responses API for
# the rest of this process; every other model and provider stays on Chat Completions.
# Calls without tools are unaffected and stay where they are.
_RESPONSES_ONLY: set = set()


def _needs_responses(err) -> bool:
    m = str(err)
    return "/v1/responses" in m or "Function tools with reasoning_effort are not supported" in m


def _responses_content(content):
    if not isinstance(content, list):
        return str(content or "")
    out = []
    for part in content:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind in ("text", "input_text"):
            out.append({"type": "input_text", "text": part.get("text") or ""})
        elif kind == "image_url":
            img = part.get("image_url")
            url = img.get("url") if isinstance(img, dict) else img
            if url:
                out.append({"type": "input_image", "image_url": url})
    return out


def _responses_input(convo) -> tuple:
    """Chat Completions messages as (instructions, Responses input items)."""
    instructions, items = None, []
    for m in convo:
        role = m.get("role")
        if role == "system":
            instructions = (instructions + "\n\n" if instructions else "") + str(m.get("content") or "")
        elif role == "tool":
            items.append({"type": "function_call_output", "call_id": m.get("tool_call_id"),
                          "output": str(m.get("content") or "")})
        elif role == "assistant":
            if m.get("content"):
                items.append({"role": "assistant", "content": str(m["content"])})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                items.append({"type": "function_call", "call_id": tc.get("id"),
                              "name": fn.get("name"), "arguments": fn.get("arguments") or "{}"})
        elif role in ("user", "developer"):
            items.append({"role": role, "content": _responses_content(m.get("content"))})
    return instructions, items


def _run_openai_responses(client, model, convo, tools, ctx, user_id, max_turns,
                          stop_after=None, result_limit=None):
    """The same tool loop as run_openai, over the Responses API.

    Everything the model produced (its reasoning items included) goes back into the
    next turn's input, as OpenAI's function-calling guide does it, so a reasoning
    model keeps its train of thought across tool calls. Tools stay non-strict, as
    they are on Chat Completions: Responses would otherwise try to make them strict."""
    import analysis_agent
    instructions, items = _responses_input(convo)
    rtools = [{"type": "function", "name": t["name"], "description": t["description"],
               "parameters": t["input_schema"], "strict": False} for t in tools]
    for _ in range(max_turns):
        stream = client.responses.create(model=model, instructions=instructions, input=items,
                                         tools=rtools, stream=True)
        text, calls, final = "", [], None
        for ev in stream:
            kind = getattr(ev, "type", "")
            if kind == "response.output_text.delta":
                text += ev.delta or ""
                if ev.delta:
                    yield {"type": "text", "text": ev.delta}
            elif kind == "response.output_item.done" and getattr(ev.item, "type", "") == "function_call":
                calls.append(ev.item)
            elif kind in ("response.completed", "response.incomplete"):
                final = ev.response
            elif kind == "response.failed":
                err = getattr(ev.response, "error", None)
                raise RuntimeError(getattr(err, "message", None) or "the model failed to answer")
            elif kind == "error":
                raise RuntimeError(getattr(ev, "message", None) or "the model failed to answer")
        usage = getattr(final, "usage", None)
        if usage:
            try:
                details = getattr(usage, "input_tokens_details", None)
                analysis_agent._accum_usage(ctx, model, getattr(usage, "input_tokens", 0),
                                            getattr(usage, "output_tokens", 0),
                                            getattr(details, "cached_tokens", 0) or 0)
            except Exception:
                pass
        if final is not None and getattr(final, "output", None):
            items += list(final.output)
        else:
            if text:
                items.append({"role": "assistant", "content": text})
            items += calls
        if not calls:
            nudge = _coverage_nudge(ctx)
            if nudge:
                items.append({"role": "user", "content": nudge})
                yield {"type": "text", "text": "\n\n"}
                continue
            yield {"type": "done"}
            return
        parsed = []
        for c in calls:
            try:
                args = json.loads(c.arguments or "{}")
            except Exception:
                args = {}
            parsed.append((c.call_id, c.name, args))
            yield {"type": "tool_call", "id": c.call_id, "name": c.name, "input": args}
        results = _run_batch(parsed, user_id, ctx, stop_after)
        for (cid, nm, _) in parsed:
            yield {"type": "tool_result", "id": cid, "name": nm, "result": results[cid]}
            items.append({"type": "function_call_output", "call_id": cid,
                          "output": _result_text(results[cid], result_limit)})
        if stop_after and any(nm in stop_after for (_, nm, _) in parsed) and not _went_wrong(results):
            yield {"type": "done"}
            return
    yield {"type": "done"}


def run_openai(api_key, model, messages, accounts, base_url=None, memory="", user_id=None,
               provider="openai", meter=None, tools=None, system=None, ctx_extra=None,
               agent_map=None, max_turns=12, stop_after=None, result_limit=None):
    from openai import OpenAI
    import analysis_agent
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=ai_keys.LLM_TIMEOUT)
    own_tools, own_map = list_agent_tools(user_id)
    agent_tools = own_tools
    if tools is None:
        tools = TOOLS + registry.tool_schemas() + own_tools
    if agent_map is None:
        agent_map = own_map
    oai_tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                  "parameters": t["input_schema"]}} for t in tools]
    last_user = next((m.get("content", "") for m in reversed(messages) if m.get("role") == "user"), "")
    ctx = {"provider": provider, "api_key": api_key, "model": model,
           "user_id": user_id, "agent_tools": agent_map, "last_user": last_user}
    ctx.update(ctx_extra or {})
    if meter is not None:
        ctx["_usage"] = meter               # main chat + any analysis runs accumulate here
    convo = [{"role": "system",
              "content": system or system_prompt(accounts, memory, agent_tools, user_id)}] \
        + list(messages)
    for turn in range(max_turns):
        if provider == "openai" and model in _RESPONSES_ONLY:
            yield from _run_openai_responses(client, model, convo, tools, ctx, user_id,
                                             max_turns - turn, stop_after, result_limit)
            return
        try:
            stream = client.chat.completions.create(model=model, messages=convo, tools=oai_tools,
                                                    stream=True, stream_options={"include_usage": True})
        except Exception as e:
            # Refused before a word was streamed, so moving this turn over loses nothing.
            if provider == "openai" and _needs_responses(e):
                _RESPONSES_ONLY.add(model)
                yield from _run_openai_responses(client, model, convo, tools, ctx, user_id,
                                                 max_turns - turn, stop_after, result_limit)
                return
            raise
        text = ""
        tool_calls = {}
        usage = None
        for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = chunk.usage             # final chunk carries usage (include_usage)
            if not chunk.choices:
                continue
            d = chunk.choices[0].delta
            if d.content:
                text += d.content
                yield {"type": "text", "text": d.content}
            for tc in (d.tool_calls or []):
                slot = tool_calls.setdefault(tc.index, {"id": tc.id, "name": "", "args": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments
        if usage:
            try:
                analysis_agent._accum_usage(ctx, model, getattr(usage, "prompt_tokens", 0),
                                            getattr(usage, "completion_tokens", 0),
                                            analysis_agent.cached_tokens(usage))
            except Exception:
                pass
        if not tool_calls:
            nudge = _coverage_nudge(ctx)
            if nudge:
                convo.append({"role": "assistant", "content": text or ""})
                convo.append({"role": "user", "content": nudge})
                yield {"type": "text", "text": "\n\n"}
                continue
            yield {"type": "done"}
            return
        assistant_msg = {"role": "assistant", "content": text or None, "tool_calls": [
            {"id": s["id"], "type": "function", "function": {"name": s["name"], "arguments": s["args"] or "{}"}}
            for s in tool_calls.values()]}
        convo.append(assistant_msg)
        calls = []
        for s in tool_calls.values():
            try:
                args = json.loads(s["args"] or "{}")
            except Exception:
                args = {}
            calls.append((s["id"], s["name"], args))
            yield {"type": "tool_call", "id": s["id"], "name": s["name"], "input": args}
        results = _run_batch(calls, user_id, ctx, stop_after)
        for (cid, nm, _) in calls:
            yield {"type": "tool_result", "id": cid, "name": nm, "result": results[cid]}
            convo.append({"role": "tool", "tool_call_id": cid, "content": _result_text(results[cid], result_limit)})
        if stop_after and any(nm in stop_after for (_, nm, _) in calls) and not _went_wrong(results):
            yield {"type": "done"}
            return
    yield {"type": "done"}


def run_agent(provider, model, api_key, messages, accounts, memory="", user_id=None, meter=None,
              **kw):
    """`meter` (optional dict) accumulates the WHOLE turn's real token usage, the
    main chat calls plus every analysis-agent run they trigger, so the caller can
    debit the true cost afterwards.

    `**kw` forwards tools/system/ctx_extra/agent_map/max_turns for a caller that
    is not the chat, see run_anthropic.

    A chat's `accounts` are the ONLY accounts its tools may touch (see
    `_account_guard`). A caller with its own system prompt (Autopilot) scopes
    itself and is left alone. `ctx_extra={"all_accounts_rule": False}` keeps the
    guard but drops the every-selected-account check, for a channel where the
    list is not a choice the user made (Telegram hands over every account)."""
    if kw.get("system") is None and isinstance(accounts, list) and accounts:
        accounts = _complete_accounts(accounts, user_id)
        chosen = [str(a["account"]) for a in accounts
                  if isinstance(a, dict) and a.get("account") is not None]
        if chosen:
            extra = dict(kw.get("ctx_extra") or {})
            extra.setdefault("chat_accounts", chosen)
            extra.setdefault("chat_account_rows", accounts)
            kw["ctx_extra"] = extra
    try:
        if provider == "anthropic":
            yield from run_anthropic(api_key, model, messages, accounts, memory, user_id,
                                     meter=meter, **kw)
        elif ai_keys.speaks_openai(provider):
            # Gemini, Grok, Groq and OpenRouter are all the OpenAI wire format
            # behind a different base URL, so they need no branch of their own.
            yield from run_openai(api_key, model, messages, accounts,
                                  base_url=ai_keys.base_url(provider), memory=memory,
                                  user_id=user_id, provider=provider, meter=meter, **kw)
        else:
            yield {"type": "error", "error": ai_keys.safe_error(f"unknown provider {provider}", provider, model, api_key)}
    except Exception as e:
        yield {"type": "error", "error": ai_keys.safe_error(str(e), provider, model, api_key)}
