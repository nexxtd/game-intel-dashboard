"""Keep the team's working data the same on every copy of the site, through Turso.

Vercel runs the site as many short-lived copies, each with its own /tmp/scout.db, and the PC runs
one more. Without this, a follow-up logged on one copy, a deal, a DM count or a setting change was
invisible on the others and lost when Vercel recycled the copy.

How it works:
- Temp triggers on the local connection note every changed row of the tables below in an outbox.
- flush() sends those rows (whole row as JSON) to Turso's sync_rows table in one HTTP call. Turso
  stamps each with an increasing seq, so readers never miss a change, whatever the server clocks say.
- pull() fetches rows with a newer seq and writes them locally with the triggers switched off.
- When two copies change the same row, the later change wins (updated_ms).

Only active when TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are set. Users/accounts are not here: they
live directly in Turso (auth.py), because a new account must be unique at once on every copy.
"""
import contextlib
import json
import random
import threading
import time

import cloud_db
import db

# table -> primary key columns
TABLES = {
    "outreach": ("universe_id",),
    "outreach_private": ("universe_id", "user_id"),
    "dm_log": ("id",),
    "deals": ("id",),
    "feedback": ("rowid",),   # older scout.db files have no id column on feedback
    "picker_labels": ("universe_id",),
    "studios": ("name",),
    "settings": ("key",),
    "analytics_packs": ("id",),   # owner analytics: pack list here, the image bytes in Turso's analytics_blob
    "analytics_files": ("id",),
    "watchlist": ("universe_id",),   # breakouts found on any copy (or the PC) show on every copy
}
# Only team-wide settings travel. Secrets, the trained model and per-server state stay local.
_SETTINGS_SHARED = "({r}.key LIKE 'cfg:%' OR {r}.key IN ('alert_views', 'views_json'))"
_OUTREACH_BLANK = (None, "", 0, "{}", "[]", "main")

PULL_EVERY_S = 3
BATCH = 200
_state = {"ready": False, "installed": False, "seq": None, "last_pull": 0.0, "changed": set()}
_ver: dict[tuple[str, str], int] = {}   # (table, pk) -> updated_ms this copy has
_cols: dict[str, set] = {}
_net_lock = threading.Lock()


def enabled() -> bool:
    return cloud_db.connect() is not None


def new_id() -> int:
    """A row id two servers can't both pick: millisecond clock plus a random tail."""
    return int(time.time() * 1000) * 1000 + random.randrange(1000)


def _turso():
    t = cloud_db.connect()
    if t and not _state["ready"]:
        t.executescript("""
        CREATE TABLE IF NOT EXISTS sync_rows(tbl TEXT NOT NULL, pk TEXT NOT NULL, data TEXT,
            deleted INTEGER NOT NULL DEFAULT 0, updated_ms INTEGER NOT NULL, seq INTEGER NOT NULL,
            PRIMARY KEY(tbl, pk));
        CREATE INDEX IF NOT EXISTS sync_rows_seq ON sync_rows(seq)
        """)
        _state["ready"] = True
    return t


def install() -> bool:
    """Add the change-tracking triggers to this process's connection (idempotent)."""
    if _state["installed"] or not enabled():
        return _state["installed"]
    try:
        import analytics  # noqa: F401  (creates the analytics tables so they get tracked too)
    except Exception as e:
        print("shared: analytics tables not tracked:", e)
    D = db.DB
    with D._lock:
        D.execute("CREATE TEMP TABLE IF NOT EXISTS sync_outbox(tbl TEXT, pk TEXT, PRIMARY KEY(tbl, pk))")
        D.execute("CREATE TEMP TABLE IF NOT EXISTS sync_flag(v INTEGER)")
        if not D.execute("SELECT 1 FROM temp.sync_flag").fetchone():
            D.execute("INSERT INTO temp.sync_flag VALUES(0)")
        for tbl, pk in TABLES.items():
            if not D.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone():
                continue
            for ev, ref in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD"), ("UPDATE", "OLD")):
                name = f"sync_{tbl}_{ev.lower()}_{ref.lower()}"
                cond = "(SELECT v FROM sync_flag) = 0"  # (no "temp." prefix allowed inside trigger bodies)
                if tbl == "settings":
                    cond += " AND " + _SETTINGS_SHARED.format(r=ref)
                key = "json_array(" + ", ".join(f"{ref}.{c}" for c in pk) + ")"
                D.execute(f"CREATE TEMP TRIGGER IF NOT EXISTS {name} AFTER {ev} ON main.{tbl} WHEN {cond} "
                          f"BEGIN INSERT OR IGNORE INTO sync_outbox VALUES('{tbl}', {key}); END")
        if _state["seq"] is None:
            # A bundled scout.db (Vercel) already holds everything up to the seq the PC had pulled
            try:
                _state["seq"] = int(db.get_setting("sync_seq") or 0)
            except Exception:
                _state["seq"] = 0
    _state["installed"] = True
    return True


