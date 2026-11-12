"""Robust AI scout via OpenRouter free models with automatic multi-model fallback and heuristic failover."""
import re
import json
import pathlib
import asyncio
import aiohttp
import time
import config
import db

_rate_limited_until: float = 0.0
_ai_review_cache: dict[int, tuple[float, dict]] = {}

KNOWLEDGE = (pathlib.Path(__file__).parent / "knowledge" / "scouting_guide.md").read_text(encoding="utf-8")
try:
    NEGOTIATION_GUIDE = (pathlib.Path(__file__).parent / "knowledge" / "negotiation_psychology.md").read_text(encoding="utf-8")
except Exception:
    NEGOTIATION_GUIDE = "You are a master negotiation psychologist closing deals for Roblox creators."

# Expanded list of free models to try in order
FALLBACK_MODELS = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "liquid/lfm-3-1.7b:free",
    "cohere/north-mini-code:free",
]


def enabled():
    return bool(config.OPENROUTER_API_KEY)


def _feedback_block():
    rows = db.recent_feedback(30)
    if not rows:
        return "No specific human scout reviews yet. Strictly enforce default RoScouts golden ratio guidelines."

    good_examples = []
    bad_examples = []
    for r in rows:
        name, verdict, reason, ccu, visits = r[0], str(r[1]).lower(), r[2] or "No reason", r[3], r[4]
        line = f'- "{name}" ({ccu:,} CCU / {visits:,} visits) -> {reason}'
        if verdict == "good":
            good_examples.append(line)
        else:
            bad_examples.append(line)

    sections = []
    if bad_examples:
        sections.append("### EXAMPLES OF REJECTED GAMES (HUMAN SCOUT MARKED 'BAD PICK' - DO NOT RECOMMEND SIMILAR GAMES):\n" + "\n".join(bad_examples[:15]))
    if good_examples:
        sections.append("### EXAMPLES OF APPROVED GAMES (HUMAN SCOUT MARKED 'GOOD PICK' - SEEK SIMILAR QUALITIES):\n" + "\n".join(good_examples[:15]))

    return "\n\n".join(sections)


def clean_hook_text(hook: str | None) -> str:
    """Ensures hooks sound natural, peer-to-peer, and completely free of robotic buzzwords, formulas or symbols."""
    if not hook:
        return "has solid retention and steady player activity"
    h = str(hook).replace("⚡", "").strip()
    # Strip any math/formula mentions like (1,722 CCU per 1M visits)
    h = re.sub(r"\(?\s*\d+[\d,]*\s*CCU\s+per\s+1M\s+visits\)?", "", h, flags=re.IGNORECASE)
    # Replace robotic buzzwords
    h = re.sub(r"extraordinary\s+player\s+engagement", "strong player retention", h, flags=re.IGNORECASE)
    h = re.sub(r"\s*and\s+clearly\s+resonated\s+with\s+its\s+audience", "", h, flags=re.IGNORECASE)
    # Clean double spaces or weird punctuation
    h = re.sub(r"\s+", " ", h).strip().rstrip(" .,;")
    return h


