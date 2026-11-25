"""Outreach DM scripts. No studio names or links are built in; each scout edits their own text in Settings."""
import re

import config

# No studio names or links are built in: naming studios we don't officially represent is a legal risk.
# Each scout can type their own partner text in Settings; it only shows up where they put [Partners].
PARTNERS_MAX = 2000
_URL_RE = re.compile(r"(https?://\S+|www\.\S+|\b[\w-]+\.(?:com|io|gg|vc|dev|net|org|co)(?:/\S*)?)", re.I)

DEFAULT_DM_SCRIPT = """Hey [User],

I'm [Your Name], an independent Roblox game scout. I help Roblox creators find funding, LiveOps support or a buyout for their games.

[Game Name] stood out to me, really like what you've built. Would you be open to hearing what options could look like for it? You'd keep full control of any decision.

No pressure at all, happy to answer any questions."""

# The two placeholders that must stay in every script: they are filled per game, never typed by hand.
LOCKED_PLACEHOLDERS = ("[User]", "[Game Name]")


def sanitize_script(text: str) -> str:
    """Strip links, the old 'Our Partners' block and any RoScouts mention from a DM script."""
    out = []
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        if re.match(r"\s*our partners\b", line, re.I):
            continue
        line = _URL_RE.sub("", line)
        line = re.sub(r"\s*\bro\s?scouts?\b", "", line, flags=re.I)
        line = re.sub(r"(?<=\S)[ \t]{2,}", " ", line)
        if line.strip() == "" and out and out[-1].strip() == "" :
            continue
        out.append(line.rstrip())
    return "\n".join(out).strip()


def missing_placeholders(text: str) -> list[str]:
    low = (text or "").lower()
    return [p for p in LOCKED_PLACEHOLDERS if p.lower() not in low and p.replace("[", "{").replace("]", "}").lower() not in low
            and not (p == "[Game Name]" and "[game]" in low)]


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
    if user_id:   # each scout's own script only; the old shared one could hold someone else's text and links
        try:
            import db
            val = db.get_setting(f"custom_dm_script:{user_id}") or ""
        except Exception:
            pass
        if not val:
            try:
                import auth
                val = auth.get_dm_script(user_id, fallback=False)
            except Exception:
                pass
    val = sanitize_script(val)
    res = val if (val and not missing_placeholders(val)) else DEFAULT_DM_SCRIPT
    _script_cache[cache_key] = (now, res)
    return res


def save_custom_template(text: str, user_id: int | None = None) -> str:
    """Save or reset (when text is empty) this scout's DM script. Links are stripped; [User] and [Game Name] must stay."""
    cleaned = sanitize_script(text)
    if cleaned and missing_placeholders(cleaned):
        raise ValueError("Keep " + " and ".join(missing_placeholders(cleaned)) + " in the script: they're filled in for each game.")
    if not user_id:
        return cleaned or DEFAULT_DM_SCRIPT
    try:
        import db
        db.set_setting(f"custom_dm_script:{int(user_id)}", cleaned)
    except Exception:
        pass
    try:
        import auth
        auth.set_dm_script(user_id, cleaned, set_global=False)
    except Exception:
        pass
    _script_cache.clear()
    return cleaned or DEFAULT_DM_SCRIPT


def _uid(user_id: int | None) -> int | None:
    if user_id:
        return int(user_id)
    try:
        import pipeline
        u = pipeline.CURRENT_USER.get()
        return int(u["id"]) if u and u.get("id") else None
    except Exception:
        return None


def get_partner_links(user_id: int | None = None) -> str:
    """The scout's own partner text from Settings ('' when they haven't written any)."""
    uid = _uid(user_id)
    if not uid:
        return ""
    try:
        import auth
        return (auth._kv_get(f"partner_links:{uid}") or "").strip()
    except Exception:
        return ""


def save_partner_links(text: str, user_id: int | None = None) -> str:
    uid = _uid(user_id)
    cleaned = (text or "").replace("\r\n", "\n").strip()[:PARTNERS_MAX]
    if uid:
        import auth
        auth._kv_set(f"partner_links:{uid}", cleaned)
    return cleaned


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
    DEFAULT_DM_SCRIPT,   # slot 0 is replaced by the scout's own script from Settings

    """Hi {user}! Came across {game} and really liked it.

I'm {scout}, I scout Roblox games for studios that partner with devs: buyouts, funding, or LiveOps help where you keep ownership. Would you be open to a quick chat about what that could look like for {game}? Totally fine if not.""",

    """Hey {user}, hope you're doing well.

Quick one: I'm {scout}, an independent Roblox scout, and {game} is doing really nicely. Some of the studios I talk to are looking at games like yours for investment, LiveOps partnerships or acquisition.

No pressure at all, just let me know if you'd like to hear more.""",

    """Hey {user}! I'm {scout}, I scout Roblox games and {game} stood out, holding around {ccu} players is no joke.

Are you the right person to talk to about funding, LiveOps help or a buyout offer for it?""",

    """Hi {user}, quick question: are you the owner of {game}?

I'm {scout}, an independent Roblox scout. I help Roblox devs find funding, LiveOps support or a buyer. Happy to share details if you're open to it, and totally fine if not.""",

    # Game-specific first line (the AI "hook"). Shows you actually looked at the game.
    """Hey {user}! {game} {hook}, really liked it.

I'm {scout}, an independent Roblox game scout. I help games like yours get funding, LiveOps help or a buyout. Are you the right person to talk to about that?""",

    """Hi {user}, been checking out {game}, it {hook}.

I'm {scout}, an independent Roblox scout. I help Roblox devs find funding, LiveOps support (you keep ownership) or a buyer. Would you be open to a quick chat? Totally fine if not.""",
]
OPENER_NAMES = ["Your DM script", "Friendly: quick chat?", "Doing nicely", "Short: right person?", "Short: are you the owner?",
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

# Sent AFTER they answer a short opener. Uses the scout's own partner text from Settings, if any.
_OPTIONS_Q = "Which would you be more open to: funding, LiveOps support while you keep ownership, or a full buyout?"


def partners_reply(user_id: int | None = None) -> str:
    own = get_partner_links(user_id)
    if own:
        return f"Sure! Here's who I work with:\n{own}\n\n{_OPTIONS_Q}"
    return f"Sure! Happy to tell you more about the studios I work with. {_OPTIONS_Q}"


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
        partners=get_partner_links(),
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
