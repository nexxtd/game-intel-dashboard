import asyncio
import discord
from discord import app_commands
from discord.ext import tasks

import config
import db
import ai
import picker
import pipeline
import scripts
import sniper
import engine
import web
from engine import rbx, analyze, dm_text, run_scan

intents = discord.Intents.default()
intents.message_content = True   # needed to read questions in #ask-the-bot (enabled in the Developer Portal)
intents.members = True           # Verified role sync with linked site accounts (enabled in the Developer Portal)
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)

import discord_ai
discord_ai.register(client, rbx)   # the AI scout answers DMs and #ask-the-bot threads (same brain as the WhatsApp bot)

import dm_bot
dm_bot.register(tree, client)

import discord_hub   # #welcome account link + Verified role, #scout-snipe personal alert threads
import analytics
analytics.register(tree)


# ---------------- Embed Builder ----------------
def build_embed(r: dict) -> discord.Embed:
    g = r.get("game") or {}
    ev = r.get("ev") or {}
    c = r.get("contacts") or {}
    rv = r.get("ai") or {}
    place = g.get("rootPlaceId")

    is_declined = bool(ev.get("decline"))
    color = 0xE74C3C if is_declined else (0x2ECC71 if (ev.get("score") or 0) >= 60 else 0xF1C40F)
    
    desc = (f"❌ **AUTO-DECLINE:** {ev.get('decline')}") if is_declined else (
        f"**Score: {ev.get('score', 0)}/100** · {ev.get('kind', 'game').upper()} ({ev.get('age', 0)} days old)"
    )

    e = discord.Embed(
        title=f"{g.get('name', 'Unknown Game')}",
        url=f"https://www.roblox.com/games/{place}" if place else "https://www.roblox.com",
        color=color,
        description=desc
    )

    e.add_field(name="CCU", value=f"{ev.get('ccu', 0):,}")
    e.add_field(name="Visits", value=f"{ev.get('visits', 0):,}")
    e.add_field(name="Efficiency", value=f"{ev.get('efficiency', ev.get('ratio', 0)):.1f}")
    e.add_field(name="Trend", value=ev.get("trend", "unknown"))
    e.add_field(name="Gamepasses", value=str(ev.get("passes")) if ev.get("passes") is not None else "?")
    e.add_field(name="Like ratio", value=f"{ev['like']:.0%}" if ev.get("like") else "?")

    if ev.get("reasons"):
        e.add_field(name="Why good", value="\n".join(ev["reasons"]), inline=False)
    if ev.get("flags"):
        e.add_field(name="Red flags", value="\n".join(ev["flags"]), inline=False)

    if rv and rv.get("reason"):
        verdict = rv.get("verdict", "review").upper()
        e.add_field(name=f"🤖 AI Scout: {verdict}", value=str(rv.get("reason"))[:1000], inline=False)

    if c:
        owner_name = c.get("owner_name") or g.get("creator", {}).get("name") or "Owner"
        lines = [f"👤 Owner: **{owner_name}**" + (f" — [profile]({c['owner_profile']})" if c.get("owner_profile") else "")]
        if c.get("group_url"):
            lines.append(f"🏢 [Group Page]({c['group_url']}) (join & ask other devs)")
        if c.get("discord"):
            src_note = f" *(via {c['discord_source']})*" if c.get("discord_source") else ""
            lines += [f"💬 Discord: {d}{src_note}" for d in c["discord"][:3]]
        else:
            checked_notes = []
            if c.get("other_group_games_checked"):
                checked_notes.append(f"{c['other_group_games_checked']} group games")
            if c.get("other_user_games_checked"):
                checked_notes.append(f"{c['other_user_games_checked']} user games")
            extra = f" (checked {', '.join(checked_notes)})" if checked_notes else ""
            lines.append(f"💬 Discord: not public{extra} → try dashboard.roscouts.com contact")
        if c.get("socials"):
            lines += [f"🔗 {s}" for s in c["socials"][:3]]
        if c.get("search_hints"):
            lines.append("🔎 Search on Discord/X: `" + "`, `".join(c["search_hints"][:5]) + "`")
        e.add_field(name="Contact Options", value="\n".join(lines)[:1024], inline=False)

    view_tag = r.get("view") or ""
    creator_name = g.get("creator", {}).get("name", "Unknown")
    e.set_footer(text=f"{view_tag} • universe {g.get('id', 0)} • by {creator_name}")
    return e


