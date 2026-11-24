"""Owner analytics packs: upload the screenshots a game owner sends you on the website,
then post the whole pack to a partner studio with /analytics in Discord.

Storage: metadata in scout.db, files on disk in analytics_uploads/<pack_id>/ (git-ignored)."""
import os
import re
import time

import discord
from discord import app_commands

import db

UPLOAD_DIR = "/tmp/analytics_uploads" if os.environ.get("VERCEL") else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "analytics_uploads"
)

# Order = the order the owner is asked for them, and the order they are posted to the studio.
SECTIONS = [
    ("overview", "Overview Benchmarks", "Daily, not 7-day. Full page, including the snapshots under benchmarks."),
    ("acquisition", "Acquisition", "Overall and Home Recommendations, full page."),
    ("hourly_revenue", "Hourly Revenue", ""),
    ("retention", "Retention", "Full page."),
    ("creator_rewards", "Creator Rewards", ""),
    ("demographics", "Demographics", ""),
]
SECTION_KEYS = [s[0] for s in SECTIONS]
SECTION_LABEL = {k: l for k, l, _ in SECTIONS}

OWNER_REQUEST = (
    "Could you send me these from your Creator Dashboard analytics? Screenshots are perfect:\n\n"
    "Overview Benchmarks (Daily, not 7 day) (Full page, including snapshots under benchmarks)\n"
    "• Acquisitions -> Overall & Home Recommendations (Full page)\n"
    "• Hourly Revenue\n"
    "• Retention (Full page)\n"
    "• Creator Rewards\n"
    "• Demographics\n\n"
    "Could you also let me know if you currently have any offers from other studios, "
    "just so we can present a competitive counter offer?"
)

PARTNERS = ["Misfits", "Indigo", "Increates", "Xolbor", "Locked In", "Creator Exchange", "Looped", "Nite Studio"]

# Discord rejects messages over the channel's upload limit (10 MB without boosts), max 10 files each.
MSG_BYTES = 9_500_000
MSG_FILES = 10

db.DB.executescript("""
CREATE TABLE IF NOT EXISTS analytics_packs(id INTEGER PRIMARY KEY AUTOINCREMENT, universe_id INTEGER,
    name TEXT, place_id INTEGER, offers TEXT DEFAULT '', notes TEXT DEFAULT '', created_ts INTEGER, updated_ts INTEGER);
CREATE TABLE IF NOT EXISTS analytics_files(id INTEGER PRIMARY KEY AUTOINCREMENT, pack_id INTEGER, section TEXT,
    filename TEXT, path TEXT, size INTEGER, ts INTEGER);
CREATE INDEX IF NOT EXISTS analytics_files_pack ON analytics_files(pack_id);
""")
db.DB.commit()


# ---------------- storage ----------------
def _pack_row(r) -> dict:
    keys = ["id", "universe_id", "name", "place_id", "offers", "notes", "created_ts", "updated_ts"]
    return dict(zip(keys, r))


def list_packs() -> list[dict]:
    rows = db.DB.execute("SELECT id,universe_id,name,place_id,offers,notes,created_ts,updated_ts "
                         "FROM analytics_packs ORDER BY updated_ts DESC").fetchall()
    out = []
    for r in rows:
        p = _pack_row(r)
        secs = {s for (s,) in db.DB.execute("SELECT DISTINCT section FROM analytics_files WHERE pack_id=?", (p["id"],))}
        p["sections_done"] = [k for k in SECTION_KEYS if k in secs]
        p["files"] = db.DB.execute("SELECT COUNT(*) FROM analytics_files WHERE pack_id=?", (p["id"],)).fetchone()[0]
        out.append(p)
    return out


def get_pack(pack_id: int) -> dict | None:
    r = db.DB.execute("SELECT id,universe_id,name,place_id,offers,notes,created_ts,updated_ts "
                      "FROM analytics_packs WHERE id=?", (pack_id,)).fetchone()
    if not r:
        return None
    p = _pack_row(r)
    files = db.DB.execute("SELECT id,section,filename,size,ts FROM analytics_files WHERE pack_id=? ORDER BY id",
                          (pack_id,)).fetchall()
    p["files"] = [dict(zip(["id", "section", "filename", "size", "ts"], f)) for f in files]
    return p


