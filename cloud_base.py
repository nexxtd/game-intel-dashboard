"""scout.db lives in Turso, not in git.

The PC (the copy that scans Roblox) packs a trimmed copy of scout.db every few minutes, gzips it and
stores it in Turso in ~512 KB pieces (tables db_file / db_file_meta). Every new Vercel copy downloads
the newest one into /tmp/scout.db when it starts, then shared.py / cloud_sync.py pull the team's
latest work on top, exactly like they did with the scout.db that used to be committed to git.

Left out of the upload: sign-in sessions, local accounts and secret settings, and snapshot history
older than 14 days (history older than a day is kept at one point per game per hour).

Only active when TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are set. This module must not import db at
the top: db.py imports it while it is still starting.

    python cloud_base.py push     upload now
    python cloud_base.py info     show what Turso holds
"""
import asyncio
import gzip
import hashlib
import os
import sqlite3
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import cloud_db

CHUNK = 512 * 1024
KEEP_DAYS = 14
PUSH_EVERY_S = 15 * 60
_SECRET_SETTINGS = ("%secret%", "%token%", "%password%", "%api_key%", "%apikey%")
_state = {"last_sha": None, "last_push": 0, "last_error": None, "bytes": 0}


def enabled() -> bool:
    return cloud_db.connect() is not None


def _turso():
    t = cloud_db.connect()
    if t:
        t.executescript("""
        CREATE TABLE IF NOT EXISTS db_file(version INTEGER NOT NULL, part INTEGER NOT NULL, data BLOB NOT NULL,
            PRIMARY KEY(version, part));
        CREATE TABLE IF NOT EXISTS db_file_meta(id INTEGER PRIMARY KEY CHECK(id = 1), version INTEGER NOT NULL,
            parts INTEGER NOT NULL, bytes INTEGER NOT NULL, sha TEXT NOT NULL, ts INTEGER NOT NULL)
        """)
    return t


def build(src_path: str | None = None) -> bytes:
    """A gzipped, trimmed copy of scout.db, ready to upload."""
    import db
    tmpdir = tempfile.mkdtemp(prefix="scoutdb-")
    out = os.path.join(tmpdir, "scout.db")
    try:
        if src_path:
            src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
            src.execute("VACUUM INTO ?", (out,))
            src.close()
        else:
            with db.DB._lock:
                db.DB.execute("VACUUM INTO ?", (out,))   # consistent copy, even while the bot writes
        c = sqlite3.connect(out)
        c.isolation_level = None
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("sessions", "users", "auth_meta"):
            if t in tables:
                c.execute(f"DELETE FROM {t}")
        if "settings" in tables:
            c.execute("DELETE FROM settings WHERE " + " OR ".join("lower(key) LIKE ?" for _ in _SECRET_SETTINGS),
                      _SECRET_SETTINGS)
        for t in ("games_meta", "games_cache"):   # fields the app never reads (sourceDescription repeats description)
            if t in tables:
                c.execute(f"UPDATE {t} SET data_json = json_remove(data_json, '$.sourceDescription', '$.sourceName', "
                          "'$.allowedGearCategories', '$.allowedGearGenres') WHERE json_valid(data_json)")
        if "snapshots" in tables:
            now = int(time.time())
            c.execute("DELETE FROM snapshots WHERE ts < ?", (now - KEEP_DAYS * 86400,))
            c.execute("DELETE FROM snapshots WHERE ts < ? AND rowid NOT IN ("
                      "SELECT MAX(rowid) FROM snapshots WHERE ts < ? GROUP BY universe_id, ts / 3600)",
                      (now - 86400, now - 86400))
        c.execute("PRAGMA journal_mode=DELETE")
        c.execute("VACUUM")
        c.close()
        with open(out, "rb") as f:
            return gzip.compress(f.read(), compresslevel=6)
    finally:
        for name in os.listdir(tmpdir):
            try:
                os.remove(os.path.join(tmpdir, name))
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass


def push(src_path: str | None = None, force: bool = False) -> dict:
    """Upload a fresh copy. Skips the upload when nothing changed since the last one."""
    t = _turso()
    if not t:
        return {"ok": False, "error": "Turso is not configured"}
    blob = build(src_path)
    sha = hashlib.sha256(blob).hexdigest()
    if not force and sha == _state["last_sha"]:
        return {"ok": True, "skipped": True, "bytes": len(blob)}
    old = t.execute("SELECT version FROM db_file_meta WHERE id = 1").fetchone()
    version = max(int(time.time() * 1000), (old[0] + 1) if old else 0)
    parts = [blob[i:i + CHUNK] for i in range(0, len(blob), CHUNK)]
    for n, part in enumerate(parts):
        t._run([cloud_db.stmt("INSERT OR REPLACE INTO db_file(version, part, data) VALUES(?, ?, ?)", (version, n, part))])
    t._run([cloud_db.stmt("INSERT INTO db_file_meta(id, version, parts, bytes, sha, ts) VALUES(1, ?, ?, ?, ?, ?) "
                          "ON CONFLICT(id) DO UPDATE SET version=excluded.version, parts=excluded.parts, "
                          "bytes=excluded.bytes, sha=excluded.sha, ts=excluded.ts",
                          (version, len(parts), len(blob), sha, int(time.time())))])
    # Keep the previous copy too, so a server that is halfway through downloading it still finishes
    if old:
        t.execute("DELETE FROM db_file WHERE version < ?", (old[0],))
    _state.update(last_sha=sha, last_push=time.time(), last_error=None, bytes=len(blob))
    return {"ok": True, "version": version, "parts": len(parts), "bytes": len(blob)}


def download(dest: str) -> bool:
    """Write the newest copy from Turso to dest. False (and dest untouched) when there is none or it fails."""
    t = cloud_db.connect()
    if not t:
        return False
    try:
        meta = t.execute("SELECT version, parts, sha FROM db_file_meta WHERE id = 1").fetchone()
        if not meta:
            return False
        version, nparts, sha = meta
        def fetch(start):   # 4 pieces (~2 MB) per HTTP round trip
            res = t._run([cloud_db.stmt("SELECT data FROM db_file WHERE version = ? AND part = ?", (version, n))
                          for n in range(start, min(start + 4, nparts))])
            out = []
            for r in res:
                rows = cloud_db.rows_of(r)
                if not rows:
                    raise RuntimeError("a piece of the database is missing (an upload is probably in progress)")
                out.append(rows[0][0])
            return out

        with ThreadPoolExecutor(max_workers=6) as ex:   # round trips run side by side
            batches = list(ex.map(fetch, range(0, nparts, 4)))
        blob = b"".join(b"".join(b) for b in batches)
        if hashlib.sha256(blob).hexdigest() != sha:
            raise RuntimeError("downloaded database does not match its checksum")
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            f.write(gzip.decompress(blob))
        os.replace(tmp, dest)
        print(f"cloud_base: loaded scout.db from Turso ({len(blob) // 1024} KB packed)")
        return True
    except Exception as e:
        print("cloud_base: could not load scout.db from Turso:", e)
        return False


def info() -> dict:
    t = cloud_db.connect()
    if not t:
        return {"enabled": False}
    try:
        row = _turso().execute("SELECT version, parts, bytes, ts FROM db_file_meta WHERE id = 1").fetchone()
    except Exception as e:
        return {"enabled": True, "error": str(e)}
    if not row:
        return {"enabled": True, "uploaded": False}
    return {"enabled": True, "uploaded": True, "parts": row[1], "kb": row[2] // 1024,
            "age_min": round((time.time() - row[3]) / 60, 1), "last_error": _state["last_error"]}


async def push_loop(first_delay_s: int = 60) -> None:
    """Runs on the PC only: keep Turso's copy at most PUSH_EVERY_S old."""
    if os.environ.get("VERCEL") or not enabled():
        return
    await asyncio.sleep(first_delay_s)
    while True:
        try:
            r = await asyncio.to_thread(push)
            if not r.get("skipped"):
                print(f"cloud_base: uploaded scout.db to Turso ({r.get('bytes', 0) // 1024} KB, {r.get('parts')} pieces)")
        except Exception as e:
            _state["last_error"] = str(e)
            print("cloud_base: upload failed (will retry):", e)
        await asyncio.sleep(PUSH_EVERY_S)


if __name__ == "__main__":
    import sys
    from dotenv import load_dotenv
    load_dotenv()
    if not enabled():
        sys.exit("Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN in .env first.")
    if "push" in sys.argv:
        print(push(force=True))
    print(info())