def _heuristic_review(game: dict, ev: dict, passes: list | None) -> dict:
    """Intelligent fallback when free AI APIs are rate-limited or temporarily unavailable."""
    name = game.get("name", "This game")
    desc = game.get("description", "")
    ccu = ev.get("ccu", 0)
    visits = ev.get("visits", 0)
    ratio = ev.get("ratio", 0)
    age = ev.get("age", 999)
    like = ev.get("like")
    n_passes = len(passes) if passes is not None else 0

    # Auto decline / IP check / Religious / Idolatry check / Max visits check
    is_blk, blk_reason = config.check_blocked(name, desc)
    low = name.lower()
    ip_risk = is_blk or any(k in low for k in config.BLOCKED_KEYWORDS if k != "mount")
    clone_risk = "clone" in low or "copy" in low or bool(game.get("copyingAllowed"))
    too_many_visits = visits > config.MAX_VISITS
    too_few_visits = visits < getattr(config, "MIN_VISITS", 100_000)
    too_few_ccu = ccu < getattr(config, "MIN_CCU", 300)

    verdict = "skip" if (ip_risk or clone_risk or too_many_visits or too_few_visits or too_few_ccu or ev.get("decline")) else "submit"

    # Craft a natural, professional personalized hook (strictly no robotic jargon or formulas)
    if age < 45 and ccu >= 100:
        hook = f"has shown impressive early growth with {ccu:,} CCU in its first {age} days and great initial traction."
    elif ratio >= 1000:
        hook = "has really strong player retention and consistent active concurrents."
    elif like and like >= 0.88:
        hook = f"has built great community love with a {like:.0%} like ratio and consistent active players."
    elif n_passes >= 3:
        hook = "has established a solid core gameplay loop with active monetization already set up."
    else:
        hook = f"has a steady active playerbase of {ccu:,} CCU with solid potential for scaling."

    hook = clean_hook_text(hook)

    if too_many_visits:
        reason = f"Visits exceed max 1M limit ({visits:,} > {config.MAX_VISITS:,})"
    elif too_few_visits:
        reason = f"Visits below 100K minimum ({visits:,} < {config.MIN_VISITS:,})"
    elif too_few_ccu:
        reason = f"CCU below 300 minimum ({ccu:,} < {config.MIN_CCU:,})"
    elif is_blk:
        reason = f"Prohibited: {blk_reason}"
    else:
        reason = (
            f"Rule analysis: {ccu:,} CCU across {visits:,} visits ({ratio:,.0f}/1M ratio), "
            f"{n_passes} passes, {age} days old. Qualified target game. {'No IP issues detected.' if not ip_risk else 'Possible IP risk.'}"
        )

    return {
        "verdict": verdict,
        "ip_risk": ip_risk,
        "clone_risk": clone_risk,
        "reason": reason,
        "hook": hook,
    }


