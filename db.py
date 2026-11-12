import sqlite3
import time
import re
import json
import os
import shutil

DB_PATH = "scout.db"
if os.environ.get("VERCEL"):
    tmp_db = "/tmp/scout.db"
    try:
        if os.path.exists("scout.db"):
            if not os.path.exists(tmp_db) or os.path.getmtime("scout.db") > os.path.getmtime(tmp_db):
                shutil.copy("scout.db", tmp_db)
            DB_PATH = tmp_db
    except Exception:
        pass

DB = sqlite3.connect(DB_PATH, check_same_thread=False)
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
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS dismissed(universe_id INTEGER PRIMARY KEY, ts INTEGER);
""")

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


def save_games_cache(games):
    now = int(time.time())
    rows = [
        (g["id"], json.dumps(g), g.get("playing") or 0, g.get("visits") or 0, now)
        for g in games if g.get("id")
    ]
    if rows:
        DB.executemany("INSERT OR REPLACE INTO games_cache VALUES(?,?,?,?,?)", rows)
        DB.commit()


def load_games_cache(min_ccu=300, min_visits=100_000, max_visits=999_999, limit=3000):
    rows = DB.execute("SELECT data_json FROM games_cache WHERE ccu>=? AND visits>=? AND visits<=? ORDER BY ccu DESC LIMIT ?", (min_ccu, min_visits, max_visits, limit)).fetchall()
    out = []
    for r in rows:
        try:
            out.append(json.loads(r[0]))
        except Exception:
            pass
    return out


def mark_seen(uid, ccu):
    DB.execute("INSERT OR REPLACE INTO seen VALUES(?,?,?)", (uid, ccu, int(time.time())))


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
          AND (snap.max_v IS NULL OR (snap.max_v < 1000000 AND snap.max_v >= ?))
        ORDER BY s.last_ccu DESC 
        LIMIT ?
        """,
        (min_ccu, since, min_visits, limit)
    )]


def creator_crawled(cid, days=3):
    r = DB.execute("SELECT ts FROM crawled WHERE creator_id=?", (cid,)).fetchone()
    return bool(r and r[0] > time.time() - days * 86400)


def mark_creator(cid):
    DB.execute("INSERT OR REPLACE INTO crawled VALUES(?,?)", (cid, int(time.time())))
    DB.commit()


def add_deal(game, amount, my_cut, user_id, user_name, note):
    DB.execute("INSERT INTO deals(game,amount,my_cut,user_id,user_name,note,ts) VALUES(?,?,?,?,?,?,?)",
               (game, amount, my_cut, user_id, user_name, note, int(time.time())))
    DB.commit()


def deal_totals(user_id=None):
    q = "SELECT COUNT(*), COALESCE(SUM(amount),0), COALESCE(SUM(my_cut),0) FROM deals"
    return DB.execute(q + (" WHERE user_id=?" if user_id else ""), (user_id,) if user_id else ()).fetchone()


def recent_deals(n=15):
    return DB.execute("SELECT id, game, amount, my_cut, user_name, ts FROM deals ORDER BY ts DESC LIMIT ?", (n,)).fetchall()


def delete_deal(deal_id):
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
    now = int(time.time())
    # Guard against inserting or updating leads with >= 1M visits or < 50 CCU
    v_snap = DB.execute("SELECT visits, ccu FROM snapshots WHERE universe_id=? ORDER BY ts DESC LIMIT 1", (uid,)).fetchone()
    if v_snap:
        if (v_snap[0] or 0) >= 1_000_000 or (v_snap[1] or 0) < 50:
            return
    v_cache = DB.execute("SELECT visits, ccu FROM games_cache WHERE universe_id=?", (uid,)).fetchone()
    if v_cache:
        if (v_cache[0] or 0) >= 1_000_000 or (v_cache[1] or 0) < 50:
            return

    if get_lead(uid):
        DB.execute("UPDATE leads SET score=?, updated_ts=?" + (", status=?" if status else "") + " WHERE universe_id=?",
                   (score, now, status, uid) if status else (score, now, uid))
    else:
        DB.execute("INSERT INTO leads(universe_id,name,score,status,posted_ts,updated_ts) VALUES(?,?,?,?,?,?)",
                   (uid, name, score, status or "new", now, now))
    DB.commit()


def set_status(uid, status, notes=""):
    DB.execute("UPDATE leads SET status=?, notes=notes||?, updated_ts=? WHERE universe_id=?",
               (status, (f"\n{notes}" if notes else ""), int(time.time()), uid))
    DB.commit()


