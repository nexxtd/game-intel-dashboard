"""Robust AI scout via OpenRouter free models with automatic multi-model fallback and heuristic failover."""
import re
import json
import pathlib
import asyncio
import aiohttp
import time
import config
import db

_model_cooldowns: dict[str, float] = {}
_daily_free_exhausted_until: float = 0.0
_ai_review_cache: dict[int, tuple[float, dict]] = {}
_rr_counter: int = 0

KNOWLEDGE = (pathlib.Path(__file__).parent / "knowledge" / "scouting_guide.md").read_text(encoding="utf-8")
try:
    NEGOTIATION_GUIDE = (pathlib.Path(__file__).parent / "knowledge" / "negotiation_psychology.md").read_text(encoding="utf-8")
except Exception:
    NEGOTIATION_GUIDE = "You are a master negotiation psychologist closing deals for Roblox creators."

# Fast, verified free OpenRouter models prioritized by observed reliability and latency
FALLBACK_MODELS = [
    "cohere/north-mini-code:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "liquid/lfm-3-1.7b:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
]


def _ordered_models(max_models: int = 4) -> list[str]:
    """Return active non-cooled OpenRouter models rotated across fast providers."""
    global _rr_counter
    now = time.time()
    configured = [m for m in (config.OPENROUTER_MODELS or []) if ":free" not in m and m not in FALLBACK_MODELS]
    extra_cfg = [m for m in (config.OPENROUTER_MODELS or []) if m not in configured]
    # Rotate only among the top 3 verified fast models to distribute RPM across providers
    fast_pool = list(FALLBACK_MODELS[:3])
    rot = _rr_counter % len(fast_pool)
    _rr_counter += 1
    rotated_fast = fast_pool[rot:] + fast_pool[:rot]
    candidates = list(dict.fromkeys(configured + rotated_fast + FALLBACK_MODELS[3:] + extra_cfg))
    if now < _daily_free_exhausted_until:
        candidates = [m for m in candidates if ":free" not in m]
        if not candidates:
            return []
    ready = [m for m in candidates if _model_cooldowns.get(m, 0.0) <= now]
    if not ready:
        # If every model recently hit cooldown, try the ones whose cooldown expires soonest
        ready = sorted(candidates, key=lambda m: _model_cooldowns.get(m, 0.0))
    return ready[:max_models]


def _parse_json_object(raw: str, required_keys: tuple[str, ...]) -> dict | None:
    if not raw:
        return None
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I | re.S).strip()
    for candidate in [cleaned, *re.findall(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", cleaned, flags=re.S)]:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict) and all(k in parsed for k in required_keys):
                return parsed
        except Exception:
            continue
    m = re.search(r"\{.*\}", cleaned, flags=re.S)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict) and all(k in parsed for k in required_keys):
                return parsed
        except Exception:
            pass
    return None


async def _call_gemini_json(
    prompt: str,
    required_keys: tuple[str, ...],
    temperature: float = 0.3,
    timeout_s: float = 10.0,
) -> dict | None:
    """Call Gemini (gemini-3-flash-preview / gemini-3.5-flash / etc.) and parse JSON response."""
    try:
        import wa_scout
        keys = wa_scout._keys("gemini")
        if not keys:
            return None
        models = list(dict.fromkeys([wa_scout.GEMINI_MODEL] + wa_scout.GEMINI_FALLBACKS))
    except Exception:
        import os
        k = (os.getenv("GEMINI_API_KEY") or "").strip()
        if not k:
            return None
        keys = [k]
        models = ["gemini-3-flash-preview", "gemini-3.5-flash", "gemini-flash-latest"]

    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": 2000,
            "responseMimeType": "application/json",
        },
    }
    try:
        async with aiohttp.ClientSession() as s:
            for key in keys:
                for model in models:
                    if _model_cooldowns.get(f"gemini:{model}", 0.0) > time.time():
                        continue
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                    try:
                        async with s.post(
                            url,
                            json=body,
                            headers={"x-goog-api-key": key},
                            timeout=aiohttp.ClientTimeout(total=timeout_s),
                        ) as r:
                            if r.status == 429:
                                _model_cooldowns[f"gemini:{model}"] = time.time() + 65
                                continue
                            if r.status in (400, 404):
                                _model_cooldowns[f"gemini:{model}"] = time.time() + 600
                                continue
                            if r.status != 200:
                                continue
                            d = await r.json(content_type=None)
                            cand = (d.get("candidates") or [{}])[0]
                            parts = (cand.get("content") or {}).get("parts") or []
                            raw = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                            parsed = _parse_json_object(raw, required_keys)
                            if parsed is not None:
                                parsed["_model"] = f"gemini/{model}"
                                return parsed
                    except (asyncio.TimeoutError, aiohttp.ClientError):
                        continue
                    except Exception as e:
                        print(f"Gemini AI warning on {model}:", e)
                        continue
    except Exception:
        pass
    return None


