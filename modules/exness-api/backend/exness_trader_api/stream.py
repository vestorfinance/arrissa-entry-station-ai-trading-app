"""
Live streams over Exness's signed WebSockets: ticks, and the account's server events.

Two endpoints per account, and they are not interchangeable:

* `/ws/ticks`  live bid/ask for the instruments subscribed. On subscribe the server
  sends the last tick of each, so a price is available at once, not at the next
  move. Throttled to about one update per 500 ms per instrument.
* `/ws/events` the account: `transactions` (a `trading_state_snapshot`, then a
  `transaction_event` per finalised change), `account_state` (balance, equity and
  used margin every ~2 s), `instruments` (condition changes) and `hmr` (high
  margin requirement periods: a snapshot, then updates).

The handshake is signed like a GET of the connection path. There is NO replay:
after a reconnect the client resubscribes and rebuilds from the fresh snapshot,
which is exactly what happens here, every time, without the caller noticing.

**Reconnect pacing** is the rule that keeps a broker from blocking us: one
connection attempt at a time per stream, 5 s after the first failure, doubling
to 120 s, but never more than 10 s apart while the account has a position or an
order open (at stake). A stream that was up and dropped tries again after the
first step, not after the last backoff. These are the numbers from the live
MT5 system this project already runs; `Pacing` takes others.

Everything runs on ONE background event loop thread (`Loop`), however many
accounts and streams there are, and every public method is safe to call from any
thread.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import threading
import time
from urllib.parse import urlsplit

try:                                   # websockets >= 13
    from websockets.asyncio.client import connect as _ws_connect
except ImportError:                    # pragma: no cover - older websockets
    from websockets.client import connect as _ws_connect

from . import errors as E

SUBPROTOCOL = "exness-ws-protocol"


class Pacing:
    """Seconds to wait before attempt `n` (1-based) after failures."""

    def __init__(self, first: float = 5.0, maximum: float = 120.0, at_stake: float = 10.0):
        self.first, self.maximum, self.at_stake = float(first), float(maximum), float(at_stake)

    def delay(self, n: int, stake: bool = False) -> float:
        d = min(self.first * (2 ** max(0, n - 1)), self.maximum)
        return min(d, self.at_stake) if stake else d


class Loop:
    """One asyncio loop on one daemon thread, shared by every stream in the process."""

    _inst = None
    _guard = threading.Lock()

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._main, name="exness-streams", daemon=True)
        self.thread.start()

    def _main(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    @classmethod
    def get(cls) -> "Loop":
        with cls._guard:
            if cls._inst is None or not cls._inst.thread.is_alive():
                cls._inst = cls()
            return cls._inst

    def run(self, coro):
        """Schedule `coro` on the loop; returns a concurrent.futures.Future."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


def _handshake_status(exc):
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None) or getattr(exc, "status_code", None)
    try:
        return int(code) if code is not None else None
    except (TypeError, ValueError):
        return None


def _describe(exc) -> str:
    status = _handshake_status(exc)
    if status in (401, 403):
        return ("Exness refused the stream's sign-in (HTTP %d): the key, its permissions "
                "or this machine's clock." % status)
    if status == 429:
        return "Exness is limiting new stream connections on this account (HTTP 429)."
    if status:
        return f"The stream handshake failed (HTTP {status})."
    if isinstance(exc, E.ExnessApiError):
        return str(exc)
    s = f"{type(exc).__name__}: {exc}"
    return s[:240]


