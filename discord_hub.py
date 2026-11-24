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
PANEL_TICKETS = "dashy-panel:tickets"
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
def tutorial_Url() -> str:
    return config.SITE_URL.rstrip("/") + "/?tutorial=connect#settings"


def welcome_embed() -> discord.Embed:
    t_url = tutorial_Url()
    tickets_mention = f"<#{config.TICKETS_CHANNEL_ID}>" if getattr(config, "TICKETS_CHANNEL_ID", 0) else "#tickets"
    e = discord.Embed(
        title="🔗 Connect your Dashy account (30-Second Setup)",
        color=0x10B981,
        description=(
            f"Link your website account to unlock **{config.VERIFIED_ROLE}** access: personal game alerts in "
            f"<#{config.SCOUT_CHANNEL_ID}> and the Gemini AI Scout in <#{config.HELP_CHANNEL_ID}>.\n\n"
            f"**1.** Click **⚙️ Settings + Tutorial** below (opens the website Settings page with the tutorial & your code)\n"
            f"**2.** Copy your 6-letter code under **Connect Discord**\n"
            f"**3.** Come back here, click **🔗 Connect account**, and paste the code!\n\n"
            f"❓ **Stuck or need an invite code?** Click **❓ Help / Tutorial** below or open a ticket in {tickets_mention}."
        ),
    )
    e.set_footer(text=PANEL_WELCOME)
    return e


def help_tutorial_embed() -> discord.Embed:
    t_url = tutorial_Url()
    login_url = config.SITE_URL.rstrip("/") + "/login?next=%2F%3Ftutorial%3Dconnect%23settings"
    tickets_mention = f"<#{config.TICKETS_CHANNEL_ID}>" if getattr(config, "TICKETS_CHANNEL_ID", 0) else "#tickets"
    e = discord.Embed(
        title="📖 Step-by-Step Tutorial: How to Connect Your Account",
        color=0x6366F1,
        description=(
            f"**Step 1 — Open the Website Settings Page**\n"
            f"👉 [**Click here to open Settings with the Interactive Tutorial**]({t_url})\n"
            f"*(If you aren't signed in yet, [sign in or create your account here]({login_url}) first — then it will take you straight to the tutorial!)*\n\n"
            f"**Step 2 — Copy Your 6-Letter Code**\n"
            f"On the Settings page, look at the **Connect Discord** box. Your 6-letter code (like `K7MX2Q`) will appear automatically — click **Copy**.\n\n"
            f"**Step 3 — Paste the Code Here in Discord**\n"
            f"Click the green **🔗 Connect account** button in <#{config.WELCOME_CHANNEL_ID}>, paste your 6-letter code, and click Submit. You'll receive the **{config.VERIFIED_ROLE}** role immediately!\n\n"
            f"🎫 **Don't have an invite code or still need help?**\n"
            f"Go to {tickets_mention} and click **🎫 Open a Ticket** — our support bot (or the owner) will help you right away."
        ),
    )
    return e


def help_tutorial_view() -> discord.ui.View:
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(
        label="Open Settings + Tutorial",
        emoji="⚙️",
        style=discord.ButtonStyle.link,
        url=tutorial_Url(),
    ))
    v.add_item(discord.ui.Button(
        label="Paste Code (Connect Account)",
        emoji="🔗",
        style=discord.ButtonStyle.success,
        custom_id="dashy:link:connect",
    ))
    v.add_item(discord.ui.Button(
        label="Open a Support Ticket",
        emoji="🎫",
        style=discord.ButtonStyle.primary,
        custom_id="dashy:ticket:open",
    ))
    return v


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
            return await i.followup.send(
                "That code didn't work (it may be expired or already used).\n"
                f"👉 [**Click here to open Settings & get a fresh code**]({tutorial_Url()})",
                view=help_tutorial_view(),
                ephemeral=True,
            )
        await i.followup.send(await _grant(i, user), ephemeral=True)


