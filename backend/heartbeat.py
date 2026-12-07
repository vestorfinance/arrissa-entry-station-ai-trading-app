"""
The heartbeat: a self-hosted instance tells entrystation.com it exists, and what
it is running, so a support question can be answered from facts.

Once a few minutes after start, then every hour (the store may ask for another
pace in its answer, kept between 15 minutes and a day). One small JSON POST to
STORE/api/store/ping. A failed ping is silent and simply waits for the next one:
nothing here may ever slow down or break the instance.

What it sends is for debugging, and nothing in it names a person:

  · id        a ONE-WAY hash of the installation id, never the id itself. The id
              is a bearer credential (whoever presents it gets the licences bound
              to it, see instance.py), so it must never travel or be stored where
              it could be lifted. The hash identifies the box and proves nothing.
  · versions  core version and build, edition, every module with its version,
              status and load error.
  · machine   OS, distribution, architecture, Python, Docker or not, CPU count,
              memory, disk, load, the app's uptime and the host's.
  · database  PostgreSQL version and database size.
  · counts    how many users, MT5 accounts and goals trading now. Counts only.

Never sent: hostname, IP address (the store does not keep the one it sees),
e-mail addresses, names, account numbers, passwords, keys, chat or trade data.
Paths in error text are cut back to the app's own folder, so a home directory
name cannot leave in one.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import threading
import time
from pathlib import Path

FIRST_DELAY_S = 120
INTERVAL_S = 3600
MIN_S, MAX_S = 900, 86400
TIMEOUT_S = 15

_STARTED = time.time()
_stop = threading.Event()
_state = {"last_at": None, "last_ok": None, "last_error": None, "next_s": INTERVAL_S}

ROOT = Path(__file__).resolve().parent.parent


def ping_id(instance_id: str) -> str:
    """The id the store sees: stable per box, useless as a credential. The store
    uses the same function on licence bindings to tell which box holds which."""
    return hashlib.sha256(f"entrystation-ping:{instance_id}".encode()).hexdigest()[:32]


# ── what is sent ────────────────────────────────────────────────────────────────
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _clean(text, limit=400):
    """Error text without anything personal in it: the app's folder for any path
    above it, no e-mail addresses, and short."""
    if not text:
        return None
    s = str(text).replace(str(ROOT), "<app>")
    home = os.path.expanduser("~")
    if home and home not in ("/", "/root"):
        s = s.replace(home, "~")
    s = re.sub(r"/(Users|home)/[^/\s'\"]+", r"/\1/<user>", s)
    s = _EMAIL.sub("<email>", s)
    return s[:limit]


def _distro():
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except Exception:
        pass
    if platform.system() == "Darwin":
        return f"macOS {platform.mac_ver()[0]}"
    return None


def _memory():
    out = {}
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0])            # kB
        out = {"ram_mb": info.get("MemTotal", 0) // 1024,
               "ram_free_mb": info.get("MemAvailable", 0) // 1024}
    except Exception:
        try:
            out = {"ram_mb": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**20}
        except Exception:
            pass
    return out


def _host_uptime():
    try:
        return int(float(Path("/proc/uptime").read_text().split()[0]))
    except Exception:
        return None


def _machine() -> dict:
    d = {"cpus": os.cpu_count(), **_memory()}
    try:
        du = shutil.disk_usage(str(ROOT))
        d.update(disk_gb=round(du.total / 2**30, 1), disk_free_gb=round(du.free / 2**30, 1))
    except Exception:
        pass
    try:
        d["load"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        pass
    return d


def _database() -> dict:
    import db
    out = {}
    try:
        with db.connect() as conn:
            out["postgres"] = conn.execute("SHOW server_version").fetchone()["server_version"]
            out["size_mb"] = round(conn.execute(
                "SELECT pg_database_size(current_database()) AS n").fetchone()["n"] / 2**20, 1)
    except Exception as e:
        out["error"] = _clean(e, 200)
    return out


def _counts() -> dict:
    import db
    queries = {
        "users": "SELECT count(*) AS n FROM users",
        "mt5_accounts": "SELECT count(*) AS n FROM mt_accounts",
        "goals_live": "SELECT count(*) AS n FROM goals WHERE status IN ('live', 'thinking')",
    }
    out = {}
    for k, q in queries.items():
        try:
            with db.connect() as conn:
                out[k] = int(conn.execute(q).fetchone()["n"])
        except Exception:
            out[k] = None                           # a table a module has not made yet
    return out


def _modules() -> list:
    try:
        import modules
        rows = modules.status().get("modules") or []
    except Exception:
        return []
    return [{"id": m.get("id"), "version": m.get("version"), "status": m.get("status"),
             "error": _clean(m.get("error"))} for m in rows]


def _build() -> dict:
    try:
        return json.loads((ROOT / "backend" / "build.json").read_text())
    except Exception:
        return {}


def payload() -> dict:
    import edition
    import instance
    import modules
    try:
        import catalog
        licensed = bool(catalog.licence_key())
    except Exception:
        licensed = None
    return {
        "id": ping_id(instance.ident()),
        "core": modules.CORE_VERSION,
        "build": _build(),
        "edition": edition.NAME,
        "uptime_s": int(time.time() - _STARTED),
        "host_uptime_s": _host_uptime(),
        "os": {"system": platform.system(), "release": platform.release(),
               "distro": _distro(), "arch": platform.machine(),
               "python": platform.python_version(),
               "docker": os.path.exists("/.dockerenv")},
        "machine": _machine(),
        "database": _database(),
        "counts": _counts(),
        "modules": _modules(),
        "licensed": licensed,
    }


# ── sending it ──────────────────────────────────────────────────────────────────
def send_once() -> dict:
    import catalog
    _state["last_at"] = time.time()
    try:
        from curl_cffi import requests as creq
        r = creq.post(f"{catalog.STORE_URL}/api/store/ping", json=payload(),
                      impersonate="chrome", timeout=TIMEOUT_S)
        r.raise_for_status()
        body = r.json() or {}
        nxt = body.get("next_s")
        if isinstance(nxt, (int, float)):
            _state["next_s"] = int(min(MAX_S, max(MIN_S, nxt)))
        _state.update(last_ok=time.time(), last_error=None)
        return {"ok": True, **body}
    except Exception as e:
        _state["last_error"] = _clean(e, 200)
        return {"ok": False, "error": _state["last_error"]}


def _loop():
    if _stop.wait(FIRST_DELAY_S):
        return
    while True:
        send_once()
        if _stop.wait(_state["next_s"]):
            return


def start():
    """Self-hosted only: the hosted service is the store, it has nobody to tell."""
    import edition
    if not edition.is_community():
        return
    threading.Thread(target=_loop, name="heartbeat", daemon=True).start()


def stop():
    _stop.set()


def status() -> dict:
    return dict(_state)
