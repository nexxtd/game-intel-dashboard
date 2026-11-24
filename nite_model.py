"""Dedicated Nite Studio filter, acquisition catalog, and ML model.

Trained on Nite Studio's 36 verified acquisitions using at-acquisition visits and age
(to avoid post-acquisition group-transfer / CCU-decay leakage), plus human scout labels
stored in SQLite table `nite_labels`.

Usage:
    python nite_model.py fetch    # fetch live Roblox metadata for the 36 place IDs
    python nite_model.py train    # train pure-Python + XGBoost Nite models and print CV stats
"""
from datetime import datetime, timezone
import json
import math
import os
import random
import re
import time

import config
import db

HERE = os.path.dirname(os.path.abspath(__file__))
ACQ_PATH = os.path.join(HERE, "models", "nite_acquisitions.json")
MODEL_PATH = os.path.join(HERE, "models", "nite_model.json")
SETTING_KEY = "picker_nite_model"

DB = db.DB
DB.execute("""
CREATE TABLE IF NOT EXISTS nite_labels(
  universe_id INTEGER PRIMARY KEY,
  label INTEGER,
  game_json TEXT,
  source TEXT,
  ts INTEGER,
  tags TEXT
)""")
DB.commit()

# All 36 Nite Studio acquisitions from #successful-deals (place_id, title, deal_date, deal_visits, deal_ccu)
ACQUISITIONS_SEED = [
    {"place_id": 90837416170385,  "title": "Run A Supermarket!",              "deal_date": "2026-09-18", "deal_visits": 38758,   "deal_ccu": None},
    {"place_id": 87390945234126,  "title": "My Stone Farm",                   "deal_date": "2026-09-18", "deal_visits": 10056,   "deal_ccu": None},
    {"place_id": 129328328981436, "title": "Lift an Egg for Animals!",        "deal_date": "2026-09-23", "deal_visits": 3316,    "deal_ccu": None},
    {"place_id": 91151151783025,  "title": "Hook an Egg!",                    "deal_date": "2026-09-23", "deal_visits": 36854,   "deal_ccu": None},
    {"place_id": 71948046001394,  "title": "Start your MMA Career!",          "deal_date": "2026-09-24", "deal_visits": 111994,  "deal_ccu": None},
    {"place_id": 125516054890818, "title": "Clean The Snow!",                 "deal_date": "2026-09-26", "deal_visits": 9826,    "deal_ccu": None},
    {"place_id": 125484541822177, "title": "+1 Fishing!",                     "deal_date": "2026-10-24", "deal_visits": 106605,  "deal_ccu": 2},
    {"place_id": 106315562459958, "title": "Build a Mob Farm!",               "deal_date": "2026-10-25", "deal_visits": 47791,   "deal_ccu": 13},
    {"place_id": 99849799653047,  "title": "Merge and Mine!",                 "deal_date": "2026-10-25", "deal_visits": 43329,   "deal_ccu": 25},
    {"place_id": 115972952518129, "title": "Fix My Laptop!",                  "deal_date": "2026-10-25", "deal_visits": 2837,    "deal_ccu": 12},
    {"place_id": 90361156228162,  "title": "PixelShoot!",                     "deal_date": "2026-11-01", "deal_visits": 357180,  "deal_ccu": 33},
    {"place_id": 124080859933049, "title": "Drill A Mountain!",               "deal_date": "2026-11-02", "deal_visits": 44179,   "deal_ccu": 50},
    {"place_id": 125738288440741, "title": "2D Ragdoll Sandbox!",             "deal_date": "2026-11-02", "deal_visits": 1614576, "deal_ccu": 202},
    {"place_id": 108145213632099, "title": "Where's Bob?",                    "deal_date": "2026-11-04", "deal_visits": 122227,  "deal_ccu": 43},
    {"place_id": 93161121225388,  "title": "Draw Magic [Duels]",              "deal_date": "2026-11-05", "deal_visits": 271901,  "deal_ccu": 84},
    {"place_id": 92142766474203,  "title": "+1 Boxing Evolution!",            "deal_date": "2026-11-05", "deal_visits": 61465,   "deal_ccu": 4},
    {"place_id": 81677457095451,  "title": "Feed An Anime!",                  "deal_date": "2026-11-08", "deal_visits": 6054,    "deal_ccu": 18},
    {"place_id": 130345552017464, "title": "Work or Get Fired!",              "deal_date": "2026-11-08", "deal_visits": 87400,   "deal_ccu": 2},
    {"place_id": 75215230278878,  "title": "+1 Power to Break Floors",        "deal_date": "2026-11-08", "deal_visits": 266771,  "deal_ccu": 23},
    {"place_id": 106005294555363, "title": "Blue Lock Dice",                  "deal_date": "2026-11-09", "deal_visits": 286942,  "deal_ccu": 72},
    {"place_id": 89583233092084,  "title": "+1 Portal Escape",                "deal_date": "2026-11-10", "deal_visits": 200471,  "deal_ccu": 26},
    {"place_id": 113823901734705, "title": "Merge A Keycap",                  "deal_date": "2026-11-12", "deal_visits": 613794,  "deal_ccu": 445},
    {"place_id": 90367677019880,  "title": "Be a Superhero For Eggs",         "deal_date": "2026-11-14", "deal_visits": 116802,  "deal_ccu": 2},
    {"place_id": 116514037857176, "title": "Unwrap A Gift",                   "deal_date": "2026-11-14", "deal_visits": 74127,   "deal_ccu": 34},
    {"place_id": 104864715783515, "title": "Dive for Eggs",                   "deal_date": "2026-11-15", "deal_visits": 108219,  "deal_ccu": 36},
    {"place_id": 121055403685449, "title": "Make A Factory",                  "deal_date": "2026-11-16", "deal_visits": 33479,   "deal_ccu": 8},
    {"place_id": 83836799290307,  "title": "Renovate the Floor",              "deal_date": "2026-11-17", "deal_visits": 433295,  "deal_ccu": 509},
    {"place_id": 104081802125883, "title": "+1 Jump Squishy Soap Escape",     "deal_date": "2026-11-17", "deal_visits": 168027,  "deal_ccu": 83},
    {"place_id": 109308501788842, "title": "Ragdoll: Crash Course!",          "deal_date": "2026-11-17", "deal_visits": 8819,    "deal_ccu": None},
    {"place_id": 127120375051968, "title": "Break and Steal a Soccer Player", "deal_date": "2026-11-19", "deal_visits": 24849,   "deal_ccu": 35},
    {"place_id": 111797521695132, "title": "Ragdoll Physics",                 "deal_date": "2026-11-20", "deal_visits": 99859,   "deal_ccu": 168},
    {"place_id": 117901614398821, "title": "Catch an Alien!",                 "deal_date": "2026-11-20", "deal_visits": 6821,    "deal_ccu": 11},
    {"place_id": 96539359792026,  "title": "Break an Anime Egg",              "deal_date": "2026-11-21", "deal_visits": 65041,   "deal_ccu": 176},
    {"place_id": 117945363758077, "title": "Be a Cleaning Robot",             "deal_date": "2026-11-21", "deal_visits": 3841630, "deal_ccu": 3589},
    {"place_id": 93286138859972,  "title": "+1 Speed Monkey Escape For Eggs", "deal_date": "2026-11-22", "deal_visits": 94611,   "deal_ccu": 130},
    {"place_id": 78199013967940,  "title": "(NEW) One Tower: Idle Defense",   "deal_date": "2026-11-23", "deal_visits": 10674,   "deal_ccu": 54},
]

