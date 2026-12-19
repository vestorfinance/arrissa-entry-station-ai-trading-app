"""
Life Tokens is a free module; core only asks the `life` provider. Without it, a goal's tools run
exactly as before; with it, a refusal comes back unrun and a done action is charged and told.

    cd backend && python -m unittest tests.test_life_hooks
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent      # noqa: E402
import registry   # noqa: E402


class FakeLife:
    def __init__(self, refuse=None):
        self.refuse, self.charged = refuse, []

    def action_of(self, tool):
        return {"place_order": "open_trade", "close": "close"}.get(tool)

    def before(self, uid, acct, who, action):
        return self.refuse if action != "close" else None

    def charge(self, uid, acct, who, action, note=None):
        self.charged.append((uid, acct, who, action))
        return {"cost": 5}

    def line(self, res):
        return "This cost 5 life."


CTX = {"goal_id": "g1", "goal_tools": (), "_life_account": "123"}


class Hooks(unittest.TestCase):
    def _run(self, life, name="place_order"):
        ctx = dict(CTX)
        with mock.patch.object(registry, "get", side_effect=lambda n: life if n == "life" else None), \
             mock.patch("autopilot_guard.before", return_value=None), \
             mock.patch("autopilot_guard.after", side_effect=lambda c, n, a, out: out), \
             mock.patch.object(agent, "_execute_tool", return_value={"ok": True}) as ran:
            out = agent.execute_tool(name, {}, "u1", ctx)
        return out, ran

    def test_no_module_changes_nothing(self):
        out, ran = self._run(None)
        self.assertEqual(out, {"ok": True})
        ran.assert_called_once()

    def test_refused_is_not_run(self):
        life = FakeLife(refuse="Not done: today's life is spent.")
        out, ran = self._run(life)
        ran.assert_not_called()
        self.assertEqual(out["refused_by"], "life")
        self.assertEqual(life.charged, [])

    def test_done_is_charged_and_told(self):
        life = FakeLife()
        out, ran = self._run(life)
        self.assertEqual(out["life"], "This cost 5 life.")
        self.assertEqual(life.charged, [("u1", "123", "autopilot", "open_trade")])

    def test_close_never_refused(self):
        life = FakeLife(refuse="no")
        out, ran = self._run(life, "close")
        ran.assert_called_once()
        self.assertTrue(out["ok"])

    def test_untracked_tool_untouched(self):
        life = FakeLife(refuse="no")
        out, ran = self._run(life, "account_stats")
        self.assertEqual(out, {"ok": True})
        self.assertEqual(life.charged, [])


if __name__ == "__main__":
    unittest.main()
