"""Async MT5 web client — connect, crypto handshake, login, trade.

The socket is driven by a single background reader task that consumes every
frame exactly once and routes it:
  - cmd 10 (transaction pushes)  -> update the live position book
  - cmd 19 (trade result)        -> resolve the waiting trade by action_id
  - anything else with a waiter  -> the response to a command we sent
  - otherwise                    -> an unsolicited push, ignored

This makes the connection safe to keep open and reuse across many requests: no
frame is ever left buffered to desync a later read. Two calls of the same
command queue on a per-command lock; trade requests are pipelined (several in
flight, acks matched in send order, results by action id).

Usage::

    async with MT5WebClient(broker) as client:
        await client.login(12345678, "secret")
        opened = await client.open_market("BTCUSD#", TradeType.SELL, 0.01, digits=2)
        await client.close_position("BTCUSD#", opened.order,
                                    TradeType.SELL, 0.01, digits=2,
                                    price=opened.ask)
"""

from __future__ import annotations

import asyncio
import collections
import dataclasses
import logging

import time

from . import (account as account_mod, auth, crypto, history as history_mod,
               positions as pos_mod, protocol as p, specs as specs_mod,
               symbols as sym_mod, trade)
from .config import Broker
from .transport import TransportClosed, open_transport

log = logging.getLogger("mt5web")

FIRST_ACTION_ID = 1000  # the terminal starts its request counter at 1000
CMD_RECORDS = 10        # transaction/position pushes
CMD_HISTORY = 11        # historical bars / chart rates
CMD_SUBSCRIBE = 7       # subscribe to tick pushes for a set of symbol ids
CMD_TICK = 8            # server push: a symbol tick (bid/ask)
CMD_SYMBOL_SPECS = 18   # symbol specifications (contract size, volume limits)
CMD_HEARTBEAT = 51      # app-level keepalive ping
KEEPALIVE_INTERVAL = 15.0  # seconds between heartbeats
INSTANT_RETRIES = 6         # re-sends at a new price after a requote (instant execution)
INSTANT_DEVIATION_PAD = 10  # points added to 2x the current spread as max slippage
TRADE_GAP = 0.05            # min seconds between two trade requests on one session (<= 20/s)
ACCOUNT_REFRESH = 30.0      # seconds: re-read the account in the background at least this often
FIRST_TICK_WAIT = 0.3       # seconds a price waits for a new symbol's first tick before using its last bar


class MT5Error(Exception):
    """A command returned a non-zero result code."""

    def __init__(self, command: int, code: int):
        self.command = command
        self.code = code
        super().__init__(f"command {command} failed with code {code}")


class TradeRejected(Exception):
    """A trade reached a final state that isn't success (requote, reject, ...)."""

    def __init__(self, result: "trade.TradeResult"):
        self.result = result
        super().__init__(f"trade rejected: retcode={result.retcode}")


