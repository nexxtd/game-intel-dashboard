"""EGM scan results for every AI page on the site, through Turso (table egm_feed).

The EGM scanner (egm_scout.py) checks thousands of Roblox games every run. Besides the Claude AI list
(claude_picks.json) it writes the games it looked at here, so the other AI pages see them too:

- kind 'pool'  : live games that cleared the hard rules. Merged into the sniper pool, so AI Picks ranks
                 them (picker + XGBoost) and Training can ask you to label them.
- kind 'watch' : young games that are close but still too small. Added to the Watchlist.
- kind 'pick'  : games that passed the full elephant + goldfish review (also in claude_picks.json).

Rows are separate from the scout.db copy the PC uploads, so neither side overwrites the other.
Only active when TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are set.
"""
from __future__ import annotations

import json
import time

import cloud_db

KEEP_H = 48            # rows older than this are ignored (numbers go stale)
MERGE_EVERY_S = 600    # how often a running site pulls new rows
_state = {"ready": False, "last_merge": 0.0, "extra": [], "bad": set()}


def _t():
    t = cloud_db.connect()
    if t and not _state["ready"]:
        t.executescript("""
        CREATE TABLE IF NOT EXISTS egm_feed(universe_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, game TEXT NOT NULL,
            votes TEXT, ai INTEGER, xgb INTEGER, ts INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS egm_feed_ts ON egm_feed(ts);
        CREATE TABLE IF NOT EXISTS egm_bad(universe_id INTEGER PRIMARY KEY, why TEXT, ts INTEGER NOT NULL)
        """)
        _state["ready"] = True
    return t


def enabled() -> bool:
    return cloud_db.connect() is not None


def push(rows: list[dict]) -> int:
    """rows: {uid, kind, game, votes, ai, xgb}. A 'pick' is never downgraded by a later 'pool' row."""
    t = _t()
    if not t or not rows:
        return 0
    now = int(time.time())
    sql = ("INSERT INTO egm_feed(universe_id, kind, game, votes, ai, xgb, ts) VALUES(?,?,?,?,?,?,?) "
           "ON CONFLICT(universe_id) DO UPDATE SET game=excluded.game, votes=excluded.votes, ai=excluded.ai, "
           "xgb=excluded.xgb, ts=excluded.ts, "
           "kind=CASE WHEN egm_feed.kind='pick' AND excluded.kind!='pick' THEN 'pick' ELSE excluded.kind END")
    for i in range(0, len(rows), 100):
        t._run([cloud_db.stmt(sql, (r["uid"], r["kind"], json.dumps(r["game"], ensure_ascii=False),
                                    json.dumps(r.get("votes")) if r.get("votes") else None,
                                    r.get("ai"), r.get("xgb"), now)) for r in rows[i:i + 100]])
    t.execute("DELETE FROM egm_feed WHERE ts < ?", (now - 7 * 86400,))
    return len(rows)


def fetch(max_age_h: int = KEEP_H) -> list[dict]:
    t = _t()
    if not t:
        return []
    out = []
    for uid, kind, game, votes, ai, xgb, ts in t.execute(
            "SELECT universe_id, kind, game, votes, ai, xgb, ts FROM egm_feed WHERE ts >= ?",
            (int(time.time()) - max_age_h * 3600,)).fetchall():
        try:
            out.append({"uid": uid, "kind": kind, "game": json.loads(game), "votes": json.loads(votes) if votes else None,
                        "ai": ai, "xgb": xgb, "ts": ts})
        except (TypeError, ValueError):
            continue
    return out