def find_pack(text: str) -> dict | None:
    """Match a pack by id, universe id, Roblox link, or (partial) name."""
    t = (text or "").strip()
    if not t:
        r = db.DB.execute("SELECT id FROM analytics_packs ORDER BY updated_ts DESC LIMIT 1").fetchone()
        return get_pack(r[0]) if r else None
    if t.startswith("#") and t[1:].isdigit():
        return get_pack(int(t[1:]))
    if t.isdigit():
        r = db.DB.execute("SELECT id FROM analytics_packs WHERE id=? OR universe_id=? OR place_id=? "
                          "ORDER BY (id=?) DESC LIMIT 1", (int(t), int(t), int(t), int(t))).fetchone()
        return get_pack(r[0]) if r else None
    m = re.search(r"games/(\d+)", t)
    if m:
        r = db.DB.execute("SELECT id FROM analytics_packs WHERE place_id=?", (int(m.group(1)),)).fetchone()
        if r:
            return get_pack(r[0])
    r = db.DB.execute("SELECT id FROM analytics_packs WHERE lower(name)=lower(?)", (t,)).fetchone() or \
        db.DB.execute("SELECT id FROM analytics_packs WHERE name LIKE ? ORDER BY updated_ts DESC LIMIT 1",
                      (f"%{t}%",)).fetchone()
    return get_pack(r[0]) if r else None


async def create_pack(text: str, rbx) -> dict:
    """Create (or return the existing) pack for a Roblox link / id / plain game name."""
    text = (text or "").strip()
    uid = name = place = None
    try:
        uid = await rbx.universe_from_input(text)
    except Exception:
        uid = None
    if uid:
        existing = db.DB.execute("SELECT id FROM analytics_packs WHERE universe_id=?", (uid,)).fetchone()
        if existing:
            return get_pack(existing[0])
        try:
            g = (await rbx.games([uid]) or [{}])[0]
            name, place = g.get("name"), g.get("rootPlaceId")
        except Exception:
            pass
        meta = db.get_game_meta(uid) or {}
        name = name or meta.get("name")
        place = place or meta.get("rootPlaceId")
    if not uid:
        existing = db.DB.execute("SELECT id FROM analytics_packs WHERE lower(name)=lower(?)", (text,)).fetchone()
        if existing:
            return get_pack(existing[0])
    now = int(time.time())
    pid = _new_id()   # ids two copies of the site can't both pick (packs sync through Turso)
    db.DB.execute("INSERT INTO analytics_packs(id,universe_id,name,place_id,offers,notes,created_ts,updated_ts) "
                  "VALUES(?,?,?,?,?,?,?,?)", (pid, uid, name or text or f"Game {uid}", place, "", "", now, now))
    db.DB.commit()
    return get_pack(pid)


def pack_for_universe(uid: int, name: str, place_id: int | None = None) -> dict:
    """The game's pack, created if it doesn't exist yet (used by the WhatsApp scout)."""
    row = db.DB.execute("SELECT id FROM analytics_packs WHERE universe_id=?", (uid,)).fetchone()
    if row:
        return get_pack(row[0])
    now, pid = int(time.time()), _new_id()
    db.DB.execute("INSERT INTO analytics_packs(id,universe_id,name,place_id,offers,notes,created_ts,updated_ts) "
                  "VALUES(?,?,?,?,?,?,?,?)", (pid, uid, name, place_id, "", "", now, now))
    db.DB.commit()
    return get_pack(pid)


def update_pack(pack_id: int, **fields) -> dict | None:
    allowed = {k: str(v) for k, v in fields.items() if k in ("name", "offers", "notes") and v is not None}
    if allowed:
        sets = ",".join(f"{k}=?" for k in allowed)
        db.DB.execute(f"UPDATE analytics_packs SET {sets}, updated_ts=? WHERE id=?",
                      (*allowed.values(), int(time.time()), pack_id))
        db.DB.commit()
    return get_pack(pack_id)


def delete_pack(pack_id: int):
    for fid, path in db.DB.execute("SELECT id, path FROM analytics_files WHERE pack_id=?", (pack_id,)).fetchall():
        _rm(path)
        _blob_delete(fid)
    db.DB.execute("DELETE FROM analytics_files WHERE pack_id=?", (pack_id,))
    db.DB.execute("DELETE FROM analytics_packs WHERE id=?", (pack_id,))
    db.DB.commit()


def _safe_name(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(name or "file"))[-80:]
    return base or "file"