def lead_view(uid: int):
    v = discord.ui.View(timeout=None)
    for label, cid, style in [("📨 DM script", "dm", discord.ButtonStyle.primary),
                              ("👍 Good pick", "good", discord.ButtonStyle.success),
                              ("👎 Bad pick", "bad", discord.ButtonStyle.danger),
                              ("✅ Contacted", "contacted", discord.ButtonStyle.secondary),
                              ("💬 Replied", "replied", discord.ButtonStyle.secondary),
                              ("🤝 Interested", "interested", discord.ButtonStyle.success),
                              ("⏭️ Skip", "skip", discord.ButtonStyle.secondary)]:
        v.add_item(discord.ui.Button(label=label, custom_id=f"lead:{cid}:{uid}", style=style))
    return v


# ---------------- slash commands ----------------
@tree.command(description="Analyze a Roblox game (link or place id)")
async def scout(i: discord.Interaction, game: str):
    await i.response.defer(thinking=True)
    uid = await rbx.universe_from_input(game)
    if not uid:
        return await i.followup.send("Couldn't resolve that Roblox game. Check link or ID.")
    r = await analyze(uid, deep=True, force=True)
    if not r:
        return await i.followup.send("Game not found or Roblox API temporarily unavailable.")
    if not r["ev"]["decline"]:
        db.upsert_lead(uid, r["game"]["name"], r["ev"]["score"])
    await i.followup.send(embed=build_embed(r), view=lead_view(uid))


