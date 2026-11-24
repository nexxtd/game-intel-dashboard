"""Rule-based scouting engine that encodes the scouting guidelines."""
from datetime import datetime, timezone
import config
import db


def age_days(game):
    try:
        created = datetime.fromisoformat(game["created"].replace("Z", "+00:00"))
        return max(1, (datetime.now(timezone.utc) - created).days)
    except Exception:
        return 9999


def trend(uid):
    """Growth trend from our own stored snapshots (Roblox gives no history)."""
    h = db.history(uid)
    if len(h) < 4:
        return "unknown", 0.0
    half = len(h) // 2
    old = sum(x[1] for x in h[:half]) / half
    new = sum(x[1] for x in h[half:]) / (len(h) - half)
    peak = max(x[1] for x in h)
    change = (new - old) / old if old else 0
    if peak > 3 * max(new, 1):
        return "spiked & died", change
    if change > 0.15:
        return "rising", change
    if change < -0.25:
        return "declining", change
    return "stable", change


# Golden Ratio from the scouting guide, as CCU per 1M total visits.
#   GOOD new: 800 CCU / 250K  = 3200     BAD new: 150 CCU / 3M  = 50
#   GOOD old: 4000 CCU / 25M  = 160      BAD old: 300 CCU / 50M = 6
# A bigger game naturally has a lower ratio, so the bar drops as visits grow.
DEAD_RATIO_TIERS = [          # (visits up to, minimum CCU per 1M visits)
    (1_000_000, 150),
    (10_000_000, 80),
    (100_000_000, 40),
    (float("inf"), 20),
]


def dead_check(ccu: int, visits: int) -> str | None:
    """Returns a decline reason if the game counts as 'dead' under the golden ratio."""
    if not visits:
        return None
    ratio = ccu / (visits / 1_000_000)
    for cap, need in DEAD_RATIO_TIERS:
        if visits <= cap:
            if ratio < need:
                return f"Dead game: {ratio:,.0f} CCU per 1M visits (needs {need}+ at this size)"
            return None
    return None