# Strip post-acquisition seasonal holiday tags ONLY from historical training rows so the model
# learns the underlying game concept rather than holiday emojis (runtime still blocks holidays!).
_SEASONAL_STRIP_RE = re.compile(r"\[[^\]]*(?:🎃|🎄|halloween|christmas|xmas)[^\]]*\]|[🎃🎄🎅]", re.I)

# Genres Nite Studio never bought (0/36)
_AVOID_GENRES = {"roleplay & avatar sim", "shopping", "social", "entertainment"}
_OK_GENRES = {"simulation", "adventure", "action", "party & casual", "shooter", "survival"}

# Formats Nite Studio consistently avoids
_AVOID_FORMAT_RE = re.compile(
    r"(\bugc\b|\bfree\s+limiteds?\b|\bavatar\s+(?:creator|editor)\b|\boutfit\s+(?:loader|creator|ideas)\b|"
    r"\bpls\s+donate\b|\bjust\s+donate\b|\bdonation\s+booth\b|"
    r"\bbrookhaven\b|\blife\s+rp\b|\broleplay\b|\bcity\s+rp\b|\btown\s+rp\b|"
    r"\bdriving\b|\bdrift(?:ing)?\b|\bsupercar\b|\bcar\s+sim\b|\bflight\s+sim\b|\bbike\s*life\b|\btrain\s+sim\b|"
    r"\bhorse\b|\bequestrian\b|\bprison\s+run\b|\bobby\s+but\b|"
    r"\bscp\b|\bbackrooms\b|\bjumpscare\b|\bhorror\b|"
    r"\bfree\s+admin\b|\bmodded\b|\buncopylocked\b|\breupload\b)",
    re.I,
)
_SPORTS_EXCEPTION_RE = re.compile(r"\b(soccer|boxing|mma|fight|brawl|ragdoll)\b", re.I)

# 6 repeating Nite Studio archetypes + mechanics + punchy title DNA
_ARCHETYPE_PATTERNS = {
    "nite_clean_repair": (
        "clean/repair/shop sim",
        re.compile(
            r"\b(clean(?:ing)?|wash|renovate|fix|repair|unwrap|supermarket|grocery|shop|store|"
            r"work\s+or\s+get\s+fired|office|scoop|vacuum|mop|squeegee|tiles?|epoxy)\b",
            re.I,
        ),
    ),
    "nite_plus_one": (
        "+1/evolution/escape loop",
        re.compile(
            r"(\+\s*1\b|\bevolution\b|\bescape\b|\bbreak\s+floors?\b|\bjump\s+power\b|\bspeed\s+\w+\s+escape\b)",
            re.I,
        ),
    ),
    "nite_egg_collect": (
        "egg/steal/collect-to-base",
        re.compile(
            r"(\beggs?\b|\bhatch(?:ing|er|ed)?\b|\blift\s+an?\b|\bhook\s+an?\b|\bdive\s+for\b|"
            r"\bcatch\s+an?\b|\bsteal\b|\bfeed\s+an?\b|\bplot\b|\bin\s+your\s+base\b)",
            re.I,
        ),
    ),
    "nite_merge_mine_idle": (
        "merge/mine/farm/factory/idle",
        re.compile(
            r"\b(merge|mine|mining|drill|ore|ores|stone\s+farm|mob\s+farm|factory|podiums?|"
            r"spawners?|idle\s+defense|keycap|pickaxe|pickaxes)\b",
            re.I,
        ),
    ),
    "nite_ragdoll_phys": (
        "ragdoll/crash physics",
        re.compile(r"\b(ragdoll|crash\s+course|stunt\s+ramp|break\s+bones|physics\s+sandbox)\b", re.I),
    ),
    "nite_casual_hook": (
        "simple-hook casual/duels/dice",
        re.compile(
            r"\b(where'?s|find\s+\w+|duels?|dice|mma\s+career|pixel\s*shoot|boxing|squad\s+up|crowd)\b",
            re.I,
        ),
    ),
}

_OFFLINE_INCOME_RE = re.compile(
    r"(\beven\s+(?:while\s+)?offline\b|\boffline\b.*\b(?:cash|money|earn|farm|generat)\b|"
    r"\b(?:your|back\s+to\s+your)\s+(?:plot|base|stand|rack|podiums?)\b|\bearn\s+(?:cash|money)\s+every\s+second\b|"
    r"\bafk\b|\bprestige\b|\brebirth\b)",
    re.I,
)
_ACTION_TITLE_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*|\([^\)]*\)\s*|[^\w\s+]{1,4}\s*)*"
    r"(?:\+1|run\s+a|my\s+|lift\s+an?|hook\s+an?|start\s+your|clean\s+the|build\s+a|merge\s+|"
    r"fix\s+my|drill\s+a|where'?s|draw\s+|feed\s+an?|work\s+or|unwrap\s+a|dive\s+for|make\s+a|"
    r"renovate\s+the|break\s+|catch\s+an?|be\s+a|one\s+tower)",
    re.I,
)

FEATURE_KEYS = [
    "log_visits",
    "log_age",
    "in_nite_visit_band",
    "in_nite_age_band",
    "max_players",
    "small_server",
    "fav_rate",
    "like_ratio",
    "desc_len_log",
    "has_emoji",
    "upd_tag",
    "copy_allowed",
    "genre_sim",
    "genre_nite_ok",
    "genre_avoid",
    "is_avoid_format",
    "nite_clean_repair",
    "nite_plus_one",
    "nite_egg_collect",
    "nite_merge_mine_idle",
    "nite_ragdoll_phys",
    "nite_casual_hook",
    "nite_offline_income",
    "nite_action_title",
    "nite_archetype_count",
]