@tree.command(description="🔍 Legal Discord Finder: find owner Discord from Roblox link, ID, or user")
async def find_discord(i: discord.Interaction, query: str):
    await i.response.defer(thinking=True)
    contacts = await rbx.find_discord_contacts(query)
    if not contacts or contacts.get("target_type") == "unknown":
        return await i.followup.send(f"❌ Couldn't resolve `{query}` to a valid Roblox game, group, or user.")

    t_name = contacts.get("name", "Unknown")
    t_type = contacts.get("target_type", "Target").capitalize()
    discords = contacts.get("discord_links", [])
    tags = contacts.get("discord_tags", [])
    key_devs = contacts.get("key_devs", [])
    locators = contacts.get("locators", {})
    owner = contacts.get("owner") or {}
    group = contacts.get("group") or {}

    embed = discord.Embed(
        title=f"🔍 Discord Finder: {t_name}",
        url=contacts.get("url") or (contacts.get("game") or {}).get("url") or "https://www.roblox.com",
        color=0x2ECC71 if (discords or tags) else 0x3498DB,
        description=f"**Target Type:** {t_type} · 100% Legal & TOS-Compliant Contact Discovery"
    )
    if contacts.get("thumbnail"):
        embed.set_thumbnail(url=contacts["thumbnail"])

    # Owner & Group
    owner_str = f"**{owner.get('username', 'Unknown')}**"
    if owner.get("profile"):
        owner_str += f" ([Profile]({owner['profile']}))"
    embed.add_field(name="👤 Owner / Creator", value=owner_str, inline=True)

    if group.get("name"):
        grp_str = f"**{group['name']}** ([Community]({group['url']}))"
        if group.get("shout"):
            grp_str += f"\n📢 *Shout:* {group['shout'][:100]}"
        embed.add_field(name="🏢 Roblox Group", value=grp_str, inline=True)

    # Found Discords
    if discords or tags:
        lines = []
        for d in discords[:4]:
            lines.append(f"🔗 **Server / Invite:** {d}")
        for t in tags[:4]:
            lines.append(f"🏷️ **Discord Tag:** `{t}`")
        embed.add_field(name="✅ Detected Discord Contacts", value="\n".join(lines), inline=False)
    else:
        embed.add_field(
            name="💬 Public Discord Status",
            value="No direct Discord tag written in public description. Use the 1-click search locators below!",
            inline=False
        )

    # Key staff from roles
    if key_devs:
        dev_lines = []
        for d in key_devs[:5]:
            dev_lines.append(f"• **{d['username']}** — *{d['role']}* ([Profile]({d['profile']}))")
        embed.add_field(name="👥 Identified Group Developers", value="\n".join(dev_lines), inline=False)

    # Other games owned by the creator
    other_games = contacts.get("other_games", [])
    if other_games:
        og_lines = []
        for og in other_games[:6]:
            g_url = og.get("url") or f"https://www.roblox.com/games/{og.get('place_id')}"
            ccu_str = f"{og.get('ccu', 0):,}"
            visits_str = f"{og.get('visits', 0):,}"
            src_str = f" *({og.get('source')})*" if og.get("source") else ""
            og_lines.append(f"• [{og['name']}]({g_url}) — 👥 **{ccu_str} CCU** · 👁️ {visits_str} vis{src_str}")
        embed.add_field(
            name=f"🎮 Other Games Owned by Creator ({len(other_games)} found)",
            value="\n".join(og_lines)[:1020],
            inline=False
        )

    # Search Hints & Past Aliases
    if contacts.get("search_hints"):
        embed.add_field(name="🔎 Discord Search Handles", value="`" + "`, `".join(contacts["search_hints"][:6]) + "`", inline=False)

    # Create Buttons View
    view = discord.ui.View(timeout=None)
    if locators.get("disboard"):
        view.add_item(discord.ui.Button(label="Disboard Search", url=locators["disboard"], style=discord.ButtonStyle.link, emoji="🎯"))
    if locators.get("google_discord"):
        view.add_item(discord.ui.Button(label="Google Discord", url=locators["google_discord"], style=discord.ButtonStyle.link, emoji="🔎"))
    if locators.get("devforum_profile"):
        view.add_item(discord.ui.Button(label="DevForum Profile", url=locators["devforum_profile"], style=discord.ButtonStyle.link, emoji="💼"))
    elif locators.get("devforum"):
        view.add_item(discord.ui.Button(label="DevForum Search", url=locators["devforum"], style=discord.ButtonStyle.link, emoji="💼"))
    if locators.get("rolimons_owner"):
        view.add_item(discord.ui.Button(label="Rolimon's", url=locators["rolimons_owner"], style=discord.ButtonStyle.link, emoji="📊"))
    elif locators.get("x_search"):
        view.add_item(discord.ui.Button(label="X / Twitter", url=locators["x_search"], style=discord.ButtonStyle.link, emoji="🐦"))
    if contacts.get("game") and contacts["game"].get("id"):
        view.add_item(discord.ui.Button(label="📨 DM Script", custom_id=f"lead:dm:{contacts['game']['id']}", style=discord.ButtonStyle.primary))

    await i.followup.send(embed=embed, view=view)


@tree.command(description="Scan Roblox charts now and show the best games")
async def discover(i: discord.Interaction, top: int = 15):
    await i.response.defer(thinking=True)
    found = await run_scan(limit=min(top, 30), only_new=False)
    import engine
    added = engine.state.get("last_added", 0)
    total_leads = len(db.leads())
    if not found:
        return await i.followup.send(f"No qualified games found this scan. (0 new games added · {total_leads} total in pipeline)")
    await i.followup.send(f"🔍 **Scan complete:** {len(found)} qualified games found ({added} new games added to pipeline · {total_leads} total):")
    for r in found:
        deep_r = await analyze(r["game"]["id"], r["game"], deep=True)
        if deep_r:
            r.update(deep_r)
        await i.channel.send(embed=build_embed(r), view=lead_view(r["game"]["id"]))


@tree.command(description="Show your pipeline leads")
@app_commands.choices(status=[app_commands.Choice(name=s, value=s) for s in
                              ["new", "contacted", "replied", "interested", "deal", "bad"]])
