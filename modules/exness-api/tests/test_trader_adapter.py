"""
The app adapter (exapi_trader) against a fake account: no database, no network.

Run from the repository root:
    python -m unittest discover -s modules/exness-api/tests

Core's `db` and `auth` are stubbed (the adapter only reaches them through
exapi_store, which is patched here); `broker_base` and `brokers` are the real ones.
"""
import sys
import time
import types
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

for name in ("db", "auth"):                      # core modules that need a server
    if name not in sys.modules:
        m = types.ModuleType(name)
        m.connect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no db in tests"))
        m.encrypt = m.decrypt = lambda s: s
        sys.modules[name] = m

import brokers as core_brokers   # noqa: E402
import exapi_hub                 # noqa: E402
import exapi_store               # noqa: E402
import exapi_trader              # noqa: E402
from exness_trader_api import errors as E  # noqa: E402

NOW = time.time()


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


COND = {
    "EURUSD": {"instrument": "EURUSD", "point_digits": 5, "contract_size": "100000",
               "volume_min": "0.01", "volume_max": "200", "volume_step": "0.01",
               "base_currency": "EUR", "quote_currency": "USD", "margin_currency": "EUR",
               "calc_mode": "forex", "exec_mode": "market", "category": "Forex"},
    "USDJPY": {"instrument": "USDJPY", "point_digits": 3, "contract_size": "100000",
               "volume_min": "0.01", "volume_max": "200", "volume_step": "0.01",
               "base_currency": "USD", "quote_currency": "JPY", "margin_currency": "USD",
               "calc_mode": "forex", "exec_mode": "market"},
    "XAUUSD": {"instrument": "XAUUSD", "point_digits": 2, "contract_size": "100",
               "volume_min": "0.01", "volume_max": "100", "volume_step": "0.01",
               "base_currency": "XAU", "quote_currency": "USD", "margin_currency": "USD",
               "calc_mode": "cfd_leverage", "exec_mode": "market"},
}
TICKS = {"EURUSD": (1.10000, 1.10010), "USDJPY": (150.000, 150.010), "XAUUSD": (2400.00, 2400.30)}