LABELS = {
    "log_visits": "total visits",
    "log_age": "game age",
    "in_nite_visit_band": "2.5K-650K Nite visit band",
    "in_nite_age_band": "young release (<=120d)",
    "max_players": "server size",
    "small_server": "small server (<=16)",
    "fav_rate": "favourite rate",
    "like_ratio": "like ratio",
    "desc_len_log": "description detail",
    "has_emoji": "emoji in title",
    "upd_tag": "update tag in title",
    "copy_allowed": "uncopylocked",
    "genre_sim": "Simulation genre",
    "genre_nite_ok": "Nite-fit genre",
    "genre_avoid": "non-Nite genre (RP/UGC/Social)",
    "is_avoid_format": "anti-Nite format (RP/driving/UGC/horror)",
    "nite_clean_repair": "clean/repair/shop sim",
    "nite_plus_one": "+1/evolution/escape loop",
    "nite_egg_collect": "egg/steal/collect-to-base",
    "nite_merge_mine_idle": "merge/mine/farm/factory/idle",
    "nite_ragdoll_phys": "ragdoll/crash physics",
    "nite_casual_hook": "simple-hook casual/duels/dice",
    "nite_offline_income": "offline/plot base income",
    "nite_action_title": "punchy action-verb title",
    "nite_archetype_count": "Nite archetype depth",
}

BINARY_FLAGS = {
    "in_nite_visit_band", "in_nite_age_band", "small_server",
    "has_emoji", "upd_tag", "copy_allowed", "genre_sim", "genre_nite_ok",
    "genre_avoid", "is_avoid_format", "nite_clean_repair", "nite_plus_one",
    "nite_egg_collect", "nite_merge_mine_idle", "nite_ragdoll_phys",
    "nite_casual_hook", "nite_offline_income", "nite_action_title",
}

STATE: dict = {
    "weights": {},
    "means": {},
    "stds": {},
    "medians": {},
    "bias": 0.0,
    "stumps": [],
    "stump_base": 0.0,
    "stump_lr": 0.08,
    "xgb": None,
    "n": 0,
    "pos": 0,
    "neg": 0,
    "acquisitions": len(ACQUISITIONS_SEED),
    "accuracy": None,
    "roc_auc": None,
    "pr_auc": None,
    "f1": None,
    "trained_ts": 0,
    "top_pos": [],
    "top_neg": [],
    "by_human": 0,
}

_SCORE_CACHE: dict = {}


def _days_between(iso: str | None, ref_dt: datetime | None = None) -> float | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        ref = ref_dt or datetime.now(timezone.utc)
        return max(1.0, (ref - dt).total_seconds() / 86400.0)
    except Exception:
        return None


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def is_nite_excluded(g: dict | str) -> tuple[bool, str | None]:
    """Exclude formats Nite Studio never buys (uncopylocked kits, RP, UGC, driving, horror)."""
    if isinstance(g, dict):
        name = str(g.get("name") or "")
        desc = str(g.get("description") or "")
        genre = str(g.get("genre_l1") or g.get("genre") or "").strip().lower()
        if g.get("copyingAllowed"):
            return True, "uncopylocked kit"
    else:
        name, desc, genre = str(g or ""), "", ""
    txt = f"{name} {desc}"
    if genre in _AVOID_GENRES:
        return True, f"genre '{genre}' outside Nite focus"
    if genre == "sports & racing" and not _SPORTS_EXCEPTION_RE.search(txt):
        return True, "racing/sports outside Nite focus"
    m = _AVOID_FORMAT_RE.search(txt)
    if m:
        return True, f"non-Nite format: {m.group(0)}"
    return False, None


def archetypes(g: dict | str) -> list[str]:
    """Return human-readable Nite Studio archetype labels matched by this game."""
    if isinstance(g, dict):
        txt = f"{g.get('name') or ''} {(g.get('description') or '')[:900]}"
    else:
        txt = str(g or "")
    return [label for _, (label, pat) in _ARCHETYPE_PATTERNS.items() if pat.search(txt)]


def features(
    g: dict,
    votes: dict | None = None,
    visits_override: float | None = None,
    age_override: float | None = None,
) -> dict[str, float | None]:
    """Extract leakage-free features (never uses post-deal is_group, since_update, or decayed CCU)."""
    uid = g.get("id")
    if votes is None and uid:
        votes = db.get_votes_meta(int(uid))
    name = str(g.get("name") or "")
    desc = str(g.get("description") or "")
    genre = str(g.get("genre_l1") or g.get("genre") or "").strip().lower()

    visits = max(0.0, float(visits_override if visits_override is not None else (g.get("visits") or 0)))
    age = float(age_override) if age_override is not None else (
        float(g["age_days"]) if g.get("age_days") is not None else _days_between(g.get("created"))
    )
    fav = g.get("favoritedCount")
    fav_rate = (
        math.log1p(max(0.0, float(fav)) * 1000.0 / max(visits, 1.0))
        if (fav is not None and visits > 0)
        else None
    )

    up = max(0.0, float((votes or {}).get("upVotes") or 0))
    down = max(0.0, float((votes or {}).get("downVotes") or 0))
    tot_votes = up + down
    like_ratio = (up / tot_votes) if tot_votes >= 10 else None

    max_p = g.get("maxPlayers")
    max_players = float(max_p) if max_p is not None else None
    small_server = (1.0 if 1 <= float(max_p) <= 16 else 0.0) if max_p is not None else None

    txt = f"{name} {desc[:900]}"
    low_title = name.lower()

    arch_hits = {k: (1.0 if pat.search(txt) else 0.0) for k, (_, pat) in _ARCHETYPE_PATTERNS.items()}
    arch_cnt = sum(arch_hits.values())
    excl, _ = is_nite_excluded(g)

    out: dict[str, float | None] = {
        "log_visits": math.log1p(visits),
        "log_age": math.log1p(age) if age is not None else None,
        "in_nite_visit_band": 1.0 if (2_500 <= visits <= 650_000) else 0.0,
        "in_nite_age_band": (1.0 if age <= 120.0 else 0.0) if age is not None else None,
        "max_players": max_players,
        "small_server": small_server,
        "fav_rate": fav_rate,
        "like_ratio": like_ratio,
        "desc_len_log": math.log1p(len(desc)) if (desc or g.get("created")) else None,
        "has_emoji": 1.0 if any(ord(c) > 0x2600 for c in name) else 0.0,
        "upd_tag": 1.0 if re.search(r"\[[^\]]*(upd|new|release|beta|w\d|season|index)[^\]]*\]", low_title) else 0.0,
        "copy_allowed": 1.0 if g.get("copyingAllowed") else 0.0,
        "genre_sim": 1.0 if genre == "simulation" else 0.0,
        "genre_nite_ok": 1.0 if genre in _OK_GENRES else 0.0,
        "genre_avoid": 1.0 if (genre in _AVOID_GENRES or (genre == "sports & racing" and not _SPORTS_EXCEPTION_RE.search(txt))) else 0.0,
        "is_avoid_format": 1.0 if excl else 0.0,
        **arch_hits,
        "nite_offline_income": 1.0 if _OFFLINE_INCOME_RE.search(txt) else 0.0,
        "nite_action_title": 1.0 if _ACTION_TITLE_RE.search(name) else 0.0,
        "nite_archetype_count": float(arch_cnt),
    }
    return out


