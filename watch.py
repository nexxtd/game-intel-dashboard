"""Watchlist: follow lots of brand-new, still-small games and catch the ones that break out.

* Every game the scanner sees that is young (default < 90 days) and small is added automatically,
  even if it is below your lead floor. That is the "get there before everyone else" pool.
* Every cycle (default 10 min) all watched games are re-fetched in batches of 50 (public Roblox
  endpoint), a snapshot is stored, and growth + AI score are recomputed.
* When a game breaks out, it is added to your outreach queue, you get a Discord ping (if the bot is
  running) and it shows at the top of the Watchlist page.
* Games that go nowhere are dropped so the list stays fresh.
"""
import asyncio
import json
import time
from datetime import datetime, timezone

import config
import db

DB = db.DB
DB.executescript("""
CREATE TABLE IF NOT EXISTS watchlist(
    universe_id INTEGER PRIMARY KEY, name TEXT, place_id INTEGER, creator TEXT,
    added_ts INTEGER, created TEXT, base_ccu INTEGER, base_visits INTEGER,
    last_ccu INTEGER, last_visits INTEGER, peak_ccu INTEGER, last_ts INTEGER,
    growth_24h REAL, ai_score INTEGER, status TEXT DEFAULT 'watching',
    breakout_ts INTEGER, breakout_reason TEXT, seen INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS watch_status ON watchlist(status);
""")
DB.commit()

MAX_AGE_DAYS = 90          # only games younger than this get added
MIN_CCU_TO_ADD = 15        # ignore empty games
MAX_WATCH = 1500           # keep the list big but bounded
CYCLE_S = 600              # re-check every 10 minutes
DROP_AFTER_DAYS = 5        # stop following games that never take off
STATE = {"running": False, "last_ts": 0, "checked": 0, "new_breakouts": 0, "last_error": ""}


def _age(created: str) -> int | None:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(created.replace("Z", "+00:00"))).days
    except Exception:
        return None


def consider(games: list[dict]) -> int:
    """Called with every batch the scanner fetches. Adds young, small, clean games to the watchlist."""
    if not games:
        return 0
    have = DB.execute("SELECT COUNT(*) FROM watchlist WHERE status='watching'").fetchone()[0]
    added = 0
    now = int(time.time())
    for g in games:
        if have + added >= MAX_WATCH:
            break
        uid = g.get("id")
        ccu, visits = g.get("playing") or 0, g.get("visits") or 0
        age = _age(g.get("created") or "")
        if not uid or age is None or age > MAX_AGE_DAYS or ccu < MIN_CCU_TO_ADD or visits > config.MAX_VISITS:
            continue
        if db.get_lead(uid) or db.is_dismissed(uid) or db.is_game_rejected(uid):
            continue
        if config.check_blocked(g.get("name") or "", g.get("description") or "")[0]:
            continue
        cur = DB.execute("INSERT OR IGNORE INTO watchlist(universe_id, name, place_id, creator, added_ts, created, base_ccu, "
                         "base_visits, last_ccu, last_visits, peak_ccu, last_ts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (uid, g.get("name"), g.get("rootPlaceId"), (g.get("creator") or {}).get("name"), now,
                          g.get("created"), ccu, visits, ccu, visits, ccu, now))
        added += cur.rowcount
    if added:
        DB.commit()
    return added


def _growth_24h(uid: int, ccu: int) -> float:
    h = db.history(uid, days=1)
    if len(h) < 2 or not h[0][1]:
        return 0.0
    return (ccu - h[0][1]) / h[0][1]