def add_file(pack_id: int, section: str, filename: str, data: bytes) -> dict:
    if section not in SECTION_KEYS:
        raise ValueError(f"Unknown section {section}")
    if not get_pack(pack_id):
        raise ValueError("Pack not found")
    now = int(time.time())
    fid = _new_id()
    path = _local_path(pack_id, fid, filename)
    with open(path, "wb") as f:
        f.write(data)
    _blob_put(fid, data)   # the file itself lives in Turso, so every copy of the site can show it
    db.DB.execute("INSERT INTO analytics_files(id,pack_id,section,filename,path,size,ts) VALUES(?,?,?,?,?,?,?)",
                  (fid, pack_id, section, filename, path, len(data), now))
    db.DB.execute("UPDATE analytics_packs SET updated_ts=? WHERE id=?", (now, pack_id))
    db.DB.commit()
    return {"id": fid, "section": section, "filename": filename, "size": len(data), "ts": now}


def file_path(file_id: int) -> tuple[str, str] | None:
    r = db.DB.execute("SELECT pack_id, filename FROM analytics_files WHERE id=?", (file_id,)).fetchone()
    if not r:
        return None
    path = _local_path(r[0], file_id, r[1])
    if not os.path.exists(path):   # uploaded on another copy of the site (or this one restarted)
        data = _blob_get(file_id)
        if data is None:
            return None
        with open(path, "wb") as f:
            f.write(data)
    return path, r[1]


def delete_file(file_id: int):
    r = db.DB.execute("SELECT pack_id, filename FROM analytics_files WHERE id=?", (file_id,)).fetchone()
    if r:
        _rm(_local_path(r[0], file_id, r[1]))
    _blob_delete(file_id)
    db.DB.execute("DELETE FROM analytics_files WHERE id=?", (file_id,))
    db.DB.commit()


# ---------------- file bytes in Turso (when configured) ----------------
def _new_id() -> int:
    import shared
    return shared.new_id()


def _local_path(pack_id: int, fid: int, filename: str) -> str:
    folder = os.path.join(UPLOAD_DIR, str(pack_id))
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"{fid}_{_safe_name(filename)}")


def _turso():
    import cloud_db
    t = cloud_db.connect()
    if t:
        t.execute("CREATE TABLE IF NOT EXISTS analytics_blob(file_id INTEGER PRIMARY KEY, data BLOB NOT NULL)")
    return t


def _blob_put(fid: int, data: bytes) -> None:
    try:
        t = _turso()
        if t:
            t.execute("INSERT OR REPLACE INTO analytics_blob(file_id, data) VALUES(?, ?)", (fid, data))
    except Exception as e:
        print("analytics: file not saved to Turso:", e)


def _blob_get(fid: int) -> bytes | None:
    try:
        t = _turso()
        row = t.execute("SELECT data FROM analytics_blob WHERE file_id = ?", (fid,)).fetchone() if t else None
        return row[0] if row else None
    except Exception as e:
        print("analytics: file not loaded from Turso:", e)
        return None


def _blob_delete(fid: int) -> None:
    try:
        t = _turso()
        if t:
            t.execute("DELETE FROM analytics_blob WHERE file_id = ?", (fid,))
    except Exception:
        pass


