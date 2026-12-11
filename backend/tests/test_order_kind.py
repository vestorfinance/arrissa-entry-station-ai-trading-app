"""
A pending order the user asked for is never opened at market.

The signal card sent "Place a sell limit of 0.01 gold entry 3717.5 SL 3727 TP
3700. Execute it now." and the model called place_order, which filled at once at
3710.96. The guard turns that call back with the fix; the model places it.

    cd backend && python -m unittest tests.test_order_kind
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent  # noqa: E402

CARD = "Place a sell limit of 0.01 gold entry 3717.5 SL 3727 TP 3700. Execute it now."
BUY = {"account": 11001294862, "symbol": "gold", "side": "sell", "volume": 0.01, "sl": 3727, "tp": 3700}


def guard(name, args, text, **ctx):
    return agent._order_kind_guard(name, args, {"last_user": text, **ctx})


class Turned(unittest.TestCase):
    def test_card_message_turned_back(self):
        r = guard("place_order", BUY, CARD)
        self.assertIn("SELL LIMIT", r["error"])
        self.assertIn("side sell_limit", r["error"])
        self.assertEqual(r["use_tool"], "pending_order")

    def test_new_card_wording_still_guarded(self):
        text = ("Place a sell limit of 0.01 gold entry 3717.5 SL 3727 TP 3700. "
                "Place this pending order now; it waits for the entry, do not open at market.")
        self.assertIn("SELL LIMIT", guard("place_order", BUY, text)["error"])
        self.assertIn("BUY LIMIT", guard("place_order", BUY, "buy limit 3700, never at market")["error"])

    def test_other_spellings(self):
        for text, side in (("buy-stop gold at 3740", "buy_stop"), ("BUY LIMIT eurusd 1.08", "buy_limit"),
                           ("sell_stop at 3690 please", "sell_stop")):
            self.assertIn(f"side {side}", guard("place_order", BUY, text)["error"], text)

    def test_pending_order_words(self):
        r = guard("place_order", BUY, "put a pending order on gold at 3700")
        self.assertIn("PENDING", r["error"])

    def test_scheduled_market_order_turned_back(self):
        r = guard("schedule_action", {"action": "place_order", "when": "15:00"},
                  "at 15:00 place a buy limit on gold at 3700")
        self.assertIn("(as this action)", r["error"])


class LetThrough(unittest.TestCase):
    def test_plain_market_order(self):
        self.assertIsNone(guard("place_order", BUY, "buy gold now 0.01"))

    def test_stop_loss_is_not_a_stop_order(self):
        for text in ("sell gold, stop loss 3727", "buy stop-loss at 3700", "buy gold, stop out is fine"):
            self.assertIsNone(guard("place_order", BUY, text), text)

    def test_market_said_outright(self):
        self.assertIsNone(guard("place_order", BUY, "forget the sell limit, sell at market now"))
        self.assertIsNone(guard("place_order", BUY, "cancel the buy limit and use a market order"))

    def test_pending_tool_untouched(self):
        self.assertIsNone(guard("pending_order", {"side": "sell_limit"}, CARD))

    def test_goal_and_no_context(self):
        self.assertIsNone(guard("place_order", BUY, CARD, goal_id="g1"))
        self.assertIsNone(agent._order_kind_guard("place_order", BUY, None))

    def test_scheduled_pending_action(self):
        self.assertIsNone(guard("schedule_action", {"action": "pending_order"}, CARD))


class Wired(unittest.TestCase):
    def test_execute_tool_refuses_before_any_broker_call(self):
        with mock.patch.object(agent, "_execute_tool") as run:
            r = agent.execute_tool("place_order", BUY, "u1", {"last_user": CARD})
        run.assert_not_called()
        self.assertIn("Not placed", r["error"])

    def test_pending_schema_takes_price_levels(self):
        spec = next(t for t in agent.TOOLS if t["name"] == "pending_order")
        props = spec["input_schema"]["properties"]
        self.assertIn("sl", props)
        self.assertIn("tp", props)


if __name__ == "__main__":
    unittest.main()
