"""Postgres access (psycopg 3), through a pool of open connections.

Every read used to open a brand-new connection and close it after. On the live
server that costs about 30 ms each, while the query itself takes under 1 ms, and
one page asks for dozens of reads: the accounts list alone made ten. So a page
spent most of its wait opening and closing connections.

Now a few connections stay open and are lent out. Callers do not change:

    with db.connect() as conn:
        conn.execute(...)

behaves exactly as it did with a fresh connection: committed when the block ends,
rolled back if it raises. The connection then goes back to the pool instead of
being closed.

Two safety nets, so this is never worse than before:
  * When every pooled connection is busy for more than a moment, a plain new
    connection is opened, as it always was, instead of making anyone wait.
  * Without the psycopg_pool package (an older self-hosted install), everything
    falls back to plain connections.

Prepared statements are off: psycopg prepares a query after a few runs on one
connection, and a module that alters a table at runtime would then break the
prepared plan ("cached plan must not change result type"). Fresh connections
never hit that; long-lived ones would.
"""
import atexit
import os
import threading

import psycopg
from psycopg.rows import dict_row

import config

POOL_MIN = int(os.environ.get("DB_POOL_MIN", "2"))
POOL_MAX = int(os.environ.get("DB_POOL_MAX", "16"))
# How long to wait for a pooled connection before opening a plain one instead.
POOL_WAIT = float(os.environ.get("DB_POOL_WAIT", "0.5"))

_KWARGS = {"row_factory": dict_row, "prepare_threshold": None}

_pool = None
_pool_pid = None
_pool_lock = threading.Lock()
_pool_off = os.environ.get("DB_POOL", "1") == "0"


def direct():
    """A plain connection of its own, closed by whoever opened it. For code that
    manages the connection by hand rather than in a `with` block."""
    return psycopg.connect(config.DATABASE_URL, **_KWARGS)


def _get_pool():
    """The pool for THIS process, made on first use. Per process, because a
    connection cannot cross a fork, and some modules run helpers of their own."""
    global _pool, _pool_pid, _pool_off
    if _pool_off:
        return None
    pid = os.getpid()
    if _pool is not None and _pool_pid == pid:
        return _pool
    with _pool_lock:
        if _pool is not None and _pool_pid == pid:
            return _pool
        try:
            from psycopg_pool import ConnectionPool
        except ImportError:
            _pool_off = True
            return None
        try:
            _pool = ConnectionPool(
                config.DATABASE_URL,
                min_size=POOL_MIN,
                max_size=POOL_MAX,
                kwargs=_KWARGS,
                # A connection the server dropped (a Postgres restart, an idle
                # timeout) is found and replaced before it is lent, not after a
                # request fails on it.
                check=ConnectionPool.check_connection,
                max_idle=300,
                max_lifetime=1800,
                name="entrystation",
                open=True,
            )
        except Exception as e:  # an old psycopg_pool, or anything odd: plain connections
            print(f"[db] connection pool unavailable, using plain connections: {e}", flush=True)
            _pool_off = True
            return None
        _pool_pid = pid
        atexit.register(_close_pool)
        return _pool


def _close_pool():
    """Closed on the way out. Left to the garbage collector, the pool's threads
    held a restart up for twenty seconds."""
    global _pool
    p, _pool = _pool, None
    if p is not None:
        try:
            p.close(timeout=1.0)
        except Exception:
            pass


class _Lease:
    """`with db.connect() as conn`: a pooled connection, handled exactly like the
    fresh one this used to be."""

    __slots__ = ("_pool", "_conn")

    def __enter__(self):
        pool = _get_pool()
        self._pool = None
        if pool is not None:
            try:
                self._conn = pool.getconn(timeout=POOL_WAIT)
                self._pool = pool
                return self._conn
            except Exception:
                # Busy or unavailable: the old way, rather than a wait or an error.
                pass
        self._conn = direct()
        return self._conn

    def __exit__(self, exc_type, exc, tb):
        conn = self._conn
        if self._pool is None:
            # A plain connection: psycopg's own exit commits or rolls back, then closes.
            return conn.__exit__(exc_type, exc, tb)
        try:
            if not conn.closed:
                if exc_type is None:
                    conn.commit()
                else:
                    conn.rollback()
        finally:
            # Back to the pool. One left broken or mid-transaction is discarded
            # or reset by the pool, never lent out in that state.
            self._pool.putconn(conn)
        return False


def connect():
    return _Lease()


def init_schema():
    from pathlib import Path
    sql = (Path(__file__).parent / "schema.sql").read_text()
    with direct() as conn:
        conn.execute(sql)
        conn.commit()


if __name__ == "__main__":
    init_schema()
    print("schema initialized")
