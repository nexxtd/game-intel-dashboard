"""The AI scout in Discord: DM the bot like you'd message the WhatsApp bot.

Text, game links, analytics screenshots (attach them, with or without a question), "good", "contacted <link>",
"learn: ..." all work the same way and share the same memory, lessons and site updates as WhatsApp.
Only answers DMs from DISCORD_TAG_USER (you) and any ids in DISCORD_ALLOWED; everyone else is ignored.
Also answers in #ask-the-bot (config.HELP_CHANNEL_ID): each new post gets its own thread, for those ids plus
anyone with a config.HELP_ROLES role (Verified = linked their site account). Same per-person memory as their DMs.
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


def _help_channel_id() -> int:
    import config
    return config.HELP_CHANNEL_ID


def _may_use_help(m: discord.Message) -> bool:
    """In #ask-the-bot: you, DISCORD_ALLOWED ids, and anyone with a HELP_ROLES role (Admin, Verified)."""
    import config
    if str(m.author.id) in _allowed():
        return True
    return any(r.name.lower() in config.HELP_ROLES for r in getattr(m.author, "roles", []))


async def _help_target(m: discord.Message):
    """Where to answer a server message, or None to ignore it.
    A new post in #ask-the-bot gets its own thread; replies inside those threads are answered in place."""
    hid = _help_channel_id()
    if not hid or m.guild is None:
        return None
    ch = m.channel
    if isinstance(ch, discord.Thread) and ch.parent_id == hid:
        return ch
    if getattr(ch, "id", None) != hid:
        return None
    first = (m.content.strip().splitlines() or ["screenshots"])[0]
    name = f"{m.author.display_name}: {first}"[:90]
    try:
        return await m.create_thread(name=name, auto_archive_duration=1440)
    except discord.HTTPException as e:
        print("discord_ai: couldn't open thread:", e)
        return ch


def register(client: discord.Client, rbx) -> None:
    async def _answer(uid: int, channel):
        key = (uid, channel.id)
        b = _buf.get(key)
        if not b:
            return
        await asyncio.sleep(QUIET_S)
        if _buf.get(key) is not b:   # a newer message restarted the wait
            return
        _buf.pop(key, None)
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
        if m.author.bot:
            return
        if isinstance(m.channel, discord.DMChannel):
            if str(m.author.id) not in _allowed():
                return
            target = m.channel
        else:
            in_help = m.guild is not None and _help_channel_id() and (
                getattr(m.channel, "id", None) == _help_channel_id()
                or (isinstance(m.channel, discord.Thread) and m.channel.parent_id == _help_channel_id()))
            if not in_help:
                return
            if not _may_use_help(m):
                await m.reply("Connect your Dashy account in #welcome first to use the bot.",
                              mention_author=False, allowed_mentions=discord.AllowedMentions.none())
                return
            images_peek = m.attachments
            if not m.content.strip() and not images_peek:
                return
            target = await _help_target(m)
            if target is None:
                return
        images = await _images_of(m)
        if not m.content.strip() and not images:
            return
        key = (m.author.id, target.id)
        old = _buf.get(key) or {"texts": [], "images": []}
        new = {"texts": old["texts"] + [m.content.strip()], "images": old["images"] + images}
        _buf[key] = new   # replacing the dict tells the earlier wait to stand down
        if images and not m.content.strip():
            n = len(new["images"])
            await target.send(f"📥 Got {n} screenshot{'s' if n != 1 else ''}, reading them now…",
                              allowed_mentions=discord.AllowedMentions.none())
        asyncio.create_task(_answer(m.author.id, target))