@contextlib.contextmanager
def applying():
    """Writes made inside this block came from another copy: don't send them back."""
    D = db.DB
    with D._lock:
        tracked = _state["installed"]
        if tracked:
            D.execute("UPDATE temp.sync_flag SET v=1")
        try:
            yield D
        finally:
            if tracked:
                D.execute("UPDATE temp.sync_flag SET v=0")


def _table_cols(tbl: str) -> set:
    if tbl not in _cols:
        _cols[tbl] = {r[1] for r in db.DB.execute(f"PRAGMA main.table_info({tbl})").fetchall()}
        if "rowid" in TABLES.get(tbl, ()):
            _cols[tbl].add("rowid")
    return _cols[tbl]


def _where(tbl: str) -> str:
    return " AND ".join(f"{c}=?" for c in TABLES[tbl])


def pending() -> bool:
    if not _state["installed"]:
        return False
    with db.DB._lock:
        return db.DB.execute("SELECT 1 FROM temp.sync_outbox LIMIT 1").fetchone() is not None


def flush() -> int:
    """Send this copy's changed rows to Turso. Returns how many were sent."""
    if not install():
        return 0
    D = db.DB
    with _net_lock:
        with D._lock:
            items = D.execute("SELECT tbl, pk FROM temp.sync_outbox").fetchall()
            if not items:
                return 0
            D.execute("DELETE FROM temp.sync_outbox")
            now = int(time.time() * 1000)
            out = []
            for tbl, pk in items:
                sel = "rowid AS rowid, *" if TABLES[tbl] == ("rowid",) else "*"
                cur = D.execute(f"SELECT {sel} FROM {tbl} WHERE {_where(tbl)}", tuple(json.loads(pk)))
                r = cur.fetchone()
                data = dict(zip([d[0] for d in cur.description], r)) if r else None
                if tbl == "outreach" and data and all(v in _OUTREACH_BLANK for k, v in data.items() if k != "universe_id"):
                    continue  # an empty placeholder row must never overwrite real data elsewhere
                ms = max(now, _ver.get((tbl, pk), 0) + 1)
                out.append((tbl, pk, json.dumps(data, separators=(",", ":")) if data else None, 0 if data else 1, ms))
        if not out:
            return 0
        sql = ("INSERT INTO sync_rows(tbl, pk, data, deleted, updated_ms, seq) "
               "VALUES(?, ?, ?, ?, ?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM sync_rows)) "
               "ON CONFLICT(tbl, pk) DO UPDATE SET data=excluded.data, deleted=excluded.deleted, "
               "updated_ms=excluded.updated_ms, seq=(SELECT COALESCE(MAX(seq), 0) + 1 FROM sync_rows) "
               "WHERE excluded.updated_ms >= sync_rows.updated_ms")
        sent = 0
        try:
            t = _turso()
            for i in range(0, len(out), BATCH):
                chunk = out[i:i + BATCH]
                t._run([cloud_db.stmt(sql, row) for row in chunk])
                for tbl, pk, _, _, ms in chunk:
                    _ver[(tbl, pk)] = ms
                sent += len(chunk)
        except Exception as e:
            print("shared flush failed (will retry):", e)
            with D._lock:
                D.executemany("INSERT OR IGNORE INTO temp.sync_outbox VALUES(?, ?)", [(r[0], r[1]) for r in out[sent:]])
        return sent


