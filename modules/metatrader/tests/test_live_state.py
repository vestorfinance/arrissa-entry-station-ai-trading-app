"""
Offline tests: the MT5 session answers prices, positions and the account from
memory, kept current by the server's pushes, the way the Exness API adapter
answers from its streams. No network, no broker: the client's `send_command`
is replaced by a fake that counts what would have gone on the wire.

    python -m unittest discover -s modules/metatrader/tests
"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend"))
for core in (os.getenv("CORE_BACKEND"), HERE.parents[2] / "backend", "/app/backend"):
    if core and (Path(core) / "brokers.py").exists():
        sys.path.insert(1, str(core))
        break

from mt5web import client as C                 # noqa: E402
from mt5web import positions as pos_mod        # noqa: E402
from mt5web import protocol as p               # noqa: E402
from mt5web.account import Account             # noqa: E402
import mt_hub                                   # noqa: E402


def position(pid, symbol="EURUSD", volume=1_000_000, profit=0.0):
    return pos_mod.Position(position_id=pid, trade_order=pid, symbol=symbol, side=0,
                            price_open=1.1, price_close=1.1, sl=0.0, tp=0.0,
                            volume=volume, profit=profit, digits=5, commission=0.0,
                            storage=0.0, comment="", time_create=0, time_update=0)


ACCOUNT = Account(balance=1000.0, credit=0.0, currency="USD", currency_digits=2,
                  leverage=500, name="Demo")


class FakeWire:
    """What the server would answer, and a count of every command asked."""

    def __init__(self):
        self.sent = []
        self.snapshot = [position(1)]
        self.orders = []
        self.balance = 1000.0
        self.gate = None             # an asyncio.Event a cmd-3 answer waits on, when set

    async def send_command(self, cmd, body=b""):
        self.sent.append(cmd)
        if cmd == p.CMD_ACCOUNT and self.gate is not None:
            await self.gate.wait()
        return SimpleNamespace(command=cmd, code=0, body=cmd)

    def count(self, cmd):
        return self.sent.count(cmd)


def make_client(wire):
    c = C.MT5WebClient(SimpleNamespace(ws_url="wss://x", static_key=lambda: b""))
    c._key, c._transport = b"k" * 16, object()          # "connected", for the background re-read
    c.send_command = wire.send_command
    patches = [
        mock.patch.object(pos_mod, "parse_snapshot", lambda body: list(wire.snapshot)),
        mock.patch.object(pos_mod, "parse_snapshot_orders", lambda body: list(wire.orders)),
        mock.patch.object(C.account_mod, "parse_account",
                          lambda body: Account(**{**ACCOUNT.__dict__, "balance": wire.balance})),
    ]
    for pt in patches:
        pt.start()
    return c, patches


class LiveState(unittest.TestCase):
    def setUp(self):
        self.wire = FakeWire()
        self.c, self.patches = make_client(self.wire)

    def tearDown(self):
        for pt in self.patches:
            pt.stop()

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_positions_read_once_then_from_pushes(self):
        async def go():
            first = await self.c.get_positions()
            again = await self.c.get_positions()
            self.assertEqual(self.wire.count(p.CMD_TRADING_OPENED), 1)   # one snapshot per session
            self.assertEqual([x.position_id for x in again], [1])
            first[0].profit = 99.0                                       # a caller pricing its copy
            self.assertEqual((await self.c.get_positions())[0].profit, 0.0)
            self.c._book[2] = position(2, "XAUUSD")                      # opened since login (push)
            self.c._book[1] = position(1, volume=0)                      # closed since login (push)
            self.assertEqual([x.position_id for x in await self.c.get_positions()], [2])
            self.assertEqual(self.wire.count(p.CMD_TRADING_OPENED), 1)
            await self.c.get_positions(fresh=True)
            self.assertEqual(self.wire.count(p.CMD_TRADING_OPENED), 2)
        self.run_async(go())

    def test_orders_always_asked(self):
        async def go():
            self.wire.orders = ["o1"]
            self.assertEqual(await self.c.get_orders(), ["o1"])
            await self.c.get_orders()
            self.assertEqual(self.wire.count(p.CMD_TRADING_OPENED), 2)
        self.run_async(go())

    def test_account_from_memory_refreshed_after_a_deal(self):
        async def go():
            self.assertEqual((await self.c.get_account()).balance, 1000.0)
            await self.c.get_account()
            self.assertEqual(self.wire.count(p.CMD_ACCOUNT), 1)
            # A deal lands: the balance moves at the server and a cmd-19 result arrives.
            self.wire.balance = 1012.5
            fut = asyncio.get_event_loop().create_future()
            self.c._trades[7] = fut
            with mock.patch.object(C.trade, "parse_trade_result",
                                   lambda body: SimpleNamespace(action_id=7, retcode=10009)), \
                 mock.patch.object(C.trade, "is_final", lambda code: True):
                self.c._dispatch(SimpleNamespace(command=p.CMD_TRADE_RESULT, code=0, body=b""))
            self.assertTrue(fut.done())
            self.assertEqual((await self.c.get_account()).balance, 1000.0)   # never waits for it
            await self.c._account_task
            self.assertEqual((await self.c.get_account()).balance, 1012.5)   # a round trip later
            self.assertEqual(self.wire.count(p.CMD_ACCOUNT), 2)
        self.run_async(go())

    def test_pushes_during_a_reread_cost_one_more_not_many(self):
        async def go():
            await self.c.get_account()
            self.wire.gate = asyncio.Event()
            for _ in range(5):                       # five pushes while the re-read is out
                self.c._account_changed()
                await asyncio.sleep(0)
            self.wire.gate.set()
            await self.c._account_task
            self.assertEqual(self.wire.count(p.CMD_ACCOUNT), 1 + 2)
        self.run_async(go())

    def test_a_new_symbol_does_not_hold_a_price_for_seconds(self):
        async def go():
            self.c._symbol_meta = {"EURUSD": {"id": 3, "digits": 5}}
            self.c._subscribe = mock.AsyncMock()
            self.c.get_bars = mock.AsyncMock(return_value=[{"close": 1.2345}])
            t0 = asyncio.get_event_loop().time()
            self.assertEqual(await self.c.mid_price("EURUSD"), 1.2345)      # no tick: the last bar
            self.assertLess(asyncio.get_event_loop().time() - t0, C.FIRST_TICK_WAIT + 0.2)
            self.c._ticks[3] = (110000, 110010)
            self.assertAlmostEqual(await self.c.mid_price("EURUSD"), 1.10005)
        self.run_async(go())


class Warm(unittest.TestCase):
    def test_new_session_follows_what_the_last_one_did(self):
        async def go():
            hub = mt_hub.SessionHub()
            key = ("u", "1")
            old = SimpleNamespace(followed_names=lambda: ["XAUUSD", "EURUSD"],
                                  close=mock.AsyncMock())
            hub._sessions[key] = SimpleNamespace(client=old)
            await hub._drop(key)
            self.assertEqual(hub._followed[key], ["XAUUSD", "EURUSD"])

            wire = FakeWire()
            wire.snapshot = [position(5, "USDJPY")]
            c, patches = make_client(wire)
            try:
                c._symbol_meta = {n: {"id": i, "digits": 5} for i, n in
                                  enumerate(["EURUSD", "USDJPY", "XAUUSD", "GBPUSD"])}
                c._subscribe = mock.AsyncMock()
                c.get_specs = mock.AsyncMock(return_value={})
                await hub._warm_now(key, c)
                c.get_specs.assert_awaited_once()
                self.assertEqual(c.get_specs.await_args.args[0], ["EURUSD", "USDJPY", "XAUUSD"])
                subscribed = set(c._subscribe.await_args.args[0])
                self.assertEqual(subscribed, {0, 1, 2})
                self.assertEqual(wire.count(p.CMD_ACCOUNT), 1)
            finally:
                for pt in patches:
                    pt.stop()
        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
