"""Partner routing: which RoScouts partner studio a game should be submitted to first.

Profiles come from each partner's own public website (read 2026-11-16). The numbers there are
self-reported, and no partner publishes hard acquisition thresholds, so this ranks by fit
(deal types offered, the size of games they hold, the formats in their portfolio) rather than
by pass/fail rules. Whatever a studio posts in its info channel still wins: paste it into
Settings > Partner studios and it is matched first.
"""
import re

# deals: what the studio says it does.  ccu: (low, high) band of the games it shows publicly.
# formats: words seen in its portfolio titles.  note: the one-line reason shown to the scout.
PROFILES = {
    "Misfits": {
        "deals": {"buyout", "stake", "consult"},
        "ccu": (1000, 10 ** 9),
        "formats": ["steal", "throw", "animal", "egg", "fish", "food", "simulator"],
        "note": "Buys outright or funds for a stake; portfolio is big trend hits.",
    },
    "Indigo": {
        "deals": {"partner", "grow"},
        "ccu": (3000, 10 ** 9),
        "formats": ["+1", "evolution", "anime", "tower", "soccer", "survive", "nuke", "ragdoll", "glow", "edit"],
        "note": "Growth partner, owner keeps the game; accepts games as long as they are not Egg, UGC, or Incrementals.",
    },
    "Creator Exchange": {
        "deals": {"partner", "grow", "buyout"},
        "ccu": (3000, 10 ** 9),
        "formats": ["farm", "ragdoll", "climb", "duel", "+1", "valley", "wars", "eggs"],
        "note": "Thumbnails, live-ops and QPTR lift; also runs a buy/sell marketplace.",
    },
    "Xolbor": {
        "deals": {"partner"},
        "ccu": (1000, 10 ** 9),
        "formats": ["tycoon", "hero", "tower", "steal", "climb", "brawl", "princess"],
        "note": "Mostly in-house games (tycoons, hero, tower); best for those formats.",
    },
    "Increates": {
        "deals": {"buyout", "stake", "partner", "grow"},
        "ccu": (1, 10 ** 9),
        "formats": [],
        "note": "Wants stable 30+ day / fun growing games (no bad ratios or slop/eggs); offers minority, majority or full buyout.",
    },
    "Locked In": {
        "deals": {"buyout", "stake"},
        "ccu": (300, 3000),
        "formats": ["obby", "tower", "glass bridge", "bridge", "+1", "evolution", "escape", "teamwork",
                    "memory", "swing", "troll", "math", "speed"],
        "note": "Buys small live games outright or invests; replies within 24h.",
    },
    "Looped": {
        "deals": {"buyout", "stake"},
        "ccu": (300, 5000),
        "formats": ["+1", "escape", "fps", "2 player", "guess", "tag", "dance", "slap", "words", "draw",
                    "aura", "skate", "steal"],
        "note": "Acquires and co-owns casual, party and social games.",
    },
    "Nite Studio": {
        "deals": {"buyout"},
        "ccu": (10, 3500),
        "formats": ["+1", "egg", "clean", "renovate", "fix", "unwrap", "supermarket", "merge", "mine",
                    "drill", "farm", "factory", "ragdoll", "escape", "steal", "duel", "dice", "idle", "tower"],
        "note": "Buys early/mid Simulation & casual hook games outright (2.5K-750K visits, <=120d): clean/repair, +1, egg/steal, merge/mine/farm, ragdoll.",
    },
}

_KEEP = re.compile(r"\b(keep|not sell|don'?t want to sell|partner|invest|funding|fund|grow|liveops|live ops|stake)\b", re.I)
_SELL = re.compile(r"\b(sell|sale|buyout|buy out|offer|price|cash out)\b", re.I)


def owner_goal(text: str) -> str:
    """'keep', 'sell' or '' from the scout's own notes on the lead."""
    text = text or ""
    if _KEEP.search(text):
        return "keep"
    if _SELL.search(text):
        return "sell"
    return ""


def rank(info: dict, goal: str = "", names: list[str] | None = None) -> list[dict]:
    """Best-fit partners first. Each item: {name, fit (0-100), why}."""
    title = f"{info.get('name', '')} {info.get('genre', '')}".lower()
    ccu = info.get("ccu") or 0
    out = []
    for name, p in PROFILES.items():
        if names is not None and name not in names:
            continue
        fit, why = 40, []
        lo, hi = p["ccu"]
        if lo <= ccu <= hi:
            fit += 25
            why.append("size fits their portfolio")
        elif ccu < lo:
            fit -= 15
            why.append(f"they mostly hold {lo:,}+ CCU games")
        hits = [f for f in p["formats"] if f in title]
        if hits:
            fit += min(20, 10 * len(hits))
            why.append(f"they own similar games ({', '.join(hits[:2])})")
        if goal == "sell":
            if "buyout" in p["deals"]:
                fit += 15
                why.append("buys outright")
            else:
                fit -= 15
        elif goal == "keep":
            if p["deals"] & {"partner", "grow", "stake"}:
                fit += 15
                why.append("owner can keep a share")
            if p["deals"] == {"buyout"}:
                fit -= 15
        if name == "Increates":
            try:
                import sniper
                if sniper.is_slop(info)[0]:
                    fit -= 35
                    why.append("slop/egg pattern")
            except Exception:
                pass
            age_d = info.get("age_days")
            if age_d is not None and age_d >= 30:
                fit += 10
                why.append("30+ days stable")
        if name == "Indigo":
            try:
                import sniper
                excl, excl_why = sniper.is_indigo_excluded(info)
                if excl:
                    fit -= 35
                    why.append(excl_why or "excluded category")
            except Exception:
                pass
        if name == "Nite Studio":
            try:
                import nite_model
                excl, excl_why = nite_model.is_nite_excluded(info)
                if excl:
                    fit -= 35
                    why.append(excl_why or "excluded format")
                else:
                    n_sc = nite_model.score(info).get("ai_score", 50)
                    if n_sc >= 65:
                        fit += 20
                        why.append(f"Nite AI {n_sc}% fit")
                    elif n_sc < 40:
                        fit -= 20
                        why.append(f"low Nite AI fit ({n_sc}%)")
            except Exception:
                pass
        out.append({"name": name, "fit": max(1, min(100, fit)), "why": "; ".join(why) or p["note"],
                    "note": p["note"]})
    out.sort(key=lambda x: -x["fit"])
    return out
