"""
A trade must never fail for its stop or target. The shared order code reads
levels as they were meant and keeps them placeable; a broker that still refuses
gets them further out, then the trade without them and the levels set after.

    cd backend && python -m unittest discover -s tests
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from broker_base import TraderBase, _stops_refused  # noqa: E402


class Refused(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


INSTRUMENTS = {
    "GBPUSD": {"symbol": "GBPUSD", "digits": 5, "tick_size": 0.00001, "stop_level": 0,
               "volume_min": 0.01, "volume_max": 100, "volume_step": 0.01},
    "XAUUSD": {"symbol": "XAUUSD", "digits": 3, "tick_size": 0.001, "stop_level": 0,
               "volume_min": 0.01, "volume_max": 100, "volume_step": 0.01},
}
QUOTES = {"GBPUSD": (1.34200, 1.34212), "XAUUSD": (3710.10, 3710.43)}


class Fake(TraderBase):
    def __init__(self, refuse=0, refuse_with=None):
        self.sent, self.modified = [], []
        self.refuse = refuse                 # how many submits to refuse for levels
        self.refuse_with = refuse_with

    def instruments(self):
        return list(INSTRUMENTS.values())

    def price(self, symbol, side):
        b, a = QUOTES[symbol]
        return a if side == "ask" else b

    def quote(self, symbol):
        b, a = QUOTES[symbol]
        return {"bid": b, "ask": a}

    def _submit_order(self, otype, symbol, volume, price, sl, tp, deviation):
        self.sent.append({"otype": otype, "price": price, "sl": sl, "tp": tp})
        if self.refuse_with:
            raise self.refuse_with
        if self.refuse and (sl or tp):
            self.refuse -= 1
            raise Refused("The stop-loss or take-profit is on the wrong side of the price, "
                          "or too close to it.", code=5005)
        return {"order": {"position_id": "P1", "ticket_id": "P1", "price": price}}

    def _submit_modify_position(self, position_id, sl, tp):
        self.modified.append((position_id, sl, tp))
        return {}

    def _submit_modify_order(self, ticket, price, sl, tp):
        self.modified.append((ticket, sl, tp))
        return {}


def buy(t, symbol="GBPUSD", **kw):
    return t.place_order(symbol, 1.0, "buy", emergency=True, **kw)


class Read(unittest.TestCase):
    def test_price_distances_given_as_levels(self):
        # The failure that started this: sl -0.00091, tp 0.00182 on a GBPUSD buy.
        t = Fake()
        r = buy(t, sl=-0.00091, tp=0.00182)
        sent = t.sent[-1]
        self.assertAlmostEqual(sent["sl"], 1.34212 - 0.00091, places=5)
        self.assertAlmostEqual(sent["tp"], 1.34212 + 0.00182, places=5)
        self.assertTrue(r["levels_adjusted"])

    def test_good_prices_untouched(self):
        t = Fake()
        r = buy(t, sl=1.3400, tp=1.3460)
        self.assertEqual((t.sent[-1]["sl"], t.sent[-1]["tp"]), (1.34, 1.346))
        self.assertNotIn("levels_adjusted", r)

    def test_swapped_levels_mirrored(self):
        t = Fake()
        buy(t, sl=1.3450, tp=1.3400)
        s = t.sent[-1]
        self.assertLess(s["sl"], 1.34200)
        self.assertGreater(s["tp"], 1.34212)

    def test_too_close_moved_out(self):
        t = Fake()
        buy(t, sl=1.34199, tp=0)
        self.assertLess(t.sent[-1]["sl"], 1.34200 - 0.00012)    # at least a spread below the bid

    def test_points_still_points(self):
        t = Fake()
        buy(t, sl_points=150, tp_points=300)
        self.assertAlmostEqual(t.sent[-1]["sl"], 1.34212 - 0.0015, places=5)
        self.assertAlmostEqual(t.sent[-1]["tp"], 1.34212 + 0.0030, places=5)

    def test_negative_points(self):
        t = Fake()
        buy(t, sl_points=-150)
        self.assertAlmostEqual(t.sent[-1]["sl"], 1.34212 - 0.0015, places=5)

    def test_gold_whole_number_is_points_fraction_is_price(self):
        t = Fake()
        buy(t, "XAUUSD", sl=1500)                                 # 1500 points = 1.5
        self.assertAlmostEqual(t.sent[-1]["sl"], 3710.43 - 1.5, places=3)
        buy(t, "XAUUSD", sl=5.5)                                  # a $5.50 distance
        self.assertAlmostEqual(t.sent[-1]["sl"], 3710.43 - 5.5, places=3)

    def test_sell_distances(self):
        t = Fake()
        t.place_order("GBPUSD", 1.0, "sell", emergency=True, sl=0.001, tp=-0.002)
        s = t.sent[-1]
        self.assertAlmostEqual(s["sl"], 1.34200 + 0.001, places=5)
        self.assertAlmostEqual(s["tp"], 1.34200 - 0.002, places=5)

    def test_pending_measured_from_its_price(self):
        t = Fake()
        t.pending_order("GBPUSD", 1.0, "buy_limit", 1.3400, sl=1.3410, tp=1.3450)
        s = t.sent[-1]
        self.assertLess(s["sl"], 1.3400)
        self.assertEqual(s["tp"], 1.345)


class Refusals(unittest.TestCase):
    def test_refused_once_then_further_out(self):
        t = Fake(refuse=1)
        r = buy(t, sl=1.3400, tp=1.3460)
        self.assertEqual(len(t.sent), 2)
        self.assertEqual(r["order"]["position_id"], "P1")
        self.assertTrue(any("further out" in n for n in r["levels_adjusted"]))

    def test_always_refused_opens_then_sets_levels(self):
        t = Fake(refuse=99)
        r = buy(t, sl=1.3400, tp=1.3460)
        self.assertEqual(t.sent[-1]["sl"], 0.0)                   # placed without them
        self.assertEqual(t.modified[0][0], "P1")                  # then set on the position
        self.assertEqual(r["levels_set_after"], {"sl": 1.34, "tp": 1.346})

    def test_other_refusals_are_not_retried(self):
        t = Fake(refuse_with=Refused("Not enough free margin to open this position.", code=5006))
        with self.assertRaises(Refused):
            buy(t, sl=1.3400, tp=1.3460)
        self.assertEqual(len(t.sent), 1)

    def test_no_levels_no_retry(self):
        t = Fake(refuse_with=Refused("The stop-loss or take-profit is wrong", code=5005))
        with self.assertRaises(Refused):
            buy(t)
        self.assertEqual(len(t.sent), 1)


class Detect(unittest.TestCase):
    def test_codes_and_words(self):
        self.assertTrue(_stops_refused(Refused("x", code=5005)))
        mt5 = Exception("trade rejected: retcode=10016")
        mt5.result = type("R", (), {"retcode": 10016})()
        self.assertTrue(_stops_refused(mt5))
        self.assertTrue(_stops_refused(Exception("Invalid stop loss price")))
        self.assertFalse(_stops_refused(Exception("price 1.5005 is not valid")))
        self.assertFalse(_stops_refused(Exception("Not enough free margin")))


if __name__ == "__main__":
    unittest.main()
