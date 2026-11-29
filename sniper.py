"""Ultra-fast, concurrent sniper views. Efficiency = CCU per 1,000 visits."""
import math
import time
import asyncio
from datetime import datetime, timezone
import config
import db

# ---------------- Scan views (editable on the Settings page) ----------------
# Efficiency = CCU per 1,000 total visits (stickiness: session length x return rate).
# "recommended" values come from the research notes in RESEARCH_NOTES below.
VIEW_FIELDS = ("label", "min_ccu", "max_ccu", "min_visits", "max_visits", "min_eff", "min_age", "max_age", "min_growth", "no_slop", "no_egg_ugc_inc", "nite_fit", "sort")
RECOMMENDED_VIEWS = {
    "main":      {"label": "🎯 Main sniper",       "min_ccu": 51,   "max_ccu": None, "min_visits": None,    "max_visits": 999_999, "min_eff": 1.5,  "min_age": None, "max_age": None, "min_growth": None, "no_slop": False, "no_egg_ugc_inc": False, "nite_fit": False, "sort": "best"},
    "increates": {"label": "🏢 Increates",         "min_ccu": None, "max_ccu": None, "min_visits": None,    "max_visits": 999_999, "min_eff": 1.5,  "min_age": 30,   "max_age": None, "min_growth": None, "no_slop": True,  "no_egg_ugc_inc": False, "nite_fit": False, "sort": "increates"},
    "indigo":    {"label": "🟣 Indigo",            "min_ccu": None, "max_ccu": None, "min_visits": None,    "max_visits": 999_999, "min_eff": 1.5,  "min_age": None, "max_age": None, "min_growth": None, "no_slop": False, "no_egg_ugc_inc": True,  "nite_fit": False, "sort": "ccu"},
    "nite":      {"label": "🌙 Nite Studio",       "min_ccu": 10,   "max_ccu": None, "min_visits": 2_500,   "max_visits": 750_000, "min_eff": 1.5,  "min_age": None, "max_age": 120,  "min_growth": None, "no_slop": False, "no_egg_ugc_inc": False, "nite_fit": True,  "sort": "nite"},
    "small":     {"label": "🌱 Small games",       "min_ccu": 51,   "max_ccu": 299,  "min_visits": None,    "max_visits": 250_000, "min_eff": 1.5,  "min_age": None, "max_age": None, "min_growth": None, "no_slop": False, "no_egg_ugc_inc": False, "nite_fit": False, "sort": "eff"},
    "strong":    {"label": "💪 Stronger games",    "min_ccu": 300,  "max_ccu": None, "min_visits": None,    "max_visits": 999_999, "min_eff": 1.5,  "min_age": None, "max_age": None, "min_growth": None, "no_slop": False, "no_egg_ugc_inc": False, "nite_fit": False, "sort": "ccu"},
    "rising":    {"label": "📈 Rising fast",       "min_ccu": 51,   "max_ccu": None, "min_visits": None,    "max_visits": None,    "min_eff": 1.5,  "min_age": None, "max_age": None, "min_growth": 0.30, "no_slop": False, "no_egg_ugc_inc": False, "nite_fit": False, "sort": "growth"},
    "fresh":     {"label": "🆕 Brand new",         "min_ccu": 100,  "max_ccu": None, "min_visits": None,    "max_visits": None,    "min_eff": 1.5,  "min_age": None, "max_age": 45,   "min_growth": None, "no_slop": False, "no_egg_ugc_inc": False, "nite_fit": False, "sort": "eff"},
    "rare":      {"label": "💎 Rare finds",        "min_ccu": 150,  "max_ccu": None, "min_visits": None,    "max_visits": 500_000, "min_eff": 2.0,  "min_age": None, "max_age": None, "min_growth": None, "no_slop": False, "no_egg_ugc_inc": False, "nite_fit": False, "sort": "best"},
    "early":     {"label": "🐣 Early gems",        "min_ccu": 40,   "max_ccu": None, "min_visits": 5_000,   "max_visits": 100_000, "min_eff": 1.5,  "min_age": None, "max_age": None, "min_growth": None, "no_slop": False, "no_egg_ugc_inc": False, "nite_fit": False, "sort": "best"},
    "gems":      {"label": "🪙 Mid-size gems",     "min_ccu": 300,  "max_ccu": None, "min_visits": 500_000, "max_visits": None,    "min_eff": 1.5,  "min_age": None, "max_age": None, "min_growth": None, "no_slop": False, "no_egg_ugc_inc": False, "nite_fit": False, "sort": "ccu"},
}
RESEARCH_NOTES = {
    "main": "Your broad net. 1.5 efficiency = 1,500 CCU per 1M visits so weak/dying ratios are filtered out automatically.",
    "increates": "Increates brief: stable 30+ days old, 1.5+ CCU/1K visits (no bad ratios or CCU floor), fun growing games with slop eggs, hatchers, RNG, brainrot, and steal-a clones filtered out.",
    "indigo": "Indigo brief: healthy active games with 1.5+ CCU/1K visits across any size as long as they are not Egg, UGC, or Incrementals.",
    "nite": "Nite Studio brief (36 acquisitions): 10+ CCU, 2.5K-750K visits, <=120d old, 1.5+ CCU/1K visits, Simulation/casual/job/egg/+1/merge/ragdoll loops ranked by the Nite AI model.",
    "small": "Early finds. At this size efficiency is the strongest public signal of stickiness, so the bar is 1.0 (e.g. 100 CCU at 100K visits).",
    "strong": "Already proven. Sorted by CCU so the biggest live games are on top.",
    "rising": "Short-term CCU acceleration is what trend trackers use to spot breakouts. Needs a few scans of history.",
    "fresh": "Under 45 days old. Young games naturally have high efficiency, so 0.5 keeps it loose.",
    "rare": "Unusually sticky games: 2+ CCU per 1K visits (the guide's 'GOOD new' example is 3.2).",
    "early": "Small new games with a lot of players for their size, like 80 CCU on 20K visits. 1.5 = 1,500 CCU per 1M visits. Reach them before other scouts.",
    "gems": "Bigger games that are still healthy. Only useful if Maximum total visits in Settings allows it.",
}
_saved_views = db.get_setting("views_json")
try:
    import json as _json
    VIEW_RULES = {k: {**RECOMMENDED_VIEWS[k], **_json.loads(_saved_views).get(k, {})} for k in RECOMMENDED_VIEWS} if _saved_views         else {k: dict(v) for k, v in RECOMMENDED_VIEWS.items()}
