import os
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "")
SCOUT_CHANNEL_ID = int(os.getenv("SCOUT_CHANNEL_ID") or 0)
DEALS_CHANNEL_ID = int(os.getenv("DEALS_CHANNEL_ID") or 1569080383457464472)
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
    "✝", "✝️", "✞", "✟", "†", "‡", "☦", "☨", "✠",
    # Halloween & Pumpkins
    "🎃", "👻", "🦇", "🧙", "🧙‍♂️", "🧙‍♀️", "🧛", "🧟",
    # Christmas & Pagan holidays
    "🎅", "🤶", "🎄",
    # Demonic & Occult
    "⛧", "🔯", "😈", "👿", "🧿",
]

import re

# Strict word-boundary regex so we never match innocent words like 'adventure', 'switch', 'difficult', 'talent'
RELIGIOUS_AND_HOLIDAY_REGEX = re.compile(
    r"\b("
    # Crosses & Christianity
    r"cross|crosses|crucifix|crucifixion|christian|christianity|christ|jesus|church|bible|vatican|cathedral|chapel|priest|pope|monk|nun|rosary|gospel|saint|altar|"
    # Halloween & Pumpkins
    r"pumpkin|pumpkins|halloween|jack-o-lantern|spooky|spook|"
    # Christmas & Pagan holidays
    r"christmas|xmas|santa|santa claus|easter|"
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


