"""The Model Context Protocol, spoken over one HTTP endpoint.

Everything this app can do already goes through one dispatcher,
`agent.execute_tool`. The assistant calls it, the analysis nodes call it, the
Trading Actions node calls it. This is one more caller of the same thing, which
is the whole reason it belongs in this codebase rather than in a separate
program: there is no second implementation of placing an order, and nothing new
to keep in step when a tool changes.

MCP is JSON-RPC 2.0. The subset a client actually uses is five methods, so they
are implemented directly rather than by adding an SDK, a package to help us
talk to ourselves would be a dependency to keep current for no gain.

Auth is an EntryStation API key. Keys are already stored hashed for the REST
API, so this introduces no new secret and nothing new to store. Every call runs
inside `user_session.as_user`, so a client sees exactly one user's accounts.
"""
from fastapi import APIRouter, Header, HTTPException, Query, Request

router = APIRouter(prefix="/api/v1", tags=["mcp"])

PROTOCOL = "2024-11-05"
SERVER = {"name": "entrystation", "version": "1.1.0"}

# The tools that only READ. Everything else takes an action: it is marked in its
# description so a client that asks before acting has something to act on, and it
# is refused outright on a read-only connection.
#
# An allowlist, on purpose. This used to name the writes, so a tool nobody had
# thought about counted as safe: `schedule_action`, which places a trade later, and
# `calc_basket apply=true` both ran on a "read-only" connection, and so would every
# tool any module adds tomorrow. Now a new tool is an action until someone says
# otherwise, and the mistake that can be made is a harmless one. That includes
# analysis agents, whose flow can trade or send messages and which spend credits.
READS = {
    "list_accounts", "search_symbols", "list_symbols", "symbol_info", "price", "candles",
    "positions", "orders", "account_stats", "history", "closed_trades", "risk_status",
    "calc_sltp", "risk_plan", "auto_sltp", "show_chart", "analyse_chart",
    "list_analysis_agents", "get_analysis_agent", "autopilot_goals", "autopilot_goal",
    "news", "news_impact", "economic_calendar", "fedwatch", "bond_yields", "sentiment",
    "truth_posts", "central_banks", "indicators", "sessions", "economic_state",
}


def _user(request: Request, authorization: str, api_key: str) -> dict:
    """Whose instance this is. Bearer header or ?api_key=, either is fine."""
    key = (api_key or "").strip()
    if not key and authorization:
        parts = authorization.split(" ", 1)
        key = parts[1].strip() if len(parts) == 2 and parts[0].lower() == "bearer" else ""
    if not key:
        raise HTTPException(401, "Send an EntryStation API key: Authorization: Bearer <key>")
    import trading_api
    return trading_api.api_user(key)


def _tools(read_only: bool, user_id=None) -> list:
    """Every tool this user's assistant has, in MCP's shape: the core tools, whatever
    the installed modules registered, and their own analysis agents.

    Read at call time, not hard-coded, so a module the user has not bought
    contributes nothing, and one they install later, or an agent they build, appears
    without this file knowing it exists."""
    import agent as chat_agent
    import registry

    have = list(chat_agent.TOOLS) + list(registry.tool_schemas())
    if user_id:
        have += list(chat_agent.list_agent_tools(user_id)[0])
    out, seen = [], set()
    for t in have:
        name = t.get("name")
        if not name or name in seen:
            continue
        seen.add(name)
        acts = name not in READS
        if read_only and acts:
            continue
        desc = t.get("description") or ""
        if acts:
            desc = "[TAKES ACTION: confirm with the user first] " + desc
        out.append({
            "name": name,
            "description": desc,
            "inputSchema": t.get("input_schema") or t.get("parameters")
                           or {"type": "object", "properties": {}},
        })
    return out


def _run_tool(uid, name, args):
    """One call, as this user. Blocking, so it runs off the event loop: an analysis
    agent can take a minute, and on the loop that minute is the whole app stopped."""
    import agent as chat_agent
    import user_session

    ctx, meter, provider = None, None, None
    amap = chat_agent.list_agent_tools(uid)[1]
    if name in amap:
        # An agent thinks, so it needs a model, and it costs what it costs: the same
        # model choice, the same entitlement and the same charge as the Analysis API.
        # Without this an MCP key would have been a way to run agents for nothing.
        import ai_keys
        import analysis_api
        import billing
        import main
        analysis_api._elite(uid)
        alias = main._user_analysis_model(uid) or billing.DEFAULT_MODEL
        provider, model, key = ai_keys.resolve(uid, alias)
        if not key:
            # The chosen tier has no key behind it, but they may well have their own:
            # whatever this user can actually run, the same way Autopilot finds it.
            import autopilot
            provider, model, key, how = autopilot.pick_model(uid, alias)
            if not key:
                raise HTTPException(402, f"This agent cannot run: {how}")
        meter = {"in": 0, "out": 0, "cache_hit": 0, "calls": 0}
        ctx = {"provider": provider, "api_key": key, "model": model, "user_id": uid,
               "agent_tools": amap, "last_user": "", "_usage": meter,
               "_model_label": alias if ":" not in (alias or "") else None}
    with user_session.as_user(uid):
        out = chat_agent.execute_tool(name, args, user_id=uid, ctx=ctx)
    if meter is not None:
        import billing
        cost = float(meter.get("extra_cost_usd", 0) or 0)
        credits = billing.charge_cost(uid, cost, "mcp-agent", provider=provider) if cost else 0
        if isinstance(out, dict):
            out = {**out, "credits_used": credits}
    return out


