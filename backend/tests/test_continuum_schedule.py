"""When the Continuum works: set weekly times, one stretch, or all the time."""
import unittest
from datetime import datetime, timezone

import continuum_schedule as sched

JHB = "Africa/Johannesburg"              # UTC+2, no daylight saving


def utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


def weekly(*rows, tz=JHB):
    return {"schedule_mode": "weekly", "schedule_tz": tz,
            "schedule_windows": [{"days": d, "from": f, "to": t} for d, f, t in rows]}


WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]


class Weekly(unittest.TestCase):
    # 2026-12-17 is a Thursday.
    def test_inside_and_outside_patches(self):
        s = weekly((WEEKDAYS, "08:00", "11:00"), (WEEKDAYS, "14:00", "16:30"))
        st = sched.now_state(s, utc(2026, 12, 17, 7))            # 09:00 local
        self.assertTrue(st["inside"])
        self.assertEqual(st["ends_at"], utc(2026, 12, 17, 9))    # 11:00 local
        st = sched.now_state(s, utc(2026, 12, 17, 10))           # 12:00 local, between patches
        self.assertFalse(st["inside"])
        self.assertEqual(st["next_at"], utc(2026, 12, 17, 12))   # 14:00 local
        st = sched.now_state(s, utc(2026, 12, 18, 15))           # Fri 17:00: next is Monday
        self.assertEqual(st["next_at"], utc(2026, 12, 21, 6))
        self.assertFalse(st["over"])

    def test_past_midnight_and_touching_rows_are_one_shift(self):
        s = weekly((["thu"], "22:00", "02:00"))
        self.assertTrue(sched.now_state(s, utc(2026, 12, 17, 23))["inside"])    # Fri 01:00 local
        self.assertFalse(sched.now_state(s, utc(2026, 12, 18, 1))["inside"])    # Fri 03:00 local
        s = weekly((["thu"], "08:00", "12:00"), (["thu"], "12:00", "15:00"), (["thu"], "14:00", "16:00"))
        st = sched.now_state(s, utc(2026, 12, 17, 7))
        self.assertEqual(st["ends_at"], utc(2026, 12, 17, 14))   # 16:00 local, not 12:00

    def test_same_from_and_to_is_the_whole_day(self):
        s = weekly((["sat"], "00:00", "00:00"))
        self.assertTrue(sched.now_state(s, utc(2026, 12, 19, 21))["inside"])     # Sat 23:00 local

    def test_wall_clock_through_daylight_saving(self):
        s = weekly((WEEKDAYS, "08:00", "09:00"), tz="Europe/London")
        self.assertTrue(sched.now_state(s, utc(2026, 1, 13, 8, 30))["inside"])   # winter: GMT
        self.assertTrue(sched.now_state(s, utc(2026, 7, 14, 7, 30))["inside"])   # summer: BST
        self.assertFalse(sched.now_state(s, utc(2026, 7, 14, 8, 30))["inside"])


class Stretch(unittest.TestCase):
    def s(self, a, b):
        return {"schedule_mode": "stretch", "schedule_tz": JHB, "schedule_from": a, "schedule_to": b}

    def test_before_during_after(self):
        s = self.s("2026-12-18T08:00", "2026-12-19T17:00")
        st = sched.now_state(s, utc(2026, 12, 17, 10))
        self.assertEqual((st["inside"], st["next_at"]), (False, utc(2026, 12, 18, 6)))
        st = sched.now_state(s, utc(2026, 12, 18, 20))
        self.assertEqual((st["inside"], st["ends_at"]), (True, utc(2026, 12, 19, 15)))
        st = sched.now_state(s, utc(2026, 12, 19, 16))
        self.assertTrue(st["over"])
        self.assertIn("stretch is over", sched.status_words(s, st))

    def test_always_is_always(self):
        st = sched.now_state({"schedule_mode": "always"})
        self.assertTrue(st["inside"])
        self.assertEqual(sched.status_words({"schedule_mode": "always"}, st), "")


