"""EGM scout: Elephant-Goldfish scouting for the Claude AI picks list (claude_picks.json).

Built on the Elephant-Goldfish Model (github.com/google/elephant-goldfish-model):
- The ELEPHANT has the full context: your training labels, verdicts, leads, the playbook. It reads each
  candidate and drafts a pick (keep or not, concept, best partner).
- GOLDFISH reviewers start fresh. They see only the scouting standard (egm/STANDARD.md) and the game cards,
  never the elephant's reasoning or your history, and each one checks the draft through one lens.
  A game is added only when the elephant keeps it and every goldfish agrees.
- You decide: switch effort, mark games, and anything you contact or reject drops off.

Nothing is scanned twice: every game the scanner looks at is written to egm/scanned.json with what happened
to it. Only games that failed on size numbers (too small, too few votes, not updated...) are looked at again,
after `retry_days`, because small games grow. Rejected games never come back.

Commands
  python egm_scout.py effort [high|low]   show or switch how hard Claude thinks (used by every scan)
  python egm_scout.py refresh             re-check current picks live; remove the ones that went bad
  python egm_scout.py scan                find new games (skips everything already scanned) -> egm/batch.json
  python egm_scout.py packets             split egm/batch.json + elephant drafts into goldfish review packets
  python egm_scout.py apply               merge egm/verdicts.json into claude_picks.json
  python egm_scout.py auto [--loop] [--push]
                                          the whole cycle with the Claude API (needs ANTHROPIC_API_KEY);
                                          --loop repeats every `every_min` minutes and re-reads the effort
  python egm_scout.py status              ledger and picks counts
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
EGM_DIR = os.path.join(BASE, "egm")
CONFIG_PATH = os.path.join(EGM_DIR, "config.json")
LEDGER_PATH = os.path.join(EGM_DIR, "scanned.json")
STANDARD_PATH = os.path.join(EGM_DIR, "STANDARD.md")
BRIEF_PATH = os.path.join(EGM_DIR, "ELEPHANT_BRIEF.md")
WORK_DIR = os.path.join(EGM_DIR, "work")          # gitignored scratch: batch, packets, verdicts
BATCH_PATH = os.path.join(WORK_DIR, "batch.json")
DRAFTS_PATH = os.path.join(WORK_DIR, "drafts.json")
VERDICTS_PATH = os.path.join(WORK_DIR, "verdicts.json")
PICKS_PATH = os.path.join(BASE, "claude_picks.json")

DEFAULT_CONFIG = {
    "effort": "high",            # high for the first deep pass; switch to low for constant scanning
    "model": "claude-opus-5-5",
    "max_picks": 160,            # the list never grows past this; the weakest picks are cut first
    "every_min": 60,             # loop interval for `auto --loop`
    "retry_days": 14,            # games that were only too small get one more look after this
    "batch_size": 30,            # cards per Claude call / per goldfish packet
    "lenses": ["partner", "numbers"],
}
EFFORTS = ("low", "medium", "high", "xhigh", "max")

# Ledger stages. Permanent ones are never scanned again.
PERMANENT = {"pick", "out", "rule", "drop", "seen"}
RETRY = {"num", "cut"}

HANDLED_LEAD = {"contacted", "replied", "interested", "deal", "bad", "declined"}

# Title patterns your labels reject almost every time (see egm/STANDARD.md). Cheap pre-filter only;
# the elephant and goldfish judge everything else.
BAD_PATTERNS = [
    (r"prison run", "prison-run obby clone"),
    (r"\broleplay\b|\brp\b|\[rp\]", "roleplay"),
    (r"\bhorses?\b|\bhorse\b|🐎", "horse game"),
    (r"\banime\b", "anime/IP"),
    (r"\bmm2\b|murder mystery", "MM2 clone"),
    (r"\bkit pvp\b|\bpvp ?town\b", "generic PvP"),
    (r"\bmodz?\b|\bowner admin\b|\bfree admin\b", "mod/admin kit"),
    (r"uncopylock", "uncopylocked"),
    (r"\bavatar editor\b|\bcatalog\b", "avatar/catalog tool"),
]


# ---------------- files ----------------
def _load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _save_json(path: str, data, indent=1) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent)
    os.replace(tmp, path)


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(_load_json(CONFIG_PATH, {}))
    if cfg["effort"] not in EFFORTS:
        cfg["effort"] = "high"
    return cfg


def load_ledger() -> dict:
    led = _load_json(LEDGER_PATH, {})
    led.setdefault("cursor", {"discover": 0, "small": 0})
    led.setdefault("games", {})
    return led


def save_ledger(led: dict) -> None:
    # One line per game keeps git diffs small: {"uid": [ts, stage, ccu, "note"]}
    os.makedirs(EGM_DIR, exist_ok=True)
    tmp = LEDGER_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write('{"cursor": ' + json.dumps(led["cursor"]) + ', "games": {\n')
        items = sorted(led["games"].items(), key=lambda kv: int(kv[0]))
        f.write(",\n".join(f'"{k}": {json.dumps(v, ensure_ascii=False)}' for k, v in items))
        f.write("\n}}\n")
    os.replace(tmp, LEDGER_PATH)


def mark(led: dict, uid: int, stage: str, ccu: int | None = None, note: str = "") -> None:
    led["games"][str(uid)] = [int(time.time()), stage, int(ccu or 0), note[:80]]


def should_skip(led: dict, uid: int, retry_days: int) -> bool:
    e = led["games"].get(str(uid))
    if not e:
        return False
    if e[1] in PERMANENT:
        return True
    return time.time() - e[0] < retry_days * 86400


# ---------------- local training data (scout.db, optional) ----------------
def fresh_db(max_age_s: int = 600) -> None:
    """Pull the newest scout.db the PC uploaded to Turso (labels, leads, marks, snapshots), at most every
    10 minutes. Must run before anything imports db."""
    path = os.path.join(BASE, "scout.db")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age_s:
        return
    try:
        import cloud_base
        if cloud_base.enabled() and cloud_base.download(path):
            for ext in ("-wal", "-shm"):
                if os.path.exists(path + ext):
                    os.remove(path + ext)
    except Exception as e:  # noqa: BLE001
        print("fresh scout.db from Turso failed, using the local copy:", e)


def feed(rows: list[dict]) -> None:
    """Send scanned games to Turso (egm_feed.py) so AI Picks, Training and the Watchlist see them."""
    try:
        import egm_feed
        if egm_feed.enabled() and rows:
            print(f"  egm_feed: sent {egm_feed.push(rows)} games to the site's AI pages")
    except Exception as e:  # noqa: BLE001
        print("egm_feed push failed:", e)


def unfeed(uids: list[int]) -> None:
    try:
        import egm_feed
        if egm_feed.enabled() and uids:
            print(f"  egm_feed: deleted {egm_feed.delete(uids)} bad games from the site's AI pages")
    except Exception as e:  # noqa: BLE001
        print("egm_feed delete failed:", e)


def retrain_xgb(db, every_h: int = 6) -> None:
    """Retrain the XGBoost picker every few hours on the newest labels; it publishes to Turso only if it wins."""
    if db is None:
        return
    try:
        import xgb_picker
        if not xgb_picker.available():
            return
        if time.time() - (xgb_picker.info().get("trained_ts") or 0) < every_h * 3600:
            return
        r = xgb_picker.train(by="egm-loop")
        print(f"  XGBoost retrained: AUC {r.get('roc_auc')} vs picker {r.get('base_roc_auc')} - {r.get('note')}")
    except Exception as e:  # noqa: BLE001
        print("XGBoost retrain failed:", e)

def _db():
    """The project's db module if scout.db is here (your PC, or a copy restored from git history)."""
    if not os.path.exists(os.path.join(BASE, "scout.db")):
        return None
    try:
        import db
        db.load_user_settings()
        return db
    except Exception as e:  # noqa: BLE001
        print("scout.db not usable:", e)
        return None