class WelcomeView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(label="Settings + Tutorial", emoji="⚙️", style=discord.ButtonStyle.link,
                                        url=tutorial_Url()))

    @discord.ui.button(label="Connect account", emoji="🔗", style=discord.ButtonStyle.success,
                       custom_id="dashy:link:connect", row=0)
    async def connect(self, i: discord.Interaction, _b: discord.ui.Button):
        await i.response.send_modal(CodeModal(custom_id="dashy:link:code"))

    @discord.ui.button(label="Help / Tutorial", emoji="❓", style=discord.ButtonStyle.primary,
                       custom_id="dashy:link:help", row=0)
    async def help_btn(self, i: discord.Interaction, _b: discord.ui.Button):
        await i.response.send_message(embed=help_tutorial_embed(), view=help_tutorial_view(), ephemeral=True)

    @discord.ui.button(label="I already linked", style=discord.ButtonStyle.secondary,
                       custom_id="dashy:link:check", row=0)
    async def check(self, i: discord.Interaction, _b: discord.ui.Button):
        import auth
        await i.response.defer(ephemeral=True, thinking=True)
        user = await asyncio.to_thread(auth.user_of_discord, i.user.id)
        if not user:
            return await i.followup.send(
                "This Discord account isn't linked yet. Follow the 3-step tutorial below:",
                embed=help_tutorial_embed(),
                view=help_tutorial_view(),
                ephemeral=True,
            )
        await i.followup.send(await _grant(i, user), ephemeral=True)