class FakeClient:
    def __init__(self):
        self.calls = []
        self.positions = [
            {"position_id": "11", "direction": "buy", "instrument": "EURUSD", "volume": "0.10",
             "open_price": "1.09000", "state": "open", "create_time": iso(NOW - 600),
             "swap": "-0.40", "commission": "-0.70"},
            {"position_id": "12", "direction": "sell", "instrument": "USDJPY", "volume": "1.00",
             "open_price": "151.000", "state": "open", "create_time": iso(NOW - 300)},
        ]
        self.orders = [
            {"order_id": "21", "position_id": "11", "order_type": "sltp", "state": "placed",
             "stop_loss_price": "1.08500", "take_profit_price": "1.12000"},
            {"order_id": "22", "order_type": "limit", "state": "placed", "direction": "sell",
             "instrument": "XAUUSD", "volume": "0.05", "price": "2450.00",
             "stop_loss_price": None, "take_profit_price": "2400.00", "create_time": iso(NOW)},
        ]
        self.reject_next = None

    def instruments(self):
        return list(COND)

    def conditions(self, name):
        return COND[name]

    def account(self):
        return {"account_id": "777", "account_name": "Standard",
                "settings": {"currency": "USD", "leverage": "1:500"}}

    def snapshot(self):
        return {"orders": self.orders, "positions": self.positions,
                "account_state": {"balance": "1000.00", "equity": "1095.00", "used_margin": "50.00"}}

    def candles_back(self, name, tf, n, end=None, price_type="bid"):
        self.calls.append(("candles", name, tf, n, end, price_type))
        if price_type == "both":
            return [{"time": iso(NOW - 60), "bid": {"close": 1.2}, "ask": {"close": 1.3}}]
        return [{"time": iso(NOW - 60 * (n - i)), "open": 1, "high": 2, "low": 0.5,
                 "close": 1.5, "volume": 3} for i in range(n)]

    def deals_history(self, frm, to, instrument=None, **kw):
        return [{"event_time": "x", "deal": d} for d in [
            {"deal_id": "1", "order_id": "31", "position_id": "5", "type": "open",
             "direction": "buy", "instrument": "EURUSD", "volume": "0.10", "price": "1.08000",
             "create_time": iso(NOW - 7200)},
            {"deal_id": "2", "position_id": "5", "type": "swap_fee",
             "profit": {"amount": "-0.25", "currency": "USD"}, "create_time": iso(NOW - 4000)},
            {"deal_id": "3", "order_id": "32", "position_id": "5", "type": "close",
             "direction": "sell", "instrument": "EURUSD", "volume": "0.10", "price": "1.08500",
             "profit": {"amount": "50.00", "currency": "USD"}, "commission": "-0.70",
             "create_time": iso(NOW - 3600)},
        ]]

    def orders_history(self, frm, to, instrument=None, **kw):
        return [{"event_time": "x", "order": {"order_id": "32", "reason": "tp"}}]

    # writes: each returns an ACK; wait() resolves it with a transaction event
    def _ack(self, kind, **kw):
        self.calls.append((kind, kw))
        return {"operation_id": "op1", "client_request_id": "cid1", "kind": kind, "kw": kw}

    def open_position(self, name, side, vol, **kw):
        return self._ack("open", name=name, side=side, vol=vol, **kw)

    def place_order(self, name, side, kind, vol, price, **kw):
        return self._ack("order", name=name, side=side, type=kind, vol=vol, price=price, **kw)

    def attach_sltp(self, pid, **kw):
        return self._ack("sltp", pid=pid, **kw)

    def modify_order(self, oid, **kw):
        return self._ack("modify", oid=oid, **kw)

    def cancel_order(self, oid, **kw):
        return self._ack("cancel", oid=oid)

    def close_position(self, pid, **kw):
        return self._ack("close", pid=pid, **kw)

    def wait(self, ack, timeout=20, events=None):
        if self.reject_next:
            code, self.reject_next = self.reject_next, None
            raise E.TradeRejected(E.explain(code), code=code, operation_id="op1")
        kind, kw = ack["kind"], ack["kw"]
        payload = {}
        if kind == "open":
            payload = {"positions": [{"position_id": "99", "instrument": kw["name"],
                                      "direction": kw["side"], "state": "open",
                                      "open_price": "1.10010"}],
                       "deals": [{"type": "open", "price": "1.10012"}]}
        elif kind == "order":
            payload = {"orders": [{"order_id": "98", "order_type": kw["type"], "price": kw["price"]}]}
        elif kind == "close":
            payload = {"deals": [{"type": "close", "price": "1.09995"}]}
        return {"ok": True, "status": "confirmed", "operation_id": "op1",
                "client_request_id": "cid1", "event": {"payload": payload}}


class FakeEvents:
    def __init__(self, client):
        self.c = client
        self.connected = True
        self.hmr = {}
        self.hmr_at = time.time()
        self.hmr_wanted = []
        self.auth_failed = False

    authoritative = True

    def start(self):
        return self

    def touch(self):
        pass

    def at_stake(self):
        return True

    def want_hmr(self, names):
        self.hmr_wanted.extend(n for n in names if n not in self.hmr_wanted)

    def state(self):
        s = self.c.snapshot()
        return {"orders": list(s["orders"]), "positions": list(s["positions"]),
                "account_state": dict(s["account_state"]), "authoritative": True}


class FakeTicks:
    connected = True
    running = True

    def __init__(self):
        self.ticks = {n: {"instrument": n, "bid": b, "ask": a, "time": iso(NOW), "at": NOW}
                      for n, (b, a) in TICKS.items()}

    def start(self):
        return self

    def touch(self):
        pass

    def add(self, names):
        pass

    def get(self, name, wait=0.0):
        return self.ticks.get(name)