class _Stream:
    KIND = ""

    def __init__(self, client, *, pacing: Pacing | None = None, at_stake=None, log=None):
        self.client = client
        self.pacing = pacing or Pacing()
        self._at_stake = at_stake or (lambda: False)
        self._log = log or (lambda msg: None)
        self._loop = Loop.get()
        self._future = None
        self._ws = None
        self._stop = False
        self._kick = False
        self._ids = itertools.count(1)
        self.connected = False
        self.connected_at = 0.0
        self.last_message_at = 0.0
        self.last_error = None
        self.failures = 0
        self.next_try_at = 0.0
        self.auth_failed = False
        self.errors = {}                       # request id -> the server's error message
        self.used_at = time.time()             # touched by callers; the hub reaps idle streams

    # ── lifecycle ──────────────────────────────────────────────────────────────
    @property
    def path(self) -> str:
        return f"/v1/server-events/accounts/{self.client.account_id}/ws/{self.KIND}"

    @property
    def running(self) -> bool:
        return self._future is not None and not self._future.done()

    def start(self):
        self.used_at = time.time()
        if not self.running:
            self._stop = False
            self._future = self._loop.run(self._run())
        return self

    def stop(self):
        self._stop = True
        ws = self._ws
        if ws is not None:
            self._loop.run(ws.close())

    def reconnect_now(self):
        """Skip the remaining backoff (a user pressed retry): one attempt, not a storm."""
        self._kick = True

    def touch(self):
        self.used_at = time.time()

    def status(self) -> dict:
        return {"kind": self.KIND, "connected": self.connected, "running": self.running,
                "connected_at": self.connected_at or None,
                "last_message_at": self.last_message_at or None,
                "failures": self.failures, "next_try_at": self.next_try_at or None,
                "last_error": self.last_error, "auth_failed": self.auth_failed}

    # ── the loop ───────────────────────────────────────────────────────────────
    async def _connect(self):
        host = self.client.access_point or await asyncio.to_thread(self.client.discover)
        uri = f"wss://{urlsplit(host).netloc}{self.path}"
        headers = self.client.signer.headers("GET", self.path)
        return await _ws_connect(uri, additional_headers=headers, subprotocols=[SUBPROTOCOL],
                                 user_agent_header=getattr(self.client, "_ua", None),
                                 open_timeout=12, ping_interval=20, ping_timeout=20,
                                 close_timeout=3, max_size=16 * 2 ** 20, compression=None)

    async def _sleep(self, seconds: float):
        self.next_try_at = time.time() + seconds
        end = time.monotonic() + seconds
        while not self._stop and not self._kick and time.monotonic() < end:
            await asyncio.sleep(0.25)
        self._kick = False
        self.next_try_at = 0.0

    async def _run(self):
        n = 0
        while not self._stop:
            try:
                ws = await self._connect()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                n += 1
                self.failures = n
                self.last_error = _describe(e)
                status = _handshake_status(e)
                self.auth_failed = status in (401, 403)
                wait = self.pacing.delay(n, self._at_stake())
                if self.auth_failed:
                    wait = self.pacing.maximum           # a wrong key does not fix itself
                elif status == 429:
                    wait = max(wait, 30.0)
                self._log(f"{self.KIND} stream: {self.last_error} next try in {int(wait)}s")
                await self._sleep(wait)
                continue
            n = 0
            self._ws = ws
            self.connected, self.connected_at = True, time.time()
            self.failures, self.last_error, self.auth_failed = 0, None, False
            try:
                await self._on_open()
                async for raw in ws:
                    self.last_message_at = time.time()
                    try:
                        msg = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    try:
                        self._dispatch(msg)
                    except Exception as e:           # a bad message must not drop the socket
                        self._log(f"{self.KIND} stream: could not apply a message: {e}")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.last_error = _describe(e)
            finally:
                self.connected = False
                self._ws = None
                self._on_close()
            if self._stop:
                break
            # It was up and dropped: soon, but never instantly, and never a storm.
            await self._sleep(self.pacing.delay(1, self._at_stake()))

    # ── sending ────────────────────────────────────────────────────────────────
    async def _send(self, msg: dict):
        ws = self._ws
        if ws is not None:
            await ws.send(json.dumps(msg, separators=(",", ":")))

    def _send_threadsafe(self, msg: dict):
        if self.connected:
            self._loop.run(self._send(msg))

    def _rid(self, label: str) -> str:
        return f"{label}-{next(self._ids)}"

    async def _subscribe_chunks(self, event: str, names, chunk: int = 20, gap: float = 0.3):
        names = list(names)
        for i in range(0, len(names), chunk):
            if self._ws is None:
                return
            await self._send({"id": self._rid(event),
                              "subscribe": {"event": event, "instruments": names[i:i + chunk]}})
            if i + chunk < len(names):
                await asyncio.sleep(gap)

    def _note_error(self, msg: dict) -> bool:
        if "error_message" in msg and "code" in msg:
            self.errors[str(msg.get("id"))] = msg
            self.last_error = E.explain(msg.get("code"), msg.get("error_message"))
            return True
        return False

    # subclass hooks
    async def _on_open(self):
        pass

    def _dispatch(self, msg):
        pass

    def _on_close(self):
        pass