except Exception:
    VIEW_RULES = {k: dict(v) for k, v in RECOMMENDED_VIEWS.items()}
# One-time switch of Rare/All from the old "eff" default to the new "best" (low visits + high CCU) sort.
if not db.get_setting("views_best_v2"):
    for _k in ("rare", "main"):
        if VIEW_RULES[_k].get("sort") == "eff":
            VIEW_RULES[_k]["sort"] = "best"
    if _saved_views:
        db.set_setting("views_json", _json.dumps(VIEW_RULES))
    db.set_setting("views_best_v2", "1")
if not db.get_setting("views_increates_v3"):
    if "increates" in VIEW_RULES:
        VIEW_RULES["increates"]["min_eff"] = 1.0
        VIEW_RULES["increates"]["min_ccu"] = None
    if _saved_views:
        db.set_setting("views_json", _json.dumps(VIEW_RULES))
    db.set_setting("views_increates_v3", "1")
if not db.get_setting("views_min_eff_15_v1"):
    for _vk in VIEW_RULES:
        VIEW_RULES[_vk]["min_eff"] = max(float(VIEW_RULES[_vk].get("min_eff") or 0), 1.5)
    if _saved_views:
        db.set_setting("views_json", _json.dumps(VIEW_RULES))
    db.set_setting("views_min_eff_15_v1", "1")


SORT_KEYS = ("best", "increates", "nite", "eff", "ccu", "growth", "visits", "visits_asc")


def best_score(ccu: float, visits: float) -> float:
    """Low visits + lots of CCU. CCU counts double so tiny games with a nice ratio don't beat real ones:
    800 CCU / 250K -> 0.40, 100 CCU / 20K -> -0.30, 300 CCU / 1M -> -1.05."""
    return 2 * math.log10(max(ccu, 0) + 1) - math.log10(max(visits, 0) + 1)


def _as_tuple(r):
    # Old tuple shape kept for the Discord bot and older callers: (label, min_ccu, max_ccu, max_visits, min_eff, sort, extra)
    return (r["label"], r["min_ccu"] or 0, r["max_ccu"], r["max_visits"], r["min_eff"] or 0.0, r["sort"], None)


VIEWS = {k: _as_tuple(r) for k, r in VIEW_RULES.items()}


def _num(v, typ):
    if v in (None, "", "null"):
        return None
    return typ(v)


def save_views(new: dict) -> dict:
    """Validate and store edited views, then lower the global CCU floor if a view needs it."""
    import json as _json
    for k, r in new.items():
        if k not in VIEW_RULES:
            continue
        cur = VIEW_RULES[k]
        cur["label"] = str(r.get("label") or cur["label"])[:60]
        for f, typ in (("min_ccu", int), ("max_ccu", int), ("min_visits", int), ("max_visits", int),
                       ("min_eff", float), ("min_age", int), ("max_age", int), ("min_growth", float)):
            if f in r:
                cur[f] = _num(r[f], typ)
        for bf in ("no_slop", "no_egg_ugc_inc", "nite_fit"):
            if bf in r:
                v_b = r[bf]
                cur[bf] = v_b if isinstance(v_b, bool) else str(v_b).strip().lower() in ("1", "true", "yes", "on")
        if r.get("sort") in SORT_KEYS:
            cur["sort"] = r["sort"]
        VIEWS[k] = _as_tuple(cur)
    db.set_setting("views_json", _json.dumps(VIEW_RULES))
    ccus = [r["min_ccu"] for k, r in VIEW_RULES.items() if k not in ("early", "increates", "indigo", "nite") and r.get("min_ccu")]
    floor = min(ccus) if ccus else config.MIN_CCU
    if floor < config.MIN_CCU:
        db.save_user_setting("MIN_CCU", max(1, floor))
    return VIEW_RULES


def clean_view_fields(raw: dict) -> dict:
    """Only the valid fields a scout changed, for their personal copy of a view."""
    out = {}
    if not isinstance(raw, dict):
        return out
    if raw.get("label"):
        out["label"] = str(raw["label"])[:60]
    for f, typ in (("min_ccu", int), ("max_ccu", int), ("min_visits", int), ("max_visits", int),
                   ("min_eff", float), ("min_age", int), ("max_age", int), ("min_growth", float)):
        if f in raw:
            try:
                out[f] = _num(raw[f], typ)
            except (TypeError, ValueError):
                pass
    for bf in ("no_slop", "no_egg_ugc_inc", "nite_fit"):
        if bf in raw:
            v_b = raw[bf]
            out[bf] = v_b if isinstance(v_b, bool) else str(v_b or "").strip().lower() in ("1", "true", "yes", "on")
    if raw.get("sort") in SORT_KEYS:
        out["sort"] = raw["sort"]
    return out


def custom_rule(raw: dict) -> dict:
    """A scout's own filter (sent from their browser). Same fields as the built-in views, validated."""
    r = {**RECOMMENDED_VIEWS["main"], "label": "Custom", "min_ccu": None, "max_visits": None, "min_eff": 1.5, "sort": "best"}
    raw = raw if isinstance(raw, dict) else {}
    r["label"] = str(raw.get("label") or "Custom")[:60]
    for f, typ in (("min_ccu", int), ("max_ccu", int), ("min_visits", int), ("max_visits", int),
                   ("min_eff", float), ("min_age", int), ("max_age", int), ("min_growth", float)):
        if f in raw:
            try:
                r[f] = _num(raw[f], typ)
            except (TypeError, ValueError):
                pass
    for bf in ("no_slop", "no_egg_ugc_inc"):
        v_b = raw.get(bf)
        r[bf] = v_b if isinstance(v_b, bool) else str(v_b or "").strip().lower() in ("1", "true", "yes", "on")
    r["nite_fit"] = False
    if raw.get("sort") in SORT_KEYS:
        r["sort"] = raw["sort"]
    return r