# ---------------- Support Tickets (#tickets) ----------------
TICKET_SYSTEM_PROMPT = f"""You are Dashy Support AI, the official support assistant for the Dashy / RoScouts Roblox game-scouting platform ({config.SITE_URL}).

STRICT RESPONSE STYLE:
- Keep every answer SHORT, TARGETED, and EASY TO READ (maximum 2 to 4 short bullet points or 2 to 3 short sentences).
- Give exact buttons and direct links. Never write long essays or walls of text.
- Be warm, helpful, and direct.

COMPLETE PLATFORM KNOWLEDGE (everything about our site & bot):
1. Website URL: {config.SITE_URL}
   - Settings + Discord Link Tutorial URL: {config.SITE_URL}/?tutorial=connect#settings
   - Login / Sign-up URL: {config.SITE_URL}/login
2. How to create an account / get an Invite Code:
   - Go to {config.SITE_URL}/login and switch to "Create Account".
   - You need an Invite Code from the owner/admin. If the user asks for an invite code, tell them you are pinging the owner right now to give them one, and include [PING_OWNER] in your reply.
3. How to connect Discord & get the Verified role:
   - Step 1: Open {config.SITE_URL}/?tutorial=connect#settings (sign in first if prompted).
   - Step 2: In Settings -> "Connect Discord", click "Get link code" and copy the 6-letter code.
   - Step 3: Go to #welcome (<#{config.WELCOME_CHANNEL_ID}>) in Discord, click the green "Connect account" button, and paste the code. You get the Verified role immediately.
4. How the Website Tabs work:
   - Today (#home): Daily summary, due follow-ups, and quick stats.
   - Discover (#discover):
     • AI Picks: Machine-learning ranked games + "Train AI" tab to mark games Good/Bad with reason chips.
     • Find games (Sniper views): Live-updated Roblox game views (Rare finds, Early gems, Main sniper, Stronger games, Rising fast, Brand new, Small games, Mid-size gems). Stats update live every 30s and dead/over-1M games are removed automatically.
     • Watchlist: Tracks promising young games under 300 CCU and alerts when they break out.
   - Claude AI (#claude): Curated high-potential picks & Nite Studio picks with live stats.
   - Scout now (#focus): One-by-one outreach queue with owner Discord/socials finder, 1-click Disboard/DevForum/X locators, "Copy DM", and "I sent it".
   - Pipeline (#outreach): Your personal CRM board (Queue, Follow-ups due, Waiting, In conversation). Clicking "I sent it" or marking "Contacted" claims the game for you so teammates don't double-DM the owner. You can also upload Creator Dashboard screenshots on each card.
   - Deals (#deals): Log closed deals and track deal volume & commissions.
   - Analytics ({config.SITE_URL}/analytics): Upload owner Creator Dashboard screenshots (Overview Benchmarks, Acquisition, Hourly Revenue, Retention, Creator Rewards, Demographics) and post them to Discord with /analytics or /sendgame.
   - Settings (#settings):
     • Your account: Change display name, email, password, and "Scout name (for DMs)" (replaces [Your Name] in DMs).
     • Outreach DM script: Customize your default DM script using [User], [Your Name], [Game Name], [CCU], [Partners], or reset to the default RoScouts script.
     • Personalise the AI: Tell the AI what kinds of games you like.
     • Connect Discord: Generate your 6-letter code to link Discord.
5. Discord Channels & Commands:
   - #welcome (<#{config.WELCOME_CHANNEL_ID}>): Link your website account for the Verified role.
   - #scout-snipe (<#{config.SCOUT_CHANNEL_ID}>): Pick your alert categories from the dropdown menu; the bot creates a private personal thread for your alerts.
   - #ask-the-bot (<#{config.HELP_CHANNEL_ID}>): Click "🤖 Ask AI Scout (Instant)" or use `/ask` anywhere to get a private personal thread with Gemini AI answers on any game or screenshot.
   - Key slash commands: `/ask` (AI scout), `/scout <link>` (deep game report), `/find_discord <link>` (owner Discord finder), `/snipe` (sniper views), `/dmmessage` (generate outreach DM), `/closer` (negotiation reply when a dev hesitates), `/deals` & `/closed_deal`.
6. Scouting Rules:
   - Target: 300+ CCU (or 40+ CCU with 1.5+ efficiency for Early Gems) and 100K–999,999 visits.
   - Original games only: no clones/modded games, no anime/trademark IP, and strictly no Halloween, Christian, Christmas, Easter, Thanksgiving, or religious/idolatry themes.

WHEN TO PING THE OWNER ([PING_OWNER]):
- NEVER include `[PING_OWNER]` for simple greetings (like "hey", "hi", "hello", "thanks", "ok") or normal how-to questions about the site/bot. For greetings, just say a short 1-sentence welcome and ask how you can help.
- ONLY include the exact tag `[PING_OWNER]` at the end of your reply if the user is specifically asking for an invite code, password reset, account lock fix, role permission error, deal/commission/buyer approval, bug report, asks for the human owner/admin, or asks a specific question that is not covered by your platform knowledge."""

_OWNER_TRIGGER_RE = None
_GREETING_ONLY_RE = None


def _needs_owner_ping(question: str, ai_reply: str) -> bool:
    import re
    global _OWNER_TRIGGER_RE, _GREETING_ONLY_RE
    q_clean = (question or "").strip()
    if _GREETING_ONLY_RE is None:
        _GREETING_ONLY_RE = re.compile(r"^(hey+|hi+|hello+|yo+|sup|thanks|thank you|ty|ok|okay|test|testing)[!.?\s]*$", re.I)
    if _GREETING_ONLY_RE.match(q_clean):
        return False
    if "[PING_OWNER]" in (ai_reply or ""):
        return True
    if _OWNER_TRIGGER_RE is None:
        _OWNER_TRIGGER_RE = re.compile(
            r"\b(invite\s+code|need\s+an?\s+invite|get\s+an?\s+invite|no\s+invite|forgot\s+password|reset\s+password|"
            r"account\s+locked|account\s+disabled|talk\s+to\s+owner|ping\s+owner|need\s+owner|need\s+admin|"
            r"human\s+help|real\s+person|payout|commission\s+split|contract|escrow)\b",
            re.I,
        )
    return bool(_OWNER_TRIGGER_RE.search(q_clean))


