"""
SessionHub: one asyncio loop, many live MT5 sessions, called from sync code.

This file exists because of a mismatch neither side can give up.

`mt5web` is asyncio and keeps a **persistent WebSocket per logged-in account**.
That is not an implementation detail: the cmd-0 handshake plus cmd-28 login costs
a round trip, and **ticks only arrive while the socket is open** (cmd 8 is a
server push). Close the socket between calls and there are no live prices at all.

`TraderBase`, which every broker adapter in this app implements, is synchronous
`price()`, `positions()`, `instruments()` are plain calls, and the risk engine
invokes `raw_candles(sym, tf, n, side)` positionally. Exness and TradeLocker are
sync HTTP, so this problem has never existed here before.

So: one private event loop on one daemon thread owns every session for the life
of the process, and the sync primitives hand it coroutines and wait.

    hub.run(user_id, account, lambda c: c.get_positions())

What the hub guarantees to its callers:

  · **Lazy.** A session is opened and logged in on first use, not on connect.
  · **Self-healing.** A reaped, evicted or dropped session is re-opened
    transparently on the next call. Callers never see a reconnect.
  · **Bounded.** `MT_MAX_SESSIONS` live sockets, least-recently-used evicted,
    and idle ones reaped. A socket is ~2 MB, which is the whole reason this
    module replaces a headed browser at ~500 MB per login.
  · **Never wedged.** Every call has a timeout, so a gateway that accepts a
    connection and then goes quiet cannot pin a uvicorn worker thread.
"""
from __future__ import annotations

import asyncio
import os
import threading
import time

import brokers as core_brokers  # core: SessionExpired / AccountRefused

from mt5web import MT5Error, MT5WebClient
from mt5web.transport import TransportClosed

MAX_SESSIONS = int(os.getenv("MT_MAX_SESSIONS", "25"))
IDLE_TTL = float(os.getenv("MT_IDLE_TTL", "600"))        # close a session idle this long
CALL_TIMEOUT = float(os.getenv("MT_CALL_TIMEOUT", "20"))
LOGIN_TIMEOUT = float(os.getenv("MT_LOGIN_TIMEOUT", "35"))
TICK_STALE = float(os.getenv("MT_TICK_STALE", "30"))     # resubscribe after this much silence
RESUB_EVERY = float(os.getenv("MT_RESUB_EVERY", "120"))  # but not more often than this

# Retcodes that mean "your password cannot do this", not "the trade was bad".
_RETCODE_NO_PERMISSION = {10027}      # AutoTrading disabled / read-only login

# Login answers that say nothing about the password: MT5's general error (2),
# network (7), timeout (9), no connection (10), no service (11), too frequent
# (12), shutting down (15), and the server-side auth faults: internal (1007),
# busy (1018), connection limit (1022). Retried with backoff, never reported as
# "check your password".
_LOGIN_TEMPORARY = {2, 7, 9, 10, 11, 12, 15, 1007, 1018, 1022}


class LoginFailed(core_brokers.AccountRefused):
    """The gateway answered and refused this account, wrong password, wrong
    server, or an account that no longer exists. A different account on the same
    broker may be fine, which is exactly what AccountRefused means to core."""


class _Session:
    """One logged-in MT5 account: a live client plus when it was last wanted."""

    __slots__ = ("client", "broker", "account", "server", "last_used", "lock",
                 "login_at", "read_only")

    def __init__(self, client, broker, account, server, read_only):
        self.client = client
        self.broker = broker
        self.account = account
        self.server = server
        self.read_only = read_only
        self.last_used = time.monotonic()
        self.login_at = time.monotonic()
        self.lock = asyncio.Lock()


RETRY_FIRST_S = 30
RETRY_MAX_S = 600


def _secs(s) -> str:
    return f"{int(s)} seconds" if s < 90 else f"{round(s / 60)} minutes"


