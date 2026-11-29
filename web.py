"""Fast, beautiful, real-time web dashboard for Dashy."""
import asyncio
import gzip
import json
import os
import random
import re
import time
from urllib.parse import quote
import aiohttp
from aiohttp import web

import auth
import billing
import clicks
import studio_links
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
    return _page("index.html", request)


async def api_status(request: web.Request) -> web.Response:
    n, total_deals, total_cuts = db.deal_totals(None if _is_admin(request) else _user_id(request))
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


def _bg_sync(uids: list[int], max_age: float = 45.0) -> None:
    """Trigger background live-stats sync without blocking HTTP responses."""
    clean = [int(u) for u in (uids or ()) if u]
    if not clean:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _run():
        try:
            await sniper.sync_live_games(rbx, clean[:50], max_age=max_age)
        except Exception:
            pass

    loop.create_task(_run())


# ===== TEMP trend tab: "2011 Jupiter Incident" games. Remove this block, the view == "trend"
# branches in api_games, and the TEMP block in templates/app.html when the trend is over. =====
TREND_TERMS = ["jupiter incident", "2011 jupiter incident", "o algo keys", "jupiter 2011", "algo keys incident"]
TREND_MATCH = re.compile(r"jupiter|o\s*algo|algo\s*keys|black\s*box.*2011|2011.*incident", re.I)
_trend_cache: tuple[float, list] = (0.0, [])


async def _trend_games() -> list:
    """Live Roblox search for the trend's games, cached 10 minutes."""
    global _trend_cache
    if time.time() - _trend_cache[0] < 600 and _trend_cache[1]:
        return _trend_cache[1]
    import uuid
    ids: list[int] = []
    sid = str(uuid.uuid4())
    for term in TREND_TERMS:
        try:
            d = await rbx.get("https://apis.roblox.com/search-api/omni-search",
                              SearchQuery=term, SessionId=sid, PageType="Game", PageSize=40)
        except Exception:
            d = None
        for sr in (d or {}).get("searchResults", []):
            for c in sr.get("contents", []):
                if c.get("universeId"):
                    ids.append(int(c["universeId"]))
    ids = list(dict.fromkeys(ids))[:150]
    games = await rbx.games(ids) if ids else []
    games = [g for g in games if TREND_MATCH.search((g.get("name") or "") + " " + (g.get("description") or ""))]
    _trend_cache = (time.time(), games)
    return games
# ===== end TEMP trend =====


