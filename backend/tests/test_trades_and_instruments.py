"""
A goal's trades show what they came to, and a goal on "everything" watches more than
currency pairs, on any broker.

Reported 17 Dec 2026 by a Community user on the MT5 Gateway: two Autopilot trades,
one in profit, listed as Closed with a dash for a result and 0 trades, 0 won, 0 lost;
and Continuum on "All" watching only currency pairs. Three causes:

- MT5 stamps deal history in the broker's server time. Exness runs UTC, most others
  GMT+2/+3, so a close asked for "opened until now" was two hours out of view, and
  the goal gave up asking after two hours.
- A goal that had ended (stopped, finished, ended by Continuum) was never asked again.
- The screen spoke Exness's names (US30, USTEC, DE30, USOIL). A broker calling them
  DJ30, NAS100, GER40 and WTI had them dropped without a word, and Continuum's own
  "What it may trade" never reached the goals it started.

    cd backend && python -m unittest tests.test_trades_and_instruments
"""
from __future__ import annotations

import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import autopilot_guard as guard   # noqa: E402
import autopilot_hunt as hunt     # noqa: E402
import autopilot_plan as planner  # noqa: E402
import continuum                  # noqa: E402


class Broker:
    """A trader with another broker's names: no crypto, the Dow as DJ30 and so on."""

    def __init__(self, names):
        self.names = names

    def instruments(self):
        return [{"symbol": n, "international": n} for n in self.names]


OTHER_BROKER = Broker(["EURUSD.r", "GBPUSD.r", "USDJPY.r", "AUDUSD.r", "USDCAD.r", "NZDUSD.r",
                       "GOLD", "SILVER", "DJ30", "NAS100", "SPX500", "GER40.cash", "WTI",
                       "UK100", "AAPL"])
EXNESS = Broker(["EURUSDm", "GBPUSDm", "USDJPYm", "AUDUSDm", "USDCADm", "XAUUSDm", "XAGUSDm",
                 "US500m", "USTECm", "US30m", "US30_x10m", "DE30m", "USOILm", "BTCUSDm", "ETHUSDm"])


def goal(**hard):
    return {"plan": {"hard": hard, "soft": {}}}


class OtherBrokersNames(unittest.TestCase):
    def test_everything_is_more_than_currency_pairs(self):
        rep = hunt.universe_report(goal(), OTHER_BROKER)
        watching = {w["symbol"]: w["class"] for w in rep["watching"]}
        for sym, cls in (("GOLD", "metals"), ("SILVER", "metals"), ("DJ30", "indices"),
                         ("NAS100", "indices"), ("SPX500", "indices"), ("GER40.cash", "indices"),
                         ("WTI", "energy"), ("EURUSD.r", "fx")):
            self.assertEqual(watching.get(sym), cls, sym)
        out = {x["name"]: x["why"] for x in rep["left_out"]}
        self.assertIn("BTCUSD", out)
        self.assertIn("does not offer", out["BTCUSD"])

    def test_exness_keeps_its_own_names(self):
        rep = hunt.universe_report(goal(), EXNESS)
        syms = [w["symbol"] for w in rep["watching"]]
        self.assertIn("US30m", syms)
        self.assertNotIn("US30_x10m", syms)        # the plain contract, not a variant
        self.assertIn("XAUUSDm", syms)
        self.assertEqual(len(syms), len(hunt.DEFAULT_UNIVERSE))
        self.assertEqual(rep["left_out"], [])

    def test_a_plan_in_exness_names_holds_on_another_broker(self):
        hard = {"instruments_allow": ["US30", "XAUUSD"]}
        self.assertTrue(hunt.allowed("DJ30", hard))
        self.assertTrue(hunt.allowed("GOLD", hard))
        self.assertFalse(hunt.allowed("NAS100", hard))
        self.assertFalse(hunt.allowed("EURUSD.r", hard))
        ban = {"instruments_deny": ["XAUUSD"]}
        self.assertFalse(hunt.allowed("GOLD", ban))
        self.assertTrue(hunt.allowed("SILVER", ban))

    def test_classes_know_other_names(self):
        for sym in ("DJ30", "NAS100", "[DJI30]", "GER40.cash", "US100", "SPX500"):
            self.assertTrue(hunt.in_class(sym, "indices"), sym)
        self.assertTrue(hunt.in_class("WTI", "energy"))
        self.assertTrue(hunt.in_class("GOLD", "metals"))
        self.assertFalse(hunt.in_class("USOIL", "indices"))
        self.assertFalse(hunt.in_class("USTEC", "fx"))
        self.assertTrue(hunt.in_class("EURUSD.r", "fx"))

    def test_indices_only_screens_indices_and_says_why_the_rest_are_out(self):
        rep = hunt.universe_report(goal(allow_classes=["indices"]), OTHER_BROKER)
        self.assertTrue(rep["watching"])
        self.assertTrue(all(w["class"] == "indices" for w in rep["watching"]))
        self.assertIn("UK100", [w["symbol"] for w in rep["watching"]])   # an extra for the class
        out = {x["name"]: x["why"] for x in rep["left_out"]}
        self.assertEqual(out.get("EURUSD.r"), "outside what this goal may trade")

    def test_typed_in_other_names_is_kept(self):
        c = planner.parse_constraints("only GER40 and US100")
        self.assertEqual(sorted(c["allow"]), ["DE40", "USTEC"])
        self.assertTrue(hunt.allowed("GER40.cash", {"instruments_allow": c["allow"]}))

    def test_offer_lists_by_class(self):
        o = hunt.offer(OTHER_BROKER, continuum.mandate_limits("all, no crypto"))
        self.assertIn("indices", o["by_class"])
        self.assertIn("DJ30", o["by_class"]["indices"])
        self.assertNotIn("crypto", o["by_class"])
        self.assertIn("BTCUSD", o["not_on_this_broker"])


