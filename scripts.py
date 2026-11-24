"""Outreach Pitch Scripts.
Single standard prompt connecting Roblox creators with partners.
"""
import re

import config

PARTNERS_LIST = [
    "https://www.indg.vc/",
    "https://studio.misfitsgaming.gg/",
    "https://creatorexchange.io/portfolio",
    "https://www.xolbor.io/",
    "https://increates.com/",
    "https://www.locked.dev/",
    "https://www.loopedgaming.com/",
]

PARTNERS = "Our Partners (Portfolios):\n" + "\n".join(PARTNERS_LIST)

DEFAULT_DM_SCRIPT = """Hey [User],

I'm [Your Name], an independent Roblox game scout. I connect Roblox creators with studios for acquisitions, funding, and scaling support.

[Game Name] caught our eye recently, and love what you've built. Reaching out to see if you're open to exploring options like funding, buyouts or LiveOps support.

If you're up for a quick look, happy to answer any questions.

Our Partners (Portfolios):
https://www.indg.vc/
https://studio.misfitsgaming.gg/
https://creatorexchange.io/portfolio
https://www.xolbor.io/
https://increates.com/
https://www.locked.dev/
https://www.loopedgaming.com/"""

_script_cache: dict[str, tuple[float, str]] = {}


def get_custom_template(user_id: int | None = None) -> str:
    """Return the customized DM script from Settings (or DEFAULT_DM_SCRIPT if not customized)."""
    import time
    if user_id is None:
        try:
            import pipeline
            u = pipeline.CURRENT_USER.get()
            if u and u.get("id"):
                user_id = int(u["id"])
        except Exception:
            pass
    cache_key = f"u:{user_id or 0}"
    now = time.time()
    hit = _script_cache.get(cache_key)
    if hit and (now - hit[0] < 10.0):
        return hit[1]
    val = ""
    try:
        import db
        if user_id:
            val = db.get_setting(f"custom_dm_script:{user_id}") or ""
        if not val:
            val = db.get_setting("custom_dm_script") or ""
    except Exception:
        pass
    if not val:
        try:
            import auth
            val = auth.get_dm_script(user_id)
        except Exception:
            pass
    res = val.strip() if (val and val.strip()) else DEFAULT_DM_SCRIPT
    _script_cache[cache_key] = (now, res)
    return res


def save_custom_template(text: str, user_id: int | None = None) -> str:
    """Save or reset (when text is empty) the custom DM script in local DB + Turso app_kv."""
    cleaned = (text or "").strip()
    try:
        import db
        if user_id:
            db.set_setting(f"custom_dm_script:{int(user_id)}", cleaned)
        db.set_setting("custom_dm_script", cleaned)
    except Exception:
        pass
    try:
        import auth
        auth.set_dm_script(user_id, cleaned, set_global=True)
    except Exception:
        pass
    _script_cache.clear()
    return cleaned or DEFAULT_DM_SCRIPT


def _current_scout_name() -> str:
    try:
        import pipeline
        u = pipeline.CURRENT_USER.get()
        if u:
            name = (u.get("scout_name") or u.get("display_name") or "").strip()
            if name:
                return name
    except Exception:
        pass
    s = (config.SCOUT_NAME or "").strip()
    return s if (s and s.lower() not in ("your name", "yourname")) else "[Your Name]"


def format_dm_template(tpl: str, user: str, game: str, scout: str, ccu: str, hook: str, partners: str) -> str:
    """Replace both [Bracket] and {brace} placeholders cleanly."""
    out = tpl
    replacements = [
        ("[User]", user), ("[user]", user), ("{user}", user),
        ("[Your Name]", scout), ("[your name]", scout), ("[Scout Name]", scout), ("{scout}", scout),
        ("[Game Name]", game), ("[game name]", game), ("[Game]", game), ("{game}", game),
        ("[CCU]", ccu), ("[ccu]", ccu), ("{ccu}", ccu),
        ("[Hook]", hook), ("[hook]", hook), ("{hook}", hook),
        ("[Partners]", partners), ("[partners]", partners), ("{partners}", partners),
    ]
    for k, v in replacements:
        out = out.replace(k, str(v))
    return out.replace(", holding around a steady number of players is no joke", " to me")