async def leads(i: discord.Interaction, status: app_commands.Choice[str] | None = None):
    rows = db.leads(status.value if status else None)
    if not rows:
        return await i.response.send_message("No leads currently found in database.", ephemeral=True)
    txt = "\n".join(f"`{s:<10}` **{n}** · score {sc} · `u:{u}`" for u, n, sc, s in rows)
    await i.response.send_message(txt[:1900], ephemeral=True)


@tree.command(description="Get outreach script / stats request (Anti-Spam randomized variations)")
@app_commands.choices(kind=[app_commands.Choice(name="Opener DM (Anti-Ban Randomized)", value="opener"),
                            app_commands.Choice(name="Interested -> Stats request", value="interested"),
                            app_commands.Choice(name="Follow-up (no reply 48h)", value="follow")])
async def script(i: discord.Interaction, kind: app_commands.Choice[str], user: str = "[User]", game: str = "[Game Name]"):
    if kind.value == "opener":
        t = scripts.opener(user, game)
    elif kind.value == "interested":
        t = scripts.stats_request()
    else:
        t = scripts.follow_up(user, game)
    await i.response.send_message(f"🛡️ **Anti-Ban Unique Variation:**\n```\n{t}\n```", ephemeral=True)


@tree.command(description="Negotiation Psychology AI: What to reply so the developer agrees to take the deal")
async def closer(i: discord.Interaction, dev_said: str, game: str = "your game"):
    await i.response.defer(thinking=True)
    res = await ai.negotiate_reply(dev_said, game_name=game)
    e = discord.Embed(
        title="🧠 Deal Closer & Negotiation Copilot",
        color=0x2ECC71,
        description=f"**Developer said:** \"{dev_said}\""
    )
    e.add_field(name="🎯 Psychology Analysis", value=res.get("analysis", "Overcoming hesitation."), inline=False)
    e.add_field(name="💬 Recommended Reply (Send This)", value=f"```\n{res.get('reply', '')}\n```", inline=False)
    if res.get("alt_reply"):
        e.add_field(name="🔀 Alternative Angle", value=f"```\n{res.get('alt_reply')}\n```", inline=False)
    e.add_field(name="🎯 Tactical Next Move", value=res.get("recommended_action", "Ask for stats."), inline=False)
    await i.followup.send(embed=e)


@tree.command(name="ask", description="Ask the Gemini AI Scout anything (game link, stats screenshot, or question)")
@app_commands.describe(
    question="Your question, Roblox game link, or command (e.g. 'worth it?', 'good', 'contacted <link>')",
    screenshot="Optional Creator Dashboard analytics screenshot to analyze",
)
async def ask_cmd(i: discord.Interaction, question: str = "", screenshot: discord.Attachment | None = None):
    import base64
    import wa_scout
    await i.response.defer(thinking=True)
    images = []
    if screenshot is not None:
        ctype = (screenshot.content_type or "").split(";")[0].lower() or "image/png"
        if ctype in ("image/jpeg", "image/png", "image/gif", "image/webp") and screenshot.size <= 8_000_000:
            try:
                raw_bytes = await screenshot.read()
                images.append({"mime": ctype, "data": base64.b64encode(raw_bytes).decode()})
            except Exception as e:
                print("ask_cmd screenshot read error:", e)
    reply = await wa_scout.ask(rbx, f"discord:{i.user.id}", question, images, analyze_now=True)
    text = discord_ai._discord_format(reply or "No response.")
    chunks = discord_ai._chunks(text)
    await i.followup.send(chunks[0], allowed_mentions=discord.AllowedMentions.none())
    for extra in chunks[1:]:
        await i.followup.send(extra, allowed_mentions=discord.AllowedMentions.none())


