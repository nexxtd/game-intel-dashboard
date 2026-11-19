"""The AI scout in Discord: DM the bot like you'd message the WhatsApp bot.

Text, game links, analytics screenshots (attach them, with or without a question), "good", "contacted <link>",
"learn: ..." all work the same way and share the same memory, lessons and site updates as WhatsApp.
Only answers DMs from DISCORD_TAG_USER (you) and any ids in DISCORD_ALLOWED; everyone else is ignored.
Runs inside bot.py (Discord needs a live connection to receive messages, so the PC/bot must be running).
"""
import asyncio
import base64
import os
import re

import discord

_IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")


def _allowed() -> set[str]:
    ids = {os.getenv("DISCORD_TAG_USER", "").strip()}
    ids |= {x.strip() for x in (os.getenv("DISCORD_ALLOWED") or "").split(",")}
    return {i for i in ids if i}


def _discord_format(text: str) -> str:
    """WhatsApp *bold* -> Discord **bold**."""
    return re.sub(r"(?<![*\w])\*([^*\n]+?)\*(?![*\w])", r"**\1**", text)


def _chunks(text: str, size: int = 1900) -> list[str]:
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > size:
            out.append(line[:size])
            line = line[size:]
        if len(cur) + len(line) + 1 > size:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        out.append(cur)
    return out or ["…"]


QUIET_S = 6          # wait this long after your last message, so a burst (screenshots, then "worth it?") is one question
_EXT_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
_buf: dict[int, dict] = {}
_locks: dict[int, asyncio.Lock] = {}   # one answer at a time per person, so each sees the previous one in memory


async def _images_of(m: discord.Message) -> list[dict]:
    out = []
    for a in m.attachments[:10]:
        ctype = (a.content_type or "").split(";")[0] or _EXT_MIME.get(os.path.splitext(a.filename.lower())[1], "")
        if ctype in _IMAGE_TYPES and a.size <= 8_000_000:
            try:
                out.append({"mime": ctype, "data": base64.b64encode(await a.read()).decode()})
            except Exception as e:
                print("discord_ai: couldn't download", a.filename, e)
    return out


def register(client: discord.Client, rbx) -> None:
    async def _answer(uid: int, channel: discord.DMChannel):
        b = _buf.get(uid)
        if not b:
            return
        await asyncio.sleep(QUIET_S)
        if _buf.get(uid) is not b:   # a newer message restarted the wait
            return
        _buf.pop(uid, None)
        text = "\n".join(t for t in b["texts"] if t)
        images = b["images"]
        import wa_scout
        try:
            async with _locks.setdefault(uid, asyncio.Lock()), channel.typing():
                reply = await wa_scout.ask(rbx, f"discord:{uid}", text, images, analyze_now=True)
        except Exception as e:
            print("discord_ai error:", e)
            reply = "Something went wrong on my side, try again in a moment."
        for part in _chunks(_discord_format(reply)):
            await channel.send(part, allowed_mentions=discord.AllowedMentions.none())
        try:   # send any site changes (statuses, analytics) to the other copies of the site right away
            import shared
            await asyncio.to_thread(shared.flush)
        except Exception as e:
            print("discord_ai: sync failed:", e)

    @client.event
    async def on_message(m: discord.Message):
        if m.author.bot or not isinstance(m.channel, discord.DMChannel) or str(m.author.id) not in _allowed():
            return
        images = await _images_of(m)
        if not m.content.strip() and not images:
            return
        old = _buf.get(m.author.id) or {"texts": [], "images": []}
        new = {"texts": old["texts"] + [m.content.strip()], "images": old["images"] + images}
        _buf[m.author.id] = new   # replacing the dict tells the earlier wait to stand down
        if images and not m.content.strip():
            n = len(new["images"])
            await m.channel.send(f"📥 Got {n} screenshot{'s' if n != 1 else ''}, reading them now…",
                                 allowed_mentions=discord.AllowedMentions.none())
        asyncio.create_task(_answer(m.author.id, m.channel))