# Discord flags accounts that send the same text to many new people. The scouting guide
# says to rotate at least 2-3 different scripts, so these are deliberately different
# in structure, not just a word or two. All are truthful (no fake offers, no pricing).
OPENER_TEMPLATES = [
    """Hey {user},

I'm {scout}, an independent Roblox game scout. I connect Roblox creators with studios for acquisitions, funding, and scaling support.

{game} caught our eye recently, and love what you've built. Reaching out to see if you're open to exploring options like funding, buyouts or LiveOps support.

If you're up for a quick look, happy to answer any questions.

{partners}""",

    """Hi {user}! Came across {game} and really liked it.

I scout games for a few studios that partner with Roblox devs (buyouts, funding, or LiveOps help where you keep ownership). Would you be open to a quick chat about what that could look like for {game}? Totally fine if not.

{partners}""",

    """Hey {user}, hope you're doing well.

Quick one: I'm an independent Roblox scout and I've been watching {game}, it's doing really nicely. Some of the studios I work with are looking at games like yours for acquisition, investment or LiveOps partnerships.

    No pressure at all, just let me know if you'd like to hear more.

{partners}""",

    # --- Short, no links. A wall of links from a stranger reads as spam; links go in message #2 (PARTNERS_REPLY). ---
    """Hey {user}! I'm {scout}, I scout Roblox games for a few studios and {game} stood out, holding around {ccu} players is no joke.

Are you the right person to talk to about funding, LiveOps help or a buyout offer for it?""",

    """Hi {user}, quick question: are you the owner of {game}?

I'm {scout}, an independent Roblox scout. I connect Roblox devs with studios for funding, LiveOps support or acquisitions. Happy to share details if you're open to it, and totally fine if not.""",

    # --- Game-specific first line (the AI "hook"), no links. Shows you actually looked at the game. ---
    """Hey {user}! {game} {hook}, really liked it.

I'm {scout}, an independent Roblox game scout. A few of the studios I work with do funding, LiveOps help or buyouts for games like yours. Are you the right person to talk to about that?""",

    """Hi {user}, been checking out {game}, it {hook}.

I'm {scout}, an independent Roblox scout. I connect Roblox devs with studios for funding, LiveOps support (you keep ownership) or acquisitions. Would you be open to a quick chat? Totally fine if not.""",
]
OPENER_NAMES = ["Default DM script", "Friendly + links", "Watching + links", "Short: right person?", "Short: are you the owner?",
                "Game line: right person?", "Game line: quick chat?"]
ACTIVE_OPENERS = [0, 3, 4, 5, 6, 1, 2]
_NEEDS_HOOK = {5, 6}


def next_opener(last: int | None) -> int:
    """Default to variant 0 (the customizable Default DM script from Settings)."""
    return 0