@tree.command(description="Teach the AI: mark a game good or bad with a reason")
@app_commands.choices(verdict=[app_commands.Choice(name="good", value="good"), app_commands.Choice(name="bad", value="bad")])
async def teach(i: discord.Interaction, game: str, verdict: app_commands.Choice[str], reason: str):
    await i.response.defer(ephemeral=True)
    uid = await rbx.universe_from_input(game)
    gl = (await rbx.games([uid])) if uid else []
    g = gl[0] if gl else None
    if not g:
        return await i.followup.send("Game not found.")
    db.save_games_meta([g])
    picker.remember(uid, 1 if verdict.value == "good" else 0, g, source="feedback")
    db.add_feedback(uid, g["name"], verdict.value, reason, g.get("playing", 0), g.get("visits", 0))
    if verdict.value == "bad":
        db.set_status(uid, "bad")
        db.DB.execute("DELETE FROM games_cache WHERE universe_id=?", (uid,))
        db.DB.commit()
        sniper.purge_bad_from_cache()
    picker.train()
    await i.followup.send(f"Learned: **{g['name']}** = {verdict.value} ({reason}). AI model retrained ({picker.STATE['n']} labels).")


@tree.command(name="refresh", description="Purge bad games and re-search pool applying AI learning")
async def refresh_cmd(i: discord.Interaction):
    await i.response.defer(thinking=True)
    purged_db = db.purge_bad_games()
    purged_mem = sniper.purge_bad_from_cache()
    fresh = await sniper.refresh_pool(rbx, force=True)
    stats = db.feedback_stats()
    e = discord.Embed(
        title="🧠 AI Learning Applied & Pool Refreshed",
        description=(
            f"Successfully purged **{purged_db + purged_mem}** bad games from cache.\n"
            f"Re-searched pool: **{len(fresh):,}** candidate games active.\n\n"
            f"📊 **AI Feedback Memory:** {stats['good']} Good Picks | {stats['bad']} Bad Picks"
        ),
        color=0x9B59B6
    )
    rare = sniper.apply("rare", fresh)[:3]
    if rare:
        lines = [f"• **{g['name']}** ({g.get('playing', 0):,} CCU · eff {e:.2f})" for g, e, _ in rare]
        e.add_field(name="💎 Top Rare Finds", value="\n".join(lines), inline=False)
    await i.followup.send(embed=e)


# ---------------- sniper views ----------------
@tree.command(description="Sniper views: rare / strong / small / main / fresh / rising / gems")
@app_commands.choices(view=[app_commands.Choice(name=v[0], value=k) for k, v in sniper.VIEWS.items()])
async def snipe(i: discord.Interaction, view: app_commands.Choice[str], top: int = 20):
    await i.response.defer(thinking=True)
    games = await sniper.pool(rbx)
    res = sniper.apply(view.value, games)[:min(top, 25)]
    label, mn, mx, maxv, mine, key, _ = sniper.VIEWS[view.value]
    rule = f"{mn}{'–' + str(mx) if mx else '+'} CCU · ≤{(maxv or config.MAX_VISITS):,} visits · eff ≥ {mine} · sorted by {key}"
    if not res:
        return await i.followup.send(f"**{label}** — nothing right now ({rule}). Pool size: {len(games)} games.")
    lines = []
    for n, (g, e, gr) in enumerate(res, 1):
        tag = " 🆕" if not db.get_lead(g["id"]) else ""
        grs = f" · {gr:+.0%}" if gr else ""
        lines.append(f"`{n:>2}` [{g['name'][:40]}](https://www.roblox.com/games/{g['rootPlaceId']}) — "
                     f"**{g.get('playing', 0):,}** CCU · {g.get('visits', 0):,} visits · eff **{e:.2f}**{grs}{tag}")
    e = discord.Embed(title=f"{label} ({len(res)})", description="\n".join(lines)[:4000], color=0x9B59B6)
    e.set_footer(text=f"{rule} · eff = CCU per 1K visits · pool {len(games)} games · /scout <link> for full report")
    await i.followup.send(embed=e)


