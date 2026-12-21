"""Life Tokens: the arithmetic, the refusals and death, with the database replaced by a dict."""
import contextlib
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import life  # noqa: E402


class _Conn:
    def commit(self):
        pass


class Fake:
    """One account with Life Tokens on, its state kept in memory."""

    def __init__(self, settings=None, basis=10_000.0, enabled=True):
        self.master = True
        self.row = {"enabled": enabled, "basis_balance": basis,
                    "settings": life.clean(settings or {}, None)}
        self.states, self.events, self.buried, self.notices = {}, [], [], []

    def state(self, conn, user_id, account, agent, total, lock=False):
        st = self.states.setdefault(agent, {"parts": life._full_parts(total), "alive": True,
                                            "died_at": None, "day": life._today(), "used_today": 0})
        return {**st, "parts": dict(st["parts"])}

    def save(self, conn, user_id, account, agent, st):
        self.states[agent] = {**st, "parts": dict(st["parts"])}

    def event(self, conn, user_id, account, agent, kind, action, amount, part, left, note):
        self.events.append((agent, kind, action, round(amount, 4), part))

    @contextlib.contextmanager
    def patched(self):
        with mock.patch.object(life, "account_row", lambda u, a: dict(self.row)), \
             mock.patch.object(life, "master_on", lambda u: self.master), \
             mock.patch.object(life, "_state", self.state), \
             mock.patch.object(life, "_save", self.save), \
             mock.patch.object(life, "_event", self.event), \
             mock.patch.object(life, "_on_death", lambda u, a, ag, *c: self.buried.append((a, ag))), \
             mock.patch.object(life, "_notify", lambda u, key, title, body, sound="notice": self.notices.append((key.split(":")[0], title))), \
             mock.patch.object(life.db, "connect", lambda: contextlib.nullcontext(_Conn())):
            yield self


class Arithmetic(unittest.TestCase):
    def test_parts_add_up(self):
        self.assertAlmostEqual(sum(life._full_parts(1000).values()), 1000)
        self.assertAlmostEqual(sum(v["share"] for v in life.PARTS.values()), 1.0)

    def test_take_spills_to_heart_then_largest(self):
        parts = {"heart": 400.0, "brain": 1.0, "arms": 300.0, "eyes": 100.0}
        taken = life._take(parts, "brain", 3.0)
        self.assertEqual(taken, [("brain", 1.0), ("heart", 2.0)])
        parts = {"heart": 1.0, "brain": 0.0, "arms": 300.0, "eyes": 100.0}
        taken = life._take(parts, "brain", 5.0)
        self.assertEqual(taken, [("heart", 1.0), ("arms", 4.0)])

    def test_take_never_below_zero(self):
        parts = {"heart": 1.0, "brain": 1.0, "arms": 1.0, "eyes": 1.0}
        life._take(parts, "arms", 100)
        self.assertTrue(all(v == 0 for v in parts.values()))

    def test_give_heart_first_never_past_full(self):
        parts = {"heart": 100.0, "brain": 100.0, "arms": 300.0, "eyes": 50.0}
        given = life._give(parts, 1000.0, 1000.0)
        self.assertAlmostEqual(given, 450.0)
        self.assertEqual({k: round(v, 6) for k, v in parts.items()}, life._full_parts(1000))
        parts = {"heart": 100.0, "brain": 100.0, "arms": 300.0, "eyes": 100.0}
        life._give(parts, 50.0, 1000.0)
        self.assertAlmostEqual(parts["heart"], 150.0)
        self.assertAlmostEqual(parts["brain"], 100.0)

    def test_per_dollar_follows_the_balance(self):
        s = life.default_settings()["autopilot"]
        self.assertAlmostEqual(life.per_dollar(s, 10_000), 5.0)       # 10% of 10k = all 5000 life
        self.assertAlmostEqual(life.per_dollar(s, 1_000), 50.0)
        self.assertIsNone(life.per_dollar(s, 0))

    def test_action_of(self):
        self.assertEqual(life.action_of("place_order"), "open_trade")
        self.assertEqual(life.action_of("analysis_full_market"), "analysis")
        self.assertEqual(life.action_of("close"), "close")
        self.assertIsNone(life.action_of("account_stats"))


