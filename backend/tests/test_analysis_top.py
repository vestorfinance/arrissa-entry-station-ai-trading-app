"""Top picks: every major and minor pair analysed the way Hexapus does it, one read picks the best,
and only the picked ones are turned into signals."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import analysis_api  # noqa: E402
import analysis_agent  # noqa: E402
import autopilot_rank  # noqa: E402


def _text(side, q):
    return f"Bias: neutral\nTrade setup: {side} here.\nConfidence: {q}/5"


ANALYSES = {"EURUSD": _text("Buy", 3), "GBPUSD": _text("Sell", 4), "USDJPY": _text("No trade", 0)}


class Pass(unittest.TestCase):
    def go(self, analyses, picked, fail=()):
        todo = [(s, s, "majors") for s in analyses]
        analysis_api._JOBS["J"] = {"status": "running", "done": 0}
        llm_calls, signals = [], []

        def run_flow(flow, msg, ctx, agent_id=None, source=None):
            sym = msg.split()[1]
            if sym in fail:
                return {"response": "AI model could not be reached", "llm_error": "too long"}
            return {"response": analyses[sym], "trace": [], "cost_usd": 0.01}

        def llm(ctx, node, system, user, want_json=False):
            llm_calls.append(user)
            return {"picks": [{"symbol": s, "why": "w"} for s in picked]}

        def extract(res, ctx, req):
            sym = req.split()[1]
            signals.append(sym)
            return {"symbol": sym, "direction": "NONE" if "No trade" in res["response"] else "BUY"}

        with mock.patch.object(analysis_agent, "run_flow", run_flow), \
             mock.patch.object(analysis_agent, "_llm", llm), \
             mock.patch.object(analysis_agent, "extract_signal", extract), \
             mock.patch.object(analysis_api, "_top_ctx", return_value={"model": "m"}), \
             mock.patch("user_session.bind", lambda uid: None):
            out = analysis_api._top_pass("u", {"id": "a", "name": "A", "flow": {}}, todo, "scalper", 2, None, "J")
        return out, llm_calls, signals

    def test_one_read_picks_and_only_the_picks_get_a_signal(self):
        (picks, analysed, cost), llm_calls, signals = self.go(ANALYSES, ["GBPUSD", "EURUSD"])
        self.assertEqual([p["symbol"] for p in picks], ["GBPUSD", "EURUSD"])
        self.assertEqual([p["rank"] for p in picks], [1, 2])
        self.assertEqual(len(llm_calls), 1)                      # one read of every analysis
        self.assertIn("### USDJPY", llm_calls[0])
        self.assertEqual(sorted(signals), ["EURUSD", "GBPUSD"])  # nothing spent on USDJPY
        self.assertEqual(len(analysed), 3)
        self.assertEqual(analysis_api._JOBS["J"]["done"], 3)

    def test_a_pick_whose_signal_says_no_trade_is_dropped(self):
        (picks, _, _), _, _ = self.go(ANALYSES, ["USDJPY", "GBPUSD"])
        self.assertEqual([p["symbol"] for p in picks], ["GBPUSD"])

    def test_a_failed_analysis_is_never_read_or_picked(self):
        (picks, analysed, _), llm_calls, _ = self.go(ANALYSES, ["GBPUSD", "EURUSD"], fail=("GBPUSD",))
        self.assertNotIn("### GBPUSD", llm_calls[0])
        self.assertEqual([p["symbol"] for p in picks], ["EURUSD"])
        self.assertIn("too long", next(a for a in analysed if a["symbol"] == "GBPUSD")["error"])

    def test_unreadable_pick_falls_back_to_their_own_confidence(self):
        (picks, _, _), _, _ = self.go(ANALYSES, [])
        self.assertEqual([p["symbol"] for p in picks], ["GBPUSD", "EURUSD"])


class NotWritten(Pass):
    def test_raw_data_with_no_verdict_is_a_failure(self):
        raw = dict(ANALYSES, EURUSD="Analysis complete. Latest result: {\"posts\": []}")
        (picks, analysed, _), llm_calls, _ = self.go(raw, ["EURUSD", "GBPUSD"])
        self.assertNotIn("### EURUSD", llm_calls[0])
        self.assertIn("not written", next(a for a in analysed if a["symbol"] == "EURUSD")["error"])
        self.assertEqual([p["symbol"] for p in picks], ["GBPUSD"])


class Model(unittest.TestCase):
    def ctx(self, can, model=None):
        import ai_keys
        import types
        fake_main = types.SimpleNamespace(_user_chat_model=lambda uid: "groq:tiny")
        res = lambda uid, a: (a.split(":")[0], a.split(":")[1], "k") if a in can else (None, None, None)  # noqa: E731
        with mock.patch.dict(sys.modules, {"main": fake_main}), mock.patch.object(ai_keys, "resolve", res):
            return analysis_api._top_ctx("u", model)

    def test_the_chat_model_it_answers_on(self):
        self.assertEqual(self.ctx({"openai:gpt-4.1-mini", "groq:tiny"})["model"], "tiny")

    def test_no_model_fixed_in_code(self):
        self.assertFalse(hasattr(analysis_api, "TOP_MODEL"))
        self.assertIsNone(self.ctx({"openai:gpt-4.1-mini"}))

    def test_a_named_model_or_nothing(self):
        self.assertIsNone(self.ctx({"groq:tiny"}, model="x:y"))
        self.assertEqual(self.ctx({"x:y"}, model="x:y")["model"], "y")


class ScanPart(unittest.TestCase):
    def test_only_majors_and_minors(self):
        part = [(n, g) for n, g in autopilot_rank.SCAN if g in analysis_api.TOP_GROUPS]
        self.assertEqual(len(part), 28)


if __name__ == "__main__":
    unittest.main()
