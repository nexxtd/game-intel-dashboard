"""One-shot idempotent setup script to build the Roblox Games Scouting Agency Discord server.

Targets ONLY guild 1574805508463009872 ('Coming') using DISCORD_TOKEN from .env.
Never touches guild 1493334704554774558 ('Dashy [Beta V0.1]').
"""
import json
import os
import time
import urllib.error
import urllib.request

from dotenv import load_dotenv

load_dotenv(encoding="utf-8-sig")

GUILD_ID = "1574805508463009872"
BOT_USER_ID = "1569749094870814720"
SITE_URL = os.getenv("SITE_URL", "https://game-intel-dashboard.vercel.app").rstrip("/")

# Team Discord IDs
UID_DETRIX = "1201397604005724221"       # @DETRIXpl (Owner / Head of Scouting & Tickets)
UID_EDDE = "929680473637146644"          # @Edde_Analytics (Marketing & Scout/General Questions)
UID_CODEVERSION = "1479080147230527550"  # @ȻØĐɆVɇɍsɨøꞐ (Staff Manager / Studios / Training)
UID_NEXXT = "1382710069459812432"        # @nexxt1 (Dashy / Studios / Backend & Tech)

# Default Polish starter channels to remove from Coming
DEFAULT_STARTER_IDS = [
    "1574805509368717374",  # ogólny
    "1574805509368717375",  # Ogólne
    "1574805509368717372",  # Kanały tekstowe
    "1574805509368717373",  # Kanały głosowe
]

# Permission bit constants
PERM_CREATE_INVITE = 1 << 0
PERM_KICK_MEMBERS = 1 << 1
PERM_ADMIN = 1 << 3
PERM_MANAGE_CHANNELS = 1 << 4
PERM_ADD_REACTIONS = 1 << 6
PERM_VIEW_CHANNEL = 1 << 10
PERM_SEND_MESSAGES = 1 << 11
PERM_MANAGE_MESSAGES = 1 << 13
PERM_EMBED_LINKS = 1 << 14
PERM_ATTACH_FILES = 1 << 15
PERM_READ_HISTORY = 1 << 16
PERM_EXT_EMOJIS = 1 << 18
PERM_CONNECT = 1 << 20
PERM_SPEAK = 1 << 21
PERM_USE_VAD = 1 << 25
PERM_MANAGE_ROLES = 1 << 28
PERM_USE_APP_CMDS = 1 << 31
PERM_MANAGE_THREADS = 1 << 34
PERM_PUBLIC_THREADS = 1 << 35
PERM_PRIVATE_THREADS = 1 << 36
PERM_SEND_IN_THREADS = 1 << 38
PERM_MODERATE_MEMBERS = 1 << 40

PERM_STANDARD = (
    PERM_CREATE_INVITE
    | PERM_ADD_REACTIONS
    | PERM_VIEW_CHANNEL
    | PERM_SEND_MESSAGES
    | PERM_EMBED_LINKS
    | PERM_ATTACH_FILES
    | PERM_READ_HISTORY
    | PERM_EXT_EMOJIS
    | PERM_CONNECT
    | PERM_SPEAK
    | PERM_USE_VAD
    | PERM_USE_APP_CMDS
    | PERM_PUBLIC_THREADS
    | PERM_SEND_IN_THREADS
)

PERM_BASIC = (
    PERM_VIEW_CHANNEL
    | PERM_SEND_MESSAGES
    | PERM_READ_HISTORY
    | PERM_ADD_REACTIONS
    | PERM_SEND_IN_THREADS
)

PERM_STAFF_MOD = (
    PERM_STANDARD
    | PERM_MANAGE_CHANNELS
    | PERM_MANAGE_MESSAGES
    | PERM_KICK_MEMBERS
    | PERM_MANAGE_THREADS
    | PERM_PRIVATE_THREADS
    | PERM_MODERATE_MEMBERS
)

PERM_HEAD_SCOUT = PERM_STAFF_MOD | PERM_MANAGE_ROLES

PERM_LEAD_LITE = (
    PERM_STANDARD
    | PERM_MANAGE_MESSAGES
    | PERM_MANAGE_THREADS
    | PERM_PRIVATE_THREADS
)


class DiscordAPI:
    def __init__(self, token: str):
        self.token = token.strip()
        self.base = "https://discord.com/api/v10"

    def req(self, method: str, path: str, body: dict | list | None = None):
        url = self.base + path
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "Authorization": f"Bot {self.token}",
            "User-Agent": "DashyAgencySetup (https://game-intel-dashboard.vercel.app, 1.0)",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        for attempt in range(6):
            r = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(r, timeout=20) as resp:
                    raw = resp.read()
                    time.sleep(0.35)
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                err_raw = e.read().decode("utf-8", errors="replace")
                if e.code == 429:
                    try:
                        retry_after = float(json.loads(err_raw).get("retry_after", 1.5))
                    except Exception:
                        retry_after = 1.5
                    wait = max(0.5, retry_after + 0.25)
                    print(f"  [429] rate-limited on {method} {path}, sleeping {wait:.2f}s...")
                    time.sleep(wait)
                    continue
                if e.code == 404 and method == "DELETE":
                    return None
                raise RuntimeError(f"HTTP {e.code} {method} {path}: {err_raw}") from e
        raise RuntimeError(f"Failed after retries: {method} {path}")


