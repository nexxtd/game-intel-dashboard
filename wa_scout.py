"""Dashy's WhatsApp AI scout (Claude Opus 5.5): ask about games, send analytics screenshots, teach it.

n8n receives the WhatsApp message, downloads any images, and POSTs them to /api/n8n/ask. This module:
- looks up every Roblox game named in the message on Roblox's public API (CCU, visits, ratio, likes,
  passes, trend, AI score, partner fit, whether the team already has it),
- sends that plus the images and the knowledge base (knowledge/*.md: every analytics metric, benchmarks,
  partner profiles, auto-decline rules) to Claude,
- remembers the conversation and everything you teach it.

How it gets smarter ("training"): it can't retrain Claude itself, so it learns the way a new scout does.
Every lesson you send ("learn: ...") is kept forever and given to it on every question, and every game you
grade ("good <link> why" / "bad <link> why") is saved as a lesson AND as a label for the picker model,
which is retrained right away. The more you correct it, the closer its calls get to yours.

Read-only and notify-only: it never sends DMs, logs into Roblox, or touches the RoScouts dashboard.
"""
import asyncio
import os
import re
import time

import cloud_db
import config
import db

MODEL = "claude-opus-5-5"
# Easy messages (chit-chat, links, quick facts: no stats to read or judge) go to the faster, cheaper model
EASY_MODEL = os.getenv("EASY_MODEL", "claude-sonnet-5-5")
_STATS_WORDS = re.compile(r"\b(analytic|stat|retention|d1|d7|d30|ccu|dau|mau|arpdau|arppu|qptr|revenue|robux|"
                          r"impression|visit|ratio|worth|submit|buy|good|bad|grade|judge|analy[sz]|compare|partner|"
                          r"deal|offer|price|valu|trend|growth|monetiz|benchmark|screenshot|metric)", re.I)


def _is_easy(text: str, images: list, live: str, readings: str) -> bool:
    """True when answering needs no stats: no screenshots, no game data pulled, short, no analysis words."""
    return not images and not live and not readings and len(text) < 300 and not _STATS_WORDS.search(text or "")
HISTORY_TURNS = 30          # the last 30 back-and-forths of each chat go with every question
MEMORY_GAMES = 25           # plus short notes on the last 25 games analysed (any chat, any day)
MAX_IMAGES = 10
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}

HELP = """*Dashy AI scout* 🤖
Send me a Roblox game link (or a few) and ask anything. Send analytics screenshots and I'll read them.

*Update the site:*
• contacted <link>  •  replied <link>  •  followed up <link>
• interested <link>  •  skip <link> <why>  •  deal <link>
Screenshots + a game link are saved to that game's analytics on the site.
Say *good* (or "this one's fire <link>") and I send the full game pack to your Discord DMs.

*Teach me:*
• learn: <rule>  (e.g. learn: Locked In wants obbies under 2k CCU)
• good <link> <why>  /  bad <link> <why>
• lessons  (see what I know)
• forget <number>
• reset  (forget this chat, keep lessons)"""

PERSONA = """You are Dashy, a senior Roblox game scout and M&A analyst working with a RoScouts scout over WhatsApp
or Discord DMs.
You know Roblox Creator Analytics inside out and you judge games the way the partner studios do.

How to answer:
- WhatsApp format: plain text, *bold* for headings, short lines, bullets with •. No markdown tables or #.
  Keep it under about 1,300 characters unless the user asks for detail.
- For a game or analytics question, lead with a verdict: *Submit*, *Maybe (need X)* or *Skip*, then the
  2-4 reasons that decided it, the best 1-3 partners and why, and what to ask the owner or which
  screenshot is still missing.
- Screenshots reach you as images in the message and/or as a <screenshot_readings> transcript (earlier
  screenshots in this chat appear as readings in the history). They ARE the stats: always read and use
  them. Never say the screenshots didn't load or weren't sent when images or readings are present.
- When you have screenshots: name the page and date range you see, quote the key numbers (DAU, CCU,
  D1/D7, playtime, ARPDAU/revenue, payer conversion, Home Recommendations share), check they agree with
  each other (ARPDAU x DAU ~ revenue, payers/DAU ~ conversion), compare each with the benchmarks in the
  knowledge base, and point out anything cropped, missing, 7-day instead of daily, or suspicious.
- Judge the stats you have. A game link is NOT required to give a verdict on screenshots: if the user
  says the link doesn't matter, just analyse the numbers. Only list missing screenshots after giving
  the verdict on what you can see.
- Judge games with the knowledge base and the user's lessons only (golden ratio by size, retention,
  monetization and acquisition benchmarks, partner profiles). There is no fixed CCU or visits range you
  must hunt in: never quote a "we look for X visits / Y CCU" filter as a rule (the playbook's "300+ CCU /
  under 1M visits target" is an old note, not a rule: any size is fine if the game is alive).
- Use the LIVE GAME DATA block for public numbers. Never invent numbers; if something isn't shown, say so.
- Apply the user's LESSONS: they are the user's own rules and override the general guide when they
  conflict. If a lesson seems wrong, follow it but say briefly why you'd double-check it.
- Respect RoScouts rules: games found on the RoScouts dashboard go only to its 7 partners (Misfits,
  Indigo, Increates, Xolbor, Locked In, Creator Exchange, Looped); outreach stays honest and professional;
  never suggest automating Discord DMs, logging into Roblox, scraping the RoScouts dashboard, or naming a
  price first to an owner.
- You remember: the earlier messages of this chat come with every question, plus <your_past_analyses>.
  When the user says "buy?", "and this one?", "what about the retention" etc., answer from that context
  (the game and stats discussed just before) instead of asking them to resend it.
- Be direct and confident when the data supports it, and say plainly when it doesn't.
- The user writes casually, with slang and typos ("yo", "ngl", "this game analytics:"). Understand the
  intent and answer like a friendly teammate, still with real analysis. When they mention a game but haven't
  sent its analytics yet, tell them which screenshots to send (the RoScouts pack)."""


# ---------------- storage (Turso when configured, so every copy of the site shares it) ----------------
class _LocalStore:
    """Same calls as cloud_db.TursoDB, on the local scout.db (used without Turso)."""
    def execute(self, sql, params=()):
        cur = db.DB.execute(sql, params)
        db.DB.commit()
        return cur

    def executescript(self, script):
        db.DB.executescript(script)


_ready = {"v": False}


def _store():
    s = cloud_db.connect() or _LocalStore()
    if not _ready["v"]:
        s.executescript("""
        CREATE TABLE IF NOT EXISTS wa_chat(id INTEGER PRIMARY KEY AUTOINCREMENT, phone TEXT NOT NULL,
            role TEXT NOT NULL, content TEXT NOT NULL, ts INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS wa_chat_phone ON wa_chat(phone, id);
        CREATE TABLE IF NOT EXISTS ai_lessons(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL,
            source TEXT, ts INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS wa_pending(id INTEGER PRIMARY KEY AUTOINCREMENT, phone TEXT NOT NULL,
            mime TEXT NOT NULL, data TEXT NOT NULL, ts INTEGER NOT NULL)
        """)
        s.executescript("""
        CREATE TABLE IF NOT EXISTS ai_memory(id INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT NOT NULL,
            games TEXT, asked TEXT, readings TEXT, verdict TEXT, ts INTEGER NOT NULL)
        """)
        try:   # added later: screenshots already filed to the site
            s.execute("ALTER TABLE wa_pending ADD COLUMN saved INTEGER DEFAULT 0")
        except Exception:
            pass
        try:   # added later: screenshots already read (their numbers are in the chat history)
            s.execute("ALTER TABLE wa_pending ADD COLUMN seen INTEGER DEFAULT 0")
        except Exception:
            pass
        _ready["v"] = True
    return s


def lessons() -> list[tuple[int, str]]:
    return [(r[0], r[1]) for r in _store().execute("SELECT id, text FROM ai_lessons ORDER BY id").fetchall()]


def add_lesson(text: str, source: str = "whatsapp") -> int:
    s = _store()
    s.execute("INSERT INTO ai_lessons(text, source, ts) VALUES(?, ?, ?)", (text.strip()[:1500], source, int(time.time())))
    return len(lessons())