def delete_lead(uid: int):
    """Permanently delete lead from pipeline and prevent scanner from re-adding it."""
    DB.execute("DELETE FROM leads WHERE universe_id=?", (uid,))
    DB.execute("INSERT OR REPLACE INTO dismissed VALUES(?, ?)", (uid, int(time.time())))
    DB.commit()


def is_dismissed(uid: int) -> bool:
    if not uid:
        return False
    row = DB.execute("SELECT 1 FROM dismissed WHERE universe_id=?", (uid,)).fetchone()
    return bool(row)


def leads(status=None):
    if status and status not in ("all", "active"):
        return DB.execute("""
            SELECT l.universe_id, l.name, l.score, l.status
            FROM leads l
            WHERE l.status=?
              AND l.universe_id NOT IN (SELECT universe_id FROM snapshots WHERE visits >= 1000000 OR visits < 100000 OR ccu < 300)
              AND l.universe_id NOT IN (SELECT universe_id FROM games_cache WHERE visits >= 1000000 OR visits < 100000 OR ccu < 300)
            ORDER BY l.score DESC, l.updated_ts DESC LIMIT 100
        """, (status,)).fetchall()
    elif status == "all":
        return DB.execute("""
            SELECT l.universe_id, l.name, l.score, l.status
            FROM leads l
            WHERE l.universe_id NOT IN (SELECT universe_id FROM snapshots WHERE visits >= 1000000 OR visits < 100000 OR ccu < 300)
              AND l.universe_id NOT IN (SELECT universe_id FROM games_cache WHERE visits >= 1000000 OR visits < 100000 OR ccu < 300)
            ORDER BY l.score DESC, l.updated_ts DESC LIMIT 100
        """).fetchall()
    else:
        # Main pipeline: DO NOT show contacted, bad games, games >= 1M visits, visits < 100K, or games < 300 CCU!
        # Always show best score first!
        return DB.execute("""
            SELECT l.universe_id, l.name, l.score, l.status
            FROM leads l
            WHERE l.status NOT IN ('contacted', 'bad')
              AND l.universe_id NOT IN (SELECT universe_id FROM snapshots WHERE visits >= 1000000 OR visits < 100000 OR ccu < 300)
              AND l.universe_id NOT IN (SELECT universe_id FROM games_cache WHERE visits >= 1000000 OR visits < 100000 OR ccu < 300)
            ORDER BY l.score DESC, l.updated_ts DESC LIMIT 100
        """).fetchall()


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
    """Return a set of all universe IDs marked as bad in feedback or leads."""
    uids = set()
    for r in DB.execute("SELECT universe_id FROM feedback WHERE verdict='bad'").fetchall():
        if r[0]:
            uids.add(r[0])
    for r in DB.execute("SELECT universe_id FROM leads WHERE status='bad'").fetchall():
        if r[0]:
            uids.add(r[0])
    return uids


def purge_bad_games():
    """Permanently delete all rejected games from games_cache and snapshots."""
    bad_uids = all_rejected_uids()
    if not bad_uids:
        return 0
    count = 0
    for uid in bad_uids:
        cur = DB.execute("DELETE FROM games_cache WHERE universe_id=?", (uid,))
        count += cur.rowcount
        DB.execute("DELETE FROM snapshots WHERE universe_id=?", (uid,))
    DB.commit()
    return count


# ---------------- AI Training & Feedback ----------------
def add_feedback(uid, name, verdict, reason, ccu, visits):
    verdict = verdict.lower().strip()
    if verdict not in ("good", "bad"):
        verdict = "bad"
    DB.execute(
        "INSERT INTO feedback(universe_id, name, verdict, reason, ccu, visits, ts) VALUES(?,?,?,?,?,?,?)",
        (uid, name, verdict, reason, ccu, visits, int(time.time()))
    )
    if verdict == "bad":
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
    """Extract recurring patterns and keywords from good picks to boost promising games."""
    rows = DB.execute("SELECT reason, name FROM feedback WHERE verdict='good' ORDER BY ts DESC LIMIT 150").fetchall()
    keywords = set()
    common_stops = {"the", "a", "an", "is", "of", "and", "in", "to", "for", "with", "game", "this", "good", "pick", "play", "roblox"}
    for reason, name in rows:
        words = re.findall(r"[A-Za-z0-9_]{3,}", (reason or "") + " " + (name or ""))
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

