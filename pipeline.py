"""Outreach Desk: the part of the scouting loop that happens AFTER a game is found.

Find game -> Contact owner -> Get stats -> Submit ticket -> Get paid.

Everything here is a tracker and a copy-paste helper. Nothing in this module sends
Discord messages for you: automating a user account (self-bot) is against Discord's
Terms of Service and gets accounts terminated. Instead the desk tells you WHEN it's
safe to send the next DM (per the RoScouts activity limits), rotates scripts so you
never send the same text twice in a row, and logs what you did.
"""
import contextvars
import json
import random
import time

import config
import db
import scripts

DB = db.DB
DB.executescript("""
CREATE TABLE IF NOT EXISTS outreach(
    universe_id INTEGER PRIMARY KEY,
    owner TEXT DEFAULT '',
    contact TEXT DEFAULT '',
    account TEXT DEFAULT 'main',
    contacted_ts INTEGER,
    replied_ts INTEGER,
    followups INTEGER DEFAULT 0,
    last_followup_ts INTEGER,
    friended INTEGER DEFAULT 0,
    analytics_role INTEGER DEFAULT 0,
    other_studios TEXT DEFAULT '',
    stats TEXT DEFAULT '{}',
    offer TEXT DEFAULT '',
    submissions TEXT DEFAULT '{}',
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS dm_log(id INTEGER PRIMARY KEY AUTOINCREMENT, universe_id INTEGER,
    account TEXT, kind TEXT, variant INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS studios(name TEXT PRIMARY KEY, wants TEXT DEFAULT '');
""")
# Columns added after the first version of the desk
# contacted_by: id of the signed-in user who marked the game contacted (NULL = legacy / Discord bot, visible to all)
for _col in ("intel TEXT DEFAULT ''", "intel_ts INTEGER", "contacted_by INTEGER"):
    try:
        DB.execute(f"ALTER TABLE outreach ADD COLUMN {_col}")
    except Exception:
        pass
# dm_log.user_id: who sent it, so DM pacing and the scoreboard are per person
try:
    DB.execute("ALTER TABLE dm_log ADD COLUMN user_id INTEGER")
except Exception:
    pass
# What each person types in about a game (where they DM the owner, notes, offer...) is theirs alone.
# The old columns on outreach still hold what was typed before accounts existed; only admins see those.
DB.execute("""CREATE TABLE IF NOT EXISTS outreach_private(
    universe_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    owner TEXT DEFAULT '', contact TEXT DEFAULT '', notes TEXT DEFAULT '', offer TEXT DEFAULT '',
    other_studios TEXT DEFAULT '', updated_ts INTEGER,
    PRIMARY KEY(universe_id, user_id))""")
DB.execute("CREATE INDEX IF NOT EXISTS dm_log_user_ts ON dm_log(user_id, account, ts)")
DB.commit()

PRIVATE_FIELDS = ("owner", "contact", "notes", "offer", "other_studios")

# The signed-in person for the current web request (set by web.py). None = background job / Discord bot.
CURRENT_USER: contextvars.ContextVar[dict | None] = contextvars.ContextVar("CURRENT_USER", default=None)


def _me() -> tuple[int | None, bool]:
    u = CURRENT_USER.get()
    if not u:
        return None, True
    return int(u["id"]), (u.get("role") == "admin")


def _dm_scope() -> tuple[str, tuple]:
    """SQL filter for 'DMs I sent' (admins also own the ones logged before accounts existed)."""
    me, admin = _me()
    if me is None:
        return "", ()
    if admin:
        return " AND (user_id=? OR user_id IS NULL)", (me,)
    return " AND user_id=?", (me,)

# ---------------- RoScouts Discord activity guidelines ----------------
# Main: 3-5 min between DMs, suggested 10/day (hard ceiling ~20).
# Alt:  5-10 messages per 12h window.
# Limits come from the Settings page (config.MAIN_DM_CAP etc.).
ACCOUNTS = ("main", "alt")


def account_rule(account: str) -> dict:
    gap = (config.DM_GAP_MIN, max(config.DM_GAP_MIN, config.DM_GAP_MAX))
    if account == "alt":
        return {"window_h": 12, "cap": config.ALT_DM_CAP, "gap_min": gap[0], "gap_max": gap[1]}
    return {"window_h": 24, "cap": config.MAIN_DM_CAP, "gap_min": gap[0], "gap_max": gap[1]}