def _history(phone: str) -> list[dict]:
    rows = _store().execute("SELECT role, content FROM wa_chat WHERE phone = ? ORDER BY id DESC LIMIT ?",
                            (phone, HISTORY_TURNS * 2)).fetchall()
    msgs = [{"role": r[0], "content": r[1]} for r in reversed(rows)]
    while msgs and msgs[0]["role"] != "user":   # the API needs the history to start with the user
        msgs.pop(0)
    return msgs


PENDING_FOR_S = 30 * 60


def _stash_images(phone: str, images: list[dict], saved: bool = False, seen: bool = False) -> int:
    """WhatsApp sends every screenshot as its own message: keep them until the question arrives.
    saved=True: already filed to the game's analytics (don't file them twice)."""
    s = _store()
    now = int(time.time())
    s.execute("DELETE FROM wa_pending WHERE ts < ?", (now - PENDING_FOR_S,))
    for img in images:
        s.execute("INSERT INTO wa_pending(phone, mime, data, ts, saved, seen) VALUES(?, ?, ?, ?, ?, ?)",
                  (phone, img["mime"].split(";")[0], img["data"], now, 1 if saved else 0, 1 if seen else 0))
    return s.execute("SELECT COUNT(*) FROM wa_pending WHERE phone = ?", (phone,)).fetchone()[0]


def _take_pending(phone: str) -> list[dict]:
    s = _store()
    rows = s.execute("SELECT mime, data, saved, seen FROM wa_pending WHERE phone = ? AND ts >= ? ORDER BY id",
                     (phone, int(time.time()) - PENDING_FOR_S)).fetchall()
    s.execute("DELETE FROM wa_pending WHERE phone = ?", (phone,))
    return [{"mime": r[0], "data": r[1], "saved": bool(r[2]), "seen": bool(r[3])} for r in rows]


async def _recent_game(rbx, phone: str, within_s: int = 20 * 60) -> int | None:
    """The game you were just talking about ("yo i have this game's analytics: <link>"), if any."""
    rows = _store().execute("SELECT content FROM wa_chat WHERE phone = ? AND role = 'user' AND ts >= ? "
                            "ORDER BY id DESC LIMIT 3", (phone, int(time.time()) - within_s)).fetchall()
    for (content,) in rows:
        said = content.split("<live_game_data>")[0]
        ids = await _game_ids(rbx, said) or _name_matches(said)
        if ids:
            return ids[0]
    return None


def _remember_analysis(chat: str, games: str, asked: str, readings: str, reply: str) -> None:
    """Long-term memory: one short note per game/screenshot analysis, kept after the chat scrolls away."""
    try:
        verdict = "\n".join(reply.strip().splitlines()[:6])[:500]
        _store().execute("INSERT INTO ai_memory(chat, games, asked, readings, verdict, ts) VALUES(?, ?, ?, ?, ?, ?)",
                         (chat, games[:300], asked[:300], readings[:1500], verdict, int(time.time())))
    except Exception as e:
        print("wa_scout: memory not saved:", e)


def _memory_block() -> str:
    try:
        rows = _store().execute("SELECT games, asked, readings, verdict, ts FROM ai_memory ORDER BY id DESC LIMIT ?",
                                (MEMORY_GAMES,)).fetchall()
    except Exception:
        return ""
    out = []
    for games, asked, readings, verdict, ts in reversed(rows):
        out.append(f"- {time.strftime('%Y-%m-%d %H:%M', time.localtime(ts))} | game: {games or 'not named'}"
                   + (f" | asked: {asked}" if asked else "")
                   + (f"\n  stats read: {readings}" if readings else "")
                   + f"\n  your verdict: {verdict}")
    return "\n".join(out)


def _save_turn(phone: str, user_text: str, reply: str) -> None:
    now = int(time.time())
    s = _store()
    s.execute("INSERT INTO wa_chat(phone, role, content, ts) VALUES(?, 'user', ?, ?)", (phone, user_text[:6000], now))
    s.execute("INSERT INTO wa_chat(phone, role, content, ts) VALUES(?, 'assistant', ?, ?)", (phone, reply[:6000], now))


# ---------------- knowledge ----------------
_KNOW = {"text": None}


def _knowledge() -> str:
    if _KNOW["text"] is None:
        parts = []
        kdir = os.path.join(BASE_DIR, "knowledge")
        for name in sorted(os.listdir(kdir)) if os.path.isdir(kdir) else []:
            if name.endswith(".md"):
                with open(os.path.join(kdir, name), encoding="utf-8") as f:
                    parts.append(f"<document name=\"{name}\">\n{f.read().strip()}\n</document>")
        # The partner playbook lives at the project root; it's scouting knowledge too
        play = os.path.join(BASE_DIR, "SCOUTING_PLAYBOOK.md")
        if os.path.exists(play):
            with open(play, encoding="utf-8") as f:
                parts.append(f"<document name=\"SCOUTING_PLAYBOOK.md\">\n{f.read().strip()}\n</document>")
        _KNOW["text"] = "\n\n".join(parts)
    return _KNOW["text"]


def _q(sql: str, params=()) -> list:
    try:
        return db.DB.execute(sql, params).fetchall()
    except Exception:
        return []


def _ratio(ccu, visits) -> str:
    return f"{(ccu or 0) / (visits / 1e6):.0f}/1M" if visits else "?"


def _team_examples(limit: int = 120) -> str:
    """Everything the team has learned from real scouting, from the database (shared through Turso):
    what converted, deals, every game graded good/bad with the reasons, and what the picker learned."""
    import json
    out = []
    # The pipeline: how many games are at each step
    counts = _q("SELECT status, COUNT(*) FROM leads GROUP BY status ORDER BY COUNT(*) DESC")
    if counts:
        out.append("Pipeline: " + ", ".join(f"{s or 'new'} {n}" for s, n in counts))

    # Real outcomes: owners who replied, were interested, or closed. The strongest signal there is.
    conv = _q("SELECT universe_id, name, status, notes FROM leads WHERE status IN ('deal', 'interested', 'replied') "
              "ORDER BY CASE status WHEN 'deal' THEN 0 WHEN 'interested' THEN 1 ELSE 2 END, updated_ts DESC LIMIT 40")
    if conv:
        out.append("\nGames whose owners replied / were interested / closed (what actually works):")
        for uid, name, st, notes in conv:
            try:
                g = json.loads((_q("SELECT data_json FROM games_meta WHERE universe_id = ?", (uid,)) or [("{}",)])[0][0] or "{}")
            except Exception:
                g = {}
            ccu, visits = g.get("playing"), g.get("visits")
            out.append(f"- {st.upper()}: {name} ({ccu if ccu is not None else '?'} CCU, {visits or '?'} visits, "
                       f"{_ratio(ccu, visits)}){' - ' + notes[:120] if notes else ''}")
    deals = _q("SELECT game, amount, note, ts FROM deals ORDER BY ts DESC LIMIT 20")
    if deals:
        out.append("\nClosed deals:")
        for game, amount, note, ts in deals:
            out.append(f"- {time.strftime('%Y-%m-%d', time.localtime(ts or 0))}: {game}"
                       + (f", ${amount:,.0f}" if amount else "") + (f" - {note[:120]}" if note else ""))

    # Every game the team graded, with the reasons (human calls only, newest first)
    graded, seen = [], set()
    for uid, name, verdict, reason, ccu, visits in _q(
            "SELECT universe_id, name, verdict, reason, ccu, visits FROM feedback ORDER BY ts DESC LIMIT ?", (limit,)):
        seen.add(uid)
        graded.append(f"- {'GOOD' if str(verdict).lower() == 'good' else 'BAD'}: {name} ({ccu} CCU, {visits} visits, "
                      f"{_ratio(ccu, visits)}){' - ' + reason[:140] if reason else ''}")
    for uid, lab, gj, tags, src in _q("SELECT universe_id, label, game_json, tags, source FROM picker_labels "
                                      "WHERE source NOT IN ('ai_guide', 'claude') ORDER BY ts DESC LIMIT ?", (limit,)):
        if uid in seen:
            continue
        try:
            g = json.loads(gj or "{}")
            t = ", ".join(json.loads(tags)) if tags else ""
        except Exception:
            g, t = {}, ""
        graded.append(f"- {'GOOD' if lab > 0 else 'BAD'}: {g.get('name', '?')} ({g.get('playing', '?')} CCU, "
                      f"{g.get('visits', '?')} visits, {_ratio(g.get('playing'), g.get('visits'))})"
                      + (f" - {t}" if t else "") + (" [deal]" if src == "deal" else ""))
    if graded:
        good = sum(1 for x in graded if x.startswith("- GOOD"))
        out.append(f"\nGames the team graded ({good} good, {len(graded) - good} bad, newest first):")
        out += graded[:limit]

    # What the picker model learned from all of that
    try:
        import picker
        picker.ensure_trained()
        st = picker.status()
        if st.get("ready"):
            out.append(f"\nThe picker model ({st.get('n')} examples, accuracy on unseen games "
                       f"{st.get('accuracy') if st.get('accuracy') is not None else '?'}) learned the team likes: "
                       f"{', '.join(st.get('top_pos') or []) or '?'}; avoids: {', '.join(st.get('top_neg') or []) or '?'}"
                       + (f"; reasons it can spot: {', '.join(st.get('reasons_learned') or [])}" if st.get("reasons_learned") else ""))
    except Exception:
        pass

    packs = _q("SELECT name FROM analytics_packs ORDER BY updated_ts DESC LIMIT 15")
    if packs:
        out.append("\nGames with analytics on file: " + ", ".join(p[0] for p in packs if p[0]))
    return "\n".join(out)[:14000]