def reset_views() -> dict:
    VIEW_RULES.clear()
    VIEW_RULES.update({k: dict(v) for k, v in RECOMMENDED_VIEWS.items()})
    return save_views({})


PRIORITY = ["rare", "early", "increates", "indigo", "nite", "rising", "strong", "fresh", "small", "gems", "main"]  # first match wins when a scan labels a game

def _early_gem(g) -> bool:
    """Small game that fits the Early gems view (e.g. 80 CCU on 20K visits). These skip the global
    minimum CCU / visits so the view can show them; every other check still applies."""
    r = VIEW_RULES.get("early") or {}
    v, ccu = g.get("visits") or 0, g.get("playing") or 0
    if not v or ccu < (r.get("min_ccu") or 0):
        return False
    if (r.get("min_visits") and v < r["min_visits"]) or (r.get("max_visits") and v > r["max_visits"]):
        return False
    return ccu / (v / 1000) >= (r.get("min_eff") or 0)


def below_floor(g: dict) -> bool:
    """True when a game is below global MIN_CCU / MIN_VISITS and not rescued by Early gems, Increates, Indigo, or Nite Studio."""
    v, ccu = g.get("visits") or 0, g.get("playing") or 0
    if v >= getattr(config, "MIN_VISITS", 100_000) and ccu >= getattr(config, "MIN_CCU", 300):
        return False
    return not (_early_gem(g) or increates_ok(g)[0] or indigo_ok(g) or nite_ok(g))


def blocked(g, rejected_set=None):
    if isinstance(g, dict):
        name = g.get("name") or ""
        desc = g.get("description") or ""
        uid = g.get("id")
        v = g.get("visits") or 0
        ccu = g.get("playing") or 0
        min_eff = float(getattr(config, "MIN_EFF", 1.5) or 0.0)
        if v > config.MAX_VISITS or below_floor(g):
            return True
        if min_eff > 0 and (not v or (ccu / (v / 1000.0)) < min_eff):
            return True
    else:
        name = str(g or "")
        desc = ""
        uid = None
    is_blk, _ = config.check_blocked(name, desc)
    if is_blk:
        return True
    if uid:
        if db.is_dismissed(uid):
            return True
        if rejected_set is not None:
            if uid in rejected_set:
                return True
        elif db.is_game_rejected(uid):
            return True
    return False


POOL_MIN_CCU = 10   # below this a game is treated as dead and leaves the pool


def hard_blocked(g, rejected_set=None) -> bool:
    """Whether a game may sit in the pool at all: content-blocked, rejected/dismissed, over MAX_VISITS or dead.
    The quality floors (MIN_CCU / MIN_VISITS / MIN_EFF) are NOT applied here, only in blocked(), so a
    scout's own Find filter (e.g. 100+ CCU, under 300K visits) sees every game we scanned, not just the
    ones that also pass the lead floors."""
    if isinstance(g, dict) and ((g.get("visits") or 0) > config.MAX_VISITS or (g.get("playing") or 0) < POOL_MIN_CCU):
        return True
    name = g.get("name") or "" if isinstance(g, dict) else str(g or "")
    desc = (g.get("description") or "") if isinstance(g, dict) else ""
    if config.check_blocked(name, desc)[0]:
        return True
    uid = g.get("id") if isinstance(g, dict) else None
    if uid:
        if db.is_dismissed(uid):
            return True
        if rejected_set is not None:
            return uid in rejected_set
        return db.is_game_rejected(uid)
    return False


def purge_bad_from_cache():
    """Remove rejected games from memory cache."""
    rejected = db.all_rejected_uids()
    current_games = _cache.get("games") or []
    before = len(current_games)
    clean = [g for g in current_games if not hard_blocked(g, rejected_set=rejected)]
    _cache["games"] = clean
    return before - len(clean)


_cache = {
    "ts": 0,  # Force background refresh on first request so stale DB snapshots update immediately
    "games": [],
    "lock": asyncio.Lock(),
    "refreshing": False
}

# Pre-catalog universe IDs already known to exceed MAX_VISITS (monotonically growing)
try:
    _known_big_ids = {r[0] for r in db.DB.execute("SELECT DISTINCT universe_id FROM snapshots WHERE visits > ?", (config.MAX_VISITS,)).fetchall()}
except Exception:
    _known_big_ids = set()

# Live progress of a manual scan, read by GET /api/scan/progress (the scan bar in the app)
SCAN_PROGRESS = {"active": False, "pct": 0, "stage": "", "detail": "", "started": 0.0}


def progress(pct: float, stage: str | None = None, detail: str | None = None) -> None:
    """Move the scan bar forward (never backwards) while a manual scan runs."""
    if not SCAN_PROGRESS["active"]:
        return
    SCAN_PROGRESS["pct"] = max(SCAN_PROGRESS["pct"], min(100, int(pct)))
    if stage is not None:
        SCAN_PROGRESS["stage"] = stage
    if detail is not None:
        SCAN_PROGRESS["detail"] = detail


EVALUATED_TTL_S = 180
SCAN_FETCH_CAP = 300    # games looked up per refresh; Roblox's games endpoint allows ~500 universe IDs/min, and Find's
                        # live stats and the game panel need the rest (at 400 a scan tripped 429s for everyone)
_evaluated_ts: dict[int, float] = {}
_evicted_ts: dict[int, float] = {}
_live_ts: dict[int, float] = {}
_live_lock: asyncio.Lock | None = None


