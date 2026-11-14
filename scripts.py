"""Outreach Pitch Scripts for RoScouts.
Single standard prompt connecting Roblox creators with partners.
"""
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


# Discord flags accounts that send the same text to many new people. The RoScouts guide
# says to rotate at least 2-3 different scripts, so these are deliberately different
# in structure, not just a word or two. All are truthful (no fake offers, no pricing).
OPENER_TEMPLATES = [
    """Hey {user},

I'm {scout} from RoScouts. We connect Roblox creators with partners for acquisitions, funding, and scaling support.

{game} caught our eye recently, and love what you've built. Reaching out to see if you're open to exploring options like funding, buyouts or LiveOps support.

If you're up for a quick look, happy to answer any questions.

{partners}""",

    """Hi {user}! Came across {game} and really liked it.

I scout games for a few studios that partner with Roblox devs (buyouts, funding, or LiveOps help where you keep ownership). Would you be open to a quick chat about what that could look like for {game}? Totally fine if not.

{partners}""",

    """Hey {user}, hope you're doing well.

Quick one: I work with RoScouts and we've been watching {game}, it's doing really nicely. Some of our partner studios are looking at games like yours for acquisition, investment or LiveOps partnerships.

    No pressure at all, just let me know if you'd like to hear more.

{partners}""",

    # --- Short, no links. A wall of links from a stranger reads as spam; links go in message #2 (PARTNERS_REPLY). ---
    """Hey {user}! I'm {scout} from RoScouts. I scout Roblox games for a few studios and {game} stood out, holding around {ccu} players is no joke.

Are you the right person to talk to about funding, LiveOps help or a buyout offer for it?""",

    """Hi {user}, quick question: are you the owner of {game}?

I'm {scout} from RoScouts. We connect Roblox devs with studios for funding, LiveOps support or acquisitions. Happy to share details if you're open to it, and totally fine if not.""",
]
OPENER_NAMES = ["Standard + links", "Friendly + links", "Watching + links", "Short: right person?", "Short: are you the owner?"]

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
    tpl = OPENER_TEMPLATES[(variant or 0) % len(OPENER_TEMPLATES)]
    return tpl.format(user=user or "[User]", game=game or "[Game Name]", ccu=_round_ccu(ccu),
                      scout=config.SCOUT_NAME or "[Your Name]", partners=PARTNERS).replace(", holding around a steady number of players is no joke", " to me")


def all_openers(user: str, game: str, hook: str | None = None, ccu: int | None = None) -> list[str]:
    return [opener(user, game, hook, variant=i, ccu=ccu) for i in range(len(OPENER_TEMPLATES))]


# ---------------- When the owner replies (from the RoScouts guide) ----------------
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