async def _call_openrouter_json(
    prompt: str,
    required_keys: tuple[str, ...],
    title: str = "Dashy Bot",
    temperature: float = 0.3,
    timeout_s: float = 8.0,
    max_models: int = 5,
) -> dict | None:
    global _daily_free_exhausted_until
    if not enabled():
        return None
    # 1. Try Gemini first (fastest, most accurate JSON output)
    gem = await _call_gemini_json(prompt, required_keys, temperature=temperature, timeout_s=min(12.0, timeout_s + 2.0))
    if gem is not None:
        return gem
    # 2. Try any other configured multi-provider AI from wa_scout (Groq, Cerebras, Mistral, GitHub, GLM)
    try:
        import wa_scout
        other_providers = [p for p in wa_scout._providers() if p not in ("gemini", "openrouter")]
        if other_providers:
            raw = await wa_scout._call_free("Return ONLY valid JSON matching the requested schema.", [], prompt, [])
            parsed = _parse_json_object(raw or "", required_keys)
            if parsed is not None:
                parsed["_model"] = other_providers[0]
                return parsed
    except Exception:
        pass
    # 3. Fallback to OpenRouter models
    if not config.OPENROUTER_API_KEY:
        return None
    models = _ordered_models(max_models=max_models)
    if not models:
        return None
    headers = {
        "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
        "X-Title": title,
        "Content-Type": "application/json",
    }
    try:
        async with aiohttp.ClientSession() as s:
            for model in models:
                if ":free" in model and time.time() < _daily_free_exhausted_until:
                    continue
                body = {
                    "model": model,
                    "temperature": temperature,
                    "messages": [{"role": "user", "content": prompt}],
                }
                try:
                    async with s.post(
                        "https://openrouter.ai/api/v1/chat/completions",
                        json=body,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=timeout_s),
                    ) as r:
                        if r.status == 429:
                            err_txt = await r.text()
                            rem = r.headers.get("X-RateLimit-Remaining")
                            reset_ms = r.headers.get("X-RateLimit-Reset")
                            if (":free" in model) and ("free-models-per-day" in err_txt or rem == "0"):
                                try:
                                    reset_ts = float(reset_ms) / 1000.0 if reset_ms else (time.time() + 1800)
                                    _daily_free_exhausted_until = min(time.time() + 3600, max(time.time() + 300, reset_ts))
                                except Exception:
                                    _daily_free_exhausted_until = time.time() + 1800
                                continue
                            _model_cooldowns[model] = time.time() + 600
                            continue
                        if r.status in (400, 404, 502, 503):
                            _model_cooldowns[model] = time.time() + 120
                            continue
                        if r.status != 200:
                            continue
                        d = await r.json()
                        if not isinstance(d, dict) or not d.get("choices"):
                            continue
                        msg = d["choices"][0].get("message") or {}
                        raw = msg.get("content") or msg.get("reasoning") or ""
                        parsed = _parse_json_object(raw, required_keys)
                        if parsed is not None:
                            parsed["_model"] = model
                            return parsed
                except (asyncio.TimeoutError, aiohttp.ClientError, json.JSONDecodeError):
                    continue
                except Exception as e:
                    print(f"AI warning on model {model}:", e)
                    continue
    except Exception:
        return None
    return None


def enabled():
    try:
        import wa_scout
        if wa_scout.enabled():
            return True
    except Exception:
        pass
    import os
    return bool(config.OPENROUTER_API_KEY or os.getenv("GEMINI_API_KEY"))


