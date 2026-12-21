"""What's new: the notes say only what the user gains, and each person sees each update once."""
import json
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import whats_new as wn  # noqa: E402

# The notes go to every user and every self-hosted install. What is sensitive, or about the
# business rather than the user, never goes in them: payments, licences, billing, keys, security,
# breakage. A thing that now works better is said as what the user can do.
SENSITIVE = re.compile(r"licen[cs]|payment|paystack|checkout|billing|invoice|refund|subscription|credit|"
                       r"signing|signature|private key|api key|secret|vulnerab|exploit|security|token|"
                       r"password|leak|\bbugs?\b|crash|broken|hotfix|patch", re.I)


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


REL = [
    {"version": "1.4.190", "date": "2026-12-20T10:00:00Z", "items": [{"title": "C", "text": "c"}]},
    {"version": "1.4.189", "date": "2026-12-18T10:00:00Z",
     "items": [{"title": "B paid", "text": "b", "modules": ["indicators"]},
               {"title": "B community", "text": "b", "edition": "community"}]},
    {"version": "1.4.188", "date": "2026-12-17T10:00:00Z", "items": [{"title": "A", "text": "a"}]},
]


class Notes(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(wn.NOTES.read_text())

    def test_every_release_is_well_formed(self):
        seen = set()
        for r in self.data["releases"]:
            v = r["version"]
            self.assertTrue(v == "next" or wn._v(v), v)
            self.assertNotIn(v, seen)
            seen.add(v)
            if v != "next":
                self.assertIsNotNone(wn._when(r.get("date")), f"{v} has no date")
            self.assertTrue(r["items"], f"{v} has no items")
            for i in r["items"]:
                self.assertTrue(i.get("title") and i.get("text"), i)
                self.assertIn(i.get("edition"), (None, "cloud", "community"))
                if i.get("link"):
                    self.assertTrue(i["link"].startswith("/"), i["link"])

    def test_nothing_sensitive_and_no_em_dashes(self):
        for r in self.data["releases"]:
            for i in r["items"]:
                # "Life Tokens" is a module's name, not a secret.
                words = f"{i['title']} {i['text']}".replace("Life Tokens", "Life")
                self.assertIsNone(SENSITIVE.search(words), f"{r['version']}: {words}")
                self.assertNotIn("—", words)
                self.assertNotIn("–", words)

    def test_published_newest_first_and_next_is_never_shown(self):
        vs = [r["version"] for r in wn.releases()]
        self.assertNotIn("next", vs)
        self.assertEqual(vs, sorted(vs, key=wn._v, reverse=True))


class Pending(unittest.TestCase):
    def test_after_an_update_only_what_is_new(self):
        out = wn.pending("1.4.188", None, REL, {"indicators"}, "cloud", "1.4.190")
        self.assertEqual([r["version"] for r in out], ["1.4.190", "1.4.189"])
        self.assertEqual([i["title"] for i in out[1]["items"]], ["B paid"])

    def test_up_to_date_sees_nothing(self):
        self.assertEqual(wn.pending("1.4.190", None, REL, set(), "cloud", "1.4.190"), [])

    def test_only_what_they_can_use(self):
        out = wn.pending("1.4.188", None, REL, set(), "community", "1.4.190")
        self.assertEqual([i["title"] for r in out for i in r["items"]], ["C", "B community"])
        out = wn.pending("1.4.189", None, REL, set(), "cloud", "1.4.190")
        self.assertEqual([r["version"] for r in out], ["1.4.190"])

    def test_never_past_this_apps_version(self):
        out = wn.pending("1.4.188", None, REL, set(), "cloud", "1.4.189")
        self.assertEqual(out, [])

    def test_first_time_only_releases_after_they_joined(self):
        out = wn.pending(None, utc(2026, 12, 19), REL, set(), "cloud", "1.4.190")
        self.assertEqual([r["version"] for r in out], ["1.4.190"])
        self.assertEqual(wn.pending(None, utc(2026, 12, 21), REL, set(), "cloud", "1.4.190"), [])
        out = wn.pending(None, utc(2026, 1, 1), REL, {"indicators"}, "cloud", "1.4.190")
        self.assertEqual([r["version"] for r in out], ["1.4.190", "1.4.189", "1.4.188"])

    def test_long_away_is_capped(self):
        many = [{"version": f"1.5.{n}", "date": "2026-12-20T00:00:00Z", "items": [{"title": "x", "text": "x"}]}
                for n in range(20, 0, -1)]
        self.assertEqual(len(wn.pending("1.4.1", None, many, set(), "cloud", "1.5.20")), wn.CATCH_UP_MAX)
        self.assertEqual(len(wn.pending(None, None, many, set(), "cloud", "1.5.20")), wn.FIRST_TIME_MAX)


class Changelog(unittest.TestCase):
    def test_every_release_whatever_was_seen(self):
        many = [{"version": f"1.5.{n}", "date": "2026-12-20T00:00:00Z", "items": [{"title": "x", "text": "x"}]}
                for n in range(20, 0, -1)]
        self.assertEqual(len(wn.history(many, set(), "cloud", "1.5.20")), 20)

    def test_only_what_they_can_use_and_never_ahead(self):
        out = wn.history(REL, set(), "cloud", "1.4.190")
        self.assertEqual([r["version"] for r in out], ["1.4.190", "1.4.188"])
        out = wn.history(REL, {"indicators"}, "community", "1.4.189")
        self.assertEqual([i["title"] for r in out for i in r["items"]], ["B paid", "B community", "A"])


class Stamp(unittest.TestCase):
    def test_publishing_names_the_notes_being_prepared(self):
        import importlib.util
        import tempfile
        root = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location("stamp", root / "scripts" / "stamp.py")
        if not spec or not (root / "scripts" / "stamp.py").exists():
            self.skipTest("scripts/ is not part of this copy")
        stamp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(stamp)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "backend").mkdir()
            p = Path(d) / "backend" / "whats_new.json"
            p.write_text(json.dumps({"releases": [{"version": "next", "items": [{"title": "t", "text": "t"}]},
                                                  {"version": "1.4.1", "date": "2026-01-01T00:00:00Z", "items": []}]}))
            stamp.ROOT = Path(d)
            self.assertTrue(stamp.name_release("1.4.2"))
            rels = json.loads(p.read_text())["releases"]
            self.assertEqual(rels[0]["version"], "1.4.2")
            self.assertIsNotNone(wn._when(rels[0]["date"]))
            self.assertFalse(stamp.name_release("1.4.3"))      # nothing left to name


if __name__ == "__main__":
    unittest.main()