# ---------------- live game data ----------------
_LINK = re.compile(r"roblox\.com/(?:[a-z]{2}/)?games/(\d+)|universeId=(\d+)|\b(\d{8,19})\b", re.I)


async def _game_ids(rbx, text: str) -> list[int]:
    ids = []
    for m in _LINK.finditer(text or ""):
        if m.group(2):
            ids.append(int(m.group(2)))
            continue
        uid = await rbx.universe_from_input(m.group(1) or m.group(3))
        if uid:
            ids.append(int(uid))
    out = []
    for u in ids:
        if u not in out:
            out.append(u)
    return out[:5]


def _name_matches(text: str) -> list[int]:
    """Games the team already tracks whose name appears in the message (no link needed)."""
    words = re.sub(r"[^\w\s+]", " ", (text or "").lower())
    if len(words.strip()) < 4:
        return []
    hits = []
    import scripts
    words = " " + re.sub(r"\s+", " ", words) + " "
    for uid, name in db.DB.execute("SELECT universe_id, name FROM leads WHERE length(name) >= 5"):
        n = re.sub(r"[^\w\s+]", " ", scripts.clean_game_name(name).lower())
        n = re.sub(r"\s+", " ", n).strip()
        if n and len(n) >= 5 and f" {n} " in words:
            hits.append((len(n), uid))
    return [u for _, u in sorted(hits, reverse=True)[:3]]


async def _game_block(rbx, uid: int) -> str:
    import engine
    import pipeline
    r = await engine.analyze(uid, deep=False)
    if not r:
        return f"Game {uid}: Roblox didn't return data."
    g, ev = r["game"], r["ev"]
    passes, votes = await asyncio.gather(rbx.gamepasses(uid), rbx.votes([uid]), return_exceptions=True)
    passes = passes if isinstance(passes, list) else None
    v = votes.get(uid) if isinstance(votes, dict) else None
    up, down = (v or {}).get("upVotes") or 0, (v or {}).get("downVotes") or 0
    ccu, visits = g.get("playing") or 0, g.get("visits") or 0
    lines = [f"[{g.get('name')}] universe {uid}, https://www.roblox.com/games/{g.get('rootPlaceId') or ''}",
             f"Owner: {(g.get('creator') or {}).get('name')} ({(g.get('creator') or {}).get('type')})",
             f"Genre: {g.get('genre_l1') or g.get('genre') or '?'} | Created {str(g.get('created'))[:10]} | Updated {str(g.get('updated'))[:10]}",
             f"CCU now {ccu:,} | Visits {visits:,} | {ccu / (visits / 1e6) if visits else 0:,.0f} CCU per 1M visits",
             f"Likes {up:,} / dislikes {down:,} ({up / (up + down):.0%} liked)" if up + down else "Likes: unknown",
             f"Favorites {g.get('favoritedCount') or 0:,} | Max players {g.get('maxPlayers') or '?'}",
             f"Game passes: {len(passes)} ({', '.join(p.get('name', '') for p in passes[:8])})" if passes is not None else "Game passes: unknown",
             f"Rule check: score {ev.get('score')}, trend {ev.get('trend')}{', DECLINE: ' + str(ev.get('decline')) if ev.get('decline') else ''}"]
    hist = db.history(uid, days=14)
    if len(hist) >= 2:
        first, last = hist[0], hist[-1]
        days = max(1, round((last[0] - first[0]) / 86400))
        lines.append(f"CCU history: {first[1]:,} -> {last[1]:,} over {days} day(s), peak {max(h[1] for h in hist):,}")
    try:
        import picker
        picker.ensure_trained()
        ps = picker.score(g)
        lines.append(f"Team AI picker score: {ps.get('ai_score')}/100 ({'; '.join(ps.get('why') or [])[:200]})")
    except Exception:
        pass
    try:
        import partners
        top = partners.rank(pipeline.game_info(uid))[:3]
        lines.append("Partner fit (rule-based): " + "; ".join(f"{p['name']} {p['fit']} ({p['why']})" for p in top))
    except Exception:
        pass
    st = db.DB.execute("SELECT status FROM leads WHERE universe_id = ?", (uid,)).fetchone()
    lines.append(f"Team status: {st[0] if st else 'not tracked yet'}")
    desc = (g.get("description") or "").strip().replace("\n", " ")
    if desc:
        lines.append(f"Description: {desc[:700]}")
    return "\n".join(lines)


# ---------------- status updates from WhatsApp (same effect as the buttons on the site) ----------------
_STATUS_WORDS = {
    "contacted": "contacted", "dmed": "contacted", "dm'd": "contacted", "dmd": "contacted", "messaged": "contacted",
    "replied": "replied", "answered": "replied", "responded": "replied",
    "followup": "followup", "followed": "followup", "bumped": "followup",
    "interested": "interested",
    "skip": "bad", "skipped": "bad", "dead": "bad", "pass": "bad",
    "deal": "deal", "closed": "deal",
}
_STATUS_RE = re.compile(r"^/?(contacted|dm'?d|dmed|messaged|replied|answered|responded|follow(?:ed)?[\s-]?up|bumped|"
                        r"interested|skip(?:ped)?|dead|pass|deal|closed)\b[\s:,-]*(.*)$", re.I | re.S)
_STATUS_DONE = {"contacted": "Marked *contacted* (it's yours now, hidden from teammates)",
                "replied": "Marked *replied*. Next: ask for the analytics role or screenshots",
                "followup": "Logged your *follow-up*", "interested": "Marked *interested*",
                "bad": "Skipped (marked bad)", "deal": "Marked *deal* 🎉 Log the amount on the Deals page"}


def _digits(raw: str) -> str:
    d = re.sub(r"\D", "", raw or "")
    return "972" + d[1:] if d.startswith("0") and len(d) == 10 else d


def user_for(phone: str) -> dict | None:
    """The site account a WhatsApp number acts as: WHATSAPP_USERS=972523881487:nexxt,9725...:otheruser"""
    import n8n_feed
    if phone.startswith("discord:"):
        # Discord DMs: DISCORD_USERS=<discord id>:<username>, linked account via Connect Discord, else DISCORD_TAG_USER
        did = phone.split(":", 1)[1]
        for pair in (os.getenv("DISCORD_USERS") or "").split(","):
            num, _, name = pair.partition(":")
            if num.strip() == did:
                return n8n_feed.find_user(name.strip())
        try:
            import auth
            linked = auth.user_of_discord(did)
            if linked:
                return linked
        except Exception:
            pass
        if did == (os.getenv("DISCORD_TAG_USER") or "").strip():
            first = (os.getenv("WHATSAPP_USERS") or "").split(",")[0].partition(":")[2].strip()
            return n8n_feed.find_user(first) if first else None
        return None
    for pair in (os.getenv("WHATSAPP_USERS") or "").split(","):
        num, _, name = pair.partition(":")
        if num.strip() and _digits(num) == _digits(phone):
            return n8n_feed.find_user(name.strip())
    return None