# ---------------- Acquisition catalog fetch ----------------
async def fetch_acquisitions() -> list[dict]:
    """Fetch live Roblox metadata + votes for all 36 Nite Studio acquisitions and save JSON."""
    import asyncio
    import roblox_api

    rbx = roblox_api.Roblox()
    sem = asyncio.Semaphore(8)
    try:
        async def _resolve(entry: dict):
            async with sem:
                uid = await rbx.universe_from_input(str(entry["place_id"]))
                return entry, uid

        resolved = await asyncio.gather(*[_resolve(e) for e in ACQUISITIONS_SEED])
        uid_map = {uid: entry for entry, uid in resolved if uid}
        uids = list(uid_map.keys())
        games = await rbx.games(uids, live_only=True) if uids else []
        votes = await rbx.votes(uids) if uids else {}
    finally:
        await rbx.close()

    records = []
    for g in games:
        uid = g.get("id")
        seed = uid_map.get(uid) or {}
        deal_dt = datetime.fromisoformat(seed["deal_date"] + "T12:00:00+00:00")
        deal_age = _days_between(g.get("created"), deal_dt) or 30.0
        # Compute scaled favorite count using live fav-per-visit rate applied to at-deal visits
        live_vis = max(1, g.get("visits") or 1)
        live_fav = g.get("favoritedCount") or 0
        deal_vis = seed.get("deal_visits") or live_vis
        est_deal_fav = int(round(live_fav * (deal_vis / live_vis)))
        clean_name = _SEASONAL_STRIP_RE.sub("", g.get("name") or seed.get("title") or "").strip()
        clean_desc = _SEASONAL_STRIP_RE.sub("", g.get("description") or "").strip()
        records.append({
            "universe_id": uid,
            "place_id": seed.get("place_id") or g.get("rootPlaceId"),
            "deal_date": seed["deal_date"],
            "deal_visits": deal_vis,
            "deal_ccu": seed.get("deal_ccu"),
            "deal_age_days": round(deal_age, 1),
            "game": {
                "id": uid,
                "rootPlaceId": seed.get("place_id") or g.get("rootPlaceId"),
                "name": clean_name,
                "description": clean_desc[:2000],
                "created": g.get("created"),
                "updated": g.get("updated"),
                "visits": deal_vis,
                "playing": seed.get("deal_ccu") if seed.get("deal_ccu") is not None else (g.get("playing") or 0),
                "favoritedCount": est_deal_fav,
                "maxPlayers": g.get("maxPlayers"),
                "genre": g.get("genre"),
                "genre_l1": g.get("genre_l1"),
                "copyingAllowed": bool(g.get("copyingAllowed")),
                "creator": g.get("creator") or {},
            },
            "votes": votes.get(uid) or {},
        })
    records.sort(key=lambda r: r["deal_date"])
    os.makedirs(os.path.dirname(ACQ_PATH), exist_ok=True)
    with open(ACQ_PATH, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2)
    return records


def _load_acquisitions() -> list[dict]:
    try:
        with open(ACQ_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list) and data:
            return data
    except Exception:
        pass
    return [
        {
            "universe_id": 900_000_000_000 + i,
            "place_id": s["place_id"],
            "deal_date": s["deal_date"],
            "deal_visits": s["deal_visits"],
            "deal_ccu": s.get("deal_ccu"),
            "deal_age_days": 35.0,
            "game": {
                "id": 900_000_000_000 + i,
                "rootPlaceId": s["place_id"],
                "name": s["title"],
                "description": "",
                "visits": s["deal_visits"],
                "playing": s.get("deal_ccu") or 25,
                "maxPlayers": 8,
                "genre_l1": "Simulation",
            },
            "votes": {},
        }
        for i, s in enumerate(ACQUISITIONS_SEED)
    ]


def remember(uid: int, label: int, game: dict | None = None, source: str = "nite_human", tags: list[str] | None = None):
    import picker
    g = game or picker._game_for(uid) or {"id": uid}
    if g and g.get("created"):
        db.save_games_meta([g])
    DB.execute(
        "INSERT OR REPLACE INTO nite_labels(universe_id, label, game_json, source, ts, tags) VALUES(?,?,?,?,?,?)",
        (uid, 1 if label > 0 else 0, json.dumps(g), source, int(time.time()), json.dumps(tags) if tags else None),
    )
    DB.commit()