class Adapter(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        e = exapi_hub.Entry.__new__(exapi_hub.Entry)
        e.user_id, e.account, e.fingerprint, e.read_only = "u1", "777", "fp", False
        e.client = self.client
        import threading
        e.lock = threading.RLock()
        e.events, e.ticks = FakeEvents(self.client), FakeTicks()
        e.used_at = e.checked_at = time.time()
        e.names, e.names_at, e.specs = None, 0.0, {}
        e.account_info, e.account_at, e.snap, e.snap_at = None, 0.0, None, 0.0
        e.warming, e.no_tick = True, {}
        self.entry = e
        self.tags = {}
        hub = exapi_hub.HUB
        self._patches = [
            (hub, "entry", lambda uid, acct: e),
            (exapi_store, "account_row", lambda uid, acct: {
                "server": None, "name": "Standard", "currency": "USD", "leverage": 500,
                "is_real": True, "key_id": "k1", "key_access": "full",
                "account_status": "active", "platform": "mt5"}),
            (exapi_store, "tags", lambda uid, acct: dict(self.tags)),
            (exapi_store, "tag_set", lambda uid, acct, ref, tag: self.tags.__setitem__(str(ref), tag)),
            (exapi_store, "set_error", lambda *a, **k: None),
        ]
        self._orig = [(o, n, getattr(o, n)) for o, n, _ in self._patches]
        for o, n, v in self._patches:
            setattr(o, n, v)
        self.t = exapi_trader.ExnessApiTrader("777", "u1")

    def tearDown(self):
        for o, n, v in self._orig:
            setattr(o, n, v)

    def test_resolve_suffix_and_case(self):
        self.assertEqual(self.t.resolve("eurusd"), "EURUSD")
        self.assertEqual(self.t.resolve("XAUUSDm"), "XAUUSD")
        with self.assertRaises(ValueError):
            self.t.resolve("AAPL")

    def test_instrument_and_prices(self):
        ins = self.t.instrument("EURUSD")
        self.assertEqual((ins["digits"], ins["contract_size"], ins["volume_step"]), (5, 100000.0, 0.01))
        self.assertEqual(ins["category"], "forex")
        self.assertEqual(self.t.price("EURUSD", "ask"), 1.1001)
        self.assertEqual(self.t.quote("XAUUSD"), {"bid": 2400.0, "ask": 2400.3})
        cheap = {i["symbol"]: i for i in self.t.instruments()}
        self.assertEqual(cheap["USDJPY"]["digits"], 3)       # guessed until warmed, then real

    def test_price_falls_back_to_last_bar(self):
        self.entry.ticks.ticks.pop("EURUSD")
        self.assertEqual(self.t.price("EURUSD", "bid"), 1.2)
        self.assertEqual(self.t.price("EURUSD", "ask"), 1.3)

    def test_positions_join_sltp_and_mark_profit(self):
        pos = {p["position_id"]: p for p in self.t.positions()}
        a, b = pos["11"], pos["12"]
        self.assertEqual((a["type"], a["sl"], a["tp"], a["sltp_order_id"]), (0, 1.085, 1.12, "21"))
        self.assertAlmostEqual(a["profit"], 100.0, places=2)          # 0.1 x 0.01 x 100000
        # sell 1 lot USDJPY 151.000 -> ask 150.010: 0.99 JPY x 100000 / 150.000 (USDJPY bid)
        self.assertAlmostEqual(b["profit"], round(0.99 * 100000 / 150.0, 2), places=2)
        self.assertEqual((b["sl"], b["tp"], b["type"]), (None, None, 1))

    def test_orders_and_balance(self):
        o = self.t.orders()
        self.assertEqual(len(o), 1)
        self.assertEqual((o[0]["type"], o[0]["price"], o[0]["tp"], o[0]["ticket_id"]), (3, 2450.0, 2400.0, "22"))
        b = self.t.balance()
        self.assertEqual((b["balance"], b["equity"], b["margin"], b["free_margin"]), (1000.0, 1095.0, 50.0, 1045.0))

    def test_history_and_closed_position(self):
        h = self.t.history(0, 9007199254740991)
        self.assertEqual(len(h), 1)
        r = h[0]
        self.assertEqual((r["type"], r["open_price"], r["close_price"], r["profit"], r["reason"], r["swap"]),
                         (0, 1.08, 1.085, 50.0, 5, -0.25))
        c = self.t.closed_position("5")
        self.assertEqual((c["closed_by"], c["profit"], c["close_price"]), ("tp", 50.0, 1.085))
        self.assertIsNone(self.t.closed_position("11"))              # still open

    def test_a_filled_order_names_its_position(self):
        """Exness gives a filled order's position a number of its own. The opening deal names
        both, and the order's tag goes with it (17 Dec 2026: fills were recorded as cancelled,
        and the goal placed the same order again)."""
        self.tags["31"] = "ap:goal1"
        self.assertEqual(self.t.filled_position("31"), "5")
        self.assertEqual(self.tags.get("5"), "ap:goal1")
        self.assertIsNone(self.t.filled_position("22"))      # still resting
        self.assertIsNone(self.t.filled_position("99"))      # never filled

    def test_candles_shape_and_sentinel(self):
        rows = self.t.raw_candles("EURUSD", 7, 3, "bid", end_ms=9007199254740991)
        self.assertEqual(self.client.calls[-1][:6], ("candles", "EURUSD", "M5", 3, None, "bid"))
        self.assertEqual(len(rows), 3)
        self.assertEqual(set(rows[0]), {"t", "o", "h", "l", "c", "v"})

    def test_margin_and_hmr_cap(self):
        # forex: 0.1 x 100000 x EURUSD(1.1) / 500
        self.assertAlmostEqual(self.t.margin_required("EURUSD", 0.1), 22.0, places=2)
        self.entry.events.hmr = {"1": {"period_id": "1", "event_type": "regular",
                                       "instruments": ["EURUSD"], "leverage": "1:200",
                                       "start_time": iso(NOW - 60)[:19].replace("T", " "),
                                       "end_time": iso(NOW + 600)[:19].replace("T", " ")}}
        self.assertAlmostEqual(self.t.margin_required("EURUSD", 0.1), 55.0, places=2)
        st = self.t.hmr_status("EURUSD")
        self.assertTrue(st["in_hmr"])
        self.assertEqual(st["leverage_cap"], 200)

    def test_market_order_with_tag(self):
        r = self.t.market_buy("EURUSD", 0.013, sl=1.08)
        kind, kw = self.client.calls[-1]
        self.assertEqual((kind, kw["vol"], kw["stop_loss"], kw["side"]), ("open", "0.01", "1.08", "buy"))
        self.assertEqual(r["order"]["position_id"], "99")
        self.assertEqual(r["order"]["price"], 1.10012)
        r = self.t.place_order("EURUSD", 0.02, "buy", tag="autopilot:g1")
        self.assertEqual(self.tags["99"], "autopilot:g1")
        self.assertNotIn("tag_unsupported", r)

    def test_pending_order(self):
        r = self.t.sell_limit("XAUUSD", 0.05, 2450.123, tp=2400)
        kind, kw = self.client.calls[-1]
        self.assertEqual((kind, kw["type"], kw["price"], kw["side"]), ("order", "limit", "2450.12", "sell"))
        self.assertEqual(r["order"]["ticket_id"], "98")

    def test_modify_position_paths(self):
        self.t.modify_position("11", sl=1.0875, tp=1.12)              # has an sltp order: edit it
        self.assertEqual(self.client.calls[-1], ("modify", {"oid": "21", "stop_loss": "1.0875",
                                                            "take_profit": "1.12"}))
        self.t.modify_position("12", sl=152.5, tp=0)                  # none yet: attach one
        self.assertEqual(self.client.calls[-1], ("sltp", {"pid": "12", "stop_loss": "152.5",
                                                          "take_profit": None}))
        self.t.delete_sl_tp(position_id="11")                         # both removed: cancel it
        self.assertEqual(self.client.calls[-1], ("cancel", {"oid": "21"}))

    def test_close_partial_and_full(self):
        self.t.close_position("11", 0.05)                             # market execution: no price
        self.assertEqual(self.client.calls[-1], ("close", {"pid": "11", "volume": "0.05",
                                                           "price": None, "deviation": None}))
        r = self.t.close_position("11", 0.10)
        self.assertEqual(self.client.calls[-1], ("close", {"pid": "11", "volume": None,
                                                           "price": None, "deviation": None}))
        self.assertEqual(r["position"]["price"], 1.09995)
        with self.assertRaises(core_brokers.AccountRefused):
            self.t.close_position("404", 0.1)

    def test_instant_execution_names_price_and_slippage(self):
        # Exness Pro accounts: a deal without a price is requoted, closes included.
        orig = self.t.instrument
        with mock.patch.object(self.t, "instrument",
                               side_effect=lambda s: dict(orig(s), exec_mode="instant")):
            self.t.close_position("12", None)                         # a sell: closed by a buy at the ask
            self.assertEqual(self.client.calls[-1], ("close", {"pid": "12", "volume": None,
                                                               "price": "150.01", "deviation": 20}))
            self.t.market_buy("XAUUSD", 0.01)                         # 30-point spread: twice it
            kind, kw = self.client.calls[-1]
            self.assertEqual((kind, kw["price"], kw["deviation"]), ("open", "2400.3", 60))
            self.t.market_sell("EURUSD", 0.01, deviation=7)           # the caller's own wins
            kind, kw = self.client.calls[-1]
            self.assertEqual((kw["price"], kw["deviation"]), ("1.1", 7))

    def test_rejections_in_words(self):
        self.client.reject_next = 5006
        with self.assertRaises(exapi_trader.TradeRefused) as cm:
            self.t.place_order("EURUSD", 0.01, "buy", emergency=True)
        self.assertIn("free margin", str(cm.exception))
        self.client.reject_next = 2002
        with self.assertRaises(core_brokers.AccountRefused):
            self.t.place_order("EURUSD", 0.01, "buy", emergency=True)

    def test_read_only_key_cannot_trade(self):
        exapi_store.account_row = lambda uid, acct: {
            "server": None, "name": "x", "currency": "USD", "leverage": 500, "is_real": True,
            "key_id": "k1", "key_access": "read", "account_status": "active", "platform": "mt5"}
        t = exapi_trader.ExnessApiTrader("777", "u1")
        with self.assertRaises(core_brokers.AccountRefused) as cm:
            t.place_order("EURUSD", 0.01, "buy", emergency=True)
        self.assertIn("read-only", str(cm.exception))

    def test_gateway_errors_map_to_core(self):
        def boom(*a, **k):
            raise E.AuthError(E.explain(1001), code=1001)
        self.client.snapshot = boom
        self.entry.events.authoritative = False
        self.entry.events.state = lambda: {"account_state": {}}
        with self.assertRaises(core_brokers.SessionExpired) as cm:
            self.t.balance()
        self.assertIn("Accounts page", str(cm.exception))

    def test_live_stream_rows_are_price_only(self):
        import threading
        stop = threading.Event()
        got = []

        def snap(s):
            got.append(s)
            stop.set()
        self.t.live_stream(snap, stop)
        s = got[0]
        self.assertEqual(s["floating_profit"], round(sum(r["profit"] for r in s["positions"]), 2))
        r11 = next(r for r in s["positions"] if r["position_id"] == "11")
        self.assertAlmostEqual(r11["profit"], 100.0, places=2)       # swap/commission not added again
        self.assertEqual(r11["swap"], -0.4)


if __name__ == "__main__":
    unittest.main()
