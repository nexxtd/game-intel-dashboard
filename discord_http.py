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
        import discord_hub   # persistent panels (#scout-snipe alerts menu, #welcome connect buttons)
        for v in (discord_hub.AlertsView(), discord_hub.WelcomeView()):
            try:
                c.add_view(v)
            except Exception as e:
                print("add_view failed:", repr(e))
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


ACK_DEADLINE = 2.0   # Discord gives 3s to acknowledge; auto-defer if handlers haven't by then


class _AfterDefer:
    """Stands in for i.response once we've auto-deferred: the handler's normal calls still work."""

    def __init__(self, i: discord.Interaction, real):
        self._i, self._real = i, real

    def is_done(self):
        return True

    @property
    def type(self):
        return self._real.type

    async def defer(self, *a, **k):
        return None

    async def send_message(self, content=None, **k):
        k = {x: v for x, v in k.items() if x in ("embed", "embeds", "view", "ephemeral", "file", "files",
                                                  "allowed_mentions", "suppress_embeds", "silent")}
        return await self._i.followup.send(content or discord.utils.MISSING, **k)

    async def edit_message(self, **k):
        k = {x: v for x, v in k.items() if x in ("content", "embed", "embeds", "view", "attachments",
                                                  "allowed_mentions")}
        return await self._i.edit_original_response(**k)

    async def send_modal(self, modal):
        await self._i.followup.send("Discord was too slow to open the form, please click again.", ephemeral=True)

    def __getattr__(self, name):
        return getattr(self._real, name)


async def _raw_defer(payload: dict, session) -> bool:
    """Acknowledge with plain HTTP (works even before bot.py has finished importing)."""
    kind = 6 if payload.get("type") == 3 else 5   # buttons/menus: silent; commands/forms: "thinking…"
    url = f"https://discord.com/api/v10/interactions/{payload['id']}/{payload['token']}/callback"
    try:
        async with session.post(url, json={"type": kind}) as r:
            return r.status < 300
    except Exception as e:
        print("raw defer failed:", repr(e))
        return False


async def _ensure_guild(c, payload: dict):
    gid = payload.get("guild_id")
    if gid and c._connection._get_guild(int(gid)) is None:
        try:
            c._connection._add_guild(await c.fetch_guild(int(gid)))
        except Exception as e:
            print("guild fetch failed:", repr(e))


def _modal_text(payload: dict) -> str:
    text = ""
    for row in payload["data"].get("components", []):
        for comp in row.get("components", []):
            text = comp.get("value") or text
    return text


async def _dispatch(bot, payload: dict, deferred: asyncio.Event):
    c = bot.client
    await _ensure_guild(c, payload)
    i = discord.Interaction(data=payload, state=c._connection)
    if deferred.is_set():
        i._cs_response = _AfterDefer(i, i.response)

    async def guard():   # if the handler is slow to answer, acknowledge for it
        await asyncio.sleep(max(0.1, ACK_DEADLINE - (asyncio.get_running_loop().time() - _t0[id(payload)])))
        if not i.response.is_done():
            try:
                if payload.get("type") == 3:
                    await i.response.defer()
                else:
                    await i.response.defer(thinking=True)
                i._cs_response = _AfterDefer(i, i.response)
            except Exception:
                pass

    g = asyncio.create_task(guard())
    t = payload.get("type")
    data = payload.get("data") or {}
    cid = data.get("custom_id", "")
    try:
        if t in (2, 4):  # slash command / autocomplete
            await bot.tree._call(i)
        elif t == 3:     # buttons and select menus
            if cid.startswith("lead:"):
                await bot.on_interaction(i)
            else:
                c._connection._view_store.dispatch_view(data.get("component_type", 2), cid, i)
        elif t == 5:     # modal submit
            if cid.startswith("badmodal:"):
                m = bot.BadModal(int(cid.split(":")[1]))
                m.reason._value = _modal_text(payload)
                await m.on_submit(i)
            elif cid == "dashy:link:code":
                import discord_hub
                m = discord_hub.CodeModal()
                m.code._value = _modal_text(payload)
                await m.on_submit(i)
        # wait for view/modal callbacks discord.py runs as background tasks
        ui = [x for x in asyncio.all_tasks() if (x.get_name() or "").startswith("discord-ui-")]
        if ui:
            await asyncio.wait(ui, timeout=55)
    finally:
        g.cancel()
    if not i.response.is_done():
        try:
            await i.response.send_message("Done.", ephemeral=True)
        except Exception:
            pass


_t0: dict = {}
_raw_session = None


async def handle_interactions(request: web.Request):
    global _raw_session
    body = await request.read()
    if not _verify(body, request.headers.get("X-Signature-Ed25519", ""),
                   request.headers.get("X-Signature-Timestamp", "")):
        return web.Response(status=401, text="invalid request signature")
    payload = json.loads(body)
    if payload.get("type") == 1:  # PING from Discord when saving the endpoint URL
        return web.json_response({"type": 1})
    loop = asyncio.get_running_loop()
    _t0[id(payload)] = loop.time()
    deferred = asyncio.Event()
    try:
        boot = asyncio.create_task(get_bot(payload.get("application_id")))
        done, _ = await asyncio.wait({boot}, timeout=ACK_DEADLINE)
        if not done:   # cold start: acknowledge now, finish the work after
            import aiohttp
            if _raw_session is None:
                _raw_session = aiohttp.ClientSession()
            if await _raw_defer(payload, _raw_session):
                deferred.set()
        bot = await boot
        # Handlers acknowledge via Discord's callback API, then keep working in this same
        # invocation until the embed is sent (up to Vercel maxDuration).
        await _dispatch(bot, payload, deferred)
    except Exception as e:
        print("interaction error:", repr(e))
    finally:
        _t0.pop(id(payload), None)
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

