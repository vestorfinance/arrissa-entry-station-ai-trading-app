"""
The chat's selected accounts are enforced in code: a tool may only touch a
selected account, and with several selected an action reaches every one of them.

Runs where the app runs (it imports the app's agent module):

    cd backend && python -m unittest discover -s tests
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent  # noqa: E402

A, B = "11001294862", "486390248"


class Guard(unittest.TestCase):
    def test_unselected_account_refused(self):
        r = agent._account_guard("place_order", {"account": int(B), "symbol": "XAUUSD"}, [A])
        self.assertIn("not selected", r["error"])

    def test_omitted_account_filled_when_one_selected(self):
        args = {"symbol": "XAUUSD", "side": "buy", "volume": 0.01}
        self.assertIsNone(agent._account_guard("place_order", args, [A]))
        self.assertEqual(args["account"], int(A))

    def test_omitted_account_refused_when_several(self):
        r = agent._account_guard("place_order", {"symbol": "XAUUSD"}, [A, B])
        self.assertIn("once for EACH", r["error"])

    def test_tools_without_an_account_pass(self):
        self.assertIsNone(agent._account_guard("remember", {"note": "x"}, [A]))

    def test_refused_call_never_reaches_the_broker(self):
        ctx = {"chat_accounts": [A]}
        with mock.patch.object(agent, "_execute_tool") as run:
            out = agent.execute_tool("place_order", {"account": int(B), "symbol": "XAUUSD",
                                                     "side": "buy", "volume": 0.15}, None, ctx)
        run.assert_not_called()
        self.assertIn("error", out)


class EveryAccount(unittest.TestCase):
    def test_missed_account_named_once(self):
        ctx = {"chat_accounts": [A, B]}
        agent._note_action(ctx, "schedule_action", {"account": int(B), "action": "place_order"}, {"ok": True})
        nudge = agent._coverage_nudge(ctx)
        self.assertIn(A, nudge.split("nothing on")[1])
        self.assertIsNone(agent._coverage_nudge(ctx))                 # once, then its answer stands

    def test_done_everywhere_or_one_account_things_are_quiet(self):
        ctx = {"chat_accounts": [A, B]}
        for acct in (A, B):
            agent._note_action(ctx, "place_order", {"account": acct}, {"order": {}})
        self.assertIsNone(agent._coverage_nudge(ctx))
        ctx = {"chat_accounts": [A, B]}
        agent._note_action(ctx, "close", {"account": A, "position_id": "7"}, {"ok": True})
        agent._note_action(ctx, "place_order", {"account": A}, {"error": "market closed"})
        self.assertIsNone(agent._coverage_nudge(ctx))                 # nothing that counts was done

    def test_channel_can_opt_out(self):
        ctx = {"chat_accounts": [A, B], "all_accounts_rule": False}
        agent._note_action(ctx, "place_order", {"account": A}, {"order": {}})
        self.assertIsNone(agent._coverage_nudge(ctx))


def _chunks(text=None, tool=None):
    """One streamed OpenAI-format reply: some text, or one tool call."""
    delta = SimpleNamespace(content=text, tool_calls=None)
    if tool:
        fn = SimpleNamespace(name=tool[0], arguments=tool[1])
        delta.tool_calls = [SimpleNamespace(index=0, id=f"c{tool[2]}", function=fn)]
    return [SimpleNamespace(usage=None, choices=[SimpleNamespace(delta=delta)])]


class Loop(unittest.TestCase):
    def test_model_that_stops_after_one_account_is_sent_back_for_the_other(self):
        replies = [
            _chunks(tool=("place_order", f'{{"account": {B}, "symbol": "XAUUSD", "side": "buy", "volume": 0.15}}', 1)),
            _chunks(text="Opened gold on 486390248."),
            _chunks(tool=("place_order", f'{{"account": {A}, "symbol": "XAUUSD", "side": "buy", "volume": 0.2}}', 2)),
            _chunks(text="And on 11001294862."),
        ]
        seen = []

        def create(**kw):
            seen.append([dict(m) for m in kw["messages"]])
            return iter(replies.pop(0))

        fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        placed = []
        with mock.patch("openai.OpenAI", return_value=fake), \
             mock.patch.object(agent, "_execute_tool",
                               side_effect=lambda n, a, u=None, c=None: placed.append(str(a["account"])) or {"order": {}}), \
             mock.patch.object(agent, "list_agent_tools", return_value=([], {})), \
             mock.patch.object(agent, "system_prompt", return_value="sys"):
            events = list(agent.run_agent("openai", "m", "k",
                                          [{"role": "user", "content": "buy gold"}],
                                          [{"account": int(A), "type": "Pro", "real": False},
                                           {"account": int(B), "type": "MT5", "real": False}]))
        self.assertEqual(placed, [B, A])                              # both accounts, each once
        self.assertTrue(any("Checked by the app" in str(m.get("content")) for m in seen[2]))
        self.assertEqual(events[-1], {"type": "done"})
        self.assertEqual(replies, [])


if __name__ == "__main__":
    unittest.main()
