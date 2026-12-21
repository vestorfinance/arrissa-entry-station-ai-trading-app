"""
Goals trade full-size from today's top 10.

Owner, 21 Dec: since the risk-room changes the Autopilot "seems to now working with tiny trades
that will drain the goal and ultimately not reach the target". The quarter-of-the-limit cap and
the sizing of every order down to the room left are gone; a size that does not fit goes out at
the smallest lot. And goals now trade from a top 10 found by running every instrument through
the Full Market Analysis agent, re-ranked through each goal's own limits.

    cd backend && python -m unittest tests.test_goal_sizing_and_top_10
"""
from __future__ import annotations

import contextlib
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import autopilot_guard as guard  # noqa: E402
import autopilot_hunt as hunt    # noqa: E402
import autopilot_rank as rank    # noqa: E402

BULL = """**Bias:** bullish, conviction high.
**Price & structure:** above the 20 EMA.
**Trade setup (actionable):** Buy EURUSD at 1.0850, stop 1.0820, target 1.0910. Rates and news agree.
**Confidence: 4/5**"""
BEAR = """**Bias:** bearish (medium conviction)
**Trade setup (actionable):** Sell US30 on a break of 42,100, stop 42,400, target 41,500. Confidence: 3/5"""
WAIT = """**Bias:** neutral, conviction low.
**Trade setup (actionable):** No trade: wait for a close above 1.2700. Confidence: 2/5"""


class ReadingAnAnalysis(unittest.TestCase):
    def test_direction_confidence_and_conviction(self):
        r = rank.read_of(BULL)
        self.assertEqual((r["direction"], r["confidence"], r["conviction"]), ("buy", 4, "high"))
        r = rank.read_of(BEAR)
        self.assertEqual((r["direction"], r["confidence"], r["conviction"]), ("sell", 3, "medium"))
        self.assertTrue(r["setup"].startswith("(actionable): Sell US30") or "Sell US30" in r["setup"])

    def test_no_trade_ranks_low_whatever_it_says(self):
        r = rank.read_of(WAIT)
        self.assertEqual(r["direction"], "none")
        self.assertEqual(r["confidence"], 1)

    def test_ranked_by_its_own_confidence(self):
        rows = [{"name": "GBPUSD", **rank.read_of(WAIT)}, {"name": "EURUSD", **rank.read_of(BULL)},
                {"name": "US30", **rank.read_of(BEAR)}, {"name": "X", "error": "failed"}]
        self.assertEqual([r["name"] for r in rank.rank(rows)], ["EURUSD", "US30", "GBPUSD", "X"])


class TiesBrokenBySideBySideComparison(unittest.TestCase):
    """On the first live run 35 of 40 setups were 3/5 medium, and the ten fell in alphabetical order."""
    ROWS = [{"symbol": s, "name": s, "direction": "buy", "confidence": 3, "conviction": "medium"}
            for s in ("AUDJPY", "EURUSD", "US30")]

    def test_the_comparison_orders_the_ties(self):
        import analysis_agent
        with mock.patch.object(analysis_agent, "_llm", return_value={"order": ["US30", "EURUSD", "AUDJPY"]}):
            places, _ = rank.compare({}, self.ROWS)
        rows = [dict(r, cmp=places.get(r["symbol"])) for r in self.ROWS]
        self.assertEqual([r["symbol"] for r in rank.rank(rows)], ["US30", "EURUSD", "AUDJPY"])

    def test_it_never_outranks_a_higher_confidence(self):
        rows = [dict(self.ROWS[0], cmp=0.99), dict(self.ROWS[1], confidence=4)]
        self.assertEqual(rank.rank(rows)[0]["symbol"], "EURUSD")

    def test_a_failed_comparison_leaves_the_ranking_as_it_was(self):
        import analysis_agent
        with mock.patch.object(analysis_agent, "_llm", side_effect=RuntimeError("down")):
            places, cost = rank.compare({}, self.ROWS)
        self.assertEqual(places, {})