def _refresh_extra() -> None:
    try:
        rows = fetch()
    except Exception as e:  # noqa: BLE001
        print("egm_feed: could not read Turso:", e)
        return
    import config
    import db
    import sniper
    all_fresh = [r["game"] for r in rows if r["kind"] in ("pool", "pick") and r["game"].get("id")]
    all_young = [r["game"] for r in rows if r["kind"] == "watch" and r["game"].get("id")]
    blocked_egm = [
        g["id"]
        for g in (all_fresh + all_young)
        if g.get("id") and config.check_blocked(g.get("name") or "", g.get("description") or "")[0]
    ]
    if blocked_egm:
        try:
            delete(blocked_egm, why="blocked holiday/religious content")
        except Exception:
            pass
    blocked_set = set(blocked_egm)
    fresh = [g for g in all_fresh if g["id"] not in blocked_set]
    young = [g for g in all_young if g["id"] not in blocked_set]
    votes = {r["uid"]: r["votes"] for r in rows if r.get("votes") and r["uid"] not in blocked_set}
    try:
        db.save_games_meta(fresh + young)
        if votes:
            db.save_votes_meta(votes)
        db.save_games_cache(fresh)
    except Exception as e:  # noqa: BLE001
        print("egm_feed: local cache save failed:", e)
    try:
        import watch
        watch.consider(young)
    except Exception as e:  # noqa: BLE001
        print("egm_feed: watchlist add failed:", e)
    try:
        _state["bad"] = bad_uids()
    except Exception as e:  # noqa: BLE001
        print("egm_feed: could not read removed games:", e)
    bad = _state["bad"]
    if bad:
        try:   # remove them from this copy's caches so a restart doesn't bring them back
            ids = list(bad)
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                q = ",".join("?" * len(chunk))
                db.DB.execute(f"DELETE FROM games_cache WHERE universe_id IN ({q})", chunk)
                db.DB.execute(f"DELETE FROM watchlist WHERE universe_id IN ({q}) AND status='watching'", chunk)
            db.DB.commit()
        except Exception as e:  # noqa: BLE001
            print("egm_feed: local purge failed:", e)
    rejected = db.all_rejected_uids() | bad
    _state["extra"] = [g for g in fresh if not sniper.blocked(g, rejected_set=rejected)]
    print(f"egm_feed: {len(_state['extra'])} EGM-scanned games for the pool, {len(young)} young games offered to the watchlist")


def merge_into_pool(games: list[dict], force: bool = False) -> list[dict]:
    """The sniper pool plus the games the EGM scanner found (pulled from Turso every 10 minutes). Also saves
    them to the local caches, so AI Picks and Training keep them, and feeds young ones to the Watchlist."""
    if force or time.time() - _state["last_merge"] >= MERGE_EVERY_S:
        _state["last_merge"] = time.time()
        _refresh_extra()
    bad = _state["bad"]
    if bad:
        games = [g for g in games if g.get("id") not in bad]
    if not _state["extra"]:
        return games
    have = {g.get("id") for g in games}
    add = [g for g in _state["extra"] if g["id"] not in have]
    return games + add if add else games


def drop_local(uids: set[int] | list[int]) -> None:
    """Keep locally evicted games from being re-injected by _state['extra']."""
    uid_set = {int(u) for u in uids if u}
    if not uid_set:
        return
    _state["bad"] |= uid_set
    if _state["extra"]:
        _state["extra"] = [g for g in _state["extra"] if g.get("id") not in uid_set]


def update_local(valid_games: list[dict]) -> None:
    """Refresh matching entries in _state['extra'] when live stats arrive."""
    if not valid_games or not _state["extra"]:
        return
    by_id = {g["id"]: g for g in valid_games if g.get("id")}
    if by_id:
        _state["extra"] = [by_id.get(g.get("id"), g) for g in _state["extra"]]


def delete(uids: list[int], why: str = "") -> int:
    """Remove games EGM rejected or dropped, so no AI page shows them again."""
    t = _t()
    uids = [int(u) for u in uids if u]
    if not t or not uids:
        return 0
    now = int(time.time())
    for i in range(0, len(uids), 200):
        chunk = uids[i:i + 200]
        t.execute(f"DELETE FROM egm_feed WHERE universe_id IN ({','.join('?' * len(chunk))})", tuple(chunk))
        t._run([cloud_db.stmt("INSERT OR REPLACE INTO egm_bad(universe_id, why, ts) VALUES(?, ?, ?)", (u, why, now))
                for u in chunk])
    return len(uids)


def bad_uids() -> set[int]:
    """Games EGM removed (rejected, dropped, handled). Every copy of the site hides these."""
    t = _t()
    if not t:
        return set()
    return {r[0] for r in t.execute("SELECT universe_id FROM egm_bad").fetchall()}


def hidden() -> set[int]:
    """Removed games for pages that don't go through the pool (the Claude AI list). Cached 10 minutes."""
    if time.time() - _state.get("bad_ts", 0) > MERGE_EVERY_S:
        try:
            _state["bad"] = bad_uids()
        except Exception:
            pass
        _state["bad_ts"] = time.time()
    return _state["bad"]
