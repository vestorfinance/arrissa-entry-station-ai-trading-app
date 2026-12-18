"""Trading Sessions is a module: core names it and reads it only where it is installed, and only
by asking (registry), never by importing it."""
import pathlib
import unittest
from unittest import mock

import autopilot_brief as brief
import continuum
import registry


def _installed(yes: bool):
    return mock.patch.object(registry, "has_tool", side_effect=lambda n: yes and n == "sessions")


class SessionsWhereInstalled(unittest.TestCase):
    def setUp(self):
        brief._cache.clear()

    def test_goals_are_told_of_it_only_when_installed(self):
        import autopilot
        with _installed(True):
            on = brief.with_optional(autopilot.TIER2_SYSTEM, autopilot.INTEL_ANCHOR)
        with _installed(False):
            off = brief.with_optional(autopilot.TIER2_SYSTEM, autopilot.INTEL_ANCHOR)
        self.assertIn("the trading session and how each instrument usually moves in it", on)
        self.assertEqual(off, autopilot.TIER2_SYSTEM)

    def test_the_brief_asks_it_for_the_instruments_on_the_screen(self):
        calls = []

        def tool(name, args, uid):
            calls.append((name, args))
            return {"now": "London session, middle", "rows": [["EURUSDm", 1.4, 0.9, "London-New York overlap"]]}
        with _installed(True), mock.patch.object(brief, "_tool", side_effect=tool):
            got = brief._optional("u1", ["EURUSDm", "XAUUSDm"])
        self.assertEqual(calls, [("sessions", {"view": "digest", "symbols": "EURUSDm,XAUUSDm"})])
        self.assertEqual(got["sessions"]["now"], "London session, middle")

    def test_absent_means_absent(self):
        with _installed(False), mock.patch.object(brief, "_tool") as tool:
            self.assertEqual(brief._optional("u1", ["EURUSD"]), {})
        tool.assert_not_called()

    def test_continuum_is_told_what_the_session_read_means(self):
        self.assertIn("`markets.session`", continuum.SYSTEM)

    def test_core_never_imports_it(self):
        here = pathlib.Path(__file__).resolve().parent.parent
        for f in here.glob("*.py"):
            text = f.read_text()
            self.assertNotIn("import trading_sessions", text, f.name)
            self.assertNotIn("import sessions_engine", text, f.name)


if __name__ == "__main__":
    unittest.main()