def pull(force: bool = False) -> int:
    """Bring in rows other copies changed. Returns how many were applied here."""
    if not install():
        return 0
    start = time.time()
    if not force and start - _state["last_pull"] < PULL_EVERY_S:
        return 0
    with _net_lock:
        if not force and time.time() - _state["last_pull"] < PULL_EVERY_S:
            return 0  # someone else pulled while we waited
        t = _turso()
        applied, settings_changed = 0, False
        seq = _state["seq"] or 0
        while True:
            rows = t.execute("SELECT tbl, pk, data, deleted, updated_ms, seq FROM sync_rows WHERE seq > ? "
                             "ORDER BY seq LIMIT 1000", (seq,)).fetchall()
            if not rows:
                break
            n, sc = _apply(rows)
            applied += n
            settings_changed |= sc
            seq = rows[-1][5]
            if len(rows) < 1000:
                break
        if seq != _state["seq"]:
            try:
                db.DB.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('sync_seq', ?)", (str(seq),))
            except Exception:
                pass
        _state["seq"] = seq
        _state["last_pull"] = start
    if settings_changed:
        _reload_settings()
    return applied


def _apply(rows) -> tuple[int, bool]:
    n, settings_changed = 0, False
    with applying() as D:
        D.execute("BEGIN IMMEDIATE")
        try:
            for tbl, pk, data, deleted, ms, _seq in rows:
                if tbl not in TABLES or _ver.get((tbl, pk), 0) >= ms:
                    continue  # we already have this version (or a newer one), e.g. our own change coming back
                keys = tuple(json.loads(pk))
                if deleted or not data:
                    D.execute(f"DELETE FROM {tbl} WHERE {_where(tbl)}", keys)
                else:
                    have = _table_cols(tbl)
                    d = {k: v for k, v in json.loads(data).items() if k in have}
                    D.execute(f"INSERT OR REPLACE INTO {tbl}({', '.join(d)}) VALUES({', '.join('?' * len(d))})",
                              tuple(d.values()))
                _ver[(tbl, pk)] = ms
                n += 1
                settings_changed |= tbl == "settings"
                _state["changed"].add(tbl)
            D.execute("COMMIT")
        except Exception:
            D.execute("ROLLBACK")
            raise
    return n, settings_changed


def _reload_settings() -> None:
    """A teammate changed limits or views on another copy: use them here too."""
    try:
        db.load_user_settings()
        import sniper
        saved = db.get_setting("views_json")
        if saved:
            rules = json.loads(saved)
            for k in sniper.RECOMMENDED_VIEWS:
                sniper.VIEW_RULES[k] = {**sniper.RECOMMENDED_VIEWS[k], **rules.get(k, {})}
    except Exception as e:
        print("settings reload failed:", e)


def take_changed() -> set:
    """Tables that pulls changed since the last call (e.g. new good/bad marks -> retrain the AI)."""
    out, _state["changed"] = _state["changed"], set()
    return out


def sync(force: bool = False) -> int:
    """Send ours, then fetch theirs."""
    flush()
    return pull(force=force)


def seed() -> int:
    """One-time: send every existing local row of the shared tables to Turso."""
    if not install():
        return 0
    D = db.DB
    with D._lock:
        for tbl, pk in TABLES.items():
            if not D.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone():
                continue
            where = " WHERE " + _SETTINGS_SHARED.format(r=tbl) if tbl == "settings" else ""
            D.execute(f"INSERT OR IGNORE INTO temp.sync_outbox SELECT '{tbl}', json_array({', '.join(pk)}) FROM main.{tbl}{where}")
    total = 0
    while pending():
        n = flush()
        if not n and pending():
            break
        total += n
    return total


if __name__ == "__main__":
    import sys
    if not enabled():
        print("Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN first (in .env).")
        sys.exit(1)
    if sys.argv[1:] == ["seed"]:
        print("sent", seed(), "rows to Turso")
    else:
        print("pulled", sync(force=True), "rows from Turso")
