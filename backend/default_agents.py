"""The default analysis agent every user is given (templates/master-analysis-agent.json),
built from the nodes this installation can actually run.

A template node whose module is not installed is left out, and the chain is joined
around it: what led into it now leads to what came after it, so the agent never
stops at a gap. When the module arrives later (installed from the Module Store, or
loaded at the next start), its node is added to each user's default agent in the
same place. A node is offered once: someone who deletes it from their agent does
not get it back at the next start.

Core never imports a module. Availability is asked of the engine
(`analysis_agent.available`), which asks the registry.
"""
import json
import threading
from pathlib import Path

import db

TEMPLATE = Path(__file__).parent.parent / "templates" / "master-analysis-agent.json"

# The module nodes the template had before nodes were fitted to what is installed.
# A default agent seeded then holds these (or had them deleted by its owner), so
# they count as already offered and only the newer ones are added.
_FIRST_TEMPLATE_KINDS = ["news", "economic-calendar", "fed-watch", "sentiment-volume",
                         "truth-social"]

_lock = threading.Lock()
_table_ready = False


def _ensure_table():
    """Which module nodes each default agent has already been offered. Kept apart
    from the flow, because the agent builder saves only nodes, edges and cot."""
    global _table_ready
    if _table_ready:
        return
    with db.connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS default_agent_offers (
                            agent_id UUID PRIMARY KEY REFERENCES analysis_agents(id) ON DELETE CASCADE,
                            kinds    TEXT[] NOT NULL DEFAULT '{}',
                            at       TIMESTAMPTZ NOT NULL DEFAULT now())""")
        conn.commit()
    _table_ready = True


def _offered(conn, agent_id):
    row = conn.execute("SELECT kinds FROM default_agent_offers WHERE agent_id = %s",
                       (agent_id,)).fetchone()
    return list(row["kinds"]) if row else None


def _set_offered(conn, agent_id, kinds):
    conn.execute("INSERT INTO default_agent_offers (agent_id, kinds) VALUES (%s, %s) "
                 "ON CONFLICT (agent_id) DO UPDATE SET kinds = EXCLUDED.kinds, at = now()",
                 (agent_id, list(kinds)))


def _template() -> dict:
    return json.loads(TEMPLATE.read_text())


def _kind(node) -> str:
    return (node.get("data") or {}).get("kind") or node.get("type")


def _available(kind) -> bool:
    import analysis_agent
    return analysis_agent.available(kind)


def _is_path(e) -> bool:
    """An edge the walk follows. A `tools` edge is an Octo tentacle, not a path."""
    return e.get("sourceHandle") != "tools"


def fit(flow: dict) -> dict:
    """The flow with every node that cannot run here taken out, and each gap joined:
    every edge into a removed node is wired to every node it led to."""
    nodes = [dict(n) for n in flow.get("nodes") or []]
    edges = [dict(e) for e in flow.get("edges") or []]
    for gone in [n["id"] for n in nodes if not _available(_kind(n))]:
        ins = [e for e in edges if e.get("target") == gone and _is_path(e)]
        outs = [e for e in edges if e.get("source") == gone and _is_path(e)]
        edges = [e for e in edges if gone not in (e.get("source"), e.get("target"))]
        have = {(e.get("source"), e.get("sourceHandle"), e.get("target")) for e in edges}
        for i in ins:
            for o in outs:
                key = (i["source"], i.get("sourceHandle"), o["target"])
                if key in have or i["source"] == o["target"]:
                    continue
                have.add(key)
                joined = {"id": f"e_{i['source']}_{o['target']}", "source": i["source"],
                          "target": o["target"]}
                if i.get("sourceHandle"):
                    joined["sourceHandle"] = i["sourceHandle"]
                if o.get("targetHandle"):
                    joined["targetHandle"] = o["targetHandle"]
                edges.append(joined)
        nodes = [n for n in nodes if n["id"] != gone]
    return {**flow, "nodes": nodes, "edges": edges}


def analysis_agent_core(kind) -> bool:
    import analysis_agent
    return kind in analysis_agent._CORE_KINDS or kind in analysis_agent._DATA


def seed(user_id) -> None:
    """Give a user the default agent if they do not have it yet, fitted to what is
    installed. Runs on registration."""
    from psycopg.types.json import Json
    try:
        _ensure_table()
        tpl = _template()
        flow = fit(tpl["flow"])
        with db.connect() as conn:
            if conn.execute("SELECT 1 FROM analysis_agents WHERE user_id = %s AND name = %s",
                            (user_id, tpl["name"])).fetchone():
                return
            row = conn.execute(
                "INSERT INTO analysis_agents (user_id, name, description, status, flow) "
                "VALUES (%s, %s, %s, 'active', %s) RETURNING id",
                (user_id, tpl["name"], tpl.get("description", ""), Json(flow))).fetchone()
            _set_offered(conn, row["id"], [_kind(n) for n in flow["nodes"]
                                           if not analysis_agent_core(_kind(n))])
            conn.commit()
    except Exception as e:
        print(f"[default-agents] could not seed user {user_id}: {e!r}", flush=True)


def _template_neighbours(tpl_flow: dict, nid: str):
    """The template nodes before and after `nid` along its single chain."""
    ids = [n["id"] for n in tpl_flow["nodes"]]
    before, after = [], []
    prev = {e["target"]: e["source"] for e in tpl_flow["edges"] if _is_path(e)}
    nxt = {e["source"]: e["target"] for e in tpl_flow["edges"] if _is_path(e)}
    cur = nid
    while cur in prev and len(before) < len(ids):
        cur = prev[cur]
        before.append(cur)
    cur = nid
    while cur in nxt and len(after) < len(ids):
        cur = nxt[cur]
        after.append(cur)
    return before, after


def add_missing(flow: dict, tpl: dict, offered=None) -> tuple[dict, list, list]:
    """Splice into a user's default agent the template's module nodes that can run
    here and were never offered to it. `offered` None means an agent from before
    offers were kept. Returns (flow, kinds added, kinds offered so far)."""
    flow = json.loads(json.dumps(flow or {}))
    flow.setdefault("nodes", [])
    flow.setdefault("edges", [])
    offered = list(_FIRST_TEMPLATE_KINDS if offered is None else offered)
    added = []
    tpl_flow = tpl["flow"]
    for tnode in tpl_flow["nodes"]:
        kind = _kind(tnode)
        if analysis_agent_core(kind) or kind in offered or not _available(kind):
            continue
        ids = {n["id"] for n in flow["nodes"]}
        if tnode["id"] in ids or any(_kind(n) == kind for n in flow["nodes"]):
            offered.append(kind)
            continue
        before, after = _template_neighbours(tpl_flow, tnode["id"])
        anchor = next((b for b in before if b in ids), None)
        if anchor is None:
            continue          # the chain it belongs in is gone: nowhere sensible to put it
        node = json.loads(json.dumps(tnode))
        a = next(n for n in flow["nodes"] if n["id"] == anchor)
        ax, ay = (a.get("position") or {}).get("x", 300), (a.get("position") or {}).get("y", 0)
        # Room for it directly under the node it follows: everything lower moves down.
        for n in flow["nodes"]:
            pos = n.get("position") or {}
            if pos.get("y", 0) > ay:
                n["position"] = {**pos, "y": pos.get("y", 0) + 150}
        node["position"] = {"x": ax, "y": ay + 150}
        # Rewire: the anchor's onward edges now leave from the new node.
        outs = [e for e in flow["edges"] if e.get("source") == anchor and _is_path(e)]
        for e in outs:
            e["source"] = node["id"]
            e["id"] = f"e_{node['id']}_{e.get('target')}"
            e.pop("sourceHandle", None)
        flow["edges"].append({"id": f"e_{anchor}_{node['id']}", "source": anchor,
                              "target": node["id"]})
        flow["nodes"].append(node)
        offered.append(kind)
        added.append(kind)
    return flow, added, offered


def refresh() -> None:
    """Add newly runnable module nodes to every user's default agent. Safe to call
    at every start and after every module load."""
    from psycopg.types.json import Json
    if not _lock.acquire(blocking=False):
        return
    try:
        tpl = _template()
        old_texts = set(tpl.get("previous_respond_texts") or [])
        new_respond = next((n for n in tpl["flow"]["nodes"] if _kind(n) == "respond"), None)
        _ensure_table()
        with db.connect() as conn:
            rows = conn.execute("SELECT id, flow FROM analysis_agents WHERE name = %s",
                                (tpl["name"],)).fetchall()
        for r in rows:
            with db.connect() as conn:
                before = _offered(conn, r["id"])
            new, added, offered = add_missing(r["flow"], tpl, before)
            if added and new_respond:
                # The closing summary is brought up to date only where the owner never
                # changed it, so it mentions what the new nodes gather.
                for n in new["nodes"]:
                    v = (n.get("data") or {}).get("values") or {}
                    if _kind(n) == "respond" and v.get("text") in old_texts:
                        v["text"] = new_respond["data"]["values"]["text"]
            if not added and offered == before:
                continue
            with db.connect() as conn:
                if added:
                    conn.execute("UPDATE analysis_agents SET flow = %s, updated_at = now() "
                                 "WHERE id = %s", (Json(new), r["id"]))
                    conn.execute("UPDATE analysis_agents SET description = %s WHERE id = %s "
                                 "AND description = ANY(%s)",
                                 (tpl.get("description", ""), r["id"],
                                  list(tpl.get("previous_descriptions") or [])))
                _set_offered(conn, r["id"], offered)
                conn.commit()
            if added:
                print(f"[default-agents] agent {r['id']}: added {', '.join(added)}", flush=True)
    except Exception as e:
        print(f"[default-agents] refresh failed: {e!r}", flush=True)
    finally:
        _lock.release()


def refresh_soon() -> None:
    threading.Thread(target=refresh, daemon=True, name="default-agents").start()
