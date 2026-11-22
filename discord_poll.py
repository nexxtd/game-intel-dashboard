"""Discord answers from Vercel, no always-on bot needed.

Vercel can't keep Discord's live connection open, so instead a pinger (Vercel Cron, or any free cron service)
calls /api/discord/poll every minute. Each call reads new messages with the bot's REST API (same DISCORD_TOKEN
the site already uses for DMs) and answers them with the same AI scout as WhatsApp (wa_scout.ask).

Answers: every message in #ask-the-bot (each question gets its own thread, follow-ups inside the thread are
answered too) and DMs from DISCORD_TAG_USER + DISCORD_ALLOWED (comma separated Discord ids). Nobody else's DMs.
The bot shows as offline in Discord, because that needs the live connection; it still answers within a minute.

Settings (all optional except DISCORD_TOKEN):
  DISCORD_GUILD_ID, DISCORD_ASK_CHANNEL   defaults are the Scouting dash server and its #ask-the-bot
  DISCORD_ALLOWED                         ids whose DMs are answered (DISCORD_TAG_USER always is)
"""
import asyncio
import base64
import json
import os
import re
import time

import aiohttp
import config  # ensures .env / Turso app_kv AI keys (GEMINI_API_KEY, etc.) are loaded

API = "https://discord.com/api/v10"
GUILD = os.getenv("DISCORD_GUILD_ID", "1493334704554774558")
ASK = os.getenv("DISCORD_ASK_CHANNEL", "1573287832976494642")
TICKETS = str(getattr(config, "TICKETS_CHANNEL_ID", "") or os.getenv("TICKETS_CHANNEL_ID", "1574098756947812552"))
QUIET_S = 0            # answer immediately on the very first poll
BUDGET_S = 50          # stop starting new answers after this long (the function has a time limit)
LOCK_S = 120
_IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")
_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def configured() -> bool:
    return bool(os.getenv("DISCORD_TOKEN"))


def _hdr() -> dict:
    return {"Authorization": f"Bot {os.getenv('DISCORD_TOKEN', '').strip()}",
            "User-Agent": "DiscordBot (https://game-intel-dashboard.vercel.app, 1.0)"}


def _store():
    import wa_scout
    s = wa_scout._store()
    s.executescript("CREATE TABLE IF NOT EXISTS discord_poll(key TEXT PRIMARY KEY, value TEXT)")
    return s


