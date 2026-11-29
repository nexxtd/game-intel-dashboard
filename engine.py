"""Shared brain used by both the Discord bot and the website."""
import asyncio
import time
from typing import Any

import ai
import db
import scripts
import sniper
from roblox_api import Roblox
from scoring import evaluate

rbx = Roblox()
_cache: dict[int, tuple[float, dict]] = {}   # uid -> (ts, analysis)
CACHE_TTL = 1800
state = {
    "last_scan": 0,
    "scanning": False,
    "last_found": [],
    "last_added": 0,
    "last_scan_msg": "No scans run yet",
    "pool_size": 0,
    "error": "",
    "games_analyzed": 0,
}


async def analyze(uid: int, game: dict | None = None, deep=True, force=False) -> dict[str, Any] | None:
    hit = _cache.get(uid)
    if hit and not force and time.time() - hit[0] < CACHE_TTL:
        if not deep or hit[1].get("contacts") is not None:
            cached_r = hit[1]
            live_ts = sniper._live_ts.get(uid, 0.0)
            if live_ts > hit[0]:
                fresh_g = next((x for x in (sniper._cache.get("games") or []) if x.get("id") == uid), None) or db.get_game_cache(uid)
                if fresh_g:
                    cached_r = {**cached_r, "game": fresh_g, "ev": evaluate(fresh_g, cached_r.get("passes"), db.get_votes_meta(uid))}
                    _cache[uid] = (live_ts, cached_r)
            return cached_r
    if game is None:
        g = await rbx.games([uid])
        if g and g[0].get("name") not in ("", None, "[TITLE UNAVAILABLE]"):
            game = g[0]
        else:
            local_g = db.get_game_meta(uid) or db.get_game_cache(uid) or (hit[1].get("game") if hit else None)
            game = local_g if (local_g and local_g.get("name") not in ("", None, "[TITLE UNAVAILABLE]")) else (g[0] if g else None)
        if not game:
            return hit[1] if hit else None   # Roblox hiccup -> serve stale if available

    # Snapshot CCU/visits and preserve valid metadata + votes cleanly for ML
    if game.get("name") not in ("", None, "[TITLE UNAVAILABLE]"):
        db.snapshot(uid, game.get("playing") or 0, game.get("visits") or 0)
        db.save_games_meta([game])
        sniper.touch_live_games([game])

    # Run gamepasses and votes lookup concurrently
    if deep:
        passes_res, votes_res = await asyncio.gather(
            rbx.gamepasses(uid),
            rbx.votes([uid]),
            return_exceptions=True
        )
        passes = passes_res if isinstance(passes_res, list) else []
        votes = votes_res.get(uid) if isinstance(votes_res, dict) else None
        if isinstance(votes, dict) and votes:
            db.save_votes_meta({uid: votes})
    else:
        passes = None
        votes = db.get_votes_meta(uid)

    ev = evaluate(game, passes, votes)

    review = None
    contacts = None
    other_games = []
    if deep:
        creator = game.get("creator") or {}
        c_type = creator.get("type")
        c_id = creator.get("id")
        owner_name = creator.get("name", "")
        # Run contact discovery and other games discovery even if ev["decline"] is set;
        # only gate ai.review on not ev["decline"].
        review_coro = ai.review(game, ev, passes) if not ev["decline"] else asyncio.sleep(0, result=None)
        review_res, contacts_res, other_res = await asyncio.gather(
            review_coro,
            rbx.find_contacts(game),
            rbx.creator_other_games(
                target_universe_id=uid,
                user_id=c_id if c_type == "User" else None,
                group_id=c_id if c_type == "Group" else None,
                owner_name=owner_name
            ),
            return_exceptions=True
        )
        review = review_res if isinstance(review_res, dict) else None
        contacts = contacts_res if isinstance(contacts_res, dict) else None
        other_games = other_res if isinstance(other_res, list) else []

        if review and (review.get("ip_risk") or review.get("clone_risk")):
            ev["decline"] = f"AI: {review.get('reason')}"
            ev["score"] = 0
            _drop_from_queue(uid, ev["decline"])

    r = {"game": game, "ev": ev, "ai": review, "contacts": contacts, "passes": passes, "other_games": other_games}
    _cache[uid] = (time.time(), r)
    return r