EXNESS_ALL = Broker([n + "m" for n in list(hunt.DEFAULT_UNIVERSE)
                     + [x for c in hunt.CLASS_EXTRAS.values() for x in c]])


class NeverNarrowOnAll(unittest.TestCase):
    """Owner, 18 Dec: "once the autopilot is fixated on a certain set of instruments it stops
    looking at other potential markets when the rule says all"."""

    def picked(self, *names, **hard):
        return {"plan": {"hard": hard, "soft": {"watch_instruments": list(names)}}}

    def test_its_own_picks_stay_and_the_rest_is_screened_in_turns(self):
        g = self.picked("EURUSD", "GBPUSD")
        seen = set()
        for turn in range(12):
            rep = hunt.universe_report(g, EXNESS_ALL, turn=turn)
            syms = [w["symbol"] for w in rep["watching"]]
            self.assertEqual(syms[:2], ["EURUSDm", "GBPUSDm"])
            self.assertEqual(len(syms), hunt.MAX_SYMBOLS)
            seen |= set(syms)
        for sym in ("BTCUSDm", "SOLUSDm", "XRPUSDm", "EURJPYm", "UK100m", "XNGUSDm", "XAUUSDm"):
            self.assertIn(sym, seen)
        self.assertEqual(len(seen), len(EXNESS_ALL.names))

    def test_many_picks_still_leave_room_for_the_rest(self):
        names = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "NZDUSD", "USDCHF", "EURJPY", "GBPJPY",
                 "EURGBP", "AUDJPY", "EURAUD"]
        rep = hunt.universe_report(self.picked(*names), EXNESS_ALL, turn=0)
        self.assertEqual(len(rep["own_picks"]), hunt.MAX_SYMBOLS - hunt.ROTATE_MIN_SLOTS)
        self.assertTrue(any(w["class"] != "fx" for w in rep["watching"]))

    def test_the_clients_own_limit_still_binds(self):
        seen = set()
        for turn in range(6):
            rep = hunt.universe_report(self.picked("EURUSD", allow_classes=["fx"]), EXNESS_ALL, turn=turn)
            seen |= {w["class"] for w in rep["watching"]}
        self.assertEqual(seen, {"fx"})

    def test_a_continuum_focus_is_where_it_starts_not_a_limit(self):
        said = {}
        replies = iter([{"question": {"key": "objective"}}, {"question": {"key": "constraints"}},
                        {"plan": {"x": 1}}])

        def intake(gid, body, user):
            said[body["key"]] = body["value"]
            return {} if body["key"] == "target" else next(replies)
        row = {"id": "d", "user_id": "u", "settings": {**continuum.DEFAULTS, "account": "1", "instruments": "all",
                                                         "start_goals": "ask"}}
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        conn.execute.return_value.fetchone.return_value = {"plan_hash": "h", "status": "proposed"}
        import autopilot_api
        with mock.patch.object(continuum, "_user", return_value={"id": "u"}), \
                mock.patch.object(autopilot_api, "create", return_value={"goal": {"id": "g"}}), \
                mock.patch.object(autopilot_api, "intake", side_effect=intake), \
                mock.patch.object(continuum.db, "connect", return_value=conn):
            continuum._make_goal(row, "USDJPYm and GBPJPYm", "Scalp the yen crosses", "Yen scalp")
        self.assertEqual(said["constraints"], "nothing")
        self.assertIn("Starting focus: USDJPY and GBPJPY", said["objective"])
        self.assertIn("anything the client allows stays open to it", said["objective"])