def handled_uids(db) -> set[int]:
    """Games you already dealt with: contacted/replied/deal/bad leads, dismissed, bad verdicts, shared marks."""
    out: set[int] = set()
    if db is None:
        return out
    out |= set(db.all_rejected_uids())
    for r in db.DB.execute("SELECT universe_id, status FROM leads").fetchall():
        if r[1] in HANDLED_LEAD:
            out.add(r[0])
    try:
        # Shared contacted/skipped marks from Turso land in the local leads/dismissed tables
        import cloud_sync
        if cloud_sync.enabled():
            cloud_sync.pull()
            out |= set(db.all_rejected_uids())
            out |= {r[0] for r in db.DB.execute("SELECT universe_id, status FROM leads").fetchall()
                    if r[1] in HANDLED_LEAD}
    except Exception:
        pass
    return out


def labeled_uids(db) -> set[int]:
    if db is None:
        return set()
    s = {r[0] for r in db.DB.execute("SELECT universe_id FROM picker_labels WHERE label!=0").fetchall()}
    s |= {r[0] for r in db.DB.execute("SELECT universe_id FROM feedback").fetchall() if r[0]}
    return s


def growth_3d(db, uid: int, ccu: int) -> float | None:
    """CCU change vs the snapshot closest to 3 days ago (2 to 8 days old)."""
    if db is None:
        return None
    now = int(time.time())
    row = db.DB.execute(
        "SELECT ccu FROM snapshots WHERE universe_id=? AND ts BETWEEN ? AND ? ORDER BY ABS(ts-?) LIMIT 1",
        (uid, now - 8 * 86400, now - 2 * 86400, now - 3 * 86400)).fetchone()
    if not row or not row[0]:
        return None
    return round((ccu - row[0]) / row[0], 2)


def build_brief(db) -> str:
    """Elephant context: the scout's own labels, written to egm/ELEPHANT_BRIEF.md (goldfish never see it)."""
    if db is None:
        return open(BRIEF_PATH, encoding="utf-8").read() if os.path.exists(BRIEF_PATH) else ""
    good, bad = [], []
    for label, gj in db.DB.execute("SELECT label, game_json FROM picker_labels WHERE label!=0 ORDER BY ts DESC").fetchall():
        try:
            g = json.loads(gj or "{}")
        except json.JSONDecodeError:
            continue
        if g.get("name"):
            row = f"- {g['name'].strip()} ({g.get('playing') or 0:,} CCU / {g.get('visits') or 0:,} visits)"
            (good if label > 0 else bad).append(row)
    verdicts = [f"- {v.upper()}: {n.strip()} ({c or 0:,} CCU / {vi or 0:,} visits) - {r}"
                for v, n, r, c, vi in db.DB.execute(
                    "SELECT verdict, name, reason, ccu, visits FROM feedback ORDER BY ts DESC").fetchall()
                if r and not r.startswith("AI training")]
    leads = db.DB.execute("SELECT status, COUNT(*) FROM leads GROUP BY status").fetchall()
    try:
        import picker
        picker.ensure_trained()
        st = picker.status()
        model = (f"Your AI model: {st['n']} labels, ROC AUC {st['roc_auc']}. Pushes up: {', '.join(st['top_pos'])}. "
                 f"Pushes down: {', '.join(st['top_neg'])}.")
    except Exception:
        model = ""
    text = "\n".join([
        "# Elephant brief (generated from scout.db by egm_scout.py)", "",
        f"Leads by status: {dict(leads)}. {model}", "",
        "Patterns: tycoons of any size are almost always good; cozy making/selling/cleaning sims, build-and-drive "
        "physics, survival/horror with a hook, escape rooms and evolution games are good. Bad: anything over 1M "
        "visits, anime/IP, prison-run obbies, Steal-a clones with nothing new, roleplay, horse, driving/racing/flight "
        "sims, generic PvP, bare ragdoll engines, hatcher kits.", "",
        f"## Games the scout marked GOOD ({len(good)})", *good[:120], "",
        f"## Games the scout marked BAD ({len(bad)})", *bad[:80], "",
        "## Verdicts with the scout's own reasons", *verdicts[:60], "",
    ])
    os.makedirs(EGM_DIR, exist_ok=True)
    with open(BRIEF_PATH, "w", encoding="utf-8") as f:
        f.write(text)
    return text