# ---------------- deals ----------------
async def broadcast_deal(name: str, amount: float, my_cut: float = 0.0, user_name: str = "Web Dashboard", note: str = "") -> bool:
    try:
        ch = client.get_channel(config.DEALS_CHANNEL_ID)
        if not ch:
            return False
        n, total, cuts = db.deal_totals()
        e = discord.Embed(title="🤝 DEAL CLOSED!", color=0x2ECC71,
                          description=f"**{name}** closed for **${amount:,.2f}**" + (f"\n📝 {note}" if note else ""))
        e.add_field(name="Closed by", value=user_name)
        if my_cut:
            e.add_field(name="Commission", value=f"${my_cut:,.2f}")
        e.add_field(name="💰 Total of all deals", value=f"**${total:,.2f}** ({n} deals)", inline=False)
        e.add_field(name="Total commissions", value=f"${cuts:,.2f}")
        await ch.send(embed=e)
        return True
    except Exception as e:
        print("broadcast_deal error:", e)
        return False


async def broadcast_announcement(r: dict, view_name: str = "Rare finds", note: str = "") -> bool:
    """Broadcasts a game directly to Discord scout channel with a direct user tag / ping."""
    try:
        ch = client.get_channel(config.SCOUT_CHANNEL_ID)
        if not ch:
            return False
        v_label = view_name or r.get("view") or "Rare finds"
        content = f"📢 **{v_label.upper()} ANNOUNCEMENT!**\n{note or f'Here is the latest verified game from **{v_label}**:'}"
        uid = r["game"]["id"]
        await discord_hub.deliver(client, "announce", content, build_embed(r), lambda: lead_view(uid))
        return True
    except Exception as e:
        print("broadcast_announcement error:", e)
        return False


@tree.command(name="closed_deal", description="Log a closed deal - adds to the running total")
@app_commands.describe(game="Game name or link", amount="Deal size in $ (e.g. 25000)",
                       my_cut="Your commission in $ (optional)", note="Optional note (buyer, type...)")
async def closed_deal(i: discord.Interaction, game: str, amount: float, my_cut: float = 0.0, note: str = ""):
    name = game
    resolved_uid = None
    resolved_game = None
    if "roblox.com" in game or game.isdigit():
        uid = await rbx.universe_from_input(game)
        if uid:
            resolved_uid = uid
            gl = await rbx.games([uid])
            if gl:
                resolved_game = gl[0]
                name = resolved_game["name"]
                db.save_games_meta([resolved_game])
                db.upsert_lead(uid, name, 95, status="deal")
            else:
                db.set_status(uid, "deal", f"closed ${amount:,.0f}")
    if resolved_uid:
        picker.remember(resolved_uid, 1, resolved_game, source="deal")
        picker.train()

    db.add_deal(name, amount, my_cut, i.user.id, str(i.user), note)
    n, total, cuts = db.deal_totals()
    _, my_total, my_cuts = db.deal_totals(i.user.id)

    e = discord.Embed(title="🤝 DEAL CLOSED!", color=0x2ECC71,
                      description=f"**{name}** closed for **${amount:,.2f}**" + (f"\n📝 {note}" if note else ""))
    e.add_field(name="Closed by", value=i.user.mention)
    if my_cut:
        e.add_field(name="Commission", value=f"${my_cut:,.2f}")
    e.add_field(name="💰 Total of all deals", value=f"**${total:,.2f}** ({n} deals)", inline=False)
    e.add_field(name="Total commissions", value=f"${cuts:,.2f}")
    e.add_field(name=f"{i.user.display_name}'s total", value=f"${my_total:,.2f} · cut ${my_cuts:,.2f}")

    ch = client.get_channel(config.DEALS_CHANNEL_ID)
    if ch and ch.id != i.channel_id:
        await ch.send(embed=e)
        await i.response.send_message(f"Saved ✅ and announced in {ch.mention}", ephemeral=True)
    else:
        await i.response.send_message(embed=e)


@tree.command(description="Show deal totals and recent deals")
async def deals(i: discord.Interaction):
    n, total, cuts = db.deal_totals()
    rows = db.recent_deals(15)
    lines = [f"`#{d}` **{g}** — ${a:,.0f}" + (f" (cut ${c:,.0f})" if c else "") + f" · {u} · <t:{ts}:d>"
             for d, g, a, c, u, ts in rows]
    e = discord.Embed(title=f"💰 Total Deals Volume: ${total:,.2f}", color=0xF1C40F,
                      description=f"{n} closed deals · total commissions: ${cuts:,.2f}\n\n" + ("\n".join(lines) or "No deals yet."))
    await i.response.send_message(embed=e)