def _breakout(row: dict, g: dict, gr: float, score: int) -> str | None:
    """Why this game broke out, or None. Needs real momentum, not one noisy reading."""
    ccu, base = g.get("playing") or 0, max(1, row["base_ccu"] or 1)
    visits = g.get("visits") or 0
    per_k = ccu / (visits / 1000) if visits else 0
    if ccu >= 150 and ccu >= 3 * base:
        return f"CCU tripled since we started watching ({base} → {ccu})"
    if ccu >= 100 and gr >= 0.8:
        return f"+{gr:.0%} players in 24h (now {ccu} CCU)"
    if ccu >= config.MIN_CCU and per_k >= 1.0 and (row["last_ccu"] or 0) < config.MIN_CCU:
        return f"Crossed your {config.MIN_CCU} CCU floor with strong stickiness ({per_k:.1f} CCU per 1K visits)"
    if score >= config.HOT_PICK_SCORE and ccu >= 100:
        return f"AI score {score}/100 at {ccu} CCU"
    return None


async def _notify(row: dict, g: dict, reason: str, score: int) -> None:
    try:
        import web
        bot = web.get_bot()
        if not bot or not getattr(bot, "client", None) or not config.SCOUT_CHANNEL_ID:
            return
        import discord_hub   # only people who picked "Watchlist breakouts", in their private thread
        url = f"https://www.roblox.com/games/{g.get('rootPlaceId') or row['place_id']}"
        await discord_hub.deliver(bot.client, "watch", f"📈 **WATCHLIST BREAKOUT**\n"
                                  f"**{g.get('name')}** by {row['creator'] or '?'}: {reason}. AI score {score}/100.\n{url}\n"
                                  f"It's in your outreach queue now. Be first to the owner.")
    except Exception as e:
        print("watch notify error:", e)


async def cycle(rbx) -> dict:
    """Re-check every watched game once."""
    import picker
    if STATE["running"]:
        return STATE
    STATE["running"] = True
    STATE["new_breakouts"] = 0
    try:
        # 1. Discover: pull a fresh rotation of Roblox charts + searches and add the young games
        try:
            known = {r[0] for r in DB.execute("SELECT universe_id FROM watchlist")}
            found = [u for u in await rbx.discover(force=True) if u not in known]
            fresh_new = await rbx.games(found[:300]) if found else []
            db.batch_snapshot([(g["id"], int(time.time()), g.get("playing") or 0, g.get("visits") or 0) for g in fresh_new if g.get("id")])
            STATE["discovered"] = consider(fresh_new)
        except Exception as e:
            print("watch discover error:", e)
        # 2. Re-check everything we follow
        STATE["checked"] = await _check(rbx, "SELECT * FROM watchlist WHERE status='watching'")
        STATE["last_error"] = ""
    except Exception as e:
        STATE["last_error"] = str(e)
        print("watch cycle error:", e)
    finally:
        STATE["running"] = False
        STATE["last_ts"] = int(time.time())
    return STATE


async def _check(rbx, query: str, args: tuple = ()) -> int:
    """Re-fetch the watched games the query selects, record snapshots, and flag breakouts / drops."""
    import picker
    cur = DB.execute(query, args)
    cols = [c[0] for c in cur.description]
    rows = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    ids = list(rows)
    now = int(time.time())
    if not picker.STATE["trained_ts"]:
        picker.train()
    snaps = []
    for i in range(0, len(ids), 300):
        fresh = await rbx.games(ids[i:i + 300])
        chunk_updates = []
        breakouts = []
        for g in fresh:
            uid = g.get("id")
            row = rows.get(uid)
            if not row:
                continue
            ccu, visits = g.get("playing") or 0, g.get("visits") or 0
            snaps.append((uid, now, ccu, visits))
            gr = _growth_24h(uid, ccu)
            score = picker.score(g)["ai_score"]
            peak = max(row["peak_ccu"] or 0, ccu)
            why = _breakout(row, g, gr, score)
            if why:
                DB.execute("UPDATE watchlist SET status='breakout', breakout_ts=?, breakout_reason=?, last_ccu=?, "
                           "last_visits=?, peak_ccu=?, last_ts=?, growth_24h=?, ai_score=?, name=? WHERE universe_id=?",
                           (now, why, ccu, visits, peak, now, gr, score, g.get("name"), uid))
                db.save_games_cache([g])
                db.upsert_lead(uid, g.get("name"), max(score, 60))
                STATE["new_breakouts"] += 1
                breakouts.append((row, g, why, score))
                continue
            stale = now - (row["added_ts"] or now) > DROP_AFTER_DAYS * 86400 and peak <= (row["base_ccu"] or 0) * 1.2
            too_old = (_age(g.get("created") or "") or 0) > MAX_AGE_DAYS + 30
            dead = ccu < 5
            status = "dropped" if (stale or too_old or dead or visits > config.MAX_VISITS) else "watching"
            chunk_updates.append((ccu, visits, peak, now, gr, score, status, g.get("name"), uid))
        if chunk_updates:
            DB.executemany(
                "UPDATE watchlist SET last_ccu=?, last_visits=?, peak_ccu=?, last_ts=?, growth_24h=?, ai_score=?, "
                "status=?, name=? WHERE universe_id=?",
                chunk_updates,
            )
        for row, g, why, score in breakouts:
            await _notify(row, g, why, score)
        await asyncio.sleep(0.5)
    db.batch_snapshot(snaps)
    DB.commit()
    return len(snaps)


