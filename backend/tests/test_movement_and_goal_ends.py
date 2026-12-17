"""
Continuum aims where the movement is, and every goal that ends is announced.

Reported 17 Dec 2026 by the owner: a desk set to trade everything ran ten "Crypto Scalp"
goals in a row on a weekday afternoon with every class open. Nothing was broken: asked
"which markets are moving?", the model had only its own record to answer from, and that
record was all crypto, so it kept answering "crypto has worked". It now gets each
instrument's movement against its own normal, measured here.

Also asked the same day: a goal that is stopped, or that reaches its target, shows as a
notification card and on the bell, whoever or whatever ended it.

    cd backend && python -m unittest tests.test_movement_and_goal_ends
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import autopilot_guard as guard   # noqa: E402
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
        self.assertEqual(m["change_4h_pct"], 0.0)

    def test_busy_last_hours_read_as_busy(self):
        m = continuum.measure(bars([1.0] * 116 + [3.0] * 4))
        self.assertGreater(m["activity_vs_normal"], 2.5)

    def test_classes_compare_on_their_own_normal(self):
        """A coin that always swings hard is not 'moving' for doing what it always does;
        a quiet pair waking up is."""
        coin = continuum.measure(bars([500.0] * 120, start=90000))
        pair = continuum.measure(bars([0.001] * 116 + [0.003] * 4, start=1.08))
        self.assertGreater(pair["activity_vs_normal"], coin["activity_vs_normal"])

    def test_changes_are_measured(self):
        m = continuum.measure(bars([0.5] * 120, start=100, step=0.1))
        self.assertGreater(m["change_4h_pct"], 0)
        self.assertGreater(m["change_24h_pct"], m["change_4h_pct"])

    def test_too_few_or_broken_bars_are_not_guessed(self):
        self.assertIsNone(continuum.measure(bars([1.0] * 10)))
        self.assertIsNone(continuum.measure([]))
        self.assertIsNone(continuum.measure([{"o": 1}] * 40))

    def test_the_model_is_told_a_record_is_not_evidence(self):
        s = continuum.SYSTEM
        self.assertIn("markets.movement", s)
        self.assertIn("never pick a class because earlier goals traded it", s)
        self.assertIn("never about particular instruments", s)
        self.assertNotIn("—", s)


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


if __name__ == "__main__":
    unittest.main()