# ---------------- numbers ----------------
def _days(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso.replace("Z", "+00:00"))).total_seconds() / 86400
    except ValueError:
        return None


def per_m(ccu: float, visits: float) -> int:
    return int(ccu / (visits / 1_000_000)) if visits else 0


def dead_line(visits: float) -> int:
    """Golden-ratio floor (CCU per 1M visits) from the scouting guide."""
    if visits < 1_000_000:
        return 150
    if visits < 10_000_000:
        return 80
    return 40


def like_of(v: dict | None) -> tuple[float | None, int]:
    up, down = (v or {}).get("upVotes") or 0, (v or {}).get("downVotes") or 0
    n = up + down
    return (round(up / n, 3) if n else None), n


def first_check(g: dict, cfg_max_visits: int) -> tuple[str | None, str]:
    """Rules that need only /v1/games. Returns (stage, reason) on failure, (None, '') on pass."""
    import config
    name, desc = g.get("name") or "", g.get("description") or ""
    ccu, visits = g.get("playing") or 0, g.get("visits") or 0
    blk, why = config.check_blocked(name, desc)
    if blk:
        return "rule", why or "blocked word"
    if g.get("copyingAllowed"):
        return "rule", "uncopylocked"
    low = name.lower()
    for pat, label in BAD_PATTERNS:
        if re.search(pat, low):
            return "rule", label
    if visits > cfg_max_visits:
        return "rule", f"{visits:,} visits (over the {cfg_max_visits:,} cap)"
    if visits < 5_000:
        return "num", "under 5K visits"
    if ccu < 40:
        return "num", f"{ccu} CCU"
    if per_m(ccu, visits) < dead_line(visits):
        return "num", f"dead ratio {per_m(ccu, visits)}/1M"
    upd = _days(g.get("updated"))
    if upd is not None and upd > 30:
        return "num", f"not updated in {int(upd)}d"
    return None, ""


def second_check(like: float | None, votes: int, passes: int | None, g3: float | None) -> tuple[str | None, str]:
    if votes < 20:
        return "num", f"only {votes} votes"
    if like is not None and like < 0.75:
        return "num" if like >= 0.65 else "rule", f"{like:.0%} likes"
    if passes is not None and passes == 0:
        return "num", "no gamepasses"
    if g3 is not None and g3 <= -0.4:
        return "num", f"down {abs(g3):.0%} vs 3 days ago"
    return None, ""


def tier_for(c: dict) -> str | None:
    ccu, visits, like, upd = c["ccu"], c["visits"], c["like"] or 0, c.get("updated_days") or 99
    if ccu >= 250 and visits >= 100_000 and like >= 0.80 and upd <= 14:
        return "A"
    if ccu >= 150 and like >= 0.75:
        return "B"
    if ccu >= 40 and 5_000 <= visits <= 100_000 and c["per_m"] >= 1500 and like >= 0.80:
        return "C"
    return None


def numbers_line(c: dict) -> str:
    bits = [f"{c['ccu']:,} CCU on {c['visits']/1000:,.0f}K visits ({c['per_m']:,}/1M)"]
    if c.get("like") is not None:
        bits.append(f"{c['like']:.0%} likes")
    if c.get("g3") is not None:
        bits.append(("Up " if c["g3"] >= 0 else "Down ") + f"{abs(c['g3']):.0%} vs 3 days ago")
    if c.get("updated_days") is not None:
        bits.append(f"Updated {int(c['updated_days'])}d ago")
    if c.get("passes") is not None:
        bits.append(f"{c['passes']} gamepasses")
    if c.get("ai") is not None:
        bits.append(f"Your AI: {c['ai']}/100" + (f", XGBoost {c['xgb']}/100" if c.get("xgb") is not None else ""))
    return ". ".join(bits) + "."


def default_partner(c: dict) -> str:
    try:
        import partners
        r = partners.rank({"name": c["name"], "ccu": c["ccu"]})
        return " / ".join(p["name"] for p in r[:2])
    except Exception:
        return "Increates"


# ---------------- Roblox ----------------
# Extra long-tail searches on top of roblox_api's own sweeps (they had mostly been scanned already).
# Built from the genres your labels like; 20 rotate in each run.
EXTRA_TERMS = [
    "tycoon release", "shop tycoon", "factory tycoon", "mall tycoon", "zoo tycoon", "hotel tycoon", "cafe tycoon",
    "pizza tycoon", "farm tycoon", "space tycoon", "museum tycoon", "theme park", "make and sell", "sell your",
    "run a", "open a", "build a", "clean the", "wash", "repair", "fix the", "restore", "craft and sell",
    "cozy", "chill", "relaxing", "satisfying", "asmr", "escape room", "puzzle escape", "survive the night",
    "survive days", "horror new", "co-op horror", "2 player", "duo", "party game", "minigames", "obby new",
    "tower climb", "evolution new", "merge", "incremental new", "idle new", "upgrade tree", "physics sandbox",
    "build and fly", "stunt", "rocket", "launch", "dig", "mining new", "fishing new", "cooking", "bakery",
    "restaurant new", "delivery", "lemonade", "farm new", "garden new", "pet shop", "animal rescue",
    "dungeon new", "roguelike new", "card game new", "tower defense new", "strategy new", "simulator 2026",
    "new game 2026", "just released", "beta release", "early access", "update 1", "season 1", "indie dev",
]


