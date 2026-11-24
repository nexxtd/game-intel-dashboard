import sqlite3
import threading
import time
import re
import json
import os
import shutil

import config

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "scout.db")
DB_PATH = os.environ.get("SCOUT_DB_PATH") or DB_PATH   # e.g. a copy downloaded from Turso (xgb_loop.py)
if os.environ.get("VERCEL"):
    # scout.db is not in git any more: a new server copy downloads the newest one the PC uploaded to
    # Turso (cloud_base.py). A scout.db shipped with the deploy is only a fallback.
    tmp_db = "/tmp/scout.db"
    try:
        if not os.path.exists(tmp_db):
            import cloud_base
            if not cloud_base.download(tmp_db) and os.path.exists(DB_PATH):
                shutil.copy2(DB_PATH, tmp_db)
        DB_PATH = tmp_db
    except Exception as e:
        print("scout.db setup:", e)
        DB_PATH = tmp_db


class SafeConnection(sqlite3.Connection):
    """Thread-safe SQLite connection in autocommit mode with busy retries."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("timeout", 30.0)
        kwargs.setdefault("check_same_thread", False)
        super().__init__(*args, **kwargs)
        self.isolation_level = None
        self._lock = threading.RLock()

    @staticmethod
    def _is_busy(err: sqlite3.OperationalError) -> bool:
        msg = str(err).lower()
        return "locked" in msg or "busy" in msg

    def _retry(self, fn):
        for attempt in range(4):
            try:
                return fn()
            except sqlite3.OperationalError as err:
                if attempt < 3 and self._is_busy(err):
                    time.sleep(0.05 * (attempt + 1))
                    continue
                raise

    def execute(self, sql, parameters=(), /):
        with self._lock:
            return self._retry(lambda: super(SafeConnection, self).execute(sql, parameters))

    def executescript(self, sql_script, /):
        with self._lock:
            return self._retry(lambda: super(SafeConnection, self).executescript(sql_script))

    def executemany(self, sql, seq_of_parameters, /):
        params = list(seq_of_parameters)
        with self._lock:
            if not params:
                return self.cursor()

            def _run():
                if not self.in_transaction:
                    super(SafeConnection, self).execute("BEGIN IMMEDIATE")
                    try:
                        cur = super(SafeConnection, self).executemany(sql, params)
                        super(SafeConnection, self).execute("COMMIT")
                        return cur
                    except Exception:
                        if self.in_transaction:
                            try:
                                super(SafeConnection, self).execute("ROLLBACK")
                            except Exception:
                                pass
                        raise
                return super(SafeConnection, self).executemany(sql, params)

            return self._retry(_run)

    def commit(self):
        with self._lock:
            if not self.in_transaction:
                return
            try:
                self._retry(lambda: super(SafeConnection, self).commit())
            except Exception:
                if self.in_transaction:
                    try:
                        super(SafeConnection, self).rollback()
                    except Exception:
                        pass
                raise


DB = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False, factory=SafeConnection)
try:
    DB.execute("PRAGMA busy_timeout=30000")
    DB.execute("PRAGMA journal_mode=WAL")
    DB.execute("PRAGMA synchronous=NORMAL")
    # Keep the hot part of the database in memory: 64 MB page cache, memory-mapped reads, temp tables in RAM
    DB.execute("PRAGMA cache_size=-65536")
    DB.execute("PRAGMA mmap_size=268435456")
    DB.execute("PRAGMA temp_store=MEMORY")
except Exception:
    pass
DB.executescript("""
CREATE TABLE IF NOT EXISTS snapshots(universe_id INTEGER, ts INTEGER, ccu INTEGER, visits INTEGER);
CREATE INDEX IF NOT EXISTS snap_idx ON snapshots(universe_id, ts);
CREATE TABLE IF NOT EXISTS leads(universe_id INTEGER PRIMARY KEY, name TEXT, score INTEGER,
    status TEXT DEFAULT 'new', notes TEXT DEFAULT '', posted_ts INTEGER, updated_ts INTEGER);