def touch_live_games(valid_games: list[dict]) -> None:
    """Propagate freshly fetched live Roblox stats into _cache['games'], SQLite, and EGM overlay."""
    if not valid_games:
        return
    now = time.time()
    rejected_set = db.all_rejected_uids()
    clean = [g for g in valid_games if g.get("id") and not hard_blocked(g, rejected_set=rejected_set)]
    for g in valid_games:
        if g.get("id"):
            _live_ts[g["id"]] = now
    if clean:
        db.save_games_cache(clean)
        existing_map = {g["id"]: g for g in (_cache.get("games") or [])}
        for g in clean:
            existing_map[g["id"]] = g
        _cache["games"] = sorted(existing_map.values(), key=lambda x: -(x.get("playing") or 0))
        try:
            import egm_feed
            egm_feed.update_local(clean)
        except Exception:
            pass


def _evict_disqualified(uids: set[int] | list[int], permanent_ban_uids: set[int] | list[int] | None = None) -> int:
    """Remove games that no longer qualify from in-memory pool, games_cache, and uncontacted leads queue."""
    uid_set = {int(u) for u in uids if u}
    ban_set = {int(u) for u in (permanent_ban_uids or ()) if u}
    if not uid_set:
        return 0
    now = time.time()
    for u in uid_set:
        _evicted_ts[u] = now   # so an older shared scan row (scan_share) can't bring it straight back
    if _cache.get("games"):
        _cache["games"] = [g for g in _cache["games"] if g.get("id") not in uid_set]
    try:
        import egm_feed
        egm_feed.drop_local(uid_set)
    except Exception:
        pass
    removed = 0
    if ban_set:
        db._ban_blocked_uids(ban_set)
    for uid in uid_set - ban_set:
        cur = db.DB.execute("DELETE FROM games_cache WHERE universe_id=?", (uid,))
        removed += cur.rowcount or 0
        # Also remove from leads if it hasn't been contacted/claimed yet (status == 'new')
        db.DB.execute("DELETE FROM leads WHERE universe_id=? AND status='new'", (uid,))
    db.DB.commit()
    return removed + len(ban_set)


async def sync_live_games(rbx, uids: list[int], max_age: float = 45.0) -> dict[int, dict]:
    """Fetch live CCU/visits from Roblox for `uids` older than `max_age` seconds (1 batch of 50 per call
    so it finishes in ~120ms and never triggers Roblox 429 rate limits).
    Updates live stats in memory + SQLite, and immediately removes any game that dropped
    below the CCU floor, exceeded MAX_VISITS, or was deleted/blocked."""
    global _live_lock
    if _live_lock is None:
        _live_lock = asyncio.Lock()
    now = time.time()
    clean_uids = list(dict.fromkeys(int(u) for u in uids if u))
    if not clean_uids:
        return {}
    stale = [u for u in clean_uids if (now - _live_ts.get(u, 0.0)) >= max_age][:50]
    if stale:
        async with _live_lock:
            now = time.time()
            stale = [u for u in clean_uids if (now - _live_ts.get(u, 0.0)) >= max_age][:50]
            if stale:
                live_list = await rbx.games(stale, live_only=True)
                # Cool down every attempted ID to avoid hammering Roblox or starving
                # later IDs if one game consistently has no live response.
                for u in stale:
                    _live_ts[u] = now
                # A partial Roblox response must not be interpreted as zero CCU/visits.
                # Only complete live records are safe to use for eviction decisions.
                live_list = [g for g in live_list if g.get("id") and g.get("playing") is not None
                             and g.get("visits") is not None]
                if live_list:
                    now_ts = int(now)
                    db.save_games_meta(live_list)
                    snaps = [(g["id"], now_ts, g.get("playing") or 0, g.get("visits") or 0) for g in live_list if g.get("id")]
                    db.batch_snapshot(snaps)
                    rejected_set = db.all_rejected_uids()
                    valid_games = []
                    bad_uids = set()
                    content_ban_uids = set()
                    for g in live_list:
                        gid = g.get("id")
                        if not gid:
                            continue
                        _live_ts[gid] = now
                        if (g.get("visits") or 0) > config.MAX_VISITS:
                            _known_big_ids.add(gid)
                        if config.check_blocked(g.get("name") or "", g.get("description") or "")[0]:
                            bad_uids.add(gid)
                            content_ban_uids.add(gid)
                        elif hard_blocked(g, rejected_set=rejected_set):
                            bad_uids.add(gid)
                        else:
                            valid_games.append(g)
                    # Any game that failed blocked() (dead CCU, >1M visits, rejected, holiday/religious) is evicted immediately
                    if bad_uids:
                        _evict_disqualified(bad_uids, permanent_ban_uids=content_ban_uids)
                    if valid_games:
                        touch_live_games(valid_games)
    pool_map = {g["id"]: g for g in (_cache.get("games") or [])}
    out = {}
    for u in clean_uids:
        g = pool_map.get(u) or db.get_game_cache(u)
        if g:
            out[u] = g
    return out


def _mark_evaluated(uids, now: float | None = None):
    ts = now if now is not None else time.time()
    for uid in uids:
        if uid:
            _evaluated_ts[int(uid)] = ts


def _is_skip_uid(uid: int, now: float | None = None) -> bool:
    if not uid or uid in _known_big_ids or db.is_dismissed(uid):
        return True
    ts = _evaluated_ts.get(uid)
    if ts is None:
        return False
    return ((now if now is not None else time.time()) - ts) < EVALUATED_TTL_S


import re as _re