async def generate_ticket_reply(user_id: int | str, user_name: str, question: str) -> tuple[str, bool]:
    """Generate a short, targeted ticket answer using Gemini/fallback AI. Returns (clean_text, should_ping_owner)."""
    import re
    import wa_scout
    q_clean = (question or "").strip()
    if re.match(r"^(hey+|hi+|hello+|yo+|sup)[!.?\s]*$", q_clean, re.I):
        return (
            f"Hey **@{user_name}**! 👋 How can I help you today?\n"
            f"• **Connect Discord:** [Open Settings + Tutorial]({tutorial_Url()})\n"
            f"• **Need an Invite Code or have a question?** Just reply below and I'll help (or ping the owner for you)!",
            False,
        )
    prompt = f"User @{user_name} (Discord ID {user_id}) in a support ticket says:\n{question}\n\nWrite a short, targeted, easy-to-follow answer (2-4 short lines/bullets max)."
    raw = None
    try:
        raw = await wa_scout._call_free(TICKET_SYSTEM_PROMPT, [], prompt, [])
    except Exception as e:
        print("ticket AI error:", repr(e))
    if not raw:
        raw = (
            f"Here are the quick links while I get the owner for you:\n"
            f"• **Connect Discord Tutorial:** {tutorial_Url()}\n"
            f"• **Sign in / Create Account:** {config.SITE_URL.rstrip('/')}/login\n"
            f"[PING_OWNER]"
        )
    ping = _needs_owner_ping(question, raw)
    clean = raw.replace("[PING_OWNER]", "").strip()
    return clean, ping


def tickets_embed() -> discord.Embed:
    e = discord.Embed(
        title="🎫 Dashy Support & Tickets",
        color=0x5865F2,
        description=(
            "Need help connecting your account, getting an **invite code**, using the website, or scouting games?\n\n"
            "Click **🎫 Open a Ticket** below — I'll open a **private ticket thread** just for you and answer right away. "
            "If it needs the owner, I'll ping them for you automatically!"
        ),
    )
    e.add_field(
        name="Quick Self-Service",
        value=(
            f"• **Connect Discord Tutorial:** [Open Settings + Tutorial]({tutorial_Url()})\n"
            f"• **Link Code Entry:** Paste your 6-letter code in <#{config.WELCOME_CHANNEL_ID}>\n"
            f"• **Game Alerts:** Pick your alerts in <#{config.SCOUT_CHANNEL_ID}>"
        ),
        inline=False,
    )
    e.set_footer(text=PANEL_TICKETS)
    return e


class TicketThreadView(discord.ui.View):
    def __init__(self, first_message: bool = True):
        super().__init__(timeout=None)
        if first_message:
            self.add_item(discord.ui.Button(
                label="Settings + Tutorial",
                emoji="⚙️",
                style=discord.ButtonStyle.link,
                url=tutorial_Url(),
            ))
        else:
            self.remove_item(self.close_btn)

    @discord.ui.button(label="Reply", emoji="💬", style=discord.ButtonStyle.primary, custom_id="dashy:ticket:reply")
    async def reply_btn(self, i: discord.Interaction, _b: discord.ui.Button):
        m = discord.ui.Modal(title="Reply to Support Ticket", custom_id="dashy:ticket:reply_modal")
        m.add_item(discord.ui.TextInput(
            label="Your message or question",
            custom_id="question",
            style=discord.TextStyle.paragraph,
            placeholder="Type your reply or question here...",
            required=True,
        ))
        await i.response.send_modal(m)

    @discord.ui.button(label="Ping Owner", emoji="🔔", style=discord.ButtonStyle.secondary, custom_id="dashy:ticket:ping")
    async def ping_btn(self, i: discord.Interaction, _b: discord.ui.Button):
        owner_id = config.DISCORD_TAG_USER
        await i.response.send_message(
            f"🔔 <@{owner_id}> — <@{i.user.id}> requested your help in this ticket!",
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )

    @discord.ui.button(label="Close Ticket", emoji="✅", style=discord.ButtonStyle.danger, custom_id="dashy:ticket:close")
    async def close_btn(self, i: discord.Interaction, _b: discord.ui.Button):
        await i.response.send_message(f"🔒 Ticket closed by <@{i.user.id}>. You can open a new ticket anytime in <#{config.TICKETS_CHANNEL_ID}>.")
        try:
            await i.client.http.request(
                discord.http.Route("PATCH", "/channels/{channel_id}", channel_id=i.channel_id),
                json={"archived": True, "locked": True},
            )
        except Exception as e:
            print("close ticket archive notice:", repr(e))


