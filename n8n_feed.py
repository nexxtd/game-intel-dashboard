"""Ready-to-send messages for n8n (WhatsApp alerts). Read-only on Roblox's public API, notify-only:
nothing here sends DMs, logs into Roblox or touches the RoScouts dashboard.

GET /api/n8n/alerts   breakouts not sent yet: games on the watchlist that are taking off right now.
                      Checks live player counts itself, so it works even when the PC is off.
GET /api/n8n/brief    morning brief: DMs left, follow-ups due, best games with a contact found.

Both need the header X-N8N-Key (or ?key=) equal to the N8N_KEY setting, and answer
{"count": n, "text": "<WhatsApp message, empty when there is nothing to send>"}.
"""
import asyncio
import json
import time

import cloud_db
import config
import db
import pipeline

DB = db.DB
RESEND_AFTER_S = 7 * 86400
MAX_ITEMS = 5
LIVE_BUDGET_S = 25


# ---------------- which games were already sent (shared by every copy of the site) ----------------
def _sent_recently() -> set[int]:
    since = int(time.time()) - RESEND_AFTER_S
    t = cloud_db.connect()
    if t:
        t.execute("CREATE TABLE IF NOT EXISTS n8n_sent(universe_id INTEGER PRIMARY KEY, ts INTEGER NOT NULL)")
        return {r[0] for r in t.execute("SELECT universe_id FROM n8n_sent WHERE ts >= ?", (since,)).fetchall()}
    raw = db.get_setting("n8n_sent") or "{}"
    return {int(k) for k, ts in json.loads(raw).items() if ts >= since}


def _mark_sent(uids: list[int]) -> None:
    if not uids:
        return
    now = int(time.time())
    t = cloud_db.connect()
    if t:
        t._run([cloud_db.stmt("INSERT INTO n8n_sent(universe_id, ts) VALUES(?, ?) "
                              "ON CONFLICT(universe_id) DO UPDATE SET ts = excluded.ts", (u, now)) for u in uids])
        return
    data = {int(k): v for k, v in json.loads(db.get_setting("n8n_sent") or "{}").items() if v >= now - RESEND_AFTER_S}
    data.update({u: now for u in uids})
    db.set_setting("n8n_sent", json.dumps(data))


def _get_state(key: str, default=0):
    t = cloud_db.connect()
    try:
        if t:
            t.execute("CREATE TABLE IF NOT EXISTS n8n_state(key TEXT PRIMARY KEY, value TEXT)")
            row = t.execute("SELECT value FROM n8n_state WHERE key = ?", (key,)).fetchone()
            return json.loads(row[0]) if row else default
        raw = db.get_setting(f"n8n_state:{key}")
        return json.loads(raw) if raw else default
    except Exception:
        return default