class TicksStream(_Stream):
    """Live bid/ask. `get()` blocks briefly for a first tick; `listen()` pushes."""

    KIND = "ticks"

    def __init__(self, client, **kw):
        super().__init__(client, **kw)
        self.ticks = {}                        # instrument -> {bid, ask, time, at}
        self.want = set()
        self._cv = threading.Condition()
        self._listeners = []

    def add(self, instruments):
        new = [i for i in instruments if i and i not in self.want]
        if not new:
            return
        self.want.update(new)
        if self.connected:
            self._loop.run(self._subscribe_chunks("ticks", new))

    def listen(self, fn):
        self._listeners.append(fn)
        return fn

    def unlisten(self, fn):
        try:
            self._listeners.remove(fn)
        except ValueError:
            pass

    def get(self, instrument: str, wait: float = 0.0):
        """The latest tick, waiting up to `wait` seconds for the first one."""
        self.touch()
        self.add([instrument])
        deadline = time.monotonic() + max(0.0, wait)
        with self._cv:
            while instrument not in self.ticks and time.monotonic() < deadline:
                self._cv.wait(timeout=max(0.01, deadline - time.monotonic()))
            return self.ticks.get(instrument)

    async def _on_open(self):
        if self.want:
            await self._subscribe_chunks("ticks", sorted(self.want))

    def _dispatch(self, msg):
        if self._note_error(msg):
            return
        items = msg if isinstance(msg, list) else (
            msg.get("payload") if isinstance(msg.get("payload"), (list, dict)) else msg)
        for t in (items if isinstance(items, list) else [items]):
            if not isinstance(t, dict) or "instrument" not in t:
                continue
            if t.get("bid") is None and t.get("ask") is None:
                continue
            tick = {"instrument": t["instrument"], "bid": t.get("bid"), "ask": t.get("ask"),
                    "time": t.get("timestamp"), "at": time.time()}
            with self._cv:
                self.ticks[t["instrument"]] = tick
                self._cv.notify_all()
            for fn in list(self._listeners):
                try:
                    fn(tick)
                except Exception:
                    pass


