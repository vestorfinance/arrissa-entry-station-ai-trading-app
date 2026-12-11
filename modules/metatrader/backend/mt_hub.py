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
import collections
import os
import socket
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


# Reconnect pacing, the same as the ArrissaTrade bots (misprice-research
# plotford_live.py: RETRY_MIN 5, RETRY_MAX 120, RETRY_URGENT 10). A failed connect is
# tried again after RETRY_FIRST_S, doubling up to RETRY_MAX_S, and every
# RETRY_AT_STAKE_S with no backoff while a trade or pending order is open on the
# account. What stops a broker blocking us is not a long wait but ONE knock at a time:
# one attempt per account, every other caller waiting for its answer, and one account
# per unreachable server trying for all of them. It used to wait up to 10 minutes,
# while every caller arriving during an attempt knocked again.
RETRY_FIRST_S = 5
RETRY_MAX_S = 120
RETRY_AT_STAKE_S = 10


def _secs(s) -> str:
    s = max(1, int(round(s)))
    return (f"{s} seconds" if s != 1 else "1 second") if s < 90 else f"{round(s / 60)} minutes"


class _Unreachable(core_brokers.SessionExpired):
    """The gateway was never reached: no answer, a refusal, a cut handshake or a
    failed name lookup. Nothing about the account was tested, so the whole HOST
    waits, not just this account: a broker that limits by address counts every
    account's knock as ours."""


class _Hold:
    """A failure and when the next attempt may be made."""

    __slots__ = ("failed_at", "retry_at", "n", "exc", "probing")

    def __init__(self, failed_at, retry_at, n, exc):
        self.failed_at, self.retry_at, self.n, self.exc = failed_at, retry_at, n, exc
        self.probing = False     # a host hold: one account is trying it right now


# curl error codes, with what each means for the user. 6 is not the broker at all.
_CURL_REASON = {
    6: "dns", 7: "refused", 28: "timeout",
    35: "handshake", 52: "handshake", 56: "handshake",
}


def _classify(exc) -> str | None:
    """dns / refused / timeout / handshake / other for a failure to reach the
    gateway, None for anything else (a bug must not pass for a network fault)."""
    if isinstance(exc, MT5Error):
        return None
    text = str(exc).lower()
    if type(exc).__name__ in ("CurlError", "RequestsError") or "curl: (" in text:
        try:
            return _CURL_REASON.get(int(getattr(exc, "code", None)), "other")
        except (TypeError, ValueError):
            return "other"
    if isinstance(exc, socket.gaierror):
        return "dns"
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    if isinstance(exc, (TransportClosed, OSError)) or type(exc).__name__ in ("SSLError", "ConnectionError"):
        return "other"
    return None


def _short(e) -> str:
    """A few words for the log line."""
    kind = getattr(e, "kind", None)
    if kind:
        return kind
    code = getattr(e.__cause__, "code", None)
    return f"code {code}" if code is not None else type(e).__name__


def unreachable_reason(exc, broker, server=None) -> str | None:
    """Why the gateway could not be reached, in words that name the real cause, or
    None when `exc` is not a network failure. Shared with the connect form."""
    host = getattr(broker, "ws_host", "") or "the gateway"
    name = getattr(broker, "name", "") or "The broker"
    where = f"{name}'s {server or 'trading'} server ({host})"
    kind = _classify(exc)
    if kind is None:
        return None
    if kind == "dns":
        return (f"This machine could not look up the address of {where}: the name lookup (DNS) "
                f"failed here, so nothing reached {name}. That is this machine's internet or DNS, "
                f"not {name} and not your password.")
    if kind == "refused":
        return f"{where} refused the connection. Nothing is wrong with your password."
    if kind == "timeout":
        return f"{where} did not answer in time. Nothing is wrong with your password."
    if kind == "handshake":
        return (f"{where} hung up during the secure connection, the way it does when it is limiting "
                f"connections from this address. Nothing is wrong with your password.")
    return (f"{where} is not accepting connections from this machine right now. "
            f"Nothing is wrong with your password.")


