"""Official, public Roblox web APIs only (no scraping, no login, no bypass - 100% compliant with Roblox TOS)."""
import time
import re
import uuid
import asyncio
import urllib.parse
import aiohttp
import config

HEADERS = {
    # Identify honestly instead of pretending to be a browser. Public endpoints only, with 429 back-off below.
    "User-Agent": "Dashy/1.0 (personal game-scouting tool; public data only)",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}

DISCORD_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord\.com/invite|dsc\.gg|invite\.gg|discord\.me|discord\.io)/(?:invite/)?[A-Za-z0-9_-]+",
    re.I,
)
DISCORD_OBFUSCATED_RE = re.compile(
    r"(?:discord\s*(?:\(\s*dot\s*\)|\.)\s*gg\s*/\s*|(?:\bgg|discord)\s*/\s*)([A-Za-z0-9_-]{3,32})",
    re.I,
)
DISCORD_SHORT_RE = re.compile(
    r"(?:^|[\s,;|(])(?:\.gg/|/gg/)([A-Za-z0-9_-]{2,32})",
    re.I,
)
DISCORD_TAG_RE = re.compile(
    r"(?:^|[\s,;|(])(?:dc|dsc|dis|dizzy|discord|disc|cord|tag|blue\s*app)\s*[:=\-–—]\s*@?([A-Za-z0-9_.\-#]{2,32})",
    re.I,
)
DISCORD_COMMS_RE = re.compile(
    r"(?:^|[\s,;|(])(?:comms|communications)(?:\s*code)?\s*[:=\-–—]\s*([A-Za-z0-9_-]{2,32})",
    re.I,
)
SOCIAL_RE = re.compile(
    r"https?://(?:www\.)?(?:x\.com|twitter\.com|youtube\.com|tiktok\.com|guilded\.gg|github\.com|bsky\.app|instagram\.com|twitch\.tv)/[^\s)]+",
    re.I,
)
DISCORD_RE = DISCORD_URL_RE  # Backward compatibility

DEV_ROLE_KEYWORDS = (
    "lead", "head", "director", "developer", "dev", "scripter", "programmer",
    "coder", "builder", "animator", "modeller", "owner", "founder", "creator",
    "co-owner", "admin", "executive"
)


def extract_contacts_from_text(text: str | None) -> dict:
    if not text:
        return {"discord_links": [], "discord_tags": [], "socials": []}

    links = []
    tags = []
    socials = []

    # 1. Standard / disguised discord URLs
    for m in DISCORD_URL_RE.finditer(text):
        u = m.group(0).strip().rstrip(".,;)")
        if not u.startswith("http"):
            u = f"https://{u}"
        links.append(u)

    # 1b. Spaced / obfuscated invites like "discord . gg / xyz" or "discord(dot)gg/xyz"
    for m in DISCORD_OBFUSCATED_RE.finditer(text):
        code = m.group(1).strip().rstrip(".,;)")
        if code and code.lower() not in ("invite", "server", "community", "link"):
            links.append(f"https://discord.gg/{code}")

    # 2. .gg/code shorthand
    for m in DISCORD_SHORT_RE.finditer(text):
        code = m.group(1).strip().rstrip(".,;)")
        if code:
            links.append(f"https://discord.gg/{code}")

    # 3. comms / communications code
    for m in DISCORD_COMMS_RE.finditer(text):
        code = m.group(1).strip().rstrip(".,;)")
        if code and len(code) >= 3:
            links.append(f"https://discord.gg/{code}")

    # 4. dc: username / discord: username#0000 tags
    for m in DISCORD_TAG_RE.finditer(text):
        raw_tag = m.group(1).strip().rstrip(".,;)")
        if raw_tag and not raw_tag.startswith("http") and not any(raw_tag in l for l in links):
            if len(raw_tag) >= 2 and raw_tag.lower() not in ("link", "server", "code", "join", "chat", "community", "below", "bio"):
                tags.append(raw_tag)

    # 5. External socials (X, YouTube, etc.)
    for m in SOCIAL_RE.finditer(text):
        s = m.group(0).strip().rstrip(".,;)")
        socials.append(s)

    return {
        "discord_links": list(dict.fromkeys(links)),
        "discord_tags": list(dict.fromkeys(tags)),
        "socials": list(dict.fromkeys(socials)),
    }


def make_locators(game_name: str = "", owner_name: str = "", group_id: int | None = None, owner_id: int | None = None) -> dict:
    """Generates 1-click legal web search locators that bypass public API opacity."""
    g_enc = urllib.parse.quote(game_name.strip()) if game_name else ""
    o_enc = urllib.parse.quote(owner_name.strip()) if owner_name else ""

    loc = {}
    if g_enc:
        loc["disboard"] = f"https://disboard.org/search?keyword={g_enc}"
        loc["google_discord"] = f"https://www.google.com/search?q=site%3Adiscord.gg+%22{g_enc}%22"
        loc["topgg"] = f"https://top.gg/servers/search?q={g_enc}"
        loc["x_search"] = f"https://x.com/search?q=%22{g_enc}%22%20(discord%20OR%20dc)&f=live"
    if o_enc:
        loc["devforum"] = f"https://www.google.com/search?q=site%3Adevforum.roblox.com+%22{o_enc}%22+(portfolio+OR+discord+OR+contact)"
        loc["devforum_profile"] = f"https://devforum.roblox.com/u/{o_enc}/summary"
        loc["google_owner_discord"] = f"https://www.google.com/search?q=site%3Adiscord.gg+%22{o_enc}%22"
        loc["disboard_owner"] = f"https://disboard.org/search?keyword={o_enc}"
        loc["x_owner"] = f"https://x.com/search?q=%22{o_enc}%22%20(discord%20OR%20dc)&f=live"
    if group_id:
        loc["roblox_group"] = f"https://www.roblox.com/communities/{group_id}"
    if owner_id:
        loc["roblox_owner"] = f"https://www.roblox.com/users/{owner_id}/profile"
        loc["rolimons_owner"] = f"https://www.rolimons.com/player/{owner_id}"
    return loc


_roblox_429_until: dict[str, float] = {}   # endpoint (url without query) -> cool-down end; each has its own limit
_roblox_last_req = 0.0
_ROBLOX_MIN_GAP_S = 0.05   # at most ~20 requests a second from this copy
_social_links_401_until = 0.0
_PACE: dict = {}


def _pace_lock() -> asyncio.Lock:
    """One lock per event loop (the bot, the web server and scripts each run their own)."""
    loop = asyncio.get_running_loop()
    lock = _PACE.get(id(loop))
    if lock is None:
        lock = _PACE[id(loop)] = asyncio.Lock()
    return lock