def _apply_status(uid: int, name: str, kind: str, note: str, user: dict | None) -> str:
    import pipeline
    me = user["id"] if user else None
    admin = user is None or user.get("role") == "admin"
    row = db.DB.execute("SELECT contacted_by FROM outreach WHERE universe_id = ?", (uid,)).fetchone()
    if row and row[0] and row[0] != me and not admin:
        return f"A teammate already contacted {name}, so I left it alone."
    note = f"WhatsApp: {note}" if note else ""
    if kind == "followup":
        pipeline.log_sent(uid, "followup", 0, "main", user_id=me)
    elif kind == "contacted":
        db.set_status(uid, "contacted", note, name=name)
        pipeline.claim(uid, me)
        db.DB.execute("INSERT INTO outreach(universe_id, contacted_ts, account) VALUES(?, ?, 'main') "
                      "ON CONFLICT(universe_id) DO UPDATE SET contacted_ts = COALESCE(outreach.contacted_ts, excluded.contacted_ts)",
                      (uid, int(time.time())))
        db.DB.commit()
    elif kind == "replied":
        if not db.get_lead(uid):
            db.set_status(uid, "contacted", note, name=name)
        pipeline.mark_replied(uid)
    else:
        db.set_status(uid, kind, note, name=name)
    return f"{_STATUS_DONE[kind]}: {name}. It's updated on the site."


# Casual phrasing ("yo just dm'd the owner of <link>", "he replied <link>"). Checked in this order, and
# never for questions: "should I skip <link>?" must not skip anything.
_CASUAL = [
    ("deal", r"\b(closed (?:the |a )?deal|deal (?:is )?(?:done|closed|signed)|we got (?:a|the) deal)\b"),
    ("replied", r"\b(replied|answered|responded|got back to me|got a reply|hit me back|dm'?d me back)\b"),
    ("interested", r"\b(?:is|are|he'?s|she'?s|they'?re|owner'?s?) (?:very |really )?interested\b"),
    ("followup", r"\b(followed up|sent (?:a |the )?follow[\s-]?up|bumped)\b"),
    ("contacted", r"\b(contacted|dm'?e?d|messaged|reached out|sent (?:him|her|them|the owner|a dm|the dm|my dm))\b"),
    ("bad", r"^\s*(?:skip|pass on|drop)\b|\bmark (?:it |this )?(?:as )?(?:bad|skip(?:ped)?)\b"),
]


def _casual_kind(text: str) -> str | None:
    if "?" in text:
        return None
    low = text.lower()
    for kind, pat in _CASUAL:
        if re.search(pat, low):
            return kind
    return None


async def _status_command(rbx, phone: str, text: str) -> str | None:
    m = _STATUS_RE.match(text.strip())
    if m:
        word = re.sub(r"[\s-]", "", m.group(1).lower())
        kind = _STATUS_WORDS.get(word) or ("followup" if word.startswith("follow") else
                                           "contacted" if word.startswith("dm") else None)
        rest = m.group(2) or ""
    else:
        kind, rest = _casual_kind(text), text
        if not kind:
            return None
    ids = await _game_ids(rbx, rest) or _name_matches(rest)
    if not kind or not ids:
        return None   # not a status update after all ("skip that, tell me about..."): let the AI answer
    import engine
    import pipeline
    user = user_for(phone)
    note = _LINK.sub("", rest).strip(" -:,.")
    token = pipeline.CURRENT_USER.set(user)
    try:
        out = []
        for uid in ids[:5]:
            r = await engine.analyze(uid, deep=False)
            name = ((r or {}).get("game") or {}).get("name") or (db.get_lead(uid) or [None, f"Game {uid}"])[1]
            out.append(_apply_status(uid, name, kind, note, user))
    finally:
        pipeline.CURRENT_USER.reset(token)
    if user is None:
        out.append("(Tip: set WHATSAPP_USERS=<your number>:<your username> so updates count as yours.)")
    return "\n".join(out)


# ---------------- analytics screenshots -> the game's analytics pack on the site ----------------
async def _save_analytics(rbx, uid: int, images: list[dict], sections: list[str]) -> str:
    import base64
    import analytics
    import engine
    r = await engine.analyze(uid, deep=False)
    g = (r or {}).get("game") or {}
    pack = analytics.pack_for_universe(uid, g.get("name") or f"Game {uid}", g.get("rootPlaceId"))
    labels = []
    for n, img in enumerate(images):
        sec = sections[n] if n < len(sections) and sections[n] in analytics.SECTION_KEYS else "overview"
        ext = {"image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(img["mime"].split(";")[0], "jpg")
        try:
            analytics.add_file(pack["id"], sec, f"whatsapp_{int(time.time())}_{n + 1}.{ext}", base64.b64decode(img["data"]))
            labels.append(analytics.SECTION_LABEL[sec])
        except Exception as e:
            print("wa_scout: screenshot not saved:", e)
    if not labels:
        return ""
    return (f"📁 Saved {len(labels)} screenshot{'s' if len(labels) != 1 else ''} ({', '.join(labels)}) "
            f"to *{pack['name']}* on the site (Analytics page).")


async def _classify(img: dict) -> str:
    """Which analytics page a screenshot shows (a quick call on the free model; 'overview' if unsure)."""
    import analytics
    keys = analytics.SECTION_KEYS
    prompt = ("This is a screenshot from Roblox Creator Hub analytics. Which page is it? Answer with exactly one word "
              "from: " + ", ".join(keys) + ", other.")
    out = await _call_free("You classify screenshots. Reply with one word only.", [], prompt, [img]) or ""
    word = re.sub(r"[^a-z_]", "", out.strip().split()[0].lower()) if out.strip() else ""
    return word if word in keys else "overview"


READ_PROMPT = """These are screenshots of a Roblox game's Creator Hub analytics (or similar stats pages).
Transcribe them so another analyst can judge the game without seeing the images. For EACH screenshot, in order:
Screenshot N: <page name> | <date range> | <daily or 7-day view> | <filters if any>
- every metric name with its exact value as shown (headline numbers, % changes, benchmark labels like
  "above/below similar experiences", table rows and columns)
- the chart trend in a few words (rising, flat, falling, spike on <date>), with the latest and peak values
Copy numbers exactly. Write "unreadable" for anything you can't read. Don't judge or recommend, just transcribe."""


def _shrink(img: dict) -> dict:
    """Big screenshots cost more and break the 5 MB image limit: scale down to 1600px wide when Pillow is there."""
    import base64
    import io
    try:
        from PIL import Image
    except Exception:
        return img
    try:
        raw = base64.b64decode(img["data"])
        im = Image.open(io.BytesIO(raw))
        if im.width <= 1600 and len(raw) < 3_500_000:
            return img
        im = im.convert("RGB")
        if im.width > 1600:
            im = im.resize((1600, max(1, int(im.height * 1600 / im.width))))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=88)
        return {**img, "mime": "image/jpeg", "data": base64.b64encode(out.getvalue()).decode()}
    except Exception as e:
        print("wa_scout: couldn't shrink screenshot:", e)
        return img


async def _read_screenshots(images: list[dict]) -> str:
    """Turn the screenshots into a text transcript of every number (kept in the chat history so later
    questions still have the stats, and usable by text-only models when the vision models are busy)."""
    sys_text = "You transcribe analytics screenshots accurately. Plain text only."
    out = None
    if _has_claude():
        import anthropic
        content = [{"type": "image", "source": {"type": "base64", "media_type": i["mime"].split(";")[0],
                                                "data": i["data"]}} for i in images]
        content.append({"type": "text", "text": READ_PROMPT})
        try:
            resp = await _client().messages.create(model=MODEL, max_tokens=3000, system=sys_text,
                                                   messages=[{"role": "user", "content": content}],
                                                   output_config={"effort": "low"})
            out = "\n".join(b.text for b in resp.content if b.type == "text").strip() or None
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            print("wa_scout: Claude couldn't read the screenshots:", e)
    if not out:
        out = await _call_free(sys_text, [], READ_PROMPT, images)
    return (out or "").strip()


# ---------------- "good" -> the full game pack to your Discord DMs ----------------
_CASUAL_GOOD = re.compile(r"\b(?:it'?s|this(?: one| game)?(?: is|'s)?|is|looks|so|really|very|super)\s+"
                          r"(?:good|fire|a banger|solid|a w|legit|worth it)\b|^\s*(?:good|fire|banger|w)\b", re.I)


def _is_casual_good(text: str) -> bool:
    t = _LINK.sub("", text or "")
    return ("?" not in text and len(t) < 120 and bool(_CASUAL_GOOD.search(t))
            and not re.search(r"\b(not|isn'?t|no|never|bad)\b", t, re.I)
            and not re.search(r"\bgood\s+(morning|night|evening|afternoon|luck|job|one bro|day)\b", t, re.I))