class EachGoalRerankedThroughItsLimits(unittest.TestCase):
    ROWS = [{"symbol": s, "name": s, "group": g, "confidence": c, "direction": "buy", "conviction": "high"}
            for s, g, c in [("BTCUSD", "crypto", 5), ("EURUSD", "majors", 4), ("US30", "indices", 4),
                            ("EURGBP", "minors", 3), ("ETHUSD", "crypto", 2)]]

    def latest(self, age_h=1):
        return {"rows": self.ROWS, "considered": 40,
                "finished_at": datetime.now(timezone.utc) - timedelta(hours=age_h)}

    def test_a_crypto_goal_sees_only_crypto(self):
        with mock.patch.object(rank, "latest", return_value=self.latest()):
            top = rank.top_for("u", "1", {"allow_classes": ["crypto"]})
        self.assertEqual([x["symbol"] for x in top["top"]], ["BTCUSD", "ETHUSD"])

    def test_all_keeps_the_best_ten_and_a_deny_takes_out(self):
        with mock.patch.object(rank, "latest", return_value=self.latest()):
            top = rank.top_for("u", "1", {"deny_classes": ["crypto"]})
        self.assertEqual([x["symbol"] for x in top["top"]], ["EURUSD", "US30", "EURGBP"])

    def test_stale_or_unmatched_means_no_limit(self):
        with mock.patch.object(rank, "latest", return_value=self.latest(age_h=7)):
            self.assertIsNone(rank.top_for("u", "1", {}))
        with mock.patch.object(rank, "latest", return_value=self.latest()):
            self.assertIsNone(rank.top_for("u", "1", {"allow_classes": ["metals"]}))

    def test_new_trades_only_from_the_ten_or_what_the_client_named(self):
        goal = {"plan": {"hard": {"instruments_allow": ["XAUUSD"]}}}
        top = {"top": [{"symbol": "EURUSDm"}], "ranked_at": "2026-12-21T08:00:00+00:00"}
        with mock.patch.object(hunt, "top_10", return_value=top):
            self.assertIsNone(hunt.outside_top_10(goal, "EURUSDm"))
            self.assertIsNone(hunt.outside_top_10(goal, "XAUUSDm"))
            self.assertEqual(hunt.outside_top_10(goal, "GBPUSDm"), top)
        with mock.patch.object(hunt, "top_10", return_value=None):
            self.assertIsNone(hunt.outside_top_10(goal, "GBPUSDm"))


class WhenItRuns(unittest.TestCase):
    """Only while trading is on; at once when it is switched on; closed markets never analysed."""
    def last(self, hours_ago, status="done", shut=False):
        return {"status": status, "started_at": datetime.now(timezone.utc) - timedelta(hours=hours_ago),
                "skipped": [{"name": "EURUSD", "why": "its market is closed"}] if shut else []}

    def due(self, last, just_on=False, fx_open=False):
        key = ("u", "1")
        with mock.patch.object(rank, "latest", return_value=last), \
             mock.patch("market_hours.fx_open", return_value=fx_open):
            return rank.due({key}, {key} if just_on else set())

    def test_nothing_for_an_account_with_trading_off(self):
        with mock.patch.object(rank, "latest", return_value=None):
            self.assertEqual(rank.due(set()), [])

    def test_first_time_and_every_four_hours(self):
        self.assertEqual(self.due(None), [("u", "1")])
        self.assertEqual(self.due(self.last(3)), [])
        self.assertEqual(self.due(self.last(4.1)), [("u", "1")])

    def test_switched_on_means_a_fresh_ranking_now(self):
        self.assertEqual(self.due(self.last(2), just_on=True), [("u", "1")])
        self.assertEqual(self.due(self.last(0.05), just_on=True), [])     # one began 3 minutes ago

    def test_weekend_list_replaced_when_the_week_reopens(self):
        self.assertEqual(self.due(self.last(1, shut=True), fx_open=False), [])
        self.assertEqual(self.due(self.last(1, shut=True), fx_open=True), [("u", "1")])

    def test_closed_markets_are_never_analysed(self):
        class T:
            def instruments(self):
                return [{"symbol": "EURUSD", "category": "forex"}, {"symbol": "BTCUSD", "category": "crypto"},
                        {"symbol": "US30", "category": "indices"}]

            def instrument(self, sym):
                return {}
        with mock.patch("market_hours.fx_open", return_value=False):
            todo, skipped = rank._todo(T())
        self.assertEqual([s for _, s, _ in todo], ["BTCUSD"])
        self.assertIn({"name": "EURUSD", "why": "its market is closed"}, skipped)


