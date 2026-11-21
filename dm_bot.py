"""/dmmessage for the EXISTING bot: commands are user-installable so they work in your
personal DMs too. Shared DB with the website (/api/dmbot + DM Bot panel)."""
import asyncio
import json
import time

import discord
from discord import app_commands

import config
import db
import pipeline
import scripts
from engine import rbx, analyze

state = {"online": False, "user": "", "app_id": None, "error": ""}

db.DB.execute("""CREATE TABLE IF NOT EXISTS dmbot_log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER,
    universe_id INTEGER, game TEXT, owner TEXT, kind TEXT, text TEXT, source TEXT, user_name TEXT)""")
db.DB.commit()

_INVALID_NAMES = {"", "[User]", "[Game Name]", "[TITLE UNAVAILABLE]", "[UNKNOWN]", "Unknown", "?"}


def _clean_name(val, uid: int | None = None) -> str:
    s = str(val or "").strip()
    if s in _INVALID_NAMES:
        return ""
    if uid and s in (f"Game {uid}", f"Universe {uid}"):
        return ""
    return s


def log_dm(uid, game, owner, kind, text, source, user_name=""):
    db.DB.execute("INSERT INTO dmbot_log(ts,universe_id,game,owner,kind,text,source,user_name) VALUES(?,?,?,?,?,?,?,?)",
                  (int(time.time()), uid or 0, game or "", owner or "", kind, text, source, user_name))
    db.DB.commit()


def recent_dms(n=30):
    rows = db.DB.execute("SELECT id,ts,universe_id,game,owner,kind,text,source,user_name FROM dmbot_log "
                         "ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    keys = ["id", "ts", "universe_id", "game", "owner", "kind", "text", "source", "user_name"]
    return [dict(zip(keys, r)) for r in rows]


def last_viewed() -> str:
    """Last game opened/clicked on the website (set by web.py)."""
    info = db.get_last_viewed_game()
    if info.get("uid"):
        return f"u:{info['uid']}"
    return info.get("target") or ""


async def build_message(game: str = "", kind: str = "opener", user: str = "", variant: int | None = None) -> dict:
    """Shared generator used by the bot AND the website."""
    lv = db.get_last_viewed_game()
    explicit_game = (game or "").strip()
    target = explicit_game or lv.get("target") or (f"u:{lv['uid']}" if lv.get("uid") else "")

    uid, r = None, None
    if not explicit_game and lv.get("uid"):
        uid = int(lv["uid"])
    elif target:
        uid = await rbx.universe_from_input(target)
        if not uid and not explicit_game and lv.get("uid"):
            uid = int(lv["uid"])

    if uid:
        r = await analyze(uid, deep=True)

    g = (r or {}).get("game") or {}
    meta = (db.get_game_meta(uid) or db.get_game_cache(uid) or {}) if uid else {}
    p_info = pipeline.game_info(uid) if uid else {}
    outreach_owner = ""
    outreach_intel = {}
    if uid:
        orow = db.DB.execute("SELECT owner, intel FROM outreach WHERE universe_id=?", (uid,)).fetchone()
        if orow:
            outreach_owner = orow[0] or ""
            if orow[1]:
                try:
                    outreach_intel = json.loads(orow[1]) or {}
                except Exception:
                    outreach_intel = {}

    lv_match = lv if (uid and lv.get("uid") == uid) else ({} if explicit_game else lv)
    lead = db.get_lead(uid) if uid else None

    name = (
        _clean_name(g.get("name"), uid)
        or _clean_name(meta.get("name"), uid)
        or _clean_name(p_info.get("name"), uid)
        or _clean_name(lv_match.get("name"), uid)
        or _clean_name(lead[1] if lead else "", uid)
        or "[Game Name]"
    )

    creator_dict = g.get("creator") or meta.get("creator") or {}
    creator_type = creator_dict.get("type") or p_info.get("creator_type") or ""
    creator_id = creator_dict.get("id")
    creator_name = _clean_name(creator_dict.get("name") or p_info.get("creator"), uid)
    group_name = creator_name if creator_type == "Group" else ""

    lv_owner = _clean_name(lv_match.get("owner"), uid)
    if creator_type == "Group" and lv_owner == group_name:
        lv_owner = ""

    owner = (
        _clean_name(user)
        or _clean_name(((r or {}).get("contacts") or {}).get("owner_name"))
        or _clean_name(outreach_owner)
        or _clean_name(outreach_intel.get("owner"))
        or lv_owner
    )

    if creator_type == "Group" and creator_id and (not owner or owner == group_name):
        grp = await rbx.group(int(creator_id))
        if grp and isinstance(grp.get("owner"), dict):
            grp_owner = _clean_name(grp["owner"].get("username") or grp["owner"].get("displayName"))
            if grp_owner:
                owner = grp_owner

    if not owner:
        owner = creator_name or _clean_name(lv_match.get("owner"), uid) or "there"

    place = (
        g.get("rootPlaceId")
        or meta.get("rootPlaceId")
        or meta.get("placeId")
        or lv_match.get("place_id")
    )
    ccu = (
        g.get("playing")
        or meta.get("playing")
        or meta.get("ccu")
        or p_info.get("ccu")
        or lv_match.get("ccu")
    )

    chosen_variant = int(variant or 0)
    if kind == "stats":
        chosen_variant = chosen_variant % len(scripts.INTERESTED_TEMPLATES)
        text = scripts.stats_request(variant=chosen_variant)
    elif kind == "follow":
        chosen_variant = chosen_variant % len(scripts.FOLLOW_UP_TEMPLATES)
        text = scripts.follow_up(owner, name, variant=chosen_variant)
    else:
        hook = ((r or {}).get("ai") or {}).get("hook") if isinstance((r or {}).get("ai"), dict) else None
        chosen_variant = chosen_variant % len(scripts.OPENER_TEMPLATES)
        text = scripts.opener(owner, name, hook=hook, variant=chosen_variant, ccu=ccu)

    if uid:
        db.set_last_viewed_game(
            uid,
            game=g or meta,
            name="" if name == "[Game Name]" else name,
            owner="" if owner in ("there", group_name) else owner,
            place_id=place,
            ccu=ccu,
        )
    if uid and r and not lead:
        db.upsert_lead(uid, name, (r.get("ev") or {}).get("score", 50))
    if uid and r and db.get_lead(uid):
        pipeline.save_intel(uid, r)

    return {"uid": uid, "game": name, "owner": owner, "kind": kind, "text": text,
            "place": place, "ccu": ccu, "variant": chosen_variant}


class DMView(discord.ui.View):
    def __init__(self, m: dict):
        super().__init__(timeout=900)
        self.m = m
        uid = m.get("uid") or 0
        kind = m.get("kind") or "opener"
        var = m.get("variant") or 0
        self.again.custom_id = f"dm:again:{uid}:{kind}:{var}"
        self.contacted.custom_id = f"dm:contacted:{uid}"
        if not m.get("uid"):
            self.contacted.disabled = True
        if m.get("place"):
            self.add_item(discord.ui.Button(label="Game", url=f"https://www.roblox.com/games/{m['place']}"))

    @discord.ui.button(label="🔄 New variation", style=discord.ButtonStyle.primary)
    async def again(self, i: discord.Interaction, _):
        await i.response.defer()
        target = f"u:{self.m['uid']}" if self.m.get("uid") else str(self.m.get("game") or "")
        owner_arg = "" if self.m.get("owner") in ("[User]", "there", "") else self.m["owner"]
        next_var = (self.m.get("variant") or 0) + 1
        m = await build_message(target, self.m["kind"], owner_arg, variant=next_var)
        log_dm(m["uid"], m["game"], m["owner"], m["kind"], m["text"], "dm-bot", str(i.user))
        self.m = m
        await i.edit_original_response(embed=fmt(m), view=self)

    @discord.ui.button(label="✅ Mark contacted", style=discord.ButtonStyle.success)
    async def contacted(self, i: discord.Interaction, _):
        db.set_status(self.m["uid"], "contacted", f"DM sent via DM bot by {i.user}")
        await i.response.send_message(f"Lead **{self.m['game']}** → contacted (synced to the website).", ephemeral=True)


def fmt(m: dict) -> discord.Embed:
    e = discord.Embed(title=f"📨 {m['game']}", color=0x5865F2,
                      url=f"https://www.roblox.com/games/{m['place']}" if m.get("place") else None,
                      description=f"```\n{m['text'][:3900]}\n```")
    e.add_field(name="To", value=m["owner"])
    e.add_field(name="Type", value=m["kind"])
    e.set_footer(text="Only you can see this · tap the code block to copy")
    return e


def register(tree, client):
    """Attach DM commands to the main bot's command tree."""
    state['_client'] = client
    for cmd in (dmmessage, dmhistory):
        tree.add_command(cmd)


_AI = app_commands.allowed_installs(guilds=True, users=True)
_AC = app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)


