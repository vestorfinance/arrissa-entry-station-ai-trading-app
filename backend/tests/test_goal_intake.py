"""
Starting a goal, and saying what it may trade.

1. Anyone with their own risk rules saved could not start a goal (reported on 1.4.174):
   the account snapshot is stored on the draft as JSON, and the risk_settings row it
   carries holds a UUID and a datetime. json.dumps refused them, the INSERT raised, the
   server answered "Internal Server Error" in plain text, and the page showed
   "JSON.parse: unexpected character at line 1 column 1" on every account picked.
2. "all" as what a goal trades was refused as an instrument it could not find, and so was
   "gold, all" (the chips field sends the whole list).

    cd backend && python -m unittest tests.test_goal_intake
"""
from __future__ import annotations

import json
import sys
import unittest
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import autopilot_plan as planner   # noqa: E402


class SnapshotIsStorable(unittest.TestCase):
    def test_saved_risk_rules_and_broker_decimals_survive_json(self):
        rules = {"user_id": uuid.uuid4(), "account": "", "risk_pct": 1.0, "trade_style": "scalp",
                 "trading_hours": [], "updated_at": datetime.now(timezone.utc)}
        fake_agent = SimpleNamespace(
            execute_tool=lambda tool, args, uid: {"equity": Decimal("1234.50"), "at": datetime.now(timezone.utc)},
            read_memory=lambda uid: "")
        fake_risk = SimpleNamespace(settings_for=lambda uid, acct: dict(rules))
        with mock.patch.dict(sys.modules, {"agent": fake_agent, "risk_gate": fake_risk}), \
             mock.patch.object(planner, "default_approval", return_value=None), \
             mock.patch.object(planner, "default_style", return_value="scalp"):
            snap = planner.read_account("u1", "123")
        json.dumps(snap)                                   # what the INSERT does; raised before
        self.assertEqual(snap["risk_settings"]["user_id"], str(rules["user_id"]))
        self.assertEqual(snap["stats"]["equity"], 1234.5)
        self.assertEqual(snap["risk_settings"]["risk_pct"], 1.0)


def _plan(allow=None, classes=None):
    return {"hard": {"instruments_allow": allow or [], "allow_classes": classes or [],
                     "instruments_deny": [], "deny_classes": []}}


class AllMeansAll(unittest.TestCase):
    def change(self, plan, **changes):
        new, errors = planner.apply_limits(plan, changes, 1000.0)
        return new["hard"], errors

    def test_the_ways_people_say_everything(self):
        for said in ("all", "All.", "ALL", "everything", "all instruments", "any market",
                     "all of them", "anything", "whatever is moving", "trade all"):
            h, errors = self.change(_plan(["XAUUSD"]), instruments=said)
            self.assertEqual(errors, [], said)
            self.assertEqual((h["instruments_allow"], h["allow_classes"]), ([], []), said)

    def test_all_in_a_list_wins_and_bans_beside_it_stand(self):
        h, errors = self.change(_plan(["XAUUSD"]), instruments="gold, all")
        self.assertEqual((errors, h["instruments_allow"]), ([], []))
        h, errors = self.change(_plan(), instruments="all, no crypto")
        self.assertEqual(errors, [])
        self.assertEqual((h["instruments_allow"], h["deny_classes"]), ([], ["crypto"]))

    def test_everything_but_is_a_ban(self):
        h, errors = self.change(_plan(), instruments="everything but gold")
        self.assertEqual(errors, [])
        self.assertEqual((h["instruments_allow"], h["instruments_deny"]), ([], ["XAUUSD"]))

    def test_a_list_from_a_model(self):
        h, errors = self.change(_plan(["XAUUSD"]), instruments=["ALL"])
        self.assertEqual((errors, h["instruments_allow"]), ([], []))

    def test_adding_all_drops_the_list(self):
        h, errors = self.change(_plan(["XAUUSD"], ["fx"]), add_instruments="all")
        self.assertEqual(errors, [])
        self.assertEqual((h["instruments_allow"], h["allow_classes"]), ([], []))

    def test_removing_all_is_refused(self):
        _, errors = self.change(_plan(["XAUUSD"]), remove_instruments="all")
        self.assertTrue(errors and "nothing to trade" in errors[0])

    def test_real_lists_and_typos_still_read_as_before(self):
        h, errors = self.change(_plan(), instruments="gold, EURUSD")
        self.assertEqual((errors, h["instruments_allow"]), ([], ["EURUSD", "XAUUSD"]))
        _, errors = self.change(_plan(), instruments="gold, banana")
        self.assertTrue(errors and "banana" in errors[0])
        self.assertEqual(planner.unread_instruments("all, banana"), ["banana"])
        # "all forex" is a class, not everything.
        h, _ = self.change(_plan(), instruments="all forex")
        self.assertEqual(h["allow_classes"], ["fx"])


class ContinuumCrypto(unittest.TestCase):
    def test_all_wording_and_bans(self):
        import continuum
        self.assertTrue(continuum._crypto_allowed("all instruments"))
        self.assertTrue(continuum._crypto_allowed("everything"))
        self.assertFalse(continuum._crypto_allowed("all except crypto"))
        self.assertFalse(continuum._crypto_allowed("everything but bitcoin"))
        self.assertFalse(continuum._crypto_allowed("all, no crypto"))


if __name__ == "__main__":
    unittest.main()