class TicketsView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(
            label="Settings + Tutorial",
            emoji="⚙️",
            style=discord.ButtonStyle.link,
            url=tutorial_Url(),
        ))

    @discord.ui.button(label="Open a Ticket", emoji="🎫", style=discord.ButtonStyle.success, custom_id="dashy:ticket:open")
    async def open_btn(self, i: discord.Interaction, _b: discord.ui.Button):
        m = discord.ui.Modal(title="Open a Support Ticket", custom_id="dashy:ticket:modal")
        m.add_item(discord.ui.TextInput(
            label="How can we help you?",
            custom_id="question",
            style=discord.TextStyle.paragraph,
            placeholder="e.g. How do I link my Discord? / I need an invite code / How do I use Scout Now?",
            required=True,
        ))
        await i.response.send_modal(m)

    @discord.ui.button(label="How to Connect Account", emoji="❓", style=discord.ButtonStyle.primary, custom_id="dashy:link:help")
    async def how_btn(self, i: discord.Interaction, _b: discord.ui.Button):
        await i.response.send_message(embed=help_tutorial_embed(), view=help_tutorial_view(), ephemeral=True)


# ---------------- Agency Multi-Category Tickets (#🎫┃open-a-ticket) ----------------
AGENCY_TICKET_TYPES = {
    "apply": {
        "emoji": "📝",
        "label": "Apply to be a Scout",
        "title": "📝 Scout Application",
        "color": 0x3B82F6,
        "style": discord.ButtonStyle.primary,
        "row": 0,
        "ping_users": [1201397604005724221, 1479080147230527550],
        "field1_label": "Roblox & Scouting Experience",
        "field1_placeholder": "Your Roblox username, past scouting/dev outreach experience, or tools used...",
        "field2_label": "Why Join & Daily Availability",
        "field2_placeholder": "How many hours/DMs can you do daily, and why our agency?",
    },
    "deal": {
        "emoji": "🎮",
        "label": "Submit a Game / Deal",
        "title": "🎮 Submit a Game / Deal",
        "color": 0x10B981,
        "style": discord.ButtonStyle.success,
        "row": 0,
        "ping_users": [1201397604005724221, 1479080147230527550, 1382710069459812432],
        "field1_label": "Roblox Game Link",
        "field1_placeholder": "https://www.roblox.com/games/...",
        "field2_label": "CCU, Visits & Owner Goal",
        "field2_placeholder": "Current CCU, visits, D1/ARPDAU (if known), and Sell / Growth Partner / Funding",
    },
    "studio": {
        "emoji": "🏢",
        "label": "Studio Partnership",
        "title": "🏢 Studio Partnership Inquiry",
        "color": 0xE11D48,
        "style": discord.ButtonStyle.secondary,
        "row": 0,
        "ping_users": [1479080147230527550, 1382710069459812432],
        "field1_label": "Studio Name & Portfolio",
        "field1_placeholder": "Studio name, group link, website, or notable games...",
        "field2_label": "Deal Criteria, Budget & Commission",
        "field2_placeholder": "Min CCU/visits/retention you buy or invest in, typical check size, finder fee...",
    },
    "question": {
        "emoji": "❓",
        "label": "Scout & General Questions",
        "title": "❓ Scout & General Question",
        "color": 0xEC4899,
        "style": discord.ButtonStyle.secondary,
        "row": 1,
        "ping_users": [929680473637146644, 1201397604005724221],
        "field1_label": "Topic (Scouting / Training / Marketing)",
        "field1_placeholder": "e.g. Scouting rules, Training, Marketing, Payouts, General...",
        "field2_label": "Your Question",
        "field2_placeholder": "Write your question clearly so we can help fast...",
    },
    "tech": {
        "emoji": "⚙️",
        "label": "Dashy & Tech Support",
        "title": "⚙️ Dashy & Tech Support",
        "color": 0x06B6D4,
        "style": discord.ButtonStyle.primary,
        "row": 1,
        "ping_users": [1382710069459812432],
        "field1_label": "Issue Summary",
        "field1_placeholder": "Dashy Login / Discord Link / Alerts / Bug / Invite Code...",
        "field2_label": "Details or Screenshot Notes",
        "field2_placeholder": "Describe what happened, error messages, or your Dashy username...",
    },
    "report": {
        "emoji": "🚨",
        "label": "Report a Bad Scout",
        "title": "🚨 Report a Bad Scout",
        "color": 0xEF4444,
        "style": discord.ButtonStyle.danger,
        "row": 1,
        "ping_users": [1201397604005724221, 1479080147230527550],
        "field1_label": "Scout Username / Discord Tag",
        "field1_placeholder": "Who are you reporting?",
        "field2_label": "What Happened & Proof / Context",
        "field2_placeholder": "Describe the issue (spamming devs, stealing leads, faking stats, leaking)...",
    },
}


