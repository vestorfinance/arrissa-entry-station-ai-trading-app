"""
Every model a user can pick has a price, and a model with none is not a red line per turn.

A client on gpt-6 saw "This model has no price set..." under every turn and read it as the
platform failing while it burned their tokens. Only seven models were priced by hand.

    cd backend && python -m unittest tests.test_model_prices

No network and no database.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import autopilot      # noqa: E402
import billing        # noqa: E402
import model_prices   # noqa: E402

BODY = {"data": [
    {"id": "openai/gpt-5", "pricing": {"prompt": "0.00000125", "completion": "0.00001"}},
    {"id": "openai/gpt-6-sol", "pricing": {"prompt": "0.000005", "completion": "0.00003",
                                           "input_cache_read": "0.0000005"}},
    {"id": "openai/gpt-6-sol:batch", "pricing": {"prompt": "0.0000025", "completion": "0.000015"}},
    {"id": "anthropic/claude-opus-4.5", "pricing": {"prompt": "0.000005", "completion": "0.000025"}},
    {"id": "anthropic/claude-opus-4", "pricing": {"prompt": "0.000015", "completion": "0.000075"}},
    {"id": "x-ai/grok-4.3", "pricing": {"prompt": "0.000003", "completion": "0.000015"}},
    {"id": "openrouter/auto", "pricing": {"prompt": "-1", "completion": "-1"}},
    {"id": "some/free-model", "pricing": {"prompt": "0", "completion": "0"}},
]}
PRICES = model_prices.parse(BODY)


class ThePriceList(unittest.TestCase):
    def test_rates_are_per_million(self):
        self.assertEqual(PRICES["openai/gpt-6-sol"], {"in": 5.0, "in_cache": 0.5, "out": 30.0})

    def test_no_cache_rate_means_the_input_rate(self):
        self.assertEqual(PRICES["openai/gpt-5"]["in_cache"], PRICES["openai/gpt-5"]["in"])

    def test_variants_and_non_prices_are_left_out(self):
        self.assertNotIn("openai/gpt-6-sol:batch", PRICES)
        self.assertNotIn("openrouter/auto", PRICES)
        self.assertNotIn("some/free-model", PRICES)


class MatchingAModel(unittest.TestCase):
    def test_the_name_an_api_uses(self):
        self.assertEqual(model_prices.match("gpt-6-sol", PRICES)["in"], 5.0)
        self.assertEqual(model_prices.match("grok-4.3", PRICES)["out"], 15.0)

    def test_the_name_openrouter_uses(self):
        self.assertEqual(model_prices.match("openai/gpt-6-sol", PRICES)["in"], 5.0)

    def test_a_dated_snapshot_costs_what_its_model_does(self):
        self.assertEqual(model_prices.match("claude-opus-4-5-20251101", PRICES)["in"], 5.0)
        self.assertEqual(model_prices.match("gpt-5-2025-08-07", PRICES)["in"], 1.25)

    def test_a_newer_model_never_takes_an_older_ones_price(self):
        self.assertIsNone(model_prices.match("gpt-5.5", PRICES))
        self.assertIsNone(model_prices.match("gpt-6-sol-pro", PRICES))
        self.assertIsNone(model_prices.match("gpt-6", PRICES))

    def test_unknown_is_none(self):
        self.assertIsNone(model_prices.match("my-local-model", PRICES))
        self.assertIsNone(model_prices.match("", PRICES))


class BillingUsesIt(unittest.TestCase):
    def test_the_rates_set_by_hand_still_win(self):
        with mock.patch.object(model_prices, "prices", return_value={"deepseek/deepseek-chat": {"in": 9, "in_cache": 9, "out": 9}}):
            self.assertEqual(billing.price_for("deepseek-chat")["in"], 0.14)

    def test_any_other_model_takes_its_listed_price(self):
        with mock.patch.object(model_prices, "prices", return_value=PRICES):
            self.assertEqual(billing.price_for("gpt-6-sol")["in"], 5.0)
            cost = billing.cost_of({"in": 1_000_000, "out": 100_000, "cache_hit": 0}, "gpt-6-sol")
        self.assertAlmostEqual(cost, 5.0 + 3.0)

    def test_no_list_no_price_and_no_guess(self):
        with mock.patch.object(model_prices, "prices", return_value={}):
            self.assertIsNone(billing.price_for("gpt-6-sol"))
            self.assertEqual(billing.cost_of({"in": 1000, "out": 1000}, "gpt-6-sol"), 0.0)


class TheNotice(unittest.TestCase):
    def test_never_said_where_there_are_no_credits(self):
        import edition
        with mock.patch.object(edition, "metered", return_value=False), \
             mock.patch.object(billing, "price_for", return_value=None), \
             mock.patch.object(autopilot, "journal") as j:
            autopilot._charge(1, 0.0, {"in": 500, "out": 50}, "gpt-6")
        j.assert_not_called()


if __name__ == "__main__":
    unittest.main()