def _drop_from_queue(uid: int, reason: str) -> None:
    """A queued (not yet contacted) lead that fails the AI clone/IP check leaves the queue."""
    lead = db.get_lead(uid)
    if lead and lead[3] == "new":
        db.set_status(uid, "bad", reason)


async def _ai_ok(g: dict, ev: dict) -> bool:
    """Clone / IP check for scan candidates (cached 30 min, falls back to rules if the AI is rate-limited)."""
    try:
        rv = await ai.review(g, ev, None)
    except Exception:
        return True          # AI outage never blocks a scan; Find owner re-checks later
    if rv and (rv.get("ip_risk") or rv.get("clone_risk")):
        ev["decline"] = f"AI: {rv.get('reason')}"
        _drop_from_queue(g["id"], ev["decline"])
        return False
    return True


_BAD_LABELS = {"", "[TITLE UNAVAILABLE]", "[UNKNOWN]", "[User]", "[Game Name]", "Unknown", "?"}


def _extract_dm_fields(r: Any) -> tuple[str, str, str | None, int | None]:
    if not r or not isinstance(r, dict):
        return "[User]", "[Game Name]", None, None
    c = r.get("contacts") or {}
    hook = (r.get("ai") or {}).get("hook") if isinstance(r.get("ai"), dict) else None
    game = r.get("game") or {}
    creator = game.get("creator") or {}
    raw_owner = str(c.get("owner_name") or creator.get("name") or "").strip()
    raw_game = str(game.get("name") or "").strip()
    owner = "[User]" if raw_owner in _BAD_LABELS else raw_owner
    game_name = "[Game Name]" if raw_game in _BAD_LABELS else raw_game
    return owner, game_name, hook, game.get("playing")


def dm_text(r: Any, variant: int | None = None) -> str:
    """Always safe generator for the personalized outreach script."""
    owner, game_name, hook, ccu = _extract_dm_fields(r)
    return scripts.opener(owner, game_name, hook, variant=variant, ccu=ccu)


def dm_variants(r: Any) -> list[str]:
    """Generates 5 distinct anti-spam pitch variations."""
    owner, game_name, hook, ccu = _extract_dm_fields(r)
    return scripts.all_openers(owner, game_name, hook, ccu=ccu)