@_AC
@_AI
@app_commands.command(name="dmmessage", description="Get a ready-to-paste outreach DM for a Roblox game")
@app_commands.describe(game="Roblox game link/ID — leave empty to use the last game you viewed on the website", user="Override the owner's name",
                       kind="Which message")
@app_commands.choices(kind=[app_commands.Choice(name="Opener", value="opener"),
                            app_commands.Choice(name="Stats request (they're interested)", value="stats"),
                            app_commands.Choice(name="Follow-up (no reply)", value="follow")])
async def dmmessage(i: discord.Interaction, game: str = "", kind: app_commands.Choice[str] | None = None,
                    user: str = ""):
    await i.response.defer(thinking=True, ephemeral=True)
    try:
        m = await build_message(game, kind.value if kind else "opener", user)
    except Exception as e:
        return await i.followup.send(f"Couldn't build the message: {e}", ephemeral=True)
    log_dm(m["uid"], m["game"], m["owner"], m["kind"], m["text"], "dm-bot", str(i.user))
    await i.followup.send(embed=fmt(m), view=DMView(m), ephemeral=True)


@_AC
@_AI
@app_commands.command(name="dmhistory", description="Your last generated DMs (same list as the website)")
async def dmhistory(i: discord.Interaction):
    rows = recent_dms(10)
    if not rows:
        return await i.response.send_message("No DMs generated yet.", ephemeral=True)
    txt = "\n".join(f"`#{r['id']}` **{r['game']}** → {r['owner']} · {r['kind']} · <t:{r['ts']}:R>" for r in rows)
    await i.response.send_message(txt[:2000], ephemeral=True)


def on_ready(client):
    state.update(online=True, user=str(client.user), app_id=client.application_id, error="")
    print(f"📨 /dmmessage ready — add the bot to your account for DMs: {invite_url()}")


def invite_url() -> str:
    if not state["app_id"]:
        return ""
    return f"https://discord.com/oauth2/authorize?client_id={state['app_id']}&integration_type=1&scope=applications.commands"