def agency_ticket_modal_dict(kind: str) -> dict:
    """Return raw Discord interaction callback payload (type 9 modal) for an agency ticket category."""
    spec = AGENCY_TICKET_TYPES.get(kind) or AGENCY_TICKET_TYPES["question"]
    return {
        "type": 9,
        "data": {
            "custom_id": f"agency:ticket:modal:{kind}",
            "title": spec["title"][:45],
            "components": [
                {
                    "type": 1,
                    "components": [{
                        "type": 4,
                        "custom_id": "field1",
                        "label": spec["field1_label"][:45],
                        "style": 1,
                        "placeholder": spec["field1_placeholder"][:100],
                        "required": True,
                    }],
                },
                {
                    "type": 1,
                    "components": [{
                        "type": 4,
                        "custom_id": "field2",
                        "label": spec["field2_label"][:45],
                        "style": 2,
                        "placeholder": spec["field2_placeholder"][:100],
                        "required": True,
                    }],
                },
            ],
        },
    }


class AgencyTicketModal(discord.ui.Modal):
    def __init__(self, kind: str):
        spec = AGENCY_TICKET_TYPES.get(kind) or AGENCY_TICKET_TYPES["question"]
        super().__init__(title=spec["title"][:45], custom_id=f"agency:ticket:modal:{kind}")
        self.kind = kind
        self.field1 = discord.ui.TextInput(
            label=spec["field1_label"][:45],
            custom_id="field1",
            style=discord.TextStyle.short,
            placeholder=spec["field1_placeholder"][:100],
            required=True,
        )
        self.field2 = discord.ui.TextInput(
            label=spec["field2_label"][:45],
            custom_id="field2",
            style=discord.TextStyle.paragraph,
            placeholder=spec["field2_placeholder"][:100],
            required=True,
        )
        self.add_item(self.field1)
        self.add_item(self.field2)

    async def on_submit(self, i: discord.Interaction):
        await handle_agency_ticket_modal(i, self.kind, str(self.field1.value), str(self.field2.value))