def clean_game_name(name: str | None) -> str:
    """'[UPD2!] Anime Brawlers Simulator 💥' -> 'Anime Brawlers Simulator' (how a person would write it in a DM)."""
    n = re.sub(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】", " ", name or "")
    n = "".join(c for c in n if c.isalnum() or c in " '&:+-!?.,")
    n = re.sub(r"\s+", " ", n).strip(" -:")
    return n or (name or "").strip()


def _hook(hook: str | None) -> str:
    """'has a really fun ragdoll launch system' -> usable after the game name; '' when there is none."""
    h = (hook or "").strip().rstrip(" .!,;")
    # Placeholders and stat-only lines say nothing specific (and a scout can't see retention), so skip them
    if not h or h.lower() in ("exceeds target visit criteria", "is not suitable for scouting",
                              "has solid retention and steady player activity") or "retention" in h.lower():
        return ""
    return h[0].lower() + h[1:]

# Sent AFTER they answer a short opener
PARTNERS_REPLY = ("Sure! These are the studios we work with, you can check their portfolios:\n"
                  + "\n".join(PARTNERS_LIST)
                  + "\n\nWhich would you be more open to: funding, LiveOps support while you keep ownership, or a full buyout?")


def _round_ccu(ccu) -> str:
    ccu = int(ccu or 0)
    if ccu >= 1000:
        return f"{round(ccu, -2):,}"
    if ccu >= 500:
        return f"{round(ccu, -1):,}"
    return "a steady number of"


def opener(user: str, game: str, hook: str | None = None, variant: int | None = None, ccu: int | None = None) -> str:
    """Outreach opener. Truthful, clear, and without misrepresentation (Geneivat Da'at)."""
    v = (variant or 0) % len(OPENER_TEMPLATES)
    h = _hook(hook)
    game_clean = clean_game_name(game) or "[Game Name]"
    user_clean = user if (user and user != "there") else "[User]"
    scout_clean = _current_scout_name()
    if v in _NEEDS_HOOK and not h:
        v = 0
    tpl = get_custom_template() if v == 0 else OPENER_TEMPLATES[v]
    return format_dm_template(
        tpl,
        user=user_clean,
        game=game_clean,
        scout=scout_clean,
        ccu=_round_ccu(ccu),
        hook=h,
        partners=PARTNERS,
    )


def all_openers(user: str, game: str, hook: str | None = None, ccu: int | None = None) -> list[str]:
    """One text per active script, in ACTIVE_OPENERS order."""
    return [opener(user, game, hook, variant=i, ccu=ccu) for i in ACTIVE_OPENERS]


def active_names() -> list[str]:
    return [OPENER_NAMES[i] for i in ACTIVE_OPENERS]


# ---------------- When the owner replies (from the scouting guide) ----------------
GO_TO = ("Before getting into further negotiations, I need to see some stats first. "
         "Would you be able to give me the analytics role on the game? If not, screenshots work too.")

STUDIOS_QUESTION = ("Just so I don't waste your time: which studios have already reached out to you about the game? "
                    "And do you have any current offers on the table?")


# ---------------- Stats Request Variations (Interested) ----------------
INTERESTED_TEMPLATES = [
    """Great! To move forward with the next steps, could you please provide the following statistics?
* Overview Benchmarks (Daily not 7 day) (Full Page - Including snapshots under benchmarks)
* Acquisitions -> Overall & Home Recommendations (Full Page)
* Hourly Revenue
* Retention (Full Page)
* Creator Rewards
* Demographics

Could you also let me know if you currently have any current offers from other studios, just so we can present a competitive counter offer?""",

    """Glad to hear! To prepare a tailored proposal, could you share the following analytics from your Creator Dashboard?
1. Daily Overview Benchmarks (Full Page with charts)
2. Acquisitions (Overall & Home Recommendations, Full Page)
3. Hourly Revenue Breakdown
4. Retention Curve (Full Page)
5. Creator Rewards & Demographics

Also, please let us know if you're currently in talks with any other buyers so we can make sure our offer is competitive!""",

    """Awesome! In order to evaluate the numbers and structure the right offer, please send over:
- Overview Benchmarks (Daily view, full page)
- Acquisitions traffic sources (Overall & Home recommendations)
- Hourly Revenue analytics
- Full retention page
- Creator Rewards & Player Demographics

If you have any active offers on the table, feel free to mention them so we can best match or beat them!"""
]


def stats_request(variant: int | None = None) -> str:
    if variant is not None:
        return INTERESTED_TEMPLATES[variant % len(INTERESTED_TEMPLATES)]
    return INTERESTED_TEMPLATES[0]


INTERESTED = INTERESTED_TEMPLATES[0]


# ---------------- Follow-up Variations (Anti-Spam Bumps) ----------------
FOLLOW_UP_TEMPLATES = [
    "Hey {user}, just bumping this in case it got buried 🙂 No pressure at all - even if you're not looking to sell, partners also do funding & LiveOps support while you keep ownership. Happy to share more if useful!",
    "Hi {user}, hope you're having a great week! Just following up on my previous message regarding {game}. No worries if you're busy or not interested right now, but feel free to let me know if you'd ever like to chat!",
    "Hey {user}! Wanted to quickly check back in on {game}. We have partners actively looking at experiences in your genre. Let me know if you'd be open to hearing more details, no obligations at all.",
    "Quick follow-up {user} — just wanted to make sure my last note didn't get lost in your inbox! Even if you want to keep 100% independence, funding/LiveOps options are on the table. Have a great rest of your week!"
]


def follow_up(user: str, game: str = "your game", variant: int | None = None) -> str:
    tpl = FOLLOW_UP_TEMPLATES[variant % len(FOLLOW_UP_TEMPLATES)] if variant is not None else FOLLOW_UP_TEMPLATES[0]
    return tpl.format(user=user, game=game)


FOLLOW_UP = FOLLOW_UP_TEMPLATES[0]