# Extra long-tail search words for the small-game hunt (discover_small rotates through all of them)
_MORE_TERMS = ["simulator new","obby but","escape the","survive the","find the","guess the","tycoon 2","story","chapter","horror new","backrooms","doors like","hide and seek","tag","parkour","climb","jump","glide","fly","swim","race","kart","bike","skate","snowboard","ski","golf","soccer","basketball","football","baseball","volleyball","tennis","boxing new","wrestling","sword","katana","ninja","samurai","anime","fighting","battlegrounds new","pvp arena","1v1","duels","sniper","fps new","zombie","survival new","island","raft","boat","submarine","ocean","volcano","desert","jungle","arctic","moon","mars","planet","galaxy","alien","robot","mech new","dragon","dino","shark","cat","dog","bunny","fox","bee","ant","slime","blob","cube","ball","marble","domino","stack","tower","build","base","fort","castle","village","city","town","neighborhood","mall","hospital","police","prison","jail break","bank","casino","lottery","gacha","spin","wheel","luck","rng new","aura","rarity","collect","catch","fish new","hunt","trap","bug","plant","garden","flower","tree","wood","chop","mine new","drill","excavate","treasure","pirate new","sail","cannon","war","army","soldier","tank","plane","helicopter","rocket","launch","car crash","destruction new","smash","break","punch","kick","strength","muscle","gym","lift","train new","speed","run","walk","step","click","tap","idle new","afk","merge","upgrade","evolve","grow","feed","eat","food","pizza","burger","sushi","ice cream","candy","cake","coffee","tea","juice","smoothie","farm new","cow","chicken","horse","pet new","adopt","care","vet","school","class","teacher","exam","quiz","trivia","math","word","draw","paint","color","art","music","piano","guitar","dance","sing","concert","fashion","dress","outfit","makeup","hair","nail","spa","hotel","airport","train station","bus","taxi","uber","pizza delivery","mail","package","warehouse","forklift","crane","construction","road","bridge","dam","power","electric","nuclear","lab","science","chemistry","potion","witch","ghost","haunted","creepy","monster","nextbot","rake","slender","clown","puppet","toy","doll","lego","block","pixel","retro","8 bit","2d","top down","side scroller","platformer","metroidvania","souls","boss","raid","dungeon new","loot","craft","forge","smith","armor","shield","bow","arrow","archer","mage","spell","elemental","fire","ice","water","earth","wind","lightning","shadow","light","dark","void","chaos","order","cult","ritual","myth","legend","god","titan","giant","tiny","shrink","size","fat","tall","long neck","stretch","noodle new","ragdoll new","physics new","gravity","bounce","spring","rope","grapple","hook","swing"]


