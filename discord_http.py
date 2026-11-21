"""Run the Discord bot on Vercel (serverless) with no gateway connection.

Discord POSTs each slash command / button / modal to /api/discord/interactions.
The request's signature is checked, then it becomes a real discord.Interaction, and
the same handlers from bot.py run (embeds, buttons, defer/followups and all).
The 45s auto-scan becomes /api/cron/scan, called by Vercel Cron or any external pinger.

Vercel env vars:
  DISCORD_TOKEN, DISCORD_PUBLIC_KEY (Developer Portal > General Information),
  CRON_SECRET (any random string; protects /api/cron/scan), SCOUT_CHANNEL_ID
"""
import asyncio
import json
import os

import discord
from aiohttp import web
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

import config

_ready_lock = asyncio.Lock()
_bot = None


async def get_bot(app_id: int | None = None):
    """Import bot.py once and give its HTTP client the token (REST only, no gateway).
    No network calls here, so a cold start stays under Discord's 3-second limit."""
    global _bot
    if _bot is not None:
        return _bot
    async with _ready_lock:
        if _bot is not None:
            return _bot
        import aiohttp
        import bot
        import web as web_mod
        c = bot.client
        if not c.http.token:
            c.http.token = config.DISCORD_TOKEN
            c.http._HTTPClient__session = aiohttp.ClientSession()
            if app_id:
                c._connection.application_id = int(app_id)
            else:
                data = await c.http.request(discord.http.Route("GET", "/users/@me"))
                c._connection.user = discord.ClientUser(state=c._connection, data=data)
                app = await c.http.application_info()
                c._connection.application_id = int(app["id"])
        web_mod.set_bot(bot)
        _bot = bot
        return bot


def _verify(request_body: bytes, sig: str, ts: str) -> bool:
    key = os.getenv("DISCORD_PUBLIC_KEY", "")
    if not (key and sig and ts):
        return False
    try:
        VerifyKey(bytes.fromhex(key)).verify(ts.encode() + request_body, bytes.fromhex(sig))
        return True
    except (BadSignatureError, ValueError):
        return False


async def _dispatch(bot, payload: dict):
    c = bot.client
    i = discord.Interaction(data=payload, state=c._connection)
    t = payload.get("type")
    if t in (2, 4):  # slash command / autocomplete
        await bot.tree._call(i)
    elif t == 3:     # button
        await bot.on_interaction(i)
    elif t == 5:     # modal submit
        cid = (payload.get("data") or {}).get("custom_id", "")
        if cid.startswith("badmodal:"):
            text = ""
            for row in payload["data"].get("components", []):
                for comp in row.get("components", []):
                    text = comp.get("value") or text
            m = bot.BadModal(int(cid.split(":")[1]))
            m.reason._value = text
            await m.on_submit(i)
    if not i.response.is_done():
        try:
            await i.response.send_message("Done.", ephemeral=True)
        except Exception:
            pass


async def handle_interactions(request: web.Request):
    body = await request.read()
    if not _verify(body, request.headers.get("X-Signature-Ed25519", ""),
                   request.headers.get("X-Signature-Timestamp", "")):
        return web.Response(status=401, text="invalid request signature")
    payload = json.loads(body)
    if payload.get("type") == 1:  # PING from Discord when saving the endpoint URL
        return web.json_response({"type": 1})
    bot = await get_bot(payload.get("application_id"))
    try:
        # Handlers acknowledge via Discord's callback API (defer within 3s), then keep working
        # in this same invocation until the embed is sent (up to Vercel maxDuration).
        await _dispatch(bot, payload)
    except Exception as e:
        print("interaction error:", repr(e))
    return web.Response(status=202)


async def handle_cron_scan(request: web.Request):
    secret = os.getenv("CRON_SECRET", "")
    got = request.headers.get("Authorization", "").removeprefix("Bearer ") or request.query.get("key", "")
    if not secret or got != secret:
        return web.Response(status=401, text="unauthorized")
    bot = await get_bot()
    from engine import run_scan, analyze
    ch = bot.client.get_partial_messageable(int(config.SCOUT_CHANNEL_ID))
    found = await run_scan(limit=6, only_new=True)
    sent = 0
    for r in found:
        deep_r = await analyze(r["game"]["id"], r["game"], deep=True)
        if deep_r:
            r.update(deep_r)
        label = r.get("view") or "Alert"
        try:
            await ch.send(content=f"🚨 **NEW {label.upper()} ALERT!**", embed=bot.build_embed(r),
                          view=bot.lead_view(r["game"]["id"]))
            sent += 1
        except Exception as e:
            print("cron send error:", repr(e))
    return web.json_response({"found": len(found), "sent": sent})


async def register_commands():
    """Push slash commands to Discord (run once locally: python discord_http.py)."""
    bot = await get_bot()
    cmds = await bot.tree.sync()
    print(f"Registered {len(cmds)} slash commands for app {bot.client.application_id}")
    await bot.client.http.close()


if __name__ == "__main__":
    asyncio.run(register_commands())