_EGG_TITLE_RE = _re.compile(r"(\beggs?\b|\bhatch(?:er|ers|ing|ed)?\b|🥚|🐣)", _re.I)
_EGG_DESC_RE = _re.compile(
    r"(\b(?:hatch(?:ing|er|ers)?|open(?:ing)?|buy(?:ing)?|find(?:ing)?|collect(?:ing)?|steal(?:ing)?|grow(?:ing)?)\s+(?:\w+\s+){0,2}eggs?\b|"
    r"\b(?:rare|secret|mythic|legendary|golden|pet|lucky|dream)\s+eggs?\b|"
    r"\bhatch(?:ing|er|ers)?\s+(?:\w+\s+){0,2}(?:pets?|chickens?|dragons?|monsters?|titans?|snakes?)\b|"
    r"\begg\s+(?:hunt|hatch|hatcher|hatching|sim|simulator|roll|incremental)\b)",
    _re.I,
)
_SLOP_TITLE_RE = _re.compile(
    r"(\bsteal\s+(?:a|an|the|my|your)\b|"
    r"\b(?:brainrot|brain\s+rot|skibidi|obunga|tung\s+tung|tralalero)\b|"
    r"\b(?:rng|gacha)\b|\bspin\s+(?:a|an|the|to|for)\b|\broll\s+(?:for|to\s+be)\b|"
    r"\bclicker\b|\btap(?:ping)?\s+sim(?:ulator)?\b|\bpets?\s+sim(?:ulator)?\b|"
    r"\+1\s+\w+\s+(?:every|per|each)\b|\bevery\s+(?:second|step)\b|^\s*(?:\[[^\]]*\]\s*)*\+1\b|"
    r"\bmodded\b|\[mod\]|\bfree\s+admin\b|\buncopylocked\b|\bragdoll\s+engine\b)",
    _re.I,
)
_SLOP_DESC_RE = _re.compile(r"\b(?:brainrot|brain\s+rot|steal\s+a\s+pet)\b", _re.I)
_UGC_RE = _re.compile(
    r"(\bugc\b|\bfree\s+limiteds?\b|\blimited\s+ugc\b|\bugc\s+(?:items?|limiteds?|obby|game|spin|afk)\b|"
    r"\bcatalog\s+avatar\b|\bavatar\s+(?:creator|editor)\b|\boutfit\s+(?:loader|creator|ideas)\b|"
    r"\bdonations?\s+(?:game|booth|pls)\b|\bpls\s+donate\b|\bjust\s+donate\b)",
    _re.I,
)
_INC_RE = _re.compile(r"(\bincrementals?\b|\bupgrade\s+tree\b|\bprestige\s+tree\b|\bbutton\s+sim(?:ulator)?\b)", _re.I)


def _egg_match(name: str, desc: str) -> str | None:
    m = _EGG_TITLE_RE.search(name)
    if m:
        return f"egg title: {m.group(0)}"
    if "🥚" in desc[:220] or "🐣" in desc[:220]:
        return "egg opening description"
    md = _EGG_DESC_RE.search(desc)
    return f"egg description: {md.group(0)}" if md else None


def is_slop(g: dict | str) -> tuple[bool, str | None]:
    """Detect egg hatchers, pet/RNG/brainrot/steal-a slop clones, and uncopylocked kits."""
    if isinstance(g, dict):
        name = str(g.get("name") or "")
        desc = str(g.get("description") or "")
        if g.get("copyingAllowed"):
            return True, "uncopylocked clone"
    else:
        name, desc = str(g or ""), ""
    egg = _egg_match(name, desc)
    if egg:
        return True, egg
    m = _SLOP_TITLE_RE.search(name)
    if m:
        return True, f"slop title: {m.group(0)}"
    md = _SLOP_DESC_RE.search(desc)
    if md:
        return True, f"slop description: {md.group(0)}"
    return False, None


def is_indigo_excluded(g: dict | str) -> tuple[bool, str | None]:
    """Exclude Egg, UGC, and Incremental games per Indigo's requirement."""
    if isinstance(g, dict):
        name = str(g.get("name") or "")
        desc = str(g.get("description") or "")
        genre = str(g.get("genre_l1") or g.get("genre") or "").lower()
    else:
        name, desc, genre = str(g or ""), "", ""
    egg = _egg_match(name, desc)
    if egg:
        return True, f"Excluded for Indigo (Egg): {egg}"
    txt = f"{name} {desc}"
    if genre == "shopping" or _UGC_RE.search(txt):
        return True, "Excluded for Indigo (UGC)"
    if _INC_RE.search(txt):
        return True, "Excluded for Indigo (Incremental)"
    return False, None


def indigo_ok(g: dict) -> bool:
    """Filter for Indigo brief: active healthy-ratio game that is not Egg, UGC, or Incrementals."""
    r = VIEW_RULES.get("indigo") or RECOMMENDED_VIEWS["indigo"]
    ccu = g.get("playing") or 0
    v = g.get("visits") or 0
    if v > config.MAX_VISITS or ccu < (r.get("min_ccu") or 1):
        return False
    if r.get("max_visits") and v > r["max_visits"]:
        return False
    if bad_ratio(ccu, v, max(float(r.get("min_eff") or 0), float(getattr(config, "MIN_EFF", 1.5) or 0))):
        return False
    if r.get("no_egg_ugc_inc", True) and is_indigo_excluded(g)[0]:
        return False
    return True


def nite_ok(g: dict) -> bool:
    """Filter for Nite Studio: 10+ CCU, 2.5K-750K visits, <=120d old, >=1.5 eff, Nite AI fit >= 45."""
    r = VIEW_RULES.get("nite") or RECOMMENDED_VIEWS["nite"]
    ccu = g.get("playing") or 0
    v = g.get("visits") or 0
    if v > config.MAX_VISITS or ccu < (r.get("min_ccu") or 10):
        return False
    if (r.get("min_visits") and v < r["min_visits"]) or (r.get("max_visits") and v > r["max_visits"]):
        return False
    max_age = r.get("max_age")
    if max_age:
        age = created_age_days(g)
        if age is None or age > max_age:
            return False
    mine = max(float(r.get("min_eff") or 0), float(getattr(config, "MIN_EFF", 1.5) or 0))
    if bad_ratio(ccu, v, mine):
        return False
    if r.get("nite_fit", True):
        try:
            import nite_model
            if nite_model.is_nite_excluded(g)[0]:
                return False
            if nite_model.score(g)["ai_score"] < 45:
                return False
        except Exception:
            pass
    return True


def efficiency(g):
    v = g.get("visits") or 0
    return (g.get("playing") or 0) / (v / 1000) if v else 0.0