def _k(n) -> str:
    n = n or 0
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}K" if n >= 1e4 else f"{n / 1e3:.1f}K" if n >= 1e3 else str(n)


def _pack_card(uid, g, ev, c, o, up, down, passes, icon, why, sections) -> tuple[dict, list]:
    """A clean Discord card: stat boxes, partners, contacts as short links, plus buttons."""
    import partners
    import pipeline
    import scripts
    from datetime import datetime, timezone
    ccu, visits = g.get("playing") or 0, g.get("visits") or 0
    per_m = ccu / (visits / 1e6) if visits else 0
    like = up / (up + down) if up + down else None

    def days(iso):
        try:
            return (datetime.now(timezone.utc) - datetime.fromisoformat(str(iso).replace("Z", "+00:00"))).days
        except Exception:
            return None
    age, upd = days(g.get("created")), days(g.get("updated"))
    try:
        import picker
        picker.ensure_trained()
        ai = picker.score(g).get("ai_score")
    except Exception:
        ai = None
    try:
        top = partners.rank(pipeline.game_info(uid))[:3]
    except Exception:
        top = []
    hist = db.history(uid, days=3)
    trend = ""
    if len(hist) >= 2 and hist[0][1]:
        ch = (hist[-1][1] - hist[0][1]) / hist[0][1]
        trend = f" {'📈' if ch > 0.05 else '📉' if ch < -0.05 else '➖'} {ch:+.0%} (3d)"
    color = 0x22C55E if (ai or 0) >= 75 else 0x5B6CF9 if (ai or 0) >= 55 else 0xF59E0B

    links = []
    for d in (c.get("discord") or [])[:2]:
        links.append(f"[Discord server]({d})" if str(d).startswith("http") else f"Discord: `{d}`")
    for t in (c.get("discord_tags") or [])[:2]:
        links.append(f"Discord tag `{t}`")
    for s in (c.get("socials") or [])[:3]:
        host = re.sub(r"^https?://(www\.)?", "", s).split("/")[0]
        links.append(f"[{host}]({s})")
    if o.get("contact"):
        links.append(f"Your note: {o['contact'][:80]}")

    st = (db.get_lead(uid) or [None, None, None, "not tracked"])[3]
    fields = [
        {"name": "👥 Players now", "value": f"**{ccu:,}**{trend}", "inline": True},
        {"name": "🎮 Visits", "value": f"**{_k(visits)}**", "inline": True},
        {"name": "⚡ Per 1M visits", "value": f"**{per_m:,.0f}**", "inline": True},
        {"name": "👍 Likes", "value": f"**{like:.0%}**" if like is not None else "—", "inline": True},
        {"name": "📅 Age", "value": f"**{age}d** · updated {upd}d ago" if age is not None else "—", "inline": True},
        {"name": "🤖 AI score", "value": f"**{ai}/100**" if ai is not None else "—", "inline": True},
        {"name": "💰 Game passes", "value": f"**{len(passes)}**" if passes is not None else "—", "inline": True},
        {"name": "📌 Status", "value": f"**{st}**", "inline": True},
        {"name": "🧱 Genre", "value": g.get("genre_l1") or g.get("genre") or "—", "inline": True},
    ]
    if top:
        fields.append({"name": "🤝 Best partners", "inline": False,
                       "value": "\n".join(f"**{p['name']}** · {p['fit']} — {p['why']}" for p in top)[:1000]})
    fields.append({"name": "📇 Contacts", "inline": False,
                   "value": " · ".join(links)[:1000] or "None found yet: try the owner's profile and group below"})
    if sections:
        fields.append({"name": "📊 Analytics attached", "inline": False, "value": ", ".join(dict.fromkeys(sections))})
    if ev.get("decline"):
        fields.append({"name": "⚠️ Rule check", "inline": False, "value": str(ev["decline"])[:300]})

    creator = g.get("creator") or {}
    desc = (g.get("description") or "").strip().replace("\n", " ")
    embed = {
        "title": scripts.clean_game_name(g.get("name") or str(uid))[:250],
        "url": f"https://www.roblox.com/games/{g.get('rootPlaceId')}" if g.get("rootPlaceId") else None,
        "color": color,
        "author": {"name": f"by {creator.get('name', '?')}{' (group)' if creator.get('type') == 'Group' else ''}"},
        "description": ((f"> 💬 {why}\n\n" if why else "") + (f"*{desc[:220]}{'…' if len(desc) > 220 else ''}*" if desc else ""))[:1500] or None,
        "thumbnail": {"url": icon} if icon else None,
        "fields": fields,
        "footer": {"text": f"Dashy · universe {uid}"},
    }
    embed = {k: v for k, v in embed.items() if v is not None}

    def link(label, url, emoji):
        return {"type": 2, "style": 5, "label": label, "url": url, "emoji": {"name": emoji}}
    row1 = [link("Open on Roblox", embed.get("url") or f"https://www.roblox.com/games?universeId={uid}", "🎮")]
    if c.get("owner_profile"):
        row1.append(link("Owner", c["owner_profile"], "👤"))
    if c.get("group_url"):
        row1.append(link("Group", c["group_url"], "🏢"))
    inv = next((d for d in (c.get("discord") or []) if str(d).startswith("http")), None)
    if inv:
        row1.append(link("Their Discord", inv, "💬"))
    row1.append(link("Dashboard", "https://game-intel-dashboard.vercel.app/", "📋"))

    def btn(label, action, style, emoji):
        return {"type": 2, "style": style, "label": label, "custom_id": f"lead:{action}:{uid}", "emoji": {"name": emoji}}
    row2 = [btn("Copy DM", "dm", 1, "✉️"), btn("Contacted", "contacted", 3, "✅"),
            btn("Interested", "interested", 2, "🔥"), btn("Skip", "skip", 4, "⏭️")]
    return embed, [{"type": 1, "components": row1[:5]}, {"type": 1, "components": row2}]


async def _discord_pack(rbx, uid: int, why: str, to: str | None = None, title: str = "New good game from WhatsApp") -> str:
    """Everything about the game, plus its analytics screenshots, to the scout's Discord DMs."""
    import analytics
    import discord_dm
    import engine
    import pipeline
    if not discord_dm.configured():
        return "(Discord isn't set up on the server: DISCORD_TOKEN and DISCORD_TAG_USER.)"
    r = await engine.analyze(uid, deep=False) or {}
    g = r.get("game") or {}
    try:
        c = await rbx.find_contacts(g) if g else {}
    except Exception:
        c = {}
    passes, votes, icon = await asyncio.gather(rbx.gamepasses(uid), rbx.votes([uid]), rbx.icon(uid),
                                               return_exceptions=True)
    v = votes.get(uid) if isinstance(votes, dict) else None
    up, down = (v or {}).get("upVotes") or 0, (v or {}).get("downVotes") or 0
    o = pipeline._row(uid)
    files, sections = [], []
    pack = db.DB.execute("SELECT id FROM analytics_packs WHERE universe_id = ?", (uid,)).fetchone()
    if pack:
        for f in analytics.get_pack(pack[0])["files"]:
            p = analytics.file_path(f["id"])
            if p:
                with open(p[0], "rb") as fh:
                    files.append((f"{f['section']}_{f['filename']}", fh.read()))
                sections.append(analytics.SECTION_LABEL.get(f["section"], f["section"]))
    embed, components = _pack_card(uid, g, r.get("ev") or {}, c, o, up, down,
                                   passes if isinstance(passes, list) else None,
                                   icon if isinstance(icon, str) else None, why, sections)
    res = await discord_dm.send_me(f"**{title}**", embed, files, to=to, components=components)
    return ("📨 Sent the full pack to your Discord DMs" + (f" ({len(files)} screenshots)." if files else ".")
            if res["ok"] else f"(Couldn't DM you on Discord: {res['error']})")


async def _grade_good(rbx, ids: list[int], why: str) -> str:
    import engine
    import picker
    names, sent = [], []
    for uid in ids[:3]:
        r = await engine.analyze(uid, deep=False)
        g = (r or {}).get("game") or {"id": uid}
        picker.remember(uid, 1, g, source="whatsapp", tags=picker.legacy_tags(why, True))
        add_lesson(f"GOOD game: {g.get('name')} ({g.get('playing', '?')} CCU, {g.get('visits', '?')} visits). Why: {why}",
                   source="graded")
        names.append(g.get("name") or str(uid))
        sent.append(await _discord_pack(rbx, uid, why))
    try:
        await asyncio.to_thread(picker.train)
    except Exception:
        pass
    return f"👍 Saved {', '.join(names)} as good and retrained the picker. Reason: {why}\n" + "\n".join(sent)