# What the guide says every ticket needs (studios may ask for more).
STAT_ITEMS = [
    ("benchmarks", "Daily Average Overview Benchmarks (+ snapshots below)"),
    ("revenue", "Hourly Revenue & Creator Rewards"),
    ("acquisitions", "Acquisitions -> Home Recs (full page)"),
    ("demographics", "Demographics"),
    ("retention", "Retention (full page)"),
]
# Which analytics-pack section (analytics.SECTIONS) holds the screenshots for each stat
STAT_SECTION = {"benchmarks": "overview", "revenue": "hourly_revenue", "acquisitions": "acquisition",
                "demographics": "demographics", "retention": "retention"}
_SECTION_STATS = {"overview": "benchmarks", "hourly_revenue": "revenue", "creator_rewards": "revenue",
                  "acquisition": "acquisitions", "demographics": "demographics", "retention": "retention"}


def stat_pics(uid: int) -> dict:
    """{stat_key: [{id, filename}]} from the game's analytics pack (empty if it has none)."""
    out: dict = {}
    try:
        rows = DB.execute("SELECT f.id, f.section, f.filename FROM analytics_files f JOIN analytics_packs p ON p.id=f.pack_id "
                          "WHERE p.universe_id=? ORDER BY f.ts, f.rowid", (int(uid),)).fetchall()
    except Exception:
        return out
    for fid, section, fn in rows:
        k = _SECTION_STATS.get(section)
        if k:
            out.setdefault(k, []).append({"id": fid, "filename": fn})
    return out

DEFAULT_STUDIOS = [
    "Indigo", "Misfits", "Creator Exchange", "Xolbor", "Increates", "Locked In", "Looped", "Nite Studio",
]
# Earlier versions used short names; rename them to the partners' real names (keeps any saved requirements)
for _old, _new in (("INDG", "Indigo"), ("Locked", "Locked In")):
    try:
        if DB.execute("SELECT 1 FROM studios WHERE name=?", (_old,)).fetchone() and \
                not DB.execute("SELECT 1 FROM studios WHERE name=?", (_new,)).fetchone():
            DB.execute("UPDATE studios SET name=? WHERE name=?", (_new, _old))
            DB.commit()
    except Exception:
        pass
DB.executemany("INSERT OR IGNORE INTO studios(name, wants) VALUES(?, '')", [(s,) for s in DEFAULT_STUDIOS])
DB.commit()


# ---------------- helpers ----------------
def _row(uid: int) -> dict:
    cur = DB.execute("SELECT * FROM outreach WHERE universe_id=?", (uid,))
    r = cur.fetchone()
    if not r:
        DB.execute("INSERT INTO outreach(universe_id) VALUES(?)", (uid,))
        DB.commit()
        return _row(uid)
    d = dict(zip([c[0] for c in cur.description], r))
    d["stats"] = json.loads(d["stats"] or "{}")
    d["submissions"] = json.loads(d["submissions"] or "{}")
    d["intel"] = json.loads(d.get("intel") or "{}") if d.get("intel") else {}
    me, admin = _me()
    if me is not None:
        p = DB.execute(f"SELECT {', '.join(PRIVATE_FIELDS)} FROM outreach_private WHERE universe_id=? AND user_id=?",
                       (uid, me)).fetchone()
        if p:
            d.update(zip(PRIVATE_FIELDS, (v or "" for v in p)))
        elif not admin:
            # Someone else's notes stay hidden; the owner's name from the public Roblox lookup is fine
            d.update({k: "" for k in PRIVATE_FIELDS})
            d["owner"] = d["intel"].get("owner") or ""
    return d


def _save_private(uid: int, me: int, fields: dict) -> None:
    """Write this person's own fields for a game (starting from what they see now)."""
    cur = _row(uid)
    vals = {k: str(fields[k] if k in fields else (cur.get(k) or ""))[:2000] for k in PRIVATE_FIELDS}
    DB.execute(f"INSERT OR REPLACE INTO outreach_private(universe_id, user_id, {', '.join(PRIVATE_FIELDS)}, updated_ts) "
               f"VALUES(?, ?, {', '.join('?' * len(PRIVATE_FIELDS))}, ?)",
               (uid, me, *vals.values(), int(time.time())))