@tree.command(description="Delete a wrongly logged deal by its #id")
async def delete_deal(i: discord.Interaction, deal_id: int):
    ok = db.delete_deal(deal_id)
    n, total, _ = db.deal_totals()
    await i.response.send_message(f"{'Deleted' if ok else 'Not found:'} #{deal_id}. New total: ${total:,.2f} ({n} deals)",
                                  ephemeral=True)


# ---------------- buttons ----------------
@client.event
async def on_interaction(i: discord.Interaction):
    cid = (i.data or {}).get("custom_id", "")
    if not cid or not cid.startswith("lead:"):
        return
    parts = cid.split(":")
    if len(parts) < 3:
        return
    action, uid = parts[1], int(parts[2])
    
    if action == "dm":
        await i.response.defer(ephemeral=True, thinking=True)
        r = await analyze(uid)
        pitch_text = dm_text(r)
        await i.followup.send(f"📨 **RoScouts Outreach DM Script:**\n```\n{pitch_text}\n```", ephemeral=True)
    elif action == "good":
        await i.response.defer(ephemeral=True)
        gl = await rbx.games([uid])
        g = gl[0] if gl else (db.get_game_meta(uid) or {})
        gname = g.get("name", f"universe {uid}")
        if g.get("id"):
            db.save_games_meta([g])
        picker.remember(uid, 1, g or None, source="pick")
        db.add_feedback(uid, gname, "good", "Approved by human scout", g.get("playing", 0), g.get("visits", 0))
        if not db.get_lead(uid):
            db.upsert_lead(uid, gname, 75)
        picker.train()
        await i.followup.send(f"🧠 **AI Scout Trained:** Recorded **{gname}** as a **GOOD PICK** and retrained AI Picker ({picker.STATE['n']} labels). Kept in Outreach Queue!", ephemeral=True)
    elif action == "contacted":
        import wa_scout, shared
        g = (db.get_game_meta(uid) or {})
        msg = wa_scout._apply_status(uid, g.get("name") or f"Game {uid}", "contacted", "from Discord",
                                     wa_scout.user_for(f"discord:{i.user.id}"))
        await asyncio.to_thread(shared.flush)
        await i.response.send_message(msg.replace("*", "**"), ephemeral=True)
    elif action == "interested":
        db.set_status(uid, "interested")
        stats_txt = scripts.stats_request()
        await i.response.send_message(f"Status → **interested**. Send this stats request (Anti-Ban Variant):\n```\n{stats_txt}\n```", ephemeral=True)
    elif action == "bad":
        db.set_status(uid, "bad")
        await i.response.send_modal(BadModal(uid))
    elif action in ("remove", "skip"):
        db.delete_lead(uid)
        try:
            await i.response.edit_message(content=f"⏭️ **Game Skipped & Dismissed** (by {i.user.mention})", embed=None, view=None)
        except Exception:
            try:
                await i.response.send_message(f"⏭️ Game skipped and dismissed.", ephemeral=True)
            except Exception:
                pass
    else:
        db.set_status(uid, action)
        await i.response.send_message(f"Status updated → **{action}** by {i.user.mention}")


class BadModal(discord.ui.Modal, title="Why is it bad? (teaches the AI)"):
    reason = discord.ui.TextInput(label="Reason (e.g. clone, dead, IP risk)", placeholder="clone of Grow a Garden / stolen assets / dead ratio...")

    def __init__(self, uid: int):
        super().__init__(custom_id=f"badmodal:{uid}")   # stable id so serverless can rebuild it
        self.uid = uid

    async def on_submit(self, i: discord.Interaction):
        await i.response.defer(ephemeral=True)
        gl = await rbx.games([self.uid])
        g = gl[0] if gl else (db.get_game_meta(self.uid) or {})
        gname = g.get("name", f"universe {self.uid}")
        if g.get("id"):
            db.save_games_meta([g])
        picker.remember(self.uid, 0, g or None, source="feedback")
        db.add_feedback(self.uid, gname, "bad", str(self.reason), g.get("playing", 0), g.get("visits", 0))
        db.set_status(self.uid, "bad")
        db.DB.execute("DELETE FROM games_cache WHERE universe_id=?", (self.uid,))
        db.DB.commit()
        sniper.purge_bad_from_cache()
        picker.train()
        await i.followup.send(f"🧠 **AI Scout Trained:** **{gname}** marked as **BAD PICK** ('{self.reason}') and AI retrained!", ephemeral=True)


