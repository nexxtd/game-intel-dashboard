"""Ultra-fast, concurrent sniper views. Efficiency = CCU per 1,000 visits."""
import time
import asyncio
from datetime import datetime, timezone
import config
import db

# key: (label, min_ccu, max_ccu, max_visits, min_eff, sort_key, extra_filter)
# Target: 300+ CCU, 100K-1M Visits
VIEWS = {
    "rare":   ("💎 Rare finds (High CCU / Visits)", 300, None, 500_000, 2.0, "eff", None),
    "strong": ("💪 Stronger games (600+ CCU)",      600, None, 999_999, 0.5, "ccu", None),
    "small":  ("🌱 Target range (300-600 CCU)",     300, 599,  999_999, 0.0, "eff", None),
    "main":   ("🎯 Main sniper (300+ CCU)",          300, None, 999_999, 0.0, "eff", None),
    # --- extra views (strictly 100K-1M visits and 300+ CCU) ---
    "fresh":  ("🆕 Brand new (<45 days)",           300, None, 999_999, 0.0, "eff", "fresh"),
    "rising": ("📈 Rising fast (+30% CCU / 24h)",   300, None, 999_999, 0.0, "growth", "rising"),
    "gems":   ("🪙 Mid-size gems (500K–999K visits)", 300, None, 999_999, 0.0, "ccu", "mid"),
}
PRIORITY = ["rare", "rising", "strong", "fresh", "small", "gems", "main"]

def blocked(g, rejected_set=None):
    if isinstance(g, dict):
        name = g.get("name") or ""
        desc = g.get("description") or ""
        uid = g.get("id")
        v = g.get("visits") or 0
        ccu = g.get("playing") or 0
        if v >= 1_000_000 or v < getattr(config, "MIN_VISITS", 100_000):
            return True
        if ccu < getattr(config, "MIN_CCU", 300):
            return True
    else:
        name = str(g or "")
        desc = ""
        uid = None
    is_blk, _ = config.check_blocked(name, desc)
    if is_blk:
        return True
    if uid:
        if rejected_set is not None:
            if uid in rejected_set:
                return True
        elif db.is_game_rejected(uid) or db.is_dismissed(uid):
            return True
    return False


def purge_bad_from_cache():
    """Remove rejected games from memory cache."""
    rejected = db.all_rejected_uids()
    current_games = _cache.get("games") or []
    before = len(current_games)
    clean = [g for g in current_games if not blocked(g, rejected_set=rejected)]
    _cache["games"] = clean
    return before - len(clean)


# Pre-load cache from SQLite immediately on module import (< 3ms), filtering out blocked and rejected
_initial_rejected = db.all_rejected_uids()
_initial_cached = [g for g in db.load_games_cache(min_ccu=config.MIN_CCU, min_visits=config.MIN_VISITS, limit=3000) if not blocked(g, rejected_set=_initial_rejected)]
_cache = {
    "ts": time.time() if _initial_cached else 0,
    "games": _initial_cached,
    "lock": asyncio.Lock(),
    "refreshing": False
}

# Pre-catalog universe IDs already known to have >=1M visits so we never query them again
try:
    _known_big_ids = {r[0] for r in db.DB.execute("SELECT DISTINCT universe_id FROM snapshots WHERE visits >= 1000000").fetchall()}
except Exception:
    _known_big_ids = set()

_evaluated_uids: set[int] = set(_known_big_ids)


def efficiency(g):
    v = g.get("visits") or 0
    return (g.get("playing") or 0) / (v / 1000) if v else 0.0


def age_days(g):
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(g["created"].replace("Z", "+00:00"))).days
    except Exception:
        return 9999


def growth(g):
    """CCU change vs oldest snapshot in the last ~24h."""
    h = db.history(g["id"], days=1)
    if len(h) < 2 or not h[0][1]:
        return 0.0
    return ((g.get("playing") or 0) - h[0][1]) / h[0][1]


