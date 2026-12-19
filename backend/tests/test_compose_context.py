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


if __name__ == "__main__":
    unittest.main()