class AgencyTicketReplyModal(discord.ui.Modal, title="💬 Add Details to Ticket"):
    reply = discord.ui.TextInput(
        label="Additional details or message",
        custom_id="reply",
        style=discord.TextStyle.paragraph,
        placeholder="Type your update, links, or reply here...",
        required=True,
    )

    def __init__(self):
        super().__init__(custom_id="agency:ticket:reply_modal")

    async def on_submit(self, i: discord.Interaction):
        await i.response.send_message(
            f"💬 **Update from <@{i.user.id}>:**\n{str(self.reply.value)[:1800]}",
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )


class AgencyTicketThreadView(discord.ui.View):
    def __init__(self, kind: str = "question"):
        super().__init__(timeout=None)
        kind = kind if kind in AGENCY_TICKET_TYPES else "question"

        claim_btn = discord.ui.Button(
            label="Claim Ticket", emoji="🙋", style=discord.ButtonStyle.success, custom_id="agency:ticket:claim"
        )
        reply_btn = discord.ui.Button(
            label="Add Details", emoji="💬", style=discord.ButtonStyle.primary, custom_id="agency:ticket:reply"
        )
        ping_btn = discord.ui.Button(
            label="Ping Staff", emoji="🔔", style=discord.ButtonStyle.secondary, custom_id=f"agency:ticket:ping:{kind}"
        )
        close_btn = discord.ui.Button(
            label="Close Ticket", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="agency:ticket:close"
        )

        async def _claim_cb(i: discord.Interaction):
            await handle_agency_ticket_action(i, "agency:ticket:claim")

        async def _reply_cb(i: discord.Interaction):
            await handle_agency_ticket_action(i, "agency:ticket:reply")

        async def _ping_cb(i: discord.Interaction, k=kind):
            await handle_agency_ticket_action(i, f"agency:ticket:ping:{k}")

        async def _close_cb(i: discord.Interaction):
            await handle_agency_ticket_action(i, "agency:ticket:close")

        claim_btn.callback = _claim_cb
        reply_btn.callback = _reply_cb
        ping_btn.callback = _ping_cb
        close_btn.callback = _close_cb
        for b in (claim_btn, reply_btn, ping_btn, close_btn):
            self.add_item(b)


class AgencyTicketsView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        for kind in ("apply", "deal", "studio", "question", "tech", "report"):
            spec = AGENCY_TICKET_TYPES[kind]
            btn = discord.ui.Button(
                label=spec["label"],
                emoji=spec["emoji"],
                style=spec["style"],
                custom_id=f"agency:ticket:open:{kind}",
                row=spec["row"],
            )

            async def _open_cb(i: discord.Interaction, k=kind):
                await handle_agency_ticket_action(i, f"agency:ticket:open:{k}")

            btn.callback = _open_cb
            self.add_item(btn)