async def refresh_pool(rbx, force=False):
    """Fast concurrent scan: Discover Roblox charts + parallel creator crawling, applying AI learning."""
    if _cache["refreshing"] and not force:
        return _cache["games"]
    _cache["refreshing"] = True
    try:
        # Step 1: Fast discover from charts + omni search + previously seen active games
        chart_ids_task = rbx.discover(force=force)
        seen_ids = db.seen_ids(min_ccu=config.MIN_CCU, min_visits=config.MIN_VISITS, days=7, limit=1000)
        chart_ids = await chart_ids_task
        all_ids = set(chart_ids) | set(seen_ids)

        if not all_ids:
            return _cache["games"]

        # Filter out any games already evaluated or known to exceed 1M visits
        fresh_chart = [uid for uid in chart_ids if uid not in _evaluated_uids and not db.is_dismissed(uid)]
        fresh_seen = [uid for uid in seen_ids if uid not in _evaluated_uids and not db.is_dismissed(uid)]

        # If fresh candidates run low in current chart, force a fresh discovery with rotating queries
        if len(fresh_chart) < 40:
            chart_ids = await rbx.discover(force=True)
            fresh_chart = [uid for uid in chart_ids if uid not in _evaluated_uids and not db.is_dismissed(uid)]

        fetch_list = list(dict.fromkeys(fresh_chart + fresh_seen))[:150]
        if not fetch_list:
            fetch_list = [uid for uid in seen_ids if uid not in _evaluated_uids][:100]

        if not fetch_list:
            return _cache["games"]

        # Mark these IDs as evaluated so future iterations advance to next candidate games
        _evaluated_uids.update(fetch_list)

        games = await rbx.games(fetch_list)
        if games:
            _evaluated_uids.update(g["id"] for g in games)

        # Step 2: Concurrently crawl top creator other games (crawl up to 3 promising creators)
        sem = asyncio.Semaphore(1)
        candidates = [
            g for g in sorted(games, key=lambda x: -efficiency(x))
            if g.get("creator", {}).get("id") and not db.creator_crawled(g["creator"]["id"]) and (g.get("playing") or 0) >= 50
        ][:3]

        async def fetch_creator_games(c):
            async with sem:
                await asyncio.sleep(0.2)
                cid, ctype = c["id"], c.get("type", "User")
                try:
                    res = await (rbx.group_games(cid) if ctype == "Group" else rbx.user_games(cid))
                    db.mark_creator(cid)
                    return [og["id"] for og in res if og.get("id")]
                except Exception:
                    return []

        if candidates:
            creators = [g["creator"] for g in candidates]
            crawled_results = await asyncio.gather(*[fetch_creator_games(c) for c in creators], return_exceptions=True)
            new_ids = set()
            for r in crawled_results:
                if isinstance(r, list):
                    for nid in r:
                        if nid not in _evaluated_uids and not db.is_dismissed(nid):
                            new_ids.add(nid)

            if new_ids:
                extra_fetch = list(new_ids)[:50]
                _evaluated_uids.update(extra_fetch)
                extra_games = await rbx.games(extra_fetch)
                games.extend(extra_games)
                if extra_games:
                    _evaluated_uids.update(eg["id"] for eg in extra_games)

        # Record snapshots for ALL fetched games so big games (>=1M visits) are permanently cataloged
        now_ts = int(time.time())
        all_snaps = [(g["id"], now_ts, g.get("playing") or 0, g.get("visits") or 0) for g in games if g.get("id")]
        db.batch_snapshot(all_snaps)

        # Strictly filter out:
        # 1. Any idolatry, crosses, pumpkins, or blocked symbols/words
        # 2. Any games >= 1M visits or < 50 CCU
        # 3. Any games previously marked as Bad Pick by human scout
        rejected_set = db.all_rejected_uids()
        clean_games = [g for g in games if not blocked(g, rejected_set=rejected_set)]

        # Merge with existing cache to continuously accumulate discovery pool
        existing_map = {g["id"]: g for g in (_cache.get("games") or [])}
        for g in clean_games:
            existing_map[g["id"]] = g
        # Keep clean qualifying games sorted by playing
        games = sorted(existing_map.values(), key=lambda x: -(x.get("playing") or 0))[:2000]

        # High-speed batch record seen and persistent cache for clean games
        seen_records = [(g["id"], g.get("playing") or 0, now_ts) for g in clean_games]
        db.batch_mark_seen(seen_records)
        db.save_games_cache(clean_games)

        _cache["games"] = games
        _cache["ts"] = time.time()
        return games
    except Exception as e:
        print("refresh_pool error:", e)
        return _cache["games"]
    finally:
        _cache["refreshing"] = False


async def pool(rbx, max_age=300):
    """Returns games instantly (<1ms). Triggers background refresh if cache is expired or cold."""
    now = time.time()
    # Cache hit in memory: instant return (< 0.1ms)
    if _cache["games"] and (now - _cache["ts"] < max_age):
        return _cache["games"]

    # If memory cache has games, return immediately and refresh in background!
    if _cache["games"]:
        if not _cache["refreshing"]:
            asyncio.create_task(refresh_pool(rbx))
        return _cache["games"]

    # Cold start: try loading from SQLite persistent cache first!
    persisted = db.load_games_cache(min_ccu=config.MIN_CCU, min_visits=config.MIN_VISITS, limit=3000)
    if persisted:
        rejected_set = db.all_rejected_uids()
        _cache["games"] = [g for g in persisted if not blocked(g, rejected_set=rejected_set)]
        _cache["ts"] = now - (max_age / 2)
        if not _cache["refreshing"]:
            asyncio.create_task(refresh_pool(rbx))
        return _cache["games"]

    # If even SQLite had no games (absolute first run ever), do refresh
    return await refresh_pool(rbx)


def apply(view, games):
    _, mn, mx, maxv, mine, key, extra = VIEWS[view]
    rejected_set = db.all_rejected_uids()
    pos_keywords = set(db.learned_positive_keywords())
    out = []
    for g in games:
        ccu = g.get("playing") or 0
        v = g.get("visits") or 0
        if v > config.MAX_VISITS or ccu < mn or (mx and ccu > mx) or v > maxv or blocked(g, rejected_set=rejected_set):
            continue
        if extra == "mid" and (v < 500_000 or v > config.MAX_VISITS):
            continue
        if extra == "fresh" and age_days(g) > 45:
            continue
        gr = growth(g) if extra == "rising" or key == "growth" else 0
        if extra == "rising" and gr < 0.30:
            continue
        e = efficiency(g)
        if e < mine:
            continue
        
        # Calculate AI Learning bonus for games matching approved winner traits
        name_low = (g.get("name") or "").lower()
        bonus = sum(1 for k in pos_keywords if k in name_low and len(k) >= 5) * 0.25
        out.append((g, e, gr, bonus))

    # Sort with learning bonus factored in
    if key == "eff":
        sk = lambda x: -(x[1] + x[3])
    elif key == "ccu":
        sk = lambda x: -(x[0].get("playing") or 0)
    elif key == "growth":
        sk = lambda x: -x[2]
    else:
        sk = lambda x: -x[1]

    out.sort(key=sk)
    # Return (g, e, gr) tuples for backward compatibility
    return [(item[0], item[1], item[2]) for item in out]


def best_view(g, games_by_view):
    for v in PRIORITY:
        if g["id"] in games_by_view.get(v, set()):
            return v
    return None
