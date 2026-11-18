"""Fast, beautiful, real-time web dashboard for Dashy."""
import asyncio
import json
import os
import time
from urllib.parse import quote
from aiohttp import web

import auth
import config
import db
import engine
import scripts
import picker
import watch
import pipeline
import sniper
from engine import analyze, dm_text, dm_variants, rbx, run_scan, state

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


_bot_module = None

def set_bot(b):
    global _bot_module
    _bot_module = b

def get_bot():
    global _bot_module
    if _bot_module and hasattr(_bot_module, "client"):
        return _bot_module
    import sys
    main = sys.modules.get("__main__")
    if main and hasattr(main, "client"):
        return main
    try:
        import bot
        if hasattr(bot, "client"):
            return bot
    except Exception:
        pass
    return None


async def handle_index(request: web.Request) -> web.Response:
    with open(os.path.join(BASE_DIR, "templates", "index.html"), encoding="utf-8") as f:
        return web.Response(
            text=f.read(),
            content_type="text/html",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0"
            }
        )


async def api_status(request: web.Request) -> web.Response:
    n, total_deals, total_cuts = db.deal_totals()
    leads = db.leads()
    status_counts = {}
    for _, _, _, st in leads:
        status_counts[st] = status_counts.get(st, 0) + 1

    return web.json_response({
        "state": state,
        "deals": {
            "count": n,
            "total": total_deals,
            "commissions": total_cuts,
        },
        "training": db.feedback_stats(),
        "lead_counts": status_counts,
        "total_leads": len(leads),
        "views": {k: v[0] for k, v in sniper.VIEWS.items()},
    })


async def api_games(request: web.Request) -> web.Response:
    view = request.query.get("view", "rare")
    if view not in sniper.VIEWS:
        view = "rare"

    sort = request.query.get("sort", "").strip().lower() or None
    if sort not in ("best", "eff", "ccu", "growth", "visits", "visits_asc"):
        sort = None
    effective_sort = sort or sniper.VIEW_RULES[view]["sort"]

    show_contacted = request.query.get("show_contacted", "0").lower() in ("1", "true")
    try:
        page = int(request.query.get("page", 1))
    except Exception:
        page = 1
    try:
        page_size = int(request.query.get("page_size", 24))
    except Exception:
        page_size = 24
    if page < 1:
        page = 1
    if page_size < 1 or page_size > 100:
        page_size = 24

    games = await sniper.pool(rbx)
    filtered = sniper.apply(view, games, sort=sort)
    rejected_set = db.all_rejected_uids()

    all_qualifying = []
    for item in filtered:
        g = item[0]
        if g["id"] in rejected_set or db.is_game_rejected(g["id"]):
            continue
        ccu = g.get("playing") or 0
        v = g.get("visits") or 0
        if v > config.MAX_VISITS or ccu < config.MIN_CCU:
            continue
        lead = db.get_lead(g["id"])
        if not show_contacted and lead and lead[3] == "contacted":
            continue

        e = item[1]
        gr = item[2] if len(item) > 2 else 0

        # Quick summary for the grid
        all_qualifying.append({
            "id": g["id"],
            "name": g.get("name", "Unknown"),
            "placeId": g.get("rootPlaceId"),
            "ccu": g.get("playing", 0),
            "visits": g.get("visits", 0),
            "eff": round(e, 2),
            "efficiency": round(e, 2),
            "growth": round(gr, 2),
            "creator": g.get("creator", {}),
            "lead_status": lead[3] if lead else None,
            "lead_score": lead[2] if lead else None,
        })

    total_qualifying = len(all_qualifying)
    total_pages = (total_qualifying + page_size - 1) // page_size if total_qualifying else 1
    if total_pages > 0 and page > total_pages:
        page = ((page - 1) % total_pages) + 1

    start_idx = (page - 1) * page_size
    out = all_qualifying[start_idx:start_idx + page_size]

    return web.json_response({
        "view": view,
        "sort": effective_sort,
        "games": out,
        "total": len(out),
        "total_qualifying": total_qualifying,
        "page": page,
        "total_pages": total_pages,
        "pool_size": len(games)
    })


async def _warm_last_viewed(uid: int):
    """Pre-warm deep analysis + owner lookup in the background when a user clicks a game."""
    try:
        r = await analyze(uid, deep=True)
        if not r:
            return
        if db.get_lead(uid):
            pipeline.save_intel(uid, r)
        # Only update last_viewed_meta if the user hasn't clicked a different game meanwhile
        cur = db.get_last_viewed_game()
        if cur.get("uid") == uid:
            g = r["game"]
            c = r.get("contacts") or {}
            db.set_last_viewed_game(
                uid,
                game=g,
                owner=c.get("owner_name") or "",
                place_id=g.get("rootPlaceId"),
                ccu=g.get("playing"),
            )
    except Exception as e:
        print("warm_last_viewed note:", e)


async def api_last_viewed(request: web.Request) -> web.Response:
    """Record or inspect the game the user clicked/selected on the website."""
    if request.method == "GET":
        return web.json_response(db.get_last_viewed_game())
    try:
        body = await request.json()
    except Exception:
        body = {}
    target = str(body.get("target") or "").strip()
    uid_raw = body.get("uid")
    uid = None
    if uid_raw is not None and str(uid_raw).strip():
        try:
            uid = int(str(uid_raw).replace("u:", "").strip())
        except ValueError:
            uid = None
    if uid is None and target:
        uid = await rbx.universe_from_input(target)

    ccu_raw = body.get("ccu")
    try:
        ccu_val = int(ccu_raw) if ccu_raw is not None else None
    except (TypeError, ValueError):
        ccu_val = None
    place_raw = body.get("placeId") or body.get("place_id")
    try:
        place_val = int(place_raw) if place_raw is not None else None
    except (TypeError, ValueError):
        place_val = None

    meta = db.set_last_viewed_game(
        uid,
        name=str(body.get("name") or ""),
        owner=str(body.get("owner") or ""),
        place_id=place_val,
        ccu=ccu_val,
        raw_target=target,
    )
    if uid:
        asyncio.create_task(_warm_last_viewed(uid))
    return web.json_response(meta)