class Roblox:
    def __init__(self):
        self.session: aiohttp.ClientSession | None = None

    async def _s(self):
        if self.session is None or self.session.closed:
            headers = dict(HEADERS)
            self.session = aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=15), trust_env=True)
        return self.session

    async def _wait_turn(self, url: str = ""):
        """Respect Roblox's limits: wait out the whole cool-down after a 429 on this endpoint (never retry early),
        and keep a small gap between requests so bursts don't trigger one. Only the endpoint that was limited
        waits: a big scan tripping games.roblox.com/v1/games must not freeze votes, icons or group lookups."""
        global _roblox_last_req
        while True:
            wait_s = _roblox_429_until.get(url, 0.0) - time.time()
            if wait_s <= 0:
                break
            await asyncio.sleep(min(wait_s, 30.0))
        async with _pace_lock():
            gap = _ROBLOX_MIN_GAP_S - (time.time() - _roblox_last_req)
            if gap > 0:
                await asyncio.sleep(gap)
            _roblox_last_req = time.time()

    @staticmethod
    def _cooldown(r, attempt: int, url: str) -> None:
        """After a 429: wait what Roblox asks for (Retry-After), else back off 10s, 20s, 40s... up to 2 min."""
        try:
            ask = float(r.headers.get("Retry-After") or 0)
        except ValueError:
            ask = 0
        wait_s = max(ask, 10.0, min(10.0 * (2 ** attempt), 120.0))
        _roblox_429_until[url] = max(_roblox_429_until.get(url, 0.0), time.time() + wait_s)
        print(f"⚠️ Roblox API 429 rate limit on {url}. Waiting {wait_s:.0f}s before trying again...")

    async def get(self, url, **params):
        s = await self._s()
        for attempt in range(5):
            await self._wait_turn(url)
            try:
                async with s.get(url, params=params or None, timeout=aiohttp.ClientTimeout(total=8)) as r:
                    if r.status == 429:
                        self._cooldown(r, attempt, url)
                        continue
                    if r.status != 200:
                        return None
                    return await r.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(0.5 * (attempt + 1))
        return None

    async def post(self, url, json=None, **params):
        s = await self._s()
        for attempt in range(4):
            await self._wait_turn(url)
            try:
                async with s.post(url, json=json, params=params or None, timeout=aiohttp.ClientTimeout(total=8)) as r:
                    if r.status == 429:
                        self._cooldown(r, attempt, url)
                        continue
                    if r.status != 200:
                        return None
                    return await r.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                await asyncio.sleep(0.5 * (attempt + 1))
        return None

    async def close(self):
        if self.session:
            await self.session.close()

    # ---------- resolving ----------
    @staticmethod
    def _find_uid_by_place_in_db(place_id: int) -> int | None:
        import db
        for uid, g in db.get_all_games_meta().items():
            if g.get("rootPlaceId") == place_id:
                return int(uid)
        try:
            row = db.DB.execute("SELECT universe_id FROM watchlist WHERE place_id=?", (place_id,)).fetchone()
            if row and row[0]:
                return int(row[0])
        except Exception:
            pass
        return None

    @staticmethod
    def _find_uid_by_name_in_db(name: str) -> int | None:
        import db
        q = name.strip().lower()
        if not q:
            return None
        row = db.DB.execute("SELECT universe_id FROM leads WHERE LOWER(name)=? LIMIT 1", (q,)).fetchone()
        if row and row[0]:
            return int(row[0])
        for uid, g in db.get_all_games_meta().items():
            if (g.get("name") or "").strip().lower() == q:
                return int(uid)
        try:
            w = db.DB.execute("SELECT universe_id FROM watchlist WHERE LOWER(name)=? LIMIT 1", (q,)).fetchone()
            if w and w[0]:
                return int(w[0])
        except Exception:
            pass
        return None

    async def universe_from_input(self, text: str) -> int | None:
        """Accepts a game URL, place id, bare universe id, 'u:<universeId>', or known game name."""
        import db
        text = (text or "").strip()
        if not text:
            return None
        if text.lower().startswith("u:"):
            try:
                return int(text[2:].strip())
            except ValueError:
                return None

        url_m = re.search(r"games/(\d+)", text)
        if url_m:
            place_id = int(url_m.group(1))
            d = await self.get(f"https://apis.roblox.com/universes/v1/places/{place_id}/universe")
            if d and d.get("universeId"):
                return int(d["universeId"])
            return self._find_uid_by_place_in_db(place_id)

        num_m = re.search(r"(\d{5,})", text)
        if not num_m:
            return self._find_uid_by_name_in_db(text)
        num = int(num_m.group(1))

        # Fast path: bare number already known as a universe_id locally
        if db.is_known_universe(num):
            return num
        # Check if bare number is a known rootPlaceId locally
        by_place = self._find_uid_by_place_in_db(num)
        if by_place:
            return by_place

        d = await self.get(f"https://apis.roblox.com/universes/v1/places/{num}/universe")
        resolved_uid = int(d["universeId"]) if d and d.get("universeId") else None
        if resolved_uid:
            g_list = await self.games([resolved_uid])
            if g_list and g_list[0].get("name") and g_list[0].get("name") not in ("[TITLE UNAVAILABLE]", ""):
                return resolved_uid

        # If place lookup failed or hit a deleted/unavailable title, test whether `num` itself is a Universe ID
        as_uni = await self.games([num])
        if as_uni and (not resolved_uid or (as_uni[0].get("name") and as_uni[0].get("name") not in ("[TITLE UNAVAILABLE]", ""))):
            return num
        return resolved_uid

    # ---------- data ----------
    async def games(self, universe_ids: list[int], live_only: bool = False, cap: int = 300) -> list[dict]:
        if not universe_ids:
            return []
        # Roblox games endpoint limits universeIds to 50 max per request
        ids_to_fetch = list(dict.fromkeys(int(u) for u in universe_ids if u))[:cap]
        chunks = [ids_to_fetch[i:i + 50] for i in range(0, len(ids_to_fetch), 50)]
        out = []
        found_ids = set()

        for idx, c_ids in enumerate(chunks):
            chunk_str = ",".join(map(str, c_ids))
            d = await self.get("https://games.roblox.com/v1/games", universeIds=chunk_str)
            if d and "data" in d:
                for g in d["data"]:
                    out.append(g)
                    found_ids.add(g.get("id"))
            if idx < len(chunks) - 1:
                # Big scan batches go slower: 40 quick requests in a row trip Roblox's 429 limit
                await asyncio.sleep(0.12 if len(chunks) <= 6 else 0.4)

        # Live refreshes use this to decide whether a game is actually dead or over
        # the visit cap. Never substitute stale cache data for a failed Roblox call:
        # that can make a healthy game look dead and permanently evict it.
        if live_only:
            return out

        # Fast batch fallback to local games_cache / games_meta for missing IDs on ordinary lookups.
        missing = [uid for uid in ids_to_fetch if uid not in found_ids]
        if missing:
            import db
            cached_batch = db.get_games_cache_batch(missing)
            for cg in cached_batch:
                if cg.get("id") and cg["id"] not in found_ids:
                    out.append(cg)
                    found_ids.add(cg["id"])
            still = [uid for uid in missing if uid not in found_ids]
            for uid in still:
                mg = db.get_game_meta(uid)
                if mg:
                    out.append(mg)
                    found_ids.add(uid)
        return out

    async def votes(self, universe_ids: list[int]) -> dict[int, dict]:
        if not universe_ids:
            return {}
        chunks = [universe_ids[i:i + 50] for i in range(0, len(universe_ids), 50)]
        sem = asyncio.Semaphore(5)

        async def fetch_chunk(c_ids):
            async with sem:
                chunk_str = ",".join(map(str, c_ids))
                d = await self.get("https://games.roblox.com/v1/games/votes", universeIds=chunk_str)
                return (d or {}).get("data", [])

        results = await asyncio.gather(*[fetch_chunk(c) for c in chunks], return_exceptions=True)
        out = {}
        for r in results:
            if isinstance(r, list):
                for v in r:
                    out[v["id"]] = v
        return out

    async def gamepasses(self, universe_id: int) -> list[dict]:
        d = await self.get(f"https://apis.roblox.com/game-passes/v1/universes/{universe_id}/game-passes",
                           passView="Full", pageSize=100)
        if d and "gamePasses" in d:
            return d["gamePasses"]
        d = await self.get(f"https://games.roblox.com/v1/games/{universe_id}/game-passes", limit=100, sortOrder="Asc")
        return (d or {}).get("data", [])

    async def _probe_social_endpoint(self, url: str) -> list[dict]:
        """Query Roblox social-links endpoints once; back off cleanly for 30m if anonymous 401."""
        global _social_links_401_until
        now = time.time()
        if now < _social_links_401_until:
            return []
        s = await self._s()
        try:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=6)) as r:
                if r.status in (401, 403):
                    _social_links_401_until = time.time() + 1800
                    return []
                if r.status == 200:
                    d = await r.json(content_type=None)
                    return (d or {}).get("data", [])
        except (aiohttp.ClientError, asyncio.TimeoutError):
            pass
        return []

    async def game_social_links(self, universe_id: int) -> list[dict]:
        return await self._probe_social_endpoint(f"https://games.roblox.com/v1/games/{universe_id}/social-links/list")

    async def group(self, group_id: int) -> dict | None:
        return await self.get(f"https://groups.roblox.com/v1/groups/{group_id}")

    async def group_social_links(self, group_id: int) -> list[dict]:
        return await self._probe_social_endpoint(f"https://groups.roblox.com/v1/groups/{group_id}/social-links")

    async def friends_contacts(self, user_id: int, limit: int = 12) -> list[dict]:
        """Scan the owner's public friends / co-dev circle for bios containing Discord/socials, capped to avoid 429s."""
        d = await self.get(f"https://friends.roblox.com/v1/users/{user_id}/friends")
        friends = [f for f in (d or {}).get("data", []) if f.get("id")][:limit]
        if not friends:
            gr = await self.get(f"https://groups.roblox.com/v2/users/{user_id}/groups/roles")
            seen = {user_id}
            # Prioritize groups where the owner holds a studio/owner rank first
            grp_rows = sorted(
                ((g.get("group") or {}).get("id"), (g.get("role") or {}).get("rank") or 0)
                for g in ((gr or {}).get("data") or [])
                if (g.get("group") or {}).get("id")
            )
            grp_rows.sort(key=lambda x: -x[1])
            for gid, _ in grp_rows[:2]:
                roles = await self.group_roles(gid)
                dev_first = sorted(
                    roles,
                    key=lambda r: (
                        any(kw in (r.get("name") or "").lower() for kw in DEV_ROLE_KEYWORDS),
                        r.get("rank") or 0,
                    ),
                    reverse=True,
                )
                for role in dev_first[:2]:
                    if (role.get("rank") or 0) <= 1:
                        continue
                    for m in await self.group_role_users(gid, role["id"], limit=6):
                        mid = m.get("userId") or m.get("id")
                        if mid and mid not in seen:
                            seen.add(mid)
                            friends.append({"id": mid, "name": m.get("username") or m.get("name")})
                            if len(friends) >= limit:
                                break
                    if len(friends) >= limit:
                        break
                if len(friends) >= limit:
                    break
            friends = friends[:limit]
        sem = asyncio.Semaphore(2)

        async def check(f):
            async with sem:
                u = await self.user(f["id"])
            if not u:
                return None
            c = extract_contacts_from_text(u.get("description") or "")
            if not (c["discord_links"] or c["discord_tags"] or c["socials"]):
                return None
            return {"id": f["id"], "username": u.get("name") or f.get("name"),
                    "profile": f"https://www.roblox.com/users/{f['id']}/profile",
                    "discord": c["discord_links"] + c["discord_tags"], "socials": c["socials"][:3]}

        out = await asyncio.gather(*[check(f) for f in friends], return_exceptions=True)
        hits = [o for o in out if isinstance(o, dict)]
        hits.sort(key=lambda h: -len(h["discord"]))
        return hits[:8]

    async def user(self, user_id: int) -> dict | None:
        return await self.get(f"https://users.roblox.com/v1/users/{user_id}")

    async def user_games(self, user_id: int) -> list[dict]:
        d = await self.get(f"https://games.roblox.com/v2/users/{user_id}/games", limit=50, sortOrder="Desc")
        return (d or {}).get("data", [])

    async def group_games(self, group_id: int) -> list[dict]:
        d = await self.get(f"https://games.roblox.com/v2/groups/{group_id}/gamesV2", limit=50, sortOrder="Desc")
        if d and "data" in d and d["data"]:
            return d["data"]
        d2 = await self.get(f"https://games.roblox.com/v2/groups/{group_id}/games", accessFilter=2, limit=50, sortOrder="Desc")
        return (d2 or {}).get("data", [])

    async def creator_other_games(
        self,
        target_universe_id: int | None = None,
        user_id: int | None = None,
        group_id: int | None = None,
        owner_name: str = ""
    ) -> list[dict]:
        """
        Discovers all other games owned by the creator/player:
        - Scans games created by the current group
        - Scans personal user games
        - Scans games created by other studio groups owned by the same user
        - Parallel batch enrichment for live CCU, visits, thumbnails, and direct Roblox links
        - Scans descriptions for any Discord invites/tags
        - Sorts by CCU descending, then visits
        """
        disc_tasks = []
        if group_id:
            disc_tasks.append(self.group_games(group_id))
        else:
            disc_tasks.append(asyncio.sleep(0, result=[]))

        if user_id:
            disc_tasks.append(self.user_games(user_id))
            disc_tasks.append(self.get(f"https://groups.roblox.com/v1/users/{user_id}/groups/roles"))
        else:
            disc_tasks.append(asyncio.sleep(0, result=[]))
            disc_tasks.append(asyncio.sleep(0, result={}))

        results = await asyncio.gather(*disc_tasks, return_exceptions=True)
        grp_games = results[0] if isinstance(results[0], list) else []
        usr_games = results[1] if isinstance(results[1], list) else []
        roles_data = results[2] if isinstance(results[2], dict) else {}

        # Check top other studio groups owned by the same user
        other_grp_games = []
        roles_list = roles_data.get("data", []) if isinstance(roles_data, dict) else []
        owned_groups = [
            (g.get("group", {}).get("id"), g.get("group", {}).get("name", "Studio"))
            for g in roles_list
            if g.get("role", {}).get("rank", 0) >= 250 and g.get("group", {}).get("id") != group_id
        ][:3]

        if owned_groups:
            og_res = await asyncio.gather(*[self.group_games(og_id) for og_id, _ in owned_groups], return_exceptions=True)
            for (og_id, og_name), g_list in zip(owned_groups, og_res):
                if isinstance(g_list, list):
                    for g in g_list:
                        other_grp_games.append((g, f"Studio: {og_name}"))

        seen_ids = set()
        if target_universe_id:
            seen_ids.add(target_universe_id)

        candidates = []
        for g in grp_games:
            uid = g.get("id")
            if uid and uid not in seen_ids:
                seen_ids.add(uid)
                candidates.append((uid, g.get("name"), (g.get("rootPlace") or {}).get("id"), "Group Game", g.get("description") or ""))

        for g in usr_games:
            uid = g.get("id")
            if uid and uid not in seen_ids:
                seen_ids.add(uid)
                src = f"Personal ({owner_name})" if owner_name else "Personal Game"
                candidates.append((uid, g.get("name"), (g.get("rootPlace") or {}).get("id"), src, g.get("description") or ""))

        for g, src in other_grp_games:
            uid = g.get("id")
            if uid and uid not in seen_ids:
                seen_ids.add(uid)
                candidates.append((uid, g.get("name"), (g.get("rootPlace") or {}).get("id"), src, g.get("description") or ""))

        if not candidates:
            return []

        top_slice = candidates[:25]
        uids_list = [c[0] for c in top_slice]
        uids_str = ",".join(str(i) for i in uids_list)

        batch_tasks = [
            self.games(uids_list),
            self.get("https://thumbnails.roblox.com/v1/games/icons", universeIds=uids_str, size="150x150", format="Png")
        ]
        batch_res = await asyncio.gather(*batch_tasks, return_exceptions=True)
        g_dets = {g["id"]: g for g in batch_res[0]} if isinstance(batch_res[0], list) else {}
        icons = {i["targetId"]: i.get("imageUrl") for i in (batch_res[1].get("data", []) if isinstance(batch_res[1], dict) else [])}

        enriched = []
        for u_id, name, root_p, src, desc in top_slice:
            det = g_dets.get(u_id, {})
            p_id = root_p or det.get("rootPlaceId")
            c_desc = extract_contacts_from_text(desc)
            enriched.append({
                "id": u_id,
                "name": name or det.get("name", "Unknown Game"),
                "place_id": p_id,
                "url": f"https://www.roblox.com/games/{p_id}" if p_id else f"https://www.roblox.com/games?universeId={u_id}",
                "ccu": det.get("playing", 0),
                "visits": det.get("visits", 0),
                "thumbnail": icons.get(u_id),
                "source": src,
                "discord": c_desc["discord_links"] + c_desc["discord_tags"]
            })

        enriched.sort(key=lambda x: (x["ccu"], x["visits"]), reverse=True)
        return enriched

    async def icon(self, universe_id: int) -> str | None:
        d = await self.get("https://thumbnails.roblox.com/v1/games/icons", universeIds=universe_id,
                           size="256x256", format="Png")
        try:
            return d["data"][0]["imageUrl"]
        except (TypeError, KeyError, IndexError):
            return None

    async def group_icon(self, group_id: int) -> str | None:
        d = await self.get("https://thumbnails.roblox.com/v1/groups/icons", groupIds=group_id,
                           size="150x150", format="Png")
        try:
            return d["data"][0]["imageUrl"]
        except (TypeError, KeyError, IndexError):
            return None

    async def group_roles(self, group_id: int) -> list[dict]:
        d = await self.get(f"https://groups.roblox.com/v1/groups/{group_id}/roles")
        return (d or {}).get("roles", [])

    async def group_role_users(self, group_id: int, role_id: int, limit: int = 15) -> list[dict]:
        d = await self.get(f"https://groups.roblox.com/v1/groups/{group_id}/roles/{role_id}/users", limit=limit)
        return (d or {}).get("data", [])

    async def user_avatar(self, user_id: int) -> str | None:
        d = await self.get("https://thumbnails.roblox.com/v1/users/avatar-headshot",
                           userIds=user_id, size="150x150", format="Png")
        try:
            return d["data"][0]["imageUrl"]
        except (TypeError, KeyError, IndexError):
            return None

    async def users_by_usernames(self, usernames: list[str]) -> list[dict]:
        if not usernames:
            return []
        d = await self.post("https://users.roblox.com/v1/usernames/users",
                            json={"usernames": usernames[:20], "excludeBannedUsers": True})
        return (d or {}).get("data", [])

    # ---------- discovery (Roblox Charts / Home sorts) ----------
    # Live player counts that search / explore results already carry, so the scan can skip dead games and
    # check the right-sized ones first without spending a games-endpoint lookup (Roblox allows ~500/min)
    search_ccu: dict[int, int] = {}

    @staticmethod
    def _note_ccu(uid, pc) -> None:
        try:
            if pc is not None:
                Roblox.search_ccu[int(uid)] = int(pc)
        except (TypeError, ValueError):
            pass

    _discover_cache: tuple[float, list[int]] | None = None
    _discover_cursor: int = 0

    async def discover(self, force: bool = False) -> list[int]:
        now = time.time()
        if not force and Roblox._discover_cache:
            c_ts, c_ids = Roblox._discover_cache
            if now - c_ts < 180:
                return list(c_ids)

        sid = str(uuid.uuid4())
        ids: set[int] = set()
        token = ""
        # 1. Paging get-sorts: pulls broad explore sorts quickly with minimal rate limits
        for _ in range(8):
            d = await self.get("https://apis.roblox.com/explore-api/v1/get-sorts",
                               sessionId=sid, device="computer", country="all", sortsPageToken=token)
            if not d:
                break
            for sort in d.get("sorts", []):
                for g in sort.get("games", []) or []:
                    if g.get("universeId"):
                        ids.add(int(g["universeId"]))
                        Roblox._note_ccu(g["universeId"], g.get("playerCount"))
            token = d.get("nextSortsPageToken") or ""
            if not token:
                break
            await asyncio.sleep(0.08)

        # 2. Targeted sorts with gentle throttle
        sort_ids = (
            "up-and-coming", "top-trending", "trending-in-rpg", "trending-in-simulation",
            "trending-in-action", "trending-in-strategy", "trending-in-tycoon",
            "trending-in-horror", "trending-in-adventure", "trending-in-sports",
        )
        sort_sem = asyncio.Semaphore(2)

        async def fetch_sort(s_id):
            async with sort_sem:
                await asyncio.sleep(0.1)
                return await self.get("https://apis.roblox.com/explore-api/v1/get-sort-content",
                                      sessionId=sid, sortId=s_id, device="computer", country="all")

        sort_results = await asyncio.gather(*[fetch_sort(s) for s in sort_ids], return_exceptions=True)
        if isinstance(sort_results, list):
            for d in sort_results:
                if isinstance(d, dict):
                    for g in (d.get("games") or []):
                        if g.get("universeId"):
                            ids.add(int(g["universeId"]))
                            Roblox._note_ccu(g["universeId"], g.get("playerCount"))

        # 3. Deterministic rotating search sweep across niche indie genres + pagination
        emerging_terms = [
            "early access", "release", "beta", "alpha", "testing", "demo", "remake",
            "reborn", "revamp", "v1", "indie", "sandbox", "prototype", "experimental",
            "season 1", "chapter 1", "prologue", "rework", "edition", "simulator",
            "tycoon", "defense", "tower defense", "dungeon", "rpg", "mmo", "pvp",
            "battleground", "arena", "boxing", "racing", "obby", "survival", "horror",
            "shooter", "tactical", "roguelike", "deck", "crafting", "builder", "mining",
            "evolution", "raising", "cleaning", "heist", "stealth", "puzzle", "strategy",
            "open world", "driving", "frontier", "odyssey", "quest", "chronicles",
            "factory", "automation", "farming", "fishing", "cooking", "restaurant",
            "bakery", "shop", "delivery", "truck", "train", "aviation", "flight",
            "naval", "pirate", "medieval", "knight", "wizard", "magic", "alchemy",
            "mech", "sci-fi", "space", "colony", "kingdom", "empire", "management",
            "physics", "destruction", "ragdoll", "drift", "rally", "arcade", "rhythm",
            "coop", "extraction", "survivors", "deckbuilder", "mechanics",
        ]
        n_terms = len(emerging_terms)
        batch_size = 12
        start = (int(time.time() // 240) * batch_size + Roblox._discover_cursor) % n_terms   # clock-based, see discover_small
        sample_terms = [emerging_terms[(start + i) % n_terms] for i in range(batch_size)]
        Roblox._discover_cursor = (Roblox._discover_cursor + batch_size) % n_terms

        emerging_ids: list[int] = []
        for idx_t, term in enumerate(sample_terms):
            page_token = ""
            max_pages = 2 if idx_t < 4 else 1
            for _ in range(max_pages):
                params = {
                    "SearchQuery": term,
                    "SessionId": sid,
                    "PageType": "Game",
                    "PageSize": 40,
                }
                if page_token:
                    params["PageToken"] = page_token
                d = await self.get("https://apis.roblox.com/search-api/omni-search", **params)
                if not d:
                    break
                for sr in d.get("searchResults", []):
                    for content in sr.get("contents", []):
                        uid = content.get("universeId")
                        if uid:
                            emerging_ids.append(int(uid))
                            Roblox._note_ccu(uid, content.get("playerCount"))
                page_token = d.get("nextPageToken") or ""
                if not page_token:
                    break
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.1)

        # Prioritize fresh rotating emerging game IDs ahead of explore sorts
        res_ids = list(dict.fromkeys(emerging_ids + list(ids)))
        Roblox._discover_cache = (time.time(), res_ids)
        return res_ids

    _small_cursor = 0
    _small_cache: tuple[float, list[int]] | None = None

    async def discover_small(self, force: bool = False) -> list[int]:
        """Hunt for small new games (think 80 CCU on 20K visits) with rotating long-tail searches."""
        now = time.time()
        if not force and Roblox._small_cache and now - Roblox._small_cache[0] < 600:
            return list(Roblox._small_cache[1])
        # Long-tail words. Generic ones ("tycoon", "obby") and the explore sorts only return big games;
        # these were measured to surface 40+ CCU games under 100K visits.
        terms = [
            "release", "incremental", "upgrade everything", "throw", "raise a", "magic shop", "demo",
            "early access", "rng", "build a bot", "solo dev", "playtest", "card collection", "pet restaurant",
            "clean the", "indie", "idle", "merge a", "hatch", "new release", "upd 1", "alpha test",
            "first update", "mining incremental", "clicker incremental", "upgrade tree", "prestige",
            "shop tycoon", "restaurant tycoon", "cozy", "sandbox physics", "co-op", "2 player",
            "roguelike", "deckbuilder", "auto battler", "tower defense new", "farm a", "grow a",
            "feed a", "train your", "launch a", "roll for", "dig to", "wash", "fix", "repair",
            "delivery", "lemonade", "bakery", "noodle", "museum", "aquarium", "zoo", "school tycoon",
        ] + _MORE_TERMS
        n = len(terms)
        # Rotate with the clock, not a per-process counter: Vercel starts fresh copies all the time, and a
        # counter that restarts at 0 made every copy search the same first 10 words over and over
        slot = int(time.time() // 240)
        start = (slot * 10 + Roblox._small_cursor) % n
        batch = [terms[(start + i) % n] for i in range(10)]
        Roblox._small_cursor = (Roblox._small_cursor + 10) % n
        sid = str(uuid.uuid4())
        ids: list[int] = []
        for term in batch:
            token, page = "", 0
            while page < 3:
                params = {"SearchQuery": term, "SessionId": sid, "PageType": "Game", "PageSize": 40}
                if token:
                    params["PageToken"] = token
                d = await self.get("https://apis.roblox.com/search-api/omni-search", **params)
                if not d:
                    break
                for sr in d.get("searchResults", []):
                    for c in sr.get("contents", []):
                        if c.get("universeId"):
                            ids.append(int(c["universeId"]))
                            Roblox._note_ccu(c["universeId"], c.get("playerCount"))
                token = d.get("nextPageToken") or ""
                page += 1
                if not token:
                    break
                await asyncio.sleep(0.3)   # spaced out: omni-search 429s when hit back to back
            await asyncio.sleep(0.3)   # spaced out: omni-search 429s when hit back to back
        ids = list(dict.fromkeys(ids))
        Roblox._small_cache = (now, ids)
        return ids

    # ---------- multi-tier contact finder (100% compliant with Roblox TOS) ----------
    async def find_contacts(self, game: dict) -> dict:
        """
        Hierarchical contact discovery via public, official Roblox APIs only:
        1. Target game's social links & description (links, shorthand, tags)
        2. If creator is Group: Group's social links, description, shout, developer staff roles, and other games
        3. If still not found: Game owner/creator profile, description, and other games created
        4. Generates 1-click legal web search locators (Disboard, Google site:discord.gg, DevForum)
        """
        creator = game.get("creator") or {}
        creator_type = creator.get("type", "User")
        creator_id = creator.get("id")

        res = {
            "discord": [],
            "discord_source": None,
            "discord_tags": [],
            "socials": [],
            "owner_name": creator.get("name"),
            "owner_id": None,
            "owner_profile": None,
            "group_url": None,
            "group_id": None,
            "other_group_games_checked": 0,
            "other_user_games_checked": 0,
            "search_hints": [],
            "locators": {},
            "key_devs": [],
        }

        # ----------------------------------------------------
        # Step 1: Check the TARGET GAME itself
        # ----------------------------------------------------
        game_desc = game.get("description") or ""
        game_socials = await self.game_social_links(game["id"])
        for l in game_socials:
            url = l.get("url")
            if not url:
                continue
            if l.get("type") == "Discord":
                res["discord"].append(url)
                if not res["discord_source"]:
                    res["discord_source"] = "Target Game Social Link"
            else:
                res["socials"].append(url)

        # Deep text extraction on game description
        c_game = extract_contacts_from_text(game_desc)
        for d in c_game["discord_links"]:
            res["discord"].append(d)
            if not res["discord_source"]:
                res["discord_source"] = "Target Game Description"
        res["discord_tags"].extend(c_game["discord_tags"])
        res["socials"].extend(c_game["socials"])

        # ----------------------------------------------------
        # Step 2: If created by a GROUP -> check group & other group games
        # ----------------------------------------------------
        if creator_type == "Group" and creator_id:
            res["group_id"] = creator_id
            res["group_url"] = f"https://www.roblox.com/communities/{creator_id}"
            grp = await self.group(creator_id)
            if grp:
                grp_desc = grp.get("description") or ""
                owner = grp.get("owner") or {}
                if owner.get("userId"):
                    res["owner_id"] = owner["userId"]
                    res["owner_name"] = owner.get("username") or res["owner_name"]

                # Group social links
                grp_socials = await self.group_social_links(creator_id)
                for l in grp_socials:
                    url = l.get("url")
                    if not url:
                        continue
                    if l.get("type") == "Discord":
                        res["discord"].append(url)
                        if not res["discord_source"]:
                            res["discord_source"] = "Group Social Link"
                    else:
                        res["socials"].append(url)

                # Group description contacts
                c_grp = extract_contacts_from_text(grp_desc)
                for d in c_grp["discord_links"]:
                    res["discord"].append(d)
                    if not res["discord_source"]:
                        res["discord_source"] = "Group Description"
                res["discord_tags"].extend(c_grp["discord_tags"])
                res["socials"].extend(c_grp["socials"])

                # Group shout contacts
                shout = grp.get("shout") or {}
                shout_body = shout.get("body") or ""
                if shout_body:
                    c_shout = extract_contacts_from_text(shout_body)
                    for d in c_shout["discord_links"]:
                        res["discord"].append(d)
                        if not res["discord_source"]:
                            res["discord_source"] = "Group Shout"
                    res["discord_tags"].extend(c_shout["discord_tags"])
                    res["socials"].extend(c_shout["socials"])

                # Group roles & developer staff check
                roles = await self.group_roles(creator_id)
                dev_roles = [
                    r for r in roles
                    if r.get("memberCount", 0) > 0 and r.get("rank", 0) > 0
                    and any(kw in r.get("name", "").lower() for kw in DEV_ROLE_KEYWORDS)
                ]
                dev_roles.sort(key=lambda r: r.get("rank", 0), reverse=True)
                staff_candidates = []
                for role in dev_roles[:2]:
                    role_members = await self.group_role_users(creator_id, role["id"], limit=5)
                    for m in role_members:
                        staff_candidates.append((m, role.get("name")))
                        if len(staff_candidates) >= 6:
                            break
                    if len(staff_candidates) >= 6:
                        break

                async def fetch_candidate(cand):
                    m, r_name = cand
                    m_id = m.get("userId")
                    m_user = m.get("username")
                    if not m_id:
                        return None
                    m_data = await self.user(m_id)
                    m_bio = (m_data.get("description") if m_data else "") or ""
                    c_mbio = extract_contacts_from_text(m_bio)
                    return {
                        "userId": m_id,
                        "username": m_user,
                        "displayName": m.get("displayName"),
                        "role": r_name,
                        "profile": f"https://www.roblox.com/users/{m_id}/profile",
                        "bio": m_bio[:120] + ("..." if len(m_bio) > 120 else ""),
                        "discord_links": c_mbio["discord_links"],
                        "discord_tags": c_mbio["discord_tags"],
                    }

                if staff_candidates:
                    staff_results = await asyncio.gather(*[fetch_candidate(sc) for sc in staff_candidates], return_exceptions=True)
                    for item in staff_results:
                        if isinstance(item, dict) and item:
                            for d in item["discord_links"]:
                                res["discord"].append(d)
                                if not res["discord_source"]:
                                    res["discord_source"] = f"{item['role']} Bio ({item['username']})"
                            res["discord_tags"].extend(item["discord_tags"])
                            res["key_devs"].append({
                                "userId": item["userId"],
                                "username": item["username"],
                                "displayName": item["displayName"],
                                "role": item["role"],
                                "profile": item["profile"],
                                "bio": item["bio"],
                            })

            # If no Discord found yet -> check other games the GROUP created
            if not res["discord"]:
                grp_games = await self.group_games(creator_id)
                other_candidates = []
                for og in grp_games:
                    og_uid = og.get("id")
                    if not og_uid or og_uid == game["id"]:
                        continue
                    res["other_group_games_checked"] += 1
                    og_name = og.get("name", "Other Group Game")
                    og_desc = og.get("description") or ""
                    c_og = extract_contacts_from_text(og_desc)
                    for d in c_og["discord_links"]:
                        res["discord"].append(d)
                        if not res["discord_source"]:
                            res["discord_source"] = f"Group Game Description '{og_name[:25]}'"
                    res["discord_tags"].extend(c_og["discord_tags"])
                    if res["discord"]:
                        break
                    other_candidates.append((og_uid, og_name))

                if not res["discord"] and other_candidates:
                    top_candidates = other_candidates[:4]
                    async def check_og_socials(og_uid, og_name):
                        links = await self.game_social_links(og_uid)
                        for l in links:
                            if l.get("type") == "Discord" and l.get("url"):
                                return (l["url"], f"Group Game '{og_name[:25]}'")
                        return None
                    og_results = await asyncio.gather(*[check_og_socials(uid, name) for uid, name in top_candidates], return_exceptions=True)
                    for r_item in og_results:
                        if isinstance(r_item, tuple) and r_item:
                            res["discord"].append(r_item[0])
                            if not res["discord_source"]:
                                res["discord_source"] = r_item[1]
                            break
        else:
            res["owner_id"] = creator_id

        # ----------------------------------------------------
        # Step 3: Check the PERSON ITSELF (Owner / Individual Developer)
        # ----------------------------------------------------
        if res["owner_id"]:
            res["owner_profile"] = f"https://www.roblox.com/users/{res['owner_id']}/profile"
            u = await self.user(res["owner_id"])
            if u:
                u_desc = u.get("description") or ""
                c_u = extract_contacts_from_text(u_desc)
                for d in c_u["discord_links"]:
                    res["discord"].append(d)
                    if not res["discord_source"]:
                        res["discord_source"] = "Owner Profile Bio"
                res["discord_tags"].extend(c_u["discord_tags"])
                res["socials"].extend(c_u["socials"])

            if not res["discord"]:
                user_games_list = await self.user_games(res["owner_id"])
                other_user_candidates = []
                for ug in user_games_list:
                    ug_uid = ug.get("id")
                    if not ug_uid or ug_uid == game["id"]:
                        continue
                    res["other_user_games_checked"] += 1
                    ug_name = ug.get("name", "Personal Game")
                    ug_desc = ug.get("description") or ""
                    c_ug = extract_contacts_from_text(ug_desc)
                    for d in c_ug["discord_links"]:
                        res["discord"].append(d)
                        if not res["discord_source"]:
                            res["discord_source"] = f"Owner's Other Game Description '{ug_name[:25]}'"
                    res["discord_tags"].extend(c_ug["discord_tags"])
                    if res["discord"]:
                        break
                    other_user_candidates.append((ug_uid, ug_name))

                if not res["discord"] and other_user_candidates:
                    top_u_candidates = other_user_candidates[:4]
                    async def check_ug_socials(ug_uid, ug_name):
                        links = await self.game_social_links(ug_uid)
                        for l in links:
                            if l.get("type") == "Discord" and l.get("url"):
                                return (l["url"], f"Owner's Other Game '{ug_name[:25]}'")
                        return None
                    ug_results = await asyncio.gather(*[check_ug_socials(uid, name) for uid, name in top_u_candidates], return_exceptions=True)
                    for r_item in ug_results:
                        if isinstance(r_item, tuple) and r_item:
                            res["discord"].append(r_item[0])
                            if not res["discord_source"]:
                                res["discord_source"] = r_item[1]
                            break

        # Step 4: owner's co-devs/friends ONLY if no direct Discord invite or tag was found
        res["friend_contacts"] = []
        if res["owner_id"] and not res["discord"] and not res["discord_tags"]:
            try:
                res["friend_contacts"] = await self.friends_contacts(res["owner_id"], limit=10)
            except Exception as e:
                print("friends lookup:", e)
            for fc in res["friend_contacts"]:
                if fc["discord"]:
                    res["discord_source"] = res["discord_source"] or f"Friend {fc['username']}'s bio (ask them for an intro)"
                    break

        # Deduplicate results
        res["discord"] = list(dict.fromkeys(filter(None, res["discord"])))
        res["discord_tags"] = list(dict.fromkeys(filter(None, res["discord_tags"])))
        res["socials"] = list(dict.fromkeys(filter(None, res["socials"])))

        # Helpful search handles for manual reachout
        n = res["owner_name"] or ""
        if n:
            res["search_hints"] = [n, f"{n}Dev", f"Dev{n}", f"{n}_dev", f"{n}RBLX", f"{n}_rbx", n.lower()]

        # Generate 1-click legal web search locators
        res["locators"] = make_locators(
            game_name=game.get("name", ""),
            owner_name=res["owner_name"] or "",
            group_id=res["group_id"],
            owner_id=res["owner_id"]
        )

        return res

    # ---------- dedicated universal discord finder ----------
    async def find_discord_contacts(self, query: str) -> dict:
        """
        Universal 100% legal, TOS-compliant contact finder:
        Accepts any Roblox input: Game URL, Place ID, Universe ID, Group URL, Group ID, User Profile URL, User ID, or Username.
        Returns extracted direct links, tags, key staff from group roles, 1-click locators, and pitch scripts.
        """
        q = str(query or "").strip()
        audit_trail = []
        res = {
            "query": q,
            "target_type": "unknown",
            "name": "Unknown",
            "thumbnail": None,
            "url": None,
            "game": None,
            "group": None,
            "owner": None,
            "discord_links": [],
            "discord_tags": [],
            "socials": [],
            "key_devs": [],
            "other_games": [],
            "past_aliases": [],
            "locators": {},
            "search_hints": [],
            "scripts": [],
            "audit_trail": audit_trail,
        }
        if not q:
            return res

        import scripts

        target_uid = None
        target_group_id = None
        target_user_id = None
        owner_name = ""
        owner_id = None

        # 1. Resolve Query Type
        m_group = re.search(r"(?:communities|groups)/(\d+)", q)
        m_user = re.search(r"users/(\d+)", q)
        m_game = re.search(r"games/(\d+)", q)

        if m_group:
            target_group_id = int(m_group.group(1))
            res["target_type"] = "group"
            audit_trail.append(f"Target identified as Roblox Group ID: {target_group_id}")
        elif m_user:
            target_user_id = int(m_user.group(1))
            res["target_type"] = "user"
            audit_trail.append(f"Target identified as Roblox User ID: {target_user_id}")
        elif m_game:
            place_id = int(m_game.group(1))
            d = await self.get(f"https://apis.roblox.com/universes/v1/places/{place_id}/universe")
            if d and d.get("universeId"):
                target_uid = int(d["universeId"])
                res["target_type"] = "game"
                audit_trail.append(f"Target identified as Game (Place {place_id} -> Universe {target_uid})")
        elif q.lower().startswith("u:") and q[2:].isdigit():
            target_uid = int(q[2:])
            res["target_type"] = "game"
            audit_trail.append(f"Target identified as Universe ID: {target_uid}")
        elif q.lower().startswith("g:") and q[2:].isdigit():
            target_group_id = int(q[2:])
            res["target_type"] = "group"
            audit_trail.append(f"Target identified as Group ID: {target_group_id}")
        elif q.isdigit():
            num_id = int(q)
            valid_game = False
            d = await self.get(f"https://apis.roblox.com/universes/v1/places/{num_id}/universe")
            if d and d.get("universeId"):
                check_uid = int(d["universeId"])
                g_test = await self.games([check_uid])
                if g_test and g_test[0].get("name") and g_test[0]["name"] not in ("[TITLE UNAVAILABLE]", ""):
                    target_uid = check_uid
                    valid_game = True
                    res["target_type"] = "game"
                    audit_trail.append(f"Resolved Place ID {num_id} to Universe ID: {target_uid}")

            if not valid_game:
                grp_test = await self.group(num_id)
                if grp_test and grp_test.get("name"):
                    target_group_id = num_id
                    res["target_type"] = "group"
                    audit_trail.append(f"Resolved numeric ID as Roblox Group ID: {target_group_id}")
                else:
                    target_user_id = num_id
                    res["target_type"] = "user"
                    audit_trail.append(f"Resolved numeric ID as Roblox User ID: {target_user_id}")
        else:
            # Text query: check username lookup
            u_lookup = await self.users_by_usernames([q])
            if u_lookup and u_lookup[0].get("id"):
                target_user_id = u_lookup[0]["id"]
                res["target_type"] = "user"
                audit_trail.append(f"Resolved username '{q}' to User ID: {target_user_id}")
            else:
                target_uid = await self.universe_from_input(q)
                if target_uid:
                    res["target_type"] = "game"
                    audit_trail.append(f"Resolved game title/link to Universe ID: {target_uid}")
                else:
                    audit_trail.append(f"Could not resolve '{q}' to a valid Roblox game, group, or user.")
                    return res

        # ----------------------------------------------------
        # Branch A: Target is a GAME
        # ----------------------------------------------------
        if target_uid:
            games_data = await self.games([target_uid])
            if not games_data:
                audit_trail.append("Game details not found on Roblox API.")
                return res
            g = games_data[0]
            game_name = g.get("name", "Unknown Game")
            res["name"] = game_name
            res["thumbnail"] = await self.icon(target_uid)
            root_place = g.get("rootPlaceId")
            res["url"] = f"https://www.roblox.com/games/{root_place}" if root_place else None
            res["game"] = {
                "id": target_uid,
                "name": game_name,
                "visits": g.get("visits", 0),
                "ccu": g.get("playing", 0),
                "description": g.get("description", ""),
                "root_place_id": root_place,
            }

            c_game = extract_contacts_from_text(g.get("description"))
            res["discord_links"].extend(c_game["discord_links"])
            res["discord_tags"].extend(c_game["discord_tags"])
            res["socials"].extend(c_game["socials"])
            if c_game["discord_links"] or c_game["discord_tags"]:
                audit_trail.append("Direct Discord contact found in Target Game description.")

            creator = g.get("creator") or {}
            c_type = creator.get("type", "User")
            c_id = creator.get("id")

            owner_name = creator.get("name", "")
            if c_type == "Group" and c_id:
                target_group_id = c_id
            else:
                target_user_id = c_id

        # ----------------------------------------------------
        # Branch B: Target is / involves a GROUP
        # ----------------------------------------------------
        if target_group_id:
            grp = await self.group(target_group_id)
            if grp:
                g_name = grp.get("name", "Group")
                if res["target_type"] == "group":
                    res["name"] = g_name
                    res["url"] = f"https://www.roblox.com/communities/{target_group_id}"
                    res["thumbnail"] = await self.group_icon(target_group_id)

                g_owner = grp.get("owner") or {}
                if g_owner.get("userId"):
                    owner_id = g_owner["userId"]
                    owner_name = g_owner.get("username") or owner_name

                # Scan group description
                c_grp = extract_contacts_from_text(grp.get("description"))
                res["discord_links"].extend(c_grp["discord_links"])
                res["discord_tags"].extend(c_grp["discord_tags"])
                res["socials"].extend(c_grp["socials"])

                # Scan group shout
                shout = grp.get("shout") or {}
                shout_body = shout.get("body") or ""
                if shout_body:
                    c_shout = extract_contacts_from_text(shout_body)
                    res["discord_links"].extend(c_shout["discord_links"])
                    res["discord_tags"].extend(c_shout["discord_tags"])
                    res["socials"].extend(c_shout["socials"])
                    if c_shout["discord_links"] or c_shout["discord_tags"]:
                        audit_trail.append("Direct Discord contact found in Group Shout announcement!")

                res["group"] = {
                    "id": target_group_id,
                    "name": g_name,
                    "url": f"https://www.roblox.com/communities/{target_group_id}",
                    "owner": g_owner,
                    "shout": shout_body,
                    "member_count": grp.get("memberCount", 0),
                }

                # Scan group roles for Developers / Scripters / Leadership
                roles = await self.group_roles(target_group_id)
                dev_roles = [
                    r for r in roles
                    if r.get("memberCount", 0) > 0 and r.get("rank", 0) > 0
                    and any(kw in r.get("name", "").lower() for kw in DEV_ROLE_KEYWORDS)
                ]
                dev_roles.sort(key=lambda r: r.get("rank", 0), reverse=True)

                staff_users = []
                for role in dev_roles[:3]:
                    role_members = await self.group_role_users(target_group_id, role["id"], limit=10)
                    for m in role_members:
                        staff_users.append({
                            "userId": m.get("userId"),
                            "username": m.get("username"),
                            "displayName": m.get("displayName"),
                            "role": role.get("name"),
                        })
                        if len(staff_users) >= 8:
                            break
                    if len(staff_users) >= 8:
                        break

                async def inspect_staff(staff):
                    uid = staff["userId"]
                    user_data, avatar_url = await asyncio.gather(
                        self.user(uid),
                        self.user_avatar(uid),
                        return_exceptions=True
                    )
                    bio = (user_data.get("description") if isinstance(user_data, dict) else "") or ""
                    c_bio = extract_contacts_from_text(bio)
                    res["discord_links"].extend(c_bio["discord_links"])
                    res["discord_tags"].extend(c_bio["discord_tags"])
                    res["socials"].extend(c_bio["socials"])
                    return {
                        "userId": uid,
                        "username": staff["username"],
                        "displayName": staff["displayName"],
                        "role": staff["role"],
                        "avatar": avatar_url if isinstance(avatar_url, str) else None,
                        "profile": f"https://www.roblox.com/users/{uid}/profile",
                        "bio": bio[:180] + ("..." if len(bio) > 180 else ""),
                        "discord": c_bio["discord_links"] + c_bio["discord_tags"],
                    }

                if staff_users:
                    res["key_devs"] = await asyncio.gather(*[inspect_staff(s) for s in staff_users])
                    audit_trail.append(f"Identified {len(res['key_devs'])} key developer accounts from Group Roles.")

        # ----------------------------------------------------
        # Branch C: Target is / involves a USER
        # ----------------------------------------------------
        if target_user_id or owner_id:
            uid_to_check = target_user_id or owner_id
            u = await self.user(uid_to_check)
            if u:
                u_name = u.get("name", "Developer")
                u_bio = u.get("description") or ""
                if res["target_type"] == "user":
                    res["name"] = u.get("displayName") or u_name
                    res["url"] = f"https://www.roblox.com/users/{uid_to_check}/profile"
                    res["thumbnail"] = await self.user_avatar(uid_to_check)

                c_usr = extract_contacts_from_text(u_bio)
                res["discord_links"].extend(c_usr["discord_links"])
                res["discord_tags"].extend(c_usr["discord_tags"])
                res["socials"].extend(c_usr["socials"])
                if c_usr["discord_links"] or c_usr["discord_tags"]:
                    audit_trail.append("Direct Discord contact found in Owner Profile Bio.")

                res["owner"] = {
                    "id": uid_to_check,
                    "username": u_name,
                    "displayName": u.get("displayName"),
                    "profile": f"https://www.roblox.com/users/{uid_to_check}/profile",
                    "bio": u_bio,
                }
                owner_name = u_name

        # ----------------------------------------------------
        # Step D: Discover OTHER GAMES Owned by the Creator
        # ----------------------------------------------------
        try:
            other_games = await self.creator_other_games(
                target_universe_id=target_uid,
                user_id=target_user_id or owner_id,
                group_id=target_group_id,
                owner_name=owner_name
            )
            res["other_games"] = other_games
            if other_games:
                audit_trail.append(f"Discovered {len(other_games)} other games owned by the creator.")
                for og in other_games:
                    for d_link in og.get("discord", []):
                        if "discord" in d_link.lower() or "http" in d_link:
                            res["discord_links"].append(d_link)
                            audit_trail.append(f"Found Discord server on creator's other game: '{og['name']}'")
                        elif d_link not in res["discord_tags"]:
                            res["discord_tags"].append(d_link)
        except Exception as e:
            print("creator_other_games warning:", e)
            res["other_games"] = []

        # ----------------------------------------------------
        # Step E: Fetch Past Username Aliases
        # ----------------------------------------------------
        hist_uid = target_user_id or owner_id
        if hist_uid:
            try:
                h_data = await self.get(f"https://users.roblox.com/v1/users/{hist_uid}/username-history", limit=10, sortOrder="Asc")
                aliases = [a.get("name") for a in (h_data or {}).get("data", []) if a.get("name")]
                if aliases:
                    res["past_aliases"] = aliases
                    audit_trail.append(f"Discovered past username aliases: {', '.join(aliases)}")
            except Exception:
                res["past_aliases"] = []

        # Deduplicate contacts
        res["discord_links"] = list(dict.fromkeys(filter(None, res["discord_links"])))
        res["discord_tags"] = list(dict.fromkeys(filter(None, res["discord_tags"])))
        res["socials"] = list(dict.fromkeys(filter(None, res["socials"])))

        # Generate 1-Click Instant Search Locators
        game_title = res.get("game", {}).get("name") if res.get("game") else (res["name"] if res["target_type"] == "game" else "")
        res["locators"] = make_locators(
            game_name=game_title or res["name"],
            owner_name=owner_name or "",
            group_id=target_group_id,
            owner_id=target_user_id or owner_id
        )

        # Search Hints
        if owner_name:
            res["search_hints"] = [
                owner_name,
                f"{owner_name}Dev",
                f"Dev{owner_name}",
                f"{owner_name}_dev",
                f"{owner_name}RBLX",
                f"{owner_name}_rbx",
                owner_name.lower(),
            ]
            for pa in res["past_aliases"]:
                if pa not in res["search_hints"]:
                    res["search_hints"].extend([pa, f"{pa}Dev", f"Dev{pa}"])

        # Generate DM Outreach Pitch Scripts with all 7 partner links
        dev_for_pitch = owner_name or "there"
        gm_for_pitch = game_title or res["name"]
        hook_for_pitch = "has really strong player retention and consistent active concurrents"
        variant_names = [
            ("Direct Buyout / Acquisition", "Direct check-in asking if they consider acquisitions or cash buyout offers."),
            ("Scaling & Growth Capital", "Growth partnership angle with funding to scale operations and UA."),
            ("LiveOps & Optimization Support", "Offer studio LiveOps support, game economy balance, and monetization boost."),
            ("Casual Intro & Network", "Low-pressure conversation opener to build relationship and explore options."),
            ("Passive Backing & Studio Partnership", "Studio backer angle with strategic funding and resource backing."),
        ]
        try:
            pitch_openers = scripts.all_openers(dev_for_pitch, gm_for_pitch, hook_for_pitch)
            for idx, text in enumerate(pitch_openers):
                v_name, v_desc = variant_names[idx] if idx < len(variant_names) else (f"Angle #{idx + 1}", "")
                res["scripts"].append({
                    "variant": idx + 1,
                    "name": v_name,
                    "desc": v_desc,
                    "text": text,
                })
        except Exception as e:
            print("DM script generation note:", e)

        audit_trail.append("Generated 1-Click Search Locators and Outreach Pitch Scripts.")
        return res
