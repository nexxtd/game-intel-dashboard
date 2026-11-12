import os
import sys
import json
import asyncio
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

# Add root directory to sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import db
import config
import sniper
import engine
import scripts
import ai
from roblox_api import Roblox

rbx = Roblox()

def run_async(coro):
    """Run an async coroutine synchronously in serverless handler."""
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    if loop.is_running():
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as pool:
            return pool.submit(asyncio.run, coro).result()
    return loop.run_until_complete(coro)


class handler(BaseHTTPRequestHandler):
    def _send_json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_str, status=200):
        body = html_str.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        # 1. Root / UI Dashboard
        if path in ("", "/", "/index.html"):
            tmpl_path = os.path.join(BASE_DIR, "templates", "index.html")
            if os.path.exists(tmpl_path):
                with open(tmpl_path, "r", encoding="utf-8") as f:
                    content = f.read()
                return self._send_html(content)
            return self._send_html("<h1>Game Intel Dashboard</h1>", 200)

        # 2. Status API
        if path == "/api/status":
            n_deals, total_deals, total_cuts = db.deal_totals()
            lead_rows = db.leads()
            state = {
                "last_scan": engine.state.get("last_scan", 0),
                "scanning": engine.state.get("scanning", False),
                "last_found": engine.state.get("last_found", []),
                "last_added": engine.state.get("last_added", 0),
                "last_scan_msg": engine.state.get("last_scan_msg", "Active"),
                "pool_size": engine.state.get("pool_size", len(db.load_games_cache(min_ccu=config.MIN_CCU, min_visits=config.MIN_VISITS))),
                "error": "",
                "games_analyzed": engine.state.get("games_analyzed", 0),
            }
            stats = {
                "state": state,
                "deals": {"count": n_deals, "total": total_deals, "commissions": total_cuts},
                "training": db.feedback_stats(),
                "lead_counts": {"new": len(lead_rows)},
                "total_leads": len(lead_rows),
                "views": {v: sniper.VIEWS[v][0] for v in sniper.VIEWS},
                "alert_views": db.get_alert_views(),
                "running": True,
                "ai_enabled": ai.enabled(),
                "target_criteria": {
                    "min_ccu": config.MIN_CCU,
                    "min_visits": config.MIN_VISITS,
                    "max_visits": config.MAX_VISITS,
                    "min_hr_d1": config.MIN_HR_D1,
                    "min_hr_arpdau": config.MIN_HR_ARPDAU,
                }
            }
            return self._send_json(stats)

        # 3. Leads API
        if path == "/api/leads":
            st = query.get("status", ["active"])[0]
            rows = db.leads(st)
            out = []
            for u, n, sc, s in rows:
                out.append({
                    "uid": u,
                    "name": n,
                    "score": sc,
                    "status": s,
                    "game_url": f"https://www.roblox.com/games/{u}",
                    "dm": scripts.opener("[User]", n),
                })
            return self._send_json({"leads": out, "filter": st, "total": len(out)})

        # 4. Games API
        if path == "/api/games":
            view = query.get("view", ["rare"])[0]
            page = int(query.get("page", ["1"])[0])
            page_size = int(query.get("page_size", ["12"])[0])

            persisted = db.load_games_cache(min_ccu=config.MIN_CCU, min_visits=config.MIN_VISITS, limit=3000)
            clean_persisted = [g for g in persisted if not sniper.blocked(g)]
            games = clean_persisted if clean_persisted else run_async(sniper.pool(rbx, max_age=300))

            applied = sniper.apply(view if view in sniper.VIEWS else "rare", games)
            total = len(applied)
            total_pages = max(1, (total + page_size - 1) // page_size)
            page = min(max(1, page), total_pages)
            start_idx = (page - 1) * page_size
            page_slice = applied[start_idx:start_idx + page_size]

            out = []
            for g, eff, gr in page_slice:
                out.append({
                    "id": g["id"],
                    "name": g.get("name"),
                    "ccu": g.get("playing", 0),
                    "visits": g.get("visits", 0),
                    "created": g.get("created"),
                    "age_days": sniper.age_days(g),
                    "eff": round(eff, 2),
                    "efficiency": round(eff, 2),
                    "growth": round(gr, 3),
                    "game_url": f"https://www.roblox.com/games/{g['id']}",
                    "creator": g.get("creator"),
                    "score": max(50, min(95, int(50 + eff * 5))),
                })

            return self._send_json({
                "games": out,
                "total": len(out),
                "total_qualifying": total,
                "page": page,
                "total_pages": total_pages,
                "view": view,
            })

        # 5. Deals API
        if path == "/api/deals":
            n, total_deals, total_cuts = db.deal_totals()
            rows = db.recent_deals(50)
            deals = [
                {"id": d, "game": g, "amount": a, "my_cut": c, "user": u, "ts": ts}
                for d, g, a, c, u, ts in rows
            ]
            return self._send_json({
                "count": n,
                "total": total_deals,
                "commissions": total_cuts,
                "deals": deals,
            })

        # 6. Training feedback API
        if path == "/api/training":
            stats = db.feedback_stats()
            recent = db.recent_feedback(50)
            items = [
                {"name": r[0], "verdict": r[1], "reason": r[2], "ccu": r[3], "visits": r[4], "ts": r[5], "id": r[6], "uid": r[7]}
                for r in recent
            ]
            return self._send_json({"stats": stats, "items": items})

        # 7. Alerts API
        if path == "/api/alerts":
            return self._send_json({
                "views": list(sniper.VIEWS.keys()),
                "enabled": db.get_alert_views(),
                "discord_tag_user": db.get_setting("discord_tag_user", config.DISCORD_TAG_USER),
            })

        # Default 404
        self._send_json({"error": "Not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        content_length = int(self.headers.get("Content-Length", 0))
        body_bytes = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        except Exception:
            body = {}

        # 1. Scan API
        if path == "/api/scan":
            found = run_async(engine.run_scan(limit=8, only_new=False))
            added = engine.state.get("last_added", 0)
            total_leads = len(db.leads())
            msg = (
                f"Scan complete: {added} new games added to pipeline ({total_leads} total in pipeline)!"
                if added > 0
                else f"Scan complete: 0 new games added (all matching games already in pipeline, {total_leads} total)."
            )
            return self._send_json({
                "status": "completed",
                "added": added,
                "total_leads": total_leads,
                "found_count": len(found),
                "message": msg
            })

        # 2. Leads Delete
        if path == "/api/leads/delete":
            uid = int(body.get("uid", 0))
            if uid:
                db.delete_lead(uid)
            return self._send_json({"ok": True, "uid": uid, "total": len(db.leads())})

        # 3. Deals Add
        if path == "/api/deals/add":
            game = str(body.get("game", "")).strip()
            amount = float(body.get("amount", 0.0))
            my_cut = float(body.get("my_cut", 0.0))
            note = str(body.get("note", ""))
            user = str(body.get("user", "Scout"))
            if not game or amount <= 0:
                return self._send_json({"error": "Game name and amount required"}, 400)
            did = db.add_deal(game, amount, my_cut, user, note)
            return self._send_json({"ok": True, "id": did, "message": f"Deal logged for {game}!"})

        # 4. Chat Reply / Deal Closer AI
        if path == "/api/chat/reply":
            msg = body.get("message", "")
            if not msg:
                return self._send_json({"error": "Message required"}, 400)
            res = run_async(ai.closer_reply(
                developer_message=msg,
                game_name=body.get("game_name", ""),
                deal_stage=body.get("deal_stage", "inquiry"),
                conversation_history=body.get("history")
            ))
            return self._send_json(res)

        # 5. Find Discord
        if path == "/api/find_discord":
            uid = int(body.get("uid", 0))
            if not uid:
                return self._send_json({"error": "universe_id required"}, 400)
            games = run_async(rbx.games([uid]))
            game = games[0] if games else {"id": uid}
            contacts = run_async(rbx.find_contacts(game))
            return self._send_json({"uid": uid, "contacts": contacts})

        # 6. Refresh Learning
        if path == "/api/refresh_learning":
            parsed = urlparse(self.path)
            q = parse_qs(parsed.query)
            view = q.get("view", ["rare"])[0]
            purged_db = db.purge_bad_games()
            purged_mem = sniper.purge_bad_from_cache()
            fresh_games = run_async(sniper.refresh_pool(rbx, force=True))
            all_qualifying = sniper.apply(view if view in sniper.VIEWS else "rare", fresh_games)
            out = all_qualifying[:24]
            return self._send_json({
                "ok": True,
                "message": f"AI Learning applied! Removed {purged_db + purged_mem} bad games.",
                "purged_count": purged_db + purged_mem,
                "pool_size": len(fresh_games),
                "games": [{
                    "id": g["id"], "name": g.get("name"), "ccu": g.get("playing", 0),
                    "visits": g.get("visits", 0), "created": g.get("created"),
                    "age_days": sniper.age_days(g), "eff": round(eff, 2), "efficiency": round(eff, 2), "growth": round(gr, 3),
                    "game_url": f"https://www.roblox.com/games/{g['id']}", "creator": g.get("creator"),
                    "score": max(50, min(95, int(50 + eff * 5)))
                } for g, eff, gr in out],
                "total": len(out),
                "total_qualifying": len(all_qualifying),
                "page": 1,
                "total_pages": max(1, (len(all_qualifying) + 23) // 24),
                "view": view,
                "stats": db.feedback_stats(),
                "learned_positive_keywords": db.learned_positive_keywords()[:20],
            })

        # 7. Teach AI
        if path == "/api/teach":
            uid = int(body.get("uid", 0))
            name = str(body.get("name", ""))
            verdict = str(body.get("verdict", "good"))
            reason = str(body.get("reason", ""))
            ccu = int(body.get("ccu", 0))
            visits = int(body.get("visits", 0))
            db.add_feedback(uid, name, verdict, reason, ccu, visits)
            db.set_status(uid, "bad" if verdict == "bad" else "contacted", f"AI Trained: {verdict.upper()} ({reason})")
            if verdict == "bad":
                db.delete_lead(uid)
                sniper.purge_bad_from_cache()
            return self._send_json({"ok": True, "verdict": verdict, "stats": db.feedback_stats()})

        # 8. Training Delete
        if path == "/api/training/delete":
            fid = int(body.get("id", 0))
            db.delete_feedback(fid)
            return self._send_json({"ok": True, "stats": db.feedback_stats()})

        # Default 404
        self._send_json({"error": "Not found"}, 404)