class _T:
    def instrument(self, sym):
        return {"volume_min": 0.01, "volume_step": 0.01}


@contextlib.contextmanager
def _conn():
    class C:
        def execute(self, *a, **k):
            return self

        def fetchone(self):
            return {"id": "g"}
    yield C()


class SizedToWhatItChose(unittest.TestCase):
    def fit(self, vol, room, cap=None):
        result = {"symbol": "EURUSD", "volume": vol, "per_lot": {"money_per_price_unit": 100000.0},
                  "sl": {"distance_price": 0.001}, "risk": {"money": vol * 100}}
        with mock.patch.object(guard.db, "connect", _conn), mock.patch.object(guard, "_trader", return_value=_T()), \
             mock.patch("user_session.as_user", lambda uid: contextlib.nullcontext()):
            return guard._fit_result({"user_id": "u"}, "g", result, room, cap)

    def test_a_size_that_fits_is_kept_whole(self):
        r = self.fit(2.0, room=1000.0, cap=200.0)       # 2 lots x 100 per lot = 200, inside 1000
        self.assertEqual(r["use_volume"], 2.0)

    def test_one_that_does_not_fit_is_the_smallest_lot_never_a_fraction(self):
        r = self.fit(5.0, room=230.0, cap=500.0)        # 500 asked, 230 left: not 2.3 lots, 0.01
        self.assertTrue(r["fits_the_goal"])
        self.assertEqual(r["use_volume"], 0.01)
        self.assertIn("smallest lot", r["note_on_size"])

    def test_no_room_even_for_the_smallest_is_still_refused(self):
        r = self.fit(1.0, room=0.5)
        self.assertFalse(r["fits_the_goal"])
        self.assertIsNone(r["use_volume"])


class YenIsNotADollar(unittest.TestCase):
    """21 Dec, Exness MT5: no USDJPY rate was found because the pair is called USDJPYm, so 1 yen
    was taken as 1 dollar and a trade risking about 4.60 was counted as 750 against the goal."""
    def trader(self, names):
        import broker_base

        class T(broker_base.TraderBase):
            def __init__(self):
                pass

            def instruments(self):
                return [{"symbol": n} for n in names]

            def price(self, symbol, side="bid"):
                return {"USDJPYm": 161.74, "USDJPY": 161.74, "USDCADm": 1.4407}[symbol]
        return T()

    def test_found_under_a_broker_suffix(self):
        t = self.trader(["USDJPYm", "USDCADm", "EURUSDm"])
        self.assertAlmostEqual(t.fx_rate("JPY", "USD"), 1 / 161.74, places=8)
        self.assertAlmostEqual(t.fx_rate("CAD", "USD"), 1 / 1.4407, places=8)

    def test_the_exact_name_still_wins(self):
        t = self.trader(["USDJPY", "USDJPYm"])
        self.assertAlmostEqual(t.fx_rate("USD", "JPY"), 161.74)

    def test_a_longer_name_is_not_the_pair(self):
        self.assertIsNone(self.trader(["USDJPYCASHFUTURE"])._pair_price("USD", "JPY"))


class NoQuarterCap(unittest.TestCase):
    def test_gone(self):
        self.assertFalse(hasattr(guard, "ONE_TRADE_SHARE"))
        src = Path(guard.__file__).read_text()
        self.assertNotIn("Sized down to", src)


if __name__ == "__main__":
    unittest.main()