def update(uid: int, **fields) -> dict:
    _row(uid)
    allowed = {"owner", "contact", "account", "friended", "analytics_role", "other_studios",
               "offer", "notes", "stats", "submissions"}
    me, _ = _me()
    if me is not None:
        mine = {k: v for k, v in fields.items() if k in PRIVATE_FIELDS}
        if mine:
            _save_private(uid, me, mine)
            DB.commit()
        fields = {k: v for k, v in fields.items() if k not in PRIVATE_FIELDS}
    sets, vals = [], []
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k in ("stats", "submissions"):
            v = json.dumps(v)
        if k in ("friended", "analytics_role"):
            v = 1 if v else 0
        sets.append(f"{k}=?")
        vals.append(v)
    if sets:
        DB.execute(f"UPDATE outreach SET {', '.join(sets)} WHERE universe_id=?", (*vals, uid))
        DB.commit()
    return _row(uid)


def claim(uid: int, user_id: int | None) -> None:
    """Record which user contacted this game, so it only shows in THEIR pipeline."""
    if not user_id:
        return
    _row(uid)
    DB.execute("UPDATE outreach SET contacted_by=? WHERE universe_id=?", (int(user_id), uid))
    DB.commit()
    import cloud_sync
    cloud_sync.push(uid, contacted_by=int(user_id))


_RESET_SQL = ("UPDATE outreach SET contacted_ts=NULL, replied_ts=NULL, followups=0, last_followup_ts=NULL, friended=0,"
              " analytics_role=0, stats='{}', submissions='{}', other_studios='', offer='', notes='', owner='', contact='',"
              " contacted_by=NULL WHERE universe_id=?")


def forget(uid: int, user_id: int | None) -> bool:
    """Remove a game from MY pipeline: wipe its outreach progress and my private notes, and take it off the
    board (status 'declined', so scans don't put it back in the queue). The DM log stays, so the daily
    DM limits still count those messages."""
    uid = int(uid)
    lead = db.get_lead(uid)
    o = _row(uid)
    if lead and lead[3] != "new" and not visible_to(o, user_id):
        return False   # someone else's game
    DB.execute(_RESET_SQL, (uid,))
    if user_id:
        DB.execute("DELETE FROM outreach_private WHERE universe_id=? AND user_id=?", (uid, int(user_id)))
    DB.commit()
    db.set_status(uid, "declined", "Removed from pipeline")
    try:
        import cloud_sync
        cloud_sync.push(uid, contacted_by=None)
    except Exception:
        pass
    return True


def forget_all(user_id: int | None) -> int:
    """'Reset all my games': forget every contacted / in-conversation game that is mine."""
    rows = DB.execute("SELECT universe_id FROM leads WHERE status IN ('contacted','replied','interested')").fetchall()
    n = 0
    for (uid,) in rows:
        if visible_to(_row(uid), user_id) and forget(uid, user_id):
            n += 1
    return n


def visible_to(o: dict, user_id: int | None) -> bool:
    """Contacted games are private to whoever contacted them. Unclaimed ones from before accounts
    existed belong to the admins."""
    owner = o.get("contacted_by")
    if not user_id:
        return True
    if not owner:
        return _me()[1]
    return int(owner) == int(user_id)


def game_info(uid: int) -> dict:
    g = db.get_game_cache(uid) or db.get_game_meta(uid) or {}
    lead = db.get_lead(uid)
    place = g.get("rootPlaceId")
    ccu, visits = g.get("playing"), g.get("visits")
    if ccu is None or visits is None:
        snap = DB.execute("SELECT ccu, visits FROM snapshots WHERE universe_id=? ORDER BY ts DESC LIMIT 1",
                          (uid,)).fetchone()
        if snap:
            ccu, visits = snap
    return {
        "uid": uid,
        "name": g.get("name") or (lead[1] if lead else f"Universe {uid}"),
        "ccu": ccu or 0,
        "visits": visits or 0,
        "created": g.get("created"),
        "genre": g.get("genre_l1") or g.get("genre") or "",
        "creator": (g.get("creator") or {}).get("name") or "",
        "creator_type": (g.get("creator") or {}).get("type") or "",
        "url": f"https://www.roblox.com/games/{place}" if place else f"https://www.roblox.com/games?universeId={uid}",
        "score": lead[2] if lead else 0,
        "status": lead[3] if lead else "new",
    }