class Cleaning(unittest.TestCase):
    now = utc(2026, 12, 17, 10)

    def test_rows_are_checked_and_tidied(self):
        out = sched.clean({"schedule_mode": "weekly", "schedule_tz": JHB, "schedule_windows": [
            {"days": ["Friday", "mon"], "from": "8:00", "to": "11:30"}]}, {}, self.now)
        self.assertEqual(out["schedule_windows"], [{"days": ["mon", "fri"], "from": "08:00", "to": "11:30"}])
        for bad, words in (({"days": [], "from": "08:00", "to": "09:00"}, "pick at least one day"),
                           ({"days": ["mon"], "from": "8am", "to": "09:00"}, "hours and minutes")):
            with self.assertRaises(ValueError) as e:
                sched.clean({"schedule_mode": "weekly", "schedule_windows": [bad]}, {}, self.now)
            self.assertIn(words, str(e.exception))
        with self.assertRaises(ValueError):
            sched.clean({"schedule_mode": "weekly", "schedule_windows": []}, {}, self.now)
        with self.assertRaises(ValueError):
            sched.clean({"schedule_tz": "Mars/Olympus"}, {}, self.now)

    def test_a_stretch_must_end_after_it_starts_and_in_the_future(self):
        base = {"schedule_mode": "stretch", "schedule_tz": JHB}
        ok = sched.clean({**base, "schedule_from": "2026-12-18T08:00", "schedule_to": "2026-12-19T17:00"}, {}, self.now)
        self.assertEqual(ok["schedule_mode"], "stretch")
        for a, b, words in (("2026-12-19T08:00", "2026-12-18T08:00", "end after it starts"),
                            ("2026-12-10T08:00", "2026-12-11T08:00", "already ended"),
                            ("", "2026-12-19T17:00", "Set when")):
            with self.assertRaises(ValueError) as e:
                sched.clean({**base, "schedule_from": a, "schedule_to": b}, {}, self.now)
            self.assertIn(words, str(e.exception))

    def test_described_for_the_owner(self):
        s = weekly((WEEKDAYS, "08:00", "11:00"), (["sat"], "10:00", "14:00"))
        self.assertEqual(sched.describe(s), f"Mon to Fri 08:00-11:00; Sat 10:00-14:00 ({JHB})")
        st = sched.now_state(s, utc(2026, 12, 17, 10))
        self.assertEqual(sched.status_words(s, st), "Off duty until Fri 18 Dec 08:00")


def desk(s):
    """One account's Continuum, as the engine passes it around."""
    return {"id": "c1", "user_id": "u", "enabled": True, "settings": s, "state": {}}


class ShiftEnds(unittest.TestCase):
    """At the end of its time the owner's choice is carried out on its running goals, in code."""

    def setUp(self):
        import continuum as ct
        self.ct = ct
        self.logs, self.stops = [], []
        self._orig = (ct.log, ct._stop_goal, ct._tell)
        ct.log = lambda cid, kind, note, detail=None: self.logs.append((cid, kind, note))
        ct._stop_goal = lambda uid, gid, close=False, why=None: self.stops.append((gid, close))
        ct._tell = lambda *a, **k: None

    def tearDown(self):
        self.ct.log, self.ct._stop_goal, self.ct._tell = self._orig

    def run_end(self, end):
        s = {**weekly((WEEKDAYS, "08:00", "11:00")), "schedule_end": end}
        win = sched.now_state(s, utc(2026, 12, 17, 10))
        running = [{"id": "g1", "title": "Gold scalp"}]
        self.ct._shift(desk(s), win, True, running)
        self.assertEqual(self.logs[-1][0], "c1")          # into this account's own record
        return self.logs[-1][2]

    def test_finish_stop_close(self):
        note = self.run_end("finish")
        self.assertEqual(self.stops, [])
        self.assertIn("carry on to their own end", note)
        self.run_end("stop")
        self.assertEqual(self.stops[-1], ("g1", False))
        note = self.run_end("close")
        self.assertEqual(self.stops[-1], ("g1", True))
        self.assertIn("closed their positions", note)
        self.assertIn("Back at Fri 18 Dec 08:00", note)

    def test_start_and_first_look_are_said_once_and_touch_nothing(self):
        s = weekly((WEEKDAYS, "08:00", "11:00"))
        self.ct._shift(desk(s), sched.now_state(s, utc(2026, 12, 17, 7)), False, [])
        self.assertIn("working time began", self.logs[-1][2])
        self.ct._shift(desk(s), sched.now_state(s, utc(2026, 12, 17, 10)), None, [{"id": "g", "title": "x"}])
        self.assertIn("Off duty", self.logs[-1][2])
        self.assertEqual(self.stops, [])


if __name__ == "__main__":
    unittest.main()
