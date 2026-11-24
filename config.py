import os
from dotenv import load_dotenv

load_dotenv(encoding="utf-8-sig")
for _k in list(os.environ):
    if _k.startswith("\ufeff"):
        os.environ.setdefault(_k.lstrip("\ufeff"), os.environ[_k])

_SYNC_ENV_KEYS = (
    "GEMINI_API_KEY", "GEMINI_API_KEYS", "GEMINI_MODEL",
    "GROQ_API_KEY", "GITHUB_MODELS_TOKEN", "CEREBRAS_API_KEY",
    "MISTRAL_API_KEY", "GLM_API_KEY", "OPENROUTER_API_KEY",
    "OPENROUTER_MODELS", "ANTHROPIC_API_KEY", "ROBLOX_API_KEY",
    "N8N_KEY", "SCOUT_NAME", "DISCORD_TAG_USER", "DISCORD_ALLOWED", "DISCORD_USERS",
    "SCOUT_CHANNEL_ID", "DEALS_CHANNEL_ID", "HELP_CHANNEL_ID", "WELCOME_CHANNEL_ID", "TICKETS_CHANNEL_ID",
)


def _sync_or_load_cloud_env() -> None:
    """Keep Vercel and local .env in sync via private Turso app_kv (never committed to git)."""
    if not (os.getenv("TURSO_DATABASE_URL") and os.getenv("TURSO_AUTH_TOKEN")):
        return
    try:
        import json
        import cloud_db
        t = cloud_db.connect()
        if not t:
            return
        t.executescript("CREATE TABLE IF NOT EXISTS app_kv(key TEXT PRIMARY KEY, value TEXT)")
        if os.environ.get("VERCEL"):
            row = t.execute("SELECT value FROM app_kv WHERE key='env_ai_keys'").fetchone()
            if row and row[0]:
                for k, v in json.loads(row[0]).items():
                    if v and not os.getenv(k):
                        os.environ[k] = str(v)
        else:
            payload = {k: os.getenv(k, "").strip() for k in _SYNC_ENV_KEYS if os.getenv(k, "").strip()}
            if payload:
                t.execute(
                    "INSERT INTO app_kv(key, value) VALUES('env_ai_keys', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (json.dumps(payload),),
                )
    except Exception as e:
        print("config cloud env sync notice:", e)


if not os.environ.get("VERCEL") or not os.getenv("GEMINI_API_KEY"):
    _sync_or_load_cloud_env()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
SCOUT_CHANNEL_ID = int(os.getenv("SCOUT_CHANNEL_ID") or 1569749508794093708)
DEALS_CHANNEL_ID = int(os.getenv("DEALS_CHANNEL_ID") or 1569080383457464472)
HELP_CHANNEL_ID = int(os.getenv("HELP_CHANNEL_ID") or 1573287832976494642)  # #ask-the-bot: questions get a thread + AI answer
HELP_ROLES = {r.strip().lower() for r in (os.getenv("HELP_ROLES") or "Admin,Verified").split(",") if r.strip()}
WELCOME_CHANNEL_ID = int(os.getenv("WELCOME_CHANNEL_ID") or 1573285726924308520)  # "Connect account" panel
TICKETS_CHANNEL_ID = int(os.getenv("TICKETS_CHANNEL_ID") or 1574098756947812552)  # "#tickets" support channel
VERIFIED_ROLE = os.getenv("VERIFIED_ROLE", "Verified")   # given after linking a site account; unlocks AI features
SITE_URL = os.getenv("SITE_URL", "https://game-intel-dashboard.vercel.app")
DISCORD_TAG_USER = os.getenv("DISCORD_TAG_USER", "1382710069459812432")  # User to tag in Discord for section alerts
SCOUT_NAME = os.getenv("SCOUT_NAME", "Your Name")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
# Free models, tried in order (OpenRouter falls back automatically)
OPENROUTER_MODELS = [m.strip() for m in os.getenv(
    "OPENROUTER_MODELS",
    "google/gemma-4-31b-it:free,nvidia/nemotron-3.5-super-vl:free,google/gemma-4-26b-a4b-it:free").split(",")]
SCAN_INTERVAL_MIN = int(os.getenv("SCAN_INTERVAL_MIN") or 30)
WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.getenv("PORT", os.getenv("WEB_PORT", "8080")))
# Official Roblox Open Cloud API Key (authorized, 100% compliant with Roblox TOS)
ROBLOX_API_KEY = os.getenv("ROBLOX_API_KEY", "").strip()

# ---------- Golden Acquisition & Scouting Rules ----------
# Criteria: 300+ CCU | 100K-1M Visits | HR D1 > 15% | HR ARPDAU > 0.5
MIN_CCU = 300                 # strictly 300+ CCU
MIN_VISITS = 100_000          # strictly 100K+ Visits
MAX_VISITS = 999_999          # strictly LESS THAN 1M visits (target: 100K - 999,999)
MIN_EFF = 1.5                 # strictly 1.5+ CCU per 1K visits (1,500+ CCU per 1M visits)
MIN_HR_D1 = 0.15              # Home Recommendations D1 Retention above 15%+
MIN_HR_ARPDAU = 0.50          # Home Recommendations ARPDAU 0.5+
RATIO_HOT = 1000              # new & exploding
RATIO_GOOD = 300              # healthy
RATIO_BORDERLINE = 150        # moderate
BIG_CCU = 3000                # big games get a softer ratio requirement
HUGE_CCU = 15000              # top games pass ratio check, but STILL must be <= MAX_VISITS