def _feedback_block():
    rows = db.recent_feedback(30)
    if not rows:
        return "No specific human scout reviews yet. Strictly enforce the default golden ratio guidelines."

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

    # Auto decline / IP check / Clone & Mod check / Religious / Idolatry check / Max visits check
    is_blk, blk_reason = config.check_blocked(name, desc)
    low = f"{name} {(desc or '')[:400]}".lower()
    ip_risk = is_blk or any(k in low for k in config.BLOCKED_KEYWORDS if k != "mount")
    clone_markers = (
        "clone", "[modded]", " modded", "reupload", "fangame", "fan game",
        "fan-made", "unofficial", "uncopylocked", "free admin",
    )
    clone_risk = bool(game.get("copyingAllowed")) or any(m in name.lower() for m in clone_markers) or "[copy]" in name.lower()
    too_many_visits = visits > config.MAX_VISITS
    too_few_visits = visits < getattr(config, "MIN_VISITS", 100_000)
    too_few_ccu = ccu < getattr(config, "MIN_CCU", 300)

    verdict = "skip" if (ip_risk or clone_risk or too_many_visits or too_few_visits or too_few_ccu or ev.get("decline")) else "submit"

    # Craft a natural, professional personalized hook (strictly no robotic jargon or formulas)
    # Only things anyone can see on the game page (no retention claims: a scout can't see retention)
    upd = re.search(r"\[([^\]]*\b(?:upd\w*|new|release|w\d+|island|world)\b[^\]]*)\]", name, re.IGNORECASE)
    if upd:
        hook = "just dropped a new update, looks great"
    elif age < 45 and ccu >= 100:
        hook = f"is already pulling around {ccu:,} players after {age} days"
    elif like and like >= 0.88:
        hook = f"has a {like:.0%} like ratio, players clearly enjoy it"
    else:
        hook = ""

    hook = clean_hook_text(hook) if hook else ""

    if too_many_visits:
        reason = f"Visits exceed max limit ({visits:,} > {config.MAX_VISITS:,})"
    elif too_few_visits:
        reason = f"Visits below minimum ({visits:,} < {config.MIN_VISITS:,})"
    elif too_few_ccu:
        reason = f"CCU below minimum ({ccu:,} < {config.MIN_CCU:,})"
    elif clone_risk:
        reason = "Likely modded/copycat/reupload or uncopylocked kit without original IP."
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
        "ai_source": "heuristic",
    }


