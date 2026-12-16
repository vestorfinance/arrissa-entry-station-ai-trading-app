"""
The store never buys its own modules.

entrystation.com is the store. Its admin Modules page asked the store what this
instance owned, with no licence key (it has never bought anything from itself),
and was told nothing: paid modules already running there showed a Buy button
and the Everything offer, and Install / Update would have been refused 402 by
its own download endpoint. A self-hosted box still goes through the licence.

    cd backend && python -m unittest tests.test_store_owns_its_modules
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import catalog   # noqa: E402
import edition   # noqa: E402
import modules as module_system  # noqa: E402
import store     # noqa: E402

OFFERED = [
    {"id": "central-banks", "name": "Central Banks", "price_usd": 149, "version": "1.0.1",
     "owned": False, "group": "analysis"},
    {"id": "news", "name": "Market News", "price_usd": 0, "version": "1.0.0",
     "owned": True, "group": "analysis"},
]
INSTALLED = {"modules": [{"id": "central-banks", "version": "1.0.0", "status": "loaded"}]}


def _view(community: bool):
    with mock.patch.object(edition, "NAME", "community" if community else "cloud"), \
         mock.patch.object(catalog, "remote", return_value=(OFFERED, None)), \
         mock.patch.object(module_system, "status", return_value=INSTALLED), \
         mock.patch.dict(catalog._cache["terms"], {"licence": {}}, clear=False):
        return {m["id"]: m for m in catalog.view()["modules"]}


class StoreOwnsItsModules(unittest.TestCase):
    def test_cloud_owns_every_paid_module_and_may_update(self):
        rows = _view(community=False)
        self.assertTrue(rows["central-banks"]["owned"])
        self.assertTrue(rows["central-banks"]["update_available"])
        self.assertTrue(rows["central-banks"]["can_update"])

    def test_a_self_hosted_box_still_needs_the_licence(self):
        rows = _view(community=True)
        self.assertFalse(rows["central-banks"]["owned"])
        self.assertFalse(rows["central-banks"]["can_update"])

    def test_cloud_installs_from_its_own_shelf_without_a_licence(self):
        with tempfile.TemporaryDirectory() as shelf, tempfile.TemporaryDirectory() as dest:
            built = Path(shelf) / "central-banks-1.0.0.zip"
            built.write_bytes(b"signed archive")
            with mock.patch.object(edition, "NAME", "cloud"), \
                 mock.patch.object(store, "zip_for", return_value=built), \
                 mock.patch.object(catalog, "licence_key", side_effect=AssertionError("asked")):
                got = catalog.download("central-banks", dest)
            self.assertEqual(got.read_bytes(), b"signed archive")

    def test_a_missing_build_says_so(self):
        with tempfile.TemporaryDirectory() as dest, \
             mock.patch.object(edition, "NAME", "cloud"), \
             mock.patch.object(store, "zip_for", return_value=None):
            with self.assertRaises(FileNotFoundError):
                catalog.download("central-banks", dest)


if __name__ == "__main__":
    unittest.main()