def dataset() -> list[tuple[int, dict, float, bool]]:
    """Build balanced training dataset: 36 Nite acquisitions + nite_labels + stratified non-Nite negatives."""
    acqs = _load_acquisitions()
    acq_uids = {int(r["universe_id"]) for r in acqs if r.get("universe_id")}
    acq_pids = {int(r["place_id"]) for r in acqs if r.get("place_id")}

    records: dict[int, tuple[int, dict, float, bool]] = {}
    for r in acqs:
        g = r["game"]
        uid = int(r["universe_id"])
        x = features(
            g,
            votes=r.get("votes") or {},
            visits_override=r.get("deal_visits"),
            age_override=r.get("deal_age_days"),
        )
        records[uid] = (1, x, 2.5, True)

    # Human Nite labels added via the UI
    votes_map = db.get_all_votes_meta()
    for uid, label, gj, _src, _ts, _tags in DB.execute(
        "SELECT universe_id, label, game_json, source, ts, tags FROM nite_labels WHERE universe_id IS NOT NULL ORDER BY ts ASC"
    ):
        uid = int(uid)
        g = db.get_game_meta(uid) or db.get_game_cache(uid)
        if not g and gj:
            try:
                g = json.loads(gj)
            except Exception:
                g = None
        if not g:
            continue
        x = features(g, votes=votes_map.get(uid))
        records[uid] = (1 if label > 0 else 0, x, 1.5, True)

    # Stratified negatives from scout.db games_meta + human bad feedback (excluding Nite acquisitions)
    meta_rows = DB.execute("SELECT universe_id, data_json FROM games_meta WHERE data_json IS NOT NULL").fetchall()
    bad_uids = {
        int(r[0]) for r in DB.execute("SELECT universe_id FROM feedback WHERE lower(verdict)='bad' AND universe_id IS NOT NULL")
    } | {
        int(r[0]) for r in DB.execute("SELECT universe_id FROM picker_labels WHERE label<=0 AND universe_id IS NOT NULL")
    }

    avoid_pool: list[tuple[int, dict]] = []
    bad_pool: list[tuple[int, dict]] = []
    big_pool: list[tuple[int, dict]] = []
    other_inwin: list[tuple[int, dict]] = []

    for uid_raw, dj in meta_rows:
        uid = int(uid_raw)
        if uid in acq_uids or uid in records:
            continue
        try:
            g = json.loads(dj)
        except Exception:
            continue
        if not isinstance(g, dict) or not g.get("name") or (g.get("rootPlaceId") in acq_pids):
            continue
        vis = g.get("visits") or 0
        age = _days_between(g.get("created"))
        x = features(g, votes=votes_map.get(uid))
        excl = bool(x.get("is_avoid_format"))
        arch = x.get("nite_archetype_count") or 0.0

        if uid in bad_uids and (excl or arch == 0.0):
            bad_pool.append((uid, x))
        elif excl and 2_000 <= vis <= 1_000_000 and (age is None or age <= 240):
            avoid_pool.append((uid, x))
        elif vis > 1_500_000 or (age is not None and age > 300):
            big_pool.append((uid, x))
        elif 2_000 <= vis <= 1_000_000 and arch == 0.0 and not x.get("genre_sim"):
            other_inwin.append((uid, x))

    rng = random.Random(42)
    rng.shuffle(avoid_pool)
    rng.shuffle(bad_pool)
    rng.shuffle(big_pool)
    rng.shuffle(other_inwin)

    chosen_negs = avoid_pool[:70] + bad_pool[:45] + other_inwin[:45] + big_pool[:50]
    for uid, x in chosen_negs:
        records[uid] = (0, x, 1.0, True)

    return [records[k] for k in sorted(records)]