# ---------------- Religious, Idolatry & Holiday Filters (עבודה זרה / צלב / דלעת) ----------------
BLOCKED_SYMBOLS = [
    # Crosses & Christian symbols
    "✝", "✝️", "✞", "✟", "†", "‡", "☦", "☨", "✠", "⛪",
    # Halloween & Pumpkins
    "🎃", "👻", "🦇", "🧙", "🧙‍♂️", "🧙‍♀️", "🧛", "🧟",
    # Christmas, Thanksgiving & Christian/Pagan holidays
    "🎅", "🤶", "🎄", "🦃",
    # Demonic & Occult
    "⛧", "🔯", "😈", "👿", "🧿",
]

import re

# Strict word-boundary regex so we never match innocent words like 'adventure', 'switch', 'difficult', 'talent', 'lent'
RELIGIOUS_AND_HOLIDAY_REGEX = re.compile(
    r"\b("
    # Crosses & Christianity / Christian events
    r"cross|crosses|crucifix|crucifixion|christian|christianity|christ|jesus|church|churches|bible|biblical|vatican|cathedral|chapel|priest|pope|monk|nun|rosary|gospel|saint|saints|altar|baptism|communion|eucharist|resurrection|nativity|messiah|"
    # Halloween & Pumpkins / Halloween events & updates (including misspellings)
    r"pumpkin|pumpkins|halloween|haloween|hallowen|hallween|hallow's\s+eve|all\s+hallows|jack-o-lantern|jack\s+o\s+lantern|trick\s+or\s+treat|trick-or-treat|spooky|spook|samhain|day\s+of\s+the\s+dead|dia\s+de\s+los\s+muertos|haunted\s+event|haunted\s+update|ghost\s+event|ghost\s+update|"
    # Christmas, Easter, Thanksgiving, Valentine's, St. Patrick's & Christian/Pagan holiday events & updates
    r"christmas|christmass|xmas|x-mas|santa|santa\s+claus|father\s+christmas|st\.?\s*nick|saint\s+nick|noel|yuletide|advent\s+calendar|advent\s+event|advent\s+update|krampus|grinch|easter|easter\s+egg|easter\s+bunny|good\s+friday|palm\s+sunday|ash\s+wednesday|pentecost|epiphany|thanksgiving|st\.?\s*patrick|st\.?\s*valentine|valentine'?s\s+day|valentine'?s\s+event|valentine'?s\s+update|holiday\s+event|holiday\s+update|holiday\s+pass|xmas\s+event|xmas\s+update|winter\s+holiday|"
    # Idolatry, Demonic, Occult & Witchcraft (עבודה זרה)
    r"idolatry|idol|idols|pagan|paganism|occult|pentagram|satan|satanic|lucifer|devil|demonic|demon|demons|witchcraft|witch|witches|coven|cult|cultist|deity|goddess|shrine|"
    r"zeus|odin|poseidon|anubis|buddha|buddhism|hindu|shiva|vishnu|krishna|"
    # Hebrew terms
    r"צלב|נוצרי|נוצרים|ישו|כנסייה|דלעת|האלווין|חג המולד|סנטה|עבודה זרה|אליל|אלילים|פסל|שטן|כשפים|מכשפה"
    r")\b",
    re.IGNORECASE
)

# Auto-decline keywords (copyright / IP / banned genres). Matched on the name, case-insensitive.
BLOCKED_KEYWORDS = [
    "mount",  # Mount games - auto decline
    "pokemon", "pokémon", "pikachu", "minecraft", "fortnite", "mario", "sonic",
    "naruto", "one piece", "dragon ball", "dbz", "bleach", "jujutsu", "demon slayer",
    "my hero academia", "attack on titan", "jojo", "hunter x hunter", "chainsaw man",
    "spongebob", "disney", "marvel", "spider-man", "spiderman", "batman", "dc comics",
    "star wars", "harry potter", "lego", "barbie", "shrek", "skibidi", "squid game",
    "fnaf", "five nights", "poppy playtime", "sans", "undertale", "among us",
    "gta", "call of duty", "valorant", "zelda", "digimon", "yu-gi-oh", "godzilla",
    "transformers", "hello kitty", "peppa", "paw patrol", "rainbow friends",
]


