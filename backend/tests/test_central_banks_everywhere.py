"""
Central bank data is known everywhere it is installed, and nowhere it is not.

The Central Banks module is paid, so most installs do not have it. Where it is
installed the Autopilot reads it every sitting, its prompts and the client's
plan name it, the daily scan carries it and the admin panel watches its worker.
Where it is not, none of them mention it: no "Central Banks: not installed" among
a client's feeds, and no prompt promising the model data it cannot have.

    cd backend && python -m unittest tests.test_central_banks_everywhere
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import autopilot_brief as brief  # noqa: E402
import registry                  # noqa: E402

DIGEST = {"next_decisions": [{"bank": "ECB", "decides": "2026-12-17T13:15+00:00", "priced_bp": 25.5}],
          "divergence": [{"symbol": "EURUSD", "carry_bp": -164.0, "divergence_bp": 4.9}],
          "read": "divergence_bp > 0: the base currency's rates are priced to rise faster (pair up)"}


def _installed(yes: bool):
    return mock.patch.object(registry, "has_tool", side_effect=lambda n: yes and n == "central_banks")


class KnownWhereInstalled(unittest.TestCase):
    def setUp(self):
        brief._cache.clear()

    def test_the_prompts_name_it_only_when_installed(self):
        import autopilot
        self.assertIn(autopilot.INTEL_ANCHOR, autopilot.TIER2_SYSTEM)
        with _installed(True):
            on = brief.with_optional(autopilot.TIER2_SYSTEM, autopilot.INTEL_ANCHOR)
            plan = brief.with_optional("news, the calendar, Fed Watch, yields, positioning",
                                       "Fed Watch, yields")
        with _installed(False):
            off = brief.with_optional(autopilot.TIER2_SYSTEM, autopilot.INTEL_ANCHOR)
        self.assertIn("central bank pricing and each pair's rate divergence", on)
        self.assertEqual(off, autopilot.TIER2_SYSTEM)
        self.assertEqual(plan, "news, the calendar, Fed Watch, yields, central bank pricing and "
                               "each pair's rate divergence, positioning")

    def test_the_brief_reads_it_and_lists_it_as_a_source(self):
        calls = []

        def tool(name, args, uid):
            calls.append((name, args))
            return DIGEST if name == "central_banks" else {"error": "unknown tool"}
        with _installed(True), mock.patch.object(brief, "_tool", side_effect=tool):
            got = brief._optional("u1", ["EURUSDm", "XAUUSDm"])
            rows = brief.source_status({"central_banks": got["central_banks"]})
        self.assertEqual(calls, [("central_banks", {"view": "digest", "symbol": "EURUSDm,XAUUSDm"})])
        self.assertEqual(got["central_banks"]["pair_divergence"][0]["symbol"], "EURUSD")
        self.assertIn({"name": "Central Banks", "ok": True, "note": None}, rows)

    def test_absent_means_absent_not_broken(self):
        with _installed(False), mock.patch.object(brief, "_tool") as tool:
            self.assertEqual(brief._optional("u1", ["EURUSD"]), {})
            names = [r["name"] for r in brief.source_status({})]
        tool.assert_not_called()
        self.assertNotIn("Central Banks", names)

    def test_a_stale_worker_says_so(self):
        with _installed(True), mock.patch.object(
                brief, "_tool", return_value={"error": "central bank data is stale: the newest "
                                                       "confirmation is 2.0 h old"}):
            got = brief.central_banks("u1")
        self.assertEqual(got, {"unavailable": "not updating"})

    def test_the_daily_scan_carries_it_when_present(self):
        import daily_scan
        fake = types.SimpleNamespace(digest=mock.Mock(return_value=DIGEST))
        with mock.patch.object(registry, "get",
                               side_effect=lambda n: fake if n == "central_banks" else None):
            out = daily_scan._macro(["EURUSD", "XAUUSD"])
        self.assertEqual(out["central_banks"], DIGEST)
        fake.digest.assert_called_once_with("EURUSD,XAUUSD")
        with mock.patch.object(registry, "get", return_value=None):
            self.assertNotIn("central_banks", daily_scan._macro(["EURUSD"]))

    def test_read_only_mcp_may_call_it(self):
        mcp = Path(__file__).resolve().parents[2] / "modules" / "mcp" / "backend" / "mcp.py"
        if not mcp.exists():
            self.skipTest("MCP module not in this tree")
        self.assertIn('"central_banks"', mcp.read_text())


if __name__ == "__main__":
    unittest.main()
