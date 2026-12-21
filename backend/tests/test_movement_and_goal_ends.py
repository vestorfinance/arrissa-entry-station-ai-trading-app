"""
Continuum aims where the movement is, and every goal that ends is announced.

Reported 17 Dec 2026 by the owner: a desk set to trade everything ran ten "Crypto Scalp"
goals in a row on a weekday afternoon with every class open. Nothing was broken: asked
"which markets are moving?", the model had only its own record to answer from, and that
record was all crypto, so it kept answering "crypto has worked". It now gets each
instrument's movement against its own normal, measured here.

Also asked the same day: a goal that is stopped, or that reaches its target, shows as a
notification card and on the bell, whoever or whatever ended it.

And: a Continuum on full autonomy kept asking. Its goals on an MT5 demo were held for a
paper run and the owner's press, because the account list a goal is set up with came from
the active broker only; the MT5 account was missing, and a missing account counts as real
money. The desk's own switch-on is the client's yes to every goal it starts.

    cd backend && python -m unittest tests.test_movement_and_goal_ends
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from unittest import mock         # noqa: E402

import autopilot_guard as guard   # noqa: E402
import autopilot_plan as planner  # noqa: E402
import continuum                  # noqa: E402


def bars(ranges, start=100.0, step=0.0):
    """Hourly bars, oldest first: each hour moves `step` and spans the given range."""
    out, c = [], start
    for r in ranges:
        o = c
        c = o + step
        out.append({"o": o, "h": max(o, c) + r / 2, "l": min(o, c) - r / 2, "c": c})
    return out


class Movement(unittest.TestCase):

    def test_a_normal_hour_reads_one(self):
        m = continuum.measure(bars([1.0] * 120))
        self.assertAlmostEqual(m["activity_vs_normal"], 1.0, places=1)
        self.assertEqual(m["move_4h"], 0.0)

    def test_busy_last_hours_read_as_busy(self):
        m = continuum.measure(bars([1.0] * 116 + [3.0] * 4))
        self.assertGreater(m["activity_vs_normal"], 2.5)

    def test_classes_compare_on_their_own_normal(self):
        """A coin that always swings hard is not 'moving' for doing what it always does;
        a quiet pair waking up is."""
        coin = continuum.measure(bars([500.0] * 120, start=90000))
        pair = continuum.measure(bars([0.001] * 116 + [0.003] * 4, start=1.08))
        self.assertGreater(pair["activity_vs_normal"], coin["activity_vs_normal"])

    def test_changes_are_measured_in_normal_hours(self):
        m = continuum.measure(bars([0.5] * 120, start=100, step=0.1))
        self.assertGreater(m["move_4h"], 0)
        self.assertGreater(m["move_24h"], m["move_4h"])

    def test_a_coin_big_percent_is_not_a_big_move_for_a_coin(self):
        """A coin swinging 1% an hour that went 4% in four hours did an ordinary day's work; a
        pair that went 0.4% where 0.05% is its normal hour did eight hours' worth. Percent moves
        put the coin first every time; moves in its own normal hours do not."""
        coin = continuum.measure(bars([900.0] * 116 + [900.0] * 4, start=90000, step=0) [:-4]
                                 + bars([900.0] * 4, start=90000, step=900))
        pair = continuum.measure(bars([0.0005] * 116, start=1.08) + bars([0.0005] * 4, start=1.08, step=0.0011))
        self.assertGreater(pair["move_4h"], coin["move_4h"])

    def test_too_few_or_broken_bars_are_not_guessed(self):
        self.assertIsNone(continuum.measure(bars([1.0] * 10)))
        self.assertIsNone(continuum.measure([]))
        self.assertIsNone(continuum.measure([{"o": 1}] * 40))

    def test_the_model_is_told_a_record_is_not_evidence(self):
        s = continuum.SYSTEM
        self.assertIn("markets.movement", s)
        self.assertIn("a class never tried has no record, which is neither for nor against it", s)
        self.assertIn("`your_recent_decisions` are your own earlier words, not evidence", s)
        self.assertIn("never about particular instruments", s)
        self.assertNotIn("—", s)


class OneClassOverAndOver(unittest.TestCase):
    """Crypto Scalp 1 to 15: each chosen because the last ones were crypto and won."""

    def finished(self, classes):
        goals = [{"id": f"g{i}", "realised": 100.0} for i in range(len(classes))]
        return goals, {f"g{i}": c for i, c in enumerate(classes) if c}

    def test_a_streak_is_counted(self):
        goals, traded = self.finished([["crypto"]] * 4)
        self.assertEqual(continuum._streak(goals, traded), ("crypto", 4))

    def test_another_class_ends_it_and_empty_goals_are_skipped(self):
        goals, traded = self.finished([["crypto"], None, ["crypto"], ["fx"], ["crypto"]])
        self.assertEqual(continuum._streak(goals, traded), ("crypto", 2))

    def test_the_record_says_what_was_never_tried(self):
        goals, traded = self.finished([["crypto"]] * 3)
        ctx = {"finished": goals, "traded": traded,
               "instruments": {"by_class": {"fx": ["EURUSD"], "crypto": ["BTCUSD"], "metals": ["XAUUSD"]}}}
        r = continuum._record_by_class(ctx)
        self.assertEqual(r["tried"], {"crypto": {"goals": 3, "net": 300.0, "ended_with_no_trade": 0}})
        self.assertEqual(r["never_tried"], ["fx", "metals"])

    def test_a_goal_that_traded_nothing_counts_where_it_was_aimed(self):
        """Goals 17 to 20 sat on BTC and ETH with nothing to trade: counted nowhere, crypto's
        record showed only its wins."""
        goals, traded = self.finished([None, None, ["crypto"], ["crypto"]])
        aims = {"g0": ["crypto"], "g1": ["crypto"]}
        ctx = {"finished": goals, "traded": traded, "aims": aims, "instruments": {"by_class": {"crypto": []}}}
        self.assertEqual(continuum._record_by_class(ctx)["tried"]["crypto"],
                         {"goals": 4, "net": 400.0, "ended_with_no_trade": 2})
        self.assertEqual(continuum._streak(goals, traded, aims), ("crypto", 4))
        self.assertEqual(continuum._streak(goals, traded), ("crypto", 2))

    def test_the_focus_reaches_the_goal_with_the_broker_suffix(self):
        """'BTCUSDm and ETHUSDm' gave the goal nothing to keep to: it traded whatever its words said."""
        self.assertEqual(continuum.goal_constraints("all", "BTCUSDm and ETHUSDm"), "BTCUSD, ETHUSD")
        self.assertEqual(continuum.goal_constraints("all", "USDJPYm and GBPJPYm"), "GBPJPY, USDJPY")
        self.assertEqual(continuum._classes_in("EURUSD.r and gold"), ["fx", "metals"])
        self.assertEqual(continuum._plain_symbols("crypto and the rest"), "crypto and the rest")

    def test_it_is_challenged_with_the_other_classes_numbers(self):
        goals, traded = self.finished([["crypto"]] * 4)
        ctx = {"room": 1, "running": [], "just_finished": True, "finished": goals, "traded": traded,
               "idle_min": None, "market_open": True, "fx_open": True, "crypto_allowed": True,
               "stalled": [], "gov": {"drawdown_pct": 0},
               "movement": {"busiest_by_class": {
                   "crypto": {"symbol": "ETHUSD", "activity_vs_normal": 2.2, "move_4h": 3.1},
                   "fx": {"symbol": "EURGBP", "activity_vs_normal": 2.7, "move_4h": -1.2}}}}
        row = {"id": "d", "state": {"questions_at": 9e12, "objective": "Grow it 1% a day"},
               "settings": {"questions_every_h": 1, "drawdown_pct": 10}}
        q = continuum._questions(row, ctx)
        self.assertTrue(q[0].startswith("The last 4 goals were all crypto"), q)
        self.assertIn("fx EURGBP: last 4h 2.7 of its own normal", q[0])
        self.assertIn("crypto ETHUSD: last 4h 2.2 of its own normal", q[0])
        self.assertIn("Either can be right", q[0])

    def test_an_objective_naming_instruments_is_put_back(self):
        self.assertTrue(continuum._names_instruments("Generate consistent profits by scalping BTCUSD and ETHUSD"))
        self.assertFalse(continuum._names_instruments("Grow the account 1% a day with small drawdowns on M5"))


class AnswersAreActedOn(unittest.TestCase):
    """09:13: "the next goal could consider FX like USDJPY", then an hour of waiting, because the one
    goal it may run was a flat crypto goal and "the goals it may run are all running"."""

    def ctx(self, holds=0, fx=1.8, status="live"):
        g = {"id": "g21", "title": "Crypto Scalp 21", "status": status,
             "health": {"open_trades_and_orders": holds}}
        return {"room": 0, "running": [g], "just_finished": False, "finished": [], "traded": {},
                "aims_running": {"g21": ["crypto"]}, "idle_min": None, "market_open": True,
                "stalled": [], "gov": {"drawdown_pct": 0},
                "movement": {"busiest_by_class": {
                    "fx": {"symbol": "USDJPYm", "activity_vs_normal": fx, "move_4h": 0.5},
                    "crypto": {"symbol": "XRPUSDm", "activity_vs_normal": 0.71, "move_4h": -0.7}}}}

    def row(self, rotate=False):
        return {"id": "d", "state": {"questions_at": 0 if rotate else 9e12, "question_i": 9},
                "settings": {"questions_every_h": 1, "drawdown_pct": 10}}

    def test_a_flat_goal_in_the_quiet_market_is_put_to_it(self):
        with mock.patch.object(continuum, "save_state"):
            q = continuum._questions(self.row(), self.ctx())
        self.assertTrue(q[0].startswith('"Crypto Scalp 21" holds nothing so far and is aimed at crypto'), q)
        self.assertIn("fx USDJPYm: last 4h 1.8 of its own normal", q[0])
        self.assertIn("keeping it is as valid", q[0])

    def test_not_when_it_holds_a_trade_or_the_gap_is_small(self):
        self.assertEqual(continuum._misaimed(self.ctx(holds=1)), [])
        self.assertEqual(continuum._misaimed(self.ctx(fx=0.85)), [])
        self.assertEqual(continuum._misaimed(self.ctx(status="proposed")), [])

    def test_a_next_goal_question_with_no_room_says_what_to_do(self):
        with mock.patch.object(continuum, "save_state"):
            q = continuum._questions(self.row(rotate=True), self.ctx(fx=0.9))
        focus = [x for x in q if x.startswith("Are goals spread too thin")]
        self.assertTrue(focus and "end it and start the right one in this same reply" in focus[0], q)

    def test_stop_comes_before_start_whatever_the_order(self):
        done = []
        row = {"id": "d", "user_id": "u", "state": {}, "settings": {"max_goals": 1, "objective_mode": "own"}}
        ctx = dict(self.ctx(), gov={"may_start": True}, misaimed_ids=["g21"])
        out = {"actions": [{"type": "create_goal", "focus": "USDJPY", "title": "Tokyo FX scalp"},
                           {"type": "stop_goal", "goal_id": "g21"}], "next_check_minutes": 10}
        with mock.patch.object(continuum, "_stop_goal", side_effect=lambda *a, **k: done.append("stop")), \
                mock.patch.object(continuum, "_make_goal",
                                  side_effect=lambda *a, **k: done.append("start") or {"goal_id": "g22", "started": True}), \
                mock.patch.object(continuum, "_goals", return_value=[]), \
                mock.patch.object(continuum, "log"), mock.patch.object(continuum, "save_state"), \
                mock.patch.object(continuum, "_tell"):
            continuum._act(row, ctx, out)
        self.assertEqual(done, ["stop", "start"])


class ChoosesByTheHoursAhead(unittest.TestCase):
    """With the Trading Sessions read, classes are compared on what the goal's hours usually bring
    from now, and a goal it just started is not replaced on the same numbers."""

    def ctx(self, room=0, made=None, just=False, aimed="fx"):
        g = {"id": "g1", "title": "FX Scalp Active", "status": "live", "health": {"open_trades_and_orders": 0},
             "created_at": made or (datetime.now(timezone.utc) - timedelta(hours=2))}
        return {"room": room, "running": [g] if not room else [], "just_finished": just, "finished": [],
                "traded": {}, "aims_running": {"g1": [aimed]}, "idle_min": None, "market_open": True,
                "stalled": [], "gov": {"drawdown_pct": 0, "may_start": True},
                # the hours just gone say FX; the hours ahead say crypto
                "movement": {"busiest_by_class": {
                    "fx": {"symbol": "USDJPYm", "activity_vs_normal": 1.84, "move_4h": 1.0},
                    "crypto": {"symbol": "BTCUSDm", "activity_vs_normal": 0.7, "move_4h": 0.1}}},
                "session": {"hours_ahead": 6, "best_ahead_by_class": {
                    "fx": {"symbol": "USDJPYm", "expected_ahead": 0.62, "usual_ahead": 0.7, "today": 0.8,
                           "trend": "fading", "next_hours": [1.2, 0.6, 0.5]},
                    "crypto": {"symbol": "BTCUSDm", "expected_ahead": 1.1, "usual_ahead": 1.0, "today": 1.2,
                               "trend": "steady", "next_hours": [1.0, 1.1, 1.0]}}}}

    def row(self):
        return {"id": "d", "state": {"questions_at": 9e12}, "settings": {"questions_every_h": 1, "drawdown_pct": 10}}

    def test_the_hours_ahead_are_what_it_is_shown(self):
        got = continuum._misaimed(self.ctx())
        self.assertEqual([(g["id"], cls, other[0]) for g, cls, _m, other in got], [("g1", "fx", "crypto")])
        with mock.patch.object(continuum, "save_state") as saved:
            q = continuum._questions(self.row(), self.ctx())
        self.assertIn("fx USDJPYm: usually 0.7 of its own average hour over the next 6h, fading", q[0])
        self.assertNotIn("last 4h", q[0])
        saved.assert_called_once_with("d", {"aim_asked": ["g1"]})

    def test_asked_once_per_goal(self):
        row = self.row()
        row["state"]["aim_asked"] = ["g1"]
        with mock.patch.object(continuum, "save_state"):
            q = continuum._questions(row, self.ctx())
        self.assertFalse([x for x in q if "holds nothing so far" in x], q)

    def test_a_goal_it_just_started_is_left_to_work(self):
        self.assertEqual(continuum._misaimed(self.ctx(made=datetime.now(timezone.utc) - timedelta(minutes=5))), [])

    def test_choosing_lists_every_class_in_one_order_whatever_the_numbers(self):
        """Ranked best-first, the list read as an order to follow."""
        orders = []
        for fx in (0.3, 3.0):
            ctx = self.ctx(room=1)
            ctx["session"]["best_ahead_by_class"]["fx"]["expected_ahead"] = fx
            q = continuum._questions(self.row(), ctx)
            pick = [x for x in q if x.startswith("Choosing the next goal.")]
            self.assertTrue(pick, q)
            self.assertIn("Where do you aim it, and what decided it?", pick[0])
            orders.append(pick[0].index("BTCUSDm") < pick[0].index("USDJPYm"))
        self.assertEqual(orders, [True, True])

    def test_the_prompt_informs_and_does_not_steer(self):
        for steer in ("scalping markets", "Choose by", "Aim each goal", "is not the default", "Aim it where",
                      "never pick a class"):
            self.assertNotIn(steer, continuum.SYSTEM)
        self.assertIn("none is preferred", continuum.SYSTEM)
        self.assertIn("do not rank classes against each other on their own", continuum.SYSTEM)

    def test_an_end_already_replaced_does_not_ask_for_a_next_goal(self):
        q = continuum._questions(self.row(), self.ctx(just=True, made=datetime.now(timezone.utc)))
        self.assertFalse([x for x in q if "what should the next goal be" in x], q)
        self.assertTrue([x for x in q if "not a reason to replace one" in x], q)

    def test_a_young_goal_is_kept_when_asked_to_replace_it(self):
        done = []
        row = {"id": "d", "user_id": "u", "state": {}, "settings": {"max_goals": 1, "objective_mode": "own"}}
        ctx = self.ctx(made=datetime.now(timezone.utc) - timedelta(minutes=2))
        out = {"actions": [{"type": "stop_goal", "goal_id": "g1"},
                           {"type": "create_goal", "focus": "fx", "title": "FX Scalp Active"}]}
        with mock.patch.object(continuum, "_stop_goal", side_effect=lambda *a, **k: done.append("stop")), \
                mock.patch.object(continuum, "_make_goal",
                                  side_effect=lambda *a, **k: done.append("start") or {"goal_id": "g2", "started": True}), \
                mock.patch.object(continuum, "_goals", return_value=[{"status": "live"}]), \
                mock.patch.object(continuum, "log") as log, mock.patch.object(continuum, "save_state"), \
                mock.patch.object(continuum, "_tell"):
            continuum._act(row, ctx, out)
        self.assertEqual(done, [])
        self.assertTrue(any("has not had time to work" in str(c) for c in log.call_args_list))


class OneTradeCannotTakeTheWholeRoom(unittest.TestCase):
    """FX Scalp Active put 1,108 of its 1,111.74 loss limit on one EURUSD sell."""

    class T:
        def balance(self):
            return {"equity": 55587.0}

        def point_value(self, sym, vol):
            return {"money_per_price_unit": 100000.0 * vol}

    def goal(self, pct=None):
        return {"id": "g", "plan": {"hard": {"max_loss_money": 1111.74, "max_risk_per_trade_pct": pct}}}

    def test_no_share_of_the_limit_when_the_client_set_none(self):
        # Owner, 21 Dec: the quarter cap (1.4.206) made goals trade too small to reach their target.
        r = guard.risk_room(self.goal(), {"rows": [], "realised": 0}, self.T())
        self.assertAlmostEqual(r["max_next_trade_risk"], 1111.74, places=1)
        self.assertIsNone(r["per_trade_limit"])
        self.assertIsNone(r["per_trade_basis"])
        self.assertFalse(hasattr(guard, "ONE_TRADE_SHARE"))

    def test_the_clients_own_per_trade_limit_wins(self):
        r = guard.risk_room(self.goal(pct=1.0), {"rows": [], "realised": 0}, self.T())
        self.assertAlmostEqual(r["max_next_trade_risk"], 555.87, places=1)

    def test_the_overall_room_still_binds_below_it(self):
        held = {"rows": [{"sl": 1.075, "open_price": 1.07162, "type": 1, "volume": 3.28, "instrument": "EURUSD"}],
                "realised": 0}
        r = guard.risk_room(self.goal(), held, self.T())
        self.assertAlmostEqual(r["max_next_trade_risk"], 1111.74 - 1108.64, places=1)


class GoalEnds(unittest.TestCase):

    def row(self, **kw):
        return {"title": "Crypto Scalp 9", "status": "succeeded", "outcome": "succeeded", **kw}

    def test_target_reached(self):
        self.assertEqual(guard._end_words(self.row()), ("Target reached: Crypto Scalp 9", "notice"))

    def test_loss_limit_is_loud(self):
        t, sound = guard._end_words(self.row(status="aborted", outcome="loss_cap"))
        self.assertTrue(t.startswith("Loss limit hit"))
        self.assertEqual(sound, "alert")

    def test_stopped(self):
        t, _ = guard._end_words(self.row(status="aborted", outcome="stopped"))
        self.assertTrue(t.startswith("Goal stopped"))

    def test_time_up(self):
        t, _ = guard._end_words(self.row(status="expired", outcome="expired"))
        self.assertTrue(t.startswith("Time is up"))

    def test_every_ended_status_is_swept(self):
        self.assertEqual(set(guard.ENDED), {"succeeded", "failed", "aborted", "expired"})


class DeskSaidYes(unittest.TestCase):
    """The shadow-first rule, and the desk's yes that covers it."""

    plan = {"hard": {"accounts": [477951488], "max_loss_money": 50, "target_money": 25}}
    REAL = "real-money account"

    def refusals(self, snapshot, real_ok):
        with mock.patch.object(planner, "_metered", return_value=False):
            return " ".join(planner.refusals("u", self.plan, snapshot, "live", real_ok=real_ok))

    def test_a_missing_account_still_counts_as_real_money(self):
        snap = {"accounts": [{"account": "11001294862", "real": False}], "stats": {"equity": 1000}}
        self.assertIn(self.REAL, self.refusals(snap, real_ok=False))

    def test_the_desk_yes_covers_it(self):
        snap = {"accounts": [{"account": "11001294862", "real": False}], "stats": {"equity": 1000}}
        self.assertNotIn(self.REAL, self.refusals(snap, real_ok=True))

    def test_the_desk_yes_covers_nothing_else(self):
        snap = {"accounts": [], "stats": {"equity": 1000}}
        plan = {"hard": {"accounts": [477951488], "max_loss_money": 0, "target_money": 25}}
        with mock.patch.object(planner, "_metered", return_value=False):
            out = " ".join(planner.refusals("u", plan, snap, "live", real_ok=True))
        self.assertIn("loss limit is required", out)

    def test_a_demo_listed_by_its_own_broker_is_a_demo(self):
        snap = {"accounts": [{"account": "477951488", "real": False}], "stats": {"equity": 1000}}
        self.assertNotIn(self.REAL, self.refusals(snap, real_ok=False))

    def test_the_goal_account_is_read_from_every_broker(self):
        import agent
        import autopilot_api
        every = [{"account": "11001294862", "real": False, "type": "Demo"},
                 {"account": "477951488", "real": False, "type": "EntryStation2", "currency": "USD"}]
        active_only = [{"account": "11001294862", "type": "Demo", "real": False}]

        def tool(name, args, uid):
            return active_only if name == "list_accounts" else {}
        with mock.patch.object(agent, "execute_tool", side_effect=tool), \
             mock.patch.object(autopilot_api, "_user_accounts", return_value=every), \
             mock.patch.object(planner, "default_approval", return_value=None), \
             mock.patch.object(planner, "default_style", return_value=None):
            snap = planner.read_account("u", "477951488")
        mine = [a for a in snap["accounts"] if a["account"] == "477951488"]
        self.assertEqual(len(mine), 1)
        self.assertIs(mine[0]["real"], False)
        self.assertFalse(planner._is_real(snap, 477951488))


if __name__ == "__main__":
    unittest.main()
