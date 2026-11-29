"""One-time (or occasional) deep fill of the shared game pool, run on the PC: no Vercel 60s limit.

Goes through every search word the scanner rotates through (3 result pages each), keeps the games whose
live player count is 10-3000 that aren't known 1M+ visit games, looks them up at a pace Roblox accepts
(~360 IDs/min, at least 10s pause after any 429), and saves every game that fits the pool to scout.db and
to Turso (scan_share), so every copy of the site shows them on Find.

    python backfill_scan.py                 # all words, no time limit (PC)
    python backfill_scan.py --minutes 14    # GitHub Actions: as many words as fit, rotating with the clock
"""
import asyncio
import os
import sys
import time
import uuid

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

import config  # noqa: E402
import db  # noqa: E402
import scan_share  # noqa: E402
import sniper  # noqa: E402
from roblox_api import Roblox, _MORE_TERMS  # noqa: E402

BASE_TERMS = [
    "release", "incremental", "upgrade everything", "throw", "raise a", "magic shop", "demo",
    "early access", "rng", "build a bot", "solo dev", "playtest", "card collection", "pet restaurant",
    "clean the", "indie", "idle", "merge a", "hatch", "new release", "upd 1", "alpha test",
    "first update", "mining incremental", "clicker incremental", "upgrade tree", "prestige",
    "shop tycoon", "restaurant tycoon", "cozy", "sandbox physics", "co-op", "2 player",
    "roguelike", "deckbuilder", "auto battler", "tower defense new", "farm a", "grow a",
    "feed a", "train your", "launch a", "roll for", "dig to", "wash", "fix", "repair",
    "delivery", "lemonade", "bakery", "noodle", "museum", "aquarium", "zoo", "school tycoon",
    "simulator", "tycoon", "obby", "horror", "rpg", "battleground", "tower defense", "survival",
]
PAGES = 3
SEARCH_GAP_S = 0.5
LOOKUP_BATCH = 50
LOOKUP_GAP_S = 8.5          # 50 IDs per 8.5s ~= 350/min, under Roblox's ~500/min


def _recent_in_turso(hours: float) -> set[int]:
    """Games some copy already pushed to the shared pool recently: no need to look them up again."""
    try:
        t = scan_share._t()
        if not t:
            return set()
        since = int(time.time() - hours * 3600)
        return {int(r[0]) for r in t.execute("SELECT universe_id FROM scan_games WHERE ts >= ?", (since,)).fetchall()}
    except Exception as e:  # noqa: BLE001
        print("could not read the shared pool:", e)
        return set()


async def main(minutes: float | None) -> None:
    deadline = time.time() + minutes * 60 if minutes else None
    search_until = time.time() + minutes * 60 * 0.6 if minutes else None   # rest of the time is for lookups
    rbx = Roblox()
    try:
        sniper._known_big_ids.update(scan_share.load_big())
    except Exception as e:  # noqa: BLE001
        print("could not load the shared big-game list:", e)
    terms = list(dict.fromkeys(BASE_TERMS + list(_MORE_TERMS)))
    if minutes:   # timed run: start where the clock says, so each scheduled run covers new words
        start = (int(time.time() // 3600) * 37) % len(terms)
        terms = terms[start:] + terms[:start]
    in_pool = {g["id"] for g in db.load_games_cache(min_ccu=1, min_visits=1, limit=100000)} | _recent_in_turso(12)
    sid = str(uuid.uuid4())
    found: dict[int, int] = {}
    t0 = time.time()
    where = "GitHub" if os.environ.get("GITHUB_ACTIONS") else "PC"

    def status(stage: str, **kw) -> None:
        scan_share.set_status("deep", active=stage != "done", stage=stage, where=where, started=int(t0),
                              words_total=len(terms), **kw)

    status("searching", words_done=0, candidates=0, looked_up=0, kept=0, matches=0)
    for i, term in enumerate(terms, 1):
        if search_until and time.time() > search_until:
            print(f"time's up for searching after {i - 1} words")
            break
        token = ""
        for _ in range(PAGES):
            params = {"SearchQuery": term, "SessionId": sid, "PageType": "Game", "PageSize": 40}
            if token:
                params["PageToken"] = token
            d = await rbx.get("https://apis.roblox.com/search-api/omni-search", **params)
            if not d:
                break
            for sr in d.get("searchResults", []):
                for c in sr.get("contents", []):
                    uid, pc = c.get("universeId"), c.get("playerCount") or 0
                    if uid and sniper.POOL_MIN_CCU <= pc <= 3000 and int(uid) not in sniper._known_big_ids \
                            and int(uid) not in in_pool:
                        found[int(uid)] = pc
            token = d.get("nextPageToken") or ""
            if not token:
                break
            await asyncio.sleep(SEARCH_GAP_S)
        if i % 25 == 0:
            print(f"searched {i}/{len(terms)} words, {len(found)} candidates ({time.time() - t0:.0f}s)")
        if i % 5 == 0:
            status("searching", words_done=i, candidates=len(found), looked_up=0, kept=0, matches=0)
        await asyncio.sleep(SEARCH_GAP_S)

    ids = list(found)
    print(f"looking up {len(ids)} games...")
    rejected = db.all_rejected_uids()
    kept, big, n_fit = [], [], 0
    for i in range(0, len(ids), LOOKUP_BATCH):
        if deadline and time.time() > deadline:
            print(f"time's up: looked up {i} of {len(ids)}")
            break
        games = await rbx.games(ids[i:i + LOOKUP_BATCH], cap=LOOKUP_BATCH)
        now = int(time.time())
        db.batch_snapshot([(g["id"], now, g.get("playing") or 0, g.get("visits") or 0) for g in games if g.get("id")])
        big += [g["id"] for g in games if (g.get("visits") or 0) > config.MAX_VISITS]
        clean = [g for g in games if g.get("id") and not sniper.hard_blocked(g, rejected_set=rejected)]
        n_fit += sum(1 for g in clean if (g.get("playing") or 0) >= 100 and (g.get("visits") or 0) <= 300_000)
        if clean:
            db.save_games_cache(clean)
            scan_share.push_games(clean)
            kept += clean
        status("checking", words_done=len(terms), candidates=len(ids), looked_up=min(i + LOOKUP_BATCH, len(ids)),
               kept=len(kept), matches=n_fit)
        if (i // LOOKUP_BATCH) % 10 == 0:
            print(f"  {min(i + LOOKUP_BATCH, len(ids))}/{len(ids)} looked up, {len(kept)} kept, "
                  f"{n_fit} with 100+ CCU and <=300K visits")
        await asyncio.sleep(LOOKUP_GAP_S)
    if big:
        scan_share.push_big(big)
    try:
        import watch
        watch.consider(kept)
    except Exception as e:  # noqa: BLE001
        print("watchlist add failed:", e)
    status("done", words_done=len(terms), candidates=len(ids), looked_up=len(ids), kept=len(kept), matches=n_fit,
           finished=int(time.time()))
    print(f"done in {(time.time() - t0) / 60:.1f} min: {len(kept)} games added to the shared pool, "
          f"{n_fit} of them 100+ CCU and <=300K visits, {len(big)} new 1M+ games marked to skip")
    await rbx.session.close()


if __name__ == "__main__":
    mins = float(sys.argv[sys.argv.index("--minutes") + 1]) if "--minutes" in sys.argv else None
    asyncio.run(main(mins))