async def extra_search(rbx, cursor: int, n: int = 20) -> tuple[list[int], int]:
    import uuid
    terms = [EXTRA_TERMS[(cursor + i) % len(EXTRA_TERMS)] for i in range(n)]
    sid, ids = str(uuid.uuid4()), []
    for term in terms:
        token = ""
        for _ in range(2):
            params = {"SearchQuery": term, "SessionId": sid, "PageType": "Game", "PageSize": 40}
            if token:
                params["PageToken"] = token
            d = await rbx.get("https://apis.roblox.com/search-api/omni-search", **params)
            if not d:
                break
            for sr in d.get("searchResults", []):
                for c in sr.get("contents", []):
                    if c.get("universeId"):
                        ids.append(int(c["universeId"]))
            token = d.get("nextPageToken") or ""
            if not token:
                break
    return ids, (cursor + n) % len(EXTRA_TERMS)


async def fetch_games(rbx, uids: list[int], checked: set | None = None) -> dict[int, dict]:
    """Live /v1/games data only (never the local cache: every number must come from this run).
    `checked` gets every uid whose request succeeded, so a failed request never reads as a deleted game."""
    out: dict[int, dict] = {}
    for i in range(0, len(uids), 50):
        chunk = uids[i:i + 50]
        d = None
        for attempt in range(3):
            d = await rbx.get("https://games.roblox.com/v1/games", universeIds=",".join(map(str, chunk)))
            if d is not None:
                break
            await asyncio.sleep(5 * (attempt + 1))
        if d is None:
            print(f"  games request failed for {len(chunk)} ids (kept as they were)")
            continue
        if checked is not None:
            checked.update(chunk)
        for g in d.get("data", []):
            out[g["id"]] = g
    return out


