"""
A watch measures and acts in code, and the assistant decides everything after:
it is woken when the watch fires, when the trade it is about closes by any
means, when it expires, and for its regular look.

    cd backend && python -m unittest discover -s tests
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import triggers   # noqa: E402
import watch_ai   # noqa: E402

CHAT = "0b6f3c1e-8f0a-4c55-9d2e-6a1f0c9b7e21"


def row(**kw):
    r = {"id": "w1", "user_id": "u1", "account": 11001294862, "action": "close",
         "params": {"position_id": "43410108"}, "status": "scheduled",
         "trigger_on": {"type": "trade_profit", "above": True, "value": 10.0, "symbol": "GBPUSD",
                        "instruction": "close this GBPUSD trade at $10"},
         "result": {}, "origin": {"via": "chat", "chat_id": CHAT}, "expires_at": "2026-12-18"}
    r.update(kw)
    return r


class Check(unittest.TestCase):
    """What the 3-second loop does with a watch about one trade."""

    def run_check(self, r, positions):
        woke, ended, noted = [], [], []
        with mock.patch.object(triggers, "_read", return_value={"positions": positions}), \
             mock.patch.object(triggers, "_wake", side_effect=lambda r, e: woke.append(e)), \
             mock.patch.object(triggers, "_end", side_effect=lambda r, why: ended.append(why)), \
             mock.patch.object(triggers, "_note", side_effect=lambda r, i: noted.append(i)), \
             mock.patch("agent.execute_tool", return_value={"ok": True}) as ex:
            triggers._check(r, {})
        return woke, ended, noted, ex

    def test_only_that_trade_is_closed(self):
        # Another GBPUSD trade at +$12 must NOT be closed by a watch about 43410108.
        woke, ended, noted, ex = self.run_check(row(), [
            {"position_id": "43410108", "instrument": "GBPUSD", "profit": 4.0},
            {"position_id": "999", "instrument": "GBPUSD", "profit": 12.0}])
        ex.assert_not_called()
        self.assertEqual(woke, [])

    def test_fires_and_wakes_the_assistant(self):
        woke, ended, noted, ex = self.run_check(row(), [
            {"position_id": "43410108", "instrument": "GBPUSD", "profit": 10.85}])
        self.assertEqual(ex.call_args[0][0], "close")
        self.assertEqual(woke[0]["kind"], "fired")
        self.assertEqual(woke[0]["position_id"], "43410108")

    def test_closed_by_something_else_wakes_once(self):
        woke, ended, noted, _ = self.run_check(row(), [])
        self.assertEqual(woke[0]["kind"], "position_gone")
        self.assertEqual(ended, [])
        woke2, *_ = self.run_check(row(result={"gone_woken": True}), [])
        self.assertEqual(woke2, [])

    def test_closed_by_the_watch_ends_it(self):
        r = row(result={"fired": {"43410108": {"profit": 10.85, "woken": True}}})
        woke, ended, *_ = self.run_check(r, [])
        self.assertEqual(woke, [])
        self.assertTrue(ended)

    def test_old_watch_that_fired_before_wakes_once(self):
        # The watch from before this change: it fired, nobody was told.
        r = row(result={"fired": {"43410108": {"profit": 10.85}}})
        woke, ended, *_ = self.run_check(r, [])
        self.assertEqual(woke[0]["kind"], "position_gone")
        self.assertEqual(woke[0]["fired"]["profit"], 10.85)

    def test_decide_runs_nothing(self):
        woke, ended, noted, ex = self.run_check(row(action="decide"), [
            {"position_id": "43410108", "instrument": "GBPUSD", "profit": 11}])
        ex.assert_not_called()
        self.assertEqual(woke[0]["kind"], "fired")

    def test_ai_condition_looks_when_due(self):
        r = row(params={}, trigger_on={"type": "ai", "every_minutes": 5, "instruction": "x"})
        woke, *_ = self.run_check(r, [])
        self.assertEqual(woke[0]["kind"], "look")
        r2 = row(params={}, trigger_on={"type": "ai", "every_minutes": 5, "instruction": "x"},
                 result={"next_look_at": "2999-01-01T00:00:00+00:00"})
        woke2, *_ = self.run_check(r2, [])
        self.assertEqual(woke2, [])


class Pass(unittest.TestCase):
    """The whole loop pass: expired watches are woken, live ones are checked."""

    def test_pass_runs(self):
        live, expired = row(id="live"), row(id="old")
        conn = mock.MagicMock()
        conn.execute.return_value.fetchall.side_effect = [[expired], [live]]
        cm = mock.MagicMock()
        cm.__enter__.return_value = conn
        woke, checked = [], []
        with mock.patch.object(triggers.db, "connect", return_value=cm), \
             mock.patch.object(triggers, "_wake", side_effect=lambda r, e: woke.append((r["id"], e))), \
             mock.patch.object(triggers, "_check", side_effect=lambda r, c: checked.append(r["id"])):
            triggers._pass()
        self.assertEqual(woke, [("old", {"kind": "expired"})])
        self.assertEqual(checked, ["live"])


class Note(unittest.TestCase):
    def test_carries_the_users_words_and_the_id(self):
        n = watch_ai.note(row(), [{"kind": "fired", "position_id": "43410108", "profit": 10.85,
                                   "result": {"ok": True}}])
        self.assertIn("close this GBPUSD trade at $10", n)
        self.assertIn('end_watch with id "w1"', n)
        self.assertNotIn("NOTHING", n)

    def test_a_look_may_stay_silent(self):
        r = row(params={}, trigger_on={"type": "ai", "every_minutes": 5, "instruction": "x"})
        self.assertIn("NOTHING", watch_ai.note(r, [{"kind": "look"}]))


class History(unittest.TestCase):
    def test_starts_with_user_and_alternates(self):
        msgs = [{"role": "assistant", "text": "hi"}, {"role": "user", "text": "a"},
                {"role": "user", "text": "b"}, {"role": "assistant", "text": ""}]
        conn = mock.MagicMock()
        conn.execute.return_value.fetchone.return_value = {"messages": msgs}
        cm = mock.MagicMock()
        cm.__enter__.return_value = conn
        with mock.patch.object(watch_ai.db, "connect", return_value=cm):
            h = watch_ai._history(CHAT, "u1")
        self.assertEqual([m["role"] for m in h], ["user", "assistant"])
        self.assertEqual(h[0]["content"], "a\n\nb")


class Think(unittest.TestCase):
    def go(self, events, agent_events, r=None):
        posted, remembered = [], []
        with mock.patch.object(watch_ai, "_row", return_value=r or row()), \
             mock.patch.object(watch_ai, "_may_spend", return_value=True), \
             mock.patch("action_reports._model", return_value=("openai", "m", "k")), \
             mock.patch.object(watch_ai, "_history", return_value=[]), \
             mock.patch("agent.read_memory", return_value=""), \
             mock.patch("agent.run_agent", return_value=iter(agent_events)), \
             mock.patch("billing.cost_of", return_value=0), \
             mock.patch.object(watch_ai, "_post", side_effect=lambda *a, **k: posted.append(a)), \
             mock.patch.object(watch_ai, "_remember", side_effect=lambda *a: remembered.append(a)):
            watch_ai.think("w1", events)
        return posted, remembered

    def test_fired_is_reported_with_its_cards(self):
        posted, _ = self.go([{"kind": "fired"}], [
            {"type": "tool_call", "id": "t1", "name": "end_watch", "input": {"id": "w1"}},
            {"type": "tool_result", "id": "t1", "result": {"ok": True}},
            {"type": "text", "text": "Your GBPUSD trade closed at +$10.85. The watch is done."}])
        words, cards = posted[0][3], posted[0][4]
        self.assertIn("+$10.85", words)
        self.assertEqual(cards[0]["name"], "end_watch")

    def test_quiet_look_disturbs_nobody(self):
        r = row(params={}, trigger_on={"type": "ai", "every_minutes": 5, "instruction": "x"})
        posted, remembered = self.go([{"kind": "look"}], [{"type": "text", "text": "NOTHING"}], r)
        self.assertEqual(posted, [])
        self.assertTrue(remembered)

    def test_a_look_that_acts_is_reported(self):
        r = row(params={}, trigger_on={"type": "ai", "every_minutes": 5, "instruction": "x"})
        posted, _ = self.go([{"kind": "look"}], [
            {"type": "tool_call", "id": "t1", "name": "close", "input": {"account": 1}},
            {"type": "tool_result", "id": "t1", "result": {"ok": True}},
            {"type": "text", "text": "The trend turned, so I closed gold."}], r)
        self.assertEqual(len(posted), 1)

    def test_api_watch_is_not_woken(self):
        with mock.patch("threading.Thread") as th:
            watch_ai.wake(row(origin={"via": "api"}), {"kind": "fired"})
        th.assert_not_called()


class JsonbParams(unittest.TestCase):
    """The tests above fake the database, so they cannot see a type error. psycopg
    sends Json(...) as json, and Postgres has no jsonb || json: every merge or
    CASE that mixes a parameter with a jsonb column must cast it, or each watch
    pass fails (it did, on 1.4.163/164, and _remember swallowed it silently)."""

    def test_every_merge_casts(self):
        import re
        for mod in (triggers, watch_ai):
            src = Path(mod.__file__).read_text()
            bad = re.findall(r"\|\| %s(?!::jsonb)", src) + re.findall(r"THEN %s(?!::jsonb)", src)
            self.assertEqual(bad, [], f"{mod.__name__}: uncast jsonb parameter")


if __name__ == "__main__":
    unittest.main()
