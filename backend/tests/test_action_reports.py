"""
A scheduled action reports back where it was set up once it has run: into its
chat, to Telegram when it came from there, and as a notice. These are the parts
that need no database.

    cd backend && python -m unittest discover -s tests
"""
from __future__ import annotations

import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import action_reports as ar  # noqa: E402

CHAT = "0b6f3c1e-8f0a-4c55-9d2e-6a1f0c9b7e21"


class Origin(unittest.TestCase):
    def test_chat(self):
        o = ar.origin_for({"chat_id": CHAT, "last_user": "open gold in 60s"})
        self.assertEqual(o, {"via": "chat", "chat_id": CHAT, "asked": "open gold in 60s"})

    def test_bad_chat_id_is_not_trusted(self):
        self.assertEqual(ar.origin_for({"chat_id": "x'; drop table"})["via"], "app")

    def test_goal_wins(self):
        self.assertEqual(ar.origin_for({"goal_id": "g", "chat_id": CHAT}), {"via": "goal"})

    def test_telegram(self):
        self.assertEqual(ar.origin_for({"report_to": "telegram"})["via"], "telegram")

    def test_nothing_known(self):
        self.assertEqual(ar.origin_for(None), {"via": "app"})


class Plain(unittest.TestCase):
    def test_done_and_failed(self):
        t = ar.plain_text([
            {"account": 1, "account_name": "Demo", "action": "place_order", "ok": True,
             "params": {"symbol": "XAUUSD", "side": "buy", "volume": 0.18},
             "result": {"position_id": 55, "price": 3650.1}},
            {"account": 2, "action": "close", "ok": False, "params": {},
             "result": {"error": "market closed"}},
        ])
        self.assertIn("buy 0.18 XAUUSD on Demo (1) went through, number 55, at 3650.1", t)
        self.assertIn("close all trades on account 2 failed: market closed", t)
        self.assertNotIn("—", t)

    def test_order_wrapper_unwrapped(self):
        t = ar.plain_text([{"account": 1, "action": "place_order", "ok": True,
                            "params": {"symbol": "XAUUSD", "side": "buy", "volume": 0.03},
                            "result": {"order": {"position_id": "43402029", "price": 3713.432}}}])
        self.assertIn("number 43402029, at 3713.432", t)
        self.assertNotIn("{", t)


@contextmanager
def fake_db(stored):
    conn = mock.MagicMock()
    conn.execute.return_value.fetchone.return_value = {"messages": stored}
    cm = mock.MagicMock()
    cm.__enter__.return_value = conn
    with mock.patch.object(ar.db, "connect", return_value=cm):
        yield conn


class KeepReports(unittest.TestCase):
    def test_report_wiped_by_a_save_is_put_back(self):
        rep = {"role": "assistant", "id": "report-1", "report": True, "text": "done"}
        with fake_db([{"role": "user", "text": "hi"}, rep]):
            out = ar.keep_reports(CHAT, "u", [{"role": "user", "text": "hi"},
                                              {"role": "user", "text": "next"}])
        self.assertEqual(out[-1], rep)

    def test_nothing_doubled(self):
        rep = {"role": "assistant", "id": "report-1", "report": True, "text": "done"}
        incoming = [{"role": "user", "text": "hi"}, rep]
        with fake_db([rep]):
            self.assertEqual(ar.keep_reports(CHAT, "u", incoming), incoming)


class Write(unittest.TestCase):
    FACTS = [{"account": 1, "action": "place_order", "ok": True,
              "params": {"symbol": "XAUUSD", "side": "buy", "volume": 0.1}, "result": {}}]

    def test_no_model_falls_back_to_plain(self):
        with mock.patch.object(ar, "_model", return_value=(None, None, None)), \
             mock.patch("edition.metered", return_value=False):
            self.assertIn("went through", ar.write("u", "buy gold", self.FACTS))

    def test_model_words_cleaned(self):
        with mock.patch.object(ar, "_model", return_value=("openai", "m", "k")), \
             mock.patch.object(ar, "_ask", return_value=("Bought gold — all good.", {})), \
             mock.patch("edition.metered", return_value=False):
            self.assertEqual(ar.write("u", "buy gold", self.FACTS), "Bought gold, all good.")

    def test_model_error_falls_back(self):
        with mock.patch.object(ar, "_model", return_value=("openai", "m", "k")), \
             mock.patch.object(ar, "_ask", side_effect=RuntimeError("provider said no")), \
             mock.patch("edition.metered", return_value=False):
            out = ar.write("u", "buy gold", self.FACTS)
        self.assertIn("went through", out)
        self.assertNotIn("provider", out)

    def test_no_credits_no_model_call(self):
        ask = mock.MagicMock()
        with mock.patch.object(ar, "_ask", ask), \
             mock.patch("edition.metered", return_value=True), \
             mock.patch("billing.get_state", return_value={"active": True, "credits": 0}):
            ar.write("u", "buy gold", self.FACTS)
        ask.assert_not_called()


class Outcome(unittest.TestCase):
    def test_watch_result_unwrapped(self):
        row = {"trigger_on": {"type": "price"}, "result": {"triggered": {"price": 1}, "result": {"ok": 1}}}
        self.assertEqual(ar._outcome(row), ({"ok": 1}, {"price": 1}))

    def test_time_result(self):
        self.assertEqual(ar._outcome({"trigger_on": None, "result": {"ok": 1}}), ({"ok": 1}, None))


if __name__ == "__main__":
    unittest.main()