async def review(game: dict, ev: dict, passes: list | None) -> dict:
    global _rate_limited_until
    gid = game.get("id")
    if gid and gid in _ai_review_cache:
        cached_ts, cached_val = _ai_review_cache[gid]
        if time.time() - cached_ts < 1800:
            return cached_val

    name = game.get("name", "")
    desc = game.get("description", "")
    visits = ev.get("visits", 0)
    if visits > config.MAX_VISITS:
        res = {
            "verdict": "skip",
            "ip_risk": False,
            "clone_risk": False,
            "reason": f"Visits exceed max 1M limit: {visits:,} > {config.MAX_VISITS:,}",
            "hook": "exceeds target visit criteria."
        }
        if gid: _ai_review_cache[gid] = (time.time(), res)
        return res

    is_blk, blk_reason = config.check_blocked(name, desc)
    if is_blk:
        res = {
            "verdict": "skip",
            "ip_risk": True,
            "clone_risk": False,
            "reason": f"Prohibited: {blk_reason}",
            "hook": "is not suitable for scouting."
        }
        if gid: _ai_review_cache[gid] = (time.time(), res)
        return res

    # Fast failover if OpenRouter is disabled or currently rate-limited
    if not enabled() or time.time() < _rate_limited_until:
        res = _heuristic_review(game, ev, passes)
        if gid: _ai_review_cache[gid] = (time.time(), res)
        return res

    pass_names = ", ".join(p.get("name", "") for p in (passes or [])[:20]) or "none"
    prompt = f"""{KNOWLEDGE}

## HARD CONSTRAINTS:
- TARGET VISITS: Strictly between 100,000 and 999,999 visits. Games < 100K or >= 1M visits MUST BE DECLINED (verdict: "skip").
- TARGET CCU: Strictly 300+ concurrent players. Games with < 300 CCU MUST BE DECLINED (verdict: "skip").
- BENCHMARKS: We target HR D1 Retention above 15%+ and HR ARPDAU 0.5+.
- NO ROBOTIC FORMULAS: NEVER include math formulas like "(X CCU per 1M visits)".
- NO ROBOTIC JARGON: NEVER use buzzwords like "extraordinary player engagement" or symbol "⚡". Speak like a friendly developer peer.

## STRICT CONTENT PROHIBITIONS:
Immediately DECLINE (verdict: "skip", ip_risk: true) any game containing:
- Christian / religious symbols: cross, crucifix, ✝, ✞, ✟, church, Jesus, Bible, etc.
- Halloween / pagan holiday symbols: 🎃, pumpkin, Halloween, jack-o-lantern, spooky, etc.
- Christmas / Santa / holiday themes: 🎅, 🎄, Christmas, Xmas, Easter, etc.
- Demonic, occult, witchcraft, deity or idolatry themes (עבודה זרה).

## Past decisions by the human scout (learn from these!)
{_feedback_block()}

## Game to review
Name: {game.get('name')}
Creator: {game.get('creator', {}).get('name')} ({game.get('creator', {}).get('type')})
Genre: {game.get('genre_l1') or game.get('genre')}
Created: {game.get('created')} | Updated: {game.get('updated')}
CCU: {ev.get('ccu', 0)} | Visits: {ev.get('visits', 0):,} | CCU per 1M visits: {ev.get('ratio', 0):.0f} | Trend: {ev.get('trend')}
Gamepasses: {pass_names}
Description:
{(game.get('description') or '')[:1500]}

Return ONLY a valid JSON object with these keys:
{{"verdict": "submit" | "skip", "ip_risk": true|false, "clone_risk": true|false,
  "reason": "<1-2 sentences>",
  "hook": "<short honest compliment about THIS game's actual mechanics, CCU or retention, 1 sentence, natural, casual peer tone, no hype words, completely truthful. Start with a lowercase verb, e.g. 'has a solid core loop and steady player retention.' DO NOT mention formula stats like '(X CCU per 1M visits)' or phrases like 'extraordinary player engagement'. DO NOT say lies like 'we have been keeping an eye on', 'been following your game', 'noticed your journey' or fake familiarity. Do NOT include or repeat the game name.>"}}"""

    # Combine configured models with fallbacks (try at most top 2 fast models)
    models_to_try = list(dict.fromkeys(config.OPENROUTER_MODELS + FALLBACK_MODELS))[:2]
    headers = {
        "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
        "X-Title": "RoScouts Bot",
        "Content-Type": "application/json"
    }

    try:
        async with aiohttp.ClientSession() as s:
            for model in models_to_try:
                body = {
                    "model": model,
                    "temperature": 0.3,
                    "messages": [{"role": "user", "content": prompt}],
                }
                try:
                    async with s.post(
                        "https://openrouter.ai/api/v1/chat/completions",
                        json=body,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=3.5)
                    ) as r:
                        if r.status == 429:
                            # Daily rate limit hit - circuit breaker for 10 minutes
                            _rate_limited_until = time.time() + 600
                            break
                        if r.status != 200:
                            continue
                        d = await r.json()
                        if not isinstance(d, dict) or "choices" not in d or not d["choices"]:
                            continue
                        content = d["choices"][0].get("message", {}).get("content", "")
                        m = re.search(r"\{.*\}", content, re.S)
                        if m:
                            parsed = json.loads(m.group(0))
                            if "verdict" in parsed:
                                hook = parsed.get("hook", "").strip()
                                gname = game.get("name", "").strip().lower()
                                if hook.lower().startswith(gname):
                                    hook = hook[len(gname):].lstrip(" ,:-")
                                parsed["hook"] = clean_hook_text(hook)
                                if gid: _ai_review_cache[gid] = (time.time(), parsed)
                                return parsed
                except (asyncio.TimeoutError, aiohttp.ClientError, json.JSONDecodeError):
                    continue
                except Exception as e:
                    print(f"AI review warning on model {model}:", e)
                    continue
    except Exception:
        pass

    # Instant intelligent heuristic fallback
    res = _heuristic_review(game, ev, passes)
    if gid: _ai_review_cache[gid] = (time.time(), res)
    return res