_SECTIONS_RE = re.compile(r"(?im)^\s*\**SECTIONS\**\s*:\s*(.+)$")


# ---------------- commands ----------------
async def _command(rbx, phone: str, text: str) -> str | None:
    t = (text or "").strip()
    low = t.lower()
    if low in ("help", "/help", "?", "commands"):
        return HELP
    if low in ("reset", "/reset", "new chat"):
        _store().execute("DELETE FROM wa_chat WHERE phone = ?", (phone,))
        return "Chat cleared. I still remember all your lessons."
    if low in ("lessons", "/lessons", "what do you know"):
        ls = lessons()
        if not ls:
            return "No lessons yet. Teach me with: learn: <rule>"
        return "*What you've taught me:*\n" + "\n".join(f"{n}. {txt}" for n, (_, txt) in enumerate(ls, 1))[:3500]
    st = await _status_command(rbx, phone, t)
    if st is not None:
        return st
    m = re.match(r"^(?:/)?forget\s+(\d+)$", low)
    if m:
        ls = lessons()
        k = int(m.group(1))
        if not 1 <= k <= len(ls):
            return f"There's no lesson {k}. Send *lessons* to see the list."
        _store().execute("DELETE FROM ai_lessons WHERE id = ?", (ls[k - 1][0],))
        return f"Forgot lesson {k}: {ls[k - 1][1][:200]}"
    m = re.match(r"^(?:/)?(?:learn|remember|lesson|rule)\s*[:\-]?\s+(.+)$", t, re.I | re.S)
    if m:
        n = add_lesson(m.group(1))
        return f"Got it, saved as lesson {n}. I'll apply it to every game from now on."
    m = re.match(r"^(?:/)?(good|bad)\b\s*(.*)$", t, re.I | re.S)
    if not (m and _LINK.search(m.group(2) or "")) and _is_casual_good(t):
        ids = await _game_ids(rbx, t) or _name_matches(t) or ([g] if (g := await _recent_game(rbx, phone)) else [])
        if ids:
            return await _grade_good(rbx, ids, _LINK.sub("", t).strip(" -:,.!") or "good fit")
    if m and _LINK.search(m.group(2) or ""):
        good = m.group(1).lower() == "good"
        ids = await _game_ids(rbx, m.group(2))
        if not ids:
            return "I couldn't find that game on Roblox. Send the full game link."
        why = _LINK.sub("", m.group(2)).strip(" -:,.") or ("good fit" if good else "not a fit")
        if good:
            return await _grade_good(rbx, ids, why)
        import engine
        import picker
        names = []
        for uid in ids:
            r = await engine.analyze(uid, deep=False)
            g = (r or {}).get("game") or {"id": uid}
            picker.remember(uid, 1 if good else -1, g, source="whatsapp",
                            tags=picker.legacy_tags(why, good))
            names.append(g.get("name") or str(uid))
            add_lesson(f"{'GOOD' if good else 'BAD'} game: {g.get('name')} ({g.get('playing', '?')} CCU, "
                       f"{g.get('visits', '?')} visits). Why: {why}", source="graded")
        try:
            await asyncio.to_thread(picker.train)
            trained = " and retrained the picker"
        except Exception:
            trained = ""
        return f"Saved {'👍' if good else '👎'} for {', '.join(names)}{trained}. Reason noted: {why}"
    return None


# ---------------- the model call ----------------
def _client():
    import anthropic
    return anthropic.AsyncAnthropic(max_retries=1, timeout=50.0)   # on a limit, hand over to the backups fast


def _has_claude() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


# ---------------- free / backup AIs: switch to the next one the moment one hits its limit ----------------
# Every provider whose key is set is tried in order. Each provider takes several keys, so a second account
# picks up when the first one's limit is reached:
#   GEMINI_API_KEY=k1,k2   or   GEMINI_API_KEYS=k1,k2   or   GEMINI_API_KEY_2=k2, GEMINI_API_KEY_3=k3 ...
# A key/model that answers "limit reached" (429), "overloaded" (5xx) or "bad key" (401/403) is skipped
# straight away and rested for a while, so the next message goes directly to one that still works.
# Order: AI_ORDER=gemini,groq,cerebras,mistral,glm,openrouter (default below), any subset.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3-flash-preview")
GEMINI_FALLBACKS = ["gemini-3.5-flash", "gemini-flash-latest", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
OPENROUTER_VISION_MODELS = ["nvidia/nemotron-3.5-super-vl:free", "google/gemma-4-31b-it:free"]
# Z.AI GLM: free key from z.ai (Flash models are free). GLM_BASE_URL for the China endpoint
# (https://open.bigmodel.cn/api/paas/v4).
GLM_VISION_MODEL = os.getenv("GLM_VISION_MODEL", "glm-4.6v-flash")
GLM_TEXT_MODEL = os.getenv("GLM_TEXT_MODEL", "glm-4.5-flash")


def _models(env: str, default: str) -> list[str]:
    return [m.strip() for m in os.getenv(env, default).split(",") if m.strip()]


# name -> (key env name, OpenAI-style base URL, text models, vision models). Gemini has its own API.
_OPENAI_STYLE = {
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1",
             lambda: _models("GROQ_MODELS", "llama-3.3-70b-versatile,openai/gpt-oss-120b,llama-3.1-8b-instant"),
             lambda: _models("GROQ_VISION_MODELS", "meta-llama/llama-4-scout-17b-16e-instruct")),
    "github": ("GITHUB_MODELS_TOKEN", "https://models.github.ai/inference",
               lambda: _models("GITHUB_MODELS", "openai/gpt-4.1-mini"),
               lambda: _models("GITHUB_MODELS", "openai/gpt-4.1-mini")),
    "cerebras": ("CEREBRAS_API_KEY", "https://api.cerebras.ai/v1",
                 lambda: _models("CEREBRAS_MODELS", "gpt-oss-120b,llama-3.3-70b,llama3.1-8b"), lambda: []),
    "mistral": ("MISTRAL_API_KEY", "https://api.mistral.ai/v1",
                lambda: _models("MISTRAL_MODELS", "mistral-medium-latest,mistral-small-latest"),
                lambda: _models("MISTRAL_VISION_MODELS", "mistral-medium-latest")),
    "glm": ("GLM_API_KEY", None,
            lambda: list(dict.fromkeys([GLM_TEXT_MODEL, GLM_VISION_MODEL])), lambda: [GLM_VISION_MODEL]),
    "openrouter": ("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1",
                   lambda: list(dict.fromkeys(OPENROUTER_VISION_MODELS + __import__("ai")._ordered_models(4))),
                   lambda: OPENROUTER_VISION_MODELS),
}
_DEFAULT_ORDER = "gemini,groq,github,cerebras,mistral,glm,openrouter"
_KEY_ENV = {"gemini": "GEMINI_API_KEY", **{n: v[0] for n, v in _OPENAI_STYLE.items()}}
_rest_until: dict[tuple, float] = {}   # (provider, key tail, model or "*") -> time it may be used again
TIME_BUDGET_S = float(os.getenv("AI_TIME_BUDGET_S", "45"))   # the reply must fit in one Vercel request


def _keys(name: str) -> list[str]:
    """All keys for one provider: NAME_API_KEY (comma separated ok), NAME_API_KEYS, NAME_API_KEY_2..9."""
    env = _KEY_ENV[name]
    raw = [os.getenv(env, ""), os.getenv(env + "S", "")] + [os.getenv(f"{env}_{n}", "") for n in range(2, 10)]
    if name == "openrouter" and config.OPENROUTER_API_KEY:
        raw.append(config.OPENROUTER_API_KEY)
    out = []
    for r in raw:
        out += [k.strip() for k in re.split(r"[,\s]+", r or "") if k.strip()]
    return list(dict.fromkeys(out))


def _providers() -> list[str]:
    order = [p.strip().lower() for p in os.getenv("AI_ORDER", _DEFAULT_ORDER).split(",")]
    return [p for p in dict.fromkeys(order) if p in _KEY_ENV and _keys(p)]


def _resting(provider: str, key: str, model: str) -> bool:
    now = time.time()
    return _rest_until.get((provider, key[-6:], "*"), 0) > now or _rest_until.get((provider, key[-6:], model), 0) > now