class SessionHub:
    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._sessions: dict[tuple, _Session] = {}
        self._start_lock = threading.Lock()
        self._loader = None          # set by mt_connect: key -> credentials
        self._reaper: asyncio.Task | None = None
        # key -> (retry_at, failures, exception). A failed login is not retried until retry_at:
        # every caller (a goal's look, price watches every 5s, open screens) used to reconnect at
        # once, which is how a broker that rate-limits by address keeps blocking us.
        self._fail: dict[tuple, tuple] = {}
        # Keys that have logged in with their current credentials since this
        # process started: lets a temporary refusal say "it is not the password"
        # only when that is known. Forgotten on disconnect or a password change.
        self._logged_in: set[tuple] = set()

    # ── the loop ───────────────────────────────────────────────────────────────
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        """Start the loop thread on first use.

        Started lazily rather than at import: a module is imported on every
        instance, including ones where nobody has connected an MT5 account, and
        a thread that only ever sleeps is still a thread.
        """
        if self._loop is not None and self._loop.is_running():
            return self._loop
        with self._start_lock:
            if self._loop is not None and self._loop.is_running():
                return self._loop
            loop = asyncio.new_event_loop()
            ready = threading.Event()

            def _run():
                asyncio.set_event_loop(loop)
                loop.call_soon(ready.set)
                loop.run_forever()

            t = threading.Thread(target=_run, name="mt5-hub", daemon=True)
            t.start()
            ready.wait(10)
            self._loop, self._thread = loop, t
            self._reaper = asyncio.run_coroutine_threadsafe(
                self._reap_loop(), loop)    # lives as long as the loop
            return loop

    def set_loader(self, fn) -> None:
        """Install the credential loader: `fn(user_id, account) -> dict`.

        The hub deliberately does not read the database itself. It is the piece
        that must stay testable without one, and the piece that must never be
        tempted into holding a password longer than a login takes.
        """
        self._loader = fn

    # ── public, synchronous API ────────────────────────────────────────────────
    def run(self, user_id, account, fn, *, timeout: float | None = None,
            retry: bool = True):
        """Call `fn(client)` on this account's live session and return its result.

        `fn` may be a plain function returning a coroutine (the usual
        `lambda c: c.get_positions()`), which is why it is called inside the
        loop rather than awaited here.
        """
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(
            self._call(user_id, account, fn, retry), loop)
        try:
            return fut.result(timeout or (CALL_TIMEOUT + LOGIN_TIMEOUT))
        except TimeoutError:
            fut.cancel()
            raise core_brokers.SessionExpired(
                f"The {account} gateway did not answer in time. Try again.")

    def run_raw(self, coro_fn, *, timeout: float = LOGIN_TIMEOUT):
        """Run one self-contained coroutine on the hub's loop, with no session.

        For the two jobs that happen outside a logged-in account: a broker
        handshake probe, and the first login of an account whose password is not
        stored yet. They share this loop rather than starting their own with
        `asyncio.run`, so one thread owns every socket this module opens.
        """
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(coro_fn(), loop)
        try:
            return fut.result(timeout)
        except TimeoutError:
            fut.cancel()
            raise core_brokers.SessionExpired("The broker gateway did not answer in time.")

    def close_account(self, user_id, account) -> None:
        """Drop one session now, used on disconnect, and after a password change
        so the next call cannot keep trading on the old credentials."""
        key = self._key(user_id, account)
        self._logged_in.discard(key)
        loop = self._loop
        if loop is None or not loop.is_running():
            self._fail.pop(key, None)
            return
        loop.call_soon_threadsafe(self._fail.pop, key, None)   # new details get a try at once
        asyncio.run_coroutine_threadsafe(self._drop(key), loop)

    def sessions_view(self) -> list[dict]:
        """What is live right now, the operator's answer to "is it connected?"."""
        now = time.monotonic()
        out = []
        for (uid, acct), s in list(self._sessions.items()):
            c = s.client
            out.append({
                "user_id": str(uid), "account": acct,
                "broker": s.broker.code, "server": s.server,
                "read_only": s.read_only,
                "idle_s": round(now - s.last_used, 1),
                "age_s": round(now - s.login_at, 1),
                "subscribed": len(getattr(c, "_subscribed", ()) or ()),
                "connected": getattr(c, "_transport", None) is not None,
            })
        return sorted(out, key=lambda r: r["idle_s"])

    # ── internals, all on the loop ─────────────────────────────────────────────
    @staticmethod
    def _key(user_id, account) -> tuple:
        return (str(user_id), str(account))

    async def _call(self, user_id, account, fn, retry: bool):
        key = self._key(user_id, account)
        s = await self._session(key, user_id, account)
        # One in-flight call per session. The protocol pipelines trades, but the
        # snapshot/spec caches on the client are not written for two readers.
        async with s.lock:
            s.last_used = time.monotonic()
            try:
                return await asyncio.wait_for(fn(s.client), timeout=CALL_TIMEOUT)
            except (TransportClosed, asyncio.TimeoutError, ConnectionError) as e:
                if not retry:
                    raise core_brokers.SessionExpired(str(e) or "connection lost") from e
        # The socket died. Drop it and try exactly once on a fresh one, a
        # gateway dropping an idle session is routine, and making the user see
        # it would be this module's most common and least useful error.
        await self._drop(key)
        s = await self._session(key, user_id, account)
        async with s.lock:
            s.last_used = time.monotonic()
            try:
                return await asyncio.wait_for(fn(s.client), timeout=CALL_TIMEOUT)
            except (TransportClosed, asyncio.TimeoutError, ConnectionError) as e:
                raise core_brokers.SessionExpired(
                    "Lost the connection to your broker's gateway. Try again."
                ) from e

    async def _session(self, key, user_id, account) -> _Session:
        s = self._sessions.get(key)
        if s is not None and getattr(s.client, "_transport", None) is not None:
            return s
        if s is not None:
            await self._drop(key)
        return await self._open(key, user_id, account)

    async def _open(self, key, user_id, account) -> _Session:
        if self._loader is None:
            raise RuntimeError("SessionHub has no credential loader installed")
        held = self._fail.get(key)
        if held and time.monotonic() < held[0]:
            raise held[2]                        # the same reason, without knocking again
        try:
            s = await self._open_now(key, user_id, account)
        except (core_brokers.AccountRefused, core_brokers.SessionExpired) as e:
            n = (held[1] if held else 0) + 1
            wait = min(RETRY_MAX_S, RETRY_FIRST_S * 2 ** (n - 1))
            if isinstance(e, core_brokers.SessionExpired):
                e = core_brokers.SessionExpired(f"{e} Trying again by itself in {_secs(wait)}.")
            self._fail[key] = (time.monotonic() + wait, n, e)
            raise e
        self._fail.pop(key, None)
        return s

    async def _open_now(self, key, user_id, account) -> _Session:
        creds = await asyncio.get_event_loop().run_in_executor(
            None, self._loader, user_id, account)      # a DB read, off the loop
        if not creds:
            raise core_brokers.NoAccount(
                f"Account {account} is not connected on the MetaTrader Gateway.")

        broker = creds["broker"].resolve_server(creds.get("server"))
        client = MT5WebClient(broker)
        try:
            await asyncio.wait_for(client.connect(), timeout=LOGIN_TIMEOUT)
            await asyncio.wait_for(
                client.login(int(creds["account"]), creds["password"]),
                timeout=LOGIN_TIMEOUT)
        except MT5Error as e:
            await _quiet_close(client)
            if e.code in _LOGIN_TEMPORARY:
                # MT5's own "general error / busy / too frequent / no service"
                # family. Exness answered code 2 to a login on 6 Dec 2026 and the
                # same password logged in a minute later, while the message told
                # the owner to check their password. Not this account's fault:
                # said so, and _open retries it by itself with backoff.
                ok_before = key in self._logged_in
                raise core_brokers.SessionExpired(
                    f"{broker.name}'s server did not log account {account} in just now: it answered "
                    f"with a general error (code {e.code}). That is on their side, most often maintenance "
                    f"or a busy server, and it passes by itself."
                    + (" The same password logged in earlier, so it is not the password." if ok_before else "")
                ) from e
            raise LoginFailed(
                f"{broker.name} refused the login for account {account} (code {e.code}). Check the "
                f"password and that the account is on {creds.get('server') or broker.default_server or 'this server'}."
            ) from e
        except (asyncio.TimeoutError, TransportClosed, OSError) as e:
            await _quiet_close(client)
            raise core_brokers.SessionExpired(
                f"Could not reach {broker.name}'s gateway ({broker.ws_host})."
            ) from e
        except Exception as e:                     # curl_cffi's TLS and connection errors
            await _quiet_close(client)
            if type(e).__name__ not in ("CurlError", "SSLError", "ConnectionError", "RequestException") \
                    and "curl" not in str(e).lower():
                raise
            raise core_brokers.SessionExpired(
                f"{broker.name}'s {creds.get('server') or 'trading'} server ({broker.ws_host}) is not accepting "
                f"connections from this server right now. Nothing is wrong with your password."
            ) from e

        await self._evict_if_full()
        s = _Session(client, broker, str(account), creds.get("server"),
                     bool(creds.get("read_only")))
        self._sessions[key] = s
        self._logged_in.add(key)
        return s

    async def _evict_if_full(self) -> None:
        """Make room, oldest-idle first. A user whose session is evicted pays one
        reconnect on their next call; the alternative is an unbounded number of
        sockets on a box shared with two dozen other services."""
        while len(self._sessions) >= MAX_SESSIONS:
            victim = min(self._sessions, key=lambda k: self._sessions[k].last_used)
            await self._drop(victim)

    async def _drop(self, key) -> None:
        s = self._sessions.pop(key, None)
        if s is not None:
            await _quiet_close(s.client)

    async def _reap_loop(self) -> None:
        """Close idle sessions. Also the place silent tick death is caught."""
        while True:
            try:
                await asyncio.sleep(30)
                now = time.monotonic()
                for key, s in list(self._sessions.items()):
                    if now - s.last_used > IDLE_TTL:
                        await self._drop(key)
                        continue
                    # Brokers sometimes stop pushing ticks to a live session.
                    # Nothing errors; prices simply stop moving, which looks like
                    # a quiet market. `resubscribe` restarts the stream.
                    await _maybe_resubscribe(s)
            except asyncio.CancelledError:
                return
            except Exception:
                pass          # a reaper that can die is a leak with extra steps


