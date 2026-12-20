"""The default analysis agent is built from the nodes this installation can run, and a
flow never stops at a node whose module is missing."""
import json
import unittest
from unittest import mock

import analysis_agent
import default_agents

TPL = json.loads(default_agents.TEMPLATE.read_text())
ALL_MODULE_KINDS = {"news", "economic-calendar", "fed-watch", "sentiment-volume",
                    "truth-social", "indicators", "central-banks", "economic-state"}


def _installed(kinds):
    """Pretend exactly these module node kinds are loaded."""
    real = analysis_agent.available
    return mock.patch.object(analysis_agent, "available",
                             side_effect=lambda k: k in kinds or (real(k) and k not in ALL_MODULE_KINDS))


def _chain(flow):
    """The node kinds in walk order from the trigger."""
    nxt = {e["source"]: e["target"] for e in flow["edges"]}
    kinds = {n["id"]: default_agents._kind(n) for n in flow["nodes"]}
    cur = next(n["id"] for n in flow["nodes"] if default_agents._kind(n) == "trigger-agent-call")
    out = [kinds[cur]]
    while cur in nxt:
        cur = nxt[cur]
        out.append(kinds[cur])
    return out


class Template(unittest.TestCase):
    def test_has_indicators_and_central_banks_in_place(self):
        chain = _chain(TPL["flow"])
        self.assertEqual(chain.index("indicators"), chain.index("market-data") + 1)
        self.assertEqual(chain.index("central-banks"), chain.index("fed-watch") + 1)
        self.assertEqual(chain.index("economic-state"), chain.index("central-banks") + 1)
        self.assertEqual(chain[-1], "respond")


class Fit(unittest.TestCase):
    def test_everything_installed_keeps_every_node(self):
        with _installed(ALL_MODULE_KINDS):
            flow = default_agents.fit(TPL["flow"])
        self.assertEqual(len(flow["nodes"]), len(TPL["flow"]["nodes"]))

    def test_missing_modules_are_left_out_and_the_chain_joined(self):
        with _installed(ALL_MODULE_KINDS - {"indicators", "central-banks", "news"}):
            flow = default_agents.fit(TPL["flow"])
        self.assertEqual(_chain(flow), ["trigger-agent-call", "market-data", "economic-calendar",
                                        "fed-watch", "economic-state", "sentiment-volume", "truth-social",
                                        "respond"])
        ids = {n["id"] for n in flow["nodes"]}
        for e in flow["edges"]:
            self.assertIn(e["source"], ids)
            self.assertIn(e["target"], ids)

    def test_no_modules_at_all_still_reaches_respond(self):
        with _installed(set()):
            flow = default_agents.fit(TPL["flow"])
        self.assertEqual(_chain(flow), ["trigger-agent-call", "market-data", "respond"])


class AddMissing(unittest.TestCase):
    def _old_agent(self):
        """A default agent as seeded before: the first template's chain."""
        with _installed(ALL_MODULE_KINDS - {"indicators", "central-banks"}):
            return default_agents.fit(TPL["flow"])

    def test_old_agent_gains_both_nodes_in_place(self):
        flow = self._old_agent()
        with _installed(ALL_MODULE_KINDS):
            new, added, offered = default_agents.add_missing(flow, TPL, None)
        self.assertEqual(sorted(added), ["central-banks", "indicators"])
        chain = _chain(new)
        self.assertEqual(chain.index("indicators"), chain.index("market-data") + 1)
        self.assertEqual(chain.index("central-banks"), chain.index("fed-watch") + 1)
        self.assertEqual(chain[-1], "respond")
        ys = [n["position"]["y"] for n in new["nodes"]]
        self.assertEqual(len(ys), len(set(ys)), "nodes were left on top of each other")
        self.assertIn("indicators", offered)

    def test_economic_state_arrives_after_central_banks(self):
        with _installed(ALL_MODULE_KINDS - {"economic-state"}):
            flow = default_agents.fit(TPL["flow"])
            offered = [default_agents._kind(n) for n in flow["nodes"]
                       if not default_agents.analysis_agent_core(default_agents._kind(n))]
        with _installed(ALL_MODULE_KINDS):
            new, added, _ = default_agents.add_missing(flow, TPL, offered)
        self.assertEqual(added, ["economic-state"])
        chain = _chain(new)
        self.assertEqual(chain.index("economic-state"), chain.index("central-banks") + 1)
        self.assertEqual(chain[-1], "respond")

    def test_only_what_is_installed_is_added(self):
        with _installed(ALL_MODULE_KINDS - {"central-banks"}):
            new, added, _ = default_agents.add_missing(self._old_agent(), TPL, None)
        self.assertEqual(added, ["indicators"])
        self.assertNotIn("central-banks", _chain(new))

    def test_a_node_the_owner_deleted_is_not_put_back(self):
        flow = self._old_agent()
        with _installed(ALL_MODULE_KINDS):
            new, _, offered = default_agents.add_missing(flow, TPL, None)
            # the owner deletes the indicators node
            gone = next(n["id"] for n in new["nodes"] if default_agents._kind(n) == "indicators")
            with _installed(ALL_MODULE_KINDS - {"indicators"}):
                new = default_agents.fit(new)
            self.assertNotIn(gone, {n["id"] for n in new["nodes"]})
            again, added, _ = default_agents.add_missing(new, TPL, offered)
        self.assertEqual(added, [])
        self.assertNotIn("indicators", _chain(again))

    def test_a_new_agent_missing_a_module_gets_it_when_it_arrives(self):
        with _installed(ALL_MODULE_KINDS - {"central-banks"}):
            flow = default_agents.fit(TPL["flow"])
            offered = [default_agents._kind(n) for n in flow["nodes"]
                       if not default_agents.analysis_agent_core(default_agents._kind(n))]
        with _installed(ALL_MODULE_KINDS):
            new, added, _ = default_agents.add_missing(flow, TPL, offered)
        self.assertEqual(added, ["central-banks"])


class RunSkipsMissingNodes(unittest.TestCase):
    def test_walk_goes_past_a_node_whose_module_is_gone(self):
        flow = {"nodes": [
            {"id": "t", "data": {"kind": "trigger-agent-call", "values": {}}},
            {"id": "x", "data": {"kind": "not-installed-module", "values": {"text": "x"}}},
            {"id": "r", "data": {"kind": "respond", "values": {"text": "sum up"}}}],
            "edges": [{"source": "t", "target": "x"}, {"source": "x", "target": "r"}]}
        with mock.patch.object(analysis_agent, "_compose", return_value="done"), \
             mock.patch.object(analysis_agent, "_save_run"):
            res = analysis_agent.run_flow(flow, "gold", {"user_id": None})
        self.assertEqual(res["response"], "done")
        self.assertEqual([s["kind"] for s in res["trace"]], ["trigger-agent-call", "respond"])


if __name__ == "__main__":
    unittest.main()