def check_blocked(name: str, desc: str = "") -> tuple[bool, str | None]:
    """
    Checks if a game contains blocked IP, idolatry / religious symbols,
    crosses, pumpkins, Christmas, or demonic/occult content.
    Returns (True, reason) if blocked, otherwise (False, None).
    """
    text = f"{name or ''} {desc or ''}"

    # 1. Check exact symbols / emojis in title or description
    for sym in BLOCKED_SYMBOLS:
        if sym in text:
            return True, f"Idolatry/Holiday symbol: '{sym}'"

    # 2. Check strict religious & holiday word boundaries in title or description
    m = RELIGIOUS_AND_HOLIDAY_REGEX.search(text)
    if m:
        return True, f"Religious/Holiday/Idolatry keyword: '{m.group(0)}'"

    # 3. Check copyright / IP / mount keywords in game title
    name_low = (name or "").lower()
    for kw in BLOCKED_KEYWORDS:
        if kw in name_low:
            return True, f"Blocked keyword/IP/Mount: '{kw}'"

    return False, None




# ---------------- Editable settings (Settings page) ----------------
# key: (config attribute, type, label, help, group). Values saved in the DB override the defaults above.
SCAN_INTERVAL_MIN = SCAN_INTERVAL_MIN
FOLLOWUP_AFTER_DAYS = 3
MAX_FOLLOWUPS = 2
MAIN_DM_CAP = 10          # per 24h
ALT_DM_CAP = 5            # per 12h
DM_GAP_MIN = 3            # minutes between DMs
DM_GAP_MAX = 5
EXTRA_BLOCKED = ""        # comma-separated extra words to auto-decline
DEAD_CHECK = True         # golden-ratio dead-game filter
HOT_PICK_SCORE = 88       # AI score that triggers an instant Discord ping (0 = off)

SETTINGS = {
    "SCOUT_NAME":          (str,   "Your scout name", "Used in DM scripts and tickets.", "You"),
    "MIN_CCU":             (int,   "Minimum CCU", "Games below this are never shown.", "What counts as a lead"),
    "MIN_VISITS":          (int,   "Minimum total visits", "", "What counts as a lead"),
    "MAX_VISITS":          (int,   "Maximum total visits", "The guide accepts big old games too (e.g. 4000 CCU / 25M). Raise this to include them; the dead-game check still filters dying ones.", "What counts as a lead"),
    "MIN_EFF":             (float, "Minimum CCU per 1K visits", "Games with a lower CCU-to-visits ratio (e.g. 1.5 = 1,500 CCU per 1M visits) are automatically removed from all feeds and queues.", "What counts as a lead"),
    "DEAD_CHECK":          (bool,  "Dead-game filter (golden ratio)", "Auto-declines games with too few players for their size.", "What counts as a lead"),
    "EXTRA_BLOCKED":       (str,   "Extra blocked words", "Comma-separated. Any game whose name contains one is auto-declined.", "What counts as a lead"),
    "SCAN_INTERVAL_MIN":   (int,   "Auto-scan every (minutes)", "Discord bot only; takes effect after restart.", "Scanning"),
    "HOT_PICK_SCORE":      (int,   "Ping me for AI picks scoring at least", "When the bot finds a new game the AI scores this high, it tags you right away. The first scout to reach an owner usually wins. 0 = off.", "Scanning"),
    "MAIN_DM_CAP":         (int,   "Main account: DMs per 24h", "Guide: stick to ~10 (max ~20).", "Discord safety"),
    "ALT_DM_CAP":          (int,   "Alt account: DMs per 12h", "Guide: 5-10.", "Discord safety"),
    "DM_GAP_MIN":          (int,   "Min minutes between DMs", "Guide: 3-5 minutes.", "Discord safety"),
    "DM_GAP_MAX":          (int,   "Max minutes between DMs", "", "Discord safety"),
    "FOLLOWUP_AFTER_DAYS": (int,   "Follow up after (days)", "Devs can take up to a week to reply.", "Follow-ups"),
    "MAX_FOLLOWUPS":       (int,   "Max follow-ups per lead", "", "Follow-ups"),
}
_DEFAULTS = {k: globals()[k] for k in SETTINGS}


def apply_setting(key: str, raw) -> None:
    typ = SETTINGS[key][0]
    if raw is None or raw == "":
        val = _DEFAULTS[key]
    elif typ is bool:
        val = str(raw).lower() in ("1", "true", "yes", "on")
    else:
        val = typ(raw)
    globals()[key] = val


_orig_check_blocked = check_blocked


def check_blocked(name: str, desc: str = "") -> tuple[bool, str | None]:
    blk, why = _orig_check_blocked(name, desc)
    if blk:
        return blk, why
    low = (name or "").lower()
    for w in (x.strip().lower() for x in EXTRA_BLOCKED.split(",")):
        if w and w in low:
            return True, f"Your blocked word: '{w}'"
    return False, None


# ---------------- Speed: remember blocked-word checks ----------------
import functools as _ft

_check_blocked_uncached = check_blocked


@_ft.lru_cache(maxsize=50000)
def _check_blocked_cached(name: str, desc: str, extra: str):
    return _check_blocked_uncached(name, desc)


def check_blocked(name: str, desc: str = "") -> tuple[bool, str | None]:
    # EXTRA_BLOCKED is part of the key, so editing your blocked words in Settings takes effect at once
    return _check_blocked_cached(name or "", desc or "", EXTRA_BLOCKED)
