"""
Update on a self-hosted install must take the store's word for the licence.

The card asked the store (catalog._update_gate) and offered Update; pressing it
asked `store.can_update`, which reads store_licences, and on an instance that
table is its own and always empty. So every paid module update was refused with
"mt5-gateway is not covered by this licence" while the licence was valid
(reported 16 Dec 2026 on MT5 Gateway 1.0.0 -> 1.0.1).

    cd backend && python -m unittest tests.test_module_update
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import HTTPException  # noqa: E402

import catalog         # noqa: E402
import module_installer  # noqa: E402
import modules_api     # noqa: E402
import store           # noqa: E402

ROW = {"id": "mt5-gateway", "installed": True, "version": "1.0.1", "installed_version": "1.0.0",
       "owned": True, "can_update": True, "update_blocked": ""}


class UpdateTakesTheStoresWord(unittest.TestCase):
    def run_update(self, row):
        with mock.patch.object(catalog, "view", return_value={"modules": [row]}), \
             mock.patch.object(catalog, "download", return_value=Path("/tmp/x.zip")) as dl, \
             mock.patch.object(module_installer, "install", return_value={"version": "1.0.1"}), \
             mock.patch.object(modules_api, "audit"), \
             mock.patch.object(store, "can_update",
                               return_value=(False, "mt5-gateway is not covered by this licence.")):
            out = modules_api.update_module("mt5-gateway", user={"email": "o@x"})
        return out, dl

    def test_a_licence_the_store_confirmed_updates(self):
        out, dl = self.run_update(dict(ROW))
        self.assertEqual(out["version"], "1.0.1")
        dl.assert_called_once()

    def test_a_refusal_says_the_stores_reason(self):
        row = {**ROW, "can_update": False,
               "update_blocked": "Your subscription ended on 2026-01-01. What is installed keeps working, renew for new versions."}
        with self.assertRaises(HTTPException) as e:
            self.run_update(row)
        self.assertEqual(e.exception.status_code, 402)
        self.assertIn("subscription ended", e.exception.detail)


if __name__ == "__main__":
    unittest.main()