async def review(game: dict, ev: dict, passes: list | None) -> dict:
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
            "reason": f"Visits exceed max limit: {visits:,} > {config.MAX_VISITS:,}",
            "hook": "exceeds target visit criteria.",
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
            "hook": "is not suitable for scouting.",
        }
        if gid: _ai_review_cache[gid] = (time.time(), res)
        return res

    if not enabled():
        res = _heuristic_review(game, ev, passes)
        if gid: _ai_review_cache[gid] = (time.time(), res)
        return res

    min_ccu = getattr(config, "MIN_CCU", 300)
    min_visits = getattr(config, "MIN_VISITS", 100_000)
    max_visits = getattr(config, "MAX_VISITS", 999_999)
    like_str = f"{ev['like']:.0%}" if ev.get("like") is not None else "unknown"
    pass_names = ", ".join(p.get("name", "") for p in (passes or [])[:20]) or "none"
    prompt = f"""{KNOWLEDGE}

## HARD CONSTRAINTS:
- ACTIVE VISIT WINDOW: {min_visits:,} to {max_visits:,} visits. Games outside this window MUST BE DECLINED (verdict: "skip").
- ACTIVE CCU FLOOR: Strictly {min_ccu:,}+ concurrent players. Games below {min_ccu:,} CCU MUST BE DECLINED (verdict: "skip"). Strongly favor 300+ CCU OR high-efficiency original games (>=500 CCU per 1M visits).
- BENCHMARKS: Target HR D1 Retention >= 15%, HR ARPDAU >= 0.50, real monetization (passes/dev products), and active updates. Note: Roblox's public API only lists Gamepasses; many strong games monetize via in-game Developer Products, so NEVER reject a healthy-ratio original game solely because public Gamepasses count is 0.
- NO ROBOTIC FORMULAS: NEVER include math formulas like "(X CCU per 1M visits)".
- NO ROBOTIC JARGON: NEVER use buzzwords like "extraordinary player engagement" or symbol "⚡". Speak like a friendly developer peer.

## STRICT CONTENT PROHIBITIONS:
Immediately DECLINE (verdict: "skip", ip_risk: true) any game containing:
- Christian / religious symbols: cross, crucifix, ✝, ✞, ✟, church, Jesus, Bible, etc.
- Halloween / pagan holiday symbols: 🎃, pumpkin, Halloween, jack-o-lantern, spooky, etc.
- Christmas / Santa / holiday themes: 🎅, 🎄, Christmas, Xmas, Easter, etc.
- Demonic, occult, witchcraft, deity or idolatry themes (עבודה זרה).
- Direct clones/modded reuploads (e.g. "Steal a...", "Grow a Garden" copycats, "[Modded]", uncopylocked kits) or third-party trademark/anime IP infringement.

## Past decisions by the human scout (learn from these!)
{_feedback_block()}

## Game to review
Name: {game.get('name')}
Creator: {game.get('creator', {}).get('name')} ({game.get('creator', {}).get('type')})
Genre: {game.get('genre_l1') or game.get('genre')}
Created: {game.get('created')} | Updated: {game.get('updated')}
CCU: {ev.get('ccu', 0)} | Visits: {ev.get('visits', 0):,} | Ratio: {ev.get('ratio', 0):.0f}/1M | Like ratio: {like_str} | Trend: {ev.get('trend')}
Gamepasses ({len(passes) if passes is not None else 'unknown'}): {pass_names}
Description:
{(game.get('description') or '')[:1500]}

Return ONLY a valid JSON object with these keys:
{{"verdict": "submit" | "skip", "ip_risk": true|false, "clone_risk": true|false,
  "reason": "<1-2 sentences>",
  "hook": "<short honest compliment about ONE concrete thing in THIS game: a mechanic, feature, theme or recent update named in its title or description (e.g. the ragdoll launcher, the co-op boss fights, the new island update). 1 short clause, casual peer tone, no hype words, completely truthful. Start with a lowercase verb, e.g. 'has a really fun ragdoll launch system' or 'just dropped a big island update'. Never claim retention, revenue or anything a player can't see. If the description gives nothing concrete, return an empty string. DO NOT mention formula stats like '(X CCU per 1M visits)' or phrases like 'extraordinary player engagement'. DO NOT say lies like 'we have been keeping an eye on', 'been following your game', 'noticed your journey' or fake familiarity. Do NOT include or repeat the game name.>"}}"""

    parsed = await _call_openrouter_json(
        prompt,
        required_keys=("verdict",),
        title="Dashy Bot",
        temperature=0.25,
        timeout_s=11.0,
        max_models=4,
    )
    if parsed:
        verdict = str(parsed.get("verdict", "")).strip().lower()
        parsed["verdict"] = "submit" if verdict == "submit" else "skip"
        hook = str(parsed.get("hook", "")).strip()
        gname = game.get("name", "").strip().lower()
        if gname and hook.lower().startswith(gname):
            hook = hook[len(gname):].lstrip(" ,:-")
        parsed["hook"] = clean_hook_text(hook)
        parsed["ip_risk"] = bool(parsed.get("ip_risk", False))
        parsed["clone_risk"] = bool(parsed.get("clone_risk", False))
        parsed["ai_source"] = parsed.pop("_model", "openrouter")
        if gid: _ai_review_cache[gid] = (time.time(), parsed)
        return parsed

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
            f"Totally fair to ask — Discord has a ton of spam bots. I'm real, I'm an independent scout and I introduce games to established gaming studios and funds like "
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

    parsed = await _call_openrouter_json(
        prompt,
        required_keys=("reply",),
        title="Dashy Deal Closer",
        temperature=0.35,
        timeout_s=16.0,
        max_models=5,
    )
    if parsed:
        parsed.pop("_model", None)
        return parsed

    return _heuristic_negotiation_reply(dev_msg, game_name, dev_name)


async def closer_reply(
    developer_message: str = "",
    game_name: str = "your game",
    deal_stage: str = "inquiry",
    conversation_history=None,
) -> dict:
    """Compatibility wrapper for serverless Deal Closer endpoints."""
    ctx = f"Stage: {deal_stage}"
    if conversation_history:
        ctx += f" | History: {str(conversation_history)[:500]}"
    return await negotiate_reply(
        dev_msg=developer_message,
        game_name=game_name or "your game",
        context=ctx,
    )