class Settings(unittest.TestCase):
    def test_defaults_fill_and_limits_refuse(self):
        s = life.clean({"autopilot": {"life": 500, "costs": {"open_trade": 2, "nonsense": 9}}})
        self.assertEqual(s["autopilot"]["life"], 500)
        self.assertEqual(s["autopilot"]["costs"]["open_trade"], 2)
        self.assertNotIn("nonsense", s["autopilot"]["costs"])
        self.assertEqual(s["continuum"]["costs"]["start_goal"], 10.0)
        with self.assertRaises(ValueError):
            life.clean({"autopilot": {"death_loss_pct": 0}})
        with self.assertRaises(ValueError):
            life.clean({"continuum": {"costs": {"decide": "a lot"}}})

    def test_changes_keep_what_was_there(self):
        cur = life.clean({"autopilot": {"heal_pct": 10}})
        s = life.clean({"autopilot": {"life": 2000}}, cur)
        self.assertEqual(s["autopilot"]["heal_pct"], 10)


class Agents(unittest.TestCase):
    def test_off_means_nothing(self):
        f = Fake(enabled=False)
        with f.patched():
            self.assertIsNone(life.before("u", "1", "autopilot", "open_trade"))
            self.assertIsNone(life.charge("u", "1", "autopilot", "open_trade"))
            self.assertIsNone(life.brief("u", "1", "autopilot"))
            self.assertIsNone(life.may_start("u", "1"))
        self.assertEqual(f.states, {})

    def test_master_switch_off_means_nothing_anywhere(self):
        f = Fake()
        f.master = False
        with f.patched():
            self.assertIsNone(life.charge("u", "1", "autopilot", "open_trade"))
            self.assertIsNone(life.brief("u", "1", "autopilot"))
            self.assertIsNone(life.status("u", "1", "autopilot"))
            self.assertTrue(life.status("u", "1", "autopilot", master=False)["alive"])
        self.assertNotIn("used_today", str(f.events))

    def test_off_until_the_owner_switches_it_on(self):
        class C:
            def __init__(self, row): self.row = row
            def execute(self, *a): return self
            def fetchone(self): return self.row
            def commit(self): pass
        with mock.patch.object(life.db, "connect", lambda: contextlib.nullcontext(C(None))):
            self.assertFalse(life.master_on("u"))
        with mock.patch.object(life.db, "connect", lambda: contextlib.nullcontext(C({"enabled": True}))):
            self.assertTrue(life.master_on("u"))

    def test_schema_starts_off_and_keeps_owners_already_on(self):
        sql = open(os.path.join(os.path.dirname(__file__), "..", "schema.sql")).read()
        table = sql.split("CREATE TABLE IF NOT EXISTS life_user")[1].split(");")[0]
        self.assertIn("enabled     BOOLEAN NOT NULL DEFAULT FALSE", table)
        self.assertIn("FROM life_accounts WHERE enabled", sql)
        self.assertIn("SET DEFAULT FALSE", sql)
        src = open(life.__file__).read()
        self.assertNotIn("NOT u.enabled", src)
        self.assertIn("JOIN life_user u ON u.user_id = g.user_id AND u.enabled", src)

    def test_charge_takes_from_the_paying_part(self):
        f = Fake()
        with f.patched():
            r = life.charge("u", "1", "autopilot", "open_trade")
        self.assertEqual(r["cost"], 5.0)
        self.assertEqual(r["paid_by"], ["arms"])
        self.assertAlmostEqual(f.states["autopilot"]["parts"]["arms"], 1495.0)
        self.assertAlmostEqual(f.states["autopilot"]["used_today"], 5.0)
        self.assertIn("5 life", life.line(r))

    def test_loss_strikes_the_heart_and_not_the_allowance(self):
        f = Fake()
        with f.patched():
            r = life.charge("u", "1", "autopilot", "loss", amount=120.0, kind="loss")
        self.assertEqual(r["paid_by"], ["heart"])
        self.assertAlmostEqual(f.states["autopilot"]["parts"]["heart"], 1880.0)
        self.assertEqual(f.states["autopilot"]["used_today"], 0)

    def test_daily_allowance_refuses_but_never_a_close(self):
        f = Fake({"autopilot": {"daily_allowance": 6}})
        with f.patched():
            self.assertIsNone(life.before("u", "1", "autopilot", "open_trade"))
            life.charge("u", "1", "autopilot", "open_trade")
            why = life.before("u", "1", "autopilot", "open_trade")
            self.assertIn("today", why)
            for a in ("close", "cancel", "modify"):
                self.assertIsNone(life.before("u", "1", "autopilot", a))

    def test_an_action_that_would_kill_is_refused(self):
        f = Fake({"autopilot": {"life": 10, "daily_allowance": 0}})
        with f.patched():
            f.states["autopilot"] = {"parts": {"heart": 2, "brain": 0, "arms": 1, "eyes": 0}, "alive": True,
                                     "died_at": None, "day": life._today(), "used_today": 0}
            self.assertIn("kill you", life.before("u", "1", "autopilot", "open_trade"))

    def test_death_when_life_runs_out(self):
        f = Fake({"autopilot": {"life": 100}}, basis=1000.0)
        with f.patched():
            r = life.charge("u", "1", "autopilot", "loss", amount=500.0, kind="loss")
            self.assertTrue(r["died"])
            self.assertFalse(f.states["autopilot"]["alive"])
            self.assertEqual(f.buried, [("1", "autopilot")])
            self.assertIn("dead", life.before("u", "1", "autopilot", "close"))
            self.assertIn("Revive", life.may_start("u", "1", "autopilot"))
            self.assertIsNone(life.may_start("u", "1", "continuum"))
            self.assertEqual(life.charge("u", "1", "autopilot", "open_trade"), {"cost": 0, "dead": True})
            self.assertIn("dead", life.brief("u", "1", "autopilot"))

    def test_defaults(self):
        d = life.default_settings()
        for agent in life.AGENTS:
            self.assertEqual(d[agent]["life"], 5000.0)
            self.assertEqual(d[agent]["daily_allowance"], 500.0)

    def test_low_health_and_allowance_are_told_once(self):
        f = Fake({"autopilot": {"life": 100, "daily_allowance": 10}}, basis=1000.0)
        with f.patched():
            life.charge("u", "1", "autopilot", "loss", amount=55.0, kind="loss")    # 100 -> 45: below half
            life.charge("u", "1", "autopilot", "loss", amount=1.0, kind="loss")     # still below half: not again
            life.charge("u", "1", "autopilot", "open_trade")                        # 5 of 10 today
            life.charge("u", "1", "autopilot", "open_trade")                        # 10 of 10: spent
            life.charge("u", "1", "autopilot", "loss", amount=20.0, kind="loss")    # 34 -> 14: below a quarter
        kinds = [k for k, _t in f.notices]
        self.assertEqual(kinds, ["life-low", "life-allow", "life-low"])

    def test_brief_tells_it_everything(self):
        f = Fake()
        with f.patched():
            b = life.brief("u", "1", "continuum")
        self.assertEqual(set(b["body"]), set(life.PARTS))
        self.assertIn("start_goal", b["costs"])
        self.assertIn("each $1 lost", b["money"])
        self.assertTrue(b["alive"])
        self.assertNotIn("—", str(b))

    def test_feedback_names_what_took_its_life(self):
        from datetime import datetime, timezone
        groups = [{"kind": "loss", "action": "loss", "amount": -300.0, "n": 3},
                  {"kind": "action", "action": "open_trade", "amount": -50.0, "n": 10},
                  {"kind": "mistake", "action": "mistake", "amount": -150.0, "n": 1},
                  {"kind": "heal", "action": "profit", "amount": 40.0, "n": 2}]
        hits = [{"kind": "loss", "action": "loss", "amount": -200.0, "at": datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc),
                 "note": "Gold scalp: trade lost $40.00"}]

        class C(_Conn):
            calls = 0

            def execute(self, sql, args=()):
                C.calls += 1
                rows = groups if C.calls == 1 else hits
                return mock.Mock(fetchall=lambda: rows)
        with mock.patch.object(life.db, "connect", lambda: contextlib.nullcontext(C())):
            fb = life.feedback("u", "1", "autopilot", 5000.0)
        took = fb["what_took_your_life"]
        self.assertIn("500.0 life (10% of your 5,000)", took["total"])
        self.assertTrue(took["by_cause"][0].startswith("300.0 (60%): money lost on closed trades, 3 times"))
        self.assertIn("each market order, 10 times", took["by_cause"][2])
        self.assertIn("Gold scalp: trade lost $40.00", fb["biggest_hits"][0])
        self.assertIn("money made on closed trades", fb["what_gave_life_back"][0])

    def test_trajectory_shows_the_path(self):
        from datetime import timedelta
        today = life._today()
        rows = [{"day": today - timedelta(days=d), "life_after": v} for d, v in ((6, 4900.0), (4, 4700.0), (1, 4400.0))]

        class C(_Conn):
            calls = 0

            def execute(self, sql, args=()):
                C.calls += 1
                return mock.Mock(fetchall=lambda: rows, fetchone=lambda: None)
        with mock.patch.object(life.db, "connect", lambda: contextlib.nullcontext(C())):
            t = life.trajectory("u", "1", "autopilot", 5000.0, 4300.0)
        self.assertEqual(len(t["by_day"]), 7)                       # from its first day here to today
        self.assertIn("4,900 (-100)", t["by_day"][0])
        self.assertIn("4,300", t["by_day"][-1])
        self.assertIn("-600 (from 4,900 to 4,300), about -100 a day", t["last_7_days"])
        self.assertIn("runs out in about 43 days", t["if_this_pace_holds"])

    def test_trajectory_rising(self):
        from datetime import timedelta
        today = life._today()
        rows = [{"day": today - timedelta(days=3), "life_after": 4000.0}]

        class C(_Conn):
            def execute(self, sql, args=()):
                return mock.Mock(fetchall=lambda: rows, fetchone=lambda: {"life_after": 3900.0})
        with mock.patch.object(life.db, "connect", lambda: contextlib.nullcontext(C())):
            t = life.trajectory("u", "1", "autopilot", 5000.0, 4600.0)
        self.assertIn("grows about", t["if_this_pace_holds"])

    def test_heal_never_past_full(self):
        f = Fake()
        with f.patched():
            life.charge("u", "1", "autopilot", "loss", amount=50.0, kind="loss")
            r = life.heal("u", "1", "autopilot", 80.0, "profit")
        self.assertAlmostEqual(r["healed"], 50.0)
        self.assertAlmostEqual(r["left"], 5000.0)