async def run_scan(limit=8, only_new=True, fresh=False):
    if state["scanning"]:
        return []
    state["scanning"] = True
    state["error"] = ""
    state["last_new_games"] = 0
    if not state.get("_auto_scan"):
        sniper.SCAN_PROGRESS.update(active=True, pct=2, stage="Starting the scan", detail="", started=time.time())
    try:
        if fresh:
            # A manual scan sweeps Roblox now. pool() only starts a background refresh, which never finishes
            # on Vercel once the response is sent, so the Find page kept showing the old cache.
            before = {g.get("id") for g in (sniper._cache.get("games") or [])}
            try:
                await asyncio.wait_for(asyncio.shield(sniper.refresh_pool(rbx, force=True)), timeout=35.0)
            except Exception as e:  # noqa: BLE001
                print("scan refresh timeout/error:", e)
            state["last_new_games"] = sum(1 for g in (sniper._cache.get("games") or []) if g.get("id") not in before)
            # Breakouts: re-check the watchlist games checked longest ago. On Vercel this is the only thing
            # that updates them (watch.loop only runs on the PC). 150 keeps the scan under Roblox's ~500/min.
            try:
                import watch
                await asyncio.wait_for(watch.recheck(rbx, limit=150), timeout=12.0)
            except Exception as e:  # noqa: BLE001
                print("watch recheck during scan failed:", e)
        games = await sniper.pool(rbx, max_age=60)
        state["pool_size"] = len(games)
        sniper.progress(76, "Matching games to your views", f"{len(games):,} qualifying games in the pool")
        pre, used = [], set()
        for v in sniper.PRIORITY:
            for g, e, gr in sniper.apply(v, games):
                if g["id"] in used:
                    continue
                if db.is_dismissed(g["id"]):
                    continue
                used.add(g["id"])
                pre.append((v, g))

        # Identify fresh candidates that are not yet in pipeline leads
        fresh_pre = [(v, g) for v, g in pre if not db.get_lead(g["id"])]

        # If fresh candidates run low, actively crawl fresh charts and emerging searches
        attempts = 0
        while len(fresh_pre) < limit and attempts < (0 if fresh else 2):  # a manual scan already swept once
            attempts += 1
            games = await sniper.refresh_pool(rbx, force=True)
            state["pool_size"] = len(games)
            for v in sniper.PRIORITY:
                for g, e, gr in sniper.apply(v, games):
                    if g["id"] in used:
                        continue
                    if db.is_dismissed(g["id"]):
                        continue
                    used.add(g["id"])
                    pre.append((v, g))
            fresh_pre = [(v, g) for v, g in pre if not db.get_lead(g["id"])]

        # Rank fresh candidates by trained ML Picker score first so the best-fit deals reach your queue immediately
        import picker
        picker.ensure_trained()

        def _cand_rank(item):
            _, g = item
            try:
                ai_s = picker.score(g).get("ai_score", 50)
            except Exception:
                ai_s = 50
            return (-ai_s, -sniper.efficiency(g))

        sniper.progress(80, "Ranking candidates with your AI picker", f"{len(fresh_pre):,} new candidates")
        fresh_pre.sort(key=_cand_rank)

        # Prioritize un-added candidates FIRST so every scan actively adds new games to pipeline!
        existing_pre = [(v, g) for v, g in pre if db.get_lead(g["id"])]
        candidates = fresh_pre if only_new else (fresh_pre + existing_pre)

        out = []
        new_leads_added = 0
        for v, g in candidates:
            sniper.progress(82 + 16 * min(1.0, len(out) / max(1, limit)), "Checking the best candidates",
                            f"{g.get('name') or 'Game'} · {len(out)} of {limit} picked")
            is_new = not db.get_lead(g["id"])
            # Fast candidate screening: skip obvious ultra-low-fit clones/slop before hitting LLM quota
            if is_new and picker.STATE.get("n", 0) >= 60:
                try:
                    if picker.score(g).get("ai_score", 50) < 22:
                        continue
                except Exception:
                    pass
            # Fast candidate screening: deep=False skips heavy contacts/gamepasses/AI HTTP bursts
            r = await analyze(g["id"], g, deep=False)
            # Only invoke OpenRouter AI screening on promising new leads (conserving daily quota)
            need_ai = is_new and (r is not None) and (not r["ev"]["decline"]) and ((r["ev"].get("ai_match") or 50) >= 45 or (r["ev"].get("score") or 0) >= 55)
            if r and not r["ev"]["decline"] and (not need_ai or await _ai_ok(g, r["ev"])):
                r["view"] = sniper.VIEWS[v][0]
                r["view_key"] = v
                db.upsert_lead(g["id"], g["name"], r["ev"]["score"])
                if is_new:
                    new_leads_added += 1
                out.append(r)
            if len(out) >= limit:
                break
            
        state["last_found"] = [r["game"]["id"] for r in out]
        state["last_added"] = new_leads_added
        state["last_scan_msg"] = f"{new_leads_added} new games added to pipeline" if new_leads_added > 0 else "0 new games added (all matching games already in pipeline)"
        state["games_analyzed"] = len(used)
        return out
    except Exception as e:
        state["error"] = str(e)
        print("Scout run_scan error:", e)
        return []
    finally:
        state["scanning"] = False
        state["last_scan"] = int(time.time())
        if sniper.SCAN_PROGRESS["active"]:
            sniper.SCAN_PROGRESS.update(active=False, pct=100, stage="Done")