def evaluate(game: dict, passes: list | None, votes: dict | None, hr_d1: float | None = None, hr_arpdau: float | None = None) -> dict:
    name = game.get("name", "")
    ccu = game.get("playing") or 0
    visits = game.get("visits") or 0
    ratio = ccu / (visits / 1_000_000) if visits else 0
    age = age_days(game)
    reasons, flags = [], []
    decline = None

    low = name.lower()
    # Check if user already marked this game as bad pick
    past_rejection = db.is_game_rejected(game.get("id"))
    if past_rejection:
        decline = f"Learned from your feedback: previously marked Bad Pick ({past_rejection})"

    # Check for learned positive patterns from approved good picks (clean game-title tokens only)
    pos_keys = db.learned_positive_keywords()
    matches_good = [k for k in pos_keys if k in low and len(k) >= 5]

    if not decline:
        desc = game.get("description") or ""
        is_blk, blk_reason = config.check_blocked(name, desc)
        if is_blk:
            decline = f"Auto-Decline: {blk_reason}"

    if not decline and visits < getattr(config, "MIN_VISITS", 100_000):
        decline = f"Visits too low ({visits:,} < {config.MIN_VISITS:,} min limit)"

    if not decline and visits > config.MAX_VISITS:
        decline = f"Too many visits ({visits/1e6:,.2f}M >= 1.0M max limit)"

    if not decline and ccu < config.MIN_CCU:
        decline = f"CCU too low ({ccu} < {config.MIN_CCU})"

    if not decline and config.DEAD_CHECK:
        decline = dead_check(ccu, visits)

    if not decline:
        min_eff = float(getattr(config, "MIN_EFF", 1.5) or 0.0)
        eff = (ccu / (visits / 1000.0)) if visits else 0.0
        if min_eff > 0 and (not visits or eff < min_eff):
            decline = f"Low CCU/visits ratio ({eff:.2f}/1K < {min_eff:.1f}/1K min)"

    if not decline:
        if ratio >= config.RATIO_HOT:
            reasons.append(f"🔥 Exploding: {ratio:,.0f} CCU per 1M visits")
        elif ratio >= config.RATIO_GOOD:
            reasons.append(f"✅ Healthy ratio: {ratio:,.0f} CCU / 1M visits")
        elif ratio >= config.RATIO_BORDERLINE:
            reasons.append(f"🟡 Moderate ratio: {ratio:,.0f} CCU / 1M visits")
        else:
            flags.append(f"⚠️ Slower ratio: {ratio:,.0f} CCU / 1M visits")

    tr, ch = trend(game["id"])
    if tr == "spiked & died":
        decline = decline or "Spiked once and died"
    elif tr == "declining":
        flags.append(f"📉 CCU declining {ch:+.0%}")
    elif tr == "rising":
        reasons.append(f"📈 CCU rising {ch:+.0%}")

    n_passes = len(passes) if passes is not None else None
    if n_passes == 0:
        flags.append("💸 No gamepasses found (check dev products in-game!)")
    elif n_passes:
        reasons.append(f"💰 {n_passes} gamepasses")

    like = None
    if votes:
        up, down = votes.get("upVotes", 0), votes.get("downVotes", 0)
        if up + down > 50:
            like = up / (up + down)
            if like < 0.70:
                flags.append(f"👎 Low like ratio {like:.0%}")
            elif like >= 0.85:
                reasons.append(f"👍 Like ratio {like:.0%}")

    if (game.get("copyingAllowed")):
        flags.append("📋 Uncopylocked (possible clone/kit)")

    # HR D1 and HR ARPDAU evaluation (Home Recommendations Benchmarks)
    if hr_d1 is not None:
        if hr_d1 >= config.MIN_HR_D1:
            reasons.append(f"🎯 HR D1 Retention: {hr_d1:.1%} (Exceeds {config.MIN_HR_D1:.0%} target)")
        else:
            flags.append(f"⚠️ HR D1 Retention: {hr_d1:.1%} (Below {config.MIN_HR_D1:.0%} target)")

    if hr_arpdau is not None:
        if hr_arpdau >= config.MIN_HR_ARPDAU:
            reasons.append(f"💰 HR ARPDAU: {hr_arpdau:.2f} (Exceeds {config.MIN_HR_ARPDAU:.2f} target)")
        else:
            flags.append(f"⚠️ HR ARPDAU: {hr_arpdau:.2f} (Below {config.MIN_HR_ARPDAU:.2f} target)")

    # score 0-100: combine scouting rules + trained AI Picker match score
    score = 0
    ai_match = None
    p_info = None
    if not decline:
        score = min(40, int(ratio / config.RATIO_GOOD * 15))
        score += min(25, int(ccu / 300 * 8))
        score += {"rising": 15, "stable": 8, "unknown": 6, "declining": 0}.get(tr, 0)
        score += 10 if n_passes else 0
        score += 5 if (like or 0) >= 0.85 else 0
        if hr_d1 is not None and hr_d1 >= config.MIN_HR_D1:
            score += 10
        if hr_arpdau is not None and hr_arpdau >= config.MIN_HR_ARPDAU:
            score += 10
        score -= 5 * len(flags)
        score = max(1, min(100, score))

        try:
            import picker
            if picker.STATE.get("n", 0) == 0:
                picker.ensure_trained() if hasattr(picker, "ensure_trained") else None
            p_info = picker.score(game)
            ai_match = p_info.get("ai_score")
            if ai_match is not None:
                score = max(1, min(100, round(0.55 * score + 0.45 * ai_match)))
                if ai_match >= 72 and p_info.get("why"):
                    reasons.append(f"🤖 AI Fit {ai_match}%: {', '.join(p_info['why'][:2])}")
                elif ai_match < 38 and p_info.get("against"):
                    flags.append(f"🤖 Low AI Fit {ai_match}%: {', '.join(p_info['against'][:2])}")
        except Exception:
            pass
        if matches_good and (ai_match is None or ai_match >= 50):
            reasons.append(f"🏷️ Approved genre/title traits: {', '.join(matches_good[:2])}")

    return {"name": name, "ccu": ccu, "visits": visits, "ratio": ratio, "age": age,
            "trend": tr, "passes": n_passes, "like": like, "decline": decline,
            "reasons": reasons, "flags": flags, "score": score,
            "ai_match": ai_match, "picker": p_info,
            "kind": "new" if age < 180 else "old",
            "hr_d1": hr_d1, "hr_arpdau": hr_arpdau}

