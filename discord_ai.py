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


def register(client: discord.Client, rbx) -> None:
    @client.event
    async def on_message(m: discord.Message):
        if m.author.bot or not isinstance(m.channel, discord.DMChannel) or str(m.author.id) not in _allowed():
            return
        images = []
        for a in m.attachments[:6]:
            ctype = (a.content_type or "").split(";")[0]
            if ctype in _IMAGE_TYPES and a.size <= 8_000_000:
                images.append({"mime": ctype, "data": base64.b64encode(await a.read()).decode()})
        if not m.content.strip() and not images:
            return
        import wa_scout
        try:
            async with m.channel.typing():
                reply = await wa_scout.ask(rbx, f"discord:{m.author.id}", m.content, images)
        except Exception as e:
            print("discord_ai error:", e)
            reply = "Something went wrong on my side, try again in a moment."
        for part in _chunks(_discord_format(reply)):
            await m.channel.send(part, allowed_mentions=discord.AllowedMentions.none())
        try:   # send any site changes (statuses, analytics) to the other copies of the site right away
            import shared
            await asyncio.to_thread(shared.flush)
        except Exception as e:
            print("discord_ai: sync failed:", e)
