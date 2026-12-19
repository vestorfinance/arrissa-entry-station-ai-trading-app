"""The final write-up of an agent reads every node, not just the last few."""
import json
import unittest

import analysis_agent as aa


def _ctx(n, size=200):
    steps = [{"node": "t", "kind": "trigger-agent-call", "result": {"request": "gold"}}]
    steps += [{"node": f"n{i}", "kind": f"kind-{i}", "result": {"value": f"v{i}-" + "x" * size}}
              for i in range(n)]
    return {"request": "gold", "steps": steps, "last": steps[-1]["result"]}


class AllSteps(unittest.TestCase):
    def test_first_nodes_of_a_long_flow_reach_the_write_up(self):
        blob = json.loads(aa._all_steps_json(_ctx(9)))
        self.assertEqual([s["kind"] for s in blob["steps"]], [f"kind-{i}" for i in range(9)])

    def test_too_much_is_shared_out_not_cut_from_the_front(self):
        out = aa._all_steps_json(_ctx(12, size=3000))
        self.assertLessEqual(len(out), aa._COMPOSE_CHARS + 2000)
        for i in range(12):
            self.assertIn(f"v{i}-", out)

    def test_write_up_prompt_carries_the_first_node(self):
        seen = {}
        orig = aa._llm
        aa._llm = lambda ctx, nv, system, user: seen.setdefault("user", user) or "ok"
        try:
            aa._compose({}, {}, "sum up", _ctx(9))
        finally:
            aa._llm = orig
        self.assertIn("v0-", seen["user"])



class PriceNodeLeavesIndicatorsToTheirNode(unittest.TestCase):
    """With an Indicators node in the agent, the price node does not compute the same
    lines first."""

    def _run(self, flow_kinds, typed=""):
        from types import SimpleNamespace
        from unittest import mock
        import market
        ind = SimpleNamespace(MARKET_FIELDS="rsi=14 ...",
                              wants=lambda p: any(k in p for k in ("rsi", "ema_1")),
                              for_market=mock.Mock(return_value={"with": "indicators"}))
        nodes = {f"n{i}": {"id": f"n{i}", "data": {"kind": k}} for i, k in enumerate(flow_kinds)}
        ctx = {"_flow": {"nodes": nodes, "edges": []}}
        with mock.patch("registry.get", side_effect=lambda name: ind if name == "indicators" else None), \
             mock.patch.object(aa, "available", return_value=True), \
             mock.patch.object(aa, "_params", return_value={"symbol": "XAUUSD", "timeframe": "M15",
                                                             "count": 100, "rsi": "14"}), \
             mock.patch.object(market, "candles", return_value={"plain": "candles"}):
            return aa._n_market("price", {"vars": {}}, ctx, {"api_params": typed})

    def test_agent_with_an_indicators_node_gets_plain_candles(self):
        self.assertEqual(self._run(["market-data", "indicators"]), {"plain": "candles"})

    def test_agent_without_one_still_gets_indicators_on_the_candles(self):
        self.assertEqual(self._run(["market-data"]), {"with": "indicators"})

    def test_indicators_typed_on_the_price_node_still_count(self):
        self.assertEqual(self._run(["market-data", "indicators"], typed="symbol=XAUUSD&rsi=14"),
                         {"with": "indicators"})


if __name__ == "__main__":
    unittest.main()