# Roles ordered highest -> lowest (below bot's SNipe role)
ROLES_SPEC = [
    ("👑 Founder", 0xF59E0B, True, True, PERM_ADMIN),
    ("🎯 Head of Scouting & Tickets", 0xEF4444, True, True, PERM_HEAD_SCOUT),
    ("📋 Staff Manager", 0xA855F7, True, True, PERM_STAFF_MOD),
    ("📣 Head of Marketing & Support", 0xEC4899, True, True, PERM_LEAD_LITE),
    ("⚙️ Tech & Backend Lead", 0x06B6D4, True, True, PERM_ADMIN),
    ("🤝 Partnerships Lead", 0x14B8A6, False, True, PERM_LEAD_LITE),
    ("🎓 Scout Trainer", 0xF97316, False, True, PERM_LEAD_LITE),
    ("🎫 Ticket Manager", 0xEAB308, False, True, PERM_LEAD_LITE),
    ("🏢 Partner Studio", 0xE11D48, True, True, PERM_STANDARD),
    ("🎮 Game Owner", 0x8B5CF6, True, False, PERM_STANDARD),
    ("🏆 Elite Scout", 0xFBBF24, True, True, PERM_STANDARD),
    ("🔍 Verified Scout", 0x3B82F6, True, True, PERM_STANDARD),
    ("📝 Trainee Scout", 0x60A5FA, True, False, PERM_STANDARD),
    ("⚡ Dashy Linked", 0x10B981, False, False, PERM_STANDARD),
    ("⚠️ Scout Probation", 0xDC2626, False, False, PERM_BASIC),
    ("👋 Member", 0x94A3B8, False, False, PERM_STANDARD),
    ("🤖 Bots", 0x475569, True, False, PERM_ADMIN),
]


def ow_role(role_id: str, allow: int = 0, deny: int = 0) -> dict:
    return {"id": role_id, "type": 0, "allow": str(allow), "deny": str(deny)}


def ow_member(user_id: str, allow: int = 0, deny: int = 0) -> dict:
    return {"id": user_id, "type": 1, "allow": str(allow), "deny": str(deny)}


