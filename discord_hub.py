"""Dashy Discord server: account linking, the Verified role, and personal alert threads.

#welcome   "Connect account" panel: paste the one-time code from the website (Settings → Connect Discord)
           and you get the Verified role. Without it you can't see #scout-snipe or #ask-the-bot.
#scout-snipe  "Pick your alerts" panel: choose alert types (Rare finds, Hot picks, ...). The bot opens a
           private thread just for you and posts only those alerts there. Nothing is posted in the channel.

Runs inside bot.py. One-off setup / refresh of the panels:
    .venv/Scripts/python.exe -X utf8 discord_hub.py panels
"""
import asyncio
import json

import discord
from discord.ext import tasks

import config
import db

SUBS_KEY = "discord_alert_subs"     # {discord_id: {"thread": id, "kinds": [...]}}
PANEL_ALERTS = "dashy-panel:alerts"
PANEL_WELCOME = "dashy-panel:welcome"
EXTRA_KINDS = [("hot", "⚡ Hot picks", "New games the AI rates very highly"),
               ("watch", "📈 Watchlist breakouts", "Watched games whose players jump"),
               ("announce", "📢 Announcements", "Games the team pushes from the site")]


# ---------------- alert kinds + subscriptions ----------------
def kinds() -> list[tuple[str, str, str]]:
    import sniper
    out = [(k, v[0], f"New games in the {v[0].split(' ', 1)[-1]} scan") for k, v in sniper.VIEWS.items()]
    return (EXTRA_KINDS[:1] + out + EXTRA_KINDS[1:])[:25]


def kind_label(k: str) -> str:
    return next((l for key, l, _ in kinds() if key == k), k)