async def _maybe_resubscribe(s: _Session) -> None:
    """Restart the stream when ANY followed symbol has gone quiet. It used to wait for
    every one of them to, so one symbol still ticking hid all the frozen ones. A symbol
    whose market is shut stays quiet whatever is sent, so this is at most once every
    RESUB_EVERY seconds: one small message, not a loop."""
    c = s.client
    if not getattr(c, "_subscribed", None) or getattr(c, "_transport", None) is None:
        return
    if time.monotonic() - float(getattr(c, "_subscribed_at", 0) or 0) < RESUB_EVERY:
        return
    ages = list(c.ids_age().values()) if hasattr(c, "ids_age") else []
    if any(a is None or a > TICK_STALE for a in ages) and not s.lock.locked():
        try:
            await asyncio.wait_for(c.resubscribe(), timeout=10)
        except Exception:
            pass


async def _quiet_close(client) -> None:
    try:
        await asyncio.wait_for(client.close(), timeout=5)
    except Exception:
        pass


HUB = SessionHub()


def is_permission_retcode(code) -> bool:
    """Did the broker refuse because of the password we hold, not the order?

    An investor (read-only) password logs in and reads perfectly, then answers
    10027 to the first order. Without this the user is told their trade was
    invalid, which sends them to look at the trade."""
    try:
        return int(code) in _RETCODE_NO_PERMISSION
    except (TypeError, ValueError):
        return False
