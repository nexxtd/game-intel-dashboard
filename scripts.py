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


def opener(user: str, game: str, hook: str | None = None, variant: int | None = None) -> str:
    """The single standard outreach prompt requested by user.
    Truthful, clear, and without misrepresentation (Geneivat Da'at).
    """
    scout_name = config.SCOUT_NAME or "[Your Name]"
    user_clean = user or "[User]"
    game_clean = game or "[Game Name]"

    return f"""Hey {user_clean},

I'm {scout_name} from RoScouts. We connect Roblox creators with partners for acquisitions, funding, and scaling support.

{game_clean} caught our eye recently, and love what you've built. Reaching out to see if you're open to exploring options like funding, buyouts or LiveOps support.

If you're up for a quick look, happy to answer any questions.

{PARTNERS}"""


def all_openers(user: str, game: str, hook: str | None = None) -> list[str]:
    """Returns the single standard opener."""
    return [opener(user, game, hook)]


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