def _get(s, key, default=None):
    r = s.execute("SELECT value FROM discord_poll WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def _put(s, key, value):
    s.execute("INSERT INTO discord_poll(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (key, str(value)))


def _lock(s) -> bool:
    """One poll at a time (two overlapping polls would answer twice)."""
    now = time.time()
    s.execute("INSERT OR IGNORE INTO discord_poll(key, value) VALUES('lock', '0')")
    cur = s.execute("UPDATE discord_poll SET value=? WHERE key='lock' AND CAST(value AS REAL) < ?",
                    (str(now), now - LOCK_S))
    return (cur.rowcount or 0) > 0


def _allowed_dm() -> set[str]:
    ids = {os.getenv("DISCORD_TAG_USER", "").strip()} | {x.strip() for x in (os.getenv("DISCORD_ALLOWED") or "").split(",")}
    return {i for i in ids if i}


def _fmt(text: str) -> str:
    return re.sub(r"(?<![*\w])\*([^*\n]+?)\*(?![*\w])", r"**\1**", text)


def _chunks(text: str, size: int = 1900) -> list[str]:
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > size:
            out.append(line[:size])
            line = line[size:]
        if len(cur) + len(line) + 1 > size:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        out.append(cur)
    return out or ["…"]


async def _j(http, method, path, body=None):
    async with http.request(method, API + path, json=body, headers=_hdr(), timeout=aiohttp.ClientTimeout(total=20)) as r:
        if r.status == 429:
            await asyncio.sleep(min(5, float((await r.json()).get("retry_after", 1))))
            return None
        if r.status >= 400:
            print("discord_poll", method, path, r.status, (await r.text())[:150])
            return None
        return await r.json(content_type=None) if r.status != 204 else {}


async def _images(http, msgs) -> list[dict]:
    out = []
    for m in msgs:
        for a in (m.get("attachments") or [])[:10]:
            ctype = (a.get("content_type") or "").split(";")[0] or _EXT.get(os.path.splitext(a.get("filename", "").lower())[1], "")
            if ctype in _IMAGE_TYPES and (a.get("size") or 0) <= 8_000_000:
                try:
                    async with http.get(a["url"], timeout=aiohttp.ClientTimeout(total=25)) as r:
                        out.append({"mime": ctype, "data": base64.b64encode(await r.read()).decode()})
                except Exception as e:
                    print("discord_poll: image download failed:", e)
    return out[:10]


async def _targets(http, s) -> list[dict]:
    """Where to look: #ask-the-bot, its active threads, active #tickets threads, and allowed DM channels."""
    out = [{"id": ASK, "kind": "ask"}]
    d = await _j(http, "GET", f"/guilds/{GUILD}/threads/active")
    for t in (d or {}).get("threads", []):
        if t.get("parent_id") == ASK:
            out.append({"id": t["id"], "kind": "thread"})
        elif TICKETS and t.get("parent_id") == TICKETS and not (t.get("thread_metadata") or {}).get("archived"):
            out.append({"id": t["id"], "kind": "ticket"})
    for uid in _allowed_dm():
        ch = _get(s, f"dm:{uid}")
        if not ch:
            d = await _j(http, "POST", "/users/@me/channels", {"recipient_id": uid})
            ch = (d or {}).get("id")
            if ch:
                _put(s, f"dm:{uid}", ch)
        if ch:
            out.append({"id": ch, "kind": "dm"})
    return out


async def poll(rbx) -> dict:
    """Answer new messages. Returns a small report."""
    if not configured():
        return {"ok": False, "error": "DISCORD_TOKEN not set"}
    try:   # bot.py (the PC) answers live while it's online; this poll only covers for it when it's off
        import auth
        beat = int(await asyncio.to_thread(auth._kv_get, "discord_gateway_beat") or 0)
        if time.time() - beat < 180:
            return {"ok": True, "skipped": "bot.py is online and answering"}
    except Exception:
        pass
    s = _store()
    if not _lock(s):
        return {"ok": True, "skipped": "another poll is running"}
    import wa_scout
    started, answered = time.monotonic(), 0
    try:
        async with aiohttp.ClientSession() as http:
            me = _get(s, "me")
            if not me:
                me = ((await _j(http, "GET", "/users/@me")) or {}).get("id")
                if not me:
                    return {"ok": False, "error": "token rejected"}
                _put(s, "me", me)
            for t in await _targets(http, s):
                cid, cur = t["id"], _get(s, f"cur:{t['id']}")
                if cur is None:   # first time here: start from now, never answer old history
                    last = await _j(http, "GET", f"/channels/{cid}/messages?limit=1")
                    _put(s, f"cur:{cid}", (last[0]["id"] if last else "0"))
                    continue
                msgs = await _j(http, "GET", f"/channels/{cid}/messages?limit=50&after={cur}") or []
                msgs.sort(key=lambda m: int(m["id"]))
                # a person's consecutive messages = one question; skip the bot's own and other bots
                groups, newest_ms = [], 0
                for m in msgs:
                    if m["author"].get("bot") or m["author"]["id"] == me:
                        if groups is not None:
                            groups.append(("skip", [m]))
                        continue
                    if groups and groups[-1][0] == m["author"]["id"]:
                        groups[-1][1].append(m)
                    else:
                        groups.append((m["author"]["id"], [m]))
                for author, group in groups:
                    last_id = group[-1]["id"]
                    if author == "skip":
                        _put(s, f"cur:{cid}", last_id)
                        continue
                    if time.monotonic() - started > BUDGET_S:
                        break   # out of time: next poll
                    text = "\n".join(m["content"].strip() for m in group if m["content"].strip())
                    imgs = await _images(http, group)
                    if not text and not imgs:
                        _put(s, f"cur:{cid}", last_id)
                        continue
                    dest, first = cid, group[0]
                    if t["kind"] == "ask":   # each question gets its own personal thread
                        uname = first.get("author", {}).get("global_name") or first.get("author", {}).get("username") or "Scout"
                        topic = " ".join((text or "screenshots").split())[:55]
                        name = f"🤖 {uname}: {topic}"[:90]
                        th = await _j(http, "POST", f"/channels/{cid}/threads",
                                      {"name": name, "type": 12, "invitable": False, "auto_archive_duration": 1440})
                        if not (th and th.get("id")):
                            th = await _j(http, "POST", f"/channels/{cid}/messages/{first['id']}/threads",
                                          {"name": name, "auto_archive_duration": 1440})
                        dest = (th or {}).get("id") or cid
                        if dest != cid:
                            await _j(http, "PUT", f"/channels/{dest}/thread-members/{author}")
                    asyncio.ensure_future(_j(http, "POST", f"/channels/{dest}/typing"))
                    if t["kind"] == "ticket":
                        import discord_hub
                        uname = first.get("author", {}).get("global_name") or first.get("author", {}).get("username") or "Scout"
                        reply, should_ping = await discord_hub.generate_ticket_reply(author, uname, text or "[sent image]")
                        if should_ping:
                            reply = f"{reply}\n\n🔔 <@{config.DISCORD_TAG_USER}> — pinging the owner to help <@{author}> with this!"
                    else:
                        try:
                            reply = await wa_scout.ask(rbx, f"discord:{author}", text, imgs, analyze_now=True)
                        except Exception as e:
                            print("discord_poll: ask failed:", repr(e)[:200])
                            reply = "Something went wrong on my side, try again in a moment."
                    parts = _chunks(_fmt(reply))
                    for i, part in enumerate(parts):
                        allow_users = [config.DISCORD_TAG_USER, author] if t["kind"] == "ticket" else []
                        body = {"content": part, "allowed_mentions": {"parse": [], "users": [u for u in allow_users if u]}}
                        if i == 0 and dest == cid:
                            body["message_reference"] = {"message_id": first["id"]}
                        if i == len(parts) - 1:
                            if t["kind"] == "ticket":
                                body["components"] = [{
                                    "type": 1,
                                    "components": [
                                        {"type": 2, "style": 1, "label": "Reply", "emoji": {"name": "💬"}, "custom_id": "dashy:ticket:reply"},
                                        {"type": 2, "style": 2, "label": "Ping Owner", "emoji": {"name": "🔔"}, "custom_id": "dashy:ticket:ping"},
                                        {"type": 2, "style": 4, "label": "Close Ticket", "emoji": {"name": "✅"}, "custom_id": "dashy:ticket:close"},
                                    ],
                                }]
                            else:
                                body["components"] = [{
                                    "type": 1,
                                    "components": [{
                                        "type": 2,
                                        "style": 1,
                                        "label": "Ask Follow-up (Instant)",
                                        "emoji": {"name": "💬"},
                                        "custom_id": "dashy:ask:open",
                                    }],
                                }]
                        await _j(http, "POST", f"/channels/{dest}/messages", body)
                    _put(s, f"cur:{cid}", last_id)
                    answered += 1
        try:   # send site changes (statuses, analytics) to the other copies of the site
            import shared
            await asyncio.to_thread(shared.flush)
        except Exception as e:
            print("discord_poll: sync failed:", e)
        return {"ok": True, "answered": answered}
    finally:
        try:
            _put(s, "lock", "0")
        except Exception:
            pass