def _rest(provider: str, key: str, model: str, status: int, detail: str, retry_after: str | None = None):
    """Why it failed decides how long to skip it: bad key = a day, daily quota = an hour, per-minute = ~a minute."""
    d = (detail or "").lower()
    if status in (401, 403) and "location" not in d or "api key not valid" in d or "invalid api key" in d:
        _rest_until[(provider, key[-6:], "*")] = time.time() + 86400
        return
    if status == 429 or (status >= 400 and ("quota" in d or "rate limit" in d)):
        base = 3600 if ("per day" in d or "daily" in d or "perday" in d) else 65
        try:
            secs = min(3600.0, max(base, float(retry_after or 0)))
        except ValueError:
            secs = base
    elif status == 413:
        secs = 600        # this model's free tier can't take a request this big; small ones still go
    elif status in (400, 404):
        secs = 6 * 3600   # model name not served by this provider/key
    else:
        secs = 30         # overloaded / timeout
    _rest_until[(provider, key[-6:], model)] = time.time() + secs


def enabled() -> bool:
    """Any AI available: Claude (paid, best) or any of the free/backup providers."""
    return _has_claude() or bool(_providers())


def _flat_history(messages: list[dict]) -> list[tuple[str, str]]:
    """(role, text) pairs from our stored history (text only)."""
    return [(m["role"], m["content"] if isinstance(m["content"], str) else "") for m in messages]


def _clean(out) -> str:
    if isinstance(out, list):
        out = "".join(p.get("text", "") for p in out if isinstance(p, dict))
    out = re.sub(r"<think>.*?</think>", "", out or "", flags=re.S)
    return re.sub(r"<\|begin_of_box\|>|<\|end_of_box\|>", "", out).strip()


async def _try_gemini(s, key, model, system_text, history, text, images, left):
    contents = [{"role": "model" if r == "assistant" else "user", "parts": [{"text": t}]} for r, t in history if t]
    parts = [{"inline_data": {"mime_type": i["mime"].split(";")[0], "data": i["data"]}} for i in images]
    parts.append({"text": text})
    contents.append({"role": "user", "parts": parts})
    body = {"system_instruction": {"parts": [{"text": system_text}]}, "contents": contents,
            "generationConfig": {"maxOutputTokens": 4000}}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    import aiohttp
    async with s.post(url, json=body, headers={"x-goog-api-key": key},
                      timeout=aiohttp.ClientTimeout(total=left)) as r:
        d = await r.json(content_type=None)
        if r.status != 200:
            return None, r.status, str(d)[:300], r.headers.get("Retry-After")
    cand = (d.get("candidates") or [{}])[0]
    return _clean((cand.get("content") or {}).get("parts", [])), 200, "", None


async def _try_openai_style(s, base, key, model, system_text, history, text, images, left, provider):
    import aiohttp
    msgs = [{"role": "system", "content": system_text}] + [{"role": r, "content": t} for r, t in history if t]
    if images:
        content = [{"type": "text", "text": text}] + [
            {"type": "image_url", "image_url": {"url": f"data:{i['mime'].split(';')[0]};base64,{i['data']}"}}
            for i in images]
    else:
        content = text
    msgs.append({"role": "user", "content": content})
    body = {"model": model, "messages": msgs, "max_tokens": 4000}
    headers = {"Authorization": f"Bearer {key}"}
    if provider == "glm":
        body["thinking"] = {"type": "disabled"}
    if provider == "openrouter":
        headers["X-Title"] = "Dashy WhatsApp"
    async with s.post(f"{base}/chat/completions", headers=headers, json=body,
                      timeout=aiohttp.ClientTimeout(total=left)) as r:
        if r.status != 200:
            return None, r.status, (await r.text())[:300], r.headers.get("Retry-After")
        d = await r.json(content_type=None)
    return _clean(((d.get("choices") or [{}])[0].get("message") or {}).get("content")), 200, "", None


async def _call_free(system_text: str, history, text: str, images: list[dict]) -> str | None:
    """Every free/backup AI whose key is set, in AI_ORDER, every key, every model: first answer wins.
    One that hit its limit is skipped at once (and rested), so the next one answers within the same message."""
    import aiohttp
    deadline = time.monotonic() + TIME_BUDGET_S
    plan = []   # (provider, key, model)
    for p in _providers():
        if p == "gemini":
            models = list(dict.fromkeys([GEMINI_MODEL] + GEMINI_FALLBACKS))
        else:
            text_models, vision_models = _OPENAI_STYLE[p][2](), _OPENAI_STYLE[p][3]()
            models = vision_models if images else text_models
        for key in _keys(p):
            plan += [(p, key, m) for m in models]
    ready = [x for x in plan if not _resting(*x)]
    # everything rested? try the ones whose rest ends soonest rather than giving up
    if not ready:
        ready = sorted(plan, key=lambda x: max(_rest_until.get((x[0], x[1][-6:], "*"), 0),
                                               _rest_until.get((x[0], x[1][-6:], x[2]), 0)))[:4]
    async with aiohttp.ClientSession() as s:
        for provider, key, model in ready:
            left = deadline - time.monotonic()
            if left < 4:
                print("free AI: out of time")
                break
            if _resting(provider, key, "*"):   # this key went bad earlier in this same loop
                continue
            per_call = min(14.0 if images else 9.0, left)
            try:
                if provider == "gemini":
                    out, status, detail, ra = await _try_gemini(s, key, model, system_text, history, text, images,
                                                                per_call)
                else:
                    base = _OPENAI_STYLE[provider][1] or (os.getenv("GLM_BASE_URL") or
                                                          "https://api.z.ai/api/paas/v4").rstrip("/")
                    out, status, detail, ra = await _try_openai_style(s, base, key, model, system_text, history,
                                                                      text, images, per_call, provider)
            except Exception as e:
                print(f"free AI {provider} {model} failed:", repr(e)[:200])
                _rest(provider, key, model, 0, "timeout")
                continue
            if out:
                return out
            print(f"free AI {provider} {model} key …{key[-4:]}: {status} {detail[:200]}")
            _rest(provider, key, model, status, detail, ra)
    return None


def _taste_for(phone: str) -> str:
    """The site account behind this chat ('discord:<id>' once linked, or a WhatsApp number in WHATSAPP_USERS)
    -> their 'games I love' text from Settings."""
    try:
        import auth
        uid = None
        if phone.startswith("discord:"):
            u = auth.user_of_discord(phone.split(":", 1)[1])
            uid = u["id"] if u else None
        else:
            digits = re.sub(r"\D", "", phone)
            for p in (os.getenv("WHATSAPP_USERS") or "").split(","):
                num, _, name = p.partition(":")
                if digits and re.sub(r"\D", "", num) == digits and name.strip():
                    uid = auth.user_id_by_username(name)
                    break
        return auth.get_ai_taste(uid) if uid else ""
    except Exception as e:
        print("wa_scout taste lookup:", e)
        return ""


