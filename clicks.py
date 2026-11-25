"""Every click a signed-in person makes in the app, for the admin dashboard.

The page batches clicks, right-clicks, middle-clicks, copies and page views and sends them to
/api/track. Rows go straight to the account store (Turso when configured, else scout.db), like the
users table, so every copy of the site writes to one log and admins see it at once.
Only what was clicked is stored (its label, link and game), never what anyone typed.
"""
import random
import threading
import time

import auth
import cloud_db

KINDS = {"click", "right_click", "middle_click", "copy", "view"}
KEEP_DAYS = 60
MAX_BATCH = 60
_ready = {"v": False}
_rate: dict[int, list] = {}   # user id -> [window start, events in window]
_lock = threading.Lock()


def _db():
    D = auth._udb()
    if not _ready["v"]:
        for s in ("CREATE TABLE IF NOT EXISTS click_log(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, "
                  "ts INTEGER NOT NULL, kind TEXT, label TEXT, href TEXT, universe_id INTEGER, page TEXT)",
                  "CREATE INDEX IF NOT EXISTS click_log_user_ts ON click_log(user_id, ts)",
                  "CREATE INDEX IF NOT EXISTS click_log_ts ON click_log(ts)"):
            D.execute(s)
        _ready["v"] = True
    return D


def _clip(v, n):
    return str(v or "").replace("\n", " ").strip()[:n]


def record(user_id: int, events: list) -> int:
    """Store one batch from the page. Returns how many rows were kept."""
    if not user_id or not isinstance(events, list):
        return 0
    now = int(time.time())
    with _lock:   # at most 1,200 events a minute per person, so a stuck tab can't flood the log
        w = _rate.get(user_id)
        if not w or now - w[0] >= 60:
            w = _rate[user_id] = [now, 0]
        room = max(0, 1200 - w[1])
        events = events[:min(MAX_BATCH, room)]
        w[1] += len(events)
    rows = []
    for e in events:
        if not isinstance(e, dict):
            continue
        kind = e.get("k") if e.get("k") in KINDS else "click"
        try:
            ts = int(e.get("t") or now)
        except (TypeError, ValueError):
            ts = now
        if abs(ts - now) > 3600:   # trust the page's clock only when it's close to ours
            ts = now
        try:
            gid = int(e.get("u") or 0) or None
        except (TypeError, ValueError):
            gid = None
        rows.append((int(user_id), ts, kind, _clip(e.get("l"), 140), _clip(e.get("h"), 300), gid, _clip(e.get("p"), 60)))
    if not rows:
        return 0
    D = _db()
    sql = "INSERT INTO click_log(user_id, ts, kind, label, href, universe_id, page) VALUES(?,?,?,?,?,?,?)"
    prune = random.random() < 0.01
    if isinstance(D, cloud_db.TursoDB):
        stmts = [cloud_db.stmt(sql, r) for r in rows]
        if prune:
            stmts.append(cloud_db.stmt("DELETE FROM click_log WHERE ts < ?", (now - KEEP_DAYS * 86400,)))
        D._run(stmts)
    else:
        for r in rows:
            D.execute(sql, r)
        if prune:
            D.execute("DELETE FROM click_log WHERE ts < ?", (now - KEEP_DAYS * 86400,))
        D.commit()
    return len(rows)


def summary() -> dict:
    """Per person: clicks and right-clicks in the last 24 h and 7 days, and when they last did anything."""
    now = int(time.time())
    d1, d7 = now - 86400, now - 7 * 86400
    try:
        rows = _db().execute(
            "SELECT user_id, SUM(ts >= ?), SUM(ts >= ? AND kind='right_click'), COUNT(*), "
            "SUM(kind='right_click'), SUM(kind='copy'), MAX(ts) FROM click_log WHERE ts >= ? GROUP BY user_id",
            (d1, d1, d7),
        ).fetchall()
        last = dict(_db().execute("SELECT user_id, MAX(ts) FROM click_log GROUP BY user_id").fetchall())
    except Exception as e:
        print("clicks: summary failed:", e)
        return {}
    out = {int(u): {"last_seen_ts": int(last.get(u) or 0)} for u in last}
    for uid, c1, r1, c7, r7, cp7, mx in rows:
        out.setdefault(int(uid), {}).update({
            "clicks_24h": int(c1 or 0), "right_clicks_24h": int(r1 or 0),
            "clicks_7d": int(c7 or 0), "right_clicks_7d": int(r7 or 0), "copies_7d": int(cp7 or 0),
        })
    return out


def recent(user_id: int, limit: int = 500) -> list[dict]:
    try:
        rows = _db().execute(
            "SELECT ts, kind, label, href, universe_id, page FROM click_log WHERE user_id=? ORDER BY ts DESC, id DESC LIMIT ?",
            (int(user_id), int(limit)),
        ).fetchall()
    except Exception as e:
        print("clicks: recent failed:", e)
        return []
    return [{"ts": r[0], "kind": r[1], "label": r[2] or "", "href": r[3] or "", "uid": r[4] or 0, "page": r[5] or ""} for r in rows]