async def handle_agency_ticket_modal(i: discord.Interaction, kind: str, field1: str, field2: str) -> None:
    """Create a private ticket thread for the chosen agency category and ping assigned leads."""
    spec = AGENCY_TICKET_TYPES.get(kind) or AGENCY_TICKET_TYPES["question"]
    if not i.response.is_done():
        await i.response.defer(thinking=True, ephemeral=True)

    c = i.client
    parent_id = int(i.channel_id)
    uname = getattr(i.user, "display_name", None) or getattr(i.user, "name", "user")
    th_name = f"{spec['emoji']} {kind}-{uname}"[:90]
    th_id = None
    for th_type in (12, 11):  # 12 = PRIVATE_THREAD, 11 = PUBLIC_THREAD fallback
        try:
            payload = {"name": th_name, "type": th_type, "auto_archive_duration": 1440}
            if th_type == 12:
                payload["invitable"] = False
            res = await c.http.request(
                discord.http.Route("POST", "/channels/{channel_id}/threads", channel_id=parent_id),
                json=payload,
            )
            if res and res.get("id"):
                th_id = int(res["id"])
                break
        except Exception as e:
            print(f"agency ticket thread type={th_type} notice:", repr(e))

    ping_mentions = " ".join(f"<@{uid}>" for uid in spec["ping_users"])
    emb = discord.Embed(
        title=spec["title"],
        color=spec["color"],
        description=(
            f"**Opened by:** <@{i.user.id}>\n"
            f"**Assigned Staff:** {ping_mentions}\n\n"
            f"Use the buttons below to **Claim**, **Add Details**, **Ping Staff**, or **Close** this ticket."
        ),
    )
    emb.add_field(name=spec["field1_label"], value=(field1 or "—")[:1024], inline=False)
    emb.add_field(name=spec["field2_label"], value=(field2 or "—")[:1024], inline=False)
    emb.set_footer(text=f"Category: {kind} • User ID: {i.user.id}")

    view = AgencyTicketThreadView(kind)
    if th_id:
        for uid in {int(i.user.id), *[int(u) for u in spec["ping_users"]]}:
            try:
                await c.http.request(
                    discord.http.Route(
                        "PUT",
                        "/channels/{channel_id}/thread-members/{user_id}",
                        channel_id=th_id,
                        user_id=uid,
                    )
                )
            except Exception:
                pass
        dest = c.get_partial_messageable(th_id)
        await dest.send(
            content=f"{spec['emoji']} **New Ticket** from <@{i.user.id}> — {ping_mentions}",
            embed=emb,
            view=view,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        await i.followup.send(f"🎫 Ticket opened: <#{th_id}>", ephemeral=True)
    else:
        await i.followup.send(
            content=f"{spec['emoji']} {ping_mentions}",
            embed=emb,
            view=view,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )


async def handle_agency_ticket_action(i: discord.Interaction, cid: str) -> None:
    """Handle button clicks for the agency ticket hub and ticket threads."""
    if cid.startswith("agency:ticket:open:"):
        kind = cid.split(":", 3)[3]
        return await i.response.send_modal(AgencyTicketModal(kind))
    if cid == "agency:ticket:reply":
        return await i.response.send_modal(AgencyTicketReplyModal())
    if cid == "agency:ticket:claim":
        msg = f"✅ **Ticket Claimed** by <@{i.user.id}> — they are handling this ticket now!"
        if i.response.is_done():
            await i.followup.send(msg, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        else:
            await i.response.send_message(msg, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        return
    if cid.startswith("agency:ticket:ping:"):
        kind = cid.split(":", 3)[3]
        spec = AGENCY_TICKET_TYPES.get(kind) or AGENCY_TICKET_TYPES["question"]
        ping_mentions = " ".join(f"<@{uid}>" for uid in spec["ping_users"])
        msg = f"🔔 {ping_mentions} — <@{i.user.id}> requested attention on this **{spec['label']}** ticket!"
        if i.response.is_done():
            await i.followup.send(msg, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        else:
            await i.response.send_message(msg, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        return
    if cid == "agency:ticket:close":
        msg = f"🔒 **Ticket Closed** by <@{i.user.id}>. Archiving & locking this thread."
        if i.response.is_done():
            await i.followup.send(msg, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        else:
            await i.response.send_message(msg, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        try:
            await i.client.http.request(
                discord.http.Route("PATCH", "/channels/{channel_id}", channel_id=i.channel_id),
                json={"archived": True, "locked": True},
            )
        except Exception as e:
            print("agency close ticket archive notice:", repr(e))
        return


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
                                   (config.SCOUT_CHANNEL_ID, PANEL_ALERTS, alerts_embed(), AlertsView()),
                                   (getattr(config, "TICKETS_CHANNEL_ID", 0), PANEL_TICKETS, tickets_embed(), TicketsView())):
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
        client.add_view(TicketsView())
        client.add_view(TicketThreadView())
        client.add_view(AgencyTicketsView())
        for kind in AGENCY_TICKET_TYPES:
            client.add_view(AgencyTicketThreadView(kind))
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