# ---------------- DM pacing (advisory only) ----------------
def pacing(account: str = "main") -> dict:
    rule = account_rule(account)
    now = int(time.time())
    since = now - rule["window_h"] * 3600
    scope, args = _dm_scope()
    sent = DB.execute(f"SELECT ts FROM dm_log WHERE account=? AND ts>=?{scope} ORDER BY ts DESC",
                      (account, since, *args)).fetchall()
    used = len(sent)
    last = sent[0][0] if sent else 0
    # Deterministic per-message random gap so the countdown doesn't jump on refresh
    rnd = random.Random(last)
    gap = int(rnd.uniform(rule["gap_min"], rule["gap_max"]) * 60)
    next_ok = max(now, last + gap) if last else now
    if used >= rule["cap"]:
        oldest_in_window = sent[-1][0]
        next_ok = max(next_ok, oldest_in_window + rule["window_h"] * 3600)
    return {
        "account": account,
        "used": used,
        "cap": rule["cap"],
        "window_h": rule["window_h"],
        "last_ts": last,
        "next_ok_ts": next_ok,
        "wait_s": max(0, next_ok - now),
        "can_send": next_ok <= now,
    }


def _next_variant(kind: str, n: int) -> int:
    """Rotate scripts so consecutive DMs never use identical text."""
    scope, args = _dm_scope()
    last = DB.execute(f"SELECT variant FROM dm_log WHERE kind=?{scope} ORDER BY ts DESC LIMIT 1", (kind, *args)).fetchone()
    return ((last[0] if last else -1) + 1) % n


def opener_for(uid: int) -> dict:
    info = game_info(uid)
    o = _row(uid)
    owner = o["owner"] or info["creator"] or "there"
    intel = o.get("intel") or {}
    hook = intel.get("hook") or None
    scope, args = _dm_scope()
    last = DB.execute(f"SELECT variant FROM dm_log WHERE kind='opener'{scope} ORDER BY ts DESC LIMIT 1", args).fetchone()
    v = scripts.next_opener(last[0] if last else None)
    if v in scripts._NEEDS_HOOK and not scripts._hook(hook):
        v = 4 if last and last[0] == 3 else 3   # no game line for this game: stay on the short scripts
    return {"variant": v, "name": scripts.OPENER_NAMES[v],
            "text": scripts.opener(owner, info["name"], hook=hook, variant=v, ccu=info["ccu"])}


def followup_for(uid: int) -> dict:
    info = game_info(uid)
    o = _row(uid)
    owner = o["owner"] or info["creator"] or "there"
    v = _next_variant("followup", len(scripts.FOLLOW_UP_TEMPLATES))
    return {"variant": v, "text": scripts.follow_up(owner, info["name"], variant=v)}


def progress_proof(uid: int) -> str:
    info = game_info(uid)
    return f"Contacted: **{info['name']}**\n{info['url']}"


def log_sent(uid: int, kind: str, variant: int, account: str = "main", owner: str = "", contact: str = "",
             user_id: int | None = None) -> dict:
    """Call this AFTER you sent the DM yourself."""
    now = int(time.time())
    o = _row(uid)
    me, _ = _me()
    DB.execute("INSERT INTO dm_log(id, universe_id, account, kind, variant, ts, user_id) VALUES(?,?,?,?,?,?,?)",
               (db.new_id(), uid, account, kind, variant, now, me if me is not None else user_id))
    if kind == "opener":
        if me is not None:
            DB.execute("UPDATE outreach SET contacted_ts=?, account=? WHERE universe_id=?", (now, account, uid))
            typed = {k: v for k, v in (("owner", owner), ("contact", contact)) if v}
            if typed:
                _save_private(uid, me, typed)
        else:
            DB.execute("UPDATE outreach SET contacted_ts=?, account=?, owner=COALESCE(NULLIF(?, ''), owner), "
                       "contact=COALESCE(NULLIF(?, ''), contact) WHERE universe_id=?",
                       (now, account, owner, contact, uid))
        db.set_status(uid, "contacted")
        claim(uid, user_id)
    elif kind == "followup":
        DB.execute("UPDATE outreach SET followups=?, last_followup_ts=? WHERE universe_id=?",
                   (o["followups"] + 1, now, uid))
    DB.commit()
    return {"proof": progress_proof(uid), "pacing": pacing(account)}


