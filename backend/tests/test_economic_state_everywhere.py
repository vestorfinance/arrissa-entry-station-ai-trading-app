"""
The Economic State Engine is known everywhere it is installed, and nowhere it is not.

Paid, so most installs do not have it. Where it is installed the Autopilot reads its facts every sitting
and the daily scan carries them; where it is not, nothing names it.

    cd backend && python -m unittest tests.test_economic_state_everywhere
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import autopilot_brief as brief  # noqa: E402
import registry                  # noqa: E402

DIGEST = {"based_on": "2026-12-18", "for_day": "2026-12-21",
          "pairs": [{"symbol": "EURUSD", "higher_payer_next_12m": "USD", "lead_points": 1.8,
                     "gap_moves_toward": "USD", "gap_move_points": 0.11, "voices_total": 0.001}],
          "read": "lead: which currency should pay more"}


def _installed(yes: bool):
    return mock.patch.object(registry, "has_tool", side_effect=lambda n: yes and n == "economic_state")


class EconomicStateEverywhere(unittest.TestCase):
    def setUp(self):
        brief._cache.clear()

    def test_the_brief_reads_facts_and_lists_it(self):
        calls = []

        def tool(name, args, uid):
            calls.append((name, args))
            return DIGEST if name == "economic_state" else {"error": "unknown tool"}
        with _installed(True), mock.patch.object(brief, "_tool", side_effect=tool):
            got = brief._optional("u1", ["EURUSDm", "XAUUSDm"])
            rows = brief.source_status({"economic_state": got["economic_state"]})
        self.assertEqual(calls, [("economic_state", {"view": "digest", "symbol": "EURUSDm,XAUUSDm"})])
        self.assertEqual(got["economic_state"]["pairs"][0]["symbol"], "EURUSD")
        self.assertNotIn("call", got["economic_state"]["pairs"][0])
        self.assertIn({"name": "Economic State Engine", "ok": True, "note": None}, rows)

    def test_absent_means_absent(self):
        with _installed(False), mock.patch.object(brief, "_tool") as tool:
            self.assertEqual(brief._optional("u1", ["EURUSD"]), {})
            names = [r["name"] for r in brief.source_status({})]
        tool.assert_not_called()
        self.assertNotIn("Economic State Engine", names)

    def test_the_prompt_names_it_only_when_installed(self):
        with _installed(True):
            on = brief.with_optional("news, the calendar, Fed Watch, yields, positioning", "Fed Watch, yields")
        with _installed(False):
            off = brief.with_optional("news, the calendar, Fed Watch, yields, positioning", "Fed Watch, yields")
        self.assertIn("the economic state behind each major pair", on)
        self.assertNotIn("economic state", off)

    def test_it_is_a_paid_module_everywhere(self):
        import module_licence
        self.assertIn("economic-state", module_licence.KNOWN_PAID)
        script = Path(__file__).resolve().parents[2] / "scripts" / "export-public.py"
        if not script.exists():          # the exporter lives only in the private tree
            return
        src = script.read_text()
        self.assertIn('"economic-state"', src.split("FORBIDDEN_DIRS")[1].split("]")[0])
        self.assertNotIn('"economic-state"', src.split("PUBLIC_MODULES = ")[1].split("]")[0])


if __name__ == "__main__":
    unittest.main()