async def api_deep_analyze(request: web.Request) -> web.Response:
    uid_str = request.query.get("uid")
    if not uid_str or not uid_str.isdigit():
        return web.json_response({"error": "Missing or invalid uid"}, status=400)
    uid = int(uid_str)
    db.set_last_viewed_game(uid)
    r = await analyze(uid, deep=True)
    if not r:
        return web.json_response({"error": "Game not found"}, status=404)
    if db.get_lead(uid):
        pipeline.save_intel(uid, r)

    # Format analysis for web frontend
    g = r["game"]
    ev = r["ev"]
    c = r["contacts"] or {}
    if db.get_last_viewed_game().get("uid") == uid:
        db.set_last_viewed_game(uid, game=g, owner=c.get("owner_name") or "")
    ai_rev = r["ai"] or {}
    pitch_vars = dm_variants(r)
    lead = db.get_lead(uid)

    return web.json_response({
        "uid": uid,
        "game": g,
        "ev": ev,
        "ai": ai_rev,
        "contacts": c,
        "pitch": pitch_vars[0] if pitch_vars else dm_text(r),
        "pitch_variants": pitch_vars,
        "stats_script": scripts.stats_request(),
        "stats_variants": scripts.INTERESTED_TEMPLATES,
        "status": lead[3] if lead else "new",
        "icon": await rbx.icon(uid),
        "other_games": r.get("other_games", []),
    })