async def fetch_votes(rbx, uids: list[int]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for i in range(0, len(uids), 50):
        d = await rbx.get("https://games.roblox.com/v1/games/votes", universeIds=",".join(map(str, uids[i:i + 50])))
        for v in (d or {}).get("data", []):
            out[v["id"]] = v
    return out


def card_from(g: dict, v: dict | None, passes: int | None, g3: float | None, ai: int | None) -> dict:
    like, nvotes = like_of(v)
    creator = g.get("creator") or {}
    c = {
        "uid": g["id"], "place_id": g.get("rootPlaceId"), "name": (g.get("name") or "").strip(),
        "creator": creator.get("name") or "", "creator_type": creator.get("type") or "",
        "description": re.sub(r"\s+", " ", (g.get("description") or ""))[:500],
        "genre": g.get("genre_l1") or g.get("genre") or "",
        "ccu": g.get("playing") or 0, "visits": g.get("visits") or 0,
        "per_m": per_m(g.get("playing") or 0, g.get("visits") or 0),
        "like": like, "votes": nvotes, "favorites": g.get("favoritedCount") or 0,
        "age": int(_days(g.get("created")) or 0), "updated_days": round(_days(g.get("updated")) or 0, 1),
        "passes": passes, "g3": g3, "ai": ai, "max_players": g.get("maxPlayers"),
    }
    c["tier"] = tier_for(c)
    return c


def ai_score(db, g: dict, v: dict | None) -> int | None:
    if db is None:
        return None
    try:
        import picker
        db.save_games_meta([g])
        if v:
            db.save_votes_meta({g["id"]: v})
        picker.ensure_trained()
        return picker.score(g)["ai_score"]
    except Exception as e:  # noqa: BLE001
        print("picker:", e)
        return None


def xgb_score(db, g: dict) -> int | None:
    """XGBoost's own 0-100 score (xgb_picker.py, trained on the same labels). None when it isn't trained."""
    if db is None:
        return None
    try:
        import picker
        import xgb_picker
        p = xgb_picker.predict(picker.features(g))
        return None if p is None else round(p * 100)
    except Exception as e:  # noqa: BLE001
        print("xgb:", e)
        return None


# ---------------- refresh: re-check current picks ----------------
async def refresh(cfg: dict) -> dict:
    """Live re-check of every current pick. Removes games that went bad or that you already handled."""
    from roblox_api import Roblox
    import config
    db = _db()
    led = load_ledger()
    data = _load_json(PICKS_PATH, {"picks": []})
    picks = data.get("picks", [])
    if not picks:
        return {"kept": 0, "removed": []}
    handled = handled_uids(db)
    rbx = Roblox()
    try:
        uids = [p["uid"] for p in picks]
        checked: set[int] = set()
        games = await fetch_games(rbx, uids, checked)
        votes = await fetch_votes(rbx, uids)
    finally:
        await rbx.close()
    kept, removed = [], []
    for p in picks:
        uid = p["uid"]
        g = games.get(uid)
        if uid in handled:
            removed.append((p, "you already handled it"))
            continue
        if g is None:
            if uid in checked:
                removed.append((p, "gone from Roblox (private or deleted)"))
            else:
                kept.append(p)      # request failed: keep it, check again next time
            continue
        stage, why = first_check(g, config.MAX_VISITS)
        like, nv = like_of(votes.get(uid))
        g3 = growth_3d(db, uid, g.get("playing") or 0)
        prev = led["games"].get(str(uid))
        if g3 is None and prev and prev[2] and time.time() - prev[0] > 2 * 86400:
            g3 = round(((g.get("playing") or 0) - prev[2]) / prev[2], 2)
        if not stage:
            stage, why = second_check(like, nv, None, g3)
        c = card_from(g, votes.get(uid), p.get("passes"), g3, p.get("ai"))
        if not stage and not c["tier"]:
            stage, why = "num", "no longer meets any tier"
        if stage == "num":
            # Soft failure (a CCU dip, weak ratio, slightly low likes): only drop after 3 refreshes in a row
            p["strikes"] = int(p.get("strikes") or 0) + 1
            if p["strikes"] < 3:
                p["watch"] = why
                c["tier"] = c["tier"] or p.get("tier")
                stage = None
        if stage:
            removed.append((p, why + (f" ({p.get('strikes')} checks in a row)" if p.get("strikes") else "")))
            continue
        concept = p.get("concept") or (p.get("why") or "").split(". ")[0].rstrip(".")
        p.update({"ccu": c["ccu"], "visits": c["visits"], "per_m": c["per_m"], "like": c["like"] or p.get("like"),
                  "age": c["age"], "tier": c["tier"], "nite": c["tier"] == "C", "concept": concept,
                  "g3": g3 if g3 is not None else p.get("g3"), "name": c["name"] or p["name"]})
        if why and p.get("watch") == why and p.get("strikes"):
            pass                      # still on watch this refresh
        else:
            p.pop("strikes", None)
            p.pop("watch", None)
        c["passes"] = p.get("passes")
        p["why"] = f"{concept}. {numbers_line({**c, 'g3': p['g3'], 'ai': p.get('ai')})}"
        # Only refresh the stored CCU every 2+ days so growth is measured over days, not minutes
        if not prev or time.time() - prev[0] > 2 * 86400:
            mark(led, uid, "pick", c["ccu"], "")
        kept.append(p)
    for p, why in removed:
        mark(led, p["uid"], "drop", p.get("ccu"), why)
    unfeed([p["uid"] for p, _ in removed])
    data["picks"] = kept
    data.setdefault("egm", {})["last_refresh"] = int(time.time())
    data["egm"]["removed_last_refresh"] = [{"name": p["name"], "uid": p["uid"], "why": w} for p, w in removed]
    _rank_and_save(data, cfg, led)
    save_ledger(led)
    if db is not None:
        db.batch_snapshot([(uid, int(time.time()), g.get("playing") or 0, g.get("visits") or 0) for uid, g in games.items()])
    return {"kept": len(kept), "removed": [(p["name"], w) for p, w in removed]}


# ---------------- scan: find new candidates ----------------
async def scan(cfg: dict, limit: int | None = None) -> dict:
    from roblox_api import Roblox
    import config
    db = _db()
    led = load_ledger()
    if db is not None and not led.get("seeded"):
        # First run: everything you already labeled or handled counts as scanned
        for uid in labeled_uids(db) | handled_uids(db):
            led["games"].setdefault(str(uid), [int(time.time()), "seen", 0, "labeled or handled before EGM"])
        led["seeded"] = True
    build_brief(db)
    for p in _load_json(PICKS_PATH, {"picks": []}).get("picks", []):
        led["games"].setdefault(str(p["uid"]), [int(time.time()), "pick", p.get("ccu") or 0, ""])
    handled = handled_uids(db)

    rbx = Roblox()
    Roblox._discover_cursor = led["cursor"].get("discover", 0)
    Roblox._small_cursor = led["cursor"].get("small", 0)
    stats = {"found": 0, "already": 0, "fetched": 0, "rule": 0, "num": 0, "review": 0}
    feed_rows: list[dict] = []
    cards: list[dict] = []
    try:
        ids = await rbx.discover(force=True)
        ids += await rbx.discover_small(force=True)
        more, led["cursor"]["extra"] = await extra_search(rbx, led["cursor"].get("extra", 0))
        ids += more
        if db is not None:
            ids += [r[0] for r in db.DB.execute(
                "SELECT universe_id FROM watchlist WHERE status IN ('watching','breakout')").fetchall()]
        led["cursor"].update({"discover": Roblox._discover_cursor, "small": Roblox._small_cursor})
        ids = list(dict.fromkeys(int(i) for i in ids))
        stats["found"] = len(ids)
        fresh = [u for u in ids if u not in handled and not should_skip(led, u, cfg["retry_days"])]
        stats["already"] = len(ids) - len(fresh)
        games = await fetch_games(rbx, fresh)
        stats["fetched"] = len(games)
        survivors, young = [], []
        for uid, g in games.items():
            stage, why = first_check(g, config.MAX_VISITS)
            if stage:
                mark(led, uid, stage, g.get("playing"), why)
                stats[stage] += 1
                age = _days(g.get("created"))
                if stage == "num" and age is not None and age <= 60 and (g.get("playing") or 0) >= 10 \
                        and (g.get("visits") or 0) <= config.MAX_VISITS:
                    young.append(g)
            else:
                survivors.append(g)
        votes = await fetch_votes(rbx, [g["id"] for g in survivors])
        retrain_xgb(db)
        feed_rows = [{"uid": g["id"], "kind": "watch", "game": g} for g in young]
        feed_rows += [{"uid": g["id"], "kind": "pool", "game": g, "votes": votes.get(g["id"]),
                       "ai": ai_score(db, g, votes.get(g["id"])), "xgb": xgb_score(db, g)} for g in survivors]
        cards = []
        survivors.sort(key=lambda g: -(g.get("playing") or 0))
        for g in survivors:
            uid = g["id"]
            like, nv = like_of(votes.get(uid))
            g3 = growth_3d(db, uid, g.get("playing") or 0)
            stage, why = second_check(like, nv, None, g3)
            if not stage:
                passes = len(await rbx.gamepasses(uid))
                stage, why = second_check(like, nv, passes, g3)
            if stage:
                mark(led, uid, stage, g.get("playing"), why)
                stats[stage] += 1
                continue
            c = card_from(g, votes.get(uid), passes, g3, ai_score(db, g, votes.get(uid)))
            c["xgb"] = xgb_score(db, g)
            c["_game"] = g
            if not c["tier"]:
                mark(led, uid, "num", c["ccu"], "below every tier")
                stats["num"] += 1
                continue
            cards.append(c)
            if limit and len(cards) >= limit:
                break
        if db is not None:
            now = int(time.time())
            db.batch_snapshot([(uid, now, g.get("playing") or 0, g.get("visits") or 0) for uid, g in games.items()])
    finally:
        await rbx.close()
    stats["review"] = len(cards)
    stats["fed"] = len(feed_rows)
    unfeed([u for u in ids if u in handled] if 'ids' in dir() else [])
    feed(feed_rows)
    cards.sort(key=lambda c: ("ABC".index(c["tier"]), -((c["ai"] or 0) + (c.get("xgb") or 0)), -c["per_m"]))
    _save_json(BATCH_PATH, {"generated": int(time.time()), "effort": cfg["effort"], "stats": stats, "cards": cards})
    save_ledger(led)
    return stats


# ---------------- elephant/goldfish packets (Claude Code mode) ----------------
def make_packets(cfg: dict) -> list[str]:
    """Goldfish packets: only the elephant's kept drafts + the raw card numbers. No training data, no
    elephant reasoning beyond the claim each goldfish has to check."""
    batch = _load_json(BATCH_PATH, {"cards": []})
    drafts = _load_json(DRAFTS_PATH, {})
    by_uid = {c["uid"]: c for c in batch["cards"]}
    items = []
    for uid_s, d in drafts.items():
        c = by_uid.get(int(uid_s))
        if c and d.get("keep"):
            items.append({**{k: v for k, v in c.items() if k != "_game"}, "claim": {"concept": d.get("concept", ""), "partner": d.get("partner", "")}})
    paths = []
    n = cfg["batch_size"]
    for lens in cfg["lenses"]:
        for i in range(0, len(items), n):
            p = os.path.join(WORK_DIR, f"goldfish_{lens}_{i // n + 1}.json")
            _save_json(p, {"lens": lens, "games": items[i:i + n]})
            paths.append(p)
    return paths


def collect_goldfish() -> dict:
    """Merge every goldfish_<lens>_<n>.verdict.json into egm/work/verdicts.json."""
    out = _load_json(VERDICTS_PATH, {})
    out.setdefault("goldfish", {})
    for f in sorted(os.listdir(WORK_DIR)):
        m = re.match(r"goldfish_(\w+?)_\d+\.verdict\.json$", f)
        if not m:
            continue
        lens = m.group(1)
        data = _load_json(os.path.join(WORK_DIR, f), {})
        for row in data.get("verdicts", data if isinstance(data, list) else []):
            out["goldfish"].setdefault(lens, {})[str(row["uid"])] = {"ok": bool(row["ok"]), "reason": row.get("reason", "")}
    out["drafts"] = _load_json(DRAFTS_PATH, {})
    _save_json(VERDICTS_PATH, out)
    return out


# ---------------- apply ----------------
def apply_verdicts(cfg: dict) -> dict:
    batch = _load_json(BATCH_PATH, {"cards": []})
    v = _load_json(VERDICTS_PATH, {})
    drafts, gf = v.get("drafts", {}), v.get("goldfish", {})
    led = load_ledger()
    data = _load_json(PICKS_PATH, {"generated": 0, "method": [], "picks": []})
    have = {p["uid"] for p in data["picks"]}
    added, rejected, pending = [], [], 0
    for c in batch["cards"]:
        uid = str(c["uid"])
        d = drafts.get(uid)
        if d is None:
            pending += 1          # never reviewed: stays out of the ledger so the next scan picks it up
            continue
        if not d.get("keep"):
            mark(led, c["uid"], "out", c["ccu"], "elephant: " + (d.get("reason") or "not a fit"))
            rejected.append((c["name"], "elephant: " + (d.get("reason") or "")))
            continue
        votes = [gf.get(lens, {}).get(uid) for lens in cfg["lenses"]]
        if any(x is None for x in votes):
            pending += 1
            continue
        no = [f"{lens}: {x['reason']}" for lens, x in zip(cfg["lenses"], votes) if not x["ok"]]
        if no:
            mark(led, c["uid"], "out", c["ccu"], "goldfish " + no[0])
            rejected.append((c["name"], "; ".join(no)))
            continue
        if c["uid"] in have:
            continue
        concept = (d.get("concept") or "").strip().rstrip(".")
        data["picks"].append({
            "rank": 0, "uid": c["uid"], "place_id": c["place_id"], "name": c["name"], "creator": c["creator"],
            "ccu": c["ccu"], "visits": c["visits"], "per_m": c["per_m"], "like": c["like"], "g3": c["g3"],
            "ai": c["ai"], "tier": c["tier"], "partner": d.get("partner") or default_partner(c),
            "why": f"{concept}. {numbers_line(c)}", "concept": concept, "age": c["age"], "nite": c["tier"] == "C",
            "passes": c["passes"], "xgb": c.get("xgb"), "added": int(time.time()), "egm": f"elephant + {len(cfg['lenses'])} goldfish ({v.get('effort', cfg['effort'])})",
        })
        mark(led, c["uid"], "pick", c["ccu"], "")
        added.append(c["name"])
    bad = [c["uid"] for c in batch["cards"] if led["games"].get(str(c["uid"]), [0, ""])[1] == "out"]
    unfeed(bad)
    new = [p for p in data["picks"] if p["name"] in added]
    by_uid = {c["uid"]: c for c in batch["cards"]}
    feed([{"uid": p["uid"], "kind": "pick", "game": by_uid[p["uid"]].get("_game") or {"id": p["uid"]}, "ai": p.get("ai"),
           "xgb": p.get("xgb")} for p in new if p["uid"] in by_uid and by_uid[p["uid"]].get("_game")])
    data.setdefault("egm", {})
    data["egm"].update({"last_apply": int(time.time()), "effort": v.get("effort", cfg["effort"]),
                        "added_last_run": added, "rejected_last_run": len(rejected)})
    cut = _rank_and_save(data, cfg, led, scan_stats=batch.get("stats"))
    save_ledger(led)
    return {"added": added, "rejected": rejected, "pending": pending, "cut": cut, "total": len(data["picks"])}


def _rank_and_save(data: dict, cfg: dict, led: dict, scan_stats: dict | None = None) -> list[str]:
    def key(p):
        return ("ABC".index(p.get("tier") or "C"), -((p.get("ai") or 50) + 0.5 * ((p.get("xgb") or p.get("ai") or 50) - 50) + min(30, (p.get("per_m") or 0) / 200)
                                                      + 20 * max(-1, min(2, p.get("g3") or 0))))
    data["picks"].sort(key=key)
    cut = []
    if len(data["picks"]) > cfg["max_picks"]:
        for p in data["picks"][cfg["max_picks"]:]:
            mark(led, p["uid"], "cut", p.get("ccu"), "cut to keep the list short")
            cut.append(p["name"])
        data["picks"] = data["picks"][:cfg["max_picks"]]
    for i, p in enumerate(data["picks"], 1):
        p["rank"] = i
    tiers = {t: sum(1 for p in data["picks"] if p.get("tier") == t) for t in "ABC"}
    n_scanned = len(led["games"])
    s = scan_stats or data.get("egm", {}).get("last_scan") or {}
    if scan_stats:
        data.setdefault("egm", {})["last_scan"] = scan_stats
    eg = data.get("egm", {})
    data["generated"] = int(time.time())
    data["method"] = [
        "Elephant-Goldfish review (google/elephant-goldfish-model): the elephant knows your 200+ AI labels, 128 verdicts, "
        "1,000+ leads and the partner playbook and drafts each pick; fresh goldfish reviewers that see only the "
        "scouting standard and the live numbers must both agree (partner fit + numbers) before a game is added.",
        f"Claude effort: {eg.get('effort', cfg['effort'])}. Switch with `python egm_scout.py effort low` (or high).",
        f"Every game is scanned once: {n_scanned:,} games are in the scan ledger (egm/scanned.json). Rejected games never "
        f"come back; games that were only too small get one more look after {cfg['retry_days']} days.",
        (f"Last scan: {s.get('found', 0):,} games found, {s.get('already', 0):,} already scanned or handled, "
         f"{s.get('rule', 0):,} failed a hard rule, {s.get('num', 0):,} failed the numbers, {s.get('review', 0):,} reviewed.")
        if s else "Live numbers come from Roblox's public API in the same run.",
        "Must have: 5K-999,999 visits, 40+ CCU, CCU per 1M visits above the dead line, updated in the last 30 days, "
        "gamepasses, 75%+ likes on 20+ votes, not uncopylocked or blocked, not down 40%+ vs 3 days ago.",
        "Top picks need 250+ CCU, 100K+ visits, 80%+ likes and an update in the last 2 weeks; backups 150+ CCU and 75%+ likes; "
        "early gems 40+ CCU, 5K-100K visits, 1,500+ CCU per 1M and 80%+ likes.",
        f"Every refresh re-checks the whole list live and removes games that went bad or that you handled "
        f"({len(eg.get('removed_last_refresh', []))} removed last time). The list is capped at {cfg['max_picks']}.",
        f"{len(data['picks'])} picks now: {tiers['A']} top picks, {tiers['B']} backups, {tiers['C']} early gems. "
        "Check the owner is reachable before you DM.",
    ]
    _save_json(PICKS_PATH, data)
    return cut


# ---------------- Claude API mode (unattended loop) ----------------
STANDARD_FALLBACK = "Judge Roblox games for a scouting team. Be strict."


def _schema_drafts():
    return {"type": "object", "additionalProperties": False, "required": ["games"], "properties": {"games": {
        "type": "array", "items": {"type": "object", "additionalProperties": False,
                                   "required": ["uid", "keep", "concept", "partner", "reason"],
                                   "properties": {"uid": {"type": "integer"}, "keep": {"type": "boolean"},
                                                  "concept": {"type": "string"}, "partner": {"type": "string"},
                                                  "reason": {"type": "string"}}}}}}


def _schema_goldfish():
    return {"type": "object", "additionalProperties": False, "required": ["verdicts"], "properties": {"verdicts": {
        "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["uid", "ok", "reason"],
                                   "properties": {"uid": {"type": "integer"}, "ok": {"type": "boolean"},
                                                  "reason": {"type": "string"}}}}}}