# ---------------- non-stop continuous auto scanner ----------------
@tasks.loop(seconds=45)
async def auto_scan():
    ch = client.get_channel(config.SCOUT_CHANNEL_ID)
    if not ch:
        return
    try:
        found = await run_scan(limit=6, only_new=True)
        import engine
        added = engine.state.get("last_added", 0)
        total_leads = len(db.leads())
        print(f"📡 Auto-scan completed: {len(found)} qualified games found, {added} new games added to pipeline (Total: {total_leads}).")
        for r in found:
            # Enrich winning game posts with full contacts & AI hook, and persist into Outreach Desk
            deep_r = await analyze(r["game"]["id"], r["game"], deep=True)
            if deep_r:
                r.update(deep_r)
                if db.get_lead(r["game"]["id"]):
                    pipeline.save_intel(r["game"]["id"], deep_r)
            v_key = r.get("view_key")
            v_label = r.get("view") or "Alert"
            try:
                import picker
                pick = picker.score(r["game"])
            except Exception:
                pick = None
            hot = pick and config.HOT_PICK_SCORE and pick["ai_score"] >= config.HOT_PICK_SCORE
            uid = r["game"]["id"]
            # Alerts go only to people who picked that type, in their private thread (#scout-snipe panel)
            if hot:
                why = ", ".join(pick["why"][:2])
                await discord_hub.deliver(client, "hot", f"⚡ **HOT PICK {pick['ai_score']}/100**\nThe AI rates this new game highly"
                                          f"{f' ({why})' if why else ''}. Reach the owner before other scouts do.",
                                          build_embed(r), lambda uid=uid: lead_view(uid))
            if v_key:
                await discord_hub.deliver(client, v_key, f"🚨 **NEW {v_label.upper()} ALERT!**\nA new game has just been added to **{v_label}**!",
                                          build_embed(r), lambda uid=uid: lead_view(uid))
    except Exception as e:
        print("Non-stop auto scan loop error:", e)


@client.event
async def on_ready():
    # Register bot instance with web server for instant broadcasting
    import sys
    web.set_bot(sys.modules[__name__])

    # Start web server immediately so dashboard is ready instantly
    if not getattr(client, "_web_runner", None):
        try:
            client._web_runner = await web.start_server()
        except Exception as e:
            print(f"⚠️ Could not start web server:", e)

    print(f"✅ Logged in to Discord as {client.user}")
    print(f"🤖 AI Scout: {'ENABLED' if ai.enabled() else 'FALLBACK HEURISTIC'}")

    try:
        await tree.sync()
    except Exception as e:
        print("Command tree sync notice:", e)

    if not auto_scan.is_running():
        auto_scan.start()

    dm_bot.on_ready(client)
    await discord_hub.on_ready(client)


if __name__ == "__main__":
    async def _main():
        # Site first, so Render's health check passes even if Discord login fails.
        client._web_runner = await web.start_server()
        if not config.DISCORD_TOKEN:
            print("⚠️ No DISCORD_TOKEN set. Running web dashboard only on port " + str(config.WEB_PORT))
            await asyncio.Event().wait()
        try:   # discord.py reconnects on its own; if it ever dies, Render restarts the service
            await client.start(config.DISCORD_TOKEN)
        except discord.LoginFailure as e:
            print("❌ Discord login failed (check DISCORD_TOKEN), site keeps running:", e)
            await asyncio.Event().wait()

    asyncio.run(_main())