def main():
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("DISCORD_TOKEN missing in .env")
    api = DiscordAPI(token)

    guild = api.req("GET", f"/guilds/{GUILD_ID}")
    print(f"Connected to target guild: {guild['name']} ({GUILD_ID})")

    # 1. Clean up default Polish starter channels
    existing_chans = api.req("GET", f"/guilds/{GUILD_ID}/channels")
    existing_ids = {c["id"] for c in existing_chans}
    for cid in DEFAULT_STARTER_IDS:
        if cid in existing_ids:
            api.req("DELETE", f"/channels/{cid}")
            print(f"Deleted starter channel {cid}")

    # 2. Create roles idempotently
    current_roles = api.req("GET", f"/guilds/{GUILD_ID}/roles")
    role_by_name = {r["name"]: r for r in current_roles}
    for name, color, hoist, mentionable, perms in ROLES_SPEC:
        if name in role_by_name:
            r = api.req("PATCH", f"/guilds/{GUILD_ID}/roles/{role_by_name[name]['id']}", {
                "name": name,
                "color": color,
                "hoist": hoist,
                "mentionable": mentionable,
                "permissions": str(perms),
            })
            role_by_name[name] = r
            print(f"Updated role: {name}")
        else:
            r = api.req("POST", f"/guilds/{GUILD_ID}/roles", {
                "name": name,
                "color": color,
                "hoist": hoist,
                "mentionable": mentionable,
                "permissions": str(perms),
            })
            role_by_name[name] = r
            print(f"Created role: {name} ({r['id']})")

    # Reposition roles cleanly below bot's managed SNipe role
    refreshed_roles = api.req("GET", f"/guilds/{GUILD_ID}/roles")
    bot_role = next((r for r in refreshed_roles if r.get("managed") and (r.get("tags") or {}).get("bot_id") == BOT_USER_ID), None)
    bot_pos = bot_role["position"] if bot_role else len(refreshed_roles)
    positions_payload = []
    # Highest role sits at bot_pos - 1, descending
    for idx, (name, *_rest) in enumerate(ROLES_SPEC):
        rid = role_by_name[name]["id"]
        target_pos = max(1, bot_pos - 1 - idx)
        positions_payload.append({"id": rid, "position": target_pos})
    api.req("PATCH", f"/guilds/{GUILD_ID}/roles", positions_payload)
    print(f"Positioned {len(positions_payload)} roles below bot role pos={bot_pos}")

    def R(name: str) -> str:
        return role_by_name[name]["id"]

    EVERYONE = GUILD_ID
    EXEC_ROLES = [
        "👑 Founder",
        "🎯 Head of Scouting & Tickets",
        "📋 Staff Manager",
        "📣 Head of Marketing & Support",
        "⚙️ Tech & Backend Lead",
        "🤝 Partnerships Lead",
        "🎓 Scout Trainer",
        "🎫 Ticket Manager",
    ]
    TOP_LEAD_ROLES = [
        "👑 Founder",
        "🎯 Head of Scouting & Tickets",
        "📋 Staff Manager",
        "📣 Head of Marketing & Support",
        "⚙️ Tech & Backend Lead",
    ]

    # 3. Assign roles to members
    member_assignments = {
        UID_DETRIX: ["👑 Founder", "🎯 Head of Scouting & Tickets", "🎓 Scout Trainer", "🎫 Ticket Manager"],
        UID_CODEVERSION: ["👑 Founder", "📋 Staff Manager", "🤝 Partnerships Lead", "🎓 Scout Trainer", "🎫 Ticket Manager"],
        UID_NEXXT: ["👑 Founder", "⚙️ Tech & Backend Lead", "🤝 Partnerships Lead", "⚡ Dashy Linked"],
        UID_EDDE: ["👑 Founder", "📣 Head of Marketing & Support", "🎫 Ticket Manager"],
        BOT_USER_ID: ["🤖 Bots"],
    }
    members = api.req("GET", f"/guilds/{GUILD_ID}/members?limit=200")
    members_by_id = {m["user"]["id"]: m for m in members}
    for uid, rnames in member_assignments.items():
        if uid not in members_by_id:
            print(f"Notice: user {uid} is not in guild {GUILD_ID} yet; skipping role assignment for now.")
            continue
        for rname in rnames:
            rid = R(rname)
            if rid not in members_by_id[uid]["roles"]:
                api.req("PUT", f"/guilds/{GUILD_ID}/members/{uid}/roles/{rid}")
        print(f"Assigned {len(rnames)} roles to {members_by_id[uid]['user']['username']} ({uid})")

    # 4. Define permission overwrites and create 8 categories + 28 channels
    READ_ONLY_PUBLIC = [
        ow_role(EVERYONE, allow=PERM_VIEW_CHANNEL | PERM_READ_HISTORY | PERM_ADD_REACTIONS,
                deny=PERM_SEND_MESSAGES | PERM_PUBLIC_THREADS | PERM_PRIVATE_THREADS),
        ow_member(BOT_USER_ID, allow=PERM_VIEW_CHANNEL | PERM_SEND_MESSAGES | PERM_EMBED_LINKS | PERM_ATTACH_FILES | PERM_MANAGE_MESSAGES | PERM_READ_HISTORY),
        *[ow_role(R(rn), allow=PERM_VIEW_CHANNEL | PERM_SEND_MESSAGES | PERM_EMBED_LINKS | PERM_ATTACH_FILES | PERM_MANAGE_MESSAGES | PERM_READ_HISTORY) for rn in TOP_LEAD_ROLES],
    ]

    TICKET_CAT_OW = [
        ow_role(EVERYONE, allow=PERM_VIEW_CHANNEL | PERM_READ_HISTORY | PERM_SEND_IN_THREADS | PERM_USE_APP_CMDS,
                deny=PERM_SEND_MESSAGES | PERM_PUBLIC_THREADS | PERM_PRIVATE_THREADS),
        ow_member(BOT_USER_ID, allow=PERM_VIEW_CHANNEL | PERM_SEND_MESSAGES | PERM_EMBED_LINKS | PERM_MANAGE_MESSAGES | PERM_MANAGE_THREADS | PERM_PRIVATE_THREADS | PERM_READ_HISTORY),
        *[ow_role(R(rn), allow=PERM_VIEW_CHANNEL | PERM_SEND_MESSAGES | PERM_EMBED_LINKS | PERM_MANAGE_MESSAGES | PERM_MANAGE_THREADS | PERM_SEND_IN_THREADS | PERM_READ_HISTORY) for rn in EXEC_ROLES],
    ]

    ACADEMY_CHAT = PERM_VIEW_CHANNEL | PERM_SEND_MESSAGES | PERM_EMBED_LINKS | PERM_ATTACH_FILES | PERM_READ_HISTORY | PERM_ADD_REACTIONS | PERM_SEND_IN_THREADS | PERM_PUBLIC_THREADS | PERM_USE_APP_CMDS
    ACADEMY_RO = PERM_VIEW_CHANNEL | PERM_READ_HISTORY | PERM_ADD_REACTIONS
    ACADEMY_CAT_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_member(BOT_USER_ID, allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES),
        ow_role(R("📝 Trainee Scout"), allow=ACADEMY_RO, deny=PERM_SEND_MESSAGES),
        ow_role(R("🔍 Verified Scout"), allow=ACADEMY_RO, deny=PERM_SEND_MESSAGES),
        ow_role(R("🏆 Elite Scout"), allow=ACADEMY_RO, deny=PERM_SEND_MESSAGES),
        *[ow_role(R(rn), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES) for rn in EXEC_ROLES],
    ]
    ACADEMY_QUESTIONS_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_member(BOT_USER_ID, allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES),
        ow_role(R("📝 Trainee Scout"), allow=ACADEMY_CHAT),
        ow_role(R("🔍 Verified Scout"), allow=ACADEMY_CHAT),
        ow_role(R("🏆 Elite Scout"), allow=ACADEMY_CHAT),
        *[ow_role(R(rn), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES) for rn in EXEC_ROLES],
    ]

    SCOUT_RO_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_role(R("📝 Trainee Scout"), deny=PERM_VIEW_CHANNEL),
        ow_member(BOT_USER_ID, allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES | PERM_MANAGE_THREADS),
        ow_role(R("🔍 Verified Scout"), allow=ACADEMY_RO | PERM_SEND_IN_THREADS, deny=PERM_SEND_MESSAGES),
        ow_role(R("🏆 Elite Scout"), allow=ACADEMY_RO | PERM_SEND_IN_THREADS, deny=PERM_SEND_MESSAGES),
        *[ow_role(R(rn), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES | PERM_MANAGE_THREADS) for rn in EXEC_ROLES],
    ]
    SCOUT_CHAT_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_role(R("📝 Trainee Scout"), deny=PERM_VIEW_CHANNEL),
        ow_member(BOT_USER_ID, allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES | PERM_MANAGE_THREADS),
        ow_role(R("🔍 Verified Scout"), allow=ACADEMY_CHAT),
        ow_role(R("🏆 Elite Scout"), allow=ACADEMY_CHAT),
        *[ow_role(R(rn), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES | PERM_MANAGE_THREADS) for rn in EXEC_ROLES],
    ]

    PARTNERS_RO_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_member(BOT_USER_ID, allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES),
        ow_role(R("🏢 Partner Studio"), allow=ACADEMY_RO, deny=PERM_SEND_MESSAGES),
        ow_role(R("🤝 Partnerships Lead"), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES),
        *[ow_role(R(rn), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES) for rn in TOP_LEAD_ROLES],
    ]
    PARTNERS_CHAT_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_member(BOT_USER_ID, allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES),
        ow_role(R("🏢 Partner Studio"), allow=ACADEMY_CHAT),
        ow_role(R("🤝 Partnerships Lead"), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES),
        *[ow_role(R(rn), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES) for rn in TOP_LEAD_ROLES],
    ]

    MARKETING_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_member(BOT_USER_ID, allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES),
        *[ow_role(R(rn), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES) for rn in TOP_LEAD_ROLES],
    ]

    STAFF_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_member(BOT_USER_ID, allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES | PERM_MANAGE_THREADS),
        *[ow_role(R(rn), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES | PERM_MANAGE_THREADS) for rn in EXEC_ROLES],
    ]

    FOUNDERS_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_member(BOT_USER_ID, allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES),
        *[ow_role(R(rn), allow=ACADEMY_CHAT | PERM_MANAGE_MESSAGES) for rn in TOP_LEAD_ROLES],
    ]

    VC_PERM = PERM_VIEW_CHANNEL | PERM_CONNECT | PERM_SPEAK | PERM_USE_VAD
    VC_CAT_OW = [ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL)]
    VC_SCOUT_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_role(R("🔍 Verified Scout"), allow=VC_PERM),
        ow_role(R("🏆 Elite Scout"), allow=VC_PERM),
        *[ow_role(R(rn), allow=VC_PERM) for rn in EXEC_ROLES],
    ]
    VC_TRAIN_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_role(R("📝 Trainee Scout"), allow=VC_PERM),
        ow_role(R("🔍 Verified Scout"), allow=VC_PERM),
        ow_role(R("🏆 Elite Scout"), allow=VC_PERM),
        *[ow_role(R(rn), allow=VC_PERM) for rn in EXEC_ROLES],
    ]
    VC_PARTNER_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        ow_role(R("🏢 Partner Studio"), allow=VC_PERM),
        ow_role(R("🤝 Partnerships Lead"), allow=VC_PERM),
        *[ow_role(R(rn), allow=VC_PERM) for rn in TOP_LEAD_ROLES],
    ]
    VC_STAFF_OW = [
        ow_role(EVERYONE, deny=PERM_VIEW_CHANNEL),
        *[ow_role(R(rn), allow=VC_PERM) for rn in EXEC_ROLES],
    ]

    SCHEMA = [
        ("📌 START HERE", READ_ONLY_PUBLIC, [
            ("👋┃welcome", 0, "Welcome to the Roblox Games Scouting Agency! Start here to read rules, meet leadership, or apply.", READ_ONLY_PUBLIC),
            ("📜┃rules", 0, "Agency standards, DM safety, and zero-tolerance policy for bad scouts (managed by @DETRIXpl).", READ_ONLY_PUBLIC),
            ("👥┃leadership-team", 0, "Agency Founders & Department Leads — who handles what and who to ping.", READ_ONLY_PUBLIC),
            ("📢┃announcements", 0, "Official agency updates, new partner studios, and commission promos.", READ_ONLY_PUBLIC),
            ("💰┃commission-and-payouts", 0, "How scout finder fees, deal structures, and payouts work.", READ_ONLY_PUBLIC),
        ]),
        ("🎫 TICKETS & APPLICATIONS", TICKET_CAT_OW, [
            ("🎫┃open-a-ticket", 0, "Click a button below to open a private ticket routed directly to the right lead!", TICKET_CAT_OW),
            ("📋┃application-info", 0, "How to become a Verified Scout and start earning commissions.", READ_ONLY_PUBLIC),
        ]),
        ("🎓 SCOUT ACADEMY", ACADEMY_CAT_OW, [
            ("📖┃scouting-playbook", 0, "Golden metrics, blocked IP/theme rules, and the daily scouting workflow.", ACADEMY_CAT_OW),
            ("💬┃dm-scripts-and-tips", 0, "Proven outreach scripts, anti-ban DM caps, and qualification questions.", ACADEMY_CAT_OW),
            ("🎓┃training-checklist", 0, "5-step certification checklist to unlock Verified Scout & Dashy access.", ACADEMY_CAT_OW),
            ("🙋┃training-and-questions", 0, "Ask questions about scouting, training, marketing, or analytics here!", ACADEMY_QUESTIONS_OW),
        ]),
        ("🎯 SCOUTING HUB", SCOUT_CHAT_OW, [
            ("⚡┃dashy-setup", 0, "Connect your Dashy account & learn the AI sniper bot slash commands.", SCOUT_RO_OW),
            ("🔥┃hot-leads-and-alerts", 0, "High-scoring Roblox games & breakout alerts from Dashy.", SCOUT_RO_OW),
            ("📊┃analytics-review", 0, "Share Creator Dashboard screenshots for team & AI review before studio submission.", SCOUT_CHAT_OW),
            ("💬┃scout-lounge", 0, "General chat for Verified & Elite Scouts.", SCOUT_CHAT_OW),
            ("🏆┃closed-deals", 0, "Celebrated buyouts, investments, and studio partnerships closed by our scouts!", SCOUT_RO_OW),
            ("🤖┃ask-the-bot", 0, "Use /scout, /find_discord, /ask, /dmmessage, /closer, and /snipe here.", SCOUT_CHAT_OW),
        ]),
        ("🤝 STUDIO PARTNERS", PARTNERS_CHAT_OW, [
            ("🏢┃partner-directory", 0, "Active partner studios, their acquisition criteria, and deal types.", PARTNERS_RO_OW),
            ("🤝┃partner-lounge", 0, "Direct lounge for Partner Studios and our Partnerships team.", PARTNERS_CHAT_OW),
            ("📦┃deal-flow-feed", 0, "Curated qualified Roblox games ready for acquisition or growth review.", PARTNERS_RO_OW),
        ]),
        ("📣 MARKETING & GROWTH", MARKETING_OW, [
            ("📣┃marketing-hq", 0, "Marketing campaigns, scout recruiting funnels, and social growth (@Edde_Analytics).", MARKETING_OW),
            ("🎨┃branding-and-assets", 0, "Banners, pitch decks, logos, and promo copy for outreach & recruitment.", MARKETING_OW),
        ]),
        ("🔒 STAFF & OPERATIONS", STAFF_OW, [
            ("💬┃staff-chat", 0, "Internal coordination across all leadership & staff roles.", STAFF_OW),
            ("🎫┃ticket-logs-and-qc", 0, "Scout quality control, strike tracking, and bad-scout removals (@DETRIXpl & @ȻØĐɆVɇɍsɨøꞐ).", STAFF_OW),
            ("🤝┃studio-outreach-ops", 0, "Pipeline for signing new Roblox studios & buyer partners (@ȻØĐɆVɇɍsɨøꞐ & @nexxt1).", STAFF_OW),
            ("⚙️┃tech-and-dashy-dev", 0, "Dashy dashboard, bot updates, and backend automation (@nexxt1).", STAFF_OW),
            ("👑┃founders-room", 0, "Executive room for Founders & Department Heads.", FOUNDERS_OW),
        ]),
        ("🔊 VOICE CHANNELS", VC_CAT_OW, [
            ("🎙️┃Scout Lounge VC", 2, "", VC_SCOUT_OW),
            ("🎓┃Training Room VC", 2, "", VC_TRAIN_OW),
            ("🤝┃Partner Meeting VC", 2, "", VC_PARTNER_OW),
            ("🔒┃Staff War Room VC", 2, "", VC_STAFF_OW),
        ]),
    ]

    existing_chans = api.req("GET", f"/guilds/{GUILD_ID}/channels")
    cats_by_name = {c["name"]: c for c in existing_chans if c["type"] == 4}
    chans_by_key = {(c.get("parent_id"), c["name"]): c for c in existing_chans if c["type"] != 4}
    created_chans: dict[str, dict] = {}

    for cat_pos, (cat_name, cat_ow, children) in enumerate(SCHEMA):
        if cat_name in cats_by_name:
            cat = api.req("PATCH", f"/channels/{cats_by_name[cat_name]['id']}", {
                "name": cat_name,
                "position": cat_pos,
                "permission_overwrites": cat_ow,
            })
            print(f"Updated category: {cat_name}")
        else:
            cat = api.req("POST", f"/guilds/{GUILD_ID}/channels", {
                "name": cat_name,
                "type": 4,
                "position": cat_pos,
                "permission_overwrites": cat_ow,
            })
            print(f"Created category: {cat_name}")
        cat_id = cat["id"]

        for ch_pos, (ch_name, ch_type, ch_topic, ch_ow) in enumerate(children):
            key = (cat_id, ch_name)
            payload = {
                "name": ch_name,
                "parent_id": cat_id,
                "position": ch_pos,
                "permission_overwrites": ch_ow,
            }
            if ch_type == 0 and ch_topic:
                payload["topic"] = ch_topic
            if key in chans_by_key:
                ch = api.req("PATCH", f"/channels/{chans_by_key[key]['id']}", payload)
                print(f"  Updated channel: {ch_name}")
            else:
                payload["type"] = ch_type
                ch = api.req("POST", f"/guilds/{GUILD_ID}/channels", payload)
                print(f"  Created channel: {ch_name} ({ch['id']})")
            created_chans[ch_name] = ch

    # 5. Update guild notification & system channel settings (keep server name untouched)
    welcome_ch_id = created_chans["👋┃welcome"]["id"]
    api.req("PATCH", f"/guilds/{GUILD_ID}", {
        "default_message_notifications": 1,  # Only @mentions
        "system_channel_id": welcome_ch_id,
    })
    print("Updated guild notifications (Only @mentions) and system channel -> #👋┃welcome")

    # 6. Helper to post embeds idempotently by footer marker
    def ensure_post(ch_name: str, marker: str, embeds: list[dict], content: str = "", components: list | None = None):
        cid = created_chans[ch_name]["id"]
        msgs = api.req("GET", f"/channels/{cid}/messages?limit=30") or []
        for m in msgs:
            if m.get("author", {}).get("id") == BOT_USER_ID:
                for emb in m.get("embeds") or []:
                    if marker in ((emb.get("footer") or {}).get("text") or ""):
                        patch_body: dict = {"embeds": embeds}
                        if content:
                            patch_body["content"] = content
                        if components is not None:
                            patch_body["components"] = components
                        api.req("PATCH", f"/channels/{cid}/messages/{m['id']}", patch_body)
                        print(f"  Updated post [{marker}] in {ch_name}")
                        return
        post_body: dict = {"embeds": embeds}
        if content:
            post_body["content"] = content
        if components is not None:
            post_body["components"] = components
        api.req("POST", f"/channels/{cid}/messages", post_body)
        print(f"  Posted [{marker}] in {ch_name}")

    def C(name: str) -> str:
        return f"<#{created_chans[name]['id']}>"

    # ---- #👋┃welcome ----
    ensure_post("👋┃welcome", "agency:welcome", [{
        "title": "🚀 Welcome to the Roblox Games Scouting Agency!",
        "color": 0xF59E0B,
        "description": (
            "We discover high-potential Roblox games, connect directly with game owners, and match them with "
            "vetted **Partner Studios** for **full buyouts, investments, or growth partnerships**.\n\n"
            "**🧭 Quick Navigation:**\n"
            f"• 📜 **Read the Rules:** {C('📜┃rules')}\n"
            f"• 👥 **Meet Leadership:** {C('👥┃leadership-team')}\n"
            f"• 💰 **Commission & Payouts:** {C('💰┃commission-and-payouts')}\n"
            f"• 📋 **Become a Scout:** {C('📋┃application-info')}\n"
            f"• 🎫 **Open a Ticket / Apply / Partner:** {C('🎫┃open-a-ticket')}"
        ),
        "footer": {"text": "agency:welcome • Quality Scouting · Verified Deals · Fast Payouts"},
    }])

    # ---- #📜┃rules ----
    ensure_post("📜┃rules", "agency:rules", [{
        "title": "📜 Agency Rules & Scout Quality Standards",
        "color": 0xEF4444,
        "description": (
            "Every scout represents our agency to game owners and partner studios. "
            f"Scout quality & removals are strictly enforced by <@{UID_DETRIX}> & <@{UID_CODEVERSION}>.\n\n"
            "**1. 🚫 Zero Spam / Anti-Ban Discipline**\n"
            "Follow DM limits strictly (max ~10/day main, 5–10/12h alts, 3–5 min gaps). Never harass or mass-copy-paste devs.\n\n"
            "**2. 🎯 No Lead Stealing or Double-DMing**\n"
            "Always claim leads in Dashy before/when reaching out. Stealing another scout's active conversation = instant removal.\n\n"
            "**3. 📊 Real Data Only — No Fake Screenshots**\n"
            "Never fabricate analytics, CCU, or owner consent. Submit complete Creator Dashboard packs.\n\n"
            "**4. 🛡️ Strict Content & IP Filter**\n"
            "No stolen/modded kits, no copyrighted anime/brand IP, and strictly no Halloween, Christmas, Easter, Thanksgiving, or religious/idolatry themes.\n\n"
            "**5. 🤝 Confidentiality & Professionalism**\n"
            "Never leak partner studio budgets, offer terms, or internal Dashy tools outside the agency.\n\n"
            "**⚖️ Enforcement Policy:**\n"
            "• **Strike 1–2:** Assigned `⚠️ Scout Probation` + mandatory re-training.\n"
            "• **Strike 3 / Major Violation:** Immediate removal (`Kick/Ban`) from the agency — all bad scouts go out."
        ),
        "footer": {"text": "agency:rules • Enforced by Head of Scouting & Staff Management"},
    }])

    # ---- #👥┃leadership-team ----
    ensure_post("👥┃leadership-team", "agency:leadership", [{
        "title": "👥 Agency Leadership & Department Directory",
        "color": 0x6366F1,
        "description": "Know exactly who runs each part of the agency and who to ping or ticket:",
        "fields": [
            {
                "name": "🎯 Head of Scouting & Tickets — @DETRIXpl",
                "value": (
                    f"<@{UID_DETRIX}>\n"
                    "• Managing all scout tickets & lead reviews\n"
                    "• Recruiting new scouts into the agency\n"
                    "• Ensuring every scout is well-trained & filtering all bad scouts out"
                ),
                "inline": False,
            },
            {
                "name": "📣 Head of Marketing & Support — @Edde_Analytics",
                "value": (
                    f"<@{UID_EDDE}>\n"
                    "• Answering scout & overall agency questions\n"
                    "• Running marketing, outreach campaigns & brand growth"
                ),
                "inline": False,
            },
            {
                "name": "📋 Staff Manager & Partnerships — @ȻØĐɆVɇɍsɨøꞐ",
                "value": (
                    f"<@{UID_CODEVERSION}>\n"
                    "• Signing & onboarding Roblox Studios to partner with us\n"
                    "• Training scouts & managing staff operations (and everything else not written!)"
                ),
                "inline": False,
            },
            {
                "name": "⚙️ Tech, Dashy & Partnerships Lead — @nexxt1",
                "value": (
                    f"<@{UID_NEXXT}>\n"
                    "• Managing the Dashy dashboard, AI sniper, bot & backend infrastructure\n"
                    "• Signing partner studios & automating deal workflows"
                ),
                "inline": False,
            },
        ],
        "footer": {"text": "agency:leadership • Use #🎫┃open-a-ticket for fast routed support"},
    }])

    # ---- #💰┃commission-and-payouts ----
    ensure_post("💰┃commission-and-payouts", "agency:payouts", [{
        "title": "💰 Commissions, Deal Types & Payout Process",
        "color": 0x10B981,
        "description": (
            "Our agency works across three core Roblox deal structures with our Partner Studios:\n\n"
            "**1. 🏷️ Full Game Buyout (Acquisition)**\n"
            "Owner sells 100% of the game & IP for an upfront lump sum.\n\n"
            "**2. 📈 Growth Partnership (Keep & Scale)**\n"
            "Studio provides UA, thumbnails, live-ops & monetization redesign while the owner keeps ownership/rev-share.\n\n"
            "**3. 💵 Minority / Majority Investment**\n"
            "Studio funds development or marketing in exchange for an agreed equity stake.\n\n"
            "**✅ How Payouts Work:**\n"
            "• Claim your lead in **Dashy** and submit the full analytics pack via a **🎮 Submit a Game / Deal** ticket.\n"
            "• Once a Partner Studio closes & funds the deal, scout finder commission is distributed promptly by leadership.\n"
            "• Never quote a purchase price to a game owner before leadership/studio review!"
        ),
        "footer": {"text": "agency:payouts • Questions? Open a ❓ Scout & General Questions ticket"},
    }])

    # ---- #🎫┃open-a-ticket (Interactive Hub!) ----
    ticket_components = [
        {
            "type": 1,
            "components": [
                {"type": 2, "style": 1, "label": "Apply to be a Scout", "emoji": {"name": "📝"}, "custom_id": "agency:ticket:open:apply"},
                {"type": 2, "style": 3, "label": "Submit a Game / Deal", "emoji": {"name": "🎮"}, "custom_id": "agency:ticket:open:deal"},
                {"type": 2, "style": 2, "label": "Studio Partnership", "emoji": {"name": "🏢"}, "custom_id": "agency:ticket:open:studio"},
            ],
        },
        {
            "type": 1,
            "components": [
                {"type": 2, "style": 2, "label": "Scout & General Questions", "emoji": {"name": "❓"}, "custom_id": "agency:ticket:open:question"},
                {"type": 2, "style": 1, "label": "Dashy & Tech Support", "emoji": {"name": "⚙️"}, "custom_id": "agency:ticket:open:tech"},
                {"type": 2, "style": 4, "label": "Report a Bad Scout", "emoji": {"name": "🚨"}, "custom_id": "agency:ticket:open:report"},
            ],
        },
    ]
    ensure_post(
        "🎫┃open-a-ticket",
        "agency:ticket_hub",
        [{
            "title": "🎫 Agency Ticket Hub — Choose Your Category",
            "color": 0x5865F2,
            "description": (
                "Click one of the buttons below to open a **private ticket thread** routed directly to the right lead:\n\n"
                f"📝 **Apply to be a Scout** → Reviewed by <@{UID_DETRIX}> & <@{UID_CODEVERSION}>\n"
                f"🎮 **Submit a Game / Deal** → Reviewed by <@{UID_DETRIX}>, <@{UID_CODEVERSION}> & <@{UID_NEXXT}>\n"
                f"🏢 **Studio Partnership** → Handled by <@{UID_CODEVERSION}> & <@{UID_NEXXT}>\n"
                f"❓ **Scout & General Questions** → Answered by <@{UID_EDDE}> & <@{UID_DETRIX}>\n"
                f"⚙️ **Dashy & Tech Support** → Handled by <@{UID_NEXXT}>\n"
                f"🚨 **Report a Bad Scout** → Confidential review by <@{UID_DETRIX}> & <@{UID_CODEVERSION}>"
            ),
            "footer": {"text": "agency:ticket_hub • Private threads · Instant staff routing"},
        }],
        components=ticket_components,
    )

    # ---- #📋┃application-info ----
    ensure_post("📋┃application-info", "agency:apply_info", [{
        "title": "📋 How to Join as a Roblox Game Scout",
        "color": 0x3B82F6,
        "description": (
            "**What we look for:**\n"
            "• Consistent daily outreach (10+ quality DMs/day)\n"
            "• Ability to follow our scouting playbook, quality filters & anti-ban rules\n"
            "• Coachable attitude during `📝 Trainee Scout` onboarding\n\n"
            "**Progression Path:**\n"
            "1️⃣ **Apply** in " + C("🎫┃open-a-ticket") + " (`📝 Apply to be a Scout`)\n"
            "2️⃣ **Get `📝 Trainee Scout`** — complete the 5-step training in `🎓 SCOUT ACADEMY`\n"
            "3️⃣ **Earn `🔍 Verified Scout`** — unlock `🎯 SCOUTING HUB`, Dashy Sniper & live alerts\n"
            "4️⃣ **Reach `🏆 Elite Scout`** — top deal closers get priority leads & higher bonuses!"
        ),
        "footer": {"text": "agency:apply_info • Scout recruitment led by @DETRIXpl"},
    }])

    # ---- #📖┃scouting-playbook ----
    ensure_post("📖┃scouting-playbook", "agency:playbook", [{
        "title": "📖 Official Agency Scouting Playbook",
        "color": 0xF97316,
        "fields": [
            {
                "name": "🎯 Golden Acquisition Criteria",
                "value": (
                    "• **CCU:** `300+` live players (or `40+` CCU with `1.5+` efficiency for Early Gems)\n"
                    "• **Visits:** `100,000 – 999,999` visits (under 1M target)\n"
                    "• **Efficiency:** `1.5+` CCU per 1K visits (`1,500+` CCU per 1M visits)\n"
                    "• **Retention & Revenue:** Home Recs **D1 > 15%** (`20%+` is top-tier!) & **ARPDAU > 0.50**"
                ),
                "inline": False,
            },
            {
                "name": "🚫 Instant Skip / Auto-Decline",
                "value": (
                    "• Reskinned kits with zero twist, dead golden ratio, or not updated in 2+ weeks\n"
                    "• Copyright/anime/brand IP games\n"
                    "• Halloween, Christmas, Easter, Thanksgiving, or religious/idolatry themes"
                ),
                "inline": False,
            },
            {
                "name": "📸 Required Analytics Screenshot Pack",
                "value": (
                    "1. Daily Overview Benchmarks\n"
                    "2. Hourly Revenue & Creator Rewards\n"
                    "3. Acquisition (Home Recs — full page)\n"
                    "4. Retention (full page D1/D7/D30)\n"
                    "5. Demographics"
                ),
                "inline": False,
            },
        ],
        "footer": {"text": "agency:playbook • Incomplete packs get ignored by studios"},
    }])

    # ---- #💬┃dm-scripts-and-tips ----
    ensure_post("💬┃dm-scripts-and-tips", "agency:scripts", [{
        "title": "💬 Outreach DM Rules & Qualification Flow",
        "color": 0x60A5FA,
        "description": (
            "**🛡️ Anti-Ban DM Pacing:**\n"
            "• Main Discord: ~10 DMs per 24h · Alt accounts: 5–10 per 12h · Wait 3–5 mins between DMs.\n"
            "• Always use **one specific compliment** about their game before asking if they are the owner.\n\n"
            "**❓ 3 Qualification Questions (Ask in Order):**\n"
            "1️⃣ Are you open to acquisition offers or a growth partnership?\n"
            "2️⃣ Have other studios reached out yet, and what did they offer?\n"
            "3️⃣ Can you add me to the analytics viewer role or send Creator Dashboard screenshots?\n\n"
            "**⚠️ Golden Rule:** Never quote a price first! Collect the full stats pack and submit via `🎮 Submit a Game / Deal`."
        ),
        "footer": {"text": "agency:scripts • Use /dmmessage & /closer in #🤖┃ask-the-bot"},
    }])

    # ---- #🎓┃training-checklist ----
    ensure_post("🎓┃training-checklist", "agency:training", [{
        "title": "🎓 Trainee Scout → Verified Scout Checklist",
        "color": 0xA855F7,
        "description": (
            f"Complete these 5 steps with <@{UID_DETRIX}> & <@{UID_CODEVERSION}> to graduate:\n\n"
            "☐ **Step 1:** Read " + C("📜┃rules") + " and " + C("📖┃scouting-playbook") + "\n"
            "☐ **Step 2:** Learn the 6 Roblox Home Feed ranking signals & D1/QPTR benchmarks\n"
            "☐ **Step 3:** Practice finding 3 qualified games + owner Discords (`/scout` & `/find_discord`)\n"
            "☐ **Step 4:** Submit 3 sample DM openers in " + C("🙋┃training-and-questions") + " for trainer review\n"
            "☐ **Step 5:** Link your Dashy account & pass final trainer sign-off → receive `🔍 Verified Scout`!"
        ),
        "footer": {"text": "agency:training • Well-trained scouts close more deals"},
    }])

    # ---- #⚡┃dashy-setup ----
    ensure_post(
        "⚡┃dashy-setup",
        "agency:dashy_setup",
        [{
            "title": "⚡ Dashy Dashboard & Bot Command Guide",
            "color": 0x06B6D4,
            "description": (
                f"**🌐 Website Dashboard:** {SITE_URL}\n"
                f"Need an invite code or login fix? Open an **⚙️ Dashy & Tech Support** ticket for <@{UID_NEXXT}>.\n\n"
                "**🤖 Essential Slash Commands:**\n"
                "• `/scout <roblox_link>` — Full game evaluation, efficiency & AI score\n"
                "• `/find_discord <link>` — Legal owner Discord & group staff finder\n"
                "• `/snipe` — Browse live sniper views (Rare finds, Early gems, Rising fast)\n"
                "• `/dmmessage` — Generate tailored anti-ban outreach scripts\n"
                "• `/closer` — Negotiation reply helper when a dev hesitates\n"
                "• `/analytics` — Analyze & post Creator Dashboard screenshots\n"
                "• `/ask` — Ask Gemini AI Scout any question or analyze screenshots"
            ),
            "footer": {"text": "agency:dashy_setup • Powered by Dashy Tech"},
        }],
        components=[{
            "type": 1,
            "components": [{
                "type": 2,
                "style": 5,
                "label": "Open Dashy Dashboard",
                "emoji": {"name": "⚡"},
                "url": SITE_URL,
            }],
        }],
    )

    # ---- #🏢┃partner-directory ----
    ensure_post("🏢┃partner-directory", "agency:partners", [{
        "title": "🏢 Partner Studio Directory & Deal Fit",
        "color": 0xE11D48,
        "description": (
            f"Managed by <@{UID_CODEVERSION}> & <@{UID_NEXXT}>.\n\n"
            "• **🏷️ Buyout Buyers** — Best for owners looking for a clean 100% exit or majority sale.\n"
            "• **📈 Growth Operators** — Best for owners who want to keep their game while scaling UA, thumbnails, & monetization.\n"
            "• **💵 Seed / Trend Funds** — Best for rising trend formats (`+1`, `Steal a`, `Tower`, `Evolution`, `Bridge`).\n\n"
            "*Studios: use `🏢 Studio Partnership` in " + C("🎫┃open-a-ticket") + " to update your buying criteria or deal feed.*"
        ),
        "footer": {"text": "agency:partners • Keep partner criteria confidential"},
    }])

    # ---- #📣┃marketing-hq ----
    ensure_post("📣┃marketing-hq", "agency:marketing", [{
        "title": "📣 Marketing & Growth HQ",
        "color": 0xEC4899,
        "description": (
            f"Led by <@{UID_EDDE}> (`@Edde_Analytics`).\n\n"
            "• Scout recruitment funnels & social promo campaigns\n"
            "• Case studies & closed-deal highlights for dev credibility\n"
            "• Branding assets & outreach landing copy stored in " + C("🎨┃branding-and-assets")
        ),
        "footer": {"text": "agency:marketing • Growth & Brand Operations"},
    }])

    # ---- #🎫┃ticket-logs-and-qc ----
    ensure_post("🎫┃ticket-logs-and-qc", "agency:qc", [{
        "title": "🎫 Scout Quality Control & Bad-Scout Removal Log",
        "color": 0xDC2626,
        "description": (
            f"Supervised by <@{UID_DETRIX}> & <@{UID_CODEVERSION}>.\n\n"
            "**Use this channel to log:**\n"
            "• ⚠️ **Probation Warnings** — Incomplete stats packs, poor DM etiquette, missed follow-ups\n"
            "• 🚫 **Removals / Bans** — Spamming devs, lead theft, fake screenshots, leaking studio info\n"
            "• 🎓 **Graduations** — `📝 Trainee Scout` → `🔍 Verified Scout` promotions"
        ),
        "footer": {"text": "agency:qc • Zero tolerance for bad scouts"},
    }])

    # ---- #💬┃staff-chat ----
    ensure_post("💬┃staff-chat", "agency:staff_kickoff", [{
        "title": "✅ Agency Discord Server Ready!",
        "color": 0x10B981,
        "description": (
            "All roles, categories, permissions, playbooks, and the 6-category interactive Ticket Hub are live!\n\n"
            f"• <@{UID_DETRIX}> — Head of Scouting & Tickets + Scout Trainer + Ticket Manager\n"
            f"• <@{UID_CODEVERSION}> — Staff Manager + Partnerships Lead + Scout Trainer + Ticket Manager\n"
            f"• <@{UID_NEXXT}> — Tech & Backend Lead + Partnerships Lead + Dashy Linked\n"
            f"• <@{UID_EDDE}> — **Pending join:** not in this server yet — once `@Edde_Analytics` joins, assign "
            "`👑 Founder`, `📣 Head of Marketing & Support`, and `🎫 Ticket Manager` (or re-run `setup_agency_server.py`)."
        ),
        "footer": {"text": "agency:staff_kickoff • Ready for launch"},
    }])

    print("Agency server setup complete!")


if __name__ == "__main__":
    main()

