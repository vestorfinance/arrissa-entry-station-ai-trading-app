"""
A paid module runs only where a licence covers it, and only as it was published.

    cd backend && python -m unittest tests.test_module_licence

No database and no network: the store's answers and the stored records are handed in,
and signing uses a key made for the test, never the vendor's.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import module_installer as mi  # noqa: E402
import module_licence as ml    # noqa: E402

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)
COVERED = {"covered": True, "free": False}
NOT_COVERED = {"covered": False, "free": False}
FREE = {"covered": True, "free": True}


class TheStoresAnswer(unittest.TestCase):
    def test_covered_runs_and_is_remembered(self):
        v, store = ml.judge(COVERED, None, NOW)
        self.assertTrue(v["allowed"])
        self.assertEqual(store["confirmed_at"], NOW)
        self.assertTrue(store["covered"])

    def test_not_covered_is_refused_and_says_what_to_do(self):
        v, store = ml.judge(NOT_COVERED, {"covered": True, "confirmed_at": NOW - DAY}, NOW)
        self.assertFalse(v["allowed"])
        self.assertIn("Module Store", v["reason"])
        self.assertIs(store["covered"], False)

    def test_free_in_the_store_is_free_whatever_the_manifest_says(self):
        v, store = ml.judge(FREE, None, NOW)
        self.assertTrue(v["allowed"] and v["free"])
        self.assertTrue(store["free"])


class WhenTheStoreCannotBeReached(unittest.TestCase):
    def test_a_recent_yes_stands(self):
        v, store = ml.judge(None, {"covered": True, "confirmed_at": NOW - 13 * DAY}, NOW)
        self.assertTrue(v["allowed"])
        self.assertEqual(store, {})

    def test_a_yes_older_than_the_grace_does_not(self):
        v, _ = ml.judge(None, {"covered": True, "confirmed_at": NOW - 15 * DAY}, NOW)
        self.assertFalse(v["allowed"])
        self.assertIn("could not be confirmed", v["reason"])

    def test_a_definite_no_stays_no(self):
        v, _ = ml.judge(None, {"covered": False, "confirmed_at": NOW - DAY}, NOW)
        self.assertFalse(v["allowed"])

    def test_never_asked_starts_the_grace_once(self):
        v, store = ml.judge(None, None, NOW)
        self.assertTrue(v["allowed"])
        self.assertEqual(store, {"unconfirmed_since": NOW})
        # Later starts do not restart the clock.
        v, store = ml.judge(None, {"covered": None, "unconfirmed_since": NOW - 3 * DAY}, NOW)
        self.assertTrue(v["allowed"])
        self.assertEqual(store, {})
        v, _ = ml.judge(None, {"covered": None, "unconfirmed_since": NOW - 15 * DAY}, NOW)
        self.assertFalse(v["allowed"])

    def test_free_stays_free(self):
        v, _ = ml.judge(None, {"free": True, "covered": True}, NOW)
        self.assertTrue(v["allowed"])


class WhoIsAsked(unittest.TestCase):
    def test_the_store_itself_never_asks(self):
        with mock.patch.object(ml, "is_store", return_value=True):
            self.assertFalse(ml.gated({"id": "mt5-gateway", "edition": "paid"}))

    def test_a_paid_module_is_asked_even_when_its_manifest_says_free(self):
        with mock.patch.object(ml, "is_store", return_value=False), \
             mock.patch.object(ml, "_known_paid", return_value={"mt5-gateway"}):
            self.assertTrue(ml.gated({"id": "mt5-gateway", "edition": "free"}))
            self.assertFalse(ml.gated({"id": "telegram", "edition": "free"}))

    def test_news_ships_free_with_core_and_is_never_asked(self):
        with mock.patch.object(ml, "is_store", return_value=False), \
             mock.patch.object(ml, "_known_paid", return_value=set()):
            self.assertFalse(ml.gated({"id": "news", "edition": "paid"}))

    def test_install_refuses_when_the_store_is_out_of_reach(self):
        with mock.patch.object(ml, "is_store", return_value=False), \
             mock.patch.object(ml, "ask", return_value=None):
            why = ml.install_check({"id": "indicators", "edition": "paid"})
        self.assertIn("could not be reached", why)

    def test_install_refuses_what_the_licence_does_not_cover(self):
        with mock.patch.object(ml, "is_store", return_value=False), \
             mock.patch.object(ml, "ask", return_value={"indicators": NOT_COVERED}), \
             mock.patch.object(ml, "_save"):
            why = ml.install_check({"id": "indicators", "edition": "paid"})
        self.assertIn("not covered", why)

    def test_a_broken_check_lets_the_module_run(self):
        with mock.patch.object(ml, "gated", side_effect=RuntimeError("db down")):
            self.assertTrue(ml.verdict({"id": "indicators", "edition": "paid"})["allowed"])


class SignedFiles(unittest.TestCase):
    """The signature covers every file, not only the manifest."""

    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        priv = Ed25519PrivateKey.generate()
        self.key = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                      serialization.NoEncryption()).hex()
        pub = priv.public_key().public_bytes(serialization.Encoding.Raw,
                                             serialization.PublicFormat.Raw).hex()
        self.patches = [mock.patch.object(mi, "VENDOR_PUBLIC_KEYS", (pub,)),
                        mock.patch.object(mi, "VENDOR_PUBLIC_KEY", pub)]
        for p in self.patches:
            p.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.src = Path(self.tmp.name) / "demo"
        (self.src / "backend").mkdir(parents=True)
        (self.src / "module.json").write_text(json.dumps(
            {"id": "demo", "name": "Demo", "version": "1.0.0", "edition": "paid", "core": ">=1.0.0"}))
        (self.src / "backend" / "__init__.py").write_text("X = 1\n")
        (self.src / "data.json").write_text("{}")
        (self.src / ".env").write_text("SECRET=1")          # never shipped, never listed

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def manifest(self):
        return json.loads((self.src / "module.json").read_text())

    def test_signing_lists_every_shipped_file(self):
        mi.sign(self.src, self.key)
        files = self.manifest()["files"]
        self.assertEqual(sorted(files), ["backend/__init__.py", "data.json"])
        self.assertIsNone(mi.integrity_problem(self.src, self.manifest()))

    def test_changed_code_is_caught_at_start(self):
        mi.sign(self.src, self.key)
        (self.src / "backend" / "__init__.py").write_text("X = 2  # unlocked\n")
        self.assertIn("backend/__init__.py has been changed", mi.integrity_problem(self.src, self.manifest()))

    def test_added_code_is_caught_at_start(self):
        mi.sign(self.src, self.key)
        (self.src / "backend" / "bypass.py").write_text("pass\n")
        self.assertIn("bypass.py was added", mi.integrity_problem(self.src, self.manifest()))

    def test_a_module_may_rewrite_its_own_data_while_running(self):
        mi.sign(self.src, self.key)
        (self.src / "data.json").write_text('{"cache": 1}')
        self.assertIsNone(mi.integrity_problem(self.src, self.manifest()))

    def test_an_edited_file_list_breaks_the_signature(self):
        mi.sign(self.src, self.key)
        (self.src / "backend" / "__init__.py").write_text("X = 2\n")
        man = self.manifest()
        man["files"]["backend/__init__.py"] = mi.file_map(self.src)["backend/__init__.py"]
        (self.src / "module.json").write_text(json.dumps(man))
        self.assertIn("signature does not verify", mi.integrity_problem(self.src, man))

    def test_pack_refuses_code_changed_after_signing(self):
        mi.sign(self.src, self.key)
        (self.src / "backend" / "__init__.py").write_text("X = 3\n")
        with self.assertRaises(mi.InstallError):
            mi.pack(self.src, Path(self.tmp.name) / "dist")

    def test_install_refuses_a_zip_whose_code_was_swapped(self):
        mi.sign(self.src, self.key)
        z = mi.pack(self.src, Path(self.tmp.name) / "dist")["zip"]
        bad = Path(self.tmp.name) / "bad.zip"
        with zipfile.ZipFile(z) as zin, zipfile.ZipFile(bad, "w") as zout:
            for n in zin.namelist():
                data = zin.read(n)
                if n.endswith("backend/__init__.py"):
                    data = b"X = 99\n"
                zout.writestr(n, data)
        target = Path(self.tmp.name) / "installed"
        with mock.patch.object(mi, "MODULES_DIR", target), \
             mock.patch.object(ml, "install_check", return_value=None), \
             mock.patch.object(ml, "sold_here", return_value=True), \
             mock.patch.object(mi.module_system, "check_requires", return_value=None):
            with self.assertRaises(mi.InstallError) as e:
                mi.install(bad)
        self.assertIn("has been changed", str(e.exception))
        self.assertFalse((target / "demo").exists())

    def test_install_refuses_without_a_licence(self):
        mi.sign(self.src, self.key)
        z = mi.pack(self.src, Path(self.tmp.name) / "dist")["zip"]
        with mock.patch.object(mi, "MODULES_DIR", Path(self.tmp.name) / "installed"), \
             mock.patch.object(ml, "install_check", return_value="demo is not covered by this installation's licence."):
            with self.assertRaises(mi.InstallError) as e:
                mi.install(z)
        self.assertIn("not covered", str(e.exception))


if __name__ == "__main__":
    unittest.main()