class SessionHub:
    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._sessions: dict[tuple, _Session] = {}
        self._start_lock = threading.Lock()
        self._loader = None          # set by mt_connect: key -> credentials
        self._reaper: asyncio.Task | None = None
        # Account key -> _Hold. A failed connect is not retried until retry_at: every
        # caller (Autopilot's money loop every 3 s, price watches every 5 s, open screens)
        # used to reconnect at once, which is how a broker that rate-limits by address
        # keeps blocking us.
        self._fail: dict[tuple, _Hold] = {}
        # Gateway host -> _Hold, for failures that never reached the account (see
        # _Unreachable). Every account on that host waits, and when the wait is over ONE
        # of them tries (`probing`) while the rest keep waiting for its answer.
        self._host_fail: dict[str, _Hold] = {}
        # Account key -> the one connect attempt in flight. It runs as its own task, so a
        # caller that gives up waiting cannot cancel it half way, before its failure is
        # recorded (no hold, so the next caller knocked at once) or after its login
        # (a session nobody closed).
        self._opening: dict[tuple, asyncio.Task] = {}
        # Account key -> {"positions": n, "orders": n} open at the last read: "something
        # is at stake" for the pacing above. Told by the trader after each read.
        self._stake: dict[tuple, dict] = {}
        self._host_of: dict[tuple, str] = {}      # account key -> its gateway host
        # The last connect attempts, for the operator: proof of the pacing.
        self._attempts: collections.deque = collections.deque(maxlen=40)
        # Keys that have logged in with their current credentials since this
        # process started: lets a temporary refusal say "it is not the password"
        # only when that is known. Forgotten on disconnect or a password change.
        self._logged_in: set[tuple] = set()
        # Account key -> the symbols its last session streamed ticks for, so the
        # session that replaces it (a reap, an eviction, a dropped socket) follows
        # them from its first moment instead of waiting for each one's first tick.
        self._followed: dict[tuple, list[str]] = {}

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

    def note_stake(self, user_id, account, kind: str, n_open: int) -> None:
        """The trader read the account: `n_open` of `kind` (positions / orders) are
        open. While any is, a failed reconnect is retried every RETRY_AT_STAKE_S."""
        key = self._key(user_id, account)
        seen = dict(self._stake.get(key) or {})
        if n_open:
            seen[kind] = int(n_open)
        else:
            seen.pop(kind, None)
        if seen:
            self._stake[key] = seen
        else:
            self._stake.pop(key, None)

    def holds_view(self) -> dict:
        """What is waiting before its next connect attempt, and the last attempts."""
        now = time.monotonic()

        def row(h):
            return {"failures": h.n, "next_try_s": round(max(0.0, h.retry_at - now), 1),
                    "since_s": round(now - h.failed_at, 1), "probing": h.probing,
                    "reason": str(h.exc)[:300]}
        return {
            "accounts": [{"user_id": k[0], "account": k[1], "at_stake": k in self._stake, **row(h)}
                         for k, h in list(self._fail.items())],
            "hosts": [{"host": host, **row(h)} for host, h in list(self._host_fail.items())],
            "recent_attempts": list(self._attempts),
        }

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

    # ── reconnect pacing ───────────────────────────────────────────────────────
    def _next_try(self, h: _Hold, key) -> float:
        """When `h` lets this account try again: retry_at, or sooner while a trade
        or order is open on it."""
        if key in self._stake:
            return min(h.retry_at, h.failed_at + RETRY_AT_STAKE_S)
        return h.retry_at

    def _held_error(self, h: _Hold, key, now: float):
        """The exception to raise while `h` holds, or None when it may try now."""
        nxt = self._next_try(h, key)
        if not h.probing and now >= nxt:
            return None
        if not isinstance(h.exc, core_brokers.SessionExpired):
            return h.exc                       # a refused login: the same words, no countdown
        tail = ("Trying again now." if h.probing else
                f"Trying again by itself in {_secs(nxt - now)}.")
        return core_brokers.SessionExpired(f"{h.exc} {tail}")

    def _hold(self, table: dict, k, exc) -> _Hold:
        old = table.get(k)
        n = (old.n if old else 0) + 1
        now = time.monotonic()
        h = _Hold(now, now + min(RETRY_MAX_S, RETRY_FIRST_S * 2 ** (n - 1)), n, exc)
        table[k] = h
        return h

    def _log_attempt(self, key, host, outcome: str, wait: float | None = None) -> None:
        line = {"at": time.strftime("%H:%M:%S"), "account": key[1], "host": host,
                "outcome": outcome}
        if wait is not None:
            line["next_try_s"] = round(wait)
        self._attempts.append(line)
        print(f"[mt5] {key[1]} on {host}: {outcome}"
              + (f", next try in {_secs(wait)}" if wait is not None else ""), flush=True)

    async def _open(self, key, user_id, account) -> _Session:
        if self._loader is None:
            raise RuntimeError("SessionHub has no credential loader installed")
        now = time.monotonic()
        for h in (self._fail.get(key), self._host_fail.get(self._host_of.get(key))):
            if h is not None:
                err = self._held_error(h, key, now)
                if err is not None:
                    raise err                  # the same reason, without knocking again
        # One attempt per account at a time: a caller arriving while it runs waits for
        # it and gets its session or its reason, instead of knocking again itself.
        task = self._opening.get(key)
        if task is None:
            task = asyncio.ensure_future(self._attempt(key, user_id, account))
            self._opening[key] = task

            def _done(t, k=key):
                if self._opening.get(k) is t:
                    self._opening.pop(k, None)
                if not t.cancelled():
                    t.exception()              # read, so an unawaited failure is not logged as lost
            task.add_done_callback(_done)
        return await asyncio.shield(task)

    async def _attempt(self, key, user_id, account) -> _Session:
        creds = await asyncio.get_event_loop().run_in_executor(
            None, self._loader, user_id, account)      # a DB read, off the loop
        if not creds:
            raise core_brokers.NoAccount(
                f"Account {account} is not connected on the MetaTrader Gateway.")
        broker = creds["broker"].resolve_server(creds.get("server"))
        host = broker.ws_host or "?"
        self._host_of[key] = host              # lets _open see a host hold without a DB read

        hh = self._host_fail.get(host)
        if hh is not None:
            err = self._held_error(hh, key, time.monotonic())
            if err is not None:
                raise err                      # the host is down for every account on it
            hh.probing = True                  # this account tries for all of them
        try:
            s = await self._open_now(key, broker, creds, account)
        except _Unreachable as e:
            hh = self._hold(self._host_fail, host, e)
            h = self._hold(self._fail, key, e)
            self._log_attempt(key, host, f"could not connect ({_short(e)})",
                              self._next_try(h, key) - h.failed_at)
            raise self._held_error(h, key, time.monotonic()) or e
        except (core_brokers.AccountRefused, core_brokers.SessionExpired) as e:
            if hh is not None:
                self._host_fail.pop(host, None)    # the host answered: only this account waits
            h = self._hold(self._fail, key, e)
            self._log_attempt(key, host, f"login failed ({_short(e)})",
                              self._next_try(h, key) - h.failed_at)
            raise self._held_error(h, key, time.monotonic()) or e
        finally:
            if hh is not None:
                hh.probing = False
        self._fail.pop(key, None)
        if self._host_fail.pop(host, None) is not None:
            # The server answers again: every account that was waiting only because it
            # could not be reached may try now, not when its own wait runs out.
            for k, h in list(self._fail.items()):
                if self._host_of.get(k) == host and isinstance(h.exc, _Unreachable):
                    self._fail.pop(k, None)
        self._log_attempt(key, host, "connected")
        return s

    async def _open_now(self, key, broker, creds, account) -> _Session:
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
        except BaseException as e:                 # network, curl_cffi's TLS errors, cancellation
            await _quiet_close(client)
            kind = _classify(e)
            if kind is None:
                raise
            err = _Unreachable(unreachable_reason(e, broker, creds.get("server")))
            err.kind = kind
            raise err from e

        await self._evict_if_full()
        s = _Session(client, broker, str(account), creds.get("server"),
                     bool(creds.get("read_only")))
        self._sessions[key] = s
        self._logged_in.add(key)
        asyncio.ensure_future(self._warm(key, s))
        return s

    async def _warm(self, key, s: _Session) -> None:
        """Make a new session ready to trade before anyone asks: the account, the
        open positions, and ticks plus specs for every symbol the last session
        followed or a position is open on. Done once, at login, so that prices,
        margin checks and orders afterwards are answered from memory.

        Under the session lock, like any call: the client's caches are not
        written for two at once. The first caller waits this one round of
        requests, which it would otherwise have paid for itself."""
        c = s.client
        async with s.lock:
            try:
                await asyncio.wait_for(self._warm_now(key, c), timeout=CALL_TIMEOUT)
            except Exception:
                pass            # warming is a head start, never a reason to fail

    async def _warm_now(self, key, c) -> None:
        await c.get_account()
        names = set(self._followed.get(key) or ())
        names.update(p.symbol for p in await c.get_positions())
        meta = await c.get_symbol_meta()
        names = sorted(n for n in names if n in meta)
        if names:
            await c.live_prices(names)                                   # subscribe; ticks follow
            await c.get_specs(names, want_price=False, tick_timeout=0.0)  # filling, volumes, exec mode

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
            try:
                names = s.client.followed_names()
                if names:
                    self._followed[key] = names
            except Exception:
                pass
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