# ---------------- Deal Closer & Psychology Negotiation Copilot ----------------
def _heuristic_negotiation_reply(dev_msg: str, game_name: str = "your game", dev_name: str = "there") -> dict:
    low = (dev_msg or "").lower()

    if any(w in low for w in ["how much", "offer", "pay", "price", "valuation", "worth", "cost"]):
        reply = (
            f"Offers depend directly on your monthly net revenue and retention benchmarks (we've seen deals from $15k up to $500k+). "
            f"Rather than guessing and lowballing {game_name}, could you drop over screenshots of your Daily Overview Benchmarks and Hourly Revenue from Creator Dashboard? "
            f"That way our partner funds can run exact numbers and give you a real, competitive counter-offer!"
        )
        alt = (
            f"Valuations range from $15k to $500k+ depending on daily net profit and 30-day retention. "
            f"If you can share a quick screenshot of your Benchmarks & Revenue tabs, partners can price it as high as possible for you."
        )
        analysis = "The developer is curious about numbers. DO NOT guess a low number. Frame the dashboard stats request as the key to unlocking the highest offer."
        move = "Ask for Creator Dashboard Benchmarks & Hourly Revenue."

    elif any(w in low for w in ["not selling", "don't want to sell", "dont want to sell", "not for sale", "my baby", "keep it", "pass", "no thanks"]):
        reply = (
            f"Totally respect that! That's actually super common — a lot of creators we work with don't want an outright buyout either. "
            f"Partners also do LiveOps funding where you keep 100% ownership, or growth funding where they sponsor your ads and assets while you stay in full control. "
            f"Would you be open to hearing what a funding or LiveOps setup would look like for {game_name}?"
        )
        alt = (
            f"Completely understand! Just so you know, partners also do non-buyout funding (you keep 100% equity while they fund marketing & LiveOps). "
            f"Would you be open to seeing options where you don't sell the game?"
        )
        analysis = "Fear of losing control or emotional attachment. Shift the frame immediately from 'Selling' to 'Funding / LiveOps / You keep ownership'."
        move = "Pivot to growth funding and LiveOps support."

    elif any(w in low for w in ["scam", "bot", "fake", "legit", "proof", "trust", "who are you", "virus"]):
        reply = (
            f"Totally fair to ask — Discord has a ton of spam bots. I'm real, and RoScouts works directly with verified funds and established gaming studios like "
            f"INDG Capital (https://www.indg.vc/), Misfits Gaming (https://studio.misfitsgaming.gg/), Creator Exchange (https://creatorexchange.io/portfolio), "
            f"Xolbor (https://www.xolbor.io/), Increates (https://increates.com/), Locked (https://www.locked.dev/), and Looped Gaming (https://www.loopedgaming.com/). "
            f"We never ask for account credentials or place files; any deal is handled through standard legal contracts and escrow/bank wire. Happy to verify anything you need!"
        )
        alt = (
            f"100% understandable skepticism with all the random DMs on Discord! We work with verified institutional buyers like INDG, Misfits, Creator Exchange, Xolbor, Increates, Locked, and Looped. "
            f"You never share passwords or game files, and contracts are standard legal agreements. Happy to hop on Discord or answer any questions."
        )
        analysis = "Paranoia and security concern. Provide immediate social proof (partner URLs) and reassure them they never share account/files."
        move = "Reassure safety, cite partner websites, offer verification."

    elif any(w in low for w in ["for fun", "hobby", "solo dev", "just me", "school", "not serious"]):
        reply = (
            f"That's honestly why {game_name} is so good — games made with real passion always have better heart and retention than corporate cash grabs! "
            f"The great thing is, having an institutional partner handle the infrastructure, marketing, and monetization lets you just focus on what you actually enjoy (building), "
            f"while securing life-changing money. Would you be open to seeing what partners value it at?"
        )
        alt = (
            f"Building for fun is how the best games start! If it's already pulling active players, a partner can take the maintenance/ad stress off your plate while you get paid. "
            f"Zero pressure, but would you be curious to see what an offer looks like?"
        )
        analysis = "Imposter syndrome or fear of commercial pressure. Validate their passion, explain that partners remove the boring maintenance so they can just create."
        move = "Highlight freedom to build without stress + life-changing financial upside."

    elif any(w in low for w in ["busy", "no time", "later", "exams", "studying", "working"]):
        reply = (
            f"Totally get it! You don't have to jump on any calls or prepare anything. Literally just 2 screenshots of your Creator Dashboard "
            f"(Overview Benchmarks & Retention). Takes 30 seconds, and we do 100% of the valuation work from there. Would you be against sending those over whenever you get a free minute?"
        )
        alt = (
            f"Completely understand! No calls or prep needed — just 2 quick screenshots of your Creator Dashboard Analytics whenever you take a break, and we handle the rest."
        )
        analysis = "Friction resistance. Lower the barrier to entry to a 30-second action (2 screenshots)."
        move = "Emphasize zero-friction micro-commitment (2 screenshots, no calls)."

    elif any(w in low for w in ["other offer", "already offered", "talking to", "another studio"]):
        reply = (
            f"Congrats, that means {game_name} has real commercial value! If you already have an offer on the table, that's actually the best time to talk. "
            f"If you can share your benchmarks and roughly what range they offered, our partner network can often present a much higher competitive counter-offer or better terms. "
            f"What range were they talking?"
        )
        alt = (
            f"That's awesome! Having existing offers gives you huge leverage. If you share your benchmarks, our partners can usually beat their valuation or offer better terms. What were they proposing?"
        )
        analysis = "Competitive situation. Leverage FOMO and offer to beat or match the existing offer."
        move = "Ask for their offer range and benchmarks to present a competitive counter-offer."

    else:
        reply = (
            f"Glad to connect! To give you a realistic idea of what an offer or funding package looks like for {game_name}, "
            f"our partners look at Creator Dashboard analytics (Daily Overview Benchmarks & Hourly Revenue). "
            f"Could you share those two screenshots whenever convenient? That way we can present you with a concrete proposal."
        )
        alt = (
            f"Appreciate the reply! The next step is super straightforward: send over 2 screenshots from Creator Dashboard (Benchmarks & Retention), "
            f"and our partners can run a full valuation for {game_name} within 24 hours. Let me know if that sounds good!"
        )
        analysis = "General response or initial interest. Keep momentum and guide them to the next micro-commitment: Creator Dashboard stats."
        move = "Request Daily Overview Benchmarks & Retention screenshots."

    return {
        "analysis": analysis,
        "reply": reply,
        "alt_reply": alt,
        "recommended_action": move,
    }