def load_subs() -> dict:
    try:
        d = json.loads(db.get_setting(SUBS_KEY) or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_subs(d: dict) -> None:
    db.set_setting(SUBS_KEY, json.dumps(d))


def is_verified(member) -> bool:
    if getattr(getattr(member, "guild_permissions", None), "administrator", False):
        return True
    names = {r.name.lower() for r in getattr(member, "roles", []) if getattr(r, "name", None)}
    if config.VERIFIED_ROLE.lower() in names or "admin" in names:
        return True
    try:
        import auth
        return auth.user_of_discord(member.id) is not None
    except Exception:
        return False


async def _thread(client: discord.Client, tid: int):
    th = client.get_channel(tid)
    if th is None:
        try:
            th = await client.fetch_channel(tid)
        except discord.HTTPException:
            return None
    if isinstance(th, discord.Thread) and th.archived:
        try:
            await th.edit(archived=False)
        except discord.HTTPException:
            pass
    return th


async def deliver(client: discord.Client, kind: str, content: str = "", embed=None, view_factory=None) -> int:
    """Send an alert to everyone subscribed to `kind`, each in their own private thread. Returns how many got it."""
    n = 0
    for did, s in list(load_subs().items()):
        if kind not in s.get("kinds", []):
            continue
        th = await _thread(client, int(s["thread"]))
        if th is None:
            continue
        try:
            await th.send(content=f"<@{did}> {content}".strip(), embed=embed,
                          view=view_factory() if view_factory else discord.utils.MISSING,
                          allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
            n += 1
        except discord.HTTPException as e:
            print("hub deliver error:", did, e)
    return n


# ---------------- alerts panel (#scout-snipe) ----------------
def alerts_embed() -> discord.Embed:
    e = discord.Embed(title="🔔 Pick your alerts", color=0x6366F1,
                      description="Choose what you want to hear about. I'll open a **private thread just for you** "
                                  "and post only those alerts there.\n\nChange your picks anytime from this menu.")
    e.add_field(name="Alert types", value="\n".join(f"{l}: {d}" for _, l, d in kinds())[:1024], inline=False)
    e.set_footer(text=f"Needs the {config.VERIFIED_ROLE} role: connect your Dashy account in #welcome · {PANEL_ALERTS}")
    return e


class AlertSelect(discord.ui.Select):
    def __init__(self):
        opts = [discord.SelectOption(label=l[:100], value=k, description=d[:100]) for k, l, d in kinds()]
        super().__init__(custom_id="dashy:alerts:pick", placeholder="Choose your alerts…",
                         min_values=1, max_values=len(opts), options=opts)

    async def callback(self, i: discord.Interaction):
        if not is_verified(i.user):
            return await i.response.send_message(
                f"Connect your Dashy account in <#{config.WELCOME_CHANNEL_ID}> first to get alerts.", ephemeral=True)
        await i.response.defer(ephemeral=True, thinking=True)
        subs = load_subs()
        s = subs.get(str(i.user.id)) or {}
        th = await _thread(i.client, int(s["thread"])) if s.get("thread") else None
        if th is None:
            th = await i.channel.create_thread(name=f"🔔 {i.user.display_name}'s alerts"[:90],
                                               type=discord.ChannelType.private_thread,
                                               invitable=False, auto_archive_duration=10080)
            await th.add_user(i.user)
        subs[str(i.user.id)] = {"thread": th.id, "kinds": list(self.values)}
        save_subs(subs)
        picked = "\n".join(f"• {kind_label(k)}" for k in self.values)
        await th.send(f"<@{i.user.id}> Your alerts are set. You'll get these here:\n{picked}\n\n"
                      f"Change them anytime from the menu in <#{i.channel.id}>.",
                      allowed_mentions=discord.AllowedMentions(users=True))
        await i.followup.send(f"✅ Alerts saved. They'll arrive in {th.mention}.", ephemeral=True)


class AlertsView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(AlertSelect())

    @discord.ui.button(label="Stop my alerts", style=discord.ButtonStyle.secondary, custom_id="dashy:alerts:stop")
    async def stop_alerts(self, i: discord.Interaction, _b: discord.ui.Button):
        subs = load_subs()
        s = subs.pop(str(i.user.id), None)
        save_subs(subs)
        if not s:
            return await i.response.send_message("You had no alerts on.", ephemeral=True)
        th = await _thread(i.client, int(s["thread"]))
        if th:
            try:
                await th.send("🔕 Alerts stopped. Pick again from the menu to turn them back on.")
                await th.edit(archived=True)
            except discord.HTTPException:
                pass
        await i.response.send_message("🔕 Your alerts are off.", ephemeral=True)


# ---------------- account link panel (#welcome) ----------------
def welcome_embed() -> discord.Embed:
    url = config.SITE_URL.rstrip("/")
    e = discord.Embed(title="🔗 Connect your Dashy account", color=0x10B981,
                      description=f"Link your website account to unlock the AI features: personal alerts in "
                                  f"#scout-snipe and the AI in #ask-the-bot.\n\n"
                                  f"**1.** Open the site → **Settings** → **Connect Discord** → *Get link code*\n"
                                  f"**2.** Click **Connect account** below and paste the code\n"
                                  f"**3.** You get the **{config.VERIFIED_ROLE}** role right away\n\n"
                                  f"No account yet? Ask an Admin for an invite code: {url}/login")
    e.set_footer(text=PANEL_WELCOME)
    return e


async def _grant(i: discord.Interaction, user: dict) -> str:
    role = discord.utils.get(i.guild.roles, name=config.VERIFIED_ROLE) if i.guild else None
    if role is None:
        return f"Linked to **@{user['username']}**, but the {config.VERIFIED_ROLE} role is missing. Ask an Admin."
    try:
        await i.user.add_roles(role, reason=f"Linked Dashy account @{user['username']}")
    except discord.HTTPException as e:
        return f"Linked to **@{user['username']}**, but I couldn't give the role ({e.text or e}). Ask an Admin."
    return (f"✅ Linked to **@{user['username']}**. You're **{config.VERIFIED_ROLE}** now: "
            f"pick alerts in <#{config.SCOUT_CHANNEL_ID}> and ask questions in <#{config.HELP_CHANNEL_ID}>.")


class CodeModal(discord.ui.Modal, title="Connect your Dashy account"):
    code = discord.ui.TextInput(label="Link code from the website", placeholder="e.g. K7MX2Q",
                                min_length=6, max_length=8)

    async def on_submit(self, i: discord.Interaction):
        import auth
        await i.response.defer(ephemeral=True, thinking=True)
        user = await asyncio.to_thread(auth.redeem_discord_code, str(self.code.value), i.user.id, str(i.user))
        if not user:
            return await i.followup.send("That code didn't work. It may be wrong, used or older than 15 minutes. "
                                         "Get a new one on the site (Settings → Connect Discord).", ephemeral=True)
        await i.followup.send(await _grant(i, user), ephemeral=True)


class WelcomeView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(label="Open the website", style=discord.ButtonStyle.link,
                                        url=config.SITE_URL.rstrip("/") + "/"))

    @discord.ui.button(label="Connect account", emoji="🔗", style=discord.ButtonStyle.success,
                       custom_id="dashy:link:connect")
    async def connect(self, i: discord.Interaction, _b: discord.ui.Button):
        await i.response.send_modal(CodeModal(custom_id="dashy:link:code"))

    @discord.ui.button(label="I already linked", style=discord.ButtonStyle.secondary, custom_id="dashy:link:check")
    async def check(self, i: discord.Interaction, _b: discord.ui.Button):
        import auth
        await i.response.defer(ephemeral=True, thinking=True)
        user = await asyncio.to_thread(auth.user_of_discord, i.user.id)
        if not user:
            return await i.followup.send("This Discord account isn't linked yet. Click **Connect account**.", ephemeral=True)
        await i.followup.send(await _grant(i, user), ephemeral=True)


# ---------------- panels + role sync ----------------
async def _ensure_panel(client: discord.Client, channel_id: int, marker: str, embed, view) -> None:
    ch = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
    async for m in ch.history(limit=50):
        if m.author.id == client.user.id and m.embeds and marker in (m.embeds[0].footer.text or ""):
            await m.edit(embed=embed, view=view)
            return
    await ch.send(embed=embed, view=view)


async def ensure_panels(client: discord.Client) -> None:
    for cid, marker, emb, view in ((config.WELCOME_CHANNEL_ID, PANEL_WELCOME, welcome_embed(), WelcomeView()),
                                   (config.SCOUT_CHANNEL_ID, PANEL_ALERTS, alerts_embed(), AlertsView())):
        if not cid:
            continue
        try:
            await _ensure_panel(client, cid, marker, emb, view)
        except Exception as e:
            print(f"hub: panel {marker} failed:", e)


@tasks.loop(minutes=10)
async def role_sync(client: discord.Client):
    """Keep Verified in step with the site: unlinked people lose it (and their alerts), linked people get it back."""
    import auth
    try:
        linked = await asyncio.to_thread(auth.linked_discord_ids)
    except Exception as e:
        return print("hub role sync: can't read links:", e)
    subs, changed = load_subs(), False
    for g in client.guilds:
        role = discord.utils.get(g.roles, name=config.VERIFIED_ROLE)
        if role is None:
            continue
        for m in g.members:
            if m.bot:
                continue
            has = role in m.roles
            try:
                if has and str(m.id) not in linked:
                    await m.remove_roles(role, reason="Dashy account unlinked")
                elif not has and str(m.id) in linked:
                    await m.add_roles(role, reason="Linked Dashy account")
            except discord.HTTPException as e:
                print("hub role sync:", m, e)
            if str(m.id) not in linked and not any(r.name.lower() == "admin" for r in m.roles) and str(m.id) in subs:
                subs.pop(str(m.id))
                changed = True
    if changed:
        save_subs(subs)


@tasks.loop(seconds=60)
async def heartbeat():
    """Tell the Vercel poll (discord_poll.py) that bot.py is online, so only one of them answers."""
    import auth, time
    try:
        await asyncio.to_thread(auth._kv_set, "discord_gateway_beat", str(int(time.time())))
    except Exception as e:
        print("hub heartbeat:", e)


async def on_ready(client: discord.Client) -> None:
    """From bot.py's on_ready: registers the buttons (they keep working after restarts), refreshes panels."""
    if not getattr(client, "_hub_views", False):
        client.add_view(AlertsView())
        client.add_view(WelcomeView())
        client._hub_views = True
    await ensure_panels(client)
    if not role_sync.is_running():
        role_sync.start(client)
    if not heartbeat.is_running():
        heartbeat.start()


if __name__ == "__main__":
    import sys
    if sys.argv[1:] != ["panels"]:
        sys.exit(__doc__)
    c = discord.Client(intents=discord.Intents.default())

    @c.event
    async def on_ready():
        await ensure_panels(c)
        print("Panels posted/updated.")
        await c.close()

    c.run(config.DISCORD_TOKEN)
