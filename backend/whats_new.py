"""What's new: after an update, the app shows each user what they can now do, once.

The notes are `whats_new.json`, written by hand for the user: what they gain, never payments,
licences, billing, keys, security or internal fixes (tests/test_whats_new.py holds that line).
Each user keeps the last version they were shown (user_prefs.whats_new_seen). Someone who has
never been shown any sees only releases made after they joined, at most a handful, so a new
account opens on its dashboard, not on a history lesson.

Items can be limited to people who have a module installed (`modules`) or to one edition
(`edition`: cloud or community), so nobody is told about something they cannot use.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Body, Depends

import db
from deps import current_user

router = APIRouter(prefix="/api/whats-new", tags=["whats-new"])

NOTES = Path(__file__).with_name("whats_new.json")
FIRST_TIME_MAX = 5          # never shown any: at most this many recent releases
CATCH_UP_MAX = 8            # away for a long time: the newest this many


def _v(s):
    try:
        return tuple(int(x) for x in str(s).split("."))
    except (TypeError, ValueError):
        return None


def _when(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def releases() -> list:
    """Published releases, newest first. "next" (being prepared) is never one."""
    try:
        data = json.loads(NOTES.read_text())
    except Exception:
        return []
    out = [r for r in data.get("releases") or [] if isinstance(r, dict) and _v(r.get("version"))]
    return sorted(out, key=lambda r: _v(r["version"]), reverse=True)


def _visible(rel, installed: set, ed: str):
    items = [i for i in rel.get("items") or []
             if isinstance(i, dict) and i.get("title")
             and set(i.get("modules") or []) <= installed and i.get("edition") in (None, ed)]
    return {"version": rel["version"], "date": rel.get("date"), "items": items} if items else None


def pending(seen, joined, rels: list, installed: set, ed: str, current) -> list:
    """The releases this user has not been shown, newest first, cut to what they can use."""
    cv = _v(current)
    rels = [r for r in rels if not cv or _v(r["version"]) <= cv]
    if _v(seen):
        rels = [r for r in rels if _v(r["version"]) > _v(seen)][:CATCH_UP_MAX]
    else:
        rels = [r for r in rels if _when(r.get("date")) and (joined is None or _when(r["date"]) > joined)]
        rels = rels[:FIRST_TIME_MAX]
    return [v for v in (_visible(r, installed, ed) for r in rels) if v]


def history(rels: list, installed: set, ed: str, current) -> list:
    """Every published release up to this app's version, newest first, cut to what this install
    can use: the changelog page. Unlike `pending`, nothing is marked seen."""
    cv = _v(current)
    return [v for v in (_visible(r, installed, ed) for r in rels if not cv or _v(r["version"]) <= cv) if v]


def _installed() -> set:
    try:
        import modules
        return {m for m, r in modules.loaded().items() if (r or {}).get("status") == "loaded"}
    except Exception:
        return set()


def _edition() -> str:
    try:
        import edition
        return "community" if edition.is_community() else "cloud"
    except Exception:
        return "cloud"


def _current() -> str:
    import modules
    return modules.CORE_VERSION


def _mark(user_id, version):
    with db.connect() as conn:
        conn.execute("INSERT INTO user_prefs (user_id, whats_new_seen) VALUES (%s, %s) "
                     "ON CONFLICT (user_id) DO UPDATE SET whats_new_seen = EXCLUDED.whats_new_seen, updated_at = now()",
                     (user_id, version))
        conn.commit()


@router.get("")
def read(user: dict = Depends(current_user)):
    current = _current()
    with db.connect() as conn:
        row = conn.execute("SELECT p.whats_new_seen, u.created_at FROM users u "
                           "LEFT JOIN user_prefs p ON p.user_id = u.id WHERE u.id = %s", (user["id"],)).fetchone()
    seen = row["whats_new_seen"] if row else None
    rels = pending(seen, row["created_at"] if row else None, releases(), _installed(), _edition(), current)
    if not rels and seen != current:
        _mark(user["id"], current)          # nothing to tell them: up to date from here
    return {"current": current, "releases": rels}


@router.get("/all")
def changelog(user: dict = Depends(current_user)):
    """The changelog page: every release so far, whatever this user has already been shown."""
    current = _current()
    return {"current": current, "releases": history(releases(), _installed(), _edition(), current)}


@router.post("/seen")
def seen(body: dict = Body(default={}), user: dict = Depends(current_user)):
    """They closed it: everything up to the version shown is seen. Never past this app's own version."""
    current = _current()
    v = str((body or {}).get("version") or current)
    if not _v(v) or _v(v) > _v(current):
        v = current
    with db.connect() as conn:
        row = conn.execute("SELECT whats_new_seen FROM user_prefs WHERE user_id = %s", (user["id"],)).fetchone()
    old = row["whats_new_seen"] if row else None
    if not _v(old) or _v(v) > _v(old):
        _mark(user["id"], v)
    return {"ok": True}