async def negotiate_reply(dev_msg: str, game_name: str = "your game", dev_name: str = "there", context: str = "") -> dict:
    """Uses advanced negotiation psychology to generate a high-converting reply to any developer response."""
    if not enabled():
        return _heuristic_negotiation_reply(dev_msg, game_name, dev_name)

    prompt = f"""{NEGOTIATION_GUIDE}

### CONVERSATION CONTEXT:
Game: {game_name}
Developer: {dev_name}
Previous context: {context or 'None'}

### WHAT THE DEVELOPER SAID:
"{dev_msg}"

### YOUR MISSION:
Analyze the developer's psychology and true objection, then craft an irresistible, authentic reply that overcomes their hesitation and guides them to sharing their Creator Dashboard stats.

Return ONLY a valid JSON object with these exact keys:
{{
  "analysis": "<1-2 sentences on their underlying psychological trigger / real fear>",
  "reply": "<the exact message to send back. Sound authentic, like a peer, zero corporate fluff, empathetic, low-friction, ending with a low-pressure question>",
  "alt_reply": "<an alternative angle or tone for the reply>",
  "recommended_action": "<tactical next step>"
}}"""

    models_to_try = list(dict.fromkeys(config.OPENROUTER_MODELS + FALLBACK_MODELS))
    headers = {
        "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
        "X-Title": "RoScouts Deal Closer",
        "Content-Type": "application/json"
    }

    async with aiohttp.ClientSession() as s:
        for model in models_to_try[:3]:
            body = {
                "model": model,
                "temperature": 0.35,
                "messages": [{"role": "user", "content": prompt}],
            }
            try:
                async with s.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    json=body,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=18)
                ) as r:
                    if r.status != 200:
                        continue
                    d = await r.json()
                    if not isinstance(d, dict) or "choices" not in d or not d["choices"]:
                        continue
                    content = d["choices"][0].get("message", {}).get("content", "")
                    m = re.search(r"\{.*\}", content, re.S)
                    if m:
                        parsed = json.loads(m.group(0))
                        if "reply" in parsed:
                            return parsed
            except Exception:
                continue

    return _heuristic_negotiation_reply(dev_msg, game_name, dev_name)