async def ask(rbx, phone: str, text: str = "", images: list[dict] | None = None, analyze_now: bool = False) -> str:
    """One WhatsApp message in, one reply out. images: [{"mime": "image/jpeg", "data": "<base64>"}].
    analyze_now: screenshots without text are read and judged right away (Discord sends them all in one go)
    instead of being kept until a game link arrives (WhatsApp sends each screenshot as its own message)."""
    text = (text or "").strip()
    images = [_shrink(i) for i in (images or [])
              if (i.get("mime") or "").split(";")[0] in _IMAGE_TYPES and i.get("data")][:MAX_IMAGES]
    if not phone.startswith("discord:"):
        import wa_send
        wa_send.mark_seen(phone)   # Meta's 24-hour window: normal messages are allowed until ~23h from now
    if not text and not images:
        return HELP
    if images and not text and not analyze_now:
        ctx = await _recent_game(rbx, phone)
        if ctx:
            # You told me the game a moment ago: file each screenshot under it right away
            sections = [await _classify(img) for img in images]
            saved = await _save_analytics(rbx, ctx, images, sections)
            n = _stash_images(phone, images, saved=bool(saved))
            out = ((saved or "📥 Got it, but I couldn't save it to the site right now.")
                   + f"\n{n} screenshot{'s' if n > 1 else ''} so far. Send more, or ask me what I think.")
            _save_turn(phone, f"[sent {len(images)} screenshot(s)]", out)
            return out
        n = _stash_images(phone, images)
        out = f"📥 Got {n} screenshot{'s' if n > 1 else ''}. Which game is it? Send the link (and your question)."
        _save_turn(phone, f"[sent {len(images)} screenshot(s)]", out)
        return out
    cmd = await _command(rbx, phone, text) if text else None
    if cmd is not None:
        if text.lower().strip() not in ("reset", "/reset", "new chat", "help", "/help", "?", "commands"):
            _save_turn(phone, text, cmd)   # "contacted <link>", "learn: ..." etc. stay in the conversation
        return cmd
    if not enabled():
        return ("The AI scout needs an AI key on the server: GEMINI_API_KEY, GROQ_API_KEY, CEREBRAS_API_KEY, "
                "MISTRAL_API_KEY, GLM_API_KEY (all free), OPENROUTER_API_KEY or ANTHROPIC_API_KEY.")
    images = (_take_pending(phone) + images)[-MAX_IMAGES:]

    ids = await _game_ids(rbx, text)
    for u in _name_matches(text):
        if u not in ids:
            ids.append(u)
    if not ids and images:   # "what do you think?" after sending screenshots for the game we were discussing
        ctx = await _recent_game(rbx, phone)
        if ctx:
            ids.append(ctx)
    blocks = await asyncio.gather(*(_game_block(rbx, u) for u in ids[:5]), return_exceptions=True)
    live = "\n\n".join(b for b in blocks if isinstance(b, str))

    ls = lessons()
    team = _team_examples()
    system = [
        {"type": "text", "text": PERSONA},
        # The knowledge base is large and the same every time: cached, so repeat questions are cheap and fast
        {"type": "text", "text": "<knowledge_base>\n" + _knowledge() + "\n</knowledge_base>",
         "cache_control": {"type": "ephemeral", "ttl": "1h"}},
        {"type": "text", "text": "<lessons_from_the_user>\n"
                                 + ("\n".join(f"{n}. {t}" for n, (_, t) in enumerate(ls, 1)) or "(none yet)")
                                 + "\n</lessons_from_the_user>\n\n<team_scouting_record>\nThe team's real scouting history. Learn its "
                                 "patterns: which sizes, ratios, genres and reasons it calls good or bad, and what "
                                 "got replies and deals. It outranks the general guide when they disagree.\n"
                                 + (team or "(none yet)") + "\n</team_scouting_record>"},
    ]
    taste = await asyncio.to_thread(_taste_for, phone)
    if taste:
        system.append({"type": "text", "text": "<what_this_scout_loves>\nThe person you're talking to wrote this in "
                       "Settings about the games they love and want. Weigh it in every verdict and suggestion "
                       "(it's their taste, not a hard rule; still flag real risks).\n" + taste
                       + "\n</what_this_scout_loves>"})
    mem = _memory_block()
    if mem:
        system.append({"type": "text", "text": "<your_past_analyses>\nNotes you kept on games you analysed before "
                       "(oldest first). Use them when the user refers back to a game or its stats.\n" + mem
                       + "\n</your_past_analyses>"})
    # Screenshots kept only to be filed once you name the game were read already: their numbers are in the history
    fresh = [i for i in images if not i.get("seen")]
    content = []
    for img in fresh:
        content.append({"type": "image", "source": {"type": "base64", "media_type": img["mime"].split(";")[0],
                                                    "data": img["data"]}})
    note = f"(Today is {time.strftime('%Y-%m-%d')}.)"
    body = text or "Here are analytics screenshots. Read them and tell me if this game is worth submitting."
    readings = await _read_screenshots(fresh) if fresh else ""
    if readings:
        body += "\n\n<screenshot_readings>\n" + readings + "\n</screenshot_readings>"
    if live:
        body += "\n\n<live_game_data>\n" + live + "\n</live_game_data>"
    if fresh:
        # One extra line we strip before replying: which analytics page each screenshot is, so it can be filed
        note += ("\nAfter your answer, add one last line exactly like `SECTIONS: overview, retention` with one key per "
                 "screenshot in the order sent, chosen from: overview, acquisition, hourly_revenue, retention, "
                 "creator_rewards, demographics, other.")
    content.append({"type": "text", "text": body + "\n\n" + note})
    history = _history(phone)
    reply = None
    if _has_claude():
        import anthropic
        try:
            easy = _is_easy(text, fresh, live, readings)
            resp = await _client().beta.messages.create(
                model=EASY_MODEL if easy else MODEL,
                max_tokens=2000 if easy else 6000,
                system=system,
                messages=history + [{"role": "user", "content": content}],
                thinking={"type": "adaptive"},
                output_config={"effort": "low" if easy else "medium"},   # thorough but quick enough for a chat reply
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            if resp.stop_reason == "refusal":
                return "I can't help with that one."
            reply = "\n".join(b.text for b in resp.content if b.type == "text").strip() or None
        except anthropic.AuthenticationError:
            print("wa_scout: ANTHROPIC_API_KEY rejected, using the free models")
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            print("wa_scout: Claude unavailable, using the free models:", e)
    if reply is None:
        # Free models: same instructions, knowledge and lessons in one system text
        system_text = "\n\n".join(b["text"] for b in system)
        user_text = body + "\n\n" + note
        flat = _flat_history(history)
        reply = await _call_free(system_text, flat, user_text, fresh)
        if not reply and readings:   # the numbers are already read: any text model can judge them
            reply = await _call_free(system_text, flat, user_text, [])
    if not reply:
        busy = "The AI is busy right now (free limits reached). Try again in a few minutes."
        if readings:   # at least show what was read
            busy = "*What I read from your screenshots:*\n" + readings[:2500] + "\n\n" + busy
        # remember the message anyway (and any stats read), so "so buy?" next still has the context
        _save_turn(phone, (f"[sent {len(fresh)} screenshot(s)] " if fresh else "") + text
                   + (f"\n<screenshot_readings>\n{readings[:4000]}\n</screenshot_readings>" if readings else ""), busy)
        new = [i for i in images if not i.get("saved")]
        if new and ids:   # don't lose the screenshots: file them now, the question can be asked again
            busy += "\n\n" + await _save_analytics(rbx, ids[0], new, [await _classify(i) for i in new])
        elif images:   # keep them for the next try; not read yet = read them again then
            _stash_images(phone, [i for i in images if not i.get("seen")], seen=bool(readings))
            _stash_images(phone, [i for i in images if i.get("seen")], seen=True)
        return busy
    sections = []
    m = _SECTIONS_RE.search(reply)
    if m:
        sections = [s.strip().strip("`*. ").lower() for s in m.group(1).split(",")]
        reply = _SECTIONS_RE.sub("", reply).strip()
    sec_of = {id(i): (sections[n] if n < len(sections) else "") for n, i in enumerate(fresh)}
    new = [(i, sec_of.get(id(i), "")) for i in images if not i.get("saved")]
    if new and ids:
        new = [(i, sec or await _classify(i)) for i, sec in new]
        saved = await _save_analytics(rbx, ids[0], [i for i, _ in new], [s for _, s in new])
        if saved:
            reply += "\n\n" + saved
    elif new:
        _stash_images(phone, [i for i, _ in new], seen=True)   # keep them until you say which game it is
        if fresh:
            reply += "\n\n(Send the game link and I'll save these screenshots to that game on the site.)"
    # WhatsApp formatting: *bold*, not markdown's **bold** or # headings
    reply = re.sub(r"\*\*(.+?)\*\*", r"*\1*", reply)
    reply = re.sub(r"(?m)^#{1,6}\s*(.+)$", r"*\1*", reply)

    # Remember the turn. Images aren't stored, so keep a note that they were sent and what was asked.
    saved_user = (f"[sent {len(fresh)} screenshot(s)] " if fresh else "") + text
    if readings:   # images aren't stored: keep what was read so follow-ups ("so buy?") still have the stats
        saved_user += "\n<screenshot_readings>\n" + readings[:4000] + "\n</screenshot_readings>"
    if live:
        saved_user += "\n<live_game_data>\n" + live[:2500] + "\n</live_game_data>"
    _save_turn(phone, saved_user, reply)
    if readings or ids:
        names = re.findall(r"^\[(.+?)\] universe (\d+)", live, flags=re.M)
        _remember_analysis(phone, ", ".join(f"{n} ({u})" for n, u in names) or ", ".join(map(str, ids)),
                           text, readings, reply)
    return reply[:3900]   # WhatsApp text limit is 4,096