class Mistakes(unittest.TestCase):
    def bars(self, *hl):
        return [{"high": h, "low": l} for h, l in hl]

    def test_verdict_buy(self):
        self.assertEqual(life.verdict("buy", 90, 110, self.bars((105, 95), (111, 100))), "tp")
        self.assertEqual(life.verdict("buy", 90, 110, self.bars((105, 89), (111, 100))), "sl")
        self.assertIsNone(life.verdict("buy", 90, 110, self.bars((105, 95))))
        self.assertEqual(life.verdict("buy", 90, 110, self.bars((112, 88))), "both")

    def test_verdict_sell(self):
        self.assertEqual(life.verdict("sell", 110, 90, self.bars((105, 89))), "tp")
        self.assertEqual(life.verdict("sell_limit", 110, 90, self.bars((111, 95))), "sl")

    def test_who_closed(self):
        self.assertEqual(life._who_closed({"closed_by": "agent", "continuum_id": None}), "autopilot")
        self.assertEqual(life._who_closed({"closed_by": "other", "continuum_id": "c",
                                           "outcome_note": "Continuum stopped this goal: no edge."}), "continuum")
        self.assertIsNone(life._who_closed({"closed_by": "other", "continuum_id": "c",
                                            "outcome_note": "You stopped this goal."}))
        self.assertIsNone(life._who_closed({"closed_by": "sl", "continuum_id": None}))

    def test_judge_charges_only_proven(self):
        from datetime import timedelta
        f = Fake(basis=10_000.0)
        closed = life._now() - timedelta(hours=2)
        rows = [{"broker": "x", "account": "1", "position_id": str(i), "realised": -40.0, "closed_at": closed,
                 "closed_by": "agent", "intent": {"side": "buy", "symbol": "EURUSD", "last_sl": 90, "last_tp": 110},
                 "user_id": "u", "title": "G", "continuum_id": None, "outcome_note": None, "enabled_at": closed}
                for i in range(3)]
        rows[2]["closed_by"] = "sl"
        outcomes = {"0": [{"high": 111, "low": 100}], "1": [{"high": 105, "low": 89}]}
        seen = []

        class C(_Conn):
            def execute(self, sql, args=()):
                return mock.Mock(fetchall=lambda: rows)
        with f.patched(), mock.patch.object(life.db, "connect", lambda: contextlib.nullcontext(C())), \
                mock.patch.object(life, "_done", seen.append):
            it = iter(["0", "1"])
            n = life.judge(log=lambda *_: None, bars_fn=lambda *a: outcomes[next(it)])
        self.assertEqual(n, 1)
        self.assertEqual(len(seen), 3)
        cost = [e for e in f.events if e[1] == "mistake"]
        self.assertEqual(len(cost), 1)
        self.assertAlmostEqual(-cost[0][3], 20 + 40 * 5.0 * 1.0)      # fixed 20 + $40 x 5 life/$ x 1
        self.assertIn("life-mistake", [k for k, _t in f.notices])
        self.assertEqual(f.states["autopilot"]["used_today"], 0)       # not the daily allowance

    def test_old_settings_get_new_defaults(self):
        s = life.clean({}, {"autopilot": {"life": 500}, "continuum": {}})
        self.assertEqual(s["autopilot"]["life"], 500)
        self.assertEqual(s["autopilot"]["mistake_penalty"], 20.0)


if __name__ == "__main__":
    unittest.main()