def _content(out, uid, base) -> dict:
    """A tool's answer as MCP content. A picture is sent as a picture: the addresses
    the app uses are relative, which mean nothing to software outside it."""
    import json as _json
    import registry

    blocks = []
    if isinstance(out, dict) and str(out.get("url") or "").startswith("/api/v1/visuals/"):
        visuals = registry.get("visuals")
        png = visuals.png_of(uid, out.get("id")) if visuals else None
        out = {k: v for k, v in out.items() if k != "show_it"}
        out["url"] = base + out["url"]
        if png:
            import base64
            blocks.append({"type": "image", "data": base64.b64encode(png).decode(),
                           "mimeType": "image/png"})
    text = out if isinstance(out, str) else _json.dumps(out, default=str)
    res = {"content": [{"type": "text", "text": text}] + blocks}
    if isinstance(out, dict) and out.get("error"):
        res["isError"] = True          # so a client tells the model it did not work
    return res


def _ok(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _err(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


@router.post("/mcp")
async def mcp_endpoint(request: Request,
                       authorization: str = Header(default=""),
                       api_key: str = Query(default=""),
                       read_only: bool = Query(default=False)):
    """One endpoint, JSON-RPC in and out."""
    import anyio

    row = _user(request, authorization, api_key)
    uid = row["user_id"]

    try:
        body = await request.json()
    except Exception:
        return _err(None, -32700, "Parse error")

    # A batch is a list. Rare, but part of the spec, and answering a list with
    # an object is the kind of thing that fails only against the one client that
    # uses it.
    single = not isinstance(body, list)
    calls = [body] if single else body
    replies = []

    for msg in calls:
        if not isinstance(msg, dict):
            replies.append(_err(None, -32600, "Invalid Request"))
            continue
        rid = msg.get("id")
        method = msg.get("method") or ""
        params = msg.get("params") or {}

        if method == "initialize":
            replies.append(_ok(rid, {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER,
            }))
        elif method == "initialized" or method.startswith("notifications/"):
            continue                      # a notification: no id, no reply
        elif method == "ping":
            replies.append(_ok(rid, {}))
        elif method == "tools/list":
            tools = await anyio.to_thread.run_sync(_tools, read_only, uid)
            replies.append(_ok(rid, {"tools": tools}))
        elif method == "tools/call":
            name = params.get("name") or ""
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if read_only and name not in READS:
                replies.append(_ok(rid, {
                    "isError": True,
                    "content": [{"type": "text",
                                 "text": f"{name} takes an action and this connection is "
                                         f"read-only. Remove read_only=true to allow it."}],
                }))
                continue
            try:
                out = await anyio.to_thread.run_sync(_run_tool, uid, name, args)
                replies.append(_ok(rid, _content(out, uid, str(request.base_url).rstrip("/"))))
            except HTTPException as e:
                # A plan or credits refusal, in its own words.
                replies.append(_ok(rid, {"isError": True,
                                         "content": [{"type": "text", "text": str(e.detail)}]}))
            except Exception as e:
                # An error the MODEL can act on, not a transport failure. A tool
                # that refused because an argument was wrong should let the
                # client try again rather than look like the server fell over.
                replies.append(_ok(rid, {
                    "isError": True,
                    "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}],
                }))
        else:
            replies.append(_err(rid, -32601, f"Method not found: {method}"))

    if not replies:
        return {}                          # notifications only
    return replies[0] if single else replies


@router.get("/mcp")
def mcp_probe(authorization: str = Header(default=""), api_key: str = Query(default="")):
    """A GET on the MCP endpoint, answered usefully instead of with 405.

    MCP is JSON-RPC over POST, so anybody testing with a plain curl arrives here
    by GET and gets "Method Not Allowed", which is correct, and tells them
    nothing about what to do instead. This confirms the key works, says what the
    endpoint speaks, and hands over a command that actually runs."""
    import trading_api
    key = (api_key or "").strip()
    if not key and authorization.lower().startswith("bearer "):
        key = authorization.split(" ", 1)[1].strip()
    row = trading_api.api_user(key)    # a bad key still fails here, as it should

    tools = _tools(False, row["user_id"])
    return {
        "server": SERVER, "protocol": PROTOCOL,
        "transport": "JSON-RPC 2.0 over HTTP POST",
        "tools": len(tools),
        "key": "ok",
        "hint": "This endpoint answers POST, not GET. Point an MCP client at this URL, "
                "or try the command below.",
        "try": ("curl -s -X POST '<this url>' -H 'content-type: application/json' "
                "-d '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}'"),
        "read_only": "add &read_only=true to offer only the tools that read",
    }


@router.get("/mcp/health")
def mcp_health(authorization: str = Header(default=""), api_key: str = Query(default="")):
    """What is exposed, and to whom. Authenticated, because the tool list says
    which modules this instance has bought."""
    import trading_api
    key = (api_key or "").strip()
    if not key and authorization.lower().startswith("bearer "):
        key = authorization.split(" ", 1)[1].strip()
    row = trading_api.api_user(key)
    tools = _tools(False, row["user_id"])
    return {
        "server": SERVER, "protocol": PROTOCOL,
        "tools": len(tools),
        "writes": sorted(t["name"] for t in tools if t["name"] not in READS),
        "reads": sorted(t["name"] for t in tools if t["name"] in READS),
    }