def mark_replied(uid: int) -> None:
    DB.execute("UPDATE outreach SET replied_ts=? WHERE universe_id=?", (int(time.time()), uid))
    DB.commit()
    db.set_status(uid, "replied")


# ---------------- Scoreboard: what is actually getting replies ----------------
ANSWERED = ("replied", "interested", "deal")


def _rate(sent: int, got: int) -> dict:
    return {"sent": sent, "replied": got, "rate": round(got / sent, 3) if sent else None}


def scoreboard() -> dict:
    """Admins see the whole team; everyone else sees only the games they contacted."""
    me, admin = _me()
    mine = me is not None and not admin
    if mine:
        leads = DB.execute("SELECT l.universe_id, l.status FROM leads l JOIN outreach o ON o.universe_id=l.universe_id "
                           "WHERE l.status IN ('contacted','replied','interested','deal') AND o.contacted_by=?", (me,)).fetchall()
    else:
        leads = DB.execute("SELECT universe_id, status FROM leads WHERE status IN ('contacted','replied','interested','deal')").fetchall()
    status = dict(leads)
    contacted = len(leads)
    replied = sum(1 for s in status.values() if s in ANSWERED)
    by_script: dict[int, list[int]] = {}
    by_account: dict[str, list[int]] = {}
    for uid, account, variant in DB.execute("SELECT universe_id, account, variant FROM dm_log WHERE kind='opener'"
                                            + (" AND user_id=?" if mine else ""), (me,) if mine else ()):
        got = 1 if status.get(uid) in ANSWERED else 0
        a = by_script.setdefault(int(variant or 0), [0, 0]); a[0] += 1; a[1] += got
        b = by_account.setdefault(account or "main", [0, 0]); b[0] += 1; b[1] += got
    sizes = {"Under 300 CCU": [0, 0], "300 to 1,000 CCU": [0, 0], "Over 1,000 CCU": [0, 0]}
    for uid, st in status.items():
        ccu = game_info(uid)["ccu"]
        k = "Under 300 CCU" if ccu < 300 else "300 to 1,000 CCU" if ccu <= 1000 else "Over 1,000 CCU"
        sizes[k][0] += 1
        sizes[k][1] += 1 if st in ANSWERED else 0
    times = sorted((r[1] - r[0]) / 3600 for r in DB.execute(
        "SELECT contacted_ts, replied_ts FROM outreach WHERE contacted_ts IS NOT NULL AND replied_ts IS NOT NULL"
        + (" AND contacted_by=?" if mine else ""), (me,) if mine else ()) if r[1] > r[0])
    n, total, cut = db.deal_totals(me if mine else None)
    names = scripts.OPENER_NAMES
    return {
        "contacted": contacted, "replied": replied, "rate": round(replied / contacted, 3) if contacted else None,
        "interested": sum(1 for s in status.values() if s in ("interested", "deal")),
        "deals": n, "deal_value": total, "commission": cut,
        "per_dm": round(cut / contacted, 2) if contacted else None,
        "median_reply_h": round(times[len(times) // 2], 1) if times else None,
        "by_script": [{"name": names[v] if v < len(names) else f"Script {v + 1}", **_rate(*c)} for v, c in sorted(by_script.items())],
        "by_account": [{"name": k, **_rate(*c)} for k, c in sorted(by_account.items())],
        "by_size": [{"name": k, **_rate(*c)} for k, c in sizes.items()],
    }


# ---------------- Board ----------------
def _match_studios(info: dict, studio_rows: list[dict]) -> list[str]:
    """Match the lead to partner studios using configured requirements or size/fit."""
    text = f"{info.get('name', '')} {info.get('genre', '')}".lower()
    matched = []
    for st in studio_rows:
        wants = (st.get("wants") or "").lower().strip()
        if wants:
            kws = [w for w in wants.replace(",", " ").split() if len(w) >= 3]
            if any(k in text for k in kws):
                matched.append(st["name"])
    if matched:
        return matched[:3]
    names = [st["name"] for st in studio_rows]
    # No studio requirement matched: route by the partners' public profiles (deal types, size, formats)
    return [r["name"] for r in _studio_fit(info, names)][:3] or names[:2]


def _studio_fit(info: dict, names: list[str], goal_text: str = "") -> list[dict]:
    import partners
    return partners.rank(info, partners.owner_goal(goal_text), names)


def board(queue_size: int = 15, sort: str = "fit", user_id: int | None = None) -> dict:
    now = int(time.time())
    try:
        import picker
        picker.ensure_trained()
    except Exception:
        picker = None
    studio_rows = studios()
    meta_map = db.get_all_games_meta()
    rows = DB.execute("SELECT universe_id, status, updated_ts FROM leads WHERE status NOT IN ('bad','declined','deal')").fetchall()
    queue, followups, waiting, talking = [], [], [], []
    for uid, status, lead_ts in rows:
        if status == "new" and (db.is_game_rejected(uid) or db.is_dismissed(uid)):
            continue
        o = _row(uid)
        # Contacted / in-conversation games belong to the user who contacted them
        if status != "new" and not visible_to(o, user_id):
            continue
        info = game_info(uid)
        g = db.get_game_cache(uid) or meta_map.get(uid) or {"id": uid, "name": info["name"], "playing": info["ccu"], "visits": info["visits"]}
        # Immediately remove any lead (new or contacted) that has Halloween / Christian / holiday / religious content
        if config.check_blocked(f"{info['name']} {g.get('name') or ''}", g.get("description") or "")[0]:
            db._ban_blocked_uids([uid])
            db.DB.commit()
            continue
        # Uncontacted queue games ("new") that dropped below CCU floor or exceeded MAX_VISITS get auto-removed
        if status == "new":
            import sniper
            if sniper.blocked(g):
                db.DB.execute("DELETE FROM leads WHERE universe_id=? AND status='new'", (uid,))
                db.DB.execute("DELETE FROM games_cache WHERE universe_id=?", (uid,))
                db.DB.commit()
                continue
        ai_sc = info["score"] or 50
        ai_why = []
        if picker is not None:
            try:
                ps = picker.score(g)
                ai_sc = ps.get("ai_score", ai_sc)
                ai_why = ps.get("why") or []
            except Exception:
                pass
        item = {**info, "outreach": o, "ai_score": ai_sc, "ai_why": ai_why, "studios": _match_studios(info, studio_rows),
                "studio_fit": _studio_fit(info, [s["name"] for s in studio_rows],
                                          f"{o.get('notes') or ''} {o.get('offer') or ''}")}
        if status == "new":
            # Drop leads outside Settings limits or blocked by content policy
            min_eff = float(getattr(config, "MIN_EFF", 1.5) or 0.0)
            eff_ok = not min_eff or (info["visits"] > 0 and (info["ccu"] / (info["visits"] / 1000.0)) >= min_eff)
            if info["visits"] and not (config.MIN_VISITS <= info["visits"] <= config.MAX_VISITS
                                       and info["ccu"] >= config.MIN_CCU and eff_ok):
                continue
            if config.check_blocked(info["name"], g.get("description") or "")[0]:
                continue
            queue.append(item)
        elif status == "contacted":
            last = max(o["contacted_ts"] or 0, o["last_followup_ts"] or 0)
            if not last:
                # Contacted before the tracker existed: the lead's last status change is the contact date
                last = lead_ts or 0
                item["legacy"] = True
            item["days_since"] = round((now - last) / 86400, 1) if last else None
            if last and o["followups"] < config.MAX_FOLLOWUPS and now - last >= config.FOLLOWUP_AFTER_DAYS * 86400:
                followups.append(item)
            else:
                waiting.append(item)
        elif status in ("replied", "interested"):
            item["stats_done"] = sum(1 for k, _ in STAT_ITEMS if o["stats"].get(k))
            item["pics"] = stat_pics(uid)
            item["idle_days"] = round((now - (lead_ts or now)) / 86400, 1)
            talking.append(item)
    # Balance deal/ML fit with contact readiness so high-fit ready leads top the queue
    def _rank(x):
        it = x["outreach"]["intel"]
        combined = 0.6 * (x.get("ai_score") or 50) + 0.4 * (x.get("score") or 0)
        contact_boost = 18.0 if it.get("has_discord") else (10.0 if it.get("has_contact") else 0.0)
        return -(combined + contact_boost)
    if sort == "ccu":
        queue.sort(key=lambda x: (-(x.get("ccu") or 0), _rank(x)))
    else:
        queue.sort(key=_rank)
    followups.sort(key=lambda x: -(x.get("days_since") or 0))
    # Not-yet-submitted games first (most stats in hand on top), submitted ones last
    talking.sort(key=lambda x: (bool(x["outreach"]["submissions"]), -x["stats_done"], -(x["idle_days"] or 0)))
    scope, args = _dm_scope()
    today = DB.execute(f"SELECT COUNT(*) FROM dm_log WHERE kind='opener' AND ts>=?{scope}", (now - 86400, *args)).fetchone()[0]
    return {
        "queue": queue[:queue_size],
        "queue_total": len(queue),
        "sort": sort,
        "followups": followups,
        "waiting": waiting,
        "talking": talking,
        "pacing": {a: pacing(a) for a in ACCOUNTS},
        "contacted_24h": today,
        "stats": scoreboard(),
        "ready_total": sum(1 for q in queue if q["outreach"]["intel"].get("has_contact")),
        "prefetch": dict(PREFETCH),
        "stat_items": STAT_ITEMS,
        "studios": studio_rows,
    }


# ---------------- Studios & tickets ----------------
def studios() -> list[dict]:
    return [{"name": n, "wants": w} for n, w in DB.execute("SELECT name, wants FROM studios ORDER BY name")]


def save_studio(name: str, wants: str = "") -> None:
    DB.execute("INSERT OR REPLACE INTO studios(name, wants) VALUES(?,?)", (name.strip(), wants.strip()))
    DB.commit()


def delete_studio(name: str) -> None:
    DB.execute("DELETE FROM studios WHERE name=?", (name,))
    DB.commit()


def ticket(uid: int, studio: str) -> str:
    info = game_info(uid)
    o = _row(uid)
    wants = dict((s["name"], s["wants"]) for s in studios()).get(studio, "")
    lines = [
        f"**Game:** {info['name']}",
        f"**Link:** {info['url']}",
        f"**Current offer / evaluation:** {o['offer'] or 'No current offers'}",
        f"**Public stats:** {info['ccu']:,} CCU | {info['visits']:,} visits",
    ]
    if info["visits"]:
        ratio = f"{info['ccu'] / info['visits'] * 1_000_000:,.0f} CCU per 1M visits"
        age = ""
        try:
            from datetime import datetime, timezone
            d = (datetime.now(timezone.utc) - datetime.fromisoformat(info["created"].replace("Z", "+00:00"))).days
            age = f" | {d} days old"
        except Exception:
            pass
        lines.append(f"**Health:** {ratio}{age}")
    if o["other_studios"]:
        lines.append(f"**Already contacted by:** {o['other_studios']}")
    lines.append(f"**Analytics access:** {'Yes (roled)' if o['analytics_role'] else 'Screenshots from owner'}")
    lines.append("")
    lines.append("**Stats attached:**")
    for k, label in STAT_ITEMS:
        lines.append(f"{'✅' if o['stats'].get(k) else '⬜'} {label}")
    if wants:
        lines.append("")
        lines.append(f"**{studio} extra requirements:** {wants}")
    return "\n".join(lines)


def mark_submitted(uid: int, studio: str, on: bool = True) -> dict:
    o = _row(uid)
    subs = o["submissions"]
    already = studio in subs
    if on:
        if not already:  # keep the first submit date; a re-tick never resets it
            subs[studio] = int(time.time())
    else:
        subs.pop(studio, None)
    out = update(uid, submissions=subs)
    if isinstance(out, dict):
        out["already"] = already
    return out


# ---------------- Background contact prefetch ----------------
# Looks up the owner's contacts for the top of the queue ahead of time, so "Find owner" is
# instant and Focus mode always has a Discord link ready. Public Roblox endpoints only, one
# game at a time with a pause between, so it stays far below any rate limit.
PREFETCH = {"running": False, "done": 0, "last_ts": 0, "current": ""}
PREFETCH_BATCH = 20
PREFETCH_GAP_S = 5.0
PREFETCH_REFRESH_DAYS = 3


def save_intel(uid: int, r: dict) -> dict:
    """Store the parts of a deep analysis that the outreach screens need."""
    c = r.get("contacts") or {}
    ev = r.get("ev") or {}
    ai = r.get("ai") or {}
    intel = {
        "owner": c.get("owner_name"),
        "owner_profile": c.get("owner_profile"),
        "group_url": c.get("group_url"),
        "discord": c.get("discord") or [],
        "discord_tags": c.get("discord_tags") or [],
        "discord_source": c.get("discord_source"),
        "socials": (c.get("socials") or [])[:6],
        "key_devs": (c.get("key_devs") or [])[:5],
        "friend_contacts": (c.get("friend_contacts") or [])[:8],
        "search_hints": (c.get("search_hints") or [])[:8],
        "locators": {k: v for k, v in (c.get("locators") or {}).items()
                     if k in ("disboard_owner", "x_owner", "devforum_profile", "disboard", "google_discord")},
        "score": ev.get("score"), "trend": ev.get("trend"), "decline": ev.get("decline"),
        "reasons": ev.get("reasons") or [], "flags": ev.get("flags") or [],
        "ai": ai.get("reason") or ai.get("summary") or "",
        "hook": ai.get("hook") or "",
        "other_games": [{"name": g.get("name"), "url": g.get("url"), "ccu": g.get("ccu")}
                        for g in (r.get("other_games") or [])[:5]],
    }
    intel["has_discord"] = bool(intel["discord"] or intel["discord_tags"])
    intel["has_contact"] = intel["has_discord"] or bool(intel["socials"])
    _row(uid)
    owner = intel["owner"] or ""
    DB.execute("UPDATE outreach SET intel=?, intel_ts=?, owner=CASE WHEN owner='' THEN ? ELSE owner END WHERE universe_id=?",
               (json.dumps(intel), int(time.time()), owner, uid))
    DB.commit()
    return intel


def _prefetch_targets() -> list[int]:
    """Top AI-fit queued leads lacking contacts or overdue for refresh."""
    now = int(time.time())
    stale_ok = now - PREFETCH_REFRESH_DAYS * 86400
    stale_miss = now - 12 * 3600
    q = board(queue_size=10_000)["queue"]
    q.sort(key=lambda x: -(0.6 * (x.get("ai_score") or 50) + 0.4 * (x.get("score") or 0)))
    targets = []
    for x in q:
        ts = x["outreach"].get("intel_ts") or 0
        has_c = bool((x["outreach"].get("intel") or {}).get("has_contact"))
        if ts < (stale_ok if has_c else stale_miss):
            targets.append(x["uid"])
            if len(targets) >= PREFETCH_BATCH:
                break
    return targets


async def prefetch_once() -> int:
    import asyncio
    import engine
    if PREFETCH["running"]:
        return 0
    PREFETCH["running"] = True
    n = 0
    try:
        for uid in _prefetch_targets():
            PREFETCH["current"] = game_info(uid)["name"]
            try:
                r = await engine.analyze(uid, deep=True)
            except Exception as e:
                print("prefetch error:", uid, e)
                r = None
            if r:
                save_intel(uid, r)
                why = r["ev"].get("decline") or ""
                # Only permanent problems remove a game; size limits just hide it (they change in Settings)
                if why.startswith(("AI:", "Auto-Decline", "Dead game", "Spiked")):
                    engine._drop_from_queue(uid, why)
                n += 1
                PREFETCH["done"] += 1
            await asyncio.sleep(PREFETCH_GAP_S)
    finally:
        PREFETCH["running"] = False
        PREFETCH["current"] = ""
        PREFETCH["last_ts"] = int(time.time())
    return n


async def prefetch_loop(every_s: int = 300) -> None:
    import asyncio
    await asyncio.sleep(10)
    while True:
        try:
            await prefetch_once()
        except Exception as e:
            print("prefetch loop error:", e)
        await asyncio.sleep(every_s)