async def api_games(request: web.Request) -> web.Response:
    view = request.query.get("view", "rare")
    rule = None
    if view == "trend":
        rule = sniper.custom_rule({"label": "Jupiter Incident trend", "min_eff": 0})
    elif view == "custom":   # a scout's own saved filter, sent as JSON
        try:
            rule = sniper.custom_rule(json.loads(request.query.get("rule") or "{}"))
        except Exception:
            rule = sniper.custom_rule({})
    elif view not in sniper.VIEWS:
        view = "rare"
    user = request.get("user") or {}
    free = user.get("role") != "admin" and (await _in_thread(billing.auto_trial, user))["rank"] == 0
    if free:   # no plan: the default view only, a few games that change every few hours
        view, rule = "rare", None
    if rule is None:
        mine = (await _in_thread(_personal_views, request.get("user"))).get(view)
        if mine:
            rule = {**sniper.VIEW_RULES[view], **mine}

    sort = request.query.get("sort", "").strip().lower() or None
    if sort not in sniper.SORT_KEYS:
        sort = None
    if free:
        sort = None
    effective_sort = sort or (rule or sniper.VIEW_RULES[view])["sort"]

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

    if view == "trend":   # TEMP trend tab: live search results, no size limits, most players first
        games = await _trend_games()
        filtered = [(g, sniper.efficiency(g), 0) for g in games]
        if sort == "visits":
            filtered.sort(key=lambda x: -(x[0].get("visits") or 0))
        elif sort == "visits_asc":
            filtered.sort(key=lambda x: x[0].get("visits") or 0)
        elif sort == "eff":
            filtered.sort(key=lambda x: -x[1])
        else:
            filtered.sort(key=lambda x: -(x[0].get("playing") or 0))
            effective_sort = "ccu"
    else:
        games = await sniper.pool(rbx)
        # A scout's own filter uses only its own limits; built-in views keep the global lead floors
        filtered = sniper.apply(view, games, sort=sort, rule=rule, floors=view != "custom")
    # Keep Find reads side-effect free. A background live-stat sync here can update
    # the pool between page loads, making a game vanish from its selected filter
    # immediately after it was listed. The scanner and game detail paths refresh stats.
    rejected_set = db.all_rejected_uids()
    leads_map = {
        r[0]: r for r in db.DB.execute("SELECT universe_id, name, score, status FROM leads").fetchall()
    }

    my_skips = await _in_thread(_my_skips, request.get("user"))
    qualifying = []
    for item in filtered:
        g = item[0]
        uid = g["id"]
        if uid in my_skips or uid in rejected_set:
            continue
        if view == "custom":
            if sniper.hard_blocked(g, rejected_set=rejected_set):
                continue
        elif sniper.blocked(g, rejected_set=rejected_set):
            continue
        v = g.get("visits") or 0
        if view not in ("trend", "custom") and (v > config.MAX_VISITS or sniper.below_floor(g)):
            continue
        lead = leads_map.get(uid)
        if not show_contacted and lead and lead[3] == "contacted":
            continue
        qualifying.append((item, lead))

    free_info = None
    if free:
        window = int(time.time() // billing.FREE_REFRESH_S)
        top = qualifying[:40]
        keep = set(random.Random(window).sample(range(len(top)), min(billing.FREE_GAMES, len(top))))
        qualifying = [q for i, q in enumerate(top) if i in keep]
        page, page_size = 1, billing.FREE_GAMES
        free_info = {"limit": billing.FREE_GAMES, "next_refresh": (window + 1) * billing.FREE_REFRESH_S}
    total_qualifying = len(qualifying)
    total_pages = (total_qualifying + page_size - 1) // page_size if total_qualifying else 1
    if total_pages > 0 and page > total_pages:
        page = ((page - 1) % total_pages) + 1

    start_idx = (page - 1) * page_size
    page_items = qualifying[start_idx:start_idx + page_size]

    out = []
    for item, lead in page_items:
        g = item[0]
        e = item[1]
        gr = item[2] if len(item) > 2 else 0
        lr = sniper.like_ratio_of(g["id"])

        row = {
            "id": g["id"],
            "name": g.get("name", "Unknown"),
            "placeId": g.get("rootPlaceId"),
            "ccu": g.get("playing", 0),
            "visits": g.get("visits", 0),
            "eff": round(e, 2),
            "efficiency": round(e, 2),
            "growth": round(gr, 2),
            "age_days": sniper.created_age_days(g),
            "like": round(lr * 100) if lr is not None else None,
            "creator": g.get("creator", {}),
            "lead_status": lead[3] if lead else None,
            "lead_score": lead[2] if lead else None,
            "icon": _icon_cache.get(g["id"]),
        }
        try:
            row["ai_score"] = picker.score(g).get("ai_score")
        except Exception:
            row["ai_score"] = None
        if view == "nite":
            try:
                import nite_model
                ns = nite_model.score(g)
                row["nite_score"] = ns["ai_score"]
                row["nite_why"] = ns["why"][:2]
            except Exception:
                pass
        out.append(row)

    return web.json_response({
        "view": view,
        "sort": effective_sort,
        "games": out,
        "total": len(out),
        "total_qualifying": total_qualifying,
        "page": page,
        "total_pages": total_pages,
        "pool_size": len(games),
        "free": free_info,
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
    if not _is_admin(request):
        return web.json_response({})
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


AUTO_SCAN_INTERVAL_S = 300  # 5 minutes


def _last_scan_ts() -> int:
    try:
        db_last = int(db.get_setting("last_auto_scan_ts") or 0)
    except Exception:
        db_last = 0
    return max(int(state.get("last_scan") or 0), db_last)


async def api_scan(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        body = {}
    auto = bool(body.get("auto"))
    now = int(time.time())
    last_scan = _last_scan_ts()

    if state["scanning"]:
        return web.json_response({
            "status": "already_running",
            "skipped": auto,
            "added": 0,
            "message": "Scan already in progress. Please wait a moment..."
        })

    cooldown = AUTO_SCAN_INTERVAL_S if auto else (0 if _is_admin(request) else 60)
    import scan_share
    if auto:
        # Every open browser asks every 5 min; the whole site sweeps once per interval (shared clock in Turso)
        won = await asyncio.to_thread(scan_share.claim_scan, AUTO_SCAN_INTERVAL_S - 10)
        if won is False:
            last_scan = max(last_scan, await asyncio.to_thread(scan_share.last_scan_ts))
            cooldown = AUTO_SCAN_INTERVAL_S
        elif won:
            cooldown = 0
    if cooldown and (now - last_scan) < cooldown:
        rem = max(1, cooldown - (now - last_scan))
        return web.json_response({
            "status": "fresh",
            "skipped": True,
            "added": 0,
            "total_leads": len(db.leads()),
            "next_in_s": rem,
            "message": f"Already scanned recently (next scan in {rem}s).",
        })

    state["_auto_scan"] = auto
    try:
        if not auto:
            await asyncio.to_thread(scan_share.claim_scan, 0, True)   # resets the site-wide clock
        # Auto scans sweep Roblox too: pool()'s background refresh never finishes on Vercel
        found = await run_scan(limit=8, only_new=False, fresh=True)
    finally:
        state["_auto_scan"] = False
    db.set_setting("last_auto_scan_ts", str(int(time.time())))
    try:   # send new leads and watchlist/breakout changes to the other copies now
        import shared
        if shared.enabled():
            await asyncio.to_thread(shared.flush)
    except Exception as e:
        print("scan flush failed:", e)
    added = state.get("last_added", 0)
    new_games = state.get("last_new_games", 0)
    total_leads = len(db.leads())
    msg = f"Scan complete: {new_games} new games on Find, {added} added to pipeline ({total_leads} total)."
    return web.json_response({
        "status": "completed",
        "skipped": False,
        "added": added,
        "total_leads": total_leads,
        "found_count": len(found),
        "new_games": new_games,
        "message": msg
    })


_DEEP_STATUS: list = [0.0, {}]


async def api_scan_deep(request: web.Request) -> web.Response:
    """Progress of the deep scan (GitHub / PC), for the animated card on Home. Read from Turso every 10s."""
    if time.time() - _DEEP_STATUS[0] > 10:
        import scan_share
        _DEEP_STATUS[1] = await asyncio.to_thread(scan_share.get_status, "deep")
        _DEEP_STATUS[0] = time.time()
    st = dict(_DEEP_STATUS[1])
    if st.get("active") and time.time() - st.get("ts", 0) > 180:   # the runner died without saying so
        st["active"] = False
    return _no_store(st)


async def api_admin_deep_scan(request: web.Request) -> web.Response:
    """Admin button: start the GitHub deep scan now."""
    import scan_share
    st = await asyncio.to_thread(scan_share.get_status, "deep")
    if st.get("active") and time.time() - st.get("ts", 0) < 180:
        return _no_store({"error": "A deep scan is already running."}, 409)
    res = await asyncio.to_thread(scan_share.dispatch_deep)
    if res == "no token":
        return _no_store({"error": "Add GITHUB_DISPATCH_TOKEN to Vercel's environment variables first "
                                   "(a fine-grained GitHub token with Actions: write on this repo)."}, 400)
    if not res.startswith("dispatched"):
        if "HTTP 403" in res:
            detail = res.partition("HTTP 403:")[2].strip()
            suffix = (f" GitHub says: {detail}." if detail else "")
            return _no_store({"error": "GitHub denied the deep-scan dispatch. Check that GITHUB_DISPATCH_TOKEN "
                                       "is a fine-grained token authorized for nexxtd/game-intel-dashboard "
                                       "with Actions: write, and that GITHUB_REPO points to this repository."
                                       + suffix}, 502)
        return _no_store({"error": f"GitHub didn't start it: {res}"}, 502)
    _DEEP_STATUS[0] = 0.0
    return _no_store({"ok": True, "message": "Deep scan started on GitHub. It shows on Home within a minute."})


async def api_scan_progress(request: web.Request) -> web.Response:
    """Where the running manual scan is (the scan bar polls this). On Vercel another instance may run the
    scan, so active=False here only means this copy isn't scanning; the bar then estimates on its own."""
    p = sniper.SCAN_PROGRESS
    return _no_store({"active": bool(p["active"]), "pct": p["pct"], "stage": p["stage"], "detail": p["detail"],
                      "elapsed": round(time.time() - p["started"], 1) if p["started"] else 0})


async def api_leads(request: web.Request) -> web.Response:
    st = request.query.get("status", "active")
    sort = request.query.get("sort", "score").strip().lower()
    if sort not in ("score", "ccu"):
        sort = "score"
    pre_rows = db.leads(st)
    if pre_rows:
        await sniper.sync_live_games(rbx, [r[0] for r in pre_rows[:120]], max_age=25.0)
    rows = db.leads(st)
    me = _user_id(request)
    claimed = dict(db.DB.execute("SELECT universe_id, contacted_by FROM outreach WHERE contacted_by IS NOT NULL").fetchall())
    out = []
    for u, n, sc, s in rows:
        if s != "new" and not pipeline.visible_to({"contacted_by": claimed.get(u)}, me):
            continue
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
    if not _may_change(request, uid):
        return web.json_response({"error": "A teammate already contacted this game."}, status=403)

    db.set_status(uid, status, notes, name=name)
    if status == "contacted":
        pipeline.claim(uid, _user_id(request))
    return web.json_response({"ok": True, "uid": uid, "status": status})


def _user_id(request: web.Request) -> int | None:
    u = request.get("user") or {}
    return int(u["id"]) if u.get("id") else None


def _may_change(request: web.Request, uid: int) -> bool:
    """A game someone else contacted is theirs: only they (or an admin) can change it."""
    if _is_admin(request):
        return True
    row = db.DB.execute("SELECT contacted_by FROM outreach WHERE universe_id=?", (uid,)).fetchone()
    owner = row[0] if row else None
    if owner is None:
        # contacted before accounts existed: those belong to the admins
        st = db.DB.execute("SELECT status FROM leads WHERE universe_id=?", (uid,)).fetchone()
        return not st or st[0] in ("new", "bad", "declined")
    return int(owner) == _user_id(request)


async def api_delete_lead(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        uid = int(body["uid"])
    except Exception:
        return web.json_response({"error": "Invalid payload"}, status=400)

    user = request.get("user") or {}
    if user.get("role") != "admin":
        # a scout's skip only hides the game for them; the shared pool stays as it is for everyone else
        await _in_thread(_add_skip, user, uid)
        return web.json_response({"ok": True, "uid": uid, "personal": True})
    db.delete_lead(uid)
    sniper.purge_bad_from_cache()
    return web.json_response({"ok": True, "uid": uid, "total": len(db.leads())})


async def api_deals(request: web.Request) -> web.Response:
    mine = None if _is_admin(request) else _user_id(request)  # admins see the whole team's deals
    n, total_deals, total_cuts = db.deal_totals(mine)
    rows = db.recent_deals(50, mine)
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

    me = request.get("user") or {}
    user_name = me.get("scout_name") or me.get("username") or user_name
    db.add_deal(game, amount, my_cut, me.get("id") or 0, user_name, note)
    n, total_deals, total_cuts = db.deal_totals(None if _is_admin(request) else me.get("id"))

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

    if not db.delete_deal(did, None if _is_admin(request) else _user_id(request)):
        return web.json_response({"error": "You can only delete your own deals."}, status=403)
    return web.json_response({"ok": True})


async def api_teach(request: web.Request) -> web.Response:
    try:
        b = await request.json()
        uid = int(b["uid"])
        name = str(b.get("name", "Game"))
        verdict = "good" if str(b.get("verdict", "good")).lower() == "good" else "bad"
        tags = picker.clean_tags(b.get("tags"), verdict)
        reason = str(b.get("reason", "")).strip()[:300] or picker.tags_label(tags) or f"{verdict} pick"
        ccu = int(b.get("ccu", 0))
        visits = int(b.get("visits", 0))
    except Exception:
        return web.json_response({"error": "Invalid payload"}, status=400)

    g = db.get_game_meta(uid) or db.get_game_cache(uid) or {"id": uid, "name": name, "playing": ccu, "visits": visits}
    picker.remember(uid, 1 if verdict == "good" else 0, g, source="pick", tags=tags)
    db.add_feedback(uid, name, verdict, reason, ccu, visits, tags=tags)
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
    picker_st = await _train_off_loop()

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
    if sort not in sniper.SORT_KEYS:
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
        if v > config.MAX_VISITS or sniper.below_floor(g):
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


_TRAIN_LOCK: asyncio.Lock | None = None


async def _train_off_loop() -> dict:
    """Retrain the AI picker without freezing the site: the database reads (~0.6s) run here, the
    math (~2s) in a worker thread with no database access, then the model is saved here."""
    global _TRAIN_LOCK
    if _TRAIN_LOCK is None:
        _TRAIN_LOCK = asyncio.Lock()
    async with _TRAIN_LOCK:
        (rows, tag_rows), counts = picker.dataset(with_tags=True), picker.train_counts()
        st = await asyncio.get_running_loop().run_in_executor(
            None, lambda: picker.train(rows=rows, counts=counts, save=False, tag_rows=tag_rows))
        picker.save_state()
        bust_read_cache()  # picks and board scores change with the model
        return st


def _retrain_soon(delay: float = 3):
    """Debounced: a burst of good/bad marks leads to one retrain a few seconds after the last one."""
    t = _train_task["t"]
    if t is not None and not t.done():
        t.cancel()

    async def _later():
        await asyncio.sleep(delay)
        try:
            await _train_off_loop()
        except Exception as e:
            print("retrain failed:", e)
        await _xgb_auto()
    _train_task["t"] = asyncio.create_task(_later())


XGB_AUTO_EVERY = 5   # on the PC: retrain XGBoost by itself after this many new graded games


async def _xgb_auto():
    """PC only (XGBoost installed): after new grades, retrain XGBoost in the background and publish it."""
    if os.environ.get("VERCEL"):
        return
    try:
        import xgb_picker
        if not xgb_picker.available():
            return
        human = picker.STATE.get("by_human") or 0
        last = (xgb_picker.model() or {}).get("human")
        if last is not None and human - last < XGB_AUTO_EVERY:
            return
        async with _TRAIN_LOCK:
            out = await asyncio.get_running_loop().run_in_executor(None, lambda: xgb_picker.train(by="pc-auto"))
        print("xgb auto-train:", {k: out.get(k) for k in ("human", "roc_auc", "base_roc_auc", "active", "error")})
        bust_read_cache()
    except Exception as e:
        print("xgb auto-train failed:", e)


async def api_picks(request: web.Request) -> web.Response:
    games = await sniper.pool(rbx)
    flt = request.query.get("filter", "").strip().lower()
    rejected_set = db.all_rejected_uids()
    _FLT = {
        "increates": lambda gs: [g for g in gs if g.get("id") not in rejected_set and sniper.increates_ok(g, require_snapshots=True)[0]],
        "indigo": lambda gs: [g for g in gs if sniper.indigo_ok(g) and not sniper.blocked(g, rejected_set=rejected_set)],
        "nite": lambda gs: [g for g in gs if sniper.nite_ok(g) and not sniper.blocked(g, rejected_set=rejected_set)],
    }
    _flt_games = _FLT.get(flt, lambda gs: gs)
    try:
        n = max(1, min(100, int(request.query.get("n", 30))))
    except ValueError:
        n = 30
    sort_mode = request.query.get("sort", "payout")
    if flt == "nite":
        import nite_model
        nite_model.ensure_trained()
        rows = nite_model.picks(_flt_games(games), n, sort_mode)
    else:
        picker.ensure_trained()
        rows = picker.picks(_flt_games(games), n, sort_mode)
    cand_ids = [int(r.get("id") or r.get("uid")) for r in rows if (r.get("id") or r.get("uid"))]
    if cand_ids:
        _bg_sync(cand_ids[:50], max_age=45.0)
    st = nite_model.status() if flt == "nite" else picker.status()
    skipped = await _in_thread(_my_skips, request.get("user"))
    if skipped:
        rows = [r for r in rows if (r.get("id") if isinstance(r, dict) else None) not in skipped]
    return web.json_response({"status": st, "picks": rows, "pool": len(games), "filter": flt})


CLAUDE_PICKS_PATH = os.path.join(BASE_DIR, "claude_picks.json")


async def api_claude_picks(request: web.Request) -> web.Response:
    """Claude's hand-reviewed list of games to scout. Live-updates stats and drops games that no longer qualify."""
    try:
        with open(CLAUDE_PICKS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return web.json_response({"picks": [], "generated": None, "method": []})
    hidden = set(db.all_rejected_uids())
    try:   # games the EGM scout removed since this file was deployed
        import egm_feed
        if egm_feed.enabled():
            hidden |= await asyncio.to_thread(egm_feed.hidden)
    except Exception as e:
        print("egm_feed hidden:", e)
    raw_picks = data.get("picks", [])
    cand_uids = [int(p["uid"]) for p in raw_picks if p.get("uid") and int(p["uid"]) not in hidden]
    live_map = await sniper.sync_live_games(rbx, cand_uids, max_age=25.0) if cand_uids else {}
    out = []
    for p in raw_picks:
        uid = int(p["uid"])
        lead = db.get_lead(uid)
        st = (lead or {}).get("status") if isinstance(lead, dict) else (lead[3] if lead else None)
        if uid in hidden or st in ("contacted", "bad", "declined", "deal") or db.is_dismissed(uid):
            continue
        live_g = live_map.get(uid) or db.get_game_cache(uid) or db.get_game_meta(uid)
        if live_g:
            if sniper.blocked(live_g, rejected_set=hidden):
                continue
            ccu = int(live_g.get("playing") or 0)
            visits = int(live_g.get("visits") or 0)
            if visits > config.MAX_VISITS or sniper.below_floor(live_g):
                continue
            per_m = int(round(ccu / (visits / 1_000_000))) if visits > 0 else 0
            p = {
                **p,
                "name": live_g.get("name") or p.get("name"),
                "ccu": ccu,
                "visits": visits,
                "per_m": per_m,
            }
        out.append({**p, "lead_status": st})
    import cloud_sync
    return web.json_response({**data, "shared": cloud_sync.enabled(), "picks": out, "total": len(raw_picks), "hidden": len(raw_picks) - len(out)})


async def api_picks_next(request: web.Request) -> web.Response:
    games = await sniper.pool(rbx)
    flt = request.query.get("filter", "").strip().lower()
    if flt == "nite":
        import nite_model
        rejected_set = db.all_rejected_uids()
        nite_games = [g for g in games if sniper.nite_ok(g) and not sniper.blocked(g, rejected_set=rejected_set)]
        nxt = nite_model.next_to_label(nite_games)
        nxt_uid = (nxt.get("id") or nxt.get("uid")) if nxt else None
        if nxt_uid:
            _bg_sync([int(nxt_uid)], max_age=30.0)
        return web.json_response({"game": nxt, "status": nite_model.status()})
    nxt = picker.next_to_label(games)
    nxt_uid = (nxt.get("id") or nxt.get("uid")) if nxt else None
    if nxt_uid:
        _bg_sync([int(nxt_uid)], max_age=30.0)
    return web.json_response({"game": nxt, "status": picker.status()})


async def api_picks_label(request: web.Request) -> web.Response:
    try:
        b = await request.json()
        uid, label = int(b["uid"]), int(bool(b["label"]))
        studio = str(b.get("studio") or "").strip().lower()
        tags = picker.clean_tags(b.get("tags"), "good" if label else "bad")
        reason = str(b.get("reason", "")).strip()[:300] or picker.tags_label(tags) \
            or ("AI training: good" if label else "AI training: bad")
    except Exception:
        return web.json_response({"error": "Invalid payload"}, status=400)
    g = db.get_game_meta(uid) or db.get_game_cache(uid) or {}
    if studio == "nite":
        import nite_model
        nite_model.remember(uid, label, g or None, source="nite_human", tags=tags)
        if label:
            if not db.get_lead(uid):
                db.upsert_lead(uid, g.get("name", ""), 60)
        else:
            db.add_feedback(uid, g.get("name", ""), "bad", f"Nite Studio: {reason}", g.get("playing") or 0, g.get("visits") or 0, tags=tags)
            if db.get_lead(uid):
                db.set_status(uid, "bad", reason)
            sniper.purge_bad_from_cache()
        rows_n = nite_model.dataset()
        st = await asyncio.get_running_loop().run_in_executor(None, lambda: nite_model.train(rows=rows_n, use_xgb=False, save=False))
        nite_model.save_state()
        bust_read_cache()
        return web.json_response({"ok": True, "status": st})
    picker.remember(uid, label, g or None, source="training", tags=tags)
    db.add_feedback(uid, g.get("name", ""), "good" if label else "bad", reason, g.get("playing") or 0, g.get("visits") or 0,
                    tags=tags)
    if label:
        if not db.get_lead(uid):
            db.upsert_lead(uid, g.get("name", ""), 60)
    else:
        if db.get_lead(uid):
            db.set_status(uid, "bad", reason)
        sniper.purge_bad_from_cache()
    _retrain_soon()
    return web.json_response({"ok": True, "status": picker.status()})


async def api_reasons(request: web.Request) -> web.Response:
    """Reason chips for marking a game good or bad (and which ones the AI has learned so far)."""
    return web.json_response({**picker.reason_catalog(), "learned": picker.status().get("reasons_learned", [])},
                             headers={"Cache-Control": "max-age=60"})


async def api_picks_train(request: web.Request) -> web.Response:
    b = await request.json() if request.can_read_body else {}
    if str((b or {}).get("studio") or "").strip().lower() == "nite":
        import nite_model
        rows_n = nite_model.dataset()
        st = await asyncio.get_running_loop().run_in_executor(None, lambda: nite_model.train(rows=rows_n, use_xgb=False, save=False))
        nite_model.save_state()
        bust_read_cache()
        return web.json_response(st)
    st = await _train_off_loop()
    return web.json_response(st)


async def api_picks_xgb(request: web.Request) -> web.Response:
    """Admins: train XGBoost now (only where it's installed: the PC), or switch it off."""
    import xgb_picker
    b = await request.json() if request.can_read_body else {}
    if str((b or {}).get("studio") or "").strip().lower() == "nite":
        import nite_model
        if b.get("off"):
            out = nite_model.switch_off_xgb()
        else:
            if not xgb_picker.available():
                return web.json_response({"error": "XGBoost isn't installed on this server."}, status=400)
            rows_n = nite_model.dataset()
            out = await asyncio.get_running_loop().run_in_executor(None, lambda: nite_model.train(rows=rows_n, use_xgb=True, save=False))
            nite_model.save_state()
        bust_read_cache()
        try:
            import cloud_base
            if cloud_base.enabled():
                asyncio.get_running_loop().run_in_executor(None, lambda: cloud_base.push(force=True))
        except Exception as e:
            print("nite xgb upload failed:", e)
        return web.json_response({**out, "status": out})
    if b.get("off"):
        out = xgb_picker.switch_off()
    else:
        if not xgb_picker.available():
            return web.json_response({"error": "XGBoost isn't installed on this server (the online site can't run it). "
                                               "Open the site on your PC (python web.py, pip install xgboost) and press it there."},
                                     status=400)
        global _TRAIN_LOCK
        if _TRAIN_LOCK is None:
            _TRAIN_LOCK = asyncio.Lock()
        async with _TRAIN_LOCK:
            try:   # reads the database, so it runs here; ~seconds even with a few thousand games
                force = bool(b.get("force"))
                out = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: xgb_picker.train(force=force, by="button"))
            except Exception as e:
                print("xgb training failed:", e)
                return web.json_response({"error": f"XGBoost training failed: {e}"}, status=500)
        if not out.get("ok"):
            return web.json_response(out, status=400)
    bust_read_cache()
    try:   # send the model to the online site now instead of at the next 15-minute upload
        import cloud_base
        if cloud_base.enabled():
            asyncio.get_running_loop().run_in_executor(None, lambda: cloud_base.push(force=True))
    except Exception as e:
        print("xgb: upload failed:", e)
    return web.json_response({**out, "status": picker.status()})


# ---------------- Game details (everything about one game) ----------------
def _game_studio_extras(g: dict) -> dict:
    """Compute Nite AI score + top 3 partner studio matches for the Game Inspector."""
    nite_pick = None
    studio_fit = []
    try:
        import nite_model
        nite_pick = nite_model.score(g)
    except Exception:
        pass
    try:
        import partners
        studio_fit = partners.rank({
            "name": g.get("name", ""),
            "genre": g.get("genre_l1") or g.get("genre") or "",
            "ccu": g.get("playing") or 0,
            "visits": g.get("visits") or 0,
            "age_days": sniper.created_age_days(g),
            "description": g.get("description") or "",
            "maxPlayers": g.get("maxPlayers"),
            "favoritedCount": g.get("favoritedCount"),
        })[:3]
    except Exception:
        pass
    return {"nite_pick": nite_pick, "studio_fit": studio_fit}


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
        **_game_studio_extras(g),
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
        # Roblox didn't answer (often a 429 during a scan): show what we have saved instead of an error
        fast = _game_fast(uid)
        if fast["game"].get("name") and not str(fast["game"]["name"]).startswith("Game "):
            return web.json_response(fast)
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
    if not is_prefetch:
        bust_read_cache()
    return web.json_response({
        "uid": uid, "game": g, "ev": r["ev"], "ai": r.get("ai") or {}, "contacts": r.get("contacts") or {},
        "other_games": r.get("other_games") or [],
        "url": f"https://www.roblox.com/games/{place}" if place else f"https://www.roblox.com/games?universeId={uid}",
        "icon": await rbx.icon(uid),
        "votes": {"up": votes.get("upVotes", 0), "down": votes.get("downVotes", 0)},
        "passes": [{"name": p.get("name") or p.get("displayName"), "price": p.get("price") or p.get("priceInRobux")} for p in passes][:20],
        "pick": picker.score(g),
        **_game_studio_extras(g),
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
        elif b.get("action") in ("check", "seed") and not _is_admin(request):
            return web.json_response({"error": "Only an admin can run that."}, status=403)
        elif b.get("action") == "check":
            asyncio.create_task(watch.cycle(rbx))
        elif b.get("action") == "seed":
            games = await sniper.pool(rbx)
            n = watch.consider(games)
            return web.json_response({"added": n})
    return web.json_response(watch.summary())


# ---------------- Scan views ----------------
_PERSONAL: dict[str, tuple[float, object]] = {}


def _kv_json(key: str, default):
    hit = _PERSONAL.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        val = json.loads(auth._kv_get(key) or "null")
    except Exception:
        val = None
    if val is None:
        val = default
    _PERSONAL[key] = (time.time(), val)
    return val


def _kv_json_set(key: str, val) -> None:
    auth._kv_set(key, json.dumps(val))
    _PERSONAL[key] = (time.time(), val)


def _personal_views(user: dict | None) -> dict:
    """A scout's own edits to the built-in views (admins edit the team defaults instead)."""
    if not user or user.get("role") == "admin":
        return {}
    v = _kv_json(f"views:{int(user['id'])}", {})
    return v if isinstance(v, dict) else {}


def _my_skips(user: dict | None) -> set:
    """Games a scout skipped for themselves (admins' skips remove the game for everyone)."""
    if not user or user.get("role") == "admin":
        return set()
    v = _kv_json(f"skips:{int(user['id'])}", [])
    return set(v) if isinstance(v, list) else set()


def _add_skip(user: dict, uid: int) -> None:
    key = f"skips:{int(user['id'])}"
    cur = [x for x in (_kv_json(key, []) or []) if x != uid]
    cur.append(uid)
    _kv_json_set(key, cur[-5000:])


async def api_my_filters(request: web.Request) -> web.Response:
    """Each scout's own saved filters, kept on the server so they follow them to any device."""
    user = request.get("user") or {}
    key = f"myfilters:{int(user['id'])}"
    if request.method == "POST":
        try:
            b = await request.json()
        except ValueError:
            return web.json_response({"error": "Bad request"}, status=400)
        items = []
        for f in (b.get("filters") or [])[:30]:
            if not isinstance(f, dict):
                continue
            items.append({"id": str(f.get("id") or "")[:20] or str(int(time.time() * 1000)),
                          "name": str(f.get("name") or "My filter")[:40],
                          "rule": sniper.clean_view_fields(f.get("rule") or {}) | {"label": str(f.get("name") or "My filter")[:40]}})
        await _in_thread(_kv_json_set, key, items)
        return web.json_response({"filters": items}, headers={"Cache-Control": "no-store"})
    items = await _in_thread(_kv_json, key, [])
    return web.json_response({"filters": items if isinstance(items, list) else []}, headers={"Cache-Control": "no-store"})


async def api_views(request: web.Request) -> web.Response:
    user = request.get("user") or {}
    is_admin = user.get("role") == "admin"
    if request.method == "POST" and not is_admin:
        # scouts save their own copy; the team defaults stay as the admins set them
        try:
            b = await request.json()
        except ValueError:
            return web.json_response({"error": "Bad request"}, status=400)
        key = f"views:{int(user['id'])}"
        if b.get("reset"):
            await _in_thread(_kv_json_set, key, {})
        else:
            mine = {}
            for k, r in (b.get("views") or {}).items():
                if k in sniper.VIEW_RULES:
                    diff = {f: v for f, v in sniper.clean_view_fields(r).items() if sniper.VIEW_RULES[k].get(f) != v}
                    if diff:
                        mine[k] = diff
            await _in_thread(_kv_json_set, key, mine)
    if not is_admin:
        mine = await _in_thread(_personal_views, user)
        rules = {k: {**r, **mine.get(k, {})} for k, r in sniper.VIEW_RULES.items()}
        return web.json_response({"views": rules, "notes": sniper.RESEARCH_NOTES, "recommended": sniper.RECOMMENDED_VIEWS,
                                  "min_ccu": config.MIN_CCU, "max_visits": config.MAX_VISITS, "personal": True,
                                  "changed": sorted(mine.keys())}, headers={"Cache-Control": "no-store"})
    return await _api_views_admin(request)


async def _api_views_admin(request: web.Request) -> web.Response:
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


_PAGE_CACHE: dict[str, tuple[float, bytes, bytes]] = {}


def _page(name: str, request: web.Request | None = None) -> web.Response:
    """Serve a template from memory, gzipped once up front; re-read only when the file on disk changes."""
    fp = os.path.join(BASE_DIR, "templates", name)
    mtime = os.path.getmtime(fp)
    hit = _PAGE_CACHE.get(name)
    if not hit or hit[0] != mtime:
        with open(fp, "rb") as f:
            raw = f.read()
        hit = _PAGE_CACHE[name] = (mtime, raw, gzip.compress(raw, 6))
    etag = '"%x-%x"' % (int(mtime), len(hit[1]))
    # no-cache = the browser must check with us each time, but an unchanged page comes back as a tiny 304
    headers = {"Cache-Control": "no-cache, must-revalidate", "ETag": etag, "Vary": "Accept-Encoding"}
    if name == "app.html":
        headers["X-Dashy-Shell"] = "app"
    if request is not None and request.headers.get("If-None-Match") == etag:
        return web.Response(status=304, headers=headers)
    if request is not None and "gzip" in request.headers.get("Accept-Encoding", ""):
        headers["Content-Encoding"] = "gzip"
        return web.Response(body=hit[2], content_type="text/html", charset="utf-8", headers=headers)
    return web.Response(body=hit[1], content_type="text/html", charset="utf-8", headers=headers)


async def handle_sw(request: web.Request) -> web.Response:
    with open(os.path.join(BASE_DIR, "templates", "sw.js"), "rb") as f:
        body = f.read()
    return web.Response(body=body, content_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


async def handle_app(request: web.Request) -> web.Response:
    return _page("app.html", request)


async def handle_home(request: web.Request) -> web.Response:
    return _page("home.html", request)


async def handle_legal(request: web.Request) -> web.Response:
    fp = os.path.join(BASE_DIR, "templates", "legal.html")
    with open(fp, encoding="utf-8") as f:
        html = f.read().replace("__CONTACT__", os.environ.get("CONTACT_EMAIL", "the person who invited you"))
    return web.Response(text=html, content_type="text/html", charset="utf-8")


async def handle_google_verify(request: web.Request) -> web.Response:
    fp = os.path.join(BASE_DIR, "templates", "google31d2af2799123e5f.html")
    with open(fp, encoding="utf-8") as f:
        return web.Response(text=f.read(), content_type="text/html", charset="utf-8")


async def handle_robots(request: web.Request) -> web.Response:
    return web.Response(text="User-agent: *\nAllow: /\nDisallow: /api/\n", content_type="text/plain")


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
# Icon links survive restarts: kept in scout.db (the site's copy comes from the PC's upload), so a fresh
# server doesn't have to ask Roblox again before it can show pictures.
try:
    db.DB.execute("CREATE TABLE IF NOT EXISTS icon_cache (uid INTEGER PRIMARY KEY, url TEXT NOT NULL, ts INTEGER NOT NULL)")
    _icon_cache.update({r[0]: r[1] for r in db.DB.execute(
        "SELECT uid, url FROM icon_cache WHERE ts > ?", (int(time.time()) - 14 * 86400,)).fetchall()})
except Exception as _e:
    print("icon_cache table:", _e)
_SHOWCASE: dict = {"ts": 0, "data": None}


def _growth_3d(uid: int, ccu_now: int) -> float | None:
    """Players now vs about 3 days ago, from our own snapshots (None when we have no reading from back then)."""
    now = int(time.time())
    row = db.DB.execute("SELECT ccu FROM snapshots WHERE universe_id=? AND ts BETWEEN ? AND ? AND ccu > 0 "
                        "ORDER BY ABS(ts - ?) LIMIT 1", (int(uid), now - 4 * 86400, now - 2 * 86400, now - 3 * 86400)).fetchone()
    if not row or (row[0] or 0) < 10:
        return None
    return round(ccu_now / row[0] - 1, 3)


def _showcase_stats(out: list, pool_n: int) -> dict:
    """Live numbers for the public home and login pages, all from the scanner's own database."""
    now = int(time.time())
    st: dict = {"players_live": sum(g["ccu"] for g in out), "breakouts": sum(1 for g in out if (g.get("growth") or 0) >= 0.5),
                "pool": pool_n, "updated": now}
    for key, sql, args in (("ledger", "SELECT COUNT(DISTINCT universe_id) FROM snapshots", ()),
                           ("checked_24h", "SELECT COUNT(DISTINCT universe_id) FROM snapshots WHERE ts > ?", (now - 86400,)),
                           ("checked_1h", "SELECT COUNT(DISTINCT universe_id) FROM snapshots WHERE ts > ?", (now - 3600,))):
        try:
            st[key] = db.DB.execute(sql, args).fetchone()[0]
        except Exception:
            pass
    try:
        since = now - 14 * 86400
        for best in sorted(out, key=lambda g: -(g.get("growth") or 0)):
            rows = db.DB.execute("SELECT ts, ccu FROM snapshots WHERE universe_id=? AND ts > ? ORDER BY ts", (int(best["uid"]), since)).fetchall()
            if len(rows) >= 8:
                step = max(1, len(rows) // 48)
                pts = rows[::step]
                if pts[-1] != rows[-1]:
                    pts.append(rows[-1])
                st["history"] = {"uid": best["uid"], "name": best["name"], "points": [[int(t), int(c)] for t, c in pts]}
                break
    except Exception as e:
        print("showcase history:", e)
    return st


async def api_public_showcase(request: web.Request) -> web.Response:
    """Home and login pages (public): the app's own live AI Picks from the scan pool, with public Roblox stats only.
    Games anyone on the team is already working on are left out, and nothing private (owners, contacts, partner fit,
    notes, labels) is ever included."""
    now = time.time()
    if _SHOWCASE["data"] and now - _SHOWCASE["ts"] < 300:
        return web.json_response(_SHOWCASE["data"], headers={"Cache-Control": "public, max-age=120"})
    try:   # games their developers asked us to remove (auth.py showcase-hide)
        hidden = await _in_thread(auth.showcase_hidden)
    except Exception:
        hidden = set()
    games = await sniper.pool(rbx, max_age=300)
    picker.ensure_trained()
    rows = await _in_thread(picker.picks, games, 60, "payout")
    by_id = {g.get("id"): g for g in games}
    cand = []
    for r in rows:
        uid = int(r.get("id") or 0)
        if not uid or uid in hidden or int(r.get("placeId") or 0) in hidden:
            continue
        lead = db.get_lead(uid)
        if lead and lead[3] not in ("new",):   # in someone's pipeline (or skipped): keep it private
            continue
        cand.append(r)
        if len(cand) >= 24:
            break
    live_map = await sniper.sync_live_games(rbx, [int(r["id"]) for r in cand], max_age=60.0) if cand else {}
    out = []
    for r in cand:
        uid = int(r["id"])
        g = live_map.get(uid) or by_id.get(uid) or {}
        if g and sniper.blocked(g):
            continue
        ccu = int(g.get("playing") or r.get("ccu") or 0)
        visits = int(g.get("visits") or r.get("visits") or 0)
        if not ccu or not r.get("name"):
            continue
        creator = (g.get("creator") or {}).get("name") if isinstance(g.get("creator"), dict) else r.get("creator")
        try:
            growth = await _in_thread(_growth_3d, uid, ccu)
        except Exception:
            growth = None
        out.append({"uid": uid, "place_id": r.get("placeId") or g.get("rootPlaceId"), "name": g.get("name") or r["name"],
                    "creator": creator or r.get("creator") or "", "ccu": ccu, "visits": visits,
                    "per_m": int(round(ccu / (visits / 1_000_000))) if visits > 0 else 0, "like": None,
                    "growth": growth, "ai": r.get("ai_score"), "age": sniper.created_age_days(g) if g else None})
        if len(out) >= 14:
            break
    try:
        ids = [g["uid"] for g in out if g["uid"] not in _icon_cache]
        if ids:
            d = await rbx.get("https://thumbnails.roblox.com/v1/games/icons", universeIds=",".join(map(str, ids)), size="150x150", format="Png")
            for i in (d or {}).get("data", []):
                _icon_cache[i["targetId"]] = i.get("imageUrl")
    except Exception as e:
        print("showcase icons:", e)
    for g in out:
        g["icon"] = _icon_cache.get(g["uid"])
    data = {"games": out, "scanned": len(games), "stats": await _in_thread(_showcase_stats, out, len(games))}
    _SHOWCASE.update(ts=now, data=data)
    return web.json_response(data, headers={"Cache-Control": "public, max-age=120"})


async def api_icons(request: web.Request) -> web.Response:
    """Batch game icons (public thumbnails API, one request per 50 games, cached in memory)."""
    ids = [int(x) for x in request.query.get("ids", "").split(",") if x.strip().isdigit()][:100]
    if len(_icon_cache) > 20_000:  # keep memory bounded on a long-running server
        _icon_cache.clear()
    need = [i for i in ids if not _icon_cache.get(i)]

    async def _fetch(chunk):
        # WebP is ~4x smaller than PNG at the same size, so pictures arrive much sooner
        d = await rbx.get("https://thumbnails.roblox.com/v1/games/icons",
                          universeIds=",".join(map(str, chunk)), size="150x150", format="Webp")
        return {i["targetId"]: i.get("imageUrl") for i in (d or {}).get("data", []) if i.get("state") == "Completed"}

    if need:
        results = await asyncio.gather(*[_fetch(need[k:k + 50]) for k in range(0, len(need), 50)], return_exceptions=True)
        now = int(time.time())
        rows = []
        for got in results:
            if isinstance(got, dict):
                for uid, url in got.items():
                    if url:   # "Pending" icons are not cached, so they are retried next time
                        _icon_cache[uid] = url
                        rows.append((uid, url, now))
        if rows:
            try:
                db.DB.executemany("INSERT OR REPLACE INTO icon_cache(uid, url, ts) VALUES (?,?,?)", rows)
                db.DB.commit()
            except Exception as e:
                print("icon_cache save:", e)
    return web.json_response({str(i): _icon_cache.get(i) for i in ids},
                             headers={"Cache-Control": "private, max-age=3600"})


async def api_desk(request: web.Request) -> web.Response:
    try:
        n = max(1, min(200, int(request.query.get("n", 40))))
    except ValueError:
        n = 40
    sort = request.query.get("sort", "fit").strip().lower()
    if sort not in ("fit", "ccu"):
        sort = "fit"
    active_uids = [
        r[0]
        for r in db.DB.execute(
            "SELECT universe_id FROM leads WHERE status NOT IN ('bad','declined','deal') ORDER BY updated_ts DESC LIMIT 120"
        ).fetchall()
    ]
    if active_uids:
        _bg_sync(active_uids[:50], max_age=45.0)
    board = pipeline.board(queue_size=n, sort=sort, user_id=_user_id(request))
    skipped = await _in_thread(_my_skips, request.get("user"))
    if skipped and isinstance(board.get("queue"), list):
        before = len(board["queue"])
        board["queue"] = [g for g in board["queue"] if g.get("uid") not in skipped]
        gone = before - len(board["queue"])
        if gone and isinstance(board.get("queue_total"), int):
            board["queue_total"] = max(0, board["queue_total"] - gone)
    return web.json_response(board)


async def api_desk_action(request: web.Request) -> web.Response:
    """Single endpoint for desk actions. None of these send a Discord message."""
    try:
        b = await request.json()
        act = str(b.get("action"))
        uid = int(b["uid"]) if b.get("uid") is not None else None
    except Exception:
        return web.json_response({"error": "Invalid payload"}, status=400)

    if act in ("save_studio", "delete_studio") and not _is_admin(request):
        return web.json_response({"error": "Only an admin can change the studio list."}, status=403)
    if uid is not None and act in ("sent", "replied", "status", "update", "submitted") and not _may_change(request, uid):
        return web.json_response({"error": "A teammate already contacted this game."}, status=403)
    if uid is not None and act in ("opener", "followup", "opener_all", "sent", "replied", "proof", "ticket") and not b.get("prefetch"):
        db.set_last_viewed_game(uid, owner=str(b.get("owner") or ""))

    if act == "forget":       # remove one game from my pipeline
        ok = pipeline.forget(uid, _user_id(request))
        return web.json_response({"ok": ok} if ok else {"error": "That game is in a teammate's pipeline."}, status=200 if ok else 403)
    if act == "forget_all":   # Settings: reset all my games
        return web.json_response({"ok": True, "removed": pipeline.forget_all(_user_id(request))})
    if act == "opener":
        return web.json_response(pipeline.opener_for(uid))
    if act == "followup":
        return web.json_response(pipeline.followup_for(uid))
    if act == "sent" and str(b.get("kind", "opener")) == "opener" and (bad := await _pipeline_full(request, uid)):
        return bad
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
        fields = b.get("fields") or {}
        if fields and all(k in pipeline.PRIVATE_FIELDS for k in fields):
            request["private_write"] = True  # only this person's view changes
        return web.json_response(pipeline.update(uid, **fields))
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
        hook = (o.get("intel") or {}).get("hook") or None
        return web.json_response({"texts": scripts.all_openers(owner, info["name"], hook=hook, ccu=info["ccu"]),
                                  "names": scripts.active_names(), "ids": scripts.ACTIVE_OPENERS})
    if act == "scripts":
        return web.json_response({"go_to": scripts.GO_TO, "studios_q": scripts.STUDIOS_QUESTION,
                                  "stats": scripts.stats_request(), "partners": scripts.partners_reply()})
    return web.json_response({"error": f"Unknown action {act}"}, status=400)


@web.middleware
async def _compress(request: web.Request, handler):
    """gzip the page and JSON (they shrink ~80%), so the browser gets them faster."""
    resp = await handler(request)
    if isinstance(resp, web.Response) and "Content-Encoding" not in resp.headers \
            and "gzip" in request.headers.get("Accept-Encoding", "") \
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
    return _page("analytics.html", request)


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


async def api_desk_pics(request):
    """Pipeline card: add analytics screenshots for one stat of a game. They go into that game's analytics
    pack (same place as the Analytics page and /sendgame), and the stat is ticked as received."""
    import analytics
    reader = await request.multipart()
    uid, stat, saved = None, None, []
    try:
        while (part := await reader.next()) is not None:
            if part.name == "uid":
                uid = int(await part.text())
            elif part.name == "stat":
                stat = (await part.text()).strip()
            elif part.name == "file" and uid and stat:
                if stat not in pipeline.STAT_SECTION:
                    return web.json_response({"error": f"Unknown stat {stat}"}, status=400)
                if not _may_change(request, uid):
                    return web.json_response({"error": "A teammate already contacted this game."}, status=403)
                data = await part.read(decode=False)
                if not data:
                    continue
                if len(data) > 15_000_000:
                    return web.json_response({"error": f"{part.filename} is over 15 MB"}, status=400)
                info = pipeline.game_info(uid)
                place = re.search(r"/games/(\d+)", info.get("url") or "")
                pack = analytics.pack_for_universe(uid, info.get("name") or f"Universe {uid}", int(place.group(1)) if place else None)
                saved.append(analytics.add_file(pack["id"], pipeline.STAT_SECTION[stat], part.filename or "screenshot.png", bytes(data)))
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    if saved and uid:
        o = pipeline._row(uid)
        if not o["stats"].get(stat):
            o["stats"][stat] = True
            pipeline.update(uid, stats=o["stats"])
    return web.json_response({"ok": True, "files": saved})


async def api_analytics_file(request):
    import analytics
    fp = analytics.file_path(int(request.match_info["fid"]))
    if not fp:
        raise web.HTTPNotFound()
    return web.FileResponse(fp[0], headers={"Cache-Control": "max-age=86400"})


_PUBLIC_PATHS = {
    "/sw.js",                      # service worker (no user data in it)
    "/api/discord/interactions",   # verified by Discord's Ed25519 signature
    "/api/cron/scan",              # verified by CRON_SECRET
    "/home",
    "/privacy",
    "/terms",
    "/tos",
    "/robots.txt",
    "/google31d2af2799123e5f.html",
    "/api/public/showcase",   # home page: public Roblox stats of a few pool games, nothing private
    "/api/public/studio",     # sign-up page: the studio name behind a studio invite link
    "/login",
    "/register",
    "/signup",
    "/favicon.ico",
    "/api/auth/me",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/logout",
    "/api/n8n/alerts",   # these check their own key (N8N_KEY) instead of a sign-in
    "/api/n8n/brief",
    "/api/n8n/ask",
    "/api/discord/poll",   # checks its own key (CRON_SECRET from Vercel Cron, or N8N_KEY / ?key=)
}


def _phone(raw: str | None) -> str:
    """'+972 52-388-1487' / '0523881487' -> '972523881487' (WhatsApp's format)."""
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("0") and len(d) == 10:   # Israeli local format
        d = "972" + d[1:]
    return d


async def api_whatsapp_send(request: web.Request) -> web.Response:
    """'Send to WhatsApp' button: a game summary to your own WhatsApp (CallMeBot), or a wa.me link that
    opens WhatsApp with the message ready (to the AI bot's number when WHATSAPP_BOT is set)."""
    from urllib.parse import quote as q
    b = await request.json()
    uid = int(b.get("uid") or 0)
    if not uid:
        return web.json_response({"error": "No game"}, status=400)
    info = pipeline.game_info(uid)
    if not info.get("name") or info["name"].startswith("Universe "):
        r = await analyze(uid, deep=False)
        if r:
            info = pipeline.game_info(uid)
    votes = db.get_votes_meta(uid) or {}
    up, down = votes.get("upVotes") or 0, votes.get("downVotes") or 0
    ccu, visits = info.get("ccu") or 0, info.get("visits") or 0
    lines = [f"🎮 *{info.get('name') or uid}*",
             f"{ccu:,} CCU · {visits:,} visits · {ccu / (visits / 1e6) if visits else 0:,.0f} per 1M"
             + (f" · {up / (up + down):.0%} likes" if up + down else ""),
             f"By {info.get('creator') or '?'} · score {info.get('score') or '?'}",
             info.get("url") or "",
             "", str(b.get("question") or "Is this worth submitting?")]
    text = "\n".join(lines)
    user = request.get("user") or {}
    me = _phone(next((p.partition(":")[0] for p in (os.getenv("WHATSAPP_USERS") or "").split(",")
                      if p.partition(":")[2].strip().lower() == (user.get("username") or "").lower()), ""))
    import wa_send
    if me and wa_send.configured():
        # Official Meta API: the bot messages you (normal message, or the approved template after 24h)
        res = await wa_send.send(me, text)
        if res["ok"]:
            return web.json_response({"sent": True, "via": res["via"]})
        print("whatsapp send failed:", res["error"])
    bot = _phone(os.getenv("WHATSAPP_BOT") or "")
    return web.json_response({"sent": False, "link": f"https://wa.me/{bot}?text={q(text)}"})


async def api_discord_send(request: web.Request) -> web.Response:
    """'Send to Discord' button: the full game pack (stats, links, contacts, partner fit, analytics
    screenshots) to your own Discord DMs from the bot."""
    import discord_dm
    import wa_scout
    b = await request.json()
    uid = int(b.get("uid") or 0)
    user = request.get("user") or {}
    to = discord_dm.user_id_for(user.get("username"), user.get("role") == "admin")
    if not to and user.get("id"):
        to = await _in_thread(discord_dm.user_id_for, user.get("username"), user.get("role") == "admin", user.get("id"))
    if not uid:
        return web.json_response({"error": "No game"}, status=400)
    if not discord_dm.configured():
        return web.json_response({"error": "Discord isn't set up on the server (DISCORD_TOKEN, DISCORD_TAG_USER)."})
    if not to:
        return web.json_response({"error": "Your Discord account isn't linked yet (connect it in Settings -> Connect Discord, or ask an admin to add you to DISCORD_USERS)."})
    msg = await wa_scout._discord_pack(rbx, uid, str(b.get("note") or ""), to=to, title="Sent from the site")
    ok = msg.startswith("📨")
    return web.json_response({"sent": ok, "error": "" if ok else msg.strip("()")})


async def api_discord_poll(request: web.Request) -> web.Response:
    """Called every minute by Vercel Cron (or any pinger): answer new Discord messages. See discord_poll.py."""
    import hmac
    import discord_poll
    keys = [k for k in ((os.getenv("CRON_SECRET") or "").strip(), (os.getenv("N8N_KEY") or "").strip()) if len(k) >= 16]
    auth_h = request.headers.get("Authorization", "")
    got = [request.headers.get("X-N8N-Key", ""), request.query.get("key", ""), auth_h[7:] if auth_h.startswith("Bearer ") else ""]
    if not keys or not any(hmac.compare_digest(k.encode(), g.strip().encode()) for k in keys for g in got if g):
        return web.json_response({"error": "Missing or wrong key (CRON_SECRET or N8N_KEY)."}, status=401)
    await _pull_marks(force=True)
    return web.json_response(await discord_poll.poll(rbx), headers={"Cache-Control": "no-store"})


async def api_n8n_ask(request: web.Request) -> web.Response:
    """A WhatsApp message (text and/or images) from n8n -> the AI scout's reply."""
    if (denied := _n8n_denied(request)) is not None:
        return denied
    try:
        b = await request.json()
    except Exception:
        return web.json_response({"error": "Send JSON: {from, text, images: [{mime, data}]}"}, status=400)
    sender = _phone(str(b.get("from") or ""))
    allowed = {_phone(p) for p in (os.getenv("WHATSAPP_ALLOWED") or "").split(",") if p.strip()}
    if not sender or sender not in allowed:
        # Only the numbers in WHATSAPP_ALLOWED may use the AI (it costs money and sees team data)
        return web.json_response({"text": "", "ignored": True, "reason": "sender not in WHATSAPP_ALLOWED"})
    import wa_scout
    await _pull_marks(force=True)
    images = b.get("images") or []
    if b.get("image"):
        images.append({"mime": b.get("mime") or "image/jpeg", "data": b["image"]})
    reply = await wa_scout.ask(rbx, sender, str(b.get("text") or ""), images)
    return web.json_response({"text": reply, "to": sender}, headers={"Cache-Control": "no-store"})


# ---------------- n8n (WhatsApp alerts): notify-only feeds, see n8n_feed.py ----------------
def _n8n_denied(request: web.Request) -> web.Response | None:
    import hmac
    key = (os.getenv("N8N_KEY") or "").strip()
    got = (request.headers.get("X-N8N-Key") or request.query.get("key") or "").strip()
    if len(key) < 16:
        return web.json_response({"error": "Set N8N_KEY (16+ characters) on the server first."}, status=503)
    if not hmac.compare_digest(key.encode(), got.encode()):
        return web.json_response({"error": "Wrong or missing X-N8N-Key."}, status=401)
    return None


async def api_n8n_alerts(request: web.Request) -> web.Response:
    if (denied := _n8n_denied(request)) is not None:
        return denied
    import n8n_feed
    await _pull_marks(force=True)
    data = await n8n_feed.alerts(rbx, mark=request.query.get("preview") not in ("1", "true"))   # preview: test without using up alerts
    out = {"count": data["count"], "text": data["text"]}
    if data["count"] and request.query.get("send") in ("1", "true"):
        out["whatsapp"] = await _wa_to_me(data["text"])
    return web.json_response(out, headers={"Cache-Control": "no-store"})


async def _wa_to_me(text: str) -> dict:
    """Send to WHATSAPP_TO through Meta's official API (alerts and the morning brief)."""
    import wa_send
    to = os.getenv("WHATSAPP_TO") or ""
    if not to:
        return {"ok": False, "error": "WHATSAPP_TO not set"}
    return await wa_send.send(to, text)


async def api_n8n_brief(request: web.Request) -> web.Response:
    if (denied := _n8n_denied(request)) is not None:
        return denied
    import n8n_feed
    await _pull_marks(force=True)
    token = pipeline.CURRENT_USER.set(n8n_feed.find_user(request.query.get("user")))
    try:
        data = await asyncio.to_thread(n8n_feed.brief)
    finally:
        pipeline.CURRENT_USER.reset(token)
    if request.query.get("send") in ("1", "true"):
        data["whatsapp"] = await _wa_to_me(data["text"])
    return web.json_response(data, headers={"Cache-Control": "no-store"})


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
_CLOUD_ON: bool | None = None
_LAST_PULL = [0.0]
PULL_EVERY_S = 3
WRITE_COOKIE = "dashy_w"          # when this browser last changed something (ms)
_MY_WRITES: dict[int, None] = {}  # write stamps issued by this server (it already has those changes)


def _sync_all() -> int:
    import cloud_sync
    import shared
    return cloud_sync.pull(force=True) + shared.sync(force=True)


async def _pull_marks(force: bool = False, need_after: float | None = None):
    """Bring in what teammates changed on other copies of the site (Turso): marks, follow-ups, notes,
    DM counts, deals, settings. At most every few seconds, or right away before a change and when this
    browser changed something on another copy (so your own click never looks lost)."""
    global _PULL_LOCK, _CLOUD_ON
    import cloud_sync
    if _CLOUD_ON is None:
        _CLOUD_ON = cloud_sync.enabled()
    if not _CLOUD_ON:
        return
    if _PULL_LOCK is None:
        _PULL_LOCK = asyncio.Lock()
    need = (need_after or time.time()) if force else None
    if force and _LAST_PULL[0] >= need:
        return  # a pull that started after we needed one has already finished
    if not force and not _PULL_LOCK.locked() and time.time() - _LAST_PULL[0] < PULL_EVERY_S:
        return
    async with _PULL_LOCK:
        # Many requests arriving together share one pull: whoever waited behind a pull that began
        # after they arrived doesn't need another one.
        if force and _LAST_PULL[0] >= need:
            return
        if not force and time.time() - _LAST_PULL[0] < PULL_EVERY_S:
            return
        started = time.time()
        try:
            n = await asyncio.get_running_loop().run_in_executor(None, _sync_all)
            _LAST_PULL[0] = started
            if n:
                bust_read_cache()
            import shared
            if shared.take_changed() & {"picker_labels", "feedback"}:
                _retrain_soon()  # teammates marked games good/bad on another copy: learn from them here too
        except Exception as e:
            print("cloud pull error:", e)


async def _pull_marks_loop():
    while True:
        await _pull_marks()
        await asyncio.sleep(10)


def _needs_fresh(request: web.Request) -> float | None:
    """When this browser changed something on another copy that we haven't pulled yet: its time."""
    raw = request.cookies.get(WRITE_COOKIE, "")
    if not raw.isdigit():
        return None
    ms = int(raw)
    return ms / 1000 if ms not in _MY_WRITES and ms / 1000 > _LAST_PULL[0] else None


_FLUSH: dict = {"fut": None}


async def _flush_shared(resp: web.StreamResponse | None) -> None:
    """Send this request's changes to Turso before answering (Vercel may freeze the copy right after).
    One flush runs at a time and takes everything waiting, so a burst of saves shares a round trip."""
    import shared
    if not shared.pending():
        return
    for _ in range(3):
        fut = _FLUSH["fut"]
        if fut is None or fut.done():
            fut = _FLUSH["fut"] = asyncio.get_running_loop().run_in_executor(None, shared.flush)
        try:
            await asyncio.shield(fut)
        except Exception as e:
            print("shared flush error:", e)
            break
        if not shared.pending():
            break
    if resp is not None and not resp.prepared:
        ms = int(time.time() * 1000)
        _MY_WRITES[ms] = None
        while len(_MY_WRITES) > 2000:
            _MY_WRITES.pop(next(iter(_MY_WRITES)))
        resp.set_cookie(WRITE_COOKIE, str(ms), max_age=120, path="/", httponly=True, samesite="Lax")


# Changes that affect everyone (limits, views, alerts, the Discord bot, deleting shared data, heavy
# retrains) are for admins. Everyone can scout, claim games and track their own outreach.
_ADMIN_ONLY = {
    ("POST", "/api/settings"), ("POST", "/api/alerts/toggle"), ("POST", "/api/announce"),
    ("GET", "/api/dmbot"), ("POST", "/api/dmbot"), ("POST", "/api/training/delete"),
    ("POST", "/api/refresh_learning"), ("POST", "/api/picks/train"), ("POST", "/api/picks/xgb"),
    ("GET", "/api/admin/invite"), ("POST", "/api/admin/invite"), ("GET", "/api/admin/users"), ("POST", "/api/admin/users"),
    ("GET", "/api/admin/dashboard"), ("GET", "/api/admin/user_detail"),
    ("GET", "/api/admin/studios"), ("POST", "/api/admin/studios"), ("POST", "/api/admin/plan"),
    ("POST", "/api/admin/deep_scan"),
}


VIEW_COOKIE = "dashy_view"


async def api_auth_view(request: web.Request) -> web.Response:
    """Admins only: look at the site as a free / trial / Elite account, or back as admin (mode "")."""
    user = request.get("user") or {}
    if "admin" not in (user.get("role"), user.get("real_role")):
        return web.json_response({"error": "Only admins can do that."}, status=403)
    try:
        mode = str((await request.json()).get("mode") or "")
    except Exception:
        mode = ""
    resp = web.json_response({"ok": True, "mode": mode if mode in billing.PREVIEW else ""},
                             headers={"Cache-Control": "no-store"})
    if mode in billing.PREVIEW:
        resp.set_cookie(VIEW_COOKIE, mode, max_age=7 * 86400, path="/", httponly=True, samesite="Lax",
                        secure=request.secure or request.headers.get("X-Forwarded-Proto") == "https")
    else:
        resp.del_cookie(VIEW_COOKIE, path="/")
    return resp


def _is_admin(request: web.Request) -> bool:
    return (request.get("user") or {}).get("role") == "admin"


@web.middleware
async def _auth_middleware(request: web.Request, handler):
    path = request.path
    is_api = path.startswith("/api/")
    is_write = is_api and request.method not in ("GET", "HEAD", "OPTIONS")
    cookie = request.cookies.get(auth.COOKIE_NAME)
    user = auth.cached_session(cookie) if cookie else None
    if user is auth.MISS:  # first request from this person on this copy in a minute: ask the account store
        if auth.shared_accounts():
            user = await asyncio.get_running_loop().run_in_executor(None, auth.verify_session_cookie, cookie)
        else:
            user = auth.verify_session_cookie(cookie)
    if user and user.get("role") == "admin" and request.cookies.get(VIEW_COOKIE) in billing.PREVIEW:
        # "View site as": the admin gets a normal scout account with the chosen plan, so plan limits,
        # pop-ups and admin-only pages behave exactly like they do for everyone else
        user = {**user, "role": "scout", "real_role": "admin", "preview_plan": request.cookies.get(VIEW_COOKIE)}
    request["user"] = user
    token = pipeline.CURRENT_USER.set(user)
    try:
        if path in _PUBLIC_PATHS:
            return await handler(request)
        if user is None:
            if path == "/" and request.method in ("GET", "HEAD"):
                return _page("home.html", request)   # visitors see who we are; members get the app
            if is_api:
                return web.json_response({"error": "Authentication required", "login_url": "/login"},
                                         status=401, headers={"Cache-Control": "no-store"})
            nxt = auth.safe_next_url(request.rel_url.human_repr())
            raise web.HTTPFound(f"/login?next={quote(nxt, safe='/')}")
        if user.get("preview_plan") and is_write and path.startswith("/api/billing"):
            return web.json_response({"error": "You're viewing the site as a normal account, so payments are off. "
                                               "Switch back to admin in Settings."}, status=403,
                                     headers={"Cache-Control": "no-store"})
        if (request.method, path) in _ADMIN_ONLY and user.get("role") != "admin":
            return web.json_response({"error": "Only an admin can change that."}, status=403,
                                     headers={"Cache-Control": "no-store"})
        if is_api and user.get("role") != "admin" and (need := billing.needed_for(request.method, path)):
            if auth.shared_accounts():
                p = await asyncio.get_running_loop().run_in_executor(None, billing.auto_trial, user)
            else:
                p = billing.auto_trial(user)
            if p["rank"] < billing.RANK[need]:
                msg = (f"That needs the {billing.PLANS[need]['name']} plan." if p.get("plan")
                       else "Start your free trial or pick a plan to use that." if p.get("trial_available")
                       else "Your free trial has ended. Pick a plan to use that.")
                return web.json_response({"error": msg, "need_plan": need, "plan": p}, status=402,
                                         headers={"Cache-Control": "no-store"})
        if is_api and path != "/api/track":   # click logging doesn't need the latest team data
            fresh = _needs_fresh(request)
            await _pull_marks(force=bool(is_write or fresh), need_after=None if is_write else fresh)
        return await handler(request)
    finally:
        pipeline.CURRENT_USER.reset(token)


# ---------------- Shared reads: many people, one computation ----------------
# The app polls the board and watchlist every minute per open tab. When lots of people have it open,
# identical reads arriving together share one computation (single-flight) and reuse it for a few
# seconds. Any change (a POST to /api/..., or marks pulled from the cloud) clears it at once, so
# nobody sees their own click "not stick".
_READ_TTL = {
    "/api/desk": 5, "/api/leads": 5, "/api/watch": 5, "/api/status": 3, "/api/games": 20,
    "/api/claude": 10, "/api/picks": 20, "/api/picks/next": 20, "/api/deals": 10, "/api/training": 10,
    "/api/settings": 15, "/api/views": 15, "/api/alerts": 15,
}
# Answers that differ per person (claimed games, own notes/deals/DM counts) are cached per person
# (games, picks and views too: scouts can have their own views and their own skipped games)
_PER_USER_READS = {"/api/desk", "/api/leads", "/api/deals", "/api/status", "/api/games", "/api/picks", "/api/picks/next", "/api/views"}
_READ_CACHE_MAX = 500
_read_cache: dict[tuple, tuple] = {}
_read_inflight: dict[tuple, asyncio.Future] = {}
_read_gen = [0]


_read_user_gen: dict = {}


def bust_read_cache(only_user: int | None = None) -> None:
    """Drop cached answers. only_user: the change was private to that person (their own notes),
    so other people's cached boards are still right."""
    if only_user is not None:
        _read_user_gen[only_user] = _read_user_gen.get(only_user, 0) + 1
        for k in [k for k in _read_cache if k[2] == only_user]:
            _read_cache.pop(k, None)
        return
    _read_gen[0] += 1
    _read_cache.clear()


def _snapshot(resp: web.Response) -> tuple:
    hdrs = {k: v for k, v in resp.headers.items() if k.lower() not in ("content-length", "content-encoding", "content-type")}
    return resp.status, bytes(resp.body), resp.content_type, resp.charset, hdrs


def _from_snapshot(snap: tuple) -> web.Response:
    status, body, ctype, charset, hdrs = snap
    return web.Response(status=status, body=body, content_type=ctype, charset=charset, headers=hdrs)


@web.middleware
async def _shared_reads(request: web.Request, handler):
    path = request.path
    if not path.startswith("/api/") or path == "/api/track":   # a click log write changes nothing anyone reads
        return await handler(request)
    if request.method not in ("GET", "HEAD"):
        resp = None
        try:
            resp = await handler(request)
            return resp
        finally:
            # a write happened (or was attempted): next read recomputes
            bust_read_cache(_user_id(request) if request.get("private_write") else None)
            await _flush_shared(resp)
    ttl = _READ_TTL.get(path)
    if not ttl:
        return await handler(request)
    uid = (request.get("user") or {}).get("id") if path in _PER_USER_READS else None
    key = (path, request.query_string, uid)
    now = time.monotonic()
    hit = _read_cache.get(key)
    if hit and hit[0] > now:
        return _from_snapshot(hit[1])
    fut = _read_inflight.get(key)
    if fut is not None:
        snap = await asyncio.shield(fut)
        if snap is not None:
            return _from_snapshot(snap)
        return await handler(request)
    fut = asyncio.get_running_loop().create_future()
    _read_inflight[key] = fut
    gen, ugen = _read_gen[0], _read_user_gen.get(uid)
    snap = None
    try:
        resp = await handler(request)
        if isinstance(resp, web.Response) and resp.status == 200 and resp.body is not None \
                and not isinstance(resp, web.FileResponse):
            snap = _snapshot(resp)
            if gen == _read_gen[0] and ugen == _read_user_gen.get(uid):  # nothing changed while computing
                if len(_read_cache) >= _READ_CACHE_MAX:
                    _read_cache.clear()
                _read_cache[key] = (time.monotonic() + ttl, snap)
        return resp
    finally:
        _read_inflight.pop(key, None)
        if not fut.done():
            fut.set_result(snap)


async def handle_login(request: web.Request) -> web.Response:
    return _page("login.html", request)


def _store_error(e: Exception) -> str:
    """Say why the account store failed, without leaking secrets, so it can be fixed from the message."""
    m = str(e)
    if "HTTP 401" in m or "HTTP 403" in m or "JWT" in m:
        why = "Turso rejected the token. Paste TURSO_AUTH_TOKEN again in Vercel (or make a new one), then redeploy."
    elif "HTTP 404" in m:
        why = "Turso can't find that database. Check TURSO_DATABASE_URL in Vercel."
    elif "unreachable" in m:
        why = "Turso didn't answer (" + m.split(":", 1)[-1].strip()[:80] + "). Check TURSO_DATABASE_URL."
    elif "codec" in m or "ordinal" in m:
        why = "The Turso settings in Vercel contain odd characters. Paste them again from .env."
    else:
        why = type(e).__name__ + ": " + m[:120]
    if "(token sent:" in m:
        why += " " + m[m.index("(token sent:"):]
    return "Couldn't reach the account store. " + why


async def api_auth_me(request: web.Request) -> web.Response:
    user = request.get("user")
    if user:
        try:
            st = await _in_thread(auth.get_tos_status, int(user["id"]))
            user = {**user, "tos_accepted": st["accepted"], "tos_ts": st["ts"], "tos_version": auth.TOS_VERSION}
        except Exception:
            user = {**user, "tos_accepted": False, "tos_ts": 0, "tos_version": auth.TOS_VERSION}
        try:
            user["plan"] = await _in_thread(billing.auto_trial, user)   # starts the 7-day trial on first sign-in
            s = await _in_thread(studio_links.studio_of, int(user["id"]))
            user["studio"] = s["name"] if s else None
        except Exception as e:
            print("auth/me: plan lookup failed:", e)
    return web.json_response({"authenticated": user is not None, "user": user,
                              "invite_required": auth.INVITE_REQUIRED},
                             headers={"Cache-Control": "no-store"})


async def api_auth_tos(request: web.Request) -> web.Response:
    user = request.get("user")
    if not user:
        return _no_store({"error": "Authentication required"}, 401)
    st = await _in_thread(auth.accept_tos, int(user["id"]))
    return _no_store({"ok": True, **st})


# Sign-in attempts per (IP, username): slows down password guessing without bothering real people
_LOGIN_FAILS: dict[tuple[str, str], list[float]] = {}
_LOGIN_WINDOW_S, _LOGIN_MAX_FAILS = 15 * 60, 8


def _client_ip(request: web.Request) -> str:
    fwd = request.headers.get("X-Forwarded-For", "")
    return (fwd.split(",")[0].strip() if fwd else "") or (request.remote or "?")


def _login_blocked(key: tuple[str, str]) -> bool:
    now = time.time()
    fails = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW_S]
    _LOGIN_FAILS[key] = fails
    if len(_LOGIN_FAILS) > 10_000:
        _LOGIN_FAILS.clear()
    return len(fails) >= _LOGIN_MAX_FAILS


def _no_store(data: dict, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


async def _in_thread(fn, *args, **kwargs):
    """Password hashing and account-store calls: keep them off the event loop."""
    return await asyncio.get_running_loop().run_in_executor(None, lambda: fn(*args, **kwargs))


def _accounts_unavailable() -> web.Response | None:
    """On Vercel every copy has its own throwaway disk: accounts there only work through Turso."""
    if os.environ.get("VERCEL") and not auth.shared_accounts():
        return _no_store({"error": "Accounts aren't set up on this server yet: add TURSO_DATABASE_URL and "
                                   "TURSO_AUTH_TOKEN in Vercel, then redeploy."}, 503)
    return None


async def api_auth_register(request: web.Request) -> web.Response:
    if (bad := _accounts_unavailable()) is not None:
        return bad
    try:
        body = await request.json()
    except Exception:
        body = {}
    key = (_client_ip(request), "#register")
    if _login_blocked(key):
        return _no_store({"error": "Too many tries. Wait a few minutes and try again."}, 429)
    studio_code = str(body.get("studio") or "").strip()
    try:
        link = await _in_thread(studio_links.active, studio_code) if studio_code else None
    except Exception:
        link = None
    if studio_code and not link:
        return _no_store({"error": "That studio invite link isn't valid any more. Ask for a new one."}, 400)
    try:
        user = await _in_thread(
            auth.create_user,
            username=str(body.get("username") or ""),
            password=str(body.get("password") or ""),
            # a studio link is an invite on its own
            invite_code=(await _in_thread(auth.get_invite_code)) if link else str(body.get("invite_code") or ""),
            email=str(body.get("email") or ""),
            display_name=str(body.get("display_name") or ""),
            scout_name=str(body.get("scout_name") or ""),
            discord_tag=str(body.get("discord_tag") or ""),
            accept_tos_flag=bool(body.get("accept_tos")),
        )
    except ValueError as e:
        if "invite" in str(e).lower():
            _LOGIN_FAILS.setdefault(key, []).append(time.time())
        return _no_store({"error": str(e)}, 400)
    except Exception as e:
        print("register error:", e)
        return _no_store({"error": _store_error(e)}, 503)
    try:   # everyone starts on the 7-day trial, no claim step
        await _in_thread(billing.auto_trial, user)
    except Exception as e:
        print("register: trial start failed:", e)
    if link:
        try:
            await _in_thread(studio_links.join, int(user["id"]), link["code"])
        except Exception as e:
            print("studio join failed:", e)
    tok, ttl = auth.create_session(user, remember=bool(body.get("remember", True)))
    resp = _no_store({"ok": True, "user": user})
    _set_auth_cookie(resp, tok, ttl, request)
    return resp


async def api_auth_login(request: web.Request) -> web.Response:
    if (bad := _accounts_unavailable()) is not None:
        return bad
    try:
        body = await request.json()
    except Exception:
        body = {}
    ident = str(body.get("username") or body.get("email") or "").strip()
    password = str(body.get("password") or "")
    key = (_client_ip(request), ident.lower())
    if _login_blocked(key):
        return _no_store({"error": "Too many wrong passwords. Wait 15 minutes and try again."}, 429)
    try:
        user = await _in_thread(auth.authenticate_user, ident, password)
    except Exception as e:
        print("login error:", e)
        return _no_store({"error": _store_error(e)}, 503)
    if not user:
        _LOGIN_FAILS.setdefault(key, []).append(time.time())
        return _no_store({"error": "Wrong username or password."}, 401)
    _LOGIN_FAILS.pop(key, None)
    tok, ttl = auth.create_session(user, remember=bool(body.get("remember", True)))
    resp = _no_store({"ok": True, "user": user})
    _set_auth_cookie(resp, tok, ttl, request)
    return resp


async def api_auth_logout(request: web.Request) -> web.Response:
    resp = _no_store({"ok": True})
    resp.del_cookie(auth.COOKIE_NAME, path="/")
    return resp


async def api_auth_ai_taste(request: web.Request) -> web.Response:
    """Settings → Personalise the AI. GET: your text. POST {text}: save it."""
    user = request.get("user")
    if not user:
        return _no_store({"error": "Authentication required"}, 401)
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = {}
        return _no_store({"text": await _in_thread(auth.set_ai_taste, user["id"], str(body.get("text") or ""))})
    return _no_store({"text": await _in_thread(auth.get_ai_taste, user["id"]), "max": auth.AI_TASTE_MAX})


async def api_auth_dm_script(request: web.Request) -> web.Response:
    """Settings → Outreach DM script. GET: current template + default. POST {text}: save or reset."""
    user = request.get("user")
    if not user:
        return _no_store({"error": "Authentication required"}, 401)
    uid = int(user["id"])
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = {}
        out = {"default": scripts.DEFAULT_DM_SCRIPT}
        if "partners" in body:
            out["partners"] = await _in_thread(scripts.save_partner_links, str(body.get("partners") or ""), uid)
        if body.get("reset") or "text" in body:
            raw = "" if body.get("reset") else str(body.get("text") or "")
            try:
                out["text"] = await _in_thread(scripts.save_custom_template, raw, uid)
            except ValueError as e:
                return _no_store({"error": str(e)}, 400)
        bust_read_cache()
        return _no_store(out)
    cur = await _in_thread(scripts.get_custom_template, uid)
    partners = await _in_thread(scripts.get_partner_links, uid)
    return _no_store({"text": cur, "default": scripts.DEFAULT_DM_SCRIPT, "partners": partners})


async def api_auth_discord(request: web.Request) -> web.Response:
    """Link this account to Discord. GET: status. POST {action: 'code'} makes a one-time code, 'unlink' removes it."""
    user = request.get("user")
    if not user:
        return _no_store({"error": "Authentication required"}, 401)
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = {}
        act = str(body.get("action") or "code")
        if act == "unlink":
            await _in_thread(auth.unlink_discord, user["id"])
        elif act == "code":
            c = await _in_thread(auth.discord_link_code, user["id"])
            return _no_store({"linked": await _in_thread(auth.discord_link_of, user["id"]), **c})
    return _no_store({"linked": await _in_thread(auth.discord_link_of, user["id"])})


async def api_auth_profile(request: web.Request) -> web.Response:
    user = request.get("user")
    if not user:
        return _no_store({"error": "Authentication required"}, 401)
    if request.method == "GET":
        return _no_store({"user": user})
    try:
        body = await request.json()
    except Exception:
        body = {}
    try:
        updated = await _in_thread(
            auth.update_profile,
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
        return _no_store({"error": str(e)}, 400)
    tok, ttl = auth.create_session(updated, remember=True)
    resp = _no_store({"ok": True, "user": updated})
    _set_auth_cookie(resp, tok, ttl, request)
    return resp


# ---------------- Admin: invite code and accounts ----------------
async def api_admin_invite(request: web.Request) -> web.Response:
    if request.method == "POST":
        try:
            b = await request.json()
            code = await _in_thread(auth.set_invite_code, str(b.get("code") or ""))
        except ValueError as e:
            return _no_store({"error": str(e)}, 400)
        return _no_store({"ok": True, "code": code})
    return _no_store({"code": await _in_thread(auth.get_invite_code), "shared": auth.shared_accounts()})


async def api_admin_users(request: web.Request) -> web.Response:
    user = request.get("user")
    if not user or user.get("role") != "admin":
        return _no_store({"error": "Admin access required"}, 403)
    if request.method == "POST":
        try:
            b = await request.json()
            act = b.get("action")
            if act == "reset_password":
                uid = b.get("id") or b.get("username")
                pw = (b.get("password") or "").strip()
                if not pw:
                    return _no_store({"error": "Password cannot be empty"}, 400)
                u = await _in_thread(auth.reset_user_password, uid, pw)
                return _no_store({"ok": True, "user": u, "message": f"Password reset for @{u['username']}"})
            elif act == "set_role":
                uid = int(b["id"])
                role = str(b.get("role") or "").strip().lower()
                if uid == int(user["id"]) and role != "admin":
                    return _no_store({"error": "You can't remove your own admin role."}, 400)
                u = await _in_thread(auth.set_role, uid, role)
                return _no_store({"ok": True, "user": u, "message": f"@{u['username']} is now {u['role']}"})
            else:
                await _in_thread(auth.set_disabled, int(b["id"]), bool(b.get("disabled", True)))
        except (KeyError, TypeError, ValueError) as e:
            return _no_store({"error": str(e) or "Invalid request"}, 400)
    return _no_store({"users": await _in_thread(auth.list_users)})


def _build_admin_dashboard() -> dict:
    now = int(time.time())
    users = auth.list_users()
    leads_status = dict(db.DB.execute("SELECT universe_id, status FROM leads").fetchall())
    outreach_rows = db.DB.execute(
        "SELECT universe_id, contacted_by, contacted_ts, replied_ts, followups, stats, submissions FROM outreach"
    ).fetchall()
    priv_rows = db.DB.execute(
        "SELECT universe_id, user_id, owner, contact, notes, offer, other_studios, updated_ts FROM outreach_private"
    ).fetchall()
    dm_rows = db.DB.execute(
        "SELECT universe_id, account, kind, variant, ts, user_id FROM dm_log ORDER BY ts DESC"
    ).fetchall()
    deal_rows = db.DB.execute(
        "SELECT id, game, amount, my_cut, user_id, user_name, note, ts FROM deals ORDER BY ts DESC"
    ).fetchall()

    # Map per-user aggregates
    by_user: dict[int, dict] = {}
    for u in users:
        uid = int(u["id"])
        by_user[uid] = {
            **u,
            "contacted_uids": set(),
            "replied_uids": set(),
            "talking_uids": set(),
            "followups_sent": 0,
            "dms_24h": 0,
            "dms_7d": 0,
            "dms_total": 0,
            "deals_count": 0,
            "deals_volume": 0.0,
            "deals_commission": 0.0,
            "notes_count": 0,
            "last_active_ts": int(u.get("last_login_ts") or u.get("created_ts") or 0),
        }

    for guniv, c_by, c_ts, r_ts, fups, stats_j, subs_j in outreach_rows:
        owner_uid = int(c_by) if c_by and int(c_by) in by_user else None
        if owner_uid is not None:
            entry = by_user[owner_uid]
            entry["contacted_uids"].add(guniv)
            st = leads_status.get(guniv) or "contacted"
            if r_ts or st in ("replied", "interested", "deal"):
                entry["replied_uids"].add(guniv)
            if st in ("replied", "interested") or (subs_j and subs_j != "{}") or (stats_j and stats_j != "{}"):
                entry["talking_uids"].add(guniv)
            if c_ts and c_ts > entry["last_active_ts"]:
                entry["last_active_ts"] = int(c_ts)
            if r_ts and r_ts > entry["last_active_ts"]:
                entry["last_active_ts"] = int(r_ts)

    for guniv, p_uid, owner, contact, notes, offer, other_st, u_ts in priv_rows:
        if p_uid and int(p_uid) in by_user:
            entry = by_user[int(p_uid)]
            if notes or offer or contact or other_st:
                entry["notes_count"] += 1
            if u_ts and int(u_ts) > entry["last_active_ts"]:
                entry["last_active_ts"] = int(u_ts)

    for guniv, acct, kind, var, ts, d_uid in dm_rows:
        target_uid = int(d_uid) if (d_uid and int(d_uid) in by_user) else None
        if target_uid is not None:
            entry = by_user[target_uid]
            entry["dms_total"] += 1
            if kind == "opener" and guniv:
                entry["contacted_uids"].add(guniv)
            elif kind == "followup":
                entry["followups_sent"] += 1
            if ts and ts >= now - 86400:
                entry["dms_24h"] += 1
            if ts and ts >= now - 7 * 86400:
                entry["dms_7d"] += 1
            if ts and int(ts) > entry["last_active_ts"]:
                entry["last_active_ts"] = int(ts)

    for did, gname, amt, cut, dl_uid, dl_uname, note, ts in deal_rows:
        target_uid = int(dl_uid) if (dl_uid and int(dl_uid) in by_user) else None
        if target_uid is None and dl_uname:
            low = str(dl_uname).strip().lower()
            for u in users:
                if low in (u["username"].lower(), (u.get("display_name") or "").lower(), (u.get("scout_name") or "").lower()):
                    target_uid = int(u["id"])
                    break
        if target_uid is not None and target_uid in by_user:
            entry = by_user[target_uid]
            entry["deals_count"] += 1
            entry["deals_volume"] += float(amt or 0)
            entry["deals_commission"] += float(cut or 0)
            if ts and int(ts) > entry["last_active_ts"]:
                entry["last_active_ts"] = int(ts)

    user_list = []
    totals = {
        "users_count": len(users),
        "tos_accepted_count": 0,
        "total_contacted": 0,
        "total_replied": 0,
        "total_talking": 0,
        "total_followups": 0,
        "total_dms_24h": 0,
        "total_dms_all": 0,
        "total_deals_count": len(deal_rows),
        "total_deals_volume": sum(float(r[2] or 0) for r in deal_rows),
        "total_deals_commission": sum(float(r[3] or 0) for r in deal_rows),
    }
    for uid, entry in by_user.items():
        c_cnt = len(entry.pop("contacted_uids"))
        r_cnt = len(entry.pop("replied_uids"))
        t_cnt = len(entry.pop("talking_uids"))
        entry["contacted_count"] = c_cnt
        entry["replied_count"] = r_cnt
        entry["talking_count"] = t_cnt
        totals["total_contacted"] += c_cnt
        totals["total_replied"] += r_cnt
        totals["total_talking"] += t_cnt
        totals["total_followups"] += entry["followups_sent"]
        totals["total_dms_24h"] += entry["dms_24h"]
        totals["total_dms_all"] += entry["dms_total"]
        if entry.get("tos_accepted"):
            totals["tos_accepted_count"] += 1
        f = _kv_json(f"myfilters:{uid}", [])
        s = _kv_json(f"skips:{uid}", [])
        v = _kv_json(f"views:{uid}", {})
        entry["filters_count"] = len(f) if isinstance(f, list) else 0
        entry["skips_count"] = len(s) if isinstance(s, list) else 0
        entry["views_changed"] = len(v) if isinstance(v, dict) else 0
        user_list.append(entry)

    seen = clicks.summary()
    totals["clicks_24h"] = totals["right_clicks_24h"] = totals["active_24h"] = 0
    for entry in user_list:
        c = seen.get(int(entry["id"])) or {}
        for k in ("clicks_24h", "right_clicks_24h", "clicks_7d", "right_clicks_7d", "copies_7d"):
            entry[k] = c.get(k, 0)
        entry["last_seen_ts"] = c.get("last_seen_ts", 0)
        if entry["last_seen_ts"] > entry["last_active_ts"]:
            entry["last_active_ts"] = entry["last_seen_ts"]
        totals["clicks_24h"] += entry["clicks_24h"]
        totals["right_clicks_24h"] += entry["right_clicks_24h"]
        totals["active_24h"] += 1 if entry["clicks_24h"] else 0
    user_list.sort(key=lambda x: (-x["contacted_count"], -x["dms_total"], -x["deals_volume"], x["id"]))
    return {"totals": totals, "users": user_list, "tos_version": auth.TOS_VERSION}


def _build_admin_user_detail(target_uid: int) -> dict | None:
    users = {int(u["id"]): u for u in auth.list_users()}
    u = users.get(int(target_uid))
    if not u:
        return None
    discord_link = auth.discord_link_of(target_uid)
    ai_taste = auth.get_ai_taste(target_uid)
    dm_script = scripts.get_custom_template(target_uid)
    meta_map = db.get_all_games_meta()
    leads_map = {r[0]: (r[1], r[2], r[3]) for r in db.DB.execute("SELECT universe_id, name, score, status FROM leads").fetchall()}
    priv_map = {
        r[0]: {"owner": r[1], "contact": r[2], "notes": r[3], "offer": r[4], "other_studios": r[5], "updated_ts": r[6]}
        for r in db.DB.execute(
            "SELECT universe_id, owner, contact, notes, offer, other_studios, updated_ts FROM outreach_private WHERE user_id=?",
            (target_uid,),
        ).fetchall()
    }
    outreach_rows = db.DB.execute(
        "SELECT universe_id, owner, contact, account, contacted_ts, replied_ts, followups, last_followup_ts, "
        "other_studios, stats, offer, submissions, notes, contacted_by FROM outreach"
    ).fetchall()
    dm_rows = db.DB.execute(
        "SELECT id, universe_id, account, kind, variant, ts FROM dm_log WHERE user_id=? ORDER BY ts DESC LIMIT 200",
        (target_uid,),
    ).fetchall()
    dm_uids = {r[1] for r in dm_rows if r[1]}

    games = []
    seen_uids = set()
    for row in outreach_rows:
        guniv, o_owner, o_contact, acct, c_ts, r_ts, fups, lf_ts, o_studios, stats_j, o_offer, subs_j, o_notes, c_by = row
        p = priv_map.get(guniv) or {}
        if c_by != target_uid and guniv not in priv_map and guniv not in dm_uids:
            continue
        seen_uids.add(guniv)
        g = db.get_game_cache(guniv) or meta_map.get(guniv) or {}
        lead_info = leads_map.get(guniv) or (g.get("name") or f"Universe {guniv}", 0, "contacted")
        try:
            subs = json.loads(subs_j or "{}")
        except Exception:
            subs = {}
        try:
            st_dict = json.loads(stats_j or "{}")
        except Exception:
            st_dict = {}
        place = g.get("rootPlaceId")
        games.append({
            "uid": guniv,
            "name": g.get("name") or lead_info[0] or f"Universe {guniv}",
            "ccu": g.get("playing") or 0,
            "visits": g.get("visits") or 0,
            "url": f"https://www.roblox.com/games/{place}" if place else f"https://www.roblox.com/games?universeId={guniv}",
            "status": lead_info[2] or "contacted",
            "score": lead_info[1] or 0,
            "claimed_by_user": (c_by == target_uid),
            "account": acct or "main",
            "contacted_ts": c_ts or 0,
            "replied_ts": r_ts or 0,
            "followups": fups or 0,
            "last_followup_ts": lf_ts or 0,
            "owner": p.get("owner") or o_owner or (g.get("creator") or {}).get("name") or "",
            "contact": p.get("contact") or o_contact or "",
            "notes": p.get("notes") or (o_notes if c_by == target_uid else "") or "",
            "offer": p.get("offer") or (o_offer if c_by == target_uid else "") or "",
            "other_studios": p.get("other_studios") or (o_studios if c_by == target_uid else "") or "",
            "submissions": [k for k, v in subs.items() if v],
            "stats_received": [k for k, v in st_dict.items() if v],
        })

    for guniv, p in priv_map.items():
        if guniv in seen_uids:
            continue
        g = db.get_game_cache(guniv) or meta_map.get(guniv) or {}
        lead_info = leads_map.get(guniv) or (g.get("name") or f"Universe {guniv}", 0, "new")
        place = g.get("rootPlaceId")
        games.append({
            "uid": guniv,
            "name": g.get("name") or lead_info[0] or f"Universe {guniv}",
            "ccu": g.get("playing") or 0,
            "visits": g.get("visits") or 0,
            "url": f"https://www.roblox.com/games/{place}" if place else f"https://www.roblox.com/games?universeId={guniv}",
            "status": lead_info[2] or "new",
            "score": lead_info[1] or 0,
            "claimed_by_user": False,
            "account": "main",
            "contacted_ts": p.get("updated_ts") or 0,
            "replied_ts": 0,
            "followups": 0,
            "last_followup_ts": 0,
            "owner": p.get("owner") or (g.get("creator") or {}).get("name") or "",
            "contact": p.get("contact") or "",
            "notes": p.get("notes") or "",
            "offer": p.get("offer") or "",
            "other_studios": p.get("other_studios") or "",
            "submissions": [],
            "stats_received": [],
        })

    games.sort(key=lambda x: (-(x["replied_ts"] or 0), -(x["contacted_ts"] or 0), -x["ccu"]))

    dm_history = []
    for did, guniv, acct, kind, var, ts in dm_rows:
        g = db.get_game_cache(guniv) or meta_map.get(guniv) or {}
        l_name = (leads_map.get(guniv) or ("",))[0]
        v_idx = (var or 0) % len(scripts.OPENER_NAMES)
        dm_history.append({
            "id": did,
            "uid": guniv,
            "game": g.get("name") or l_name or f"Universe {guniv}",
            "account": acct or "main",
            "kind": kind or "opener",
            "variant": var or 0,
            "script_name": scripts.OPENER_NAMES[v_idx] if kind == "opener" else "Follow-up",
            "ts": ts or 0,
        })

    deals = []
    for did, gname, amt, cut, dl_uid, dl_uname, note, ts in db.DB.execute(
        "SELECT id, game, amount, my_cut, user_id, user_name, note, ts FROM deals ORDER BY ts DESC"
    ).fetchall():
        matched = (dl_uid == target_uid)
        if not matched and not dl_uid and dl_uname:
            low = str(dl_uname).strip().lower()
            matched = low in (u["username"].lower(), (u.get("display_name") or "").lower(), (u.get("scout_name") or "").lower())
        if matched:
            deals.append({
                "id": did,
                "game": gname,
                "amount": float(amt or 0),
                "my_cut": float(cut or 0),
                "note": note or "",
                "ts": ts or 0,
            })

    filters = _kv_json(f"myfilters:{target_uid}", [])
    pviews = _kv_json(f"views:{target_uid}", {})
    skips = _kv_json(f"skips:{target_uid}", [])
    skipped = []
    for sid in (skips if isinstance(skips, list) else [])[::-1][:200]:
        g = db.get_game_cache(sid) or meta_map.get(sid) or {}
        skipped.append({"uid": sid, "name": g.get("name") or (leads_map.get(sid) or ("",))[0] or f"Universe {sid}",
                        "ccu": g.get("playing") or 0})

    return {
        "user": u,
        "discord": discord_link,
        "ai_taste": ai_taste,
        "dm_script": dm_script,
        "filters": filters if isinstance(filters, list) else [],
        "personal_views": pviews if isinstance(pviews, dict) else {},
        "skips": skipped,
        "skips_total": len(skips) if isinstance(skips, list) else 0,
        "games": games,
        "dm_logs": dm_history,
        "deals": deals,
        "activity": _with_game_names(clicks.recent(target_uid), meta_map, leads_map),
    }


def _with_game_names(events: list, meta_map: dict, leads_map: dict) -> list:
    names: dict = {}
    for e in events:
        gid = e.get("uid")
        if gid:
            if gid not in names:
                g = db.get_game_cache(gid) or meta_map.get(gid) or {}
                names[gid] = g.get("name") or (leads_map.get(gid) or ("",))[0] or ""
            e["game"] = names[gid]
    return events


async def api_track(request: web.Request) -> web.Response:
    """Clicks, right-clicks, copies and page views from the page, batched (see clicks.py)."""
    uid = _user_id(request)
    try:
        body = await request.json(content_type=None)
    except Exception:
        body = None
    events = (body or {}).get("events") if isinstance(body, dict) else None
    if uid and isinstance(events, list) and events:
        try:
            await _in_thread(clicks.record, int(uid), events)
        except Exception as e:
            print("track: not saved:", e)
    return web.Response(status=204, headers={"Cache-Control": "no-store"})


async def api_admin_dashboard(request: web.Request) -> web.Response:
    def build():
        d = _build_admin_dashboard()
        try:
            plans = billing.plans_for(d["users"])
            names = {l["code"]: l["name"] for l in studio_links.list_links()}
            member_of = studio_links.members_map()
            for u in d["users"]:
                u["plan"] = plans.get(int(u["id"]))
                u["studio"] = names.get(member_of.get(int(u["id"])))
        except Exception as e:
            print("admin dashboard: plans not added:", e)
        return d
    return _no_store(await _in_thread(build))


async def api_admin_user_detail(request: web.Request) -> web.Response:
    try:
        uid = int(request.query.get("id") or 0)
    except ValueError:
        uid = 0
    if not uid:
        return _no_store({"error": "Missing user id"}, 400)
    detail = await _in_thread(_build_admin_user_detail, uid)
    if not detail:
        return _no_store({"error": "User not found"}, 404)
    return _no_store(detail)



# ---------------- Plans (PayPal), studio invite links, free plans ----------------
def _base_url(request: web.Request) -> str:
    proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() or request.scheme
    host = request.headers.get("X-Forwarded-Host", "").split(",")[0].strip() or request.host
    return f"{proto}://{host}"


async def _pipeline_full(request: web.Request, uid: int | None) -> web.Response | None:
    """Scout plan: at most SCOUT_PIPELINE_MAX active games. Opening a new one past that is refused."""
    user = request.get("user") or {}
    if not uid or not user or user.get("role") == "admin":
        return None
    p = await _in_thread(billing.plan_of, user)
    if p.get("plan") != "scout":
        return None
    me = int(user["id"])
    row = db.DB.execute("SELECT contacted_by FROM outreach WHERE universe_id=?", (int(uid),)).fetchone()
    if row and row[0] == me:
        return None
    if await _in_thread(billing.pipeline_active, me) < billing.SCOUT_PIPELINE_MAX:
        return None
    return _no_store({"error": f"The Scout plan holds {billing.SCOUT_PIPELINE_MAX} active games. Close a few, "
                               "or move up to Elite for no limit.", "need_plan": "elite", "plan": p}, 402)


async def api_billing(request: web.Request) -> web.Response:
    user = request["user"]
    return _no_store({**billing.public_plans(), "me": await _in_thread(billing.auto_trial, user),
                      "pipeline": await _in_thread(billing.pipeline_active, int(user["id"]))})


async def api_billing_checkout(request: web.Request) -> web.Response:
    try:
        plan = str((await request.json()).get("plan") or "")
    except Exception:
        plan = ""
    if plan not in billing.PLANS or billing.PLANS[plan].get("hidden"):
        return _no_store({"error": "Pick a plan."}, 400)
    if not billing._paypal_creds():
        return _no_store({"error": "Payments aren't set up yet. Ask an admin."}, 503)
    try:
        url = await _in_thread(billing.paypal_checkout, request["user"], plan, _base_url(request))
    except Exception as e:
        print("paypal checkout failed:", e)
        return _no_store({"error": f"PayPal didn't start the checkout ({e}). Try again in a minute."}, 502)
    return _no_store({"url": url})


async def api_billing_paypal_return(request: web.Request) -> web.Response:
    sid = request.query.get("subscription_id", "")
    try:
        if not sid:
            raise ValueError("PayPal didn't send the subscription back.")
        await _in_thread(billing.paypal_return, request["user"], sid)
        to = "/?paid=1#plans"
    except Exception as e:
        print("paypal return failed:", e)
        to = "/?pay_error=" + quote(str(e)[:160]) + "#plans"
    raise web.HTTPFound(to)


async def api_billing_trial(request: web.Request) -> web.Response:
    user = request["user"]
    try:
        await _in_thread(billing.claim_trial, int(user["id"]))
    except ValueError as e:
        return _no_store({"error": str(e)}, 400)
    return _no_store({"ok": True, "me": await _in_thread(billing.plan_of, user)})


async def api_billing_cancel(request: web.Request) -> web.Response:
    user = request["user"]
    try:
        await _in_thread(billing.cancel, int(user["id"]))
    except ValueError as e:
        return _no_store({"error": str(e)}, 400)
    except Exception as e:
        print("billing cancel failed:", e)
        return _no_store({"error": f"PayPal didn't confirm the cancel ({e}). Try again."}, 502)
    return _no_store({"ok": True, "me": await _in_thread(billing.plan_of, user)})


async def api_admin_plan(request: web.Request) -> web.Response:
    """Admin: give someone a free plan for N days, or take a given plan away (plan "" / days 0)."""
    try:
        b = await request.json()
        uid = int(b["id"])
        plan = str(b.get("plan") or "") or None
        days = int(b.get("days") or 0)
    except (KeyError, TypeError, ValueError):
        return _no_store({"error": "Invalid request"}, 400)
    if await _in_thread(billing.has_live_sub, uid):
        return _no_store({"error": "This person pays through PayPal right now. Their paid plan stays until "
                                   "they cancel it, so a free plan can't replace it."}, 400)
    try:
        await _in_thread(billing.set_manual, uid, plan, days)
    except ValueError as e:
        return _no_store({"error": str(e)}, 400)
    return _no_store({"ok": True})


async def api_public_studio(request: web.Request) -> web.Response:
    l = await _in_thread(studio_links.active, request.query.get("code", ""))
    if not l:
        return _no_store({"error": "That studio link isn't valid."}, 404)
    plan = billing.PLANS.get(l.get("plan") or "")
    return _no_store({"name": l["name"], "plan": plan["name"] if plan else None, "plan_days": l.get("plan_days", 0)})


def _build_studio_stats(base: str) -> dict:
    dash = _build_admin_dashboard()
    by_id = {int(u["id"]): u for u in dash["users"]}
    plans = billing.plans_for(dash["users"])
    members_of = studio_links.members_map()
    now = time.time()
    keys = ("id", "username", "display_name", "contacted_count", "replied_count", "talking_count", "dms_total",
            "last_active_ts", "created_ts", "disabled")
    out = []
    for l in studio_links.list_links():
        mem = [by_id[uid] for uid, c in members_of.items() if c == l["code"] and uid in by_id]
        paying = [plans[int(u["id"])] for u in mem if plans[int(u["id"])].get("source") in ("paypal", "stripe")]
        log = sorted(l.get("log", []), key=lambda e: -e["ts"])
        out.append({**l, "log": log, "url": f"{base}/register?studio={l['code']}", "stats": {
            "members": len(mem),
            "active_7d": sum(1 for u in mem if (u.get("last_active_ts") or 0) > now - 7 * 86400),
            "contacted": sum(u.get("contacted_count") or 0 for u in mem),
            "replied": sum(u.get("replied_count") or 0 for u in mem),
            "dms": sum(u.get("dms_total") or 0 for u in mem),
            "logged": len(log),                                   # deals the admin logged for this studio
            "volume": round(sum(e["amount"] for e in log), 2),
            "your_cut": round(sum(e["cut"] for e in log), 2),
            "paying": len(paying),
            "plan_revenue": sum(billing.PLANS[p["plan"]]["price"] for p in paying),
        }, "members": sorted(({**{k: u.get(k) for k in keys}, "plan": plans[int(u["id"])]} for u in mem),
                             key=lambda m: (-(m["contacted_count"] or 0), m["id"]))})
    return {"studios": out, "users": [{"id": u["id"], "username": u["username"]} for u in dash["users"]],
            "member_of": {str(k): v for k, v in members_of.items()}}


async def api_admin_studios(request: web.Request) -> web.Response:
    if request.method == "POST":
        try:
            b = await request.json()
            act = str(b.get("action") or "")
            if act == "create":
                await _in_thread(studio_links.create, b.get("name"), b.get("pct"), b.get("plan"), b.get("plan_days"))
            elif act == "update":
                fields = {k: b[k] for k in ("name", "pct", "plan", "plan_days", "active") if k in b}
                await _in_thread(studio_links.update, str(b.get("code") or ""), **fields)
            elif act == "delete":
                await _in_thread(studio_links.delete, str(b.get("code") or ""))
            elif act == "log":
                await _in_thread(studio_links.log_commission, str(b.get("code") or ""), b.get("amount"), str(b.get("note") or ""))
            elif act == "unlog":
                await _in_thread(studio_links.delete_log, str(b.get("code") or ""), int(b["id"]))
            elif act == "assign":
                await _in_thread(studio_links.assign, int(b["id"]), str(b.get("code") or "") or None)
            else:
                return _no_store({"error": "Unknown action"}, 400)
        except (KeyError, TypeError, ValueError) as e:
            return _no_store({"error": str(e) or "Invalid request"}, 400)
    return _no_store(await _in_thread(_build_studio_stats, _base_url(request)))


def create_app() -> web.Application:
    import shared
    shared.install()   # track changes to the team's shared tables (no-op without Turso)
    app = web.Application(middlewares=[_compress, _auth_middleware, _shared_reads], client_max_size=60 * 1024 * 1024)
    import discord_http
    app.router.add_post("/api/discord/interactions", discord_http.handle_interactions)
    app.router.add_get("/api/cron/scan", discord_http.handle_cron_scan)
    app.router.add_get("/login", handle_login)
    app.router.add_get("/home", handle_home)
    app.router.add_get("/privacy", handle_legal)
    app.router.add_get("/terms", handle_legal)
    app.router.add_get("/tos", handle_legal)
    app.router.add_get("/robots.txt", handle_robots)
    app.router.add_get("/google31d2af2799123e5f.html", handle_google_verify)
    app.router.add_get("/register", handle_login)
    app.router.add_get("/signup", handle_login)
    app.router.add_get("/api/auth/me", api_auth_me)
    app.router.add_post("/api/auth/view", api_auth_view)
    app.router.add_post("/api/auth/tos", api_auth_tos)
    app.router.add_post("/api/auth/register", api_auth_register)
    app.router.add_post("/api/auth/login", api_auth_login)
    app.router.add_post("/api/auth/logout", api_auth_logout)
    app.router.add_get("/api/auth/ai_taste", api_auth_ai_taste)
    app.router.add_post("/api/auth/ai_taste", api_auth_ai_taste)
    app.router.add_get("/api/auth/dm_script", api_auth_dm_script)
    app.router.add_post("/api/auth/dm_script", api_auth_dm_script)
    app.router.add_get("/api/auth/discord", api_auth_discord)
    app.router.add_post("/api/auth/discord", api_auth_discord)
    app.router.add_get("/api/auth/profile", api_auth_profile)
    app.router.add_post("/api/auth/profile", api_auth_profile)
    app.router.add_get("/api/admin/invite", api_admin_invite)
    app.router.add_post("/api/admin/invite", api_admin_invite)
    app.router.add_get("/api/admin/users", api_admin_users)
    app.router.add_post("/api/admin/users", api_admin_users)
    app.router.add_get("/api/admin/dashboard", api_admin_dashboard)
    app.router.add_get("/api/admin/user_detail", api_admin_user_detail)
    app.router.add_post("/api/track", api_track)
    app.router.add_get("/api/billing", api_billing)
    app.router.add_post("/api/billing/checkout", api_billing_checkout)
    app.router.add_get("/api/billing/paypal/return", api_billing_paypal_return)
    app.router.add_post("/api/billing/cancel", api_billing_cancel)
    app.router.add_post("/api/billing/trial", api_billing_trial)
    app.router.add_post("/api/admin/plan", api_admin_plan)
    app.router.add_get("/api/admin/studios", api_admin_studios)
    app.router.add_post("/api/admin/studios", api_admin_studios)
    app.router.add_get("/api/public/studio", api_public_studio)
    app.router.add_get("/analytics", handle_analytics_page)
    app.router.add_get("/api/analytics", api_analytics)
    app.router.add_get("/api/analytics/pack", api_analytics_pack)
    app.router.add_post("/api/analytics/pack", api_analytics_pack)
    app.router.add_post("/api/analytics/upload", api_analytics_upload)
    app.router.add_get("/api/analytics/file/{fid}", api_analytics_file)
    app.router.add_post("/api/desk/pics", api_desk_pics)
    app.router.add_get("/api/dmbot", api_dmbot)
    app.router.add_post("/api/dmbot", api_dmbot_generate)
    app.router.add_get("/api/last_viewed", api_last_viewed)
    app.router.add_post("/api/last_viewed", api_last_viewed)
    app.router.add_get("/api/n8n/alerts", api_n8n_alerts)
    app.router.add_get("/api/n8n/brief", api_n8n_brief)
    app.router.add_post("/api/n8n/ask", api_n8n_ask)
    app.router.add_post("/api/whatsapp/send", api_whatsapp_send)
    app.router.add_post("/api/discord/send", api_discord_send)
    app.router.add_get("/api/discord/poll", api_discord_poll)
    app.router.add_post("/api/discord/poll", api_discord_poll)
    app.router.add_get("/desk", handle_desk)
    app.router.add_get("/api/desk", api_desk)
    app.router.add_get("/api/icons", api_icons)
    app.router.add_get("/api/my_filters", api_my_filters)
    app.router.add_post("/api/my_filters", api_my_filters)
    app.router.add_get("/api/public/showcase", api_public_showcase)
    app.router.add_get("/api/picks", api_picks)
    app.router.add_get("/api/picks/next", api_picks_next)
    app.router.add_get("/api/reasons", api_reasons)
    app.router.add_get("/api/claude", api_claude_picks)
    app.router.add_post("/api/picks/label", api_picks_label)
    app.router.add_post("/api/picks/train", api_picks_train)
    app.router.add_post("/api/picks/xgb", api_picks_xgb)
    app.router.add_get("/api/views", api_views)
    app.router.add_get("/api/watch", api_watch)
    app.router.add_get("/api/game", api_game)
    app.router.add_get("/api/search", api_search)
    app.router.add_post("/api/watch", api_watch)
    app.router.add_post("/api/views", api_views)
    app.router.add_post("/api/desk", api_desk_action)
    app.router.add_get("/", handle_app)
    app.router.add_get("/sw.js", handle_sw)
    app.router.add_get("/classic", handle_index)
    app.router.add_get("/api/settings", api_get_settings)
    app.router.add_post("/api/settings", api_save_settings)
    app.router.add_get("/api/status", api_status)
    app.router.add_get("/api/games", api_games)
    app.router.add_get("/api/analyze", api_deep_analyze)
    app.router.add_post("/api/scout", api_scout_url)
    app.router.add_post("/api/scan", api_scan)
    app.router.add_get("/api/scan/progress", api_scan_progress)
    app.router.add_get("/api/scan/deep", api_scan_deep)
    app.router.add_post("/api/admin/deep_scan", api_admin_deep_scan)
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


async def _auto_scan_loop():
    await asyncio.sleep(60)
    while True:
        try:
            now = int(time.time())
            import scan_share
            won = await asyncio.to_thread(scan_share.claim_scan, AUTO_SCAN_INTERVAL_S - 10)
            due = won if won is not None else (now - _last_scan_ts()) >= AUTO_SCAN_INTERVAL_S
            if not state["scanning"] and due:
                await run_scan(limit=8, only_new=False, fresh=True)
                db.set_setting("last_auto_scan_ts", str(int(time.time())))
                bust_read_cache()
                import shared
                if shared.enabled():
                    await asyncio.to_thread(shared.flush)
        except Exception as e:
            print("auto scan loop error:", e)
        await asyncio.sleep(AUTO_SCAN_INTERVAL_S)


async def start_server(port: int | None = None):
    p = port or config.WEB_PORT
    app = create_app()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    started_any = False
    # Try binding to both target port and alternate port so user can access either http://localhost:8080 or http://localhost:8081
    for port_to_try in (p, p + 1):
        try:
            # "0.0.0.0" is IPv4-only: on Windows the browser tries localhost over IPv6 first and
            # stalls ~200ms per request. None = listen on every interface, IPv4 and IPv6.
            host = None if config.WEB_HOST in ("0.0.0.0", "", "::") else config.WEB_HOST
            # backlog: room for a few hundred browsers connecting in the same instant (default 128 made
            # the overflow wait 3-15s for Windows to retry the connection)
            site = web.TCPSite(runner, host, port_to_try, backlog=1024)
            await site.start()
            print(f"🚀 Dashy Web Dashboard running at http://localhost:{port_to_try}")
            started_any = True
        except OSError:
            pass
    if started_any:
        picker.ensure_trained()
        asyncio.create_task(sniper.pool(rbx))
        asyncio.create_task(_auto_scan_loop())
        asyncio.create_task(pipeline.prefetch_loop())
        asyncio.create_task(watch.loop(rbx))
        asyncio.create_task(_pull_marks_loop())
        import cloud_base
        asyncio.create_task(cloud_base.push_loop())   # keeps the site's copy of scout.db (in Turso) fresh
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

