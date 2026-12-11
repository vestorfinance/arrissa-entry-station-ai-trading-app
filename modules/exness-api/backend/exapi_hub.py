"""
The live side of the Exness Official API module.

One `TraderClient` per (user, account), built from the stored key and kept for
the life of the process. Beside it, two WebSockets, opened only when something
needs them and closed when nothing has for a while:

* the **ticks** stream: live bid/ask, which is what every price, quote and
  chart tick reads, and what floating profit is marked against;
* the **events** stream: open positions, orders and money as Exness pushes
  them, the outcome of every write, and the account's HMR periods.

Pacing on a drop is misprice-research's: 5 s doubling to 2 minutes, 10 s while
a position or order is open. Never a ten-minute wait.

Everything Exness-specific lives in the `exness_trader_api` package; this file
only decides WHEN to use it and caches what it returns.
"""
from __future__ import annotations

import threading
import time

from exness_trader_api import EventsStream, Pacing, TicksStream, TraderClient
from exness_trader_api import errors as E
from exness_trader_api import hmr as H

import brokers as core_brokers   # core
import exapi_store as store

USER_AGENT = "EntryStation-exness-api/1.0"

TICKS_IDLE_S = 300            # nobody asked for a price in 5 minutes: close the tick socket
EVENTS_IDLE_S = 900           # 15 minutes for the account stream...
EVENTS_IDLE_STAKE_S = 3600    # ...an hour while something is open
ENTRY_IDLE_S = 3 * 3600       # drop the cached client after 3 quiet hours
NAMES_TTL_S = 3600
SPEC_TTL_S = 6 * 3600
ACCOUNT_TTL_S = 300
SNAP_TTL_S = 1.0

# HMR is subscribed per instrument. These, where the account has them, from the
# start; anything else as soon as it is traded, sized or priced.
HMR_DEFAULT = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "NZDUSD", "USDCAD",
               "EURJPY", "GBPJPY", "EURGBP", "XAUUSD", "XAGUSD", "USOIL", "UKOIL",
               "XNGUSD", "BTCUSD", "ETHUSD")


def _log(msg: str) -> None:
    print(f"[exness-api] {msg}", flush=True)


class Entry:
    """One account: its client, its streams, and what has been read from it."""

    def __init__(self, user_id, account, cred: dict):
        self.user_id = user_id
        self.account = str(account)
        self.fingerprint = cred["fingerprint"]
        self.read_only = cred["access"] != "full"
        self.client = TraderClient(
            cred["api_key"], cred["private_key"], cred["gateway"], self.account,
            access_point=cred.get("access_point") or None, user_agent=USER_AGENT,
            on_access_point=lambda ap: store.set_access_point(user_id, account, ap))
        self.lock = threading.RLock()
        self.ticks: TicksStream | None = None
        self.events: EventsStream | None = None
        self.used_at = time.time()
        self.checked_at = time.time()
        self.names = None
        self.names_at = 0.0
        self.specs = {}                  # name -> (conditions, fetched_at)
        self.account_info = None
        self.account_at = 0.0
        self.snap = None
        self.snap_at = 0.0
        self.warming = False
        self.no_tick = {}                # name -> when a wait for its first tick came up empty

    def touch(self):
        self.used_at = time.time()

    def stop(self):
        for s in (self.ticks, self.events):
            if s is not None:
                try:
                    s.stop()
                except Exception:
                    pass
        self.ticks = self.events = None