async def api_scout_url(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        target = body.get("target", "").strip()
    except Exception:
        target = ""

    if not target:
        return web.json_response({"error": "Target game link or ID required"}, status=400)
    db.set_last_viewed_game(raw_target=target)

    uid = await rbx.universe_from_input(target)
    if not uid:
        return web.json_response({"error": "Could not resolve Roblox universe ID"}, status=400)

    db.set_last_viewed_game(uid)
    r = await analyze(uid, deep=True, force=True)
    if not r:
        return web.json_response({"error": "Game not found"}, status=404)

    db.set_last_viewed_game(uid, game=r["game"], owner=(r.get("contacts") or {}).get("owner_name") or "")

    # Only games that pass the checks go into the outreach queue
    if not r["ev"]["decline"]:
        db.upsert_lead(uid, r["game"]["name"], r["ev"]["score"])
        pipeline.save_intel(uid, r)
    pitch_vars = dm_variants(r)
    return web.json_response({
        "uid": uid,
        "game": r["game"],
        "ev": r["ev"],
        "ai": r["ai"] or {},
        "contacts": r["contacts"] or {},
        "pitch": pitch_vars[0] if pitch_vars else dm_text(r),
        "pitch_variants": pitch_vars,
        "stats_script": scripts.stats_request(),
        "stats_variants": scripts.INTERESTED_TEMPLATES,
        "icon": await rbx.icon(uid),
        "other_games": r.get("other_games", []),
    })


async def api_scan(request: web.Request) -> web.Response:
    if state["scanning"]:
        return web.json_response({
            "status": "already_running",
            "added": 0,
            "message": "Scan already in progress. Please wait a moment..."
        })

    found = await run_scan(limit=8, only_new=False)
    added = state.get("last_added", 0)
    total_leads = len(db.leads())
    msg = (
        f"Scan complete: {added} new games added to pipeline ({total_leads} total in pipeline)!"
        if added > 0
        else f"Scan complete: 0 new games added (all matching games already in pipeline, {total_leads} total)."
    )
    return web.json_response({
        "status": "completed",
        "added": added,
        "total_leads": total_leads,
        "found_count": len(found),
        "message": msg
    })


async def api_leads(request: web.Request) -> web.Response:
    st = request.query.get("status", "active")
    sort = request.query.get("sort", "score").strip().lower()
    if sort not in ("score", "ccu"):
        sort = "score"
    rows = db.leads(st)
    out = []
    for u, n, sc, s in rows:
        info = pipeline.game_info(u)
        out.append({
            "uid": u,
            "name": n,
            "score": sc,
            "status": s,
            "ccu": info.get("ccu") or 0,
            "visits": info.get("visits") or 0,
        })
    if sort == "ccu":
        out.sort(key=lambda x: (-(x.get("ccu") or 0), -(x.get("score") or 0)))
    return web.json_response({"leads": out, "filter": st, "sort": sort, "total": len(out)})


async def api_update_lead(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        uid = int(body["uid"])
        status = str(body["status"])
        notes = str(body.get("notes", ""))
        name = str(body.get("name", "")).strip() or None
    except Exception:
        return web.json_response({"error": "Invalid payload"}, status=400)

    db.set_status(uid, status, notes, name=name)
    if status == "contacted":
        pipeline.claim(uid, _user_id(request))
    return web.json_response({"ok": True, "uid": uid, "status": status})


def _user_id(request: web.Request) -> int | None:
    u = request.get("user") or {}
    return int(u["id"]) if u.get("id") else None


async def api_delete_lead(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        uid = int(body["uid"])
    except Exception:
        return web.json_response({"error": "Invalid payload"}, status=400)

    db.delete_lead(uid)
    sniper.purge_bad_from_cache()
    return web.json_response({"ok": True, "uid": uid, "total": len(db.leads())})


async def api_deals(request: web.Request) -> web.Response:
    n, total_deals, total_cuts = db.deal_totals()
    rows = db.recent_deals(50)
    deals = [
        {"id": d, "game": g, "amount": a, "my_cut": c, "user": u, "ts": ts}
        for d, g, a, c, u, ts in rows
    ]
    return web.json_response({
        "count": n,
        "total": total_deals,
        "commissions": total_cuts,
        "deals": deals,
    })


async def api_add_deal(request: web.Request) -> web.Response:
    try:
        b = await request.json()
        game = str(b.get("game", "")).strip()
        amount_raw = b.get("amount")
        amount = float(amount_raw) if amount_raw is not None else 0.0
        cut_raw = b.get("my_cut")
        my_cut = float(cut_raw) if cut_raw else 0.0
        user_name = str(b.get("user_name", config.SCOUT_NAME)).strip() or config.SCOUT_NAME
        note = str(b.get("note", "")).strip()
    except Exception as e:
        return web.json_response({"error": f"Invalid deal data: {e}"}, status=400)

    if not game:
        return web.json_response({"error": "Please enter a game name or Roblox link"}, status=400)
    if amount <= 0:
        return web.json_response({"error": "Deal amount must be greater than $0"}, status=400)

    # If it's a URL or placeId, resolve real title with short timeout so it never hangs
    if "roblox.com" in game or game.isdigit():
        try:
            uid = await asyncio.wait_for(rbx.universe_from_input(game), timeout=4.0)
            if uid:
                gl = await asyncio.wait_for(rbx.games([uid]), timeout=4.0)
                if gl:
                    game = gl[0]["name"]
                    db.save_games_meta([gl[0]])
                    db.upsert_lead(uid, game, 95, status="deal")
                    picker.remember(uid, 1, gl[0], source="deal")
                    _retrain_soon()
                else:
                    db.set_status(uid, "deal", f"closed ${amount:,.0f}")
                    picker.remember(uid, 1, source="deal")
                    _retrain_soon()
        except Exception:
            pass

    db.add_deal(game, amount, my_cut, 0, user_name, note)
    n, total_deals, total_cuts = db.deal_totals()

    # Broadcast to Discord channel if bot is running
    b = get_bot()
    try:
        if b and b.client.is_ready():
            asyncio.create_task(b.broadcast_deal(game, amount, my_cut, user_name, note))
    except Exception as e:
        print("Discord broadcast notice:", e)

    return web.json_response({
        "ok": True,
        "game": game,
        "totals": {"count": n, "total": total_deals, "commissions": total_cuts}
    })


async def api_delete_deal(request: web.Request) -> web.Response:
    try:
        b = await request.json()
        did = int(b["id"])
    except Exception:
        return web.json_response({"error": "Invalid id"}, status=400)

    db.delete_deal(did)
    return web.json_response({"ok": True})


async def api_teach(request: web.Request) -> web.Response:
    try:
        b = await request.json()
        uid = int(b["uid"])
        name = str(b.get("name", "Game"))
        verdict = str(b.get("verdict", "good")).lower()
        reason = str(b.get("reason", ""))
        ccu = int(b.get("ccu", 0))
        visits = int(b.get("visits", 0))
    except Exception:
        return web.json_response({"error": "Invalid payload"}, status=400)

    g = db.get_game_meta(uid) or db.get_game_cache(uid) or {"id": uid, "name": name, "playing": ccu, "visits": visits}
    picker.remember(uid, 1 if verdict == "good" else 0, g, source="pick")
    db.add_feedback(uid, name, verdict, reason, ccu, visits)
    # Automatically update lead status
    if verdict == "bad":
        db.set_status(uid, "bad", f"AI Trained: BAD ({reason})")
    elif not db.get_lead(uid):
        # A good pick goes into the outreach queue; it was NOT contacted yet
        db.upsert_lead(uid, name, 60)

    # If marked as bad pick, immediately purge from DB and in-memory sniper cache (games_meta is preserved!)
    if verdict == "bad":
        db.DB.execute("DELETE FROM games_cache WHERE universe_id=?", (uid,))
        db.DB.commit()
        sniper.purge_bad_from_cache()

    _retrain_soon()
    return web.json_response({"ok": True, "message": f"AI trained on {name} ({verdict})"})


async def api_refresh_learning(request: web.Request) -> web.Response:
    """Purge bad games and redo search with updated AI learning preferences."""
    view = request.query.get("view", "rare")
    if view not in sniper.VIEWS:
        view = "rare"

    # Step 1: Purge all bad games from DB cache and memory cache, then retrain ML Picker
    purged_db = db.purge_bad_games()
    purged_mem = sniper.purge_bad_from_cache()
    picker_st = picker.train()

    # Step 2: Redo pool search applying latest AI learning
    try:
        fresh_games = await asyncio.wait_for(sniper.refresh_pool(rbx, force=True), timeout=15.0)
    except Exception as e:
        print("Refresh pool timeout/error:", e)
        fresh_games = await sniper.pool(rbx)

    # Step 3: Apply active view filter with learning bonuses
    show_contacted = request.query.get("show_contacted", "0").lower() in ("1", "true")
    try:
        page = int(request.query.get("page", 1))
    except Exception:
        page = 1
    try:
        page_size = int(request.query.get("page_size", 24))
    except Exception:
        page_size = 24
    if page < 1:
        page = 1
    if page_size < 1 or page_size > 100:
        page_size = 24

    sort = request.query.get("sort", "").strip().lower() or None
    if sort not in ("best", "eff", "ccu", "growth", "visits", "visits_asc"):
        sort = None
    effective_sort = sort or sniper.VIEW_RULES[view]["sort"]

    filtered = sniper.apply(view, fresh_games, sort=sort)
    rejected_set = db.all_rejected_uids()

    all_qualifying = []
    for item in filtered:
        g = item[0]
        if g["id"] in rejected_set or db.is_game_rejected(g["id"]):
            continue
        ccu = g.get("playing") or 0
        v = g.get("visits") or 0
        if v > config.MAX_VISITS or ccu < config.MIN_CCU:
            continue
        lead = db.get_lead(g["id"])
        if not show_contacted and lead and lead[3] == "contacted":
            continue
        e = item[1]
        gr = item[2] if len(item) > 2 else 0

        all_qualifying.append({
            "id": g["id"],
            "name": g.get("name", "Unknown"),
            "placeId": g.get("rootPlaceId"),
            "ccu": g.get("playing", 0),
            "visits": g.get("visits", 0),
            "eff": round(e, 2),
            "efficiency": round(e, 2),
            "growth": round(gr, 2),
            "creator": g.get("creator", {}),
            "lead_status": lead[3] if lead else None,
            "lead_score": lead[2] if lead else None,
        })

    total_qualifying = len(all_qualifying)
    total_pages = (total_qualifying + page_size - 1) // page_size if total_qualifying else 1
    if total_pages > 0 and page > total_pages:
        page = ((page - 1) % total_pages) + 1

    start_idx = (page - 1) * page_size
    out = all_qualifying[start_idx:start_idx + page_size]

    stats = db.feedback_stats()
    pos_kw = db.learned_positive_keywords()

    return web.json_response({
        "ok": True,
        "message": f"AI Learning applied! Removed {purged_db + purged_mem} bad games. Re-searched pool ({len(fresh_games)} candidate games).",
        "purged_count": purged_db + purged_mem,
        "pool_size": len(fresh_games),
        "games": out,
        "total": len(out),
        "total_qualifying": total_qualifying,
        "page": page,
        "total_pages": total_pages,
        "view": view,
        "sort": effective_sort,
        "stats": stats,
        "picker_status": picker_st,
        "learned_positive_keywords": pos_kw[:20],
    })


async def api_training(request: web.Request) -> web.Response:
    stats = db.feedback_stats()
    recent = db.recent_feedback(50)
    items = [
        {"name": r[0], "verdict": r[1], "reason": r[2], "ccu": r[3], "visits": r[4], "ts": r[5], "id": r[6], "uid": r[7]}
        for r in recent
    ]
    return web.json_response({
        "stats": stats,
        "items": items,
    })


async def api_delete_feedback(request: web.Request) -> web.Response:
    try:
        b = await request.json()
        fid = int(b["id"])
    except Exception:
        return web.json_response({"error": "Invalid id"}, status=400)
    db.delete_feedback(fid)
    return web.json_response({"ok": True})


async def api_chat_reply(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        dev_msg = str(body.get("dev_message", "")).strip()
        game_name = str(body.get("game_name", "your game")).strip() or "your game"
        dev_name = str(body.get("dev_name", "there")).strip() or "there"
        context = str(body.get("context", "")).strip()
        uid_raw = body.get("uid")
    except Exception as e:
        return web.json_response({"error": "Invalid request payload"}, status=400)

    if not dev_msg:
        return web.json_response({"error": "Please enter what the developer said"}, status=400)

    if uid_raw and game_name == "your game":
        try:
            lead = db.get_lead(int(uid_raw))
            if lead:
                game_name = lead[1]
        except Exception:
            pass

    import ai
    res = await ai.negotiate_reply(dev_msg, game_name, dev_name, context)
    return web.json_response({
        "ok": True,
        "analysis": res.get("analysis", ""),
        "reply": res.get("reply", ""),
        "alt_reply": res.get("alt_reply", ""),
        "recommended_action": res.get("recommended_action", ""),
    })


async def api_get_alerts(request: web.Request) -> web.Response:
    alert_views = db.get_alert_views()
    tag_user = db.get_setting("discord_tag_user", config.DISCORD_TAG_USER)
    return web.json_response({
        "alert_views": alert_views,
        "tag_user": tag_user,
    })


async def api_toggle_alert(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        view = str(body.get("view", "rare")).strip()
    except Exception:
        return web.json_response({"error": "Invalid body"}, status=400)

    if view not in sniper.VIEWS:
        return web.json_response({"error": f"Invalid view: {view}"}, status=400)

    enabled = db.toggle_alert_view(view)
    alert_views = db.get_alert_views()
    tag_user = db.get_setting("discord_tag_user", config.DISCORD_TAG_USER)

    return web.json_response({
        "ok": True,
        "view": view,
        "enabled": enabled,
        "alert_views": alert_views,
        "tag_user": tag_user,
        "label": sniper.VIEWS[view][0],
    })


async def api_announce(request: web.Request) -> web.Response:
    """Manually announces a specific game or the top game from a section to Discord and tags user."""
    try:
        body = await request.json()
        view = str(body.get("view", "rare")).strip()
        uid = body.get("uid")
    except Exception:
        view = "rare"
        uid = None

    if view not in sniper.VIEWS:
        view = "rare"

    v_label = sniper.VIEWS[view][0]

    target_r = None
    if uid:
        try:
            uid = int(uid)
            target_r = await engine.analyze(uid, deep=True)
            if target_r:
                target_r["view"] = v_label
                target_r["view_key"] = view
        except Exception as e:
            print("api_announce analyze uid error:", e)

    if not target_r:
        games = await sniper.pool(rbx)
        filtered = sniper.apply(view, games)
        if not filtered:
            return web.json_response({"error": f"No games currently found in {v_label}"}, status=404)
        top_g = filtered[0][0]
        target_r = await engine.analyze(top_g["id"], top_g, deep=True)
        if target_r:
            target_r["view"] = v_label
            target_r["view_key"] = view

    if not target_r:
        return web.json_response({"error": "Failed to analyze game"}, status=500)

    b = get_bot()
    success = False
    try:
        if b and b.client.is_ready():
            success = await b.broadcast_announcement(
                target_r,
                view_name=v_label,
                note=f"📢 Verified game from **{v_label}** (broadcast via Web Dashboard):"
            )
        else:
            print(f"api_announce: Discord bot not ready (b={b}, is_ready={b.client.is_ready() if b else False})")
    except Exception as e:
        print("broadcast_announcement error:", e)

    tag_user = db.get_setting("discord_tag_user", config.DISCORD_TAG_USER)
    return web.json_response({
        "ok": success,
        "game": target_r["game"]["name"],
        "view": v_label,
        "view_key": view,
        "tagged_user": tag_user,
    })


async def api_find_discord(request: web.Request) -> web.Response:
    """Universal 100% legal, TOS-compliant Discord Contact Finder."""
    query = ""
    if request.method == "POST":
        try:
            body = await request.json()
            query = str(body.get("query", "")).strip()
        except Exception:
            pass
    if not query:
        query = str(request.query.get("query", "")).strip()

    if not query:
        return web.json_response({"error": "Missing query parameter"}, status=400)

    try:
        contacts = await rbx.find_discord_contacts(query)
        if isinstance(contacts, dict) and contacts.get("target_type") == "game":
            cg = contacts.get("game") or {}
            if cg.get("id"):
                db.set_last_viewed_game(
                    cg["id"],
                    name=cg.get("name") or contacts.get("name") or "",
                    owner=(contacts.get("owner") or {}).get("username") or "",
                    place_id=cg.get("root_place_id"),
                    ccu=cg.get("ccu"),
                )
        return web.json_response(contacts)
    except Exception as e:
        print("api_find_discord error:", e)
        return web.json_response({"error": str(e)}, status=500)


# ---------------- AI Picks ----------------
_train_task = {"t": None}


def _retrain_soon():
    """Debounced retrain on the event loop (the shared SQLite connection is not thread-safe)."""
    t = _train_task["t"]
    if t is not None and not t.done():
        t.cancel()

    async def _later():
        await asyncio.sleep(2)
        picker.train()
    _train_task["t"] = asyncio.create_task(_later())


async def api_picks(request: web.Request) -> web.Response:
    games = await sniper.pool(rbx)
    try:
        n = max(1, min(100, int(request.query.get("n", 30))))
    except ValueError:
        n = 30
    picker.ensure_trained()
    rows = picker.picks(games, n, request.query.get("sort", "payout"))
    return web.json_response({"status": picker.status(), "picks": rows, "pool": len(games)})


CLAUDE_PICKS_PATH = os.path.join(BASE_DIR, "claude_picks.json")


async def api_claude_picks(request: web.Request) -> web.Response:
    """Claude's hand-reviewed list of games to scout. Games you've since contacted, skipped or rejected drop out."""
    try:
        with open(CLAUDE_PICKS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return web.json_response({"picks": [], "generated": None, "method": []})
    hidden = set(db.all_rejected_uids())
    out = []
    for p in data.get("picks", []):
        lead = db.get_lead(p["uid"])
        st = (lead or {}).get("status") if isinstance(lead, dict) else (lead[3] if lead else None)
        if p["uid"] in hidden or st in ("contacted", "bad", "declined", "deal") or db.is_dismissed(p["uid"]):
            continue
        out.append({**p, "lead_status": st})
    import cloud_sync
    return web.json_response({**data, "shared": cloud_sync.enabled(), "picks": out, "total": len(data.get("picks", [])), "hidden": len(data.get("picks", [])) - len(out)})


async def api_picks_next(request: web.Request) -> web.Response:
    games = await sniper.pool(rbx)
    nxt = picker.next_to_label(games)
    return web.json_response({"game": nxt, "status": picker.status()})


async def api_picks_label(request: web.Request) -> web.Response:
    try:
        b = await request.json()
        uid, label = int(b["uid"]), int(bool(b["label"]))
        reason = str(b.get("reason", "")).strip() or ("AI training: good" if label else "AI training: bad")
    except Exception:
        return web.json_response({"error": "Invalid payload"}, status=400)
    g = db.get_game_meta(uid) or db.get_game_cache(uid) or {}
    picker.remember(uid, label, g or None, source="training")
    db.add_feedback(uid, g.get("name", ""), "good" if label else "bad", reason, g.get("playing") or 0, g.get("visits") or 0)
    if label:
        if not db.get_lead(uid):
            db.upsert_lead(uid, g.get("name", ""), 60)
    else:
        if db.get_lead(uid):
            db.set_status(uid, "bad", reason)
        sniper.purge_bad_from_cache()
    _retrain_soon()
    return web.json_response({"ok": True, "status": picker.status()})


async def api_picks_train(request: web.Request) -> web.Response:
    st = picker.train()
    return web.json_response(st)


# ---------------- Game details (everything about one game) ----------------
def _game_fast(uid: int) -> dict:
    """Everything we already have saved locally: answers in milliseconds, no Roblox calls."""
    g = db.get_game_cache(uid)
    w = db.DB.execute("SELECT status, base_ccu, added_ts, breakout_reason, name, place_id, creator, created, last_ccu, last_visits "
                      "FROM watchlist WHERE universe_id=?", (uid,)).fetchone()
    if not g and w:
        g = {"id": uid, "name": w[4], "rootPlaceId": w[5], "creator": {"name": w[6]}, "created": w[7],
             "playing": w[8], "visits": w[9]}
    if not g:
        lead = db.get_lead(uid)
        snap = db.DB.execute("SELECT ccu, visits FROM snapshots WHERE universe_id=? ORDER BY ts DESC LIMIT 1", (uid,)).fetchone()
        g = {"id": uid, "name": lead[1] if lead else f"Game {uid}", "playing": snap[0] if snap else 0,
             "visits": snap[1] if snap else 0, "creator": {}}
    cached = engine._cache.get(uid)
    r = cached[1] if cached else None
    intel = pipeline._row(uid).get("intel") if db.get_lead(uid) else {}
    contacts = (r or {}).get("contacts") or ({**intel, "owner_name": intel.get("owner")} if intel else {})
    lead = db.get_lead(uid)
    place = g.get("rootPlaceId")
    return {
        "uid": uid, "partial": True, "game": g, "ev": (r or {}).get("ev") or {"reasons": (intel or {}).get("reasons", []),
                                                                            "flags": (intel or {}).get("flags", []),
                                                                            "score": (intel or {}).get("score"),
                                                                            "decline": (intel or {}).get("decline"),
                                                                            "trend": (intel or {}).get("trend")},
        "ai": (r or {}).get("ai") or ({"reason": intel.get("ai")} if intel else {}),
        "contacts": contacts, "other_games": (r or {}).get("other_games") or (intel or {}).get("other_games") or [],
        "url": f"https://www.roblox.com/games/{place}" if place else f"https://www.roblox.com/games?universeId={uid}",
        "icon": None, "votes": None, "passes": None,
        "pick": picker.score(g),
        "lead_status": lead[3] if lead else None,
        "watch": {"status": w[0], "base_ccu": w[1], "added_ts": w[2], "reason": w[3]} if w else None,
        "history": [[ts, ccu] for ts, ccu, _ in db.history(uid, days=14)][-200:],
    }


async def api_game(request: web.Request) -> web.Response:
    try:
        uid = int(request.query.get("uid", ""))
    except ValueError:
        return web.json_response({"error": "Missing uid"}, status=400)
    is_prefetch = bool(request.query.get("prefetch"))
    if not is_prefetch:
        db.set_last_viewed_game(uid)
    if request.query.get("fast"):
        return web.json_response(_game_fast(uid))
    r = await analyze(uid, deep=True)
    if not r:
        return web.json_response({"error": "Game not found"}, status=404)
    g = r["game"]
    if not is_prefetch and db.get_last_viewed_game().get("uid") == uid:
        db.set_last_viewed_game(uid, game=g, owner=(r.get("contacts") or {}).get("owner_name") or "")
    if db.get_lead(uid):
        pipeline.save_intel(uid, r)
    votes = (await rbx.votes([uid])).get(uid) or {}
    passes = r.get("passes") or []
    lead = db.get_lead(uid)
    w = db.DB.execute("SELECT status, base_ccu, added_ts, breakout_reason FROM watchlist WHERE universe_id=?", (uid,)).fetchone()
    hist = db.history(uid, days=14)
    place = g.get("rootPlaceId")
    return web.json_response({
        "uid": uid, "game": g, "ev": r["ev"], "ai": r.get("ai") or {}, "contacts": r.get("contacts") or {},
        "other_games": r.get("other_games") or [],
        "url": f"https://www.roblox.com/games/{place}" if place else f"https://www.roblox.com/games?universeId={uid}",
        "icon": await rbx.icon(uid),
        "votes": {"up": votes.get("upVotes", 0), "down": votes.get("downVotes", 0)},
        "passes": [{"name": p.get("name") or p.get("displayName"), "price": p.get("price") or p.get("priceInRobux")} for p in passes][:20],
        "pick": picker.score(g),
        "lead_status": lead[3] if lead else None,
        "watch": {"status": w[0], "base_ccu": w[1], "added_ts": w[2], "reason": w[3]} if w else None,
        "history": [[ts, ccu] for ts, ccu, _ in hist][-200:],
    })


async def api_search(request: web.Request) -> web.Response:
    """Quick search (Ctrl+K): every game we know about, by name. Local only, instant."""
    q = (request.query.get("q") or "").strip()
    if len(q) < 2:
        return web.json_response({"results": []})
    like = f"%{q}%"
    seen, out = set(), []
    for uid, dj in db.DB.execute("SELECT universe_id, data_json FROM games_cache WHERE data_json LIKE ? LIMIT 60", (like,)):
        g = json.loads(dj)
        if q.lower() in (g.get("name") or "").lower() or q.lower() in ((g.get("creator") or {}).get("name") or "").lower():
            seen.add(uid)
            out.append({"uid": uid, "name": g.get("name"), "creator": (g.get("creator") or {}).get("name"),
                        "ccu": g.get("playing") or 0, "where": "scanned"})
    for uid, name, creator, ccu, st in db.DB.execute(
            "SELECT universe_id, name, creator, last_ccu, status FROM watchlist WHERE name LIKE ? OR creator LIKE ? LIMIT 30", (like, like)):
        if uid not in seen:
            seen.add(uid)
            out.append({"uid": uid, "name": name, "creator": creator, "ccu": ccu or 0, "where": "watchlist"})
    for uid, name, status in db.DB.execute("SELECT universe_id, name, status FROM leads WHERE name LIKE ? LIMIT 30", (like,)):
        if uid not in seen:
            seen.add(uid)
            out.append({"uid": uid, "name": name, "creator": "", "ccu": 0, "where": status})
    leads = {r[0]: r[1] for r in db.DB.execute("SELECT universe_id, status FROM leads")}
    for r in out:
        r["status"] = leads.get(r["uid"])
    out.sort(key=lambda r: (not (r["name"] or "").lower().startswith(q.lower()), -(r["ccu"] or 0)))
    return web.json_response({"results": out[:12]})


# ---------------- Watchlist ----------------
async def api_watch(request: web.Request) -> web.Response:
    if request.method == "POST":
        b = await request.json()
        if b.get("action") == "seen":
            watch.mark_seen()
        elif b.get("action") == "check":
            asyncio.create_task(watch.cycle(rbx))
        elif b.get("action") == "seed":
            games = await sniper.pool(rbx)
            n = watch.consider(games)
            return web.json_response({"added": n})
    return web.json_response(watch.summary())


# ---------------- Scan views ----------------
async def api_views(request: web.Request) -> web.Response:
    if request.method == "POST":
        try:
            b = await request.json()
            rules = sniper.reset_views() if b.get("reset") else sniper.save_views(b.get("views") or {})
        except (ValueError, TypeError) as e:
            return web.json_response({"error": f"Invalid value: {e}"}, status=400)
    else:
        rules = sniper.VIEW_RULES
    return web.json_response({"views": rules, "notes": sniper.RESEARCH_NOTES, "recommended": sniper.RECOMMENDED_VIEWS,
                              "min_ccu": config.MIN_CCU, "max_visits": config.MAX_VISITS})


# ---------------- Outreach Desk ----------------


def _page(name: str) -> web.Response:
    with open(os.path.join(BASE_DIR, "templates", name), encoding="utf-8") as f:
        return web.Response(text=f.read(), content_type="text/html",
                            headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


async def handle_app(request: web.Request) -> web.Response:
    return _page("app.html")


async def handle_desk(request: web.Request) -> web.Response:
    raise web.HTTPFound("/#outreach")


async def api_get_settings(request: web.Request) -> web.Response:
    return web.json_response({"settings": db.user_settings(), "studios": pipeline.studios()})


async def api_save_settings(request: web.Request) -> web.Response:
    try:
        b = await request.json()
        changed = b.get("values") or {}
        for k, v in changed.items():
            db.save_user_setting(k, v)
    except (KeyError, ValueError, TypeError) as e:
        return web.json_response({"error": f"Invalid value: {e}"}, status=400)
    # Limits changed -> drop cached pool entries that no longer qualify
    sniper.purge_bad_from_cache()
    return web.json_response({"ok": True, "settings": db.user_settings()})


_icon_cache: dict[int, str | None] = {}


async def api_icons(request: web.Request) -> web.Response:
    """Batch game icons (public thumbnails API, one request per 50 games, cached in memory)."""
    ids = [int(x) for x in request.query.get("ids", "").split(",") if x.strip().isdigit()][:100]
    need = [i for i in ids if i not in _icon_cache]
    for k in range(0, len(need), 50):
        chunk = need[k:k + 50]
        d = await rbx.get("https://thumbnails.roblox.com/v1/games/icons",
                          universeIds=",".join(map(str, chunk)), size="150x150", format="Png")
        got = {i["targetId"]: i.get("imageUrl") for i in (d or {}).get("data", [])}
        for i in chunk:
            _icon_cache[i] = got.get(i)
    return web.json_response({str(i): _icon_cache.get(i) for i in ids},
                             headers={"Cache-Control": "max-age=3600"})


async def api_desk(request: web.Request) -> web.Response:
    try:
        n = max(1, min(200, int(request.query.get("n", 40))))
    except ValueError:
        n = 40
    sort = request.query.get("sort", "fit").strip().lower()
    if sort not in ("fit", "ccu"):
        sort = "fit"
    return web.json_response(pipeline.board(queue_size=n, sort=sort, user_id=_user_id(request)))


async def api_desk_action(request: web.Request) -> web.Response:
    """Single endpoint for desk actions. None of these send a Discord message."""
    try:
        b = await request.json()
        act = str(b.get("action"))
        uid = int(b["uid"]) if b.get("uid") is not None else None
    except Exception:
        return web.json_response({"error": "Invalid payload"}, status=400)

    if uid is not None and act in ("opener", "followup", "opener_all", "sent", "replied", "proof", "ticket") and not b.get("prefetch"):
        db.set_last_viewed_game(uid, owner=str(b.get("owner") or ""))

    if act == "opener":
        return web.json_response(pipeline.opener_for(uid))
    if act == "followup":
        return web.json_response(pipeline.followup_for(uid))
    if act == "sent":
        return web.json_response(pipeline.log_sent(
            uid, str(b.get("kind", "opener")), int(b.get("variant", 0)),
            str(b.get("account", "main")), str(b.get("owner", "")), str(b.get("contact", "")),
            user_id=_user_id(request)))
    if act == "replied":
        pipeline.mark_replied(uid)
        _retrain_soon()
        return web.json_response({"ok": True, "go_to": scripts.GO_TO, "studios_q": scripts.STUDIOS_QUESTION})
    if act == "status":
        db.set_status(uid, str(b["status"]), str(b.get("notes", "")))
        if str(b["status"]) == "contacted":
            pipeline.claim(uid, _user_id(request))
        _retrain_soon()
        return web.json_response({"ok": True})
    if act == "update":
        return web.json_response(pipeline.update(uid, **(b.get("fields") or {})))
    if act == "proof":
        return web.json_response({"text": pipeline.progress_proof(uid)})
    if act == "ticket":
        return web.json_response({"text": pipeline.ticket(uid, str(b["studio"]))})
    if act == "submitted":
        return web.json_response(pipeline.mark_submitted(uid, str(b["studio"]), bool(b.get("on", True))))
    if act == "save_studio":
        pipeline.save_studio(str(b["name"]), str(b.get("wants", "")))
        return web.json_response({"studios": pipeline.studios()})
    if act == "delete_studio":
        pipeline.delete_studio(str(b["name"]))
        return web.json_response({"studios": pipeline.studios()})
    if act == "prefetch":
        asyncio.create_task(pipeline.prefetch_once())
        return web.json_response({"ok": True, "prefetch": pipeline.PREFETCH})
    if act == "opener_all":
        info = pipeline.game_info(uid)
        o = pipeline._row(uid)
        owner = o["owner"] or info["creator"] or "there"
        return web.json_response({"texts": scripts.all_openers(owner, info["name"], ccu=info["ccu"]),
                                  "names": scripts.OPENER_NAMES})
    if act == "scripts":
        return web.json_response({"go_to": scripts.GO_TO, "studios_q": scripts.STUDIOS_QUESTION,
                                  "stats": scripts.stats_request(), "partners": scripts.PARTNERS_REPLY})
    return web.json_response({"error": f"Unknown action {act}"}, status=400)


@web.middleware
async def _compress(request: web.Request, handler):
    """gzip the page and JSON (they shrink ~80%), so the browser gets them faster."""
    resp = await handler(request)
    if isinstance(resp, web.Response) and "gzip" in request.headers.get("Accept-Encoding", "") \
            and (resp.content_type or "").startswith(("text/", "application/json")) \
            and resp.body is not None and len(resp.body) > 1024:
        resp.enable_compression(web.ContentCoding.gzip)
    return resp


async def api_dmbot(request):
    import dm_bot
    lv = db.get_last_viewed_game()
    return web.json_response({**{k: v for k, v in dm_bot.state.items() if not k.startswith("_")},
                              "last_game": lv.get("name") or lv.get("target") or dm_bot.last_viewed(),
                              "last_target": lv.get("target") or dm_bot.last_viewed(),
                              "last_uid": lv.get("uid"),
                              "last_owner": lv.get("owner") or "",
                              "last_viewed": lv,
                              "invite": dm_bot.invite_url(), "history": dm_bot.recent_dms(30)})


async def api_dmbot_generate(request):
    import dm_bot
    body = await request.json()
    m = await dm_bot.build_message(str(body.get("game", "")), body.get("kind", "opener"), body.get("user", ""))
    dm_bot.log_dm(m["uid"], m["game"], m["owner"], m["kind"], m["text"], "website")
    return web.json_response(m)


# ---------------- Owner analytics packs (/analytics in Discord posts them) ----------------
async def handle_analytics_page(request):
    return _page("analytics.html")


async def api_analytics(request):
    import analytics
    return web.json_response({"sections": [{"key": k, "label": l, "hint": h} for k, l, h in analytics.SECTIONS],
                              "packs": analytics.list_packs(), "request_text": analytics.OWNER_REQUEST,
                              "partners": analytics.PARTNERS})


async def api_analytics_pack(request):
    import analytics
    if request.method == "GET":
        try:
            p = analytics.get_pack(int(request.query.get("id", "0")))
        except ValueError:
            p = None
        return web.json_response(p or {"error": "Not found"}, status=200 if p else 404)
    b = await request.json()
    act = b.get("action", "create")
    if act == "create":
        if not str(b.get("game", "")).strip():
            return web.json_response({"error": "Enter a game link, ID or name"}, status=400)
        return web.json_response(await analytics.create_pack(str(b["game"]), rbx))
    if act == "update":
        return web.json_response(analytics.update_pack(int(b["id"]), name=b.get("name"),
                                                       offers=b.get("offers"), notes=b.get("notes")))
    if act == "delete":
        analytics.delete_pack(int(b["id"]))
        return web.json_response({"ok": True})
    if act == "delete_file":
        analytics.delete_file(int(b["file_id"]))
        return web.json_response({"ok": True})
    return web.json_response({"error": f"Unknown action {act}"}, status=400)


async def api_analytics_upload(request):
    import analytics
    reader = await request.multipart()
    pack_id, section, saved = None, None, []
    try:
        while (part := await reader.next()) is not None:
            if part.name == "pack_id":
                pack_id = int(await part.text())
            elif part.name == "section":
                section = (await part.text()).strip()
            elif part.name == "file" and pack_id and section:
                data = await part.read(decode=False)
                if data:
                    saved.append(analytics.add_file(pack_id, section, part.filename or "screenshot.png", bytes(data)))
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response({"ok": True, "files": saved})


async def api_analytics_file(request):
    import analytics
    fp = analytics.file_path(int(request.match_info["fid"]))
    if not fp:
        raise web.HTTPNotFound()
    return web.FileResponse(fp[0], headers={"Cache-Control": "max-age=86400"})


_PUBLIC_PATHS = {
    "/login",
    "/register",
    "/signup",
    "/favicon.ico",
    "/api/auth/me",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/logout",
}


def _is_https(request: web.Request) -> bool:
    if request.secure:
        return True
    return request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower() == "https"


def _set_auth_cookie(resp: web.StreamResponse, token: str, max_age: int, request: web.Request) -> None:
    resp.set_cookie(
        auth.COOKIE_NAME,
        token,
        max_age=max_age,
        path="/",
        httponly=True,
        samesite="Lax",
        secure=_is_https(request),
    )


_PULL_LOCK: asyncio.Lock | None = None


async def _pull_marks():
    """Bring in contacted/skip marks made on the other site or another server (Turso). Throttled to every
    few seconds. Requests that arrive while a pull is running wait for it instead of reading the old
    local copy, which is what made a game you marked contacted show up again after a refresh."""
    global _PULL_LOCK
    import cloud_sync
    if not cloud_sync.enabled():
        return
    if _PULL_LOCK is None:
        _PULL_LOCK = asyncio.Lock()
    async with _PULL_LOCK:
        try:
            await asyncio.get_running_loop().run_in_executor(None, cloud_sync.pull)
        except Exception as e:
            print("marks pull error:", e)


async def _pull_marks_loop():
    while True:
        await _pull_marks()
        await asyncio.sleep(10)


@web.middleware
async def _auth_middleware(request: web.Request, handler):
    if request.path.startswith("/api/"):
        await _pull_marks()
    user = auth.verify_session_cookie(request.cookies.get(auth.COOKIE_NAME))
    request["user"] = user
    if request.path in _PUBLIC_PATHS:
        return await handler(request)
    if user is None:
        if request.path.startswith("/api/"):
            return web.json_response(
                {"error": "Authentication required", "login_url": "/login"},
                status=401,
                headers={"Cache-Control": "no-store"},
            )
        nxt = auth.safe_next_url(request.rel_url.human_repr())
        raise web.HTTPFound(f"/login?next={quote(nxt, safe='/')}")
    return await handler(request)


async def handle_login(request: web.Request) -> web.Response:
    return _page("login.html")


async def api_auth_me(request: web.Request) -> web.Response:
    user = request.get("user")
    return web.json_response(
        {"authenticated": user is not None, "user": user, "users_count": auth.users_count()},
        headers={"Cache-Control": "no-store"},
    )


async def api_auth_register(request: web.Request) -> web.Response:
    return web.json_response({"error": "Sign-up is closed. Pick detrix or nexxt."}, status=403,
                             headers={"Cache-Control": "no-store"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    try:
        user = auth.create_user(
            username=str(body.get("username") or ""),
            password=str(body.get("password") or ""),
            email=str(body.get("email") or ""),
            display_name=str(body.get("display_name") or ""),
            scout_name=str(body.get("scout_name") or ""),
            discord_tag=str(body.get("discord_tag") or ""),
        )
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400, headers={"Cache-Control": "no-store"})

    remember = bool(body.get("remember", True))
    tok, ttl = auth.create_session(user, remember=remember)
    resp = web.json_response({"ok": True, "user": user}, headers={"Cache-Control": "no-store"})
    _set_auth_cookie(resp, tok, ttl, request)
    return resp


async def api_auth_login(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        body = {}
    ident = str(body.get("username") or body.get("email") or "").strip()
    user = auth.team_user(ident)   # just detrix or nexxt, no password
    if not user:
        return web.json_response(
            {"error": "Pick detrix or nexxt."},
            status=401,
            headers={"Cache-Control": "no-store"},
        )
    remember = bool(body.get("remember", True))
    tok, ttl = auth.create_session(user, remember=remember)
    resp = web.json_response({"ok": True, "user": user}, headers={"Cache-Control": "no-store"})
    _set_auth_cookie(resp, tok, ttl, request)
    return resp


async def api_auth_logout(request: web.Request) -> web.Response:
    auth.delete_session_cookie(request.cookies.get(auth.COOKIE_NAME))
    resp = web.json_response({"ok": True}, headers={"Cache-Control": "no-store"})
    resp.del_cookie(auth.COOKIE_NAME, path="/")
    return resp


async def api_auth_profile(request: web.Request) -> web.Response:
    user = request.get("user")
    if not user:
        return web.json_response({"error": "Authentication required"}, status=401)
    if request.method == "GET":
        return web.json_response({"user": user}, headers={"Cache-Control": "no-store"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    try:
        updated = auth.update_profile(
            user["id"],
            display_name=body.get("display_name"),
            email=body.get("email"),
            scout_name=body.get("scout_name"),
            discord_tag=body.get("discord_tag"),
            bio=body.get("bio"),
            current_password=body.get("current_password"),
            new_password=body.get("new_password"),
        )
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400, headers={"Cache-Control": "no-store"})

    tok, ttl = auth.create_session(updated, remember=True)
    resp = web.json_response({"ok": True, "user": updated}, headers={"Cache-Control": "no-store"})
    _set_auth_cookie(resp, tok, ttl, request)
    return resp


def create_app() -> web.Application:
    app = web.Application(middlewares=[_compress, _auth_middleware], client_max_size=60 * 1024 * 1024)
    app.router.add_get("/login", handle_login)
    app.router.add_get("/register", handle_login)
    app.router.add_get("/signup", handle_login)
    app.router.add_get("/api/auth/me", api_auth_me)
    app.router.add_post("/api/auth/register", api_auth_register)
    app.router.add_post("/api/auth/login", api_auth_login)
    app.router.add_post("/api/auth/logout", api_auth_logout)
    app.router.add_get("/api/auth/profile", api_auth_profile)
    app.router.add_post("/api/auth/profile", api_auth_profile)
    app.router.add_get("/analytics", handle_analytics_page)
    app.router.add_get("/api/analytics", api_analytics)
    app.router.add_get("/api/analytics/pack", api_analytics_pack)
    app.router.add_post("/api/analytics/pack", api_analytics_pack)
    app.router.add_post("/api/analytics/upload", api_analytics_upload)
    app.router.add_get("/api/analytics/file/{fid}", api_analytics_file)
    app.router.add_get("/api/dmbot", api_dmbot)
    app.router.add_post("/api/dmbot", api_dmbot_generate)
    app.router.add_get("/api/last_viewed", api_last_viewed)
    app.router.add_post("/api/last_viewed", api_last_viewed)
    app.router.add_get("/desk", handle_desk)
    app.router.add_get("/api/desk", api_desk)
    app.router.add_get("/api/icons", api_icons)
    app.router.add_get("/api/picks", api_picks)
    app.router.add_get("/api/picks/next", api_picks_next)
    app.router.add_get("/api/claude", api_claude_picks)
    app.router.add_post("/api/picks/label", api_picks_label)
    app.router.add_post("/api/picks/train", api_picks_train)
    app.router.add_get("/api/views", api_views)
    app.router.add_get("/api/watch", api_watch)
    app.router.add_get("/api/game", api_game)
    app.router.add_get("/api/search", api_search)
    app.router.add_post("/api/watch", api_watch)
    app.router.add_post("/api/views", api_views)
    app.router.add_post("/api/desk", api_desk_action)
    app.router.add_get("/", handle_app)
    app.router.add_get("/classic", handle_index)
    app.router.add_get("/api/settings", api_get_settings)
    app.router.add_post("/api/settings", api_save_settings)
    app.router.add_get("/api/status", api_status)
    app.router.add_get("/api/games", api_games)
    app.router.add_get("/api/analyze", api_deep_analyze)
    app.router.add_post("/api/scout", api_scout_url)
    app.router.add_post("/api/scan", api_scan)
    app.router.add_get("/api/leads", api_leads)
    app.router.add_post("/api/lead/status", api_update_lead)
    app.router.add_post("/api/leads/delete", api_delete_lead)
    app.router.add_get("/api/deals", api_deals)
    app.router.add_post("/api/deals/add", api_add_deal)
    app.router.add_post("/api/deals/delete", api_delete_deal)
    app.router.add_post("/api/teach", api_teach)
    app.router.add_post("/api/refresh_learning", api_refresh_learning)
    app.router.add_get("/api/training", api_training)
    app.router.add_post("/api/training/delete", api_delete_feedback)
    app.router.add_post("/api/chat/reply", api_chat_reply)
    app.router.add_get("/api/alerts", api_get_alerts)
    app.router.add_post("/api/alerts/toggle", api_toggle_alert)
    app.router.add_post("/api/announce", api_announce)
    app.router.add_get("/api/find_discord", api_find_discord)
    app.router.add_post("/api/find_discord", api_find_discord)
    return app


async def start_server(port: int | None = None):
    p = port or config.WEB_PORT
    app = create_app()
    runner = web.AppRunner(app)
    await runner.setup()
    started_any = False
    # Try binding to both target port and alternate port so user can access either http://localhost:8080 or http://localhost:8081
    for port_to_try in (p, p + 1):
        try:
            # "0.0.0.0" is IPv4-only: on Windows the browser tries localhost over IPv6 first and
            # stalls ~200ms per request. None = listen on every interface, IPv4 and IPv6.
            host = None if config.WEB_HOST in ("0.0.0.0", "", "::") else config.WEB_HOST
            site = web.TCPSite(runner, host, port_to_try)
            await site.start()
            print(f"🚀 Dashy Web Dashboard running at http://localhost:{port_to_try}")
            started_any = True
        except OSError:
            pass
    if started_any:
        picker.ensure_trained()
        asyncio.create_task(sniper.pool(rbx))
        asyncio.create_task(pipeline.prefetch_loop())
        asyncio.create_task(watch.loop(rbx))
        asyncio.create_task(_pull_marks_loop())
        return runner
    print(f"ℹ️ Web dashboard ports {p} and {p+1} already occupied.")
    return None


if __name__ == "__main__":
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    runner = loop.run_until_complete(start_server())
    if runner is not None:
        try:
            loop.run_forever()
        except KeyboardInterrupt:
            pass