class Quoting(Broker):
    """A broker with prices and bars: every bar spans 1.0, so a spread reads straight as x ATR."""

    def __init__(self, names, spreads, modes=None):
        super().__init__(names)
        self.account = "777"
        self.spreads, self.modes = spreads, modes or {}

    def price(self, sym, side):
        return 100.0 + (self.spreads.get(sym, 0.05) if side == "ask" else 0.0)

    def raw_candles(self, sym, tf, n, side):
        return [{"t": i, "o": 100.0, "h": 100.5, "l": 99.5, "c": 100.0} for i in range(n)]

    def instrument(self, sym):
        return {"digits": 5, "volume_min": 0.01, "trade_mode": self.modes.get(sym, "full")}

    def point_value(self, sym, vol):
        return {"money_per_price_unit": 1.0}


class CostlyOrClosedMarkets(unittest.TestCase):
    """Owner, 18 Dec: "avoid those with humongous amounts of dollars in spread and/or straight up
    untradable markets". Measured that day on M5: XRP 7.1x its normal bar, SOL 5.7x."""

    def setUp(self):
        hunt._skip.clear()
        self.t = Quoting(["EURUSDm", "XRPUSDm", "SOLUSDm", "BTCUSDm", "XAUUSDm"],
                         {"XRPUSDm": 7.1, "SOLUSDm": 0.2}, modes={"SOLUSDm": "close_only"})
        self.goal = {"plan": {"hard": {}, "soft": {"style": "scalp", "watch_instruments": ["EURUSD"]}}}

    def scan(self, goal=None):
        with mock.patch.object(hunt.market_hours, "is_open", return_value=True):
            return hunt.scan(goal or self.goal, self.t)

    def test_a_costly_or_closed_market_leaves_the_rotation_and_says_why(self):
        out = self.scan()
        on = [r["symbol"] for r in out["board"]]
        self.assertIn("BTCUSDm", on)
        self.assertNotIn("XRPUSDm", on)
        self.assertNotIn("SOLUSDm", on)
        why = {x["symbol"]: x["why"] for x in out["too_costly"]}
        self.assertIn("7.1x its normal M5 bar", why["XRPUSDm"])
        self.assertEqual(why["SOLUSDm"], "the broker allows no new trades on it")
        rep = hunt.universe_report(self.goal, self.t)
        self.assertNotIn("XRPUSDm", [w["symbol"] for w in rep["watching"]])
        self.assertIn("XRPUSDm", {x["name"] for x in rep["left_out"]})
        self.assertTrue(hunt.skipped("777", "XRPUSDm"))          # what Continuum asks, by account
        self.assertIsNone(hunt.skipped("888", "XRPUSDm"))

    def test_the_goals_own_account_is_the_key(self):
        g = {"plan": {"hard": {"accounts": ["555"]}, "soft": {"style": "scalp"}}}
        self.scan(g)
        self.assertTrue(hunt.skipped("555", "XRPUSDm"))
        self.assertIsNone(hunt.skipped("777", "XRPUSDm"))
        self.assertNotIn("XRPUSDm", [w["symbol"] for w in hunt.universe_report(g, self.t)["watching"]])

    def test_it_is_measured_again_later(self):
        self.scan()
        for v in hunt._skip.values():
            v["until"] = time.time() - 1
        rep = hunt.universe_report(self.goal, self.t)
        self.assertIn("XRPUSDm", [w["symbol"] for w in rep["watching"]])

    def test_its_own_pick_stays_with_the_reason_in_front_of_it(self):
        g = {"plan": {"hard": {}, "soft": {"style": "scalp", "watch_instruments": ["XRPUSD"]}}}
        out = self.scan(g)
        self.assertIn("XRPUSDm", [r["symbol"] for r in out["board"]])
        mine = next(x for x in out["too_costly"] if x["symbol"] == "XRPUSDm")
        self.assertTrue(mine["kept_as_your_pick"])
        self.assertIn("7.1x its normal M5 bar", mine["why"])
        self.assertNotIn("_atr", out["board"][0])

    def test_a_quote_with_no_spread_is_read_again_not_taken_as_free(self):
        # MT5's first answer for a market it has just started following: ask = bid.
        first = {"XPTUSDm": True}
        price = self.t.price

        def late(sym, side):
            if sym == "XPTUSDm" and side == "ask" and first.pop(sym, False):
                return 100.0
            return price(sym, side)
        self.t.names.append("XPTUSDm")
        self.t.spreads["XPTUSDm"] = 2.0
        self.t.price = late
        out = self.scan()
        self.assertNotIn("XPTUSDm", [r["symbol"] for r in out["board"]])
        self.assertIn("2.0x its normal M5 bar", {x["symbol"]: x["why"] for x in out["too_costly"]}["XPTUSDm"])

    def test_a_quote_that_never_shows_a_spread_is_left_unknown(self):
        self.t.spreads["BTCUSDm"] = 0.0
        out = self.scan()
        row = next(r for r in out["board"] if r["symbol"] == "BTCUSDm")
        self.assertIsNone(row["spread_atr"])

    def test_a_longer_timeframe_can_carry_the_same_spread(self):
        swing = {"plan": {"hard": {}, "soft": {"style": "swing"}}}
        self.t.spreads["XRPUSDm"] = 0.3
        out = self.scan(swing)
        self.assertIn("XRPUSDm", [r["symbol"] for r in out["board"]])


