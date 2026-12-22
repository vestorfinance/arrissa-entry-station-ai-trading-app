"""Top picks: every major and minor pair analysed, ranked, the best few back with their signals."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import analysis_api  # noqa: E402
import autopilot_rank  # noqa: E402


def _out(direction, quality, conv="medium"):
    side = {"BUY": "Buy", "SELL": "Sell", "NONE": "No trade"}[direction]
    return {"analysis": f"Bias: neutral\nConviction: {conv}\nTrade setup: {side} here.\nConfidence: {quality}/5",
            "signals": {"direction": direction, "quality": quality, "sl": 1.0, "tp": 2.0},
            "analysis_id": "ID" + direction, "credits_used": 0.01}


class TopRow(unittest.TestCase):
    def test_the_signal_wins_over_the_text(self):
        r = analysis_api._top_row({"direction": "buy", "confidence": 2}, {"direction": "SELL", "quality": 4})
        self.assertEqual((r["direction"], r["confidence"]), ("sell", 4))

    def test_no_trade_never_outranks_a_trade(self):
        r = analysis_api._top_row({"direction": "buy", "confidence": 5}, {"direction": "NONE", "quality": 5})
        self.assertEqual((r["direction"], r["confidence"]), ("none", 1))


class Pass(unittest.TestCase):
    def run_pass(self, outs):
        todo = [(s, s, "majors") for s in outs]
        analysis_api._JOBS["J"] = {"status": "running", "done": 0}
        with mock.patch.object(analysis_api, "_analyse", lambda uid, row, msg, model=None: outs[msg.split()[1]]), \
             mock.patch.object(analysis_api, "_model", return_value=("x", "p", "m", "k")), \
             mock.patch.object(autopilot_rank, "compare", return_value=({}, 0.0)), \
             mock.patch("user_session.bind", lambda uid: None):
            return analysis_api._top_pass("u", {"id": "a", "name": "A", "flow": {}}, todo, "scalper", None, "J")

    def test_ranked_by_quality_and_every_pair_counted(self):
        ranked, credits = self.run_pass({"EURUSD": _out("BUY", 3), "GBPUSD": _out("SELL", 4, "high"),
                                         "USDJPY": _out("NONE", 0)})
        self.assertEqual([r["symbol"] for r in ranked], ["GBPUSD", "EURUSD", "USDJPY"])
        self.assertEqual(ranked[0]["signals"]["direction"], "SELL")
        self.assertAlmostEqual(credits, 0.03)
        self.assertEqual(analysis_api._JOBS["J"]["done"], 3)

    def test_a_failed_pair_is_last_not_fatal(self):
        def boom():
            raise RuntimeError("no data")
        outs = {"EURUSD": _out("BUY", 2)}
        todo = [("EURUSD", "EURUSD", "majors"), ("NZDUSD", "NZDUSD", "majors")]
        analysis_api._JOBS["J"] = {"status": "running", "done": 0}

        def fake(uid, row, msg, model=None):
            sym = msg.split()[1]
            return outs[sym] if sym in outs else boom()
        with mock.patch.object(analysis_api, "_analyse", fake), \
             mock.patch.object(analysis_api, "_model", return_value=("x", "p", "m", "k")), \
             mock.patch.object(autopilot_rank, "compare", return_value=({}, 0.0)), \
             mock.patch("user_session.bind", lambda uid: None):
            ranked, _ = analysis_api._top_pass("u", {"id": "a", "name": "A", "flow": {}}, todo, "scalper", None, "J")
        self.assertEqual(ranked[0]["symbol"], "EURUSD")
        self.assertIn("no data", ranked[1]["error"])


class ScanPart(unittest.TestCase):
    def test_only_majors_and_minors(self):
        part = [(n, g) for n, g in autopilot_rank.SCAN if g in analysis_api.TOP_GROUPS]
        self.assertEqual(len(part), 28)


if __name__ == "__main__":
    unittest.main()
