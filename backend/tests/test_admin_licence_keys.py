"""
The admin Licence keys page: every buyer's key, for the cloud owner only. A
Community box must never serve it, whoever asks (there, everyone is the owner).

    cd backend && python -m unittest tests.test_admin_licence_keys
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import admin_api  # noqa: E402
import edition  # noqa: E402
import store_api  # noqa: E402

OWNER = {"id": "u", "email": "owner@example.com"}


class NeverOnCommunity(unittest.TestCase):
    def test_the_console_gate_is_gone_on_community(self):
        with mock.patch.object(edition, "NAME", "community"):
            with self.assertRaises(HTTPException) as e:
                admin_api.require_console(OWNER)
        self.assertEqual(e.exception.status_code, 404)

    def test_the_endpoint_refuses_on_community_even_past_the_gate(self):
        with mock.patch.object(edition, "NAME", "community"), \
                mock.patch.object(store_api, "_purchases_table") as t:
            with self.assertRaises(HTTPException) as e:
                store_api.admin_licence_keys(OWNER)
        self.assertEqual(e.exception.status_code, 404)
        t.assert_not_called()                      # nothing read at all

    def test_a_cloud_user_who_is_not_admin_is_refused(self):
        with mock.patch.object(edition, "NAME", "cloud"), \
                mock.patch.object(admin_api, "_is_admin", return_value=False):
            with self.assertRaises(HTTPException) as e:
                admin_api.require_console(OWNER)
        self.assertEqual(e.exception.status_code, 403)


class OnTheCloud(unittest.TestCase):
    """Reads the real tables (read only; the audit write is stubbed). Skipped with no database."""

    def test_every_key_with_its_buyer_purchases_and_status(self):
        try:
            import db
            with db.connect() as conn:
                conn.execute("SELECT 1")
        except Exception:
            self.skipTest("no database")
        with mock.patch.object(edition, "NAME", "cloud"), mock.patch.object(store_api, "audit") as a:
            r = store_api.admin_licence_keys(OWNER)
        a.assert_called_once()
        self.assertEqual(a.call_args[0][1], "licence.view_keys")
        t = r["totals"]
        self.assertEqual(t["count"], len(r["licences"]))
        self.assertEqual(t["active"] + t["expired"] + t["revoked"], t["count"])
        for lic in r["licences"]:
            self.assertIn(lic["status"], ("active", "expired", "revoked"))
            self.assertIsInstance(lic["purchases"], list)
            for k in ("key", "email", "modules", "instance_id", "expires_at", "name"):
                self.assertIn(k, lic)


if __name__ == "__main__":
    unittest.main()
