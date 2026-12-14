"""
Buy on a self-hosted Module Store must reach checkout.

From 6 Dec 2026 the buy-link route called instance.instance_id(), which never
existed: every press was a 500, the blank checkout tab closed at once, and a
buyer saw the screen blink. The licence collector's `interval %s` failed on
every pass too (a bound parameter cannot follow `interval`).

    cd backend && python -m unittest tests.test_buy_link
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import catalog      # noqa: E402
import instance     # noqa: E402
import modules_api  # noqa: E402

BACKEND = Path(__file__).resolve().parent.parent


class BuyLink(unittest.TestCase):
    def test_returns_the_store_url(self):
        req = SimpleNamespace(headers={"referer": "http://localhost:8477/modules"})
        with mock.patch.object(instance, "ident", return_value="es-abc"), \
             mock.patch.object(catalog, "buy_url", return_value="https://store/x") as bu, \
             mock.patch.object(modules_api, "audit"):
            out = modules_api.buy_link(modules_api.BuyLinkBody(product="mt5-gateway", email="a@b.c"),
                                       req, user={"email": "a@b.c"})
        self.assertEqual(out, {"url": "https://store/x"})
        bu.assert_called_once_with("mt5-gateway", "es-abc", "a@b.c", "http://localhost:8477/modules")

    def test_every_instance_call_exists(self):
        for f in BACKEND.glob("*.py"):
            for name in re.findall(r"_instance\.(\w+)\(", f.read_text()):
                self.assertTrue(hasattr(instance, name), f"{f.name}: instance.{name}() does not exist")


class Collector(unittest.TestCase):
    def test_no_bound_interval(self):
        src = (BACKEND / "catalog.py").read_text()
        self.assertNotRegex(src, r"interval\s+%s")


if __name__ == "__main__":
    unittest.main()
