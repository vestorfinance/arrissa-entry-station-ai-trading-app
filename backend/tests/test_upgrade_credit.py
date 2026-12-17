"""
An upgrade counts what the installation already paid.

Stefan bought MT5 Gateway ($69), then saw Everything at $222 and asked whether
what he had paid would count. The owner's rule (17 Dec 2026): what an
installation paid for a bundle's modules, in their current paid year, comes off
the bundle's FIRST year, in full; and Everything's 20% is for the first year
only, so every Everything renews at what its modules cost separately ($277).

The payment is set up to charge the first year now and the full price at every
renewal, and a pay service that does not understand the renewal price must
fail the checkout rather than renew at the first year's figure for good.

    cd backend && python -m unittest tests.test_upgrade_credit
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import arrissa_pay  # noqa: E402
import store        # noqa: E402
import store_api    # noqa: E402

CATALOG = {
    "billing": "yearly",
    "modules": [
        {"id": "mt5-gateway", "name": "MT5 Gateway", "price_usd": 69},
        {"id": "central-banks", "name": "Central Banks", "price_usd": 149},
        {"id": "indicators", "name": "Indicators", "price_usd": 59},
        {"id": "news", "name": "Market News", "price_usd": 0},
    ],
    "bundles": [{"id": "all-access", "name": "Everything", "discount_pct": 20,
                 "all_access": True, "discount_first_year_only": True}],
}


def _catalog(first_year_only=True):
    c = {**CATALOG, "bundles": [dict(CATALOG["bundles"][0])]}
    if not first_year_only:
        c["bundles"][0].pop("discount_first_year_only")
    return mock.patch.object(store, "_file", return_value=c)


def _quote(rows=(), bought_before=False, covered=False, instance="es-abc"):
    with _catalog(), \
         mock.patch.object(store_api, "_credit_rows", return_value=list(rows)), \
         mock.patch.object(store_api, "_bought_before", return_value=bought_before), \
         mock.patch.object(store_api, "_covered_already", return_value=covered):
        return store_api.quote("all-access", instance)


MT5_PAID = {"reference": "es_1_aa", "product": "mt5-gateway", "amount_zar": 1276.5,
            "amount_usd": None}


class EverythingRenewsAtFullPrice(unittest.TestCase):
    def test_first_year_at_the_discount_then_the_full_price(self):
        with _catalog():
            b = store.bundles()[0]
        self.assertEqual(b["price_usd"], 222)
        self.assertEqual(b["full_price_usd"], 277)
        self.assertEqual(b["renews_usd"], 277)

    def test_without_the_flag_a_bundle_renews_at_its_price(self):
        with _catalog(first_year_only=False):
            b = store.bundles()[0]
        self.assertEqual(b["renews_usd"], 222)

    def test_a_module_renews_at_its_price(self):
        with _catalog():
            self.assertEqual(store.renews_usd("mt5-gateway"), 69)
            self.assertEqual(store.renews_usd("all-access"), 277)


class UpgradeQuote(unittest.TestCase):
    def test_stefan_pays_153_now_and_277_after(self):
        q = _quote(rows=[MT5_PAID])
        self.assertEqual(q["list_usd"], 222)
        self.assertEqual(q["credit_usd"], 69)
        self.assertEqual(q["price_usd"], 153)
        self.assertEqual(q["renews_usd"], 277)
        self.assertEqual([c["name"] for c in q["credited"]], ["MT5 Gateway"])
        self.assertEqual(q["_refs"], ["es_1_aa"])

    def test_the_public_quote_never_carries_a_purchase_reference(self):
        public = store_api._public(_quote(rows=[MT5_PAID]))
        self.assertNotIn("_refs", public)
        self.assertNotIn("es_1_aa", repr(public))

    def test_nothing_paid_is_the_first_year_price(self):
        q = _quote()
        self.assertEqual((q["price_usd"], q["credit_usd"], q["renews_usd"]), (222, 0, 277))

    def test_no_instance_is_the_list_price(self):
        q = _quote(rows=[MT5_PAID], instance="")
        self.assertEqual(q["price_usd"], 222)

    def test_two_modules_paid(self):
        cb = {"reference": "es_2_bb", "product": "central-banks", "amount_zar": None, "amount_usd": 149}
        q = _quote(rows=[MT5_PAID, cb])
        self.assertEqual(q["credit_usd"], 218)
        self.assertEqual(q["price_usd"], 4)

    def test_every_module_already_paid_is_already_yours(self):
        rows = [MT5_PAID,
                {"reference": "b", "product": "central-banks", "amount_usd": 149, "amount_zar": None},
                {"reference": "c", "product": "indicators", "amount_usd": 59, "amount_zar": None}]
        q = _quote(rows=rows)
        self.assertTrue(q["covered"])
        self.assertEqual(q["price_usd"], 0)

    def test_a_licence_that_already_covers_it_is_already_yours(self):
        self.assertTrue(_quote(covered=True)["covered"])

    def test_the_credit_never_makes_the_first_year_free(self):
        big = {"reference": "x", "product": "central-banks", "amount_usd": 249, "amount_zar": None}
        q = _quote(rows=[big])
        self.assertEqual(q["price_usd"], store_api.MIN_FIRST_USD)
        self.assertEqual(q["credit_usd"], 222 - store_api.MIN_FIRST_USD)

    def test_coming_back_to_everything_is_priced_as_a_renewal(self):
        q = _quote(bought_before=True)
        self.assertEqual(q["list_usd"], 277)
        self.assertEqual(q["price_usd"], 277)

    def test_an_old_purchase_counts_at_what_it_cost(self):
        self.assertEqual(store_api._paid_usd({"amount_zar": 1276.5, "amount_usd": None}), 69)
        self.assertEqual(store_api._paid_usd({"amount_zar": 906.5, "amount_usd": None}), 49)
        self.assertEqual(store_api._paid_usd({"amount_zar": 999, "amount_usd": 69}), 69)

    def test_a_single_module_has_no_credit(self):
        with _catalog(), mock.patch.object(store_api, "_credit_rows", side_effect=AssertionError):
            q = store_api.quote("mt5-gateway", "es-abc")
        self.assertEqual((q["price_usd"], q["renews_usd"], q["credit_usd"]), (69, 69, 0))


class PayServiceIsToldTheRenewalPrice(unittest.TestCase):
    def _create(self, answer, **kw):
        sent = {}

        def fake_call(method, path, payload=None, extra_headers=None):
            sent.update(payload or {})
            return answer(payload)
        with mock.patch.object(arrissa_pay, "_call", side_effect=fake_call):
            out = arrissa_pay.create_intent(
                app_reference="es_9", amount_zar=2830.5, amount_usd=153, kind="subscription",
                interval="annually", email="b@example.com", return_url="https://x.example/modules",
                **kw)
        return sent, out

    def test_first_year_now_full_price_at_renewal(self):
        sent, _ = self._create(lambda p: {"checkout_url": "u", "recurring_amount_minor": p["recurring_amount_minor"]},
                               recurring_amount_zar=5124.5, recurring_amount_usd=277)
        self.assertEqual(sent["amount_minor"], 283050)
        self.assertEqual(sent["payoneer_amount_minor"], 15300)
        self.assertEqual(sent["recurring_amount_minor"], 512450)
        self.assertEqual(sent["recurring_payoneer_amount_minor"], 27700)

    def test_a_pay_service_that_ignores_it_fails_the_checkout(self):
        with self.assertRaises(arrissa_pay.PayError):
            self._create(lambda p: {"checkout_url": "u"},
                         recurring_amount_zar=5124.5, recurring_amount_usd=277)

    def test_payoneer_needs_its_own_renewal_price(self):
        with self.assertRaises(ValueError):
            self._create(lambda p: {"checkout_url": "u"}, recurring_amount_zar=5124.5)

    def test_an_ordinary_subscription_sends_no_renewal_price(self):
        sent, _ = self._create(lambda p: {"checkout_url": "u"})
        self.assertNotIn("recurring_amount_minor", sent)
        self.assertNotIn("recurring_payoneer_amount_minor", sent)


if __name__ == "__main__":
    unittest.main()