class EventsStream(_Stream):
    """The account, kept current: open positions and orders, money, HMR periods.

    `authoritative` is True once a snapshot has arrived on the current connection;
    until then (and after a drop) callers should read REST instead."""

    KIND = "events"

    def __init__(self, client, *, account_state: bool = True, hmr_instruments=None,
                 resync_s: float = 60.0, **kw):
        super().__init__(client, **kw)
        self.want_account_state = account_state
        self.hmr_wanted = list(hmr_instruments or [])
        self.resync_s = resync_s
        self.orders = {}
        self.positions = {}
        self.account_state = None
        self.account_state_at = 0.0
        self.snapshot_at = 0.0
        self.last_event_at = 0.0
        self.hmr = {}                         # period_id -> period
        self.hmr_at = 0.0
        self._results = {}                    # cid / operation_id -> (event, at)
        self._cv = threading.Condition()
        self._listeners = []
        self._resync_task = None

    # ── state ──────────────────────────────────────────────────────────────────
    @property
    def authoritative(self) -> bool:
        return self.connected and self.snapshot_at >= self.connected_at > 0

    def at_stake(self) -> bool:
        return bool(self.positions or self.orders)

    def state(self) -> dict:
        self.touch()
        with self._cv:
            return {"orders": list(self.orders.values()),
                    "positions": list(self.positions.values()),
                    "account_state": dict(self.account_state or {}),
                    "account_state_at": self.account_state_at,
                    "authoritative": self.authoritative}

    def listen(self, fn):
        self._listeners.append(fn)
        return fn

    def want_hmr(self, instruments):
        new = [i for i in instruments if i and i not in self.hmr_wanted]
        if not new:
            return
        self.hmr_wanted.extend(new)
        if self.connected:
            self._loop.run(self._subscribe_chunks("hmr", new))

    def result_for(self, client_request_id=None, operation_id=None, wait: float = 0.0):
        """The finalising transaction_event for a write, once it has arrived."""
        deadline = time.monotonic() + max(0.0, wait)
        keys = [str(k) for k in (client_request_id, operation_id) if k]
        with self._cv:
            while True:
                for k in keys:
                    hit = self._results.get(k)
                    if hit:
                        return hit[0]
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cv.wait(timeout=left)

    # ── wire ───────────────────────────────────────────────────────────────────
    async def _on_open(self):
        await self._send({"id": self._rid("transactions"), "subscribe": {"event": "transactions"}})
        if self.want_account_state:
            await self._send({"id": self._rid("account_state"),
                              "subscribe": {"event": "account_state"}})
        if self.hmr_wanted:
            await self._subscribe_chunks("hmr", self.hmr_wanted)
        if self._resync_task is None or self._resync_task.done():
            self._resync_task = asyncio.ensure_future(self._resync_loop())

    def _on_close(self):
        self.snapshot_at = 0.0

    async def _resync_loop(self):
        """Rebuild from a REST snapshot now and then: events carry changes only,
        and one missed change would otherwise live until the next reconnect."""
        while self.connected and not self._stop:
            await asyncio.sleep(self.resync_s)
            if not self.connected or time.time() - self.last_event_at < 3:
                continue
            try:
                snap = await asyncio.to_thread(self.client.snapshot)
            except Exception:
                continue
            if time.time() - self.last_event_at >= 3:
                self._apply_snapshot(snap, mark=False)

    def _apply_snapshot(self, snap: dict, mark: bool = True):
        with self._cv:
            self.orders = {str(o.get("order_id")): o for o in (snap.get("orders") or [])}
            self.positions = {str(p.get("position_id")): p for p in (snap.get("positions") or [])}
            if snap.get("account_state"):
                self.account_state = snap["account_state"]
                self.account_state_at = time.time()
            if mark:
                self.snapshot_at = time.time()
            self._cv.notify_all()

    def _apply_transaction(self, msg: dict):
        payload = msg.get("payload") or {}
        with self._cv:
            if msg.get("status") in (None, "success"):
                for p in payload.get("positions") or []:
                    pid = str(p.get("position_id"))
                    if p.get("state") == "closed":
                        self.positions.pop(pid, None)
                    else:
                        self.positions[pid] = {**self.positions.get(pid, {}), **p}
                for o in payload.get("orders") or []:
                    oid = str(o.get("order_id"))
                    if o.get("state") in ("placed", "pending_new"):
                        self.orders[oid] = {**self.orders.get(oid, {}), **o}
                    else:
                        self.orders.pop(oid, None)
                if payload.get("account_state"):
                    self.account_state = {**(self.account_state or {}), **payload["account_state"]}
                    self.account_state_at = time.time()
            now = time.time()
            for k in (msg.get("client_request_id"), msg.get("operation_id")):
                if k:
                    self._results[str(k)] = (msg, now)
            if len(self._results) > 500:          # keep the last few minutes only
                cutoff = now - 600
                self._results = {k: v for k, v in self._results.items() if v[1] > cutoff}
            self.last_event_at = now
            self._cv.notify_all()

    def _dispatch(self, msg):
        if not isinstance(msg, dict) or self._note_error(msg):
            return
        et = msg.get("event_type")
        if et == "trading_state_snapshot":
            self._apply_snapshot(msg.get("payload") or {})
        elif et == "transaction_event":
            self._apply_transaction(msg)
        elif et == "account_state_event":
            st = (msg.get("payload") or {}).get("account_state")
            if st:
                with self._cv:
                    self.account_state = st
                    self.account_state_at = time.time()
        elif et == "hmr_snapshot":
            with self._cv:
                self.hmr = {str(p.get("period_id")): p for p in (msg.get("periods") or [])}
                self.hmr_at = time.time()
        elif et == "hmr_update":
            with self._cv:
                for p in msg.get("upserted_periods") or []:
                    self.hmr[str(p.get("period_id"))] = p
                for pid in msg.get("removed_period_ids") or []:
                    self.hmr.pop(str(pid), None)
                self.hmr_at = time.time()
        else:
            return
        for fn in list(self._listeners):
            try:
                fn(msg)
            except Exception:
                pass