CREATE TABLE IF NOT EXISTS feedback(id INTEGER PRIMARY KEY AUTOINCREMENT, universe_id INTEGER, name TEXT, verdict TEXT, reason TEXT,
    ccu INTEGER, visits INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS deals(id INTEGER PRIMARY KEY AUTOINCREMENT, game TEXT, amount REAL, my_cut REAL,
    user_id INTEGER, user_name TEXT, note TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS seen(universe_id INTEGER PRIMARY KEY, last_ccu INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS crawled(creator_id INTEGER PRIMARY KEY, ts INTEGER);
CREATE TABLE IF NOT EXISTS games_cache(universe_id INTEGER PRIMARY KEY, data_json TEXT, ccu INTEGER, visits INTEGER, updated_ts INTEGER);
CREATE INDEX IF NOT EXISTS games_cache_ccu ON games_cache(ccu);
CREATE TABLE IF NOT EXISTS games_meta(universe_id INTEGER PRIMARY KEY, data_json TEXT, votes_json TEXT, updated_ts INTEGER);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS dismissed(universe_id INTEGER PRIMARY KEY, ts INTEGER);
""")

# Preserve existing cached games into games_meta once on startup if archive is empty
try:
    if DB.execute("SELECT COUNT(*) FROM games_meta").fetchone()[0] == 0:
        DB.execute(
            "INSERT OR IGNORE INTO games_meta(universe_id, data_json, votes_json, updated_ts) "
            "SELECT universe_id, data_json, NULL, updated_ts FROM games_cache WHERE data_json IS NOT NULL"
        )
        DB.commit()
except Exception:
    pass

# Auto-seed if running on fresh deployment (e.g. Vercel)
try:
    if DB.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0:
        seed_path = os.path.join(os.path.dirname(__file__), "seed_leads.json")
        if os.path.exists(seed_path):
            with open(seed_path, "r", encoding="utf-8") as f:
                seeds = json.load(f)
            now_ts = int(time.time())
            lead_rows = [(s["universe_id"], s["name"], s["score"], s.get("status", "new"), s.get("notes", ""), s.get("posted_ts", now_ts), s.get("updated_ts", now_ts)) for s in seeds]
            DB.executemany("INSERT OR REPLACE INTO leads VALUES(?,?,?,?,?,?,?)", lead_rows)
            snap_rows = [(s["universe_id"], now_ts, s.get("ccu", 300), s.get("visits", 150000)) for s in seeds]
            DB.executemany("INSERT INTO snapshots VALUES(?,?,?,?)", snap_rows)
            DB.commit()
except Exception:
    pass


def get_game_cache(uid: int):
    row = DB.execute("SELECT data_json FROM games_cache WHERE universe_id=?", (uid,)).fetchone()
    if row and row[0]:
        try:
            return json.loads(row[0])
        except Exception:
            return None
    return None


def get_game_meta(uid: int):
    """Return preserved full game metadata (survives games_cache purges)."""
    row = DB.execute("SELECT data_json FROM games_meta WHERE universe_id=?", (uid,)).fetchone()
    if row and row[0]:
        try:
            return json.loads(row[0])
        except Exception:
            pass
    return get_game_cache(uid)


def save_games_meta(games: list[dict]):
    now = int(time.time())
    rows = [(g["id"], json.dumps(g), now) for g in games if g and g.get("id")]
    if rows:
        DB.executemany(
            "INSERT INTO games_meta(universe_id, data_json, votes_json, updated_ts) VALUES(?,?,NULL,?) "
            "ON CONFLICT(universe_id) DO UPDATE SET data_json=excluded.data_json, updated_ts=excluded.updated_ts",
            rows,
        )
        DB.commit()


def save_votes_meta(votes_map: dict[int, dict]):
    if not votes_map:
        return
    now = int(time.time())
    rows = [(int(uid), json.dumps(v), now) for uid, v in votes_map.items() if uid and isinstance(v, dict)]
    if rows:
        DB.executemany(
            "INSERT INTO games_meta(universe_id, data_json, votes_json, updated_ts) VALUES(?,NULL,?,?) "
            "ON CONFLICT(universe_id) DO UPDATE SET votes_json=excluded.votes_json, updated_ts=excluded.updated_ts",
            rows,
        )
        DB.commit()


def get_votes_meta(uid: int) -> dict | None:
    row = DB.execute("SELECT votes_json FROM games_meta WHERE universe_id=?", (uid,)).fetchone()
    if row and row[0]:
        try:
            return json.loads(row[0])
        except Exception:
            return None
    return None


def get_all_votes_meta() -> dict[int, dict]:
    out = {}
    for uid, vj in DB.execute("SELECT universe_id, votes_json FROM games_meta WHERE votes_json IS NOT NULL"):
        try:
            out[uid] = json.loads(vj)
        except Exception:
            pass
    return out


def get_all_games_meta() -> dict[int, dict]:
    out = {}
    for uid, dj in DB.execute("SELECT universe_id, data_json FROM games_meta WHERE data_json IS NOT NULL"):
        try:
            out[uid] = json.loads(dj)
        except Exception:
            pass
    return out


def _archive_meta_for(uids):
    """Preserve metadata from games_cache into games_meta before cache deletion."""
    clean = [int(u) for u in uids if u]
    if not clean:
        return
    now = int(time.time())
    for i in range(0, len(clean), 400):
        chunk = clean[i:i + 400]
        ph = ",".join("?" * len(chunk))
        DB.execute(
            f"INSERT INTO games_meta(universe_id, data_json, votes_json, updated_ts) "
            f"SELECT universe_id, data_json, NULL, ? FROM games_cache WHERE universe_id IN ({ph}) "
            f"ON CONFLICT(universe_id) DO UPDATE SET "
            f"data_json=COALESCE(excluded.data_json, games_meta.data_json), "
            f"updated_ts=MAX(games_meta.updated_ts, excluded.updated_ts)",
            [now, *chunk],
        )


def get_games_cache_batch(uids: list[int]) -> list[dict]:
    if not uids:
        return []
    chunks = [uids[i:i + 500] for i in range(0, len(uids), 500)]
    out = []
    for c in chunks:
        q = f"SELECT data_json FROM games_cache WHERE universe_id IN ({','.join(['?'] * len(c))})"
        rows = DB.execute(q, c).fetchall()
        for r in rows:
            if r and r[0]:
                try:
                    out.append(json.loads(r[0]))
                except Exception:
                    pass
    return out


def is_content_blocked(uid: int | None = None, name: str = "", desc: str = "") -> bool:
    """True if name/desc or stored metadata for uid matches Halloween, Christian, holiday, or religious filters."""
    if config.check_blocked(name or "", desc or "")[0]:
        return True
    if uid:
        for getter in (get_game_cache, get_game_meta):
            g = getter(uid)
            if g and config.check_blocked(f"{name or ''} {g.get('name') or ''}", g.get("description") or "")[0]:
                return True
    return False


def _ban_blocked_uids(uids: list[int] | set[int]) -> None:
    now = int(time.time())
    for uid in {int(u) for u in uids if u}:
        DB.execute("DELETE FROM games_cache WHERE universe_id=?", (uid,))
        DB.execute("DELETE FROM leads WHERE universe_id=?", (uid,))
        DB.execute("DELETE FROM watchlist WHERE universe_id=?", (uid,))
        DB.execute("INSERT OR REPLACE INTO dismissed VALUES(?, ?)", (uid, now))


def save_games_cache(games):
    now = int(time.time())
    clean = []
    banned = []
    for g in games:
        gid = g.get("id")
        if not gid:
            continue
        if config.check_blocked(g.get("name") or "", g.get("description") or "")[0]:
            banned.append(gid)
        else:
            clean.append(g)
    if banned:
        _ban_blocked_uids(banned)
        DB.commit()
    rows = [
        (g["id"], json.dumps(g), g.get("playing") or 0, g.get("visits") or 0, now)
        for g in clean
    ]
    if rows:
        DB.executemany("INSERT OR REPLACE INTO games_cache VALUES(?,?,?,?,?)", rows)
        save_games_meta(clean)
        DB.commit()


def load_games_cache(min_ccu=300, min_visits=100_000, max_visits=None, limit=3000):
    max_visits = max_visits or config.MAX_VISITS
    rows = DB.execute("SELECT data_json FROM games_cache WHERE ccu>=? AND visits>=? AND visits<=? ORDER BY ccu DESC LIMIT ?", (min_ccu, min_visits, max_visits, limit)).fetchall()
    out = []
    banned = []
    for r in rows:
        try:
            g = json.loads(r[0])
            if config.check_blocked(g.get("name") or "", g.get("description") or "")[0]:
                if g.get("id"):
                    banned.append(g["id"])
                continue
            out.append(g)
        except Exception:
            pass
    if banned:
        _ban_blocked_uids(banned)
        DB.commit()
    return out


def mark_seen(uid, ccu):
    DB.execute("INSERT OR REPLACE INTO seen VALUES(?,?,?)", (uid, ccu, int(time.time())))
    DB.commit()


def batch_mark_seen(records):
    """records: list of (uid, ccu, ts)"""
    if records:
        DB.executemany("INSERT OR REPLACE INTO seen VALUES(?,?,?)", records)
        DB.commit()


def batch_snapshot(records):
    """records: list of (uid, ts, ccu, visits)"""
    if records:
        DB.executemany("INSERT INTO snapshots VALUES(?,?,?,?)", records)
        DB.commit()


def seen_ids(min_ccu=300, min_visits=100_000, days=7, limit=3000):
    since = int(time.time()) - days * 86400
    # Exclude games already known to exceed 1M visits or under 100K visits
    return [r[0] for r in DB.execute(
        """
        SELECT s.universe_id 
        FROM seen s
        LEFT JOIN (
            SELECT universe_id, MAX(visits) as max_v, MIN(visits) as min_v FROM snapshots GROUP BY universe_id
        ) snap ON s.universe_id = snap.universe_id
        WHERE s.last_ccu >= ? AND s.ts >= ? 
          AND (snap.max_v IS NULL OR (snap.max_v <= ? AND snap.max_v >= ?))
        ORDER BY s.last_ccu DESC 
        LIMIT ?
        """,
        (min_ccu, since, config.MAX_VISITS, min_visits, limit)
    )]


def creator_crawled(cid, days=3):
    r = DB.execute("SELECT ts FROM crawled WHERE creator_id=?", (cid,)).fetchone()
    return bool(r and r[0] > time.time() - days * 86400)


def mark_creator(cid):
    DB.execute("INSERT OR REPLACE INTO crawled VALUES(?,?)", (cid, int(time.time())))
    DB.commit()


def new_id() -> int:
    """Row id that two servers can't both pick (shared tables sync between the PC and Vercel copies)."""
    import random
    return int(time.time() * 1000) * 1000 + random.randrange(1000)


def add_deal(game, amount, my_cut, user_id, user_name, note):
    DB.execute("INSERT INTO deals(id,game,amount,my_cut,user_id,user_name,note,ts) VALUES(?,?,?,?,?,?,?,?)",
               (new_id(), game, amount, my_cut, user_id, user_name, note, int(time.time())))
    DB.commit()


def deal_totals(user_id=None):
    q = "SELECT COUNT(*), COALESCE(SUM(amount),0), COALESCE(SUM(my_cut),0) FROM deals"
    return DB.execute(q + (" WHERE user_id=?" if user_id else ""), (user_id,) if user_id else ()).fetchone()


def recent_deals(n=15, user_id=None):
    if user_id:
        return DB.execute("SELECT id, game, amount, my_cut, user_name, ts FROM deals WHERE user_id=? ORDER BY ts DESC LIMIT ?",
                          (user_id, n)).fetchall()
    return DB.execute("SELECT id, game, amount, my_cut, user_name, ts FROM deals ORDER BY ts DESC LIMIT ?", (n,)).fetchall()


def delete_deal(deal_id, user_id=None):
    if user_id:  # a scout can only delete their own deals
        cur = DB.execute("DELETE FROM deals WHERE id=? AND user_id=?", (deal_id, user_id))
        DB.commit()
        return cur.rowcount
    cur = DB.execute("DELETE FROM deals WHERE id=?", (deal_id,))
    DB.commit()
    return cur.rowcount


def snapshot(uid, ccu, visits):
    DB.execute("INSERT INTO snapshots VALUES(?,?,?,?)", (uid, int(time.time()), ccu, visits))
    DB.commit()


def history(uid, days=14):
    since = int(time.time()) - days * 86400
    return DB.execute("SELECT ts, ccu, visits FROM snapshots WHERE universe_id=? AND ts>=? ORDER BY ts",
                      (uid, since)).fetchall()


def get_lead(uid):
    return DB.execute("SELECT * FROM leads WHERE universe_id=?", (uid,)).fetchone()


def upsert_lead(uid, name, score, status=None):
    if is_dismissed(uid):
        return
    if status not in ("bad", "deal") and is_game_rejected(uid):
        return
    if status != "bad" and is_content_blocked(uid, name):
        _ban_blocked_uids([uid])
        DB.commit()
        return
    now = int(time.time())
    # Guard against inserting or updating leads outside configured bounds
    v_cache = DB.execute("SELECT visits, ccu FROM games_cache WHERE universe_id=?", (uid,)).fetchone()
    if v_cache:
        if (v_cache[0] or 0) > config.MAX_VISITS or (v_cache[1] or 0) < 50:
            return
    else:
        v_snap = DB.execute("SELECT visits, ccu FROM snapshots WHERE universe_id=? ORDER BY ts DESC LIMIT 1", (uid,)).fetchone()
        if v_snap and ((v_snap[0] or 0) > config.MAX_VISITS or (v_snap[1] or 0) < 50):
            return

    if get_lead(uid):
        DB.execute("UPDATE leads SET score=?, updated_ts=?" + (", status=?" if status else "") + " WHERE universe_id=?",
                   (score, now, status, uid) if status else (score, now, uid))
    else:
        DB.execute("INSERT INTO leads(universe_id,name,score,status,posted_ts,updated_ts) VALUES(?,?,?,?,?,?)",
                   (uid, name, score, status or "new", now, now))
    DB.commit()


def update_lead_scores(scores: dict[int, float]):
    if not scores:
        return
    now = int(time.time())
    DB.executemany(
        "UPDATE leads SET score=?, updated_ts=? WHERE universe_id=?",
        [(float(sc), now, int(uid)) for uid, sc in scores.items() if uid],
    )
    DB.commit()


def set_status(uid, status, notes="", name=None):
    now = int(time.time())
    uid = int(uid)
    if get_lead(uid):
        DB.execute(
            "UPDATE leads SET status=?, notes=COALESCE(notes,'')||?, updated_ts=? WHERE universe_id=?",
            (status, (f"\n{notes}" if notes else ""), now, uid),
        )
    else:
        gname = name
        if not gname:
            meta = get_game_cache(uid) or get_game_meta(uid) or {}
            gname = meta.get("name") or f"Universe {uid}"
        DB.execute(
            "INSERT INTO leads(universe_id,name,score,status,notes,posted_ts,updated_ts) VALUES(?,?,?,?,?,?,?)",
            (uid, gname, 60, status, notes or "", now, now),
        )
    if status == "contacted":
        try:
            DB.execute(
                "INSERT INTO outreach(universe_id, contacted_ts) VALUES(?, ?) "
                "ON CONFLICT(universe_id) DO UPDATE SET contacted_ts=COALESCE(outreach.contacted_ts, excluded.contacted_ts)",
                (uid, now),
            )
        except Exception:
            pass
    DB.commit()
    import cloud_sync
    cloud_sync.push(uid, status=status, name=name or (get_lead(uid) or [None, None])[1], dismissed=False)


def delete_lead(uid: int):
    """Permanently delete lead from pipeline and prevent scanner from re-adding it."""
    uid = int(uid)
    _archive_meta_for([uid])
    DB.execute("DELETE FROM leads WHERE universe_id=?", (uid,))
    DB.execute("DELETE FROM games_cache WHERE universe_id=?", (uid,))
    DB.execute("INSERT OR REPLACE INTO dismissed VALUES(?, ?)", (uid, int(time.time())))
    DB.commit()
    import cloud_sync
    cloud_sync.push(uid, dismissed=True)


def is_dismissed(uid: int) -> bool:
    if not uid:
        return False
    row = DB.execute("SELECT 1 FROM dismissed WHERE universe_id=?", (uid,)).fetchone()
    return bool(row)


def _lim():
    return (config.MAX_VISITS, config.MIN_VISITS, config.MIN_CCU, float(getattr(config, "MIN_EFF", 1.5) or 0.0))


def leads(status=None):
    # Per-lead lookups through the primary key and snap_idx. The old form scanned every snapshot row
    # (400k+) on each call, which took over a second and stalled the whole site under load.
    bounds_sql = """
        NOT EXISTS (SELECT 1 FROM games_cache gc WHERE gc.universe_id = l.universe_id
                    AND (gc.visits > ? OR gc.visits < ? OR gc.ccu < ? OR (gc.visits > 0 AND (gc.ccu * 1000.0 / gc.visits) < ?)))
        AND NOT (
            NOT EXISTS (SELECT 1 FROM games_cache gc2 WHERE gc2.universe_id = l.universe_id)
            AND EXISTS (
                SELECT 1 FROM (
                    SELECT s.visits, s.ccu FROM snapshots s
                    WHERE s.universe_id = l.universe_id
                    ORDER BY s.ts DESC, s.rowid DESC LIMIT 1
                ) z
                WHERE z.visits > ? OR z.visits < ? OR z.ccu < ? OR (z.visits > 0 AND (z.ccu * 1000.0 / z.visits) < ?)
            )
        )
    """
    active_bounds_sql = """
        NOT EXISTS (SELECT 1 FROM games_cache gc WHERE gc.universe_id = l.universe_id
                    AND (gc.visits > ? OR gc.visits < ? OR gc.ccu < ?))
        AND NOT (
            NOT EXISTS (SELECT 1 FROM games_cache gc2 WHERE gc2.universe_id = l.universe_id)
            AND EXISTS (
                SELECT 1 FROM (
                    SELECT s.visits, s.ccu FROM snapshots s
                    WHERE s.universe_id = l.universe_id
                    ORDER BY s.ts DESC, s.rowid DESC LIMIT 1
                ) z
                WHERE z.visits > ? OR z.visits < ? OR z.ccu < ?
            )
        )
    """
    no_eff_lim = (config.MAX_VISITS, config.MIN_VISITS, config.MIN_CCU)
    if status and status not in ("all", "active"):
        use_sql = bounds_sql if status == "new" else active_bounds_sql
        lim = _lim() if status == "new" else no_eff_lim
        rows = DB.execute(f"""
            SELECT l.universe_id, l.name, l.score, l.status
            FROM leads l
            WHERE l.status=?
              AND {use_sql}
            ORDER BY l.score DESC, l.updated_ts DESC LIMIT 200
        """, (status, *lim, *lim)).fetchall()
    elif status == "all":
        rows = DB.execute(f"""
            SELECT l.universe_id, l.name, l.score, l.status
            FROM leads l
            WHERE {active_bounds_sql}
            ORDER BY l.score DESC, l.updated_ts DESC LIMIT 200
        """, (*no_eff_lim, *no_eff_lim)).fetchall()
    else:
        # Active scouting/outreach pipeline: exclude contacted, bad, declined, dealt, and rejected/dismissed games
        rows = DB.execute(f"""
            SELECT l.universe_id, l.name, l.score, l.status
            FROM leads l
            WHERE l.status NOT IN ('contacted', 'bad', 'declined', 'deal')
              AND l.universe_id NOT IN (SELECT universe_id FROM feedback WHERE verdict='bad')
              AND l.universe_id NOT IN (SELECT universe_id FROM dismissed)
              AND {bounds_sql}
            ORDER BY l.score DESC, l.updated_ts DESC LIMIT 200
        """, (*_lim(), *_lim())).fetchall()
    out = []
    banned = []
    for u, n, sc, s in rows:
        if s != "bad" and is_content_blocked(u, n):
            banned.append(u)
            continue
        out.append((u, n, sc, s))
    if banned:
        _ban_blocked_uids(banned)
        DB.commit()
    return out


def is_game_rejected(uid):
    if not uid:
        return None
    row = DB.execute("SELECT reason FROM feedback WHERE universe_id=? AND verdict='bad' ORDER BY ts DESC LIMIT 1", (uid,)).fetchone()
    if row:
        return row[0] or "Previously marked as Bad Pick"
    lead = DB.execute("SELECT notes FROM leads WHERE universe_id=? AND status='bad'", (uid,)).fetchone()
    if lead:
        return lead[0] or "Lead status marked as Bad"
    return None


def all_rejected_uids():
    """Return a set of all universe IDs marked as bad in feedback/leads or dismissed."""
    uids = set()
    for r in DB.execute("SELECT universe_id FROM feedback WHERE verdict='bad'").fetchall():
        if r[0]:
            uids.add(r[0])
    for r in DB.execute("SELECT universe_id FROM leads WHERE status='bad'").fetchall():
        if r[0]:
            uids.add(r[0])
    for r in DB.execute("SELECT universe_id FROM dismissed").fetchall():
        if r[0]:
            uids.add(r[0])
    return uids


def purge_bad_games():
    """Remove rejected and holiday/religious-blocked games from all active tables."""
    bad_uids = set(all_rejected_uids())
    meta = get_all_games_meta()
    for uid, dj in DB.execute("SELECT universe_id, data_json FROM games_cache").fetchall():
        try:
            g = json.loads(dj)
            if config.check_blocked(g.get("name") or "", g.get("description") or "")[0]:
                bad_uids.add(uid)
        except Exception:
            pass
    for uid, name in DB.execute("SELECT universe_id, name FROM leads").fetchall():
        g = meta.get(uid) or {}
        if config.check_blocked(f"{name or ''} {g.get('name') or ''}", g.get("description") or "")[0]:
            bad_uids.add(uid)
    for uid, name in DB.execute("SELECT universe_id, name FROM watchlist").fetchall():
        g = meta.get(uid) or {}
        if config.check_blocked(f"{name or ''} {g.get('name') or ''}", g.get("description") or "")[0]:
            bad_uids.add(uid)
    if not bad_uids:
        return 0
    _archive_meta_for(list(bad_uids))
    count = 0
    now = int(time.time())
    for uid in bad_uids:
        cur = DB.execute("DELETE FROM games_cache WHERE universe_id=?", (uid,))
        count += cur.rowcount or 0
        DB.execute("DELETE FROM leads WHERE universe_id=? AND status!='bad'", (uid,))
        DB.execute("DELETE FROM watchlist WHERE universe_id=?", (uid,))
        DB.execute("INSERT OR REPLACE INTO dismissed VALUES(?, ?)", (uid, now))
    DB.commit()
    return count


# ---------------- AI Training & Feedback ----------------
try:
    DB.execute("ALTER TABLE feedback ADD COLUMN tags TEXT")  # reason keys (JSON list), see picker.REASONS
except Exception:
    pass


def add_feedback(uid, name, verdict, reason, ccu, visits, tags=None):
    verdict = verdict.lower().strip()
    if verdict not in ("good", "bad"):
        verdict = "bad"
    DB.execute(
        "INSERT INTO feedback(rowid, universe_id, name, verdict, reason, ccu, visits, ts, tags) VALUES(?,?,?,?,?,?,?,?,?)",
        (new_id(), uid, name, verdict, reason, ccu, visits, int(time.time()), json.dumps(tags) if tags else None)
    )
    if verdict == "bad":
        _archive_meta_for([uid])
        DB.execute("DELETE FROM games_cache WHERE universe_id=?", (uid,))
    DB.commit()


def recent_feedback(n=30):
    return DB.execute(
        "SELECT name, verdict, reason, ccu, visits, ts, rowid, universe_id FROM feedback ORDER BY ts DESC LIMIT ?",
        (n,)
    ).fetchall()


def feedback_stats():
    good = DB.execute("SELECT COUNT(*) FROM feedback WHERE verdict='good'").fetchone()[0]
    bad = DB.execute("SELECT COUNT(*) FROM feedback WHERE verdict='bad'").fetchone()[0]
    return {"good": good, "bad": bad, "total": good + bad}


def delete_feedback(feedback_id):
    cur = DB.execute("DELETE FROM feedback WHERE rowid=?", (feedback_id,))
    DB.commit()
    return cur.rowcount


def learned_negative_keywords():
    """Disabled: Negative keywords are no longer used for filtering (criteria is strictly <1M visits and 50+ CCU)."""
    return []


def learned_positive_keywords():
    """Extract recurring game-title keywords from good picks (excluding feedback prose)."""
    rows = DB.execute("SELECT name FROM feedback WHERE verdict='good' ORDER BY ts DESC LIMIT 150").fetchall()
    keywords = set()
    common_stops = {
        "the", "a", "an", "is", "of", "and", "in", "to", "for", "with", "from", "your", "this", "that",
        "game", "good", "pick", "play", "roblox", "new", "update", "beta", "alpha", "test", "untitled",
    }
    for (name,) in rows:
        words = re.findall(r"[A-Za-z0-9_]{3,}", name or "")
        for w in words:
            lw = w.lower()
            if lw not in common_stops and len(lw) >= 4:
                keywords.add(lw)
    return list(keywords)


# ---------------- Alert Settings & Section Announcements ----------------
def get_setting(key: str, default=None):
    row = DB.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(key: str, value: str):
    DB.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)", (key, str(value)))
    DB.commit()


def get_alert_views() -> list[str]:
    """Returns list of view keys enabled for Discord tag announcements (e.g. ['rare'])."""
    raw = get_setting("alert_views")
    if not raw:
        # Default to 'rare' enabled out of the box as requested by user
        default_views = ["rare"]
        set_alert_views(default_views)
        return default_views
    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else ["rare"]
    except Exception:
        return ["rare"]


def set_alert_views(views: list[str]):
    clean = list(dict.fromkeys(str(v).strip() for v in views if v))
    set_setting("alert_views", json.dumps(clean))


def toggle_alert_view(view: str) -> bool:
    """Toggles announcement alert for a section. Returns True if now enabled, False if disabled."""
    views = get_alert_views()
    v = str(view).strip()
    if v in views:
        views.remove(v)
        enabled = False
    else:
        views.append(v)
        enabled = True
    set_alert_views(views)
    return enabled


def is_alert_enabled(view: str) -> bool:
    return str(view).strip() in get_alert_views()


_PLACEHOLDER_VALUES = {"", "[User]", "[Game Name]", "[TITLE UNAVAILABLE]", "[UNKNOWN]", "Unknown", "?"}


def _clean_meta_str(val) -> str:
    s = str(val or "").strip()
    return "" if s in _PLACEHOLDER_VALUES else s


def is_known_universe(uid: int) -> bool:
    """Return True if uid appears as a universe_id in local tables."""
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return False
    row = DB.execute(
        "SELECT 1 FROM games_cache WHERE universe_id=? "
        "UNION ALL SELECT 1 FROM games_meta WHERE universe_id=? "
        "UNION ALL SELECT 1 FROM leads WHERE universe_id=?",
        (uid, uid, uid),
    ).fetchone()
    if row:
        return True
    try:
        w = DB.execute("SELECT 1 FROM watchlist WHERE universe_id=?", (uid,)).fetchone()
        if w:
            return True
    except Exception:
        pass
    return False


def get_last_viewed_game() -> dict:
    """Return structured info about the last clicked/viewed game on the website."""
    target = (get_setting("last_viewed_game", "") or "").strip()
    raw_meta = get_setting("last_viewed_meta", "") or ""
    meta = {}
    if raw_meta:
        try:
            parsed = json.loads(raw_meta)
            if isinstance(parsed, dict):
                meta = parsed
        except Exception:
            meta = {}

    uid = None
    if target.lower().startswith("u:"):
        try:
            uid = int(target[2:].strip())
        except ValueError:
            uid = None
    elif target.isdigit():
        num = int(target)
        if meta.get("uid") == num or is_known_universe(num):
            uid = num
            target = f"u:{num}"
    elif meta.get("uid") and not target:
        try:
            uid = int(meta["uid"])
            target = f"u:{uid}"
        except (TypeError, ValueError):
            uid = None

    same_uid = uid is not None and meta.get("uid") == uid
    return {
        "target": target,
        "uid": uid,
        "name": _clean_meta_str(meta.get("name")) if (same_uid or uid is None) else "",
        "owner": _clean_meta_str(meta.get("owner")) if (same_uid or uid is None) else "",
        "place_id": meta.get("place_id") if same_uid else None,
        "ccu": meta.get("ccu") if same_uid else None,
        "ts": meta.get("ts") or 0,
    }


def set_last_viewed_game(
    uid: int | str | None = None,
    *,
    game: dict | None = None,
    name: str = "",
    owner: str = "",
    place_id: int | None = None,
    ccu: int | None = None,
    raw_target: str = "",
) -> dict:
    """Persist the most recently clicked/viewed game in settings (canonical u:<uid> format).
    It drives the admins' Discord DM bot, so only admins' clicks move it."""
    import sys
    _pl = sys.modules.get("pipeline")
    _u = _pl.CURRENT_USER.get() if _pl else None
    if _u and _u.get("role") != "admin":
        return {}
    uid_int = None
    if uid is not None and str(uid).strip():
        s_uid = str(uid).strip()
        if s_uid.lower().startswith("u:"):
            s_uid = s_uid[2:].strip()
        try:
            uid_int = int(s_uid)
        except ValueError:
            uid_int = None

    raw = str(raw_target or "").strip()
    if uid_int is None and raw:
        if raw.lower().startswith("u:") and raw[2:].strip().isdigit():
            uid_int = int(raw[2:].strip())
        elif raw.isdigit() and is_known_universe(int(raw)):
            uid_int = int(raw)

    if uid_int is not None:
        prev = get_last_viewed_game()
        prev_same = prev.get("uid") == uid_int
        cached = game if isinstance(game, dict) else (get_game_meta(uid_int) or get_game_cache(uid_int) or {})
        creator = cached.get("creator") or {}
        resolved_name = (
            _clean_meta_str(name)
            or _clean_meta_str(cached.get("name"))
            or (_clean_meta_str(prev.get("name")) if prev_same else "")
        )
        # Preserve an already-resolved individual owner if the new caller only has Group name or empty
        creator_name = _clean_meta_str(creator.get("name"))
        creator_type = creator.get("type")
        prev_owner = _clean_meta_str(prev.get("owner")) if prev_same else ""
        resolved_owner = _clean_meta_str(owner)
        if not resolved_owner:
            if creator_type == "Group" and prev_owner and prev_owner != creator_name:
                resolved_owner = prev_owner
            elif prev_owner and (not creator_name or creator_type == "Group"):
                resolved_owner = prev_owner
            else:
                resolved_owner = creator_name or prev_owner
        resolved_place = (
            place_id
            or cached.get("rootPlaceId")
            or cached.get("placeId")
            or (prev.get("place_id") if prev_same else None)
        )
        resolved_ccu = ccu if ccu is not None else cached.get("playing")
        if resolved_ccu is None:
            resolved_ccu = cached.get("ccu")
        if resolved_ccu is None and prev_same:
            resolved_ccu = prev.get("ccu")

        target = f"u:{uid_int}"
        meta = {
            "target": target,
            "uid": uid_int,
            "name": resolved_name,
            "owner": resolved_owner,
            "place_id": resolved_place,
            "ccu": resolved_ccu,
            "ts": int(time.time()),
        }
        set_setting("last_viewed_game", target)
        set_setting("last_viewed_meta", json.dumps(meta))
        return meta

    if raw:
        meta = {
            "target": raw,
            "uid": None,
            "name": _clean_meta_str(name),
            "owner": _clean_meta_str(owner),
            "place_id": place_id,
            "ccu": ccu,
            "ts": int(time.time()),
        }
        set_setting("last_viewed_game", raw)
        set_setting("last_viewed_meta", json.dumps(meta))
        return meta

    return get_last_viewed_game()


# ---------------- User settings (Settings page) ----------------
def load_user_settings():
    for key in config.SETTINGS:
        raw = get_setting("cfg:" + key)
        if raw is not None:
            try:
                config.apply_setting(key, raw)
            except (ValueError, TypeError):
                pass


def save_user_setting(key: str, raw) -> None:
    if key not in config.SETTINGS:
        raise KeyError(key)
    config.apply_setting(key, raw)          # validates the value
    set_setting("cfg:" + key, "" if raw is None else str(raw))


def user_settings() -> list[dict]:
    out = []
    for key, (typ, label, help_, group) in config.SETTINGS.items():
        out.append({"key": key, "type": typ.__name__, "label": label, "help": help_, "group": group,
                    "value": getattr(config, key), "default": config._DEFAULTS[key]})
    return out


load_user_settings()


# ---------------- Speed: decoded games_meta cached until the table changes ----------------
_get_all_games_meta_uncached = get_all_games_meta
_META_CACHE = {"sig": None, "data": {}}


def get_all_games_meta() -> dict[int, dict]:
    sig = DB.execute("SELECT COUNT(*), MAX(updated_ts) FROM games_meta").fetchone()
    if sig != _META_CACHE["sig"]:
        _META_CACHE["data"] = _get_all_games_meta_uncached()
        _META_CACHE["sig"] = sig
    return _META_CACHE["data"]