async def recheck(rbx, limit: int = 150) -> dict:
    """A slice of the watchlist (the games checked longest ago), small enough to ride along with each
    5-minute scan on Vercel, where the 10-minute loop below never runs: ~1500 games cycle every ~50 min,
    and the scan already finds new young games (sniper calls consider())."""
    if STATE["running"]:
        return STATE
    STATE["running"] = True
    STATE["new_breakouts"] = 0
    try:
        STATE["checked"] = await _check(rbx, "SELECT * FROM watchlist WHERE status='watching' "
                                             "ORDER BY COALESCE(last_ts, 0) ASC LIMIT ?", (int(limit),))
        STATE["last_error"] = ""
    except Exception as e:
        STATE["last_error"] = str(e)
        print("watch recheck error:", e)
    finally:
        STATE["running"] = False
        STATE["last_ts"] = int(time.time())
    return STATE


async def loop(rbx) -> None:
    await asyncio.sleep(30)
    while True:
        await cycle(rbx)
        await asyncio.sleep(CYCLE_S)


def summary(limit: int = 60) -> dict:
    def rows(q, args=()):
        cur = DB.execute(q, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    counts = dict(DB.execute("SELECT status, COUNT(*) FROM watchlist GROUP BY status").fetchall())
    day = int(time.time()) - 86400
    breakouts = rows("SELECT * FROM watchlist WHERE status='breakout' ORDER BY breakout_ts DESC LIMIT 30")
    rising = rows("SELECT * FROM watchlist WHERE status='watching' ORDER BY growth_24h DESC, ai_score DESC LIMIT ?", (limit,))
    newest = rows("SELECT * FROM watchlist WHERE status='watching' ORDER BY added_ts DESC LIMIT 20")
    for r in breakouts + rising + newest:
        h = db.history(r["universe_id"], days=3)
        r["spark"] = [x[1] for x in h][-40:]
        r["age"] = _age(r.get("created") or "")
    return {
        "watching": counts.get("watching", 0), "breakouts_total": counts.get("breakout", 0),
        "dropped": counts.get("dropped", 0),
        "breakouts_24h": DB.execute("SELECT COUNT(*) FROM watchlist WHERE status='breakout' AND breakout_ts>=?", (day,)).fetchone()[0],
        "unseen": DB.execute("SELECT COUNT(*) FROM watchlist WHERE status='breakout' AND seen=0").fetchone()[0],
        "breakouts": breakouts, "rising": rising, "newest": newest,
        "state": dict(STATE), "cycle_min": CYCLE_S // 60, "max_age": MAX_AGE_DAYS,
    }


def mark_seen() -> None:
    DB.execute("UPDATE watchlist SET seen=1 WHERE status='breakout'")
    DB.commit()