def created_age_days(g) -> int | None:
    cr = g.get("created") if isinstance(g, dict) else None
    if not cr:
        return None
    try:
        return max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(str(cr).replace("Z", "+00:00"))).days)
    except Exception:
        return None


def age_days(g):
    d = created_age_days(g)
    return d if d is not None else 9999


def growth(g):
    """CCU change vs oldest snapshot in the last ~24h."""
    h = db.history(g["id"], days=1)
    if len(h) < 2 or not h[0][1]:
        return 0.0
    return ((g.get("playing") or 0) - h[0][1]) / h[0][1]


def _stability_and_trend(g: dict, uid: int | None = None) -> tuple[bool, float]:
    """Check whether snapshot history shows steady/growing CCU (not spiked-and-died or collapsing)."""
    gid = uid or g.get("id")
    ccu = g.get("playing") or 0
    gr = growth(g) if gid else 0.0
    if not gid:
        return True, gr
    h14 = db.history(gid, days=14)
    if not gr and len(h14) >= 2 and h14[0][1]:
        half = max(1, len(h14) // 2)
        base = sorted(x[1] for x in h14[:half])[half // 2]
        if base > 0:
            gr = (ccu - base) / base
    if len(h14) >= 4 and (h14[-1][0] - h14[0][0]) >= 12 * 3600:
        half = len(h14) // 2
        first_avg = sum(x[1] for x in h14[:half]) / half
        recent_avg = sum(x[1] for x in h14[half:]) / (len(h14) - half)
        peak = max(x[1] for x in h14)
        if peak > 3 * max(recent_avg, 1):
            return False, gr
        if first_avg > 0 and (recent_avg - first_avg) / first_avg < -0.30:
            return False, gr
    return True, gr


def like_ratio_of(uid: int | None) -> float | None:
    if not uid:
        return None
    vm = db.get_votes_meta(int(uid))
    if not vm:
        return None
    up, dn = vm.get("upVotes") or 0, vm.get("downVotes") or 0
    return (up / (up + dn)) if (up + dn) >= 20 else None


def bad_ratio(ccu: int, visits: int, min_eff: float = 1.5) -> bool:
    """True when CCU/visits is below min_eff (global MIN_EFF=1.5 = 1.5K CCU/1M) or golden-ratio dead floor."""
    floor = max(float(min_eff or 0), float(getattr(config, "MIN_EFF", 1.5) or 0))
    if not visits or (ccu / (visits / 1000.0)) < floor:
        return True
    import scoring
    return bool(scoring.dead_check(ccu, visits))


def increates_ok(g: dict, require_snapshots: bool = False) -> tuple[bool, float]:
    """Filter for Increates brief: 30+ days old, >=1.5 CCU/1K ratio (no 300 CCU floor), no slop/eggs."""
    r = VIEW_RULES.get("increates") or RECOMMENDED_VIEWS["increates"]
    ccu = g.get("playing") or 0
    v = g.get("visits") or 0
    if v > config.MAX_VISITS or ccu < (r.get("min_ccu") or 1):
        return False, 0.0
    if r.get("max_visits") and v > r["max_visits"]:
        return False, 0.0
    if bad_ratio(ccu, v, max(float(r.get("min_eff") or 0), float(getattr(config, "MIN_EFF", 1.5) or 0))):
        return False, 0.0
    age = created_age_days(g)
    need_age = r.get("min_age") or 30
    if age is None or age < need_age:
        return False, 0.0
    if r.get("no_slop", True) and is_slop(g)[0]:
        return False, 0.0
    if require_snapshots:
        return _stability_and_trend(g)
    return True, 0.0


# Pre-load cache from SQLite after all helpers above are defined (< 3ms)
_initial_rejected = db.all_rejected_uids()
_cache["games"] = [
    g for g in db.load_games_cache(min_ccu=1, min_visits=1_000, limit=8000)
    if not hard_blocked(g, rejected_set=_initial_rejected)
]


async def refresh_pool(rbx, force=False):
    """Fast concurrent scan: Discover Roblox charts + parallel creator crawling, applying AI learning."""
    if _cache["refreshing"] and not force:
        return _cache["games"]
    _cache["refreshing"] = True
    try:
        now = time.time()
        # Games other copies of the site already found to be over MAX_VISITS: skip them (shared via Turso)
        try:
            import scan_share
            _known_big_ids.update(await asyncio.to_thread(scan_share.load_big))
        except Exception as e:
            print("scan_share load_big error:", e)
        # Step 1: charts + omni search and the small-game hunt (deeper search pages + up-and-coming), side by side
        progress(6, "Searching Roblox charts and hunting small new games", "Trending sorts plus rotating search terms")
        seen_ids = db.seen_ids(min_ccu=config.MIN_CCU, min_visits=config.MIN_VISITS, days=7, limit=1000)
        chart_res, small_res = await asyncio.gather(rbx.discover(force=force), rbx.discover_small(force=force),
                                                    return_exceptions=True)
        chart_ids = chart_res if isinstance(chart_res, list) else []
        if not isinstance(small_res, list):
            print("discover_small error:", small_res)
        small_ids = small_res if isinstance(small_res, list) else []
        small_seen = db.seen_ids(min_ccu=10, min_visits=2_500, days=3, limit=400)
        all_ids = set(chart_ids) | set(seen_ids) | set(small_ids) | set(small_seen)

        if not all_ids:
            return _cache["games"]

        # Skip games evaluated within last 4h, dismissed, or permanently over MAX_VISITS
        fresh_chart = [uid for uid in chart_ids if not _is_skip_uid(uid, now)]
        fresh_seen = [uid for uid in seen_ids if not _is_skip_uid(uid, now)]

        # If fresh candidates run low in current sweep, force a fresh rotating discovery batch
        if len(fresh_chart) < 50:
            chart_ids = await rbx.discover(force=True)
            fresh_chart = [uid for uid in chart_ids if not _is_skip_uid(uid, now)]

        # Small-game hunt first (that's where the leads are; chart sorts are mostly 1M+ visit games),
        # then search/chart results, then re-checks. games() used to cap this at 300, dropping most of it.
        fresh_small = [uid for uid in dict.fromkeys(small_ids + small_seen) if not _is_skip_uid(uid, now)]
        # Never-checked first, then least recently checked, so each refresh covers new ground instead of
        # re-checking the same top of the list (sorted() is stable, so priority order holds among ties)
        # Small games first: measured 8% of them pass the filters vs 2% of chart games (86% of those are 1M+).
        cand = list(dict.fromkeys(fresh_small + fresh_chart + fresh_seen))
        # Search results carry live player counts: skip dead games, check 10-3000 CCU games first (where
        # small-but-alive games are), unknown next, and 3000+ CCU last (those are nearly always 1M+ visits)
        sccu = getattr(type(rbx), "search_ccu", {}) or {}
        cand = [u for u in cand if sccu.get(u, POOL_MIN_CCU) >= POOL_MIN_CCU]
        def _bucket(u):
            pc = sccu.get(u)
            return 1 if pc is None else (0 if pc <= 3000 else 2)
        cand.sort(key=lambda u: (_bucket(u), _evaluated_ts.get(u, 0.0)))
        fetch_list = cand[:SCAN_FETCH_CAP]
        if not fetch_list:
            # Recycle oldest seen candidates after 4h TTL
            stale_seen = sorted((uid for uid in seen_ids if uid not in _known_big_ids and not db.is_dismissed(uid)),
                                key=lambda u: _evaluated_ts.get(u, 0.0))
            fetch_list = stale_seen[:120]

        if not fetch_list:
            return _cache["games"]

        _mark_evaluated(fetch_list, now)

        progress(40, "Looking up live player counts", f"{len(fetch_list):,} games to check (of {len(all_ids):,} found)")
        games = await rbx.games(fetch_list, cap=SCAN_FETCH_CAP)
        if games:
            _mark_evaluated([g["id"] for g in games if g.get("id")], now)
            new_big = [g["id"] for g in games if (g.get("visits") or 0) > config.MAX_VISITS and g.get("id")
                       and g["id"] not in _known_big_ids]
            _known_big_ids.update(new_big)
            if new_big:
                try:
                    import scan_share
                    await asyncio.to_thread(scan_share.push_big, new_big)
                except Exception as e:
                    print("scan_share push_big error:", e)

        progress(62, "Checking creators' other games", f"Live stats in for {len(games):,} games")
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
                        if not _is_skip_uid(nid, now):
                            new_ids.add(nid)

            if new_ids:
                extra_fetch = list(new_ids)[:50]
                _mark_evaluated(extra_fetch, now)
                extra_games = await rbx.games(extra_fetch)
                games.extend(extra_games)
                if extra_games:
                    _mark_evaluated([eg["id"] for eg in extra_games if eg.get("id")], now)

        # Record snapshots & preserve metadata for ALL fetched games cleanly
        now_ts = int(time.time())
        if games:
            db.save_games_meta(games)
        all_snaps = [(g["id"], now_ts, g.get("playing") or 0, g.get("visits") or 0) for g in games if g.get("id")]
        db.batch_snapshot(all_snaps)

        # Strictly filter out:
        # 1. Any idolatry, crosses, pumpkins, or blocked symbols/words
        # 2. Any games >= 1M visits or < 50 CCU
        # 3. Any games previously marked as Bad Pick by human scout
        progress(72, "Filtering out dead, too-big and blocked games", "")
        rejected_set = db.all_rejected_uids()
        clean_games = []
        disqualified_ids = set()
        for g in games:
            gid = g.get("id")
            if not gid:
                continue
            _live_ts[gid] = now
            if hard_blocked(g, rejected_set=rejected_set):
                disqualified_ids.add(gid)
            else:
                clean_games.append(g)

        if disqualified_ids:
            _evict_disqualified(disqualified_ids)

        # Young games below the lead floor go to the watchlist so they're tracked until they break out
        try:
            import watch
            watch.consider(games)
        except Exception as e:
            print("watch consider error:", e)

        # Merge with existing cache, removing any game that was disqualified or rejected
        existing_map = {
            g["id"]: g
            for g in (_cache.get("games") or [])
            if g.get("id") not in disqualified_ids and not hard_blocked(g, rejected_set=rejected_set)
        }
        for g in clean_games:
            existing_map[g["id"]] = g
        # Keep clean qualifying games sorted by playing
        ranked = sorted(existing_map.values(), key=lambda x: -(x.get("playing") or 0))
        games = ranked[:6000]
        # Keep small sticky games too, or the CCU cap above pushes early gems / Increates / Indigo / Nite picks out
        kept = {g["id"] for g in games}
        games += [g for g in ranked[6000:] if (_early_gem(g) or increates_ok(g)[0] or indigo_ok(g) or nite_ok(g)) and g["id"] not in kept][:600]

        # High-speed batch record seen and persistent cache for clean games
        seen_records = [(g["id"], g.get("playing") or 0, now_ts) for g in clean_games]
        db.batch_mark_seen(seen_records)
        db.save_games_cache(clean_games)
        try:   # every other copy of the site (every user) gets these on its next Find load
            import scan_share
            await asyncio.to_thread(scan_share.push_games, clean_games)
        except Exception as e:
            print("scan_share push_games error:", e)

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
    persisted = db.load_games_cache(min_ccu=1, min_visits=1_000, limit=8000)
    if persisted:
        rejected_set = db.all_rejected_uids()
        _cache["games"] = [g for g in persisted if not hard_blocked(g, rejected_set=rejected_set)]
        _cache["ts"] = now - (max_age / 2)
        if not _cache["refreshing"]:
            asyncio.create_task(refresh_pool(rbx))
        return _cache["games"]

    # If even SQLite had no games (absolute first run ever), do refresh
    return await refresh_pool(rbx)


def apply(view, games, sort: str | None = None, rule: dict | None = None, floors: bool = True):
    """floors=False (a scout's own Find filter): only the rule's own limits, not the global lead floors."""
    r = rule if rule is not None else VIEW_RULES[view]
    _blk = blocked if floors else hard_blocked
    mn, mx = r["min_ccu"] or 0, r["max_ccu"]
    minv, maxv = r["min_visits"], r["max_visits"]
    mine, min_age, max_age, min_gr = r["min_eff"] or 0.0, r.get("min_age"), r["max_age"], r["min_growth"]
    no_slop, no_indigo, nite_fit = bool(r.get("no_slop")), bool(r.get("no_egg_ugc_inc")), bool(r.get("nite_fit"))
    key = sort if sort in SORT_KEYS else r["sort"]
    need_stable = (view == "increates" or key == "increates" or min_age is not None)
    rejected_set = db.all_rejected_uids()
    try:
        import picker
        picker.ensure_trained()
    except Exception:
        picker = None
    if nite_fit or key == "nite":
        try:
            import nite_model
            nite_model.ensure_trained()
        except Exception:
            nite_model = None
    else:
        nite_model = None

    out = []
    for g in games:
        ccu = g.get("playing") or 0
        v = g.get("visits") or 0
        if v > config.MAX_VISITS or ccu < mn or (mx and ccu > mx) or (maxv and v > maxv) or (minv and v < minv):
            continue
        if _blk(g, rejected_set=rejected_set):
            continue
        age = created_age_days(g)
        if min_age is not None and (age is None or age < min_age):
            continue
        if max_age and (age if age is not None else 9999) > max_age:
            continue
        if no_slop and is_slop(g)[0]:
            continue
        if no_indigo and is_indigo_excluded(g)[0]:
            continue
        nite_sc = None
        if nite_model is not None:
            if nite_fit and nite_model.is_nite_excluded(g)[0]:
                continue
            nite_sc = nite_model.score(g)["ai_score"]
            if nite_fit and nite_sc < 45:
                continue
        e = efficiency(g)
        if e < mine:
            continue
        if (view in ("increates", "indigo", "nite") or key == "increates") and bad_ratio(ccu, v, mine):
            continue
        if need_stable:
            stable, gr = _stability_and_trend(g)
            if not stable:
                continue
        else:
            gr = growth(g) if (min_gr is not None or key == "growth") else 0
        if min_gr is not None and gr < min_gr:
            continue
        # Rank boost from trained ML picker instead of noisy keyword substrings
        bonus = 0.0
        if picker is not None:
            try:
                ai_sc = picker.score(g).get("ai_score", 50)
                bonus = ((ai_sc - 50) / 50.0) * 1.5
            except Exception:
                pass
        inc_sc = 0.0
        if key == "increates":
            lr = like_ratio_of(g.get("id"))
            inc_sc = (
                best_score(ccu, v)
                + max(-0.5, min(1.0, gr)) * 1.2
                + (((lr - 0.70) * 1.5) if lr is not None else 0.0)
                + bonus * 0.25
                + min(age or 30, 90) / 180.0
            )
        nite_rank_sc = 0.0
        if key == "nite":
            ai_part = (nite_sc if nite_sc is not None else 50) / 100.0
            nite_rank_sc = ai_part * 3.0 + best_score(ccu, v) * 0.45 + min(1.5, math.log1p(e)) * 0.35
        out.append((g, e, gr, bonus, inc_sc, nite_rank_sc))

    if key == "best":
        sk = lambda x: -(best_score(x[0].get("playing") or 0, x[0].get("visits") or 0) + x[3] * 0.1)
    elif key == "increates":
        sk = lambda x: -x[4]
    elif key == "nite":
        sk = lambda x: -x[5]
    elif key == "eff":
        sk = lambda x: -(x[1] + x[3])
    elif key == "ccu":
        sk = lambda x: (-(x[0].get("playing") or 0), -(x[1] + x[3]))
    elif key == "growth":
        sk = lambda x: (-x[2], -(x[0].get("playing") or 0))
    elif key == "visits":
        sk = lambda x: (-(x[0].get("visits") or 0), -(x[0].get("playing") or 0))
    elif key == "visits_asc":
        sk = lambda x: ((x[0].get("visits") or 0), -(x[0].get("playing") or 0))
    else:
        sk = lambda x: -x[1]
    out.sort(key=sk)
    return [(item[0], item[1], item[2]) for item in out]


def best_view(g, games_by_view):
    for v in PRIORITY:
        if g["id"] in games_by_view.get(v, set()):
            return v
    return None


# ---------------- EGM scanner results (egm_feed.py, through Turso) ----------------
_pool_without_egm = pool


def _merge_shared_scans() -> None:
    """Fold games other copies of the site scanned (scan_share, through Turso) into this copy's cache."""
    try:
        import scan_share
        got = scan_share.pull_games()
    except Exception as e:  # noqa: BLE001
        print("scan_share pull error:", e)
        return
    if not got:
        return
    rejected_set = db.all_rejected_uids()
    by_id = {g["id"]: g for g in (_cache.get("games") or []) if g.get("id")}
    added = 0
    for g, ts in got:
        gid = g.get("id")
        if not gid or _evicted_ts.get(gid, 0) >= ts or hard_blocked(g, rejected_set=rejected_set):
            continue
        if gid not in by_id:
            added += 1
        by_id[gid] = g   # newer stats win: rows come oldest first
    if added or got:
        _cache["games"] = sorted(by_id.values(), key=lambda x: -(x.get("playing") or 0))


async def pool(rbx, max_age=300):
    """The sniper pool plus the games the EGM scanner checked, so AI Picks and Training rank them too."""
    await asyncio.to_thread(_merge_shared_scans)
    games = await _pool_without_egm(rbx, max_age)
    try:
        import egm_feed
        if egm_feed.enabled():
            return await asyncio.to_thread(egm_feed.merge_into_pool, games)
    except Exception as e:  # noqa: BLE001
        print("egm_feed merge failed:", e)
    return games
