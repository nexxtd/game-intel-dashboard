"""Share Roblox scan results between every copy of the site, through Turso.

Vercel runs the site as many short-lived copies, each with its own /tmp/scout.db, so a scan only filled
the Find page of the copy that ran it. Two things go to Turso:
- scan_games: every game a scan found that passes the filters, so every copy (every user) shows it.
- scan_big: universe IDs known to be over MAX_VISITS, so no copy wastes Roblox lookups on them again
  (they were most of each sweep, and Roblox only allows ~400 lookups a minute).
Without TURSO_DATABASE_URL / TURSO_AUTH_TOKEN every function is a no-op.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.request

import cloud_db

KEEP_S = 3 * 86400          # found games older than this aren't pulled (their stats are stale)
PULL_EVERY_S = 10
_state = {"ready": False, "last_pull": 0.0, "since": 0, "big_loaded": False}
_lock = threading.Lock()


def _t():
    t = cloud_db.connect()
    if t and not _state["ready"]:
        t.executescript("""
        CREATE TABLE IF NOT EXISTS scan_games(universe_id INTEGER PRIMARY KEY, data TEXT NOT NULL, ts INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS scan_games_ts ON scan_games(ts);
        CREATE TABLE IF NOT EXISTS scan_big(universe_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS scan_clock(id INTEGER PRIMARY KEY, ts INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS scan_status(name TEXT PRIMARY KEY, data TEXT NOT NULL, ts INTEGER NOT NULL)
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


def set_status(name: str, **data) -> None:
    """Live progress of a long scan (the deep scan on GitHub / the PC), shown on the app's Home page."""
    t = _t()
    if not t:
        return
    try:
        t.execute("INSERT OR REPLACE INTO scan_status(name, data, ts) VALUES(?, ?, ?)",
                  (name, json.dumps(data), int(time.time())))
    except Exception as e:  # noqa: BLE001
        print("scan_share set_status failed:", e)


def get_status(name: str) -> dict:
    t = _t()
    if not t:
        return {}
    try:
        row = t.execute("SELECT data, ts FROM scan_status WHERE name=?", (name,)).fetchone()
        if not row:
            return {}
        return {**json.loads(row[0]), "ts": int(row[1])}
    except Exception:  # noqa: BLE001
        return {}


def maybe_dispatch_deep(every_s: int = 7 * 3600) -> str:
    """Called by every 5-minute cron scan on Vercel: start the GitHub deep scan (deep-scan.yml) when none has
    started for every_s seconds. GitHub's own schedule runs it every 6h; this is the safety net for when
    GitHub skips or delays a scheduled run. Needs GITHUB_DISPATCH_TOKEN (fine-grained token, this repo,
    Actions: write) in Vercel's env; GITHUB_REPO overrides the repo."""
    token = (os.environ.get("GITHUB_DISPATCH_TOKEN") or "").strip()
    if not token:
        return "no token"
    now = int(time.time())
    deep, sent = get_status("deep"), get_status("deep_dispatch")
    if deep.get("active") and now - deep.get("ts", 0) < 180:
        return "running"
    # Failed dispatch attempts must not suppress the next scheduled retry.
    if sent.get("pending") and now - sent.get("ts", 0) < 60:
        return "dispatch pending"
    sent_at = int(sent.get("at") or 0) if sent.get("ok") else 0
    last = max(int(deep.get("started") or 0), sent_at)
    if now - last < every_s:
        return "recent"
    return dispatch_deep()


def dispatch_deep() -> str:
    """Start deep-scan.yml on GitHub now (admin button, or maybe_dispatch_deep)."""
    token = (os.environ.get("GITHUB_DISPATCH_TOKEN") or "").strip()
    if not token:
        return "no token"
    attempted_at = int(time.time())
    # Mark the request pending before calling GitHub to reduce duplicate dispatches.
    set_status("deep_dispatch", at=attempted_at, ok=False, pending=True)
    repo = os.environ.get("GITHUB_REPO") or "nexxtd/game-intel-dashboard"
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/actions/workflows/deep-scan.yml/dispatches",
        data=json.dumps({"ref": "main"}).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "dashy-scan"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            set_status("deep_dispatch", at=attempted_at, ok=True)
            return f"dispatched ({r.status})"
    except urllib.error.HTTPError as e:
        # GitHub's JSON response says whether this is a token permission, repository
        # access, workflow, or branch issue. Preserve that detail for the admin UI.
        try:
            body = e.read().decode("utf-8", errors="replace")
            detail = json.loads(body).get("message", body) if body else ""
        except Exception:  # noqa: BLE001
            detail = ""
        detail = " ".join(str(detail).split())[:500]
        reason = f"HTTP {e.code}" + (f": {detail}" if detail else f": {e.reason}")
        set_status("deep_dispatch", at=attempted_at, ok=False, error=reason)
        print("deep scan dispatch failed:", reason)
        return f"failed: {reason}"
    except Exception as e:  # noqa: BLE001
        reason = f"{type(e).__name__}: {e}"
        set_status("deep_dispatch", at=attempted_at, ok=False, error=reason)
        print("deep scan dispatch failed:", reason)
        return f"failed: {reason}"
