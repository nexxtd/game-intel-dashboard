"""Share Roblox scan results between every copy of the site, through Turso.

Vercel runs the site as many short-lived copies, each with its own /tmp/scout.db, so a scan only filled
the Find page of the copy that ran it. Two things go to Turso:
- scan_games: every game a scan found that passes the filters, so every copy (every user) shows it.
- scan_big: universe IDs known to be over MAX_VISITS, so no copy wastes Roblox lookups on them again
  (they were most of each sweep, and Roblox only allows ~400 lookups a minute).
Without TURSO_DATABASE_URL / TURSO_AUTH_TOKEN every function is a no-op.
"""
import json
import threading
import time

import cloud_db

KEEP_S = 3 * 86400          # found games older than this aren't pulled (their stats are stale)
PULL_EVERY_S = 30
_state = {"ready": False, "last_pull": 0.0, "since": 0, "big_loaded": False}
_lock = threading.Lock()


def _t():
    t = cloud_db.connect()
    if t and not _state["ready"]:
        t.executescript("""
        CREATE TABLE IF NOT EXISTS scan_games(universe_id INTEGER PRIMARY KEY, data TEXT NOT NULL, ts INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS scan_games_ts ON scan_games(ts);
        CREATE TABLE IF NOT EXISTS scan_big(universe_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS scan_clock(id INTEGER PRIMARY KEY, ts INTEGER NOT NULL)
        """)
        _state["ready"] = True
    return t


def _slim(g: dict) -> dict:
    g = dict(g)
    if isinstance(g.get("description"), str) and len(g["description"]) > 600:
        g["description"] = g["description"][:600]
    return g


def push_games(games: list[dict]) -> int:
    t = _t()
    games = [g for g in games if g.get("id")]
    if not t or not games:
        return 0
    now = int(time.time())
    try:
        for i in range(0, len(games), 100):
            t._run([cloud_db.stmt("INSERT OR REPLACE INTO scan_games(universe_id, data, ts) VALUES(?, ?, ?)",
                                  (int(g["id"]), json.dumps(_slim(g)), now)) for g in games[i:i + 100]])
        return len(games)
    except Exception as e:  # noqa: BLE001
        print("scan_share push_games failed:", e)
        return 0


def pull_games(force: bool = False) -> list[tuple[dict, int]]:
    """(game, ts) other copies found since the last pull (all of the last 3 days on the first pull)."""
    t = _t()
    if not t:
        return []
    now = time.time()
    if not force and now - _state["last_pull"] < PULL_EVERY_S:
        return []
    if not _lock.acquire(blocking=False):
        return []
    try:
        _state["last_pull"] = now
        since = max(_state["since"], int(now) - KEEP_S)
        rows = t.execute("SELECT data, ts FROM scan_games WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
        out = []
        for data, ts in rows:
            try:
                out.append((json.loads(data), int(ts)))
            except Exception:  # noqa: BLE001
                pass
            _state["since"] = max(_state["since"], int(ts))
        return out
    except Exception as e:  # noqa: BLE001
        print("scan_share pull_games failed:", e)
        return []
    finally:
        _lock.release()


def load_big() -> set[int]:
    t = _t()
    if not t or _state["big_loaded"]:
        return set()
    try:
        ids = {int(r[0]) for r in t.execute("SELECT universe_id FROM scan_big").fetchall()}
        _state["big_loaded"] = True
        return ids
    except Exception as e:  # noqa: BLE001
        print("scan_share load_big failed:", e)
        return set()


def push_big(uids) -> None:
    t = _t()
    uids = [int(u) for u in uids if u]
    if not t or not uids:
        return
    try:
        for i in range(0, len(uids), 200):
            t._run([cloud_db.stmt("INSERT OR IGNORE INTO scan_big(universe_id) VALUES(?)", (u,)) for u in uids[i:i + 200]])
    except Exception as e:  # noqa: BLE001
        print("scan_share push_big failed:", e)


def claim_scan(every_s: int, force: bool = False) -> bool | None:
    """Take the site-wide scan slot: True when this copy should sweep Roblox now, False when another copy
    (or the cron) swept in the last every_s seconds. One atomic UPDATE, so two copies can't both win.
    force (a person pressed Scan) always takes it. None when Turso isn't set up (caller decides)."""
    t = _t()
    if not t:
        return None
    now = int(time.time())
    try:
        t.execute("INSERT OR IGNORE INTO scan_clock(id, ts) VALUES(1, 0)")
        if force:
            t.execute("UPDATE scan_clock SET ts=? WHERE id=1", (now,))
            return True
        cur = t.execute("UPDATE scan_clock SET ts=? WHERE id=1 AND ts<=?", (now, now - every_s))
        return bool(cur.rowcount)
    except Exception as e:  # noqa: BLE001
        print("scan_share claim_scan failed:", e)
        return None


def last_scan_ts() -> int:
    t = _t()
    if not t:
        return 0
    try:
        row = t.execute("SELECT ts FROM scan_clock WHERE id=1").fetchone()
        return int(row[0]) if row else 0
    except Exception:  # noqa: BLE001
        return 0
