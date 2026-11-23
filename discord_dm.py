"""DM the scout on Discord from the project's own bot (official bot API, works from Vercel too).

Only ever messages DISCORD_TAG_USER, the scout's own account (nexxt223), never anyone else: this is a
notification to yourself, not outreach. The bot and you must share a server, and your Discord privacy
settings must allow DMs from members of that server.
"""
import json
import os

import aiohttp

API = "https://discord.com/api/v10"
MAX_FILES, MAX_BYTES = 10, 9_000_000   # Discord's per-message limits for bots without boosts


def configured() -> bool:
    return bool(os.getenv("DISCORD_TOKEN") and os.getenv("DISCORD_TAG_USER"))


def _headers() -> dict:
    return {"Authorization": f"Bot {os.getenv('DISCORD_TOKEN', '').strip()}",
            "User-Agent": "DiscordBot (https://game-intel-dashboard.vercel.app, 1.0)"}


def user_id_for(username: str | None, is_admin: bool = False, user_id: int | None = None) -> str | None:
    """Which Discord account a site user gets DMs on:
    1. DISCORD_USERS=<discord id>:<site username>,...
    2. Linked Discord account saved via Settings -> Connect Discord (auth.discord_link_of)
    3. Admins without their own entry get DISCORD_TAG_USER."""
    for pair in (os.getenv("DISCORD_USERS") or "").split(","):
        did, _, name = pair.partition(":")
        if did.strip() and name.strip().lower() == (username or "").lower():
            return did.strip()
    if user_id:
        try:
            import auth
            link = auth.discord_link_of(int(user_id))
            if link and link.get("id"):
                return str(link["id"]).strip()
        except Exception:
            pass
    return (os.getenv("DISCORD_TAG_USER") or "").strip() or None if is_admin else None


async def send_me(content: str = "", embed: dict | None = None, files: list[tuple[str, bytes]] | None = None,
                  to: str | None = None, components: list | None = None) -> dict:
    """content + optional embed + up to many files (split into several messages). Returns {"ok", "error"}.
    to: a Discord user id (default: DISCORD_TAG_USER, you)."""
    if not configured():
        return {"ok": False, "error": "DISCORD_TOKEN / DISCORD_TAG_USER not set"}
    files = files or []
    async with aiohttp.ClientSession(headers=_headers()) as s:
        async with s.post(f"{API}/users/@me/channels", json={"recipient_id": (to or os.getenv("DISCORD_TAG_USER")).strip()},
                          timeout=aiohttp.ClientTimeout(total=15)) as r:
            ch = await r.json(content_type=None)
            if r.status != 200:
                return {"ok": False, "error": f"open DM {r.status}: {str(ch)[:200]}"}
        url = f"{API}/channels/{ch['id']}/messages"

        # Batches of files that fit one message
        batches, cur, size = [], [], 0
        for name, data in files:
            if cur and (len(cur) >= MAX_FILES or size + len(data) > MAX_BYTES):
                batches.append(cur)
                cur, size = [], 0
            cur.append((name, data))
            size += len(data)
        if cur:
            batches.append(cur)

        first = True
        for batch in (batches or [[]]):
            payload = {"allowed_mentions": {"parse": []}}
            if first:
                if content:
                    payload["content"] = content[:2000]
                if embed:
                    payload["embeds"] = [embed]
                if components:
                    payload["components"] = components
            form = aiohttp.FormData()
            form.add_field("payload_json", json.dumps(payload), content_type="application/json")
            for n, (name, data) in enumerate(batch):
                form.add_field(f"files[{n}]", data, filename=name)
            async with s.post(url, data=form, timeout=aiohttp.ClientTimeout(total=60)) as r:
                if r.status not in (200, 201):
                    err = (await r.text())[:300]
                    hint = " (Discord won't let the bot DM you: share a server with it and allow DMs from server members)" \
                        if r.status == 403 else ""
                    return {"ok": False, "error": f"send {r.status}: {err}{hint}"}
            first = False
    return {"ok": True, "error": ""}
