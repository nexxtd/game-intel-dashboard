"""Share scouting marks (queued / contacted / bad / deal / skipped, and who contacted) through Turso,
so the cloud site, the local site and the Claude AI refresh all see the same thing.

Only active when TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are set. Each change is pushed right away;
every app pulls new marks at most every few seconds into its own scout.db. Without them nothing changes.
The scout_marks table is created automatically on first use.
"""
import threading
import time

import cloud_db

PULL_EVERY_S = 5
_state = {"last_pull": 0.0, "since": 0, "ready": False, "synced": False}
_lock = threading.Lock()
_COLS = ("universe_id", "name", "status", "contacted_by", "dismissed", "updated_ts")


def _db():
    t = cloud_db.connect()
    if t and not _state["ready"]:
        t.executescript("""
        CREATE TABLE IF NOT EXISTS scout_marks(universe_id INTEGER PRIMARY KEY, name TEXT, status TEXT,
            contacted_by INTEGER, dismissed INTEGER DEFAULT 0, updated_ts INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS scout_marks_updated ON scout_marks(updated_ts)
        """)
        _state["ready"] = True
    return t


def enabled() -> bool:
    return cloud_db.connect() is not None


def _upsert_sql(keys):
    upd = ", ".join(f"{k}=excluded.{k}" for k in keys if k != "universe_id")
    return (f"INSERT INTO scout_marks({', '.join(keys)}) VALUES({', '.join('?' * len(keys))}) "
            f"ON CONFLICT(universe_id) DO UPDATE SET {upd}")


def push(uid: int, **fields) -> None:
    """Upsert one game's mark. Only the given fields change. Failures are logged, never raised."""
    if not enabled() or not uid:
        return
    row = {"universe_id": int(uid), **fields, "updated_ts": int(time.time())}
    row = {k: (int(v) if isinstance(v, bool) else v) for k, v in row.items()}
    try:
        _db().execute(_upsert_sql(list(row)), tuple(row.values()))
    except Exception as e:
        print("turso push failed:", e)


def push_many(rows: list[dict]) -> int:
    """Bulk upsert (used once to seed Turso with existing local marks)."""
    if not enabled():
        return 0
    t, now, sent = _db(), int(time.time()), 0
    for i in range(0, len(rows), 200):
        stmts = []
        for r in rows[i:i + 200]:
            r = {k: (int(v) if isinstance(v, bool) else v) for k, v in {**r, "updated_ts": now}.items()}
            stmts.append({"sql": _upsert_sql(list(r)), "args": [cloud_db._arg(v) for v in r.values()]})
        t._run(stmts)
        sent += len(stmts)
    return sent


def _apply(rows: list[dict]) -> None:
    """Write pulled marks into the local scout.db without pushing them back."""
    import shared
    # One transaction: the connection is in autocommit mode, so without this every row is its own
    # disk commit and the first full pull on a fresh server takes seconds. applying(): these rows
    # came from Turso, so the shared-table triggers must not send them straight back.
    with shared.applying() as D:
        D.execute("BEGIN IMMEDIATE")
        try:
            _apply_rows(D, rows)
            D.execute("COMMIT")
        except Exception:
            D.execute("ROLLBACK")
            raise


def _apply_rows(D, rows: list[dict]) -> None:
    for m in rows:
        uid = int(m["universe_id"])
        ts = int(m.get("updated_ts") or time.time())
        if m.get("dismissed"):
            D.execute("DELETE FROM leads WHERE universe_id=?", (uid,))
            D.execute("INSERT OR REPLACE INTO dismissed VALUES(?, ?)", (uid, ts))
            continue
        st = m.get("status")
        if st:
            if D.execute("SELECT 1 FROM leads WHERE universe_id=?", (uid,)).fetchone():
                D.execute("UPDATE leads SET status=?, updated_ts=? WHERE universe_id=?", (st, ts, uid))
            else:
                D.execute("INSERT INTO leads(universe_id,name,score,status,notes,posted_ts,updated_ts) VALUES(?,?,?,?,?,?,?)",
                          (uid, m.get("name") or f"Universe {uid}", 60, st, "", ts, ts))
            if st == "contacted":
                D.execute("INSERT INTO outreach(universe_id, contacted_ts) VALUES(?, ?) "
                          "ON CONFLICT(universe_id) DO UPDATE SET contacted_ts=COALESCE(outreach.contacted_ts, excluded.contacted_ts)",
                          (uid, ts))
        if m.get("contacted_by"):
            D.execute("INSERT INTO outreach(universe_id) VALUES(?) ON CONFLICT(universe_id) DO NOTHING", (uid,))
            D.execute("UPDATE outreach SET contacted_by=? WHERE universe_id=?", (int(m["contacted_by"]), uid))


def pull(force: bool = False) -> int:
    """Fetch marks changed since the last pull and apply them. Returns how many were applied."""
    if not enabled():
        return 0
    now = time.time()
    if not force and now - _state["last_pull"] < PULL_EVERY_S:
        return 0
    if not _lock.acquire(blocking=False):
        return 0
    try:
        _state["last_pull"] = now
        since, total, offset, newest = _state["since"], 0, 0, _state["since"]
        while True:
            res = _db().execute(f"SELECT {', '.join(_COLS)} FROM scout_marks WHERE updated_ts >= ? "
                                "ORDER BY updated_ts, universe_id LIMIT 1000 OFFSET ?", (since, offset))
            rows = [dict(zip(_COLS, r)) for r in res.fetchall()]
            if not rows:
                break
            _apply(rows)
            total += len(rows)
            newest = max(newest, max(int(r.get("updated_ts") or 0) for r in rows))
            if len(rows) < 1000:
                break
            offset += 1000
        # Re-read a few seconds back so a mark stamped by a server whose clock lags slightly isn't
        # skipped; applying a mark twice is harmless
        _state["since"] = max(0, newest - 5)
        _state["synced"] = True
        return total
    except Exception as e:
        print("turso pull failed:", e)
        return 0
    finally:
        _lock.release()


def seed_from_local() -> int:
    """One-time: send every existing local mark to Turso."""
    import db
    D = db.DB
    rows = {}
    for uid, name, st in D.execute("SELECT universe_id, name, status FROM leads"):
        rows[uid] = {"universe_id": uid, "name": name, "status": st}
    for uid, by in D.execute("SELECT universe_id, contacted_by FROM outreach WHERE contacted_by IS NOT NULL"):
        rows.setdefault(uid, {"universe_id": uid})["contacted_by"] = by
    for (uid,) in D.execute("SELECT universe_id FROM dismissed"):
        rows.setdefault(uid, {"universe_id": uid})["dismissed"] = True
    full = [{"name": None, "status": None, "contacted_by": None, "dismissed": False, **r} for r in rows.values()]
    return push_many(full)


if __name__ == "__main__":
    import sys
    from dotenv import load_dotenv
    load_dotenv()
    if not enabled():
        sys.exit("Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN in .env first.")
    if "seed" in sys.argv:
        print("sent", seed_from_local(), "marks to Turso")
    print("pulled", pull(force=True), "marks from Turso")