class Hub:
    def __init__(self):
        self._entries = {}
        self._lock = threading.Lock()
        self._reaper = None
        self._stop = threading.Event()

    # ── entries ────────────────────────────────────────────────────────────────
    def entry(self, user_id, account) -> Entry:
        key = (str(user_id), str(account))
        with self._lock:
            e = self._entries.get(key)
        if e is not None and time.time() - e.checked_at < 30:
            e.touch()
            return e
        cred = store.credentials(user_id, account)
        if cred is None:
            row = store.account_row(user_id, account)
            if row is not None:
                raise core_brokers.AccountRefused(
                    f"Exness account {account} is listed from your Exness sign-in but has no "
                    f"API key yet. Add one on the Accounts page to use it here.")
            raise core_brokers.NoAccount(
                f"Account {account} is not connected on Exness Official API.")
        with self._lock:
            e = self._entries.get(key)
            if e is not None and e.fingerprint == cred["fingerprint"]:
                e.checked_at = time.time()
                e.touch()
                return e
            if e is not None:                 # the key changed under it: start again
                e.stop()
            e = Entry(user_id, account, cred)
            self._entries[key] = e
        self._ensure_reaper()
        return e

    def close_account(self, user_id, account) -> None:
        with self._lock:
            e = self._entries.pop((str(user_id), str(account)), None)
        if e is not None:
            e.stop()

    def close_user(self, user_id) -> None:
        with self._lock:
            gone = [k for k in self._entries if k[0] == str(user_id)]
            es = [self._entries.pop(k) for k in gone]
        for e in es:
            e.stop()

    # ── streams ────────────────────────────────────────────────────────────────
    def events(self, e: Entry, wait: float = 0.0) -> EventsStream:
        """The account stream, started if needed. With `wait`, give it that long
        to deliver its first snapshot (writes want it, reads do not)."""
        with e.lock:
            if e.events is None:
                hmr = [n for n in HMR_DEFAULT if n in set(self._names_quiet(e))]
                e.events = EventsStream(e.client, account_state=True, hmr_instruments=hmr,
                                        pacing=Pacing(), log=_log)
            ev = e.events
        ev.start()
        ev.touch()
        if wait and not ev.authoritative:
            deadline = time.monotonic() + wait
            while not ev.authoritative and time.monotonic() < deadline and not ev.auth_failed:
                time.sleep(0.05)
        return ev

    def ticks(self, e: Entry) -> TicksStream:
        with e.lock:
            if e.ticks is None:
                e.ticks = TicksStream(e.client, pacing=Pacing(), log=_log,
                                      at_stake=(lambda: bool(e.events and e.events.at_stake())))
            tk = e.ticks
        tk.start()
        tk.touch()
        return tk

    def tick(self, e: Entry, name: str, wait: float = 2.0):
        """The latest tick for one instrument, or None when there is none to trust."""
        tk = self.ticks(e)
        # A closed market sends no tick at all. Having waited once for nothing on a
        # live stream, the next half-minute of reads does not wait again.
        quiet = e.no_tick.get(name, 0.0)
        t = tk.get(name, wait=0.0 if time.time() - quiet < 30 else wait)
        if t is None:
            if tk.connected:
                e.no_tick[name] = time.time()
            return None
        e.no_tick.pop(name, None)
        if not tk.connected and time.time() - t.get("at", 0) > 15:
            return None                       # an old tick from a stream that has since dropped
        return t

    # ── cached reads ───────────────────────────────────────────────────────────
    def names(self, e: Entry) -> list:
        if e.names is None or time.time() - e.names_at > NAMES_TTL_S:
            e.names = e.client.instruments()
            e.names_at = time.time()
            self._warm(e)
        return e.names

    def _names_quiet(self, e: Entry) -> list:
        try:
            return self.names(e)
        except Exception:
            return e.names or []

    def spec(self, e: Entry, name: str) -> dict:
        hit = e.specs.get(name)
        if hit and time.time() - hit[1] < SPEC_TTL_S:
            return hit[0]
        c = e.client.conditions(name)
        e.specs[name] = (c, time.time())
        return c

    def cached_spec(self, e: Entry, name: str):
        hit = e.specs.get(name)
        return hit[0] if hit else None

    def _warm(self, e: Entry) -> None:
        """Fetch every instrument's conditions in the background, gently, so the
        instrument list carries real digits and contract sizes soon after first use."""
        if e.warming:
            return
        e.warming = True

        def run():
            try:
                for n in list(e.names or []):
                    if self._stop.is_set() or e.events is None and e.ticks is None \
                            and time.time() - e.used_at > TICKS_IDLE_S:
                        break
                    if n in e.specs:
                        continue
                    try:
                        self.spec(e, n)
                    except (E.RateLimited, E.Unavailable):
                        time.sleep(5)
                    except Exception:
                        pass
                    time.sleep(0.35)
            finally:
                e.warming = False
        threading.Thread(target=run, daemon=True, name=f"exapi-warm-{e.account}").start()

    def account_details(self, e: Entry, fresh: bool = False) -> dict:
        if fresh or e.account_info is None or time.time() - e.account_at > ACCOUNT_TTL_S:
            e.account_info = e.client.account()
            e.account_at = time.time()
        return e.account_info

    def state(self, e: Entry, fresh: bool = False) -> dict:
        """{orders, positions, account_state}: from the events stream when it is
        current, otherwise one REST snapshot (shared by callers for a second)."""
        ev = self.events(e)
        if ev.authoritative and not fresh:
            st = ev.state()
            if st["account_state"]:
                return st
        if not fresh and e.snap is not None and time.time() - e.snap_at < SNAP_TTL_S:
            return e.snap
        snap = e.client.snapshot() or {}
        e.snap = {"orders": list(snap.get("orders") or []),
                  "positions": list(snap.get("positions") or []),
                  "account_state": dict(snap.get("account_state") or {}),
                  "authoritative": False}
        e.snap_at = time.time()
        return e.snap

    # ── HMR ────────────────────────────────────────────────────────────────────
    def want_hmr(self, e: Entry, name: str) -> None:
        if e.events is not None:
            e.events.want_hmr([name])

    def hmr_cap(self, e: Entry, name: str):
        """The leverage cap on `name` right now, or None. Subscribes the instrument
        if it was not, so the next answer is the broker's."""
        ev = self.events(e)
        ev.want_hmr([name])
        return H.cap(list(ev.hmr.values()), name)

    def hmr_periods(self, user_id=None) -> list:
        """Every HMR period any live account stream has heard about (deduplicated)."""
        out = {}
        with self._lock:
            entries = list(self._entries.values())
        for e in entries:
            if user_id is not None and str(e.user_id) != str(user_id):
                continue
            ev = e.events
            if ev is None:
                continue
            for pid, p in list(ev.hmr.items()):
                out[pid] = p
        return list(out.values())

    def hmr_fresh_at(self) -> float:
        with self._lock:
            entries = list(self._entries.values())
        return max([e.events.hmr_at for e in entries if e.events is not None] or [0.0])

    # ── housekeeping ───────────────────────────────────────────────────────────
    def _ensure_reaper(self):
        if self._reaper is not None and self._reaper.is_alive():
            return
        self._stop.clear()
        self._reaper = threading.Thread(target=self._reap_loop, daemon=True, name="exapi-reaper")
        self._reaper.start()

    def _reap_loop(self):
        while not self._stop.wait(30):
            now = time.time()
            with self._lock:
                items = list(self._entries.items())
            for key, e in items:
                try:
                    if e.ticks is not None and now - e.ticks.used_at > TICKS_IDLE_S:
                        e.ticks.stop()
                        e.ticks = None
                    if e.events is not None:
                        idle = now - e.events.used_at
                        limit = EVENTS_IDLE_STAKE_S if e.events.at_stake() else EVENTS_IDLE_S
                        if idle > limit:
                            e.events.stop()
                            e.events = None
                    if e.ticks is None and e.events is None and now - e.used_at > ENTRY_IDLE_S:
                        with self._lock:
                            if self._entries.get(key) is e:
                                self._entries.pop(key, None)
                except Exception as ex:
                    _log(f"reaper: {ex}")

    def shutdown(self):
        self._stop.set()
        with self._lock:
            es = list(self._entries.values())
            self._entries.clear()
        for e in es:
            e.stop()

    def sessions_view(self) -> list:
        with self._lock:
            items = list(self._entries.items())
        out = []
        for (uid, acct), e in items:
            out.append({"user_id": uid, "account": acct, "read_only": e.read_only,
                        "access_point": e.client.access_point,
                        "ticks": e.ticks.status() if e.ticks else None,
                        "events": e.events.status() if e.events else None,
                        "idle_s": int(time.time() - e.used_at)})
        return out

    def live(self, user_id, account) -> bool:
        with self._lock:
            e = self._entries.get((str(user_id), str(account)))
        return bool(e and ((e.events and e.events.connected) or (e.ticks and e.ticks.connected)))


HUB = Hub()