def _rm(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


# ---------------- Discord: /analytics ----------------
def _game_url(p: dict) -> str | None:
    return f"https://www.roblox.com/games/{p['place_id']}" if p.get("place_id") else None


def _header_embed(p: dict, studio: str, note: str) -> discord.Embed:
    title = f"📊 {p['name']} — Analytics"
    e = discord.Embed(title=title[:256], url=_game_url(p), color=0x6366F1)
    if studio:
        e.description = f"Submitted to **{studio}**"
    try:
        meta = (db.get_game_meta(p["universe_id"]) or db.get_game_cache(p["universe_id"]) or {}) if p.get("universe_id") else {}
        if meta.get("playing") is not None:
            e.add_field(name="CCU", value=f"{int(meta['playing']):,}")
        if meta.get("visits") is not None:
            e.add_field(name="Visits", value=f"{int(meta['visits']):,}")
    except Exception:
        pass
    done = {f["section"] for f in p["files"]}
    e.add_field(name="Included", value="\n".join(
        f"{'✅' if k in done else '❌'} {SECTION_LABEL[k]}" for k in SECTION_KEYS), inline=False)
    e.add_field(name="Competing offers", value=(p.get("offers") or "None mentioned")[:1024], inline=False)
    if p.get("notes"):
        e.add_field(name="Notes", value=p["notes"][:1024], inline=False)
    if note:
        e.add_field(name="Message", value=note[:1024], inline=False)
    return e


def _batches(files: list[dict]):
    """Group a section's files into Discord-sized messages."""
    batch, size = [], 0
    for f in files:
        fp = file_path(f["id"])
        if not fp:
            continue
        s = os.path.getsize(fp[0])
        if batch and (len(batch) >= MSG_FILES or size + s > MSG_BYTES):
            yield batch
            batch, size = [], 0
        batch.append((fp[0], fp[1]))
        size += s
    if batch:
        yield batch


async def pack_autocomplete(i: discord.Interaction, current: str):
    cur = (current or "").lower()
    out = []
    for p in list_packs():
        label = f"{p['name']} ({len(p['sections_done'])}/{len(SECTION_KEYS)})"
        if not cur or cur in p["name"].lower():
            out.append(app_commands.Choice(name=label[:100], value=f"#{p['id']}"))
        if len(out) >= 25:
            break
    return out


@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.command(name="analytics", description="Post a game's uploaded owner analytics here (for a partner studio)")
@app_commands.describe(game="The game you uploaded analytics for on the website (empty = latest)",
                       studio="Which partner this is for (shown in the header)",
                       note="Optional message to put in the header")
@app_commands.choices(studio=[app_commands.Choice(name=s, value=s) for s in PARTNERS])
@app_commands.autocomplete(game=pack_autocomplete)
async def analytics_cmd(i: discord.Interaction, game: str = "", studio: app_commands.Choice[str] | None = None,
                        note: str = ""):
    p = find_pack(game)
    if not p:
        return await i.response.send_message(
            "No analytics found for that game. Upload them on the website first (Analytics page).", ephemeral=True)
    if not p["files"]:
        return await i.response.send_message(f"**{p['name']}** has no files uploaded yet.", ephemeral=True)

    await i.response.send_message(embed=_header_embed(p, studio.value if studio else "", note))
    failed = []
    for key in SECTION_KEYS:
        files = [f for f in p["files"] if f["section"] == key]
        for n, batch in enumerate(_batches(files)):
            label = f"**{SECTION_LABEL[key]}**" + (" (cont.)" if n else "")
            try:
                await i.followup.send(content=label, files=[discord.File(path, filename=_safe_name(fn))
                                                            for path, fn in batch])
            except discord.HTTPException as e:
                failed.append(f"{SECTION_LABEL[key]}: {e.text or e}")
    missing = [SECTION_LABEL[k] for k in SECTION_KEYS if not any(f["section"] == k for f in p["files"])]
    tail = []
    if missing:
        tail.append("Not uploaded: " + ", ".join(missing))
    if failed:
        tail.append("Failed to send: " + "; ".join(failed))
    if tail:
        await i.followup.send("\n".join(tail)[:2000], ephemeral=True)


@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.command(name="sendgame", description="Send every analytics screenshot saved for a game (no embed)")
@app_commands.describe(game="Game name, Roblox link or id (pick from the list)")
@app_commands.autocomplete(game=pack_autocomplete)
async def sendgame_cmd(i: discord.Interaction, game: str):
    p = find_pack(game)
    if not p or not p["files"]:
        return await i.response.send_message(
            "No analytics saved for that game yet. Upload them on the site (Analytics page) "
            "or DM me the screenshots with the game link.", ephemeral=True)
    await i.response.defer(thinking=True)
    url = _game_url(p)
    head = f"**{p['name']}**" + (f" <{url}>" if url else "")   # <link> = no link preview
    first, failed = True, []
    for key in SECTION_KEYS:
        files = [f for f in p["files"] if f["section"] == key]
        for batch in _batches(files):
            label = f"{head}\n{SECTION_LABEL[key]}" if first else SECTION_LABEL[key]
            try:
                await i.followup.send(content=label, suppress_embeds=True,
                                      files=[discord.File(path, filename=_safe_name(fn)) for path, fn in batch])
                first = False
            except discord.HTTPException as e:
                failed.append(f"{SECTION_LABEL[key]}: {e.text or e}")
    if first:
        await i.followup.send(f"Couldn't send any files for **{p['name']}**." +
                              (" " + "; ".join(failed) if failed else ""), ephemeral=True)
    elif failed:
        await i.followup.send(("Failed to send: " + "; ".join(failed))[:2000], ephemeral=True)


def register(tree):
    tree.add_command(analytics_cmd)
    tree.add_command(sendgame_cmd)