class MT5WebClient:
    def __init__(self, broker: Broker, *, open_timeout: float = 15.0,
                 recv_timeout: float = 15.0, trade_timeout: float = 30.0):
        self.broker = broker
        self.open_timeout = open_timeout
        self.recv_timeout = recv_timeout
        self.trade_timeout = trade_timeout
        self._transport = None
        self._key: bytes | None = None
        self._token: bytes | None = None
        self._action_id = FIRST_ACTION_ID
        self._reader: asyncio.Task | None = None
        self._keepalive: asyncio.Task | None = None
        self._pending: dict[int, asyncio.Future] = {}       # command -> response future
        self._trades: dict[int, asyncio.Future] = {}        # action_id -> result future
        self._trade_acks: collections.deque = collections.deque()   # cmd-12 acks, in send order
        self._trade_send = asyncio.Lock()                   # keeps cmd-12 sends in ack-queue order
        self._book: dict[int, pos_mod.Position] = {}        # live positions
        self._pnl_k: dict[str, tuple[float, float]] = {}    # symbol -> (profit per lot per price unit, when)
        self.orders: list[pos_mod.Order] = []               # open pending orders (from the last cmd-4 snapshot)
        self._snap: list[pos_mod.Position] | None = None    # cmd-4 positions, as at login (see get_positions)
        self._account: account_mod.Account | None = None    # latest account snapshot
        self._account_at: float = 0.0                       # monotonic time of the last cmd 3 / cmd 14
        self._account_task: asyncio.Task | None = None      # the background re-read, when one runs
        self._account_again = False                         # something changed while it ran
        self._symbol_meta: dict[str, dict] | None = None    # name -> {id, digits}
        self._ticks: dict[int, tuple[int, int]] = {}        # symbol id -> (bid_raw, ask_raw)
        self._tick_at: dict[int, float] = {}                # symbol id -> monotonic time of last tick push
        self._subscribed: set[int] = set()                  # symbol ids we've subscribed for ticks
        self._subscribed_at: float = 0.0                     # monotonic time of the last cmd 7
        self._spec_cache: dict[str, dict] = {}              # name -> cmd-18 essentials (filling/digits/volumes)
        self.on_update = None                               # callback(kind) on live push

    # --- connection lifecycle ---------------------------------------------
    async def connect(self) -> None:
        log.debug("connecting to %s (impersonate=%r)",
                  self.broker.ws_url, getattr(self.broker, "impersonate", ""))
        self._transport = await open_transport(
            self.broker, open_timeout=self.open_timeout)
        await self._handshake()
        self._reader = asyncio.create_task(self._read_loop())
        self._keepalive = asyncio.create_task(self._keepalive_loop())

    async def close(self) -> None:
        for task in (self._keepalive, self._reader):
            if task:
                task.cancel()
        self._keepalive = self._reader = None
        if self._transport is not None:
            await self._transport.close()
            self._transport = None
        self._fail_all(TransportClosed("closed"))

    async def _keepalive_loop(self) -> None:
        """Keep the session warm with periodic cmd-51 heartbeats, and the account
        current for what the server pushes nothing about (a deposit)."""
        try:
            while True:
                await asyncio.sleep(KEEPALIVE_INTERVAL)
                await self.send_command(CMD_HEARTBEAT)
                if time.monotonic() - self._account_at >= ACCOUNT_REFRESH:
                    self._account_changed()
        except (TransportClosed, asyncio.CancelledError, asyncio.TimeoutError):
            pass  # connection gone — the next real request reconnects

    async def __aenter__(self) -> "MT5WebClient":
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # --- crypto handshake (cmd 0), done inline before the reader starts ----
    async def _handshake(self) -> None:
        static_key = self.broker.static_key()
        token = b"\x00" * 64
        await self._transport.send(
            p.pack_frame(crypto.encrypt(p.build_command(p.CMD_AUTH_START, token),
                                        static_key)))
        raw = await asyncio.wait_for(self._transport.recv(), timeout=self.recv_timeout)
        resp = p.parse_response(crypto.decrypt(p.unpack_frame(raw), static_key))
        if resp.command != p.CMD_AUTH_START or resp.code != 0:
            raise MT5Error(resp.command, resp.code)
        self._token = resp.body[2:66]
        self._key = resp.body[66:]
        if len(self._key) not in (16, 24, 32):
            raise ValueError(f"unexpected session key length {len(self._key)}")
        log.debug("handshake complete, session key %d bytes", len(self._key))

    # --- background reader -------------------------------------------------
    async def _read_loop(self) -> None:
        try:
            while True:
                raw = await self._transport.recv()
                try:
                    resp = p.parse_response(
                        crypto.decrypt(p.unpack_frame(raw), self._key))
                except Exception:  # noqa: BLE001 - ignore undecodable frames
                    continue
                try:
                    self._dispatch(resp)
                except Exception as exc:  # noqa: BLE001
                    # one message we can't handle must not kill the session (it looked like
                    # "session dropped" and reconnected forever) — log it and keep reading
                    log.warning("mt5web: handling cmd %s (%d bytes) failed: %s: %s",
                                resp.command, len(resp.body or b""), type(exc).__name__, exc)
        except (TransportClosed, asyncio.CancelledError):
            pass
        except Exception as exc:  # noqa: BLE001
            self._fail_all(exc)
            return
        self._fail_all(TransportClosed("closed"))

    def _dispatch(self, resp: p.Response) -> None:
        cmd = resp.command
        if cmd == CMD_RECORDS:
            # keep every update (incl. volume 0 = closed) so get_positions can
            # override a lagging cmd-4 snapshot in both directions
            for pos in pos_mod.extract_positions(resp.body):
                self._book[pos.position_id] = pos
            self._account_changed()             # a deal moves the balance
            self._fire_update("positions")
            return
        if cmd == p.CMD_ACCOUNT_UPDATE:
            try:
                self._account = account_mod.parse_account(resp.body)
                self._account_at = time.monotonic()
                self._fire_update("account")
            except Exception:  # noqa: BLE001
                pass
            return
        if cmd == CMD_TICK:
            for sid, bid, ask in specs_mod.parse_ticks(resp.body):   # a push can batch several ticks
                # brokers send PARTIAL ticks: an unchanged field arrives as 0.
                # Keep the last known value so a cached quote never has a 0 side.
                if bid <= 0 or ask <= 0:
                    prev = self._ticks.get(sid)
                    if prev:
                        bid, ask = bid or prev[0], ask or prev[1]
                self._ticks[sid] = (bid, ask)
                self._tick_at[sid] = time.monotonic()
            return
        if cmd == p.CMD_TRADE_RESULT:
            result = trade.parse_trade_result(resp.body)
            fut = self._trades.get(result.action_id)
            if fut and not fut.done() and trade.is_final(result.retcode):
                self._trades.pop(result.action_id, None)
                fut.set_result(result)
                self._account_changed()
            return
        if cmd == p.CMD_TRADE and self._trade_acks:
            fut = self._trade_acks.popleft()            # acks come back in the order sent
            if not fut.done():
                fut.set_result(resp)
            return
        fut = self._pending.pop(cmd, None)
        if fut and not fut.done():
            fut.set_result(resp)
        # else: an unsolicited push we don't wait on — ignore

    def _account_changed(self) -> None:
        """The balance may have moved: re-read the account (cmd 3) in the
        background. Readers keep the last answer meanwhile and have the new one
        a round trip later, so nothing on an order's path waits for it."""
        if self._key is None or self._transport is None:
            return
        if self._account_task is not None and not self._account_task.done():
            self._account_again = True          # read once more when this one lands
            return
        self._account_task = asyncio.ensure_future(self._refresh_account())

    async def _refresh_account(self) -> None:
        while True:
            self._account_again = False
            try:
                await self.get_account(fresh=True)
            except Exception:  # noqa: BLE001 - the next push or heartbeat tries again
                return
            if not self._account_again:
                return

    def _fire_update(self, kind: str) -> None:
        cb = self.on_update
        if cb:
            try:
                cb(kind)
            except Exception:  # noqa: BLE001
                pass

    def _fail_all(self, exc: BaseException) -> None:
        for fut in list(self._pending.values()) + list(self._trades.values()) + list(self._trade_acks):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()
        self._trades.clear()
        self._trade_acks.clear()

    # --- low-level send/await ---------------------------------------------
    async def _raw_send(self, cmd: int, body: bytes = b"") -> None:
        if self._key is None or self._transport is None:
            raise RuntimeError("not connected")
        await self._transport.send(p.pack_frame(crypto.encrypt(
            p.build_command(cmd, body), self._key)))

    async def send_command(self, cmd: int, body: bytes = b"") -> p.Response:
        """Send a command and await its routed response."""
        if cmd not in p.COMMANDS:
            raise ValueError(f"unknown command {cmd}")
        # Responses are routed by command id (one waiter per command), so two calls of
        # the same command must not overlap: they queue on a per-command lock. Different
        # commands still run concurrently; trade results (cmd 19) are matched by action id,
        # so several trades can be in flight once their cmd-12 acks are back.
        locks = self.__dict__.setdefault("_cmd_locks", {})
        lock = locks.get(cmd)
        if lock is None:
            lock = locks[cmd] = asyncio.Lock()
        async with lock:
            loop = asyncio.get_event_loop()
            fut: asyncio.Future = loop.create_future()
            self._pending[cmd] = fut
            try:
                await self._raw_send(cmd, body)
                resp = await asyncio.wait_for(fut, timeout=self.recv_timeout)
            finally:
                if self._pending.get(cmd) is fut:
                    self._pending.pop(cmd, None)
        if resp.code != 0:
            raise MT5Error(resp.command, resp.code)
        return resp

    # --- auth --------------------------------------------------------------
    async def login(self, login: int, password: str, *,
                    cid: bytes | None = None, otp: str = "") -> auth.LoginResult:
        body = auth.build_login_payload(
            login=login, password=password, url=self.broker.login_url,
            cid=cid, otp=otp, version=self.broker.protocol_version)
        resp = await self.send_command(p.CMD_LOGIN, body)
        return auth.parse_login_response(resp.body)

    async def logout(self) -> None:
        await self.send_command(p.CMD_LOGOUT)

    # --- trading -----------------------------------------------------------
    def _next_action_id(self) -> int:
        aid = self._action_id
        self._action_id += 1
        return aid

    async def send_trade(self, request: trade.TradeRequest, *,
                         timeout: float | None = None) -> trade.TradeResult:
        """Send a cmd-12 trade request and await its final cmd-19 result.

        Pipelined: several trades can be in flight on one session (bulk close / open run
        side by side). Each cmd-12 ack is matched in send order, each result by action id.
        Requests are spaced TRADE_GAP apart so a burst stays under broker flood limits."""
        gate = self.__dict__.setdefault("_trade_gate", asyncio.Lock())
        async with gate:
            wait = self.__dict__.get("_last_trade_at", 0.0) + TRADE_GAP - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_trade_at = time.monotonic()
        request.action_id = self._next_action_id()
        loop = asyncio.get_event_loop()
        fut19: asyncio.Future = loop.create_future()
        ack: asyncio.Future = loop.create_future()
        self._trades[request.action_id] = fut19
        t0 = loop.time()
        try:
            async with self._trade_send:
                self._trade_acks.append(ack)
                try:
                    await self._raw_send(p.CMD_TRADE, request.serialize())
                except BaseException:
                    if self._trade_acks and self._trade_acks[-1] is ack:
                        self._trade_acks.pop()          # never sent: no ack will come for it
                    raise
            # the cmd-12 ack confirms the request was queued. On a timeout the future stays
            # in the queue (shielded), so a late ack still lines up with the right request.
            resp = await asyncio.wait_for(asyncio.shield(ack), timeout=self.recv_timeout)
            if resp.code != 0:
                raise MT5Error(resp.command, resp.code)
            ack_ms = (loop.time() - t0) * 1000
            result = await asyncio.wait_for(
                fut19, timeout=timeout or self.trade_timeout)
        finally:
            self._trades.pop(request.action_id, None)
        result.ack_ms = round(ack_ms, 1)
        result.elapsed_ms = round((loop.time() - t0) * 1000, 1)
        if not result.ok:
            raise TradeRejected(result)
        return result

    async def _send_with_filling(self, make_req, preferred=trade.Filling.IOC,
                                 modes=None) -> trade.TradeResult:
        """Send a trade, retrying other filling modes if the symbol rejects this
        one (retcode 10030 = unsupported filling). ``make_req(filling)`` builds
        the request for a given mode. ``modes`` is the ordered candidate list
        (from the symbol spec); when omitted we try ``preferred`` then the other
        market-valid modes. BOC is never tried — it's invalid for market orders.
        """
        if modes:
            order = list(modes)
        else:
            pref = preferred if isinstance(preferred, (list, tuple)) else [preferred]
            order = list(pref) + [f for f in trade.Filling.MARKET_ORDER
                                  if f not in pref]
        last = None
        for f in order:
            try:
                return await self.send_trade(make_req(f))
            except TradeRejected as exc:
                if exc.result.retcode != trade.RET_INVALID_FILL:
                    raise
                last = exc
        raise last

    async def _exec_send(self, symbol: str, digits: int, buy: bool, build, *,
                         preferred=trade.Filling.IOC, modes=None, deviation: int = 0,
                         market_price: float = 0.0) -> trade.TradeResult:
        """Send a deal the way the symbol's EXECUTION MODE requires.

        ``build(filling, action, price, deviation)`` returns the TradeRequest.

        * market / exchange execution: action DEAL, ``market_price`` (0 to open).
        * instant execution (e.g. FX/metals/indices on Exness Pro accounts):
          action INSTANT carrying the current price (ask to buy, bid to sell)
          and a max deviation in points; a market-style request is refused with
          10013. If the price moved (requote 10004 / 10020) it is re-sent at the
          new price, up to INSTANT_RETRIES times.
        """
        brief = await self.symbol_brief(symbol)
        modes = modes or brief.get("filling_modes")
        if brief.get("exec_mode") != specs_mod.EXEC_INSTANT:
            return await self._send_with_filling(
                lambda f: build(f, trade.TradeAction.DEAL, market_price, deviation),
                preferred=preferred, modes=modes)
        quote = await self._full_quote(symbol, wait=0.4)
        if not quote:                       # quiet symbol, no tick yet: start from the last
            try:                            # bar's close; the server's requote gives the exact price
                bars = await self.get_bars(symbol, "M1", count=1)
                if bars and bars[-1]["close"] > 0:
                    quote = (bars[-1]["close"], bars[-1]["close"])
            except Exception:               # noqa: BLE001
                quote = None
        last = None
        for _ in range(INSTANT_RETRIES):
            if not quote:
                raise ValueError(f"no live quote for {symbol} (instant execution needs a price)")
            bid, ask = quote
            price = ask if buy else bid
            # Instant execution on Exness takes ~65 ms to >1 s per attempt (broker
            # side) and a requote costs a whole extra attempt, so allow enough
            # slippage to fill first time: 2x the current spread (+pad), or the
            # caller's deviation if larger. A requote is re-sent at its new price.
            dev = max(int(deviation or 0),
                      2 * int(round((ask - bid) * 10 ** digits)) + INSTANT_DEVIATION_PAD)
            try:
                return await self._send_with_filling(
                    lambda f: build(f, trade.TradeAction.INSTANT, price, dev),
                    preferred=preferred, modes=modes)
            except TradeRejected as exc:
                r = exc.result
                if r.retcode not in (trade.RET_REQUOTE, trade.RET_PRICE_CHANGED, trade.RET_PRICE_OFF):
                    raise
                last = exc
                if r.bid > 0 and r.ask > 0:
                    quote = (r.bid, r.ask)                 # the requote carries the new price
                else:
                    await asyncio.sleep(0.05)
                    quote = await self._full_quote(symbol, wait=1.0)
        raise last

    async def _full_quote(self, symbol: str, wait: float = 1.5):
        """(bid, ask) with both sides > 0 and not crossed, or None."""
        loop = asyncio.get_event_loop(); deadline = loop.time() + wait
        while True:
            q = (await self.live_prices([symbol], wait=max(0.0, deadline - loop.time()))).get(symbol)
            if q and q[0] > 0 and q[1] >= q[0]:
                return q
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(0.03)

    async def open_market(self, symbol: str, side: int, lots: float,
                          digits: int, *, filling: int = trade.Filling.IOC,
                          filling_modes: list | None = None,
                          deviation: int = 0, sl: float = 0.0, tp: float = 0.0,
                          comment: str = "") -> trade.TradeResult:
        """Open a position. ``result.order`` is the new position id.

        Works for both market- and instant-execution symbols (see ``_exec_send``).
        ``filling_modes`` is the symbol's ordered candidate list (from its spec);
        if given it's tried in order, otherwise the spec's own list is used. A
        10030 rejection falls through to the remaining market-valid modes.
        """
        volume = trade.lots_to_volume(await self.normalize_lots(symbol, lots))
        return await self._exec_send(
            symbol, digits, side == trade.TradeType.BUY,
            lambda f, action, price, dev: trade.market_order(
                action_id=0, symbol=symbol, side=side, volume=volume,
                digits=digits, filling=f, deviation=dev,
                sl=sl, tp=tp, comment=comment, action=action, price=price),
            preferred=filling, modes=filling_modes, deviation=deviation)

    async def close_position(self, symbol: str, position_ticket: int,
                             position_side: int, lots: float, digits: int,
                             price: float, *, filling: int = trade.Filling.IOC,
                             deviation: int = 0) -> trade.TradeResult:
        """Close a position with an opposing DEAL (``price`` is used for
        market-execution symbols; instant ones use the live quote)."""
        return await self._exec_send(
            symbol, digits, position_side != trade.TradeType.BUY,   # closing a BUY sells
            lambda f, action, px, dev: trade.close_order(
                action_id=0, symbol=symbol, position_ticket=position_ticket,
                position_side=position_side, volume=trade.lots_to_volume(lots),
                digits=digits, price=px, filling=f, deviation=dev, action=action),
            preferred=filling, deviation=deviation, market_price=price)

    async def place_pending(self, symbol: str, order_type: int, lots: float, digits: int, *,
                            price: float, sl: float = 0.0, tp: float = 0.0,
                            comment: str = "", expires_at: int = 0) -> trade.TradeResult:
        """Place a pending order; ``result.order`` is the new order ticket. Pending
        orders rest on the server, so RETURN filling is tried first.

        ``expires_at`` (epoch seconds) makes the order ORDER_TIME_SPECIFIED, so
        the server removes it itself. That matters for anything placing an order
        to catch a condition: without it the order rests until cancelled, and an
        automated system that dies holding one has left a live instruction at the
        broker that nothing is watching."""
        brief = await self.symbol_brief(symbol)
        modes = [trade.Filling.RETURN] + [m for m in (brief.get("filling_modes") or trade.Filling.MARKET_ORDER)
                                          if m != trade.Filling.RETURN]
        lots = await self.normalize_lots(symbol, lots)
        return await self._send_with_filling(
            lambda f: trade.pending_order(action_id=0, symbol=symbol, order_type=order_type,
                                          volume=trade.lots_to_volume(lots), digits=digits,
                                          price=price, sl=sl, tp=tp, comment=comment, filling=f,
                                          expires_at=expires_at),
            modes=modes)

    async def remove_order(self, symbol: str, order_ticket: int, digits: int, *,
                           order_type: int, lots: float, price: float) -> trade.TradeResult:
        """Delete a pending order (needs its type, volume and price, not just the ticket)."""
        return await self.send_trade(trade.remove_order(
            0, symbol, order_ticket, digits, order_type=order_type,
            volume=trade.lots_to_volume(lots), price=price))

    async def modify_order(self, symbol: str, order_ticket: int, digits: int, *, order_type: int,
                           lots: float, price: float, sl: float, tp: float) -> trade.TradeResult:
        """Change a pending order's SL / TP (its type, volume and price are echoed back)."""
        return await self.send_trade(trade.modify_order(
            0, symbol, order_ticket, digits, order_type=order_type,
            volume=trade.lots_to_volume(lots), price=price, sl=sl, tp=tp))

    # --- instruments -------------------------------------------------------
    async def get_symbols(self) -> list[str]:
        """The broker's tradable instrument names (cmd 34)."""
        resp = await self.send_command(p.CMD_SYMBOLS)
        return sym_mod.parse_symbols(resp.body)

    async def get_bars(self, symbol: str, timeframe: str, *, count: int | None = None,
                       from_ts: int | None = None, to_ts: int | None = None) -> list[dict]:
        """Historical OHLCV bars (cmd 11), oldest first. Give ``count`` for the
        most recent N bars, or an explicit ``from_ts``/``to_ts`` window (UTC s)."""
        tf = history_mod.normalize_timeframe(timeframe)
        now = int(time.time())
        to = int(to_ts) if to_ts else now
        if from_ts is not None:
            frm = int(from_ts)
        elif count:
            secs = history_mod.TF_SECONDS[tf]
            # wide window so weekend/holiday gaps still yield `count` bars: 3x the
            # nominal span, plus a floor of ~4 days to cross a closed weekend even
            # for tiny counts on intraday timeframes.
            frm = to - int(count * secs * 3) - max(secs * 10, 4 * 86400)
        else:
            frm = to - history_mod.TF_SECONDS[tf] * 500
        resp = await self.send_command(
            CMD_HISTORY, history_mod.build_request(symbol, tf, frm, to))
        bars = history_mod.parse_bars(resp.body)
        if count and len(bars) > count:
            bars = bars[-count:]
        return bars

    async def get_symbol_meta(self, *, refresh: bool = False) -> dict[str, dict]:
        """``{name: {"id", "digits"}}`` for every symbol (cmd 34), cached."""
        if self._symbol_meta is None or refresh:
            resp = await self.send_command(p.CMD_SYMBOLS)
            self._symbol_meta = specs_mod.parse_symbol_meta(resp.body)
        return self._symbol_meta

    # Names the same instrument goes by on different brokers / account types.
    SYMBOL_ALIASES = (
        ("XAUUSD", "GOLD"), ("XAGUSD", "SILVER"),
        ("US30", "DJ30", "WS30", "US30CASH", "DJI30", "USA30"),
        ("USTEC", "USTECH", "NAS100", "US100", "US100CASH", "NDX100", "USTEC100", "NQ100"),
        ("US500", "SPX500", "SP500", "US500CASH"),
        ("DE30", "DE40", "GER30", "GER40", "DAX40"), ("UK100", "FTSE100"),
        ("USOIL", "WTI", "XTIUSD", "CL-OIL", "OIL", "OILCASH"), ("UKOIL", "BRENT", "XBRUSD"),
    )   # NB: BTCUSD/BTCUSDT are different instruments — never aliased

    async def resolve_symbol(self, name: str) -> str | None:
        """The account's real tradable symbol for a requested name, or None.

        Order: exact -> case-insensitive -> this account's decorated variant
        (suffix/prefix such as XAUUSDm, GOLD#, .US30.) -> the same for known
        aliases. Uses the cached cmd-34 symbol list, so it's free after the
        first call. Lets a caller send "XAUUSD" to any account type.
        """
        if not name:
            return None
        meta = await self.get_symbol_meta()
        if name in meta:
            return name
        upper = {s.upper(): s for s in meta}
        core = {"".join(ch for ch in s.upper() if ch.isalnum()): s for s in sorted(meta, key=len, reverse=True)}

        def variant(want: str) -> str | None:
            w = want.upper()
            if w in upper:
                return upper[w]
            wc = "".join(ch for ch in w if ch.isalnum())
            if wc in core and core[wc].upper().strip("._-# ") == wc:   # .US30. / US30. (punctuation only)
                return core[wc]
            # an account-type decoration is lowercase letters / punctuation only
            # (m, c, #, ., _r ...). An UPPERCASE letter or a digit means a different
            # instrument (BTCUSD vs BTCUSDT, US30 vs US300) — never a variant.
            def deco(x: str) -> bool:
                return bool(x) and not any(ch.isupper() or ch.isdigit() for ch in x)
            cands = [s for s in meta if s.upper().startswith(w) and len(s) - len(w) <= 3 and deco(s[len(w):])
                     and s[:len(w)].upper() == w]
            cands += [s for s in meta if s.upper().endswith(w) and len(s) - len(w) <= 2 and deco(s[:len(s) - len(w)])]
            if cands:
                return sorted(set(cands), key=lambda s: (len(s), s))[0]
            return None

        hit = variant(name)
        if hit:
            return hit
        key = "".join(ch for ch in name.upper() if ch.isalnum())
        for group in self.SYMBOL_ALIASES:
            base = [g for g in group if key == g or (key.startswith(g) and len(key) - len(g) <= 2)]
            if base:
                for alt in group:
                    hit = variant(alt)
                    if hit:
                        return hit
        return None

    def symbol_suggestions(self, name: str, limit: int = 6) -> list[str]:
        """Close matches from the cached symbol list (for a helpful error)."""
        meta = self._symbol_meta or {}
        k = "".join(ch for ch in name.upper() if ch.isalnum())[:3]
        return sorted(s for s in meta if k and k in s.upper())[:limit]

    async def get_specs(self, names: list[str], *, want_price: bool = True,
                        tick_timeout: float = 2.0, full: bool = False) -> dict[str, dict]:
        """Specs (contract, volume limits, allowed filling mode) for each symbol,
        plus a live price when ``want_price``.

        Returns ``{name: {id, digits, contract_size, volume_min, volume_max,
        volume_step, filling, filling_modes, filling_names, currency_base,
        currency_profit, currency_margin, description, category, path, swap_long,
        swap_short, bid, ask, price}}``. With ``full`` also the ``sessions_quote``
        / ``sessions_trade`` trading-hours tables. All from cmd 18; the price by
        subscribing (cmd 7) and awaiting the cmd-8 tick. ``price`` is the ask
        (falls back to bid); ``None`` if no tick or ``want_price`` is false.
        Unknown symbols are omitted.
        """
        meta = await self.get_symbol_meta()
        resolved = [(n, meta[n]) for n in dict.fromkeys(names) if n in meta]
        ids = [m["id"] for _, m in resolved]
        if not ids:
            return {}

        resp = await self.send_command(CMD_SYMBOL_SPECS, specs_mod.build_id_request(ids))
        specs = specs_mod.parse_specs(resp.body, sessions=full)

        if want_price:
            # subscribe (keeps the price live) and wait until every id has a
            # tick — a tick already streaming from a prior subscription counts,
            # so a warm session prices instantly and a quiet market doesn't
            # starve us. The live subscription keeps it at most seconds old.
            # Under a concurrent arm burst a session's reader can be starved and
            # its ticks land late, so we re-send the subscribe partway and wait
            # generously (this runs at arm time, well before the event).
            await self._subscribe(ids)
            loop = asyncio.get_event_loop()
            deadline = loop.time() + tick_timeout
            wanted = set(ids)
            resent = False
            while not wanted <= set(self._ticks) and loop.time() < deadline:
                if not resent and loop.time() > deadline - tick_timeout * 0.5:
                    await self._subscribe([])  # nudge in case it was missed
                    resent = True
                await asyncio.sleep(0.05)

        out: dict[str, dict] = {}
        for name, m in resolved:
            sid, digits = m["id"], m["digits"]
            spec = specs.get(name, {})
            bid = ask = None
            tick = self._ticks.get(sid) if want_price else None
            if tick:
                scale = 10 ** digits
                bid, ask = tick[0] / scale, tick[1] / scale
            out[name] = {
                "id": sid, "digits": digits,
                "contract_size": spec.get("contract_size"),
                "volume_min": spec.get("volume_min", 0.01),
                "volume_max": spec.get("volume_max", 100.0),
                "volume_step": spec.get("volume_step", 0.01),
                "filling": spec.get("filling"),
                "filling_modes": spec.get("filling_modes"),
                "exec_mode": spec.get("exec_mode"),
                "filling_names": specs_mod.filling_names(spec["filling_mask"])
                                 if "filling_mask" in spec else None,
                "currency_base": spec.get("currency_base"),
                "currency_profit": spec.get("currency_profit"),
                "currency_margin": spec.get("currency_margin"),
                "description": spec.get("description"),
                "category": spec.get("category"),
                "path": spec.get("path"),
                "swap_long": spec.get("swap_long"),
                "swap_short": spec.get("swap_short"),
                "bid": bid, "ask": ask, "price": ask or bid,
            }
            if full:
                out[name]["sessions_quote"] = spec.get("sessions_quote")
                out[name]["sessions_trade"] = spec.get("sessions_trade")
            # cache the stable cmd-18 essentials so the trade path can pick the
            # right filling mode first-try without another round-trip
            self._spec_cache[name] = {
                "digits": digits,
                "filling": out[name]["filling"],
                "filling_modes": out[name]["filling_modes"],
                "exec_mode": out[name]["exec_mode"],
                "volume_min": out[name]["volume_min"],
                "volume_max": out[name]["volume_max"],
                "volume_step": out[name]["volume_step"],
                "contract_size": out[name]["contract_size"],
                "currency_profit": out[name]["currency_profit"],
            }
        return out

    async def normalize_lots(self, symbol: str, lots: float) -> float:
        """Round a lot size to the symbol's volume step and keep it within its min / max
        (an off-step or out-of-range lot is refused with 10014 "Invalid volume")."""
        b = await self.symbol_brief(symbol)
        step = float(b.get("volume_step") or 0.01)
        vmin = float(b.get("volume_min") or step)
        vmax = float(b.get("volume_max") or 0)
        n = round(round(float(lots) / step) * step, 8) if step > 0 else float(lots)
        n = max(vmin, n)
        if vmax > 0:
            n = min(vmax, n)
        n = round(n, 8)
        if abs(n - float(lots)) > 1e-9:
            log.warning("lot %s on %s adjusted to %s (min %s max %s step %s)", lots, symbol, n, vmin, vmax or "-", step)
        return n

    async def symbol_brief(self, name: str) -> dict:
        """Cached cmd-18 essentials (digits, filling_modes, volume limits) for a
        symbol — fetched once per session, then free. Used by the trade path to
        send the correct filling mode first-try (no 10030 retry). Returns {} if
        the symbol is unknown or the spec fetch fails."""
        if name not in self._spec_cache:
            try:
                await self.get_specs([name], want_price=False, tick_timeout=0.0)
            except Exception:  # noqa: BLE001
                return {}
        return self._spec_cache.get(name, {})

    # --- account -----------------------------------------------------------
    async def get_account(self, *, fresh: bool = False) -> account_mod.Account:
        """Account snapshot: balance, credit, currency, leverage, name (cmd 3).

        Answered from memory after the first read, the way a streaming API
        answers: the server's own account pushes (cmd 14) replace it, every deal
        result and position push re-reads it in the background, and so does the
        heartbeat every ACCOUNT_REFRESH seconds for what pushes nothing (a
        deposit). An order's margin check used to pay this round trip every
        time. ``fresh`` asks the server now."""
        if fresh or self._account is None:
            resp = await self.send_command(p.CMD_ACCOUNT)
            self._account = account_mod.parse_account(resp.body)
            self._account_at = time.monotonic()
        return self._account

    async def live_prices(self, symbols: list[str], *, wait: float = 0.0) -> dict[str, tuple]:
        """Subscribe (once) to each symbol's ticks and return {name: (bid, ask)}
        from the live cmd-8 stream. MT5 pushes no position/account P/L updates —
        only ticks — so this is how we keep floating P/L live."""
        meta = await self.get_symbol_meta()
        idmap = {meta[s]["id"]: (s, meta[s]["digits"]) for s in set(symbols) if s in meta}
        new = [i for i in idmap if i not in self._subscribed]
        if new:
            await self._subscribe(new)
        if wait > 0 and not all(i in self._ticks for i in idmap):
            loop = asyncio.get_event_loop(); deadline = loop.time() + wait
            while not all(i in self._ticks for i in idmap) and loop.time() < deadline:
                await asyncio.sleep(0.03)
        out = {}
        for i, (name, dg) in idmap.items():
            t = self._ticks.get(i)
            if t:
                scale = 10 ** dg
                out[name] = (t[0] / scale, t[1] / scale)
        return out

    async def mid_price(self, symbol: str) -> float | None:
        """The live mid, or, for a symbol whose first tick has not come yet (it
        comes with the market's next move, which can be seconds), the last
        one-minute bar's close. Subscribed either way, so the next ask is live."""
        q = (await self.live_prices([symbol], wait=FIRST_TICK_WAIT)).get(symbol)
        if q and q[0] > 0 and q[1] > 0:
            return (q[0] + q[1]) / 2
        try:
            bars = await self.get_bars(symbol, "M1", count=1)
        except Exception:  # noqa: BLE001
            return None
        close = float(bars[-1]["close"]) if bars else 0.0
        return close if close > 0 else None

    def followed_names(self) -> list[str]:
        """The symbols this session streams ticks for, by name, so a session
        that replaces it can follow the same ones from its first moment."""
        meta = self._symbol_meta or {}
        return [n for n, m in meta.items() if m.get("id") in self._subscribed]

    def tick_age(self, symbol: str) -> float | None:
        """Seconds since the last live tick for ``symbol`` (None if never ticked)."""
        m = (self._symbol_meta or {}).get(symbol)
        t = self._tick_at.get(m["id"]) if m else None
        return None if t is None else time.monotonic() - t

    async def _subscribe(self, ids) -> None:
        """Subscribe to ticks for ``ids`` ON TOP OF everything already followed.

        Cmd 7 REPLACES the subscription; it does not add to it. Sending only the new
        ids, as this used to, silently unsubscribed every symbol before them, while
        ``_subscribed`` still listed them, so nothing ever re-sent. Prices froze with
        no error: after a scan priced fourteen instruments one at a time only the last
        one kept moving, and gold was quoted nineteen minutes old as the live price."""
        self._subscribed |= set(ids)
        if self._subscribed:
            await self._raw_send(CMD_SUBSCRIBE, specs_mod.build_id_request(sorted(self._subscribed)))
        self._subscribed_at = time.monotonic()

    def ids_age(self) -> dict[int, float | None]:
        """Seconds since the last tick for every symbol id we follow."""
        now = time.monotonic()
        return {i: (now - self._tick_at[i]) if i in self._tick_at else None for i in self._subscribed}

    async def fresh_tick_age(self, symbol: str, *, stale: float = 15.0, wait: float = 3.0) -> float | None:
        """``tick_age``, after one resubscribe if the tick looks stale, so "the feed is
        dead" is only said after the stream has been asked to restart."""
        await self.live_prices([symbol])
        age = self.tick_age(symbol)
        if age is not None and age <= stale:
            return age
        await self.resubscribe()
        loop = asyncio.get_event_loop()
        deadline = loop.time() + wait
        while loop.time() < deadline:
            age = self.tick_age(symbol)
            if age is not None and age <= 1.0:
                break
            await asyncio.sleep(0.05)
        return self.tick_age(symbol)

    async def resubscribe(self) -> None:
        """Re-send the tick subscription for every symbol we follow. Brokers can
        silently stop pushing ticks to a live session; this restarts the stream."""
        if self._subscribed:
            await self._subscribe([])

    async def get_snapshot(self) -> dict:
        """Live account summary = balance + open positions.

        equity = balance + credit + floating(profit) + swap + commission.
        Position profit is recomputed from the live tick price (calibrating each
        position's profit-per-price from its snapshot), since MT5 pushes no P/L.
        """
        acct = await self.get_account()
        positions = await self.mark_to_market(await self.get_positions())
        floating = sum(p.profit for p in positions)
        swap = sum(p.storage for p in positions)
        commission = sum(p.commission for p in positions)
        equity = acct.balance + acct.credit + floating + swap + commission
        d = acct.currency_digits or 2
        return {
            "balance": round(acct.balance, d),
            "credit": round(acct.credit, d),
            "equity": round(equity, d),
            "floating": round(floating, d),
            "swap": round(swap, d),
            "commission": round(commission, d),
            "margin_free": round(equity, d),  # no per-symbol margin yet
            "currency": acct.currency,
            "leverage": acct.leverage,
            "name": acct.name,
            "positions": len(positions),
            "positions_detail": [p.to_dict() for p in positions],
        }

    # --- positions ---------------------------------------------------------
    async def live_positions(self) -> list[pos_mod.Position]:
        """Open positions with their profit priced at the live tick.

        What a caller displaying or summing P/L wants. `get_positions` stays as
        it is for callers that only need the book — a close needs the symbol,
        side and volume, and should not pay for a quote to get them."""
        return await self.mark_to_market(await self.get_positions())

    async def mark_to_market(self, positions: list) -> list:
        """Re-price each position's profit at the LIVE tick.

        MT5 pushes ticks but never P/L, so the profit on a position record is
        whatever the server last stamped on it and goes stale the moment the
        price moves. Each position's profit-per-price is calibrated from its own
        snapshot — profit / (close - open) — and re-applied at the live close,
        which needs no contract size, no tick value and no currency conversion,
        because the broker's own figure already contains all three.

        This lives in one place because it used to live in `get_snapshot` alone.
        The account total was therefore marked to market while the per-position
        list was not, so a panel showing both displayed two green positions
        under a negative total — the rows being the server's last word and the
        total being the truth. Two code paths computing one quantity differently
        will always drift; there is now one.

        Mutates and returns the positions it was given.
        """
        if not positions:
            return positions
        try:
            prices = await self.live_prices([p.symbol for p in positions])
        except Exception:  # noqa: BLE001
            # No tick to price against: the server's own figure is the best
            # available answer, and a stale number beats an invented one.
            return positions
        for p in positions:
            ba = prices.get(p.symbol)
            if not ba:
                continue
            live_close = ba[0] if p.side == pos_mod.BUY else ba[1]
            try:
                k = await self._profit_per_unit(p)
            except Exception:  # noqa: BLE001
                k = None
            if not k:
                continue
            sign = 1 if p.side == pos_mod.BUY else -1
            p.profit = k * sign * p.lots * (live_close - p.price_open)
            p.price_close = live_close
        return positions

    async def _load_snapshot(self) -> None:
        """Ask the server for its cmd-4 snapshot: open positions and pending orders."""
        resp = await self.send_command(p.CMD_TRADING_OPENED)
        self.orders = pos_mod.parse_snapshot_orders(resp.body)      # same snapshot carries the open orders
        self._snap = pos_mod.parse_snapshot(resp.body)

    async def get_orders(self) -> list[pos_mod.Order]:
        """Open pending orders, asked of the server every time: only positions are
        read from the pushes, so the snapshot is the source for orders."""
        await self._load_snapshot()
        return list(self.orders)

    async def get_positions(self, *, fresh: bool = False) -> list[pos_mod.Position]:
        """Return the account's open positions, from memory.

        The cmd-4 snapshot is the account AS IT WAS AT LOGIN. Asked again an hour
        later it returns the same positions at the same prices, to the cent
        (measured 2026-11-06: five reads over 80 seconds, identical). Everything
        since login reaches us only as cmd-10 pushes, so the push book is the truth
        for what was opened, changed or closed in this session, and the snapshot
        only for what was already there.

        The earlier version believed the snapshot and let a push stand for only 15
        seconds. Every position opened in a session therefore vanished 15 seconds
        after it opened: Autopilot booked it as closed, stopped managing it and
        opened another, and the live panel never showed it.

        Copies are returned, so pricing them for display never alters the book.

        Since the snapshot is the login-time account and the pushes are the rest,
        the snapshot is read ONCE per session and kept: asking again returned the
        same bytes and cost a round trip on every order's path, every margin
        check and every pass of the live panel. ``fresh`` reads it again (and the
        pending orders with it); `get_orders` always does.
        """
        if fresh or self._snap is None:
            await self._load_snapshot()
        merged: dict[int, pos_mod.Position] = {
            pos.position_id: dataclasses.replace(pos)
            for pos in self._snap if pos.volume != 0
        }
        # Every push arrived after login, so it is newer than the snapshot whatever its
        # time_update says: a stop or target change does not move time_update at all, so
        # comparing the two kept the login-time levels for the life of the session.
        for pid, pos in self._book.items():
            if pos.volume == 0:
                merged.pop(pid, None)                  # closed since login
            elif pid not in merged:
                merged[pid] = dataclasses.replace(pos)  # opened since login
            else:
                # Changed since login. Levels and size from the push; price and profit
                # stay the snapshot's, which divide into a reliable profit-per-price,
                # scaled if part of it was closed.
                snap = merged[pid]
                if snap.volume and pos.volume != snap.volume:
                    snap.profit *= pos.volume / snap.volume
                snap.sl, snap.tp, snap.volume = pos.sl, pos.tp, pos.volume
        return list(merged.values())

    async def _profit_per_unit(self, pos: pos_mod.Position) -> float | None:
        """Account-currency profit for one lot moving one unit of price.

        Taken from the position's own figures when they are big enough to divide
        reliably, because the broker's number already holds contract size, tick
        value and currency conversion. A position known only from its opening push
        has profit 0 at its opening price, which divides into nothing; that is what
        held a fresh position at 0.00 for as long as the session lived. Those are
        priced from the symbol's contract size and profit currency instead, as
        MT5's own web terminal does."""
        lots = pos.lots
        move = pos.price_close - pos.price_open
        sign = 1 if pos.side == pos_mod.BUY else -1
        if lots > 0 and abs(move) > 1e-9 and abs(pos.profit) >= 5:
            k = pos.profit / (move * sign * lots)
            if k > 0:
                self._pnl_k[pos.symbol] = (k, time.monotonic())
                return k
        cached = self._pnl_k.get(pos.symbol)
        if cached and time.monotonic() - cached[1] < 900:
            return cached[0]
        k = await self._spec_profit_per_unit(pos.symbol)
        if k:
            self._pnl_k[pos.symbol] = (k, time.monotonic())
            return k
        return cached[0] if cached else None

    async def _spec_profit_per_unit(self, symbol: str) -> float | None:
        b = await self.symbol_brief(symbol)
        size = b.get("contract_size")
        ccy = str(b.get("currency_profit") or "").upper()
        if not size or not ccy:
            return None
        acct = self._account or await self.get_account()
        home = str(acct.currency or "").upper()
        if not home:
            return None
        rate = await self._fx(ccy, home)
        return size * rate if rate else None

    async def _fx(self, frm: str, to: str) -> float | None:
        """Units of ``to`` per one ``frm``, from the live mid of a pair this account
        quotes: direct, inverted, or through USD."""
        if frm == to:
            return 1.0

        async def direct(a, b):
            for name, invert in ((a + b, False), (b + a, True)):
                sym = await self.resolve_symbol(name)
                if not sym:
                    continue
                mid = await self.mid_price(sym)
                if mid:
                    return 1 / mid if invert else mid
            return None

        r = await direct(frm, to)
        if r is None and "USD" not in (frm, to):
            a, b = await direct(frm, "USD"), await direct("USD", to)
            r = a * b if a and b else None
        return r

    async def get_deals(self, from_s: int, to_s: int) -> list:
        """Closed-trade history (deals) between two unix-second times (cmd 5)."""
        from . import deals as deals_mod
        resp = await self.send_command(5, deals_mod.build_request(from_s, to_s))
        return deals_mod.parse_deals(resp.body)

    async def position_result(self, position_id: int, from_s: int, to_s: int) -> dict | None:
        """Final result of a closed position from the broker's history:
        {close_price, profit (net, account ccy), closed_by ('sl'|'tp'|'other'), close_ms, lots}; None if not closed yet."""
        ds = [d for d in await self.get_deals(from_s, to_s) if d.position_id == position_id]
        outs = [d for d in ds if d.is_out]
        if not outs:
            return None
        last = max(outs, key=lambda d: d.time_ms)
        vol = sum(d.volume for d in outs)
        return {"close_price": sum(d.price * d.volume for d in outs) / vol if vol else last.price,
                "profit": sum(d.net for d in ds), "closed_by": last.closed_by, "close_ms": last.time_ms,
                "lots": vol / 1e8, "deals": [d.deal for d in ds]}

    async def _close(self, pos: pos_mod.Position) -> trade.TradeResult:
        return await self._exec_send(
            pos.symbol, pos.digits, pos.side != trade.TradeType.BUY,   # closing a BUY sells at bid
            lambda f, action, px, dev: trade.close_order(
                action_id=0, symbol=pos.symbol, position_ticket=pos.position_id,
                position_side=pos.side, volume=pos.volume, digits=pos.digits,
                price=px, filling=f, deviation=dev, action=action),
            market_price=pos.price_close)

    async def close_ticket(self, ticket: int, *,
                           positions: list[pos_mod.Position] | None = None
                           ) -> trade.TradeResult:
        positions = positions if positions is not None else await self.get_positions()
        target = next((p for p in positions if p.position_id == ticket), None)
        if target is None:
            raise ValueError(f"position {ticket} not found")
        return await self._close(target)

    async def close_symbol(self, symbol: str) -> list[trade.TradeResult]:
        targets = [p for p in await self.get_positions() if p.symbol == symbol]
        return [await self._close(p) for p in targets]

    async def close_all(self) -> list[trade.TradeResult]:
        return [await self._close(p) for p in await self.get_positions()]

    # --- modify / break-even ----------------------------------------------
    async def modify_sltp(self, ticket: int, *, sl: float | None = None,
                          tp: float | None = None,
                          positions: list[pos_mod.Position] | None = None
                          ) -> trade.TradeResult:
        positions = positions if positions is not None else await self.get_positions()
        target = next((p for p in positions if p.position_id == ticket), None)
        if target is None:
            raise ValueError(f"position {ticket} not found")
        req = trade.modify_sltp(
            action_id=0, symbol=target.symbol, position_ticket=target.position_id,
            volume=target.volume, digits=target.digits,
            sl=target.sl if sl is None else sl,
            tp=target.tp if tp is None else tp)
        return await self.send_trade(req)

    async def break_even(self, ticket: int, *, offset: float = 0.0
                         ) -> trade.TradeResult:
        positions = await self.get_positions()
        target = next((p for p in positions if p.position_id == ticket), None)
        if target is None:
            raise ValueError(f"position {ticket} not found")
        sl = target.price_open + (offset if target.side == pos_mod.BUY else -offset)
        req = trade.modify_sltp(
            action_id=0, symbol=target.symbol, position_ticket=target.position_id,
            volume=target.volume, digits=target.digits, sl=sl, tp=target.tp)
        return await self.send_trade(req)

    # --- bulk (all positions on this account) -----------------------------
    async def _modify_each(self, sl_for) -> list[trade.TradeResult]:
        """Apply an SL/TP modify to every open position; keep going on rejects."""
        out = []
        for p in await self.get_positions():
            req = trade.modify_sltp(
                action_id=0, symbol=p.symbol, position_ticket=p.position_id,
                volume=p.volume, digits=p.digits, sl=sl_for(p), tp=p.tp)
            try:
                out.append(await self.send_trade(req))
            except TradeRejected as exc:
                out.append(exc.result)
        return out

    async def break_even_all(self, *, offset: float = 0.0) -> list[trade.TradeResult]:
        """Move SL to entry (± offset) on every open position."""
        def sl_for(p):
            return p.price_open + (offset if p.side == pos_mod.BUY else -offset)
        return await self._modify_each(sl_for)

    async def delete_sl_all(self) -> list[trade.TradeResult]:
        """Remove the stop-loss (SL = 0) on every open position."""
        return await self._modify_each(lambda p: 0.0)