def _claude(client, cfg: dict, system: str, user: str, schema: dict) -> dict | None:
    import anthropic
    try:
        resp = client.beta.messages.create(
            model=cfg["model"], max_tokens=16000,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            thinking={"type": "adaptive"},
            output_config={"effort": cfg["effort"], "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
    except anthropic.AuthenticationError:
        print("ANTHROPIC_API_KEY was rejected.")
        return None
    except anthropic.RateLimitError as e:
        wait = int(e.response.headers.get("retry-after", "60"))
        print(f"Claude rate limit, waiting {wait}s")
        time.sleep(wait)
        return None
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
        print("Claude error:", e)
        return None
    if resp.stop_reason == "refusal":
        return None
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _goldfish_system(lens: str) -> str:
    std = open(STANDARD_PATH, encoding="utf-8").read() if os.path.exists(STANDARD_PATH) else STANDARD_FALLBACK
    return (std + f"\n\n# Your lens: {lens}\nYou are a fresh goldfish reviewer. You have not seen how these drafts "
            "were made. Check each game ONLY through your lens, using only the card numbers and text. "
            "ok=true means you would let it onto the list. Give a one-line reason with the number that decided it.")


def claude_cycle(cfg: dict) -> dict:
    import anthropic
    client = anthropic.Anthropic(max_retries=3, timeout=300.0)
    batch = _load_json(BATCH_PATH, {"cards": []})
    cards = batch["cards"]
    brief = open(BRIEF_PATH, encoding="utf-8").read() if os.path.exists(BRIEF_PATH) else ""
    std = open(STANDARD_PATH, encoding="utf-8").read() if os.path.exists(STANDARD_PATH) else STANDARD_FALLBACK
    ele_sys = std + "\n\n# Elephant context: the scout's own training data\n" + brief + (
        "\n\nYou are the ELEPHANT. For every card decide keep (true/false), write `concept` as one short plain "
        "sentence about what the game is and its twist (no numbers), pick the best 1-2 partners as 'A / B', and give "
        "a short reason. The scout's own labels beat the general guide when they disagree.")
    drafts, gf = {}, {lens: {} for lens in cfg["lenses"]}
    n = cfg["batch_size"]
    for i in range(0, len(cards), n):
        chunk = cards[i:i + n]
        out = _claude(client, cfg, ele_sys, json.dumps([{k: v for k, v in c.items() if k != "_game"} for c in chunk],
                                                        ensure_ascii=False), _schema_drafts())
        for d in (out or {}).get("games", []):
            drafts[str(d["uid"])] = d
        kept = [{**{k: v for k, v in c.items() if k != "_game"}, "claim": {"concept": drafts[str(c["uid"])]["concept"], "partner": drafts[str(c["uid"])]["partner"]}}
                for c in chunk if drafts.get(str(c["uid"]), {}).get("keep")]
        if not kept:
            continue
        for lens in cfg["lenses"]:
            res = _claude(client, cfg, _goldfish_system(lens), json.dumps(kept, ensure_ascii=False), _schema_goldfish())
            for r in (res or {}).get("verdicts", []):
                gf[lens][str(r["uid"])] = {"ok": r["ok"], "reason": r["reason"]}
    _save_json(VERDICTS_PATH, {"effort": cfg["effort"], "drafts": drafts, "goldfish": gf})
    return apply_verdicts(cfg)


def git_push(paths: list[str], msg: str) -> None:
    rel = [os.path.relpath(p, BASE) for p in paths]
    if not subprocess.run(["git", "status", "--porcelain", *rel], cwd=BASE, capture_output=True, text=True).stdout.strip():
        return
    subprocess.run(["git", "add", *rel], cwd=BASE, check=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=BASE, check=True)
    subprocess.run(["git", "push"], cwd=BASE, check=False)


def auto(cfg_path_loop: bool, push: bool) -> None:
    while True:
        cfg = load_config()          # re-read every cycle so `effort low` takes effect on the next run
        if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
            print("auto needs ANTHROPIC_API_KEY (or run the Claude Code prompt in prompts/egm-scout.md).")
            return
        t0 = time.time()
        print(f"[{datetime.now():%H:%M}] EGM cycle, effort={cfg['effort']}")
        r = asyncio.run(refresh(cfg))
        print(f"  refresh: kept {r['kept']}, removed {len(r['removed'])}")
        s = asyncio.run(scan(cfg))
        print(f"  scan: {s}")
        a = claude_cycle(cfg) if s["review"] else {"added": [], "rejected": [], "pending": 0, "total": r["kept"]}
        print(f"  added {len(a['added'])}, rejected {len(a['rejected'])}, list now {a['total']}")
        if push:
            git_push([PICKS_PATH, LEDGER_PATH], "Claude AI: EGM scan")
        if not cfg_path_loop:
            return
        time.sleep(max(60, cfg["every_min"] * 60 - (time.time() - t0)))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(BASE, ".env"))
    except ImportError:
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["effort", "refresh", "scan", "packets", "collect", "apply", "auto", "status"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    if a.cmd in ("refresh", "scan", "auto"):
        fresh_db()
    cfg = load_config()
    if a.cmd == "effort":
        if a.arg:
            if a.arg not in EFFORTS:
                sys.exit(f"effort must be one of {', '.join(EFFORTS)}")
            saved = _load_json(CONFIG_PATH, {})
            saved["effort"] = a.arg
            _save_json(CONFIG_PATH, {**DEFAULT_CONFIG, **saved})
            print(f"Claude effort is now {a.arg}. The next scan uses it.")
        else:
            print(cfg["effort"])
    elif a.cmd == "refresh":
        r = asyncio.run(refresh(cfg))
        print(f"kept {r['kept']}, removed {len(r['removed'])}")
        for name, why in r["removed"]:
            print(f"  - {name}: {why}")
    elif a.cmd == "scan":
        print(json.dumps(asyncio.run(scan(cfg, a.limit))))
    elif a.cmd == "packets":
        for p in make_packets(cfg):
            print(os.path.relpath(p, BASE))
    elif a.cmd == "collect":
        v = collect_goldfish()
        print({k: len(x) for k, x in v.get("goldfish", {}).items()}, "drafts:", len(v.get("drafts", {})))
    elif a.cmd == "apply":
        r = apply_verdicts(cfg)
        print(f"added {len(r['added'])}, rejected {len(r['rejected'])}, not reviewed {r['pending']}, "
              f"cut {len(r['cut'])}, list now {r['total']}")
        for n in r["added"]:
            print("  +", n)
    elif a.cmd == "auto":
        auto(a.loop, a.push)
    elif a.cmd == "status":
        led = load_ledger()
        from collections import Counter
        print("effort:", cfg["effort"])
        print("ledger:", dict(Counter(e[1] for e in led["games"].values())))
        data = _load_json(PICKS_PATH, {"picks": []})
        print("picks:", len(data["picks"]), dict(Counter(p.get("tier") for p in data["picks"])))


if __name__ == "__main__":
    main()