class ContinuumMandate(unittest.TestCase):
    def read(self, text):
        return planner.parse_constraints(text)

    def test_mandate_bans_reach_every_goal(self):
        c = self.read(continuum.goal_constraints("all, no crypto", "all"))
        self.assertEqual(c["deny_classes"], ["crypto"])
        self.assertEqual(c["allow"] + c["allow_classes"], [])

    def test_focus_outside_the_mandate_gives_way(self):
        c = self.read(continuum.goal_constraints("forex, indices, no crypto", "gold"))
        self.assertEqual(sorted(c["allow_classes"]), ["fx", "indices"])
        self.assertEqual(c["allow"], [])
        self.assertIn("crypto", c["deny_classes"])

    def test_focus_inside_the_mandate_is_kept(self):
        c = self.read(continuum.goal_constraints("forex, indices", "EURUSD and US30"))
        self.assertEqual(sorted(c["allow"]), ["EURUSD", "US30"])

    def test_open_mandate_takes_the_focus(self):
        self.assertEqual(continuum.goal_constraints("all", "all"), "nothing")
        c = self.read(continuum.goal_constraints("all", "gold and indices"))
        self.assertEqual(c["allow"], ["XAUUSD"])
        self.assertEqual(c["allow_classes"], ["indices"])

    def test_page_words(self):
        self.assertEqual(continuum.trades_words({}), "Everything it is allowed")
        self.assertEqual(continuum.trades_words({"allow_classes": ["fx", "indices"], "deny_classes": ["crypto"]}),
                         "Currencies, Indices, not crypto")


class AskingForTheFigure(unittest.TestCase):
    def setUp(self):
        guard._figure_tried.clear()

    def test_never_seen_closed_is_asked_at_once(self):
        self.assertTrue(guard._figure_due("g", "1", None))
        self.assertTrue(guard._figure_due("g", "1", None))

    def test_first_two_minutes_every_pass(self):
        at = datetime.now(timezone.utc) - timedelta(seconds=20)
        self.assertTrue(guard._figure_due("g", "2", at))
        self.assertTrue(guard._figure_due("g", "2", at))

    def test_past_two_hours_it_still_asks_every_ten_minutes(self):
        at = datetime.now(timezone.utc) - timedelta(hours=5)
        self.assertTrue(guard._figure_due("g", "3", at))       # the old code gave up here
        self.assertFalse(guard._figure_due("g", "3", at))
        guard._figure_tried[("g", "3")] = time.monotonic() - 601
        self.assertTrue(guard._figure_due("g", "3", at))

    def test_after_two_weeks_it_stops(self):
        at = datetime.now(timezone.utc) - timedelta(days=guard.FIGURE_GIVE_UP_DAYS + 1)
        self.assertFalse(guard._figure_due("g", "4", at))


class RunningOnTheCard(unittest.TestCase):
    """The goals list shows what is running on open trades, from the money loop's last read."""

    def setUp(self):
        guard._live_pl.clear()

    def test_a_good_read_is_remembered(self):
        guard._remember_pl("g1", {"ok": True, "floating": 12.4, "open": 1})
        self.assertEqual(guard.live_pl("g1")["floating"], 12.4)

    def test_a_failed_read_is_not(self):
        guard._remember_pl("g2", {"ok": False, "floating": None})
        self.assertIsNone(guard.live_pl("g2"))

    def test_an_old_read_is_not_shown(self):
        guard._remember_pl("g3", {"ok": True, "floating": 5.0, "open": 1})
        guard._live_pl["g3"]["at"] -= guard.LIVE_PL_MAX_AGE_S + 1
        self.assertIsNone(guard.live_pl("g3"))


class MT5ServerClock(unittest.TestCase):
    def test_deal_window_covers_a_server_clock_off_utc(self):
        mt = ROOT.parent / "modules" / "metatrader" / "backend"
        if not (mt / "mt_trader.py").exists():
            self.skipTest("metatrader module not present")
        src = (mt / "mt_trader.py").read_text()
        body = src[src.index("def closed_position"):src.index("def quote_age")]
        self.assertIn("pad = 86400", body)
        self.assertIn("now_s + pad", body)
        self.assertIn("- pad", body)


if __name__ == "__main__":
    unittest.main()