def _set_state(key: str, value) -> None:
    t = cloud_db.connect()
    try:
        if t:
            t.execute("INSERT INTO n8n_state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                      (key, json.dumps(value)))
        else:
            db.set_setting(f"n8n_state:{key}", json.dumps(value))
    except Exception as e:
        print("n8n state save failed:", e)


def _score(g: dict) -> int:
    try:
        import picker
        picker.ensure_trained()
        return int(picker.score(g)["ai_score"])
    except Exception:
        return 0


def _url(place, uid) -> str:
    return f"https://www.roblox.com/games/{place}" if place else f"https://www.roblox.com/games?universeId={uid}"


# ---------------- breakout alerts ----------------
async def alerts(rbx, mark: bool = True) -> dict:
    """mark=False: preview without remembering the games as sent."""
    import watch
    now = int(time.time())
    skip = _sent_recently()
    found: dict[int, dict] = {}

    # 1. Breakouts the PC's watcher recorded in the last 3 hours
    for uid, name, creator, place, why, ccu in DB.execute(
            "SELECT universe_id, name, creator, place_id, breakout_reason, last_ccu FROM watchlist "
            "WHERE status = 'breakout' AND breakout_ts >= ?", (now - 3 * 3600,)).fetchall():
        if uid not in skip:
            found[uid] = {"id": uid, "name": name, "creator": creator, "ccu": ccu or 0, "why": why, "url": _url(place, uid)}

    # 2. Live check of every game still being watched (this is what works with the PC off)
    cur = DB.execute("SELECT * FROM watchlist WHERE status = 'watching'")
    cols = [c[0] for c in cur.description]
    rows = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    ids = sorted(u for u in rows if u not in skip and u not in found)
    # Roblox can make us wait (rate limit). We always wait it out, but a server request has a time limit, so
    # when time runs out we remember where we stopped and the next run (a few minutes later) continues there.
    start = _get_state("cursor", 0)
    ids = [u for u in ids if u > start] + [u for u in ids if u <= start]
    deadline = time.monotonic() + LIVE_BUDGET_S
    done_upto = None
    for i in range(0, len(ids), 100):
        left = deadline - time.monotonic()
        if left <= 1:
            break
        try:
            fresh = await asyncio.wait_for(rbx.games(ids[i:i + 100]), timeout=left)
        except Exception as e:
            print("n8n alerts: paused for Roblox's rate limit, will continue next run:", type(e).__name__, e)
            break
        done_upto = ids[min(i + 100, len(ids)) - 1]
        for g in fresh:
            row = rows.get(g.get("id"))
            if not row:
                continue
            ccu = g.get("playing") or 0
            gr = watch._growth_24h(row["universe_id"], ccu)
            hours = None
            if not gr and row.get("last_ccu") and now - (row.get("last_ts") or now) >= 6 * 3600:
                gr = (ccu - row["last_ccu"]) / row["last_ccu"]   # no recent history here: compare with the last check
                hours = round((now - row["last_ts"]) / 3600)
            why = watch._breakout(row, g, gr, _score(g))
            if why and hours:
                why = why.replace("in 24h", f"in {hours}h")
            if why:
                found[row["universe_id"]] = {"id": row["universe_id"], "name": g.get("name") or row["name"],
                                             "creator": row.get("creator"), "ccu": ccu, "why": why,
                                             "url": _url(g.get("rootPlaceId") or row.get("place_id"), row["universe_id"])}

    if mark:
        # Finished the whole list: start from the top next time. Stopped early: continue after the last checked game.
        if not ids or done_upto == ids[-1]:
            _set_state("cursor", 0)
        elif done_upto is not None:
            _set_state("cursor", done_upto)
    items = sorted(found.values(), key=lambda x: -(x["ccu"] or 0))[:MAX_ITEMS]
    if mark:
        _mark_sent([x["id"] for x in items])
    if not items:
        return {"count": 0, "text": "", "items": []}
    lines = [f"📈 *Dashy: {len(items)} breakout{'s' if len(items) > 1 else ''}*", ""]
    for x in items:
        lines += [f"*{x['name']}* ({x['ccu']:,} CCU){' by ' + x['creator'] if x.get('creator') else ''}",
                  x["why"], x["url"], ""]
    lines.append("Be first to the owner. It's in your outreach queue.")
    return {"count": len(items), "text": "\n".join(lines).strip(), "items": items}


# ---------------- morning brief ----------------
def find_user(username: str | None) -> dict | None:
    if not username:
        return None
    try:
        import auth
        name = username.strip().lower()
        return next((u for u in auth.list_users() if u["username"].lower() == name and not u.get("disabled")), None)
    except Exception:
        return None


def brief() -> dict:
    me, _ = pipeline._me()
    b = pipeline.board(queue_size=10_000, user_id=me)
    pac = b["pacing"]["main"]
    left = max(0, pac["cap"] - pac["used"])
    ready = [q for q in b["queue"] if (q["outreach"].get("intel") or {}).get("has_contact")][:MAX_ITEMS]
    now = int(time.time())
    found = {r[0] for r in DB.execute("SELECT universe_id FROM watchlist WHERE breakout_ts >= ?", (now - 86400,))}
    try:   # plus the ones the n8n alerts found while the PC's watcher was off
        t = cloud_db.connect()
        if t:
            found |= {r[0] for r in t.execute("SELECT universe_id FROM n8n_sent WHERE ts >= ?", (now - 86400,)).fetchall()}
    except Exception:
        pass
    breakouts = len(found)
    st = b["stats"]
    lines = ["☀️ *Dashy morning brief*", "",
             f"DMs left today: {left} of {pac['cap']}",
             f"Follow-ups due: {len(b['followups'])}",
             f"In conversation: {len(b['talking'])}",
             f"Breakouts in 24h: {breakouts}",
             f"Queue: {b['queue_total']} games, {b['ready_total']} with a contact found"]
    if b["followups"]:
        lines += ["", "*Send these follow-ups first:*"]
        lines += [f"• {f['name']} ({f.get('days_since') or '?'} days)" for f in b["followups"][:MAX_ITEMS]]
    if ready:
        lines += ["", "*Best games with a contact found:*"]
        for n, q in enumerate(ready, 1):
            lines += [f"{n}. {q['name']}: {q.get('ccu') or 0:,} CCU, score {q.get('ai_score') or '?'}", f"   {q['url']}"]
    if st.get("contacted"):
        lines += ["", f"Reply rate so far: {(st.get('rate') or 0):.1%} ({st['replied']} of {st['contacted']})"]
    return {"count": 1, "text": "\n".join(lines)}