# ---------------- Pure-Python Models (Parameterized on FEATURE_KEYS) ----------------
def _compute_medians(rows: list[tuple[int, dict, float, bool]]) -> dict[str, float]:
    medians = {}
    for k in FEATURE_KEYS:
        vals = sorted(float(x[k]) for _, x, _, _ in rows if x.get(k) is not None)
        medians[k] = vals[len(vals) // 2] if vals else 0.0
    return medians


def _impute_row(x: dict, medians: dict[str, float]) -> list[float]:
    return [float(medians[k] if x.get(k) is None else x[k]) for k in FEATURE_KEYS]


def _fit_logreg(rows, medians, reg: float = 0.14, epochs: int = 340, seed: int = 42):
    X_raw = [_impute_row(x, medians) for _, x, _, _ in rows]
    means, stds = {}, {}
    n = len(rows)
    for j, k in enumerate(FEATURE_KEYS):
        col = [v[j] for v in X_raw]
        mu = sum(col) / max(n, 1)
        var = sum((c - mu) ** 2 for c in col) / max(n, 1)
        means[k] = mu
        stds[k] = max(math.sqrt(var), 1e-3)

    X_z = [[(v[j] - means[k]) / stds[k] for j, k in enumerate(FEATURE_KEYS)] for v in X_raw]
    pos_w = sum(w for y, _, w, _ in rows if y == 1)
    neg_w = sum(w for y, _, w, _ in rows if y == 0)
    tot_w = max(pos_w + neg_w, 1e-6)
    pos_rate = max(1e-3, min(1.0 - 1e-3, pos_w / tot_w))
    b = math.log(pos_rate / (1.0 - pos_rate))
    cls_pos = tot_w / (2.0 * max(pos_w, 1e-6))
    cls_neg = tot_w / (2.0 * max(neg_w, 1e-6))

    d = len(FEATURE_KEYS)
    w_vec = [0.0] * d
    order = list(range(n))
    rng = random.Random(seed)
    for ep in range(epochs):
        lr = 0.055 / (1.0 + 0.008 * ep)
        rng.shuffle(order)
        for i in order:
            y, _, sample_w, _ = rows[i]
            cw = sample_w * (cls_pos if y == 1 else cls_neg)
            xi = X_z[i]
            p = _sigmoid(b + sum(w_vec[j] * xi[j] for j in range(d)))
            err = (p - y) * cw
            b -= lr * err
            for j in range(d):
                w_vec[j] -= lr * (err * xi[j] + reg * w_vec[j])

    weights = {k: w_vec[j] for j, k in enumerate(FEATURE_KEYS)}
    return weights, means, stds, b


def _fit_stumps(rows, medians, n_trees: int = 35, lr: float = 0.08, reg_lambda: float = 5.0, seed: int = 42):
    X = [_impute_row(x, medians) for _, x, _, _ in rows]
    ys = [y for y, _, _, _ in rows]
    ws = [w for _, _, w, _ in rows]
    n = len(rows)
    pos_w = sum(ws[i] for i in range(n) if ys[i] == 1)
    tot_w = max(sum(ws), 1e-6)
    pos_rate = max(1e-3, min(1.0 - 1e-3, pos_w / tot_w))
    base = math.log(pos_rate / (1.0 - pos_rate))
    scores = [base] * n
    d = len(FEATURE_KEYS)
    rng = random.Random(seed)
    stumps = []

    for _ in range(n_trees):
        probs = [_sigmoid(s) for s in scores]
        grad = [ws[i] * (probs[i] - ys[i]) for i in range(n)]
        hess = [ws[i] * max(probs[i] * (1.0 - probs[i]), 1e-4) for i in range(n)]
        sub_idx = rng.sample(range(n), max(10, int(n * 0.8)))
        G_tot = sum(grad[i] for i in sub_idx)
        H_tot = sum(hess[i] for i in sub_idx)
        parent_sc = (G_tot * G_tot) / (H_tot + reg_lambda)

        best_gain = 1e-6
        best = None
        feat_sub = rng.sample(range(d), max(8, int(d * 0.75)))
        for j in feat_sub:
            ordered = sorted(sub_idx, key=lambda i: X[i][j])
            G_L = 0.0
            H_L = 0.0
            for pos in range(len(ordered) - 1):
                idx = ordered[pos]
                nxt = ordered[pos + 1]
                G_L += grad[idx]
                H_L += hess[idx]
                if X[idx][j] == X[nxt][j]:
                    continue
                H_R = H_tot - H_L
                if H_L < 3.0 or H_R < 3.0:
                    continue
                G_R = G_tot - G_L
                gain = 0.5 * ((G_L * G_L) / (H_L + reg_lambda) + (G_R * G_R) / (H_R + reg_lambda) - parent_sc)
                if gain > best_gain:
                    best_gain = gain
                    best = (
                        j,
                        FEATURE_KEYS[j],
                        0.5 * (X[idx][j] + X[nxt][j]),
                        -G_L / (H_L + reg_lambda),
                        -G_R / (H_R + reg_lambda),
                    )
        if best is None:
            continue
        stumps.append(best)
        feat_idx, _, thr, left_v, right_v = best
        for i in range(n):
            scores[i] += lr * (left_v if X[i][feat_idx] <= thr else right_v)
    return base, lr, stumps


def _predict_model(x: dict, weights: dict, means: dict, stds: dict, bias: float, medians: dict, stump_base: float, stump_lr: float, stumps: list):
    vec = _impute_row(x, medians)
    z_map = {k: (vec[j] - means.get(k, 0.0)) / stds.get(k, 1.0) for j, k in enumerate(FEATURE_KEYS)}

    z_lr = bias
    contrib = {}
    for k in FEATURE_KEYS:
        c = weights.get(k, 0.0) * z_map[k]
        z_lr += c
        contrib[k] = c
    p_lr = _sigmoid(z_lr)

    if stumps:
        z_st = stump_base
        for feat_idx, k, thr, left_v, right_v in stumps:
            delta = stump_lr * (left_v if vec[feat_idx] <= thr else right_v)
            z_st += delta
            contrib[k] = contrib.get(k, 0.0) + delta
        p_st = _sigmoid(z_st)
        p = 0.65 * p_st + 0.35 * p_lr
    else:
        p = p_lr

    rows = [(k, contrib[k], z_map[k]) for k in FEATURE_KEYS]
    return p, rows


def _fit_base(rows):
    medians = _compute_medians(rows)
    w, mn, sd, b = _fit_logreg(rows, medians)
    sb, slr, st = _fit_stumps(rows, medians)
    return w, mn, sd, b, medians, sb, slr, st


def _train_xgb(rows, folds) -> dict | None:
    try:
        import itertools
        import numpy as np
        import xgboost as xgb
        import picker
        import xgb_picker
    except Exception:
        return None

    keys = list(FEATURE_KEYS)

    def _mat(sub):
        X = np.array([[float("nan") if x.get(k) is None else float(x[k]) for k in keys] for _, x, _, _ in sub], dtype=float)
        y = np.array([r[0] for r in sub], dtype=float)
        w = np.array([r[2] for r in sub], dtype=float)
        return X, y, w

    grid = {
        "max_depth": [2, 3],
        "eta": [0.03, 0.06],
        "rounds": [60, 100, 140],
        "min_child_weight": [1, 2],
        "subsample": [0.8],
        "colsample_bytree": [0.8],
        "lambda": [2.0],
    }
    gkeys = list(grid)
    combos = [dict(zip(gkeys, vals)) for vals in itertools.product(*(grid[k] for k in gkeys))]
    best_auc, best_g = -1.0, None
    for g in combos:
        params = {"objective": "binary:logistic", "eval_metric": "auc", "seed": 42, "nthread": 2,
                  **{k: v for k, v in g.items() if k != "rounds"}}
        rounds = int(g["rounds"])
        yt, pt = [], []
        for va in folds:
            vs = set(va)
            tr = [rows[i] for i in range(len(rows)) if i not in vs]
            Xt, yt_tr, wt = _mat(tr)
            Xv, yv, _ = _mat([rows[i] for i in va])
            dtr = xgb.DMatrix(Xt, label=yt_tr, weight=wt, feature_names=keys, missing=float("nan"))
            booster = xgb.train(params, dtr, num_boost_round=rounds)
            pt += list(booster.predict(xgb.DMatrix(Xv, feature_names=keys, missing=float("nan"))))
            yt += list(yv)
        auc = picker._roc_auc([int(v) for v in yt], [float(v) for v in pt])
        if auc > best_auc:
            best_auc, best_g = auc, g

    if best_g is None:
        return None
    params = {"objective": "binary:logistic", "eval_metric": "auc", "seed": 42, "nthread": 2,
              **{k: v for k, v in best_g.items() if k != "rounds"}}
    X_all, y_all, w_all = _mat(rows)
    d_all = xgb.DMatrix(X_all, label=y_all, weight=w_all, feature_names=keys, missing=float("nan"))
    booster = xgb.train(params, d_all, num_boost_round=int(best_g["rounds"]))
    m = xgb_picker._export(booster, d_all, X_all, keys)
    m.update({"active": True, "roc_auc": round(best_auc, 3), "settings": best_g})
    return m


def save_state() -> None:
    payload = {k: v for k, v in STATE.items()}
    if isinstance(payload.get("xgb"), dict):
        payload["xgb"] = {k: v for k, v in payload["xgb"].items() if k != "_c"}
    raw = json.dumps(payload, separators=(",", ":"))
    try:
        db.set_setting(SETTING_KEY, raw)
    except Exception as e:
        print("nite_model save db notice:", e)
    try:
        os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
        with open(MODEL_PATH, "w", encoding="utf-8") as f:
            f.write(raw)
    except Exception as e:
        print("nite_model save file notice:", e)


def _load_saved() -> bool:
    saved = None
    try:
        saved = json.loads(db.get_setting(SETTING_KEY) or "null")
    except Exception:
        saved = None
    if not isinstance(saved, dict) or not saved.get("weights"):
        try:
            with open(MODEL_PATH, encoding="utf-8") as f:
                saved = json.load(f)
        except Exception:
            return False
    if not isinstance(saved, dict) or not saved.get("weights") or not saved.get("trained_ts"):
        return False
    saved["stumps"] = [tuple(s) for s in saved.get("stumps") or []]
    STATE.update({k: v for k, v in saved.items() if k in STATE})
    return True


def ensure_trained():
    if not STATE["trained_ts"] and not _load_saved():
        train(use_xgb=False)


def train(rows: list | None = None, use_xgb: bool = True, save: bool = True) -> dict:
    """Train pure-Python BoostedStumps+LogReg + optional XGBoost on 5-fold stratified CV."""
    import picker

    rows = rows if rows is not None else dataset()
    pos = sum(1 for y, _, _, _ in rows if y == 1)
    neg = len(rows) - pos
    if len(rows) < 10 or pos < 2 or neg < 2:
        STATE.update({"n": len(rows), "pos": pos, "neg": neg, "trained_ts": int(time.time())})
        return status()

    pos_i = [i for i, r in enumerate(rows) if r[0] == 1]
    neg_i = [i for i, r in enumerate(rows) if r[0] == 0]
    rng = random.Random(42)
    rng.shuffle(pos_i)
    rng.shuffle(neg_i)
    folds = [[] for _ in range(5)]
    for k, idx in enumerate(pos_i):
        folds[k % 5].append(idx)
    for k, idx in enumerate(neg_i):
        folds[k % 5].append(idx)
    folds = [f for f in folds if f]

    y_eval, p_eval = [], []
    for va in folds:
        vs = set(va)
        tr = [rows[i] for i in range(len(rows)) if i not in vs]
        if len({r[0] for r in tr}) < 2:
            continue
        w, mn, sd, b, med, sb, slr, st = _fit_base(tr)
        for idx in va:
            y_i, x_i, _, _ = rows[idx]
            pr_i, _ = _predict_model(x_i, w, mn, sd, b, med, sb, slr, st)
            y_eval.append(y_i)
            p_eval.append(pr_i)

    acc = roc = pr = f1 = None
    if y_eval:
        tp = sum(1 for y, p in zip(y_eval, p_eval) if y == 1 and p >= 0.5)
        fp = sum(1 for y, p in zip(y_eval, p_eval) if y == 0 and p >= 0.5)
        fn = sum(1 for y, p in zip(y_eval, p_eval) if y == 1 and p < 0.5)
        tn = sum(1 for y, p in zip(y_eval, p_eval) if y == 0 and p < 0.5)
        acc = round((tp + tn) / len(y_eval), 3)
        prec = tp / max(tp + fp, 1)
        rec = tp / max(tp + fn, 1)
        f1 = round(2 * prec * rec / max(prec + rec, 1e-9), 3)
        roc = round(picker._roc_auc(y_eval, p_eval), 3)
        pr = round(picker._pr_auc(y_eval, p_eval), 3)

    w, mn, sd, b, med, sb, slr, st = _fit_base(rows)
    stump_counts: dict[str, float] = {}
    for _, k, _, lv, rv in st:
        stump_counts[k] = stump_counts.get(k, 0.0) + abs(rv - lv) * 0.4
    ranked = sorted(
        FEATURE_KEYS,
        key=lambda k: w.get(k, 0.0) + stump_counts.get(k, 0.0) * (1 if w.get(k, 0.0) >= 0 else -1),
        reverse=True,
    )
    top_pos = [LABELS.get(k, k) for k in ranked[:5]]
    top_neg = [LABELS.get(k, k) for k in sorted(FEATURE_KEYS, key=lambda k: w.get(k, 0.0))[:5]]

    xgb_m = _train_xgb(rows, folds) if use_xgb else STATE.get("xgb")
    if isinstance(xgb_m, dict) and roc is not None and xgb_m.get("roc_auc", 0.0) < roc - 0.02:
        xgb_m["active"] = False

    n_human_extra = DB.execute("SELECT COUNT(*) FROM nite_labels").fetchone()[0]
    STATE.update({
        "weights": w,
        "means": mn,
        "stds": sd,
        "medians": med,
        "bias": b,
        "stumps": st,
        "stump_base": sb,
        "stump_lr": slr,
        "xgb": xgb_m,
        "n": len(rows),
        "pos": pos,
        "neg": neg,
        "acquisitions": len(_load_acquisitions()),
        "accuracy": acc,
        "roc_auc": roc,
        "pr_auc": pr,
        "f1": f1,
        "trained_ts": int(time.time()),
        "top_pos": top_pos,
        "top_neg": top_neg,
        "by_human": int(n_human_extra),
    })
    _SCORE_CACHE.clear()
    if save:
        save_state()
    return status()


def switch_off_xgb() -> dict:
    if isinstance(STATE.get("xgb"), dict):
        STATE["xgb"]["active"] = False
        save_state()
    _SCORE_CACHE.clear()
    return status()


def status() -> dict:
    xm = STATE.get("xgb") or {}
    return {
        "studio": "Nite Studio",
        "n": STATE["n"],
        "pos": STATE["pos"],
        "neg": STATE["neg"],
        "acquisitions": STATE.get("acquisitions", len(ACQUISITIONS_SEED)),
        "accuracy": STATE["accuracy"],
        "roc_auc": STATE["roc_auc"],
        "pr_auc": STATE["pr_auc"],
        "f1": STATE["f1"],
        "p25": None,
        "trained_ts": STATE["trained_ts"],
        "top_pos": STATE["top_pos"],
        "top_neg": STATE["top_neg"],
        "reasons_learned": [],
        "ready": bool(STATE["weights"]),
        "trust": round(min(0.90, STATE["n"] / 90.0), 2) if STATE["weights"] else 0.0,
        "outcomes": STATE.get("acquisitions", 36),
        "by_claude": 0,
        "by_ai": 0,
        "by_human": STATE.get("by_human", 0),
        "model_type": "Nite XGBoost+BoostedStumps+LogReg" if xm.get("active") else "Nite BoostedStumps+LogReg",
        "xgb": {
            "active": bool(xm.get("active")),
            "roc_auc": xm.get("roc_auc"),
            "base_roc_auc": STATE["roc_auc"],
            "n": STATE["n"],
            "trained_ts": STATE["trained_ts"],
            "settings": xm.get("settings"),
            "note": "Trained on 36 Nite Studio acquisitions." if xm.get("active") else "XGBoost switched off.",
        } if xm else {"active": False},
    }


def _ccu_of(g: dict) -> int:
    v = g.get("playing")
    if v is None:
        v = g.get("ccu")
    return max(0, int(v or 0))


def _prior(g: dict) -> float:
    """Live health + lifecycle prior aligned with Nite Studio acquisition window."""
    ccu = _ccu_of(g)
    vis = max(0, g.get("visits") or 0)
    if not vis:
        return 0.25
    per_m = ccu / (vis / 1e6)
    stick = max(0.0, min(1.0, math.log10(max(per_m, 1) / 200) / math.log10(25)))
    ccu_sc = max(0.0, min(1.0, (math.log10(ccu + 1) - 1.0) / 1.8))
    age = float(g["age_days"]) if g.get("age_days") is not None else _days_between(g.get("created"))
    age_sc = 1.0 if (age is not None and age <= 90) else (0.7 if (age is not None and age <= 120) else 0.25)
    vis_sc = 1.0 if (2_500 <= vis <= 650_000) else (0.6 if vis <= 1_000_000 else 0.2)
    return 0.40 * stick + 0.25 * ccu_sc + 0.20 * age_sc + 0.15 * vis_sc


def _dir_label(k: str, zv: float) -> str:
    lbl = LABELS.get(k, k)
    if k in BINARY_FLAGS:
        return lbl if zv > 0 else "not " + lbl
    if k in STATE["means"]:
        return ("high " if zv > 0 else "low ") + lbl
    return lbl


def _score_uncached(g: dict) -> dict:
    ensure_trained()
    x = features(g)
    prior = _prior(g)
    if STATE["weights"]:
        p, contrib = _predict_model(
            x, STATE["weights"], STATE["means"], STATE["stds"], STATE["bias"],
            STATE["medians"], STATE["stump_base"], STATE["stump_lr"], STATE["stumps"],
        )
    else:
        p, contrib = prior, []

    xm = STATE.get("xgb")
    if isinstance(xm, dict) and xm.get("active") and xm.get("trees"):
        try:
            import xgb_picker
            px = xgb_picker.predict(x, m=xm)
            if px is not None:
                p = 0.5 * p + 0.5 * px
        except Exception:
            pass

    trust = min(0.85, STATE["n"] / 90.0) if STATE["weights"] else 0.0
    final = trust * p + (1.0 - trust) * prior

    excl, excl_why = is_nite_excluded(g)
    if excl:
        final = min(final, 0.22)

    contrib.sort(key=lambda kv: -kv[1])
    archs = archetypes(g)
    why = list(archs[:2]) + [_dir_label(k, zv) for k, c, zv in contrib[:3] if c > 0.08]
    why = list(dict.fromkeys(why))[:3]
    against = ([excl_why] if excl_why else []) + [
        _dir_label(k, zv) for k, c, zv in sorted(contrib, key=lambda kv: kv[1])[:2] if c < -0.08
    ]
    against = list(dict.fromkeys(against))[:3]

    ccu = _ccu_of(g)
    size = max(0.20, min(1.0, (math.log10(ccu + 1) - 1.0) / 1.8))
    return {
        "ai_score": round(final * 100),
        "payout": round(final * size * 100),
        "model": round(p * 100),
        "prior": round(prior * 100),
        "why": why,
        "against": against,
        "archetypes": archs,
        "reasons": [],
    }


def score(g: dict) -> dict:
    key = (
        g.get("id"), _ccu_of(g), g.get("visits"), g.get("updated"), g.get("favoritedCount"),
        g.get("name"), STATE.get("trained_ts"), bool((STATE.get("xgb") or {}).get("active")),
    )
    hit = _SCORE_CACHE.get(key)
    if hit is None:
        if len(_SCORE_CACHE) > 20000:
            _SCORE_CACHE.clear()
        hit = _score_uncached(g)
        _SCORE_CACHE[key] = hit
    return {**hit, "why": list(hit["why"]), "against": list(hit["against"]), "archetypes": list(hit["archetypes"])}


def picks(games: list[dict], n: int = 30, sort: str = "payout") -> list[dict]:
    ensure_trained()
    rejected_set = db.all_rejected_uids()
    leads_map = {r[0]: r for r in DB.execute("SELECT universe_id, name, score, status FROM leads").fetchall()}
    min_eff = float(getattr(config, "MIN_EFF", 1.5) or 0.0)
    labelled = {r[0] for r in DB.execute("SELECT universe_id FROM nite_labels")}
    out = []
    for g in games:
        uid = g.get("id")
        if not uid or uid in rejected_set:
            continue
        v = g.get("visits") or 0
        ccu = _ccu_of(g)
        if v > config.MAX_VISITS:
            continue
        if min_eff > 0 and (not v or (ccu / (v / 1000.0)) < min_eff):
            continue
        if config.check_blocked(g.get("name", ""), g.get("description", ""))[0]:
            continue
        lead = leads_map.get(uid)
        if lead and lead[3] not in ("new",):
            continue
        s = score(g)
        out.append({
            "id": uid,
            "name": g.get("name"),
            "placeId": g.get("rootPlaceId"),
            "ccu": ccu,
            "visits": v,
            "creator": (g.get("creator") or {}).get("name"),
            "genre": g.get("genre_l1") or g.get("genre"),
            "queued": bool(lead),
            "labelled": uid in labelled,
            **s,
        })
    if sort == "ccu":
        out.sort(key=lambda r: (-r["ccu"], -r["ai_score"]))
    elif sort == "payout":
        out.sort(key=lambda r: (-r["payout"], -r["ccu"]))
    else:
        out.sort(key=lambda r: (-r["ai_score"], -r["ccu"]))
    return out[:n]


def next_to_label(games: list[dict]) -> dict | None:
    """Pick the unlabelled Nite-eligible game the Nite AI is least certain about."""
    ensure_trained()
    rejected_set = db.all_rejected_uids()
    min_eff = float(getattr(config, "MIN_EFF", 1.5) or 0.0)
    labelled = {r[0] for r in DB.execute("SELECT universe_id FROM nite_labels")}
    best, best_gap = None, 99.0
    for g in games:
        uid = g.get("id")
        if not uid or uid in labelled or uid in rejected_set:
            continue
        v = g.get("visits") or 0
        ccu = _ccu_of(g)
        if v > config.MAX_VISITS:
            continue
        if min_eff > 0 and (not v or (ccu / (v / 1000.0)) < min_eff):
            continue
        if config.check_blocked(g.get("name", ""), g.get("description", ""))[0]:
            continue
        s = score(g)
        gap = abs(s["ai_score"] - 50)
        if gap < best_gap:
            best, best_gap = (g, s), gap
    if not best:
        return None
    g, s = best
    return {
        "id": g["id"],
        "name": g.get("name"),
        "placeId": g.get("rootPlaceId"),
        "ccu": g.get("playing") or 0,
        "visits": g.get("visits") or 0,
        "creator": (g.get("creator") or {}).get("name"),
        "genre": g.get("genre_l1") or g.get("genre"),
        "favorites": g.get("favoritedCount"),
        "created": g.get("created"),
        **s,
    }


if __name__ == "__main__":
    import asyncio
    import sys
    cmd = (sys.argv[1:] or ["train"])[0].lower()
    if cmd == "fetch":
        recs = asyncio.run(fetch_acquisitions())
        print(f"Fetched {len(recs)} Nite acquisitions -> {ACQ_PATH}")
    else:
        if not os.path.exists(ACQ_PATH):
            asyncio.run(fetch_acquisitions())
        st = train(use_xgb=True, save=True)
        print("TRAIN SUMMARY:", json.dumps(st, indent=2))
        import sniper
        games = sniper._cache.get("games") or []
        hits = sniper.apply("nite", games)
        print(f"LIVE NITE POOL: {len(hits)} / {len(games)} games")
        for g, eff, _ in hits[:15]:
            sc = score(g)
            print(f"  [{sc['ai_score']:3}%] {g.get('name')[:36]:36} | {g.get('playing',0):4} CCU | {g.get('visits',0):7,} vis | eff {eff:.2f} | why={sc['why']}")
