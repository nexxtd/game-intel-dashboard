"""Run the Discord bot on Vercel (serverless) with no gateway connection.

Discord POSTs each slash command / button / select menu / modal to /api/discord/interactions.
The request's signature is checked, then it becomes a real discord.Interaction, and
the same handlers from bot.py, dm_bot.py, analytics.py, and discord_hub.py run.
The auto-scan + message poll runs at /api/cron/scan, called by cron-job.org / Vercel Cron.
"""
import asyncio
import hmac
import json
import os

import aiohttp
import discord
from aiohttp import web
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

import config

DEFAULT_PUBLIC_KEY = "04a879a952883d8d858fffd7b73058c821d3149daa6c9a3c62b845aaa16d0beb"
DEFAULT_APP_ID = 1569749094870814720
EPHEMERAL_CMDS = frozenset({"leads", "script", "teach", "delete_deal", "dmmessage", "dmhistory", "analytics", "sendgame"})

_ready_lock = asyncio.Lock()
_bot = None


async def get_bot(app_id: int | str | None = None):
    """Import bot.py once and initialize its REST HTTPClient without blocking on network calls."""
    global _bot
    if _bot is not None:
        return _bot
    async with _ready_lock:
        if _bot is not None:
            return _bot
        import bot
        import web as web_mod
        c = bot.client
        aid = int(app_id or DEFAULT_APP_ID)
        if not c.http.token:
            c.http.connector = aiohttp.TCPConnector(limit=0)
            c.http._HTTPClient__session = aiohttp.ClientSession(
                connector=c.http.connector,
                cookie_jar=aiohttp.DummyCookieJar(),
            )
            c.http._global_over = asyncio.Event()
            c.http._global_over.set()
            c.http.token = config.DISCORD_TOKEN.strip()
        c._connection.application_id = aid
        if c._connection.user is None:
            c._connection.user = discord.ClientUser(
                state=c._connection,
                data={"id": str(aid), "username": "Dashy", "discriminator": "0", "avatar": None, "bot": True},
            )
        web_mod.set_bot(bot)
        import discord_hub   # persistent panels (#scout-snipe alerts, #welcome connect, #tickets support)
        views = [discord_hub.AlertsView(), discord_hub.WelcomeView(), discord_hub.TicketsView(),
                 discord_hub.TicketThreadView(), discord_hub.AgencyTicketsView()]
        views.extend(discord_hub.AgencyTicketThreadView(k) for k in discord_hub.AGENCY_TICKET_TYPES)
        for v in views:
            try:
                c.add_view(v)
            except Exception as e:
                print("add_view failed:", repr(e))
        _bot = bot
        return bot


def _verify(request_body: bytes, sig: str, ts: str) -> bool:
    key = (os.getenv("DISCORD_PUBLIC_KEY") or DEFAULT_PUBLIC_KEY).strip()
    if not (key and sig and ts):
        return False
    try:
        VerifyKey(bytes.fromhex(key)).verify(ts.encode() + request_body, bytes.fromhex(sig))
        return True
    except (BadSignatureError, ValueError):
        return False


ACK_DEADLINE = 1.6   # Discord gives 3s to acknowledge; auto-defer if handlers haven't by then


def _is_thread(payload: dict) -> bool:
    return (payload.get("channel") or {}).get("type") in (10, 11, 12)


def _defer_spec(payload: dict) -> tuple[int, bool] | None:
    """Return (callback_type, ephemeral) for auto-deferring, or None if interaction opens a modal / autocomplete."""
    t = payload.get("type")
    data = payload.get("data") or {}
    cid = data.get("custom_id", "")
    if t == 2:
        name = data.get("name")
        eph = name in EPHEMERAL_CMDS or (name == "ask" and not _is_thread(payload))
        return (5, eph)
    if t == 3:
        if cid in ("dashy:link:connect", "dashy:ask:open", "dashy:ticket:open", "dashy:ticket:reply", "agency:ticket:reply") or cid.startswith(("lead:bad:", "agency:ticket:open:")):
            return None
        if cid in ("dashy:ticket:ping", "dashy:ticket:close") or cid.startswith(("agency:ticket:claim", "agency:ticket:ping:", "agency:ticket:close")):
            return (5, False)
        if cid.startswith(("lead:skip:", "lead:remove:", "dm:again:")):
            return (6, False)
        if cid.startswith("lead:replied:"):
            return (5, False)
        return (5, True)
    if t == 5:
        if cid in ("dashy:ask:modal", "dashy:ticket:reply_modal", "agency:ticket:reply_modal") and _is_thread(payload):
            return (5, False)
        if cid.startswith("agency:ticket:modal:"):
            return (5, True)
        return (5, True)
    return None


class _AfterDefer:
    """Stands in for i.response once we've auto-deferred: the handler's normal calls still work."""

    def __init__(self, i: discord.Interaction, real, defer_type: int = 5):
        self._i, self._real, self._dtype = i, real, defer_type
        real._response_type = (
            discord.InteractionResponseType.deferred_message_update
            if defer_type == 6
            else discord.InteractionResponseType.deferred_channel_message
        )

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
        return await self._i.followup.send(content if content is not None else discord.utils.MISSING, **k)

    async def edit_message(self, **k):
        k = {x: v for x, v in k.items() if x in ("content", "embed", "embeds", "view", "attachments",
                                                  "allowed_mentions")}
        return await self._i.edit_original_response(**k)

    async def send_modal(self, modal):
        await self._i.followup.send("Please click the button again to open the form.", ephemeral=True)

    def __getattr__(self, name):
        return getattr(self._real, name)


async def _raw_defer(payload: dict, session: aiohttp.ClientSession) -> int:
    """Acknowledge with plain HTTP. Returns callback type (5 or 6) on success, 0 on failure."""
    spec = _defer_spec(payload)
    if not spec:
        return 0
    kind, eph = spec
    body: dict = {"type": kind}
    if kind == 5 and eph:
        body["data"] = {"flags": 64}
    url = f"https://discord.com/api/v10/interactions/{payload['id']}/{payload['token']}/callback"
    try:
        async with session.post(url, json=body) as r:
            return kind if r.status < 300 else 0
    except Exception as e:
        print("raw defer failed:", repr(e))
        return 0


async def _ensure_guild(c, payload: dict):
    gid = payload.get("guild_id")
    if not gid:
        return
    g = c._connection._get_guild(int(gid))
    if g is None or not getattr(g, "_roles", None):
        try:
            c._connection._add_guild(await c.fetch_guild(int(gid)))
        except Exception as e:
            print("guild fetch failed:", repr(e))


def _modal_text(payload: dict) -> str:
    text = ""
    for row in (payload.get("data") or {}).get("components", []):
        for comp in row.get("components", []):
            text = comp.get("value") or text
    return text


def _modal_values(payload: dict) -> dict[str, str]:
    vals: dict[str, str] = {}
    for row in (payload.get("data") or {}).get("components", []):
        for comp in row.get("components", []):
            key = comp.get("custom_id")
            if key:
                vals[key] = comp.get("value") or ""
    return vals


def _ask_followup_view() -> discord.ui.View:
    v = discord.ui.View(timeout=None)
    v.add_item(discord.ui.Button(
        label="Ask Follow-up (Instant)",
        emoji="💬",
        style=discord.ButtonStyle.primary,
        custom_id="dashy:ask:open",
    ))
    return v


async def answer_in_personal_thread(i: discord.Interaction, question: str, images: list[dict]):
    """Open (or reuse) a personal thread in #ask-the-bot and post Gemini's answer there."""
    import discord_ai
    import wa_scout
    from engine import rbx

    ch = i.channel
    in_thread = isinstance(ch, discord.Thread) or getattr(ch, "type", None) in (
        discord.ChannelType.public_thread,
        discord.ChannelType.private_thread,
        discord.ChannelType.news_thread,
    )
    if not i.response.is_done():
        await i.response.defer(thinking=True, ephemeral=not in_thread)

    reply = await wa_scout.ask(rbx, f"discord:{i.user.id}", question, images, analyze_now=True)
    formatted = discord_ai._discord_format(reply or "No response.")
    chunks = discord_ai._chunks(formatted)
    view = _ask_followup_view()

    if in_thread:
        first_msg = f"**Q:** {question[:300]}\n\n{chunks[0]}" if question else chunks[0]
        await i.followup.send(
            first_msg[:1950],
            view=view if len(chunks) == 1 else discord.utils.MISSING,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        for idx, extra in enumerate(chunks[1:], 1):
            await i.followup.send(
                extra,
                view=view if idx == len(chunks) - 1 else discord.utils.MISSING,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        return

    # Open a personal private thread in #ask-the-bot (or current channel if HELP_CHANNEL_ID isn't set)
    parent_id = int(config.HELP_CHANNEL_ID or i.channel_id)
    topic = " ".join((question or "Analytics Screenshots").split())[:55]
    th_name = f"🤖 {i.user.display_name}: {topic}"[:90]
    th_id = None
    c = i.client
    for th_type in (12, 11):  # 12 = PRIVATE_THREAD (personal), 11 = PUBLIC_THREAD fallback
        try:
            payload = {"name": th_name, "type": th_type, "auto_archive_duration": 1440}
            if th_type == 12:
                payload["invitable"] = False
            res = await c.http.request(
                discord.http.Route("POST", "/channels/{channel_id}/threads", channel_id=parent_id),
                json=payload,
            )
            if res and res.get("id"):
                th_id = int(res["id"])
                break
        except Exception as e:
            print(f"personal thread type={th_type} notice:", repr(e))

    if th_id:
        try:
            await c.http.request(
                discord.http.Route(
                    "PUT",
                    "/channels/{channel_id}/thread-members/{user_id}",
                    channel_id=th_id,
                    user_id=i.user.id,
                )
            )
        except Exception:
            pass
        dest = c.get_partial_messageable(th_id)
        header = f"<@{i.user.id}> **Asked:** {question[:300]}\n\n" if question else f"<@{i.user.id}>\n\n"
        first_chunk = (header + chunks[0])[:1950]
        await dest.send(
            first_chunk,
            view=view if len(chunks) == 1 else discord.utils.MISSING,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        for idx, extra in enumerate(chunks[1:], 1):
            await dest.send(
                extra,
                view=view if idx == len(chunks) - 1 else discord.utils.MISSING,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        await i.followup.send(f"💬 Opened your personal thread: <#{th_id}>", ephemeral=True)
    else:
        await i.followup.send(chunks[0], view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def open_or_reply_ticket(i: discord.Interaction, question: str, create_new: bool = True):
    """Open a new private ticket thread in #tickets (or reply in the current ticket thread) with short AI support + auto owner ping."""
    import discord_ai
    import discord_hub

    ch = i.channel
    in_thread = isinstance(ch, discord.Thread) or getattr(ch, "type", None) in (
        discord.ChannelType.public_thread,
        discord.ChannelType.private_thread,
        discord.ChannelType.news_thread,
    )
    if not i.response.is_done():
        await i.response.defer(thinking=True, ephemeral=(create_new and not in_thread))

    reply_text, should_ping = await discord_hub.generate_ticket_reply(i.user.id, i.user.display_name, question)
    formatted = discord_ai._discord_format(reply_text)
    owner_id = config.DISCORD_TAG_USER
    ping_line = f"\n\n🔔 <@{owner_id}> — pinging the owner to assist <@{i.user.id}> with this!" if should_ping else ""

    if in_thread and not create_new:
        view = discord_hub.TicketThreadView(first_message=False)
        body = f"**<@{i.user.id}>:** {question[:300]}\n\n{formatted}{ping_line}"[:1950]
        await i.followup.send(
            body,
            view=view,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        return

    view = discord_hub.TicketThreadView(first_message=True)

    default_guild_id = 1493334704554774558
    if getattr(i, "guild_id", None) and int(i.guild_id) != default_guild_id:
        parent_id = int(i.channel_id)
    else:
        parent_id = int(getattr(config, "TICKETS_CHANNEL_ID", 0) or i.channel_id)
    topic = " ".join((question or "Support").split())[:45]
    th_name = f"🎫 {i.user.display_name}: {topic}"[:90]
    th_id = None
    c = i.client
    for th_type in (12, 11):  # 12 = PRIVATE_THREAD, 11 = PUBLIC_THREAD fallback
        try:
            payload = {"name": th_name, "type": th_type, "auto_archive_duration": 1440}
            if th_type == 12:
                payload["invitable"] = False
            res = await c.http.request(
                discord.http.Route("POST", "/channels/{channel_id}/threads", channel_id=parent_id),
                json=payload,
            )
            if res and res.get("id"):
                th_id = int(res["id"])
                break
        except Exception as e:
            print(f"ticket thread type={th_type} notice:", repr(e))

    if th_id:
        for uid_to_add in ({i.user.id, int(owner_id)} if (should_ping and str(owner_id).isdigit()) else {i.user.id}):
            try:
                await c.http.request(
                    discord.http.Route(
                        "PUT",
                        "/channels/{channel_id}/thread-members/{user_id}",
                        channel_id=th_id,
                        user_id=uid_to_add,
                    )
                )
            except Exception:
                pass
        dest = c.get_partial_messageable(th_id)
        msg_body = (
            f"🎫 **Ticket opened by <@{i.user.id}>**\n"
            f"**Question:** {question[:400]}\n\n"
            f"{formatted}{ping_line}"
        )[:1950]
        await dest.send(
            msg_body,
            view=view,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        await i.followup.send(f"🎫 Opened your private support ticket: <#{th_id}>", ephemeral=True)
    else:
        await i.followup.send(
            f"{formatted}{ping_line}"[:1950],
            view=view,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )


async def _handle_dm_button(i: discord.Interaction, cid: str):
    import db
    import dm_bot
    parts = cid.split(":")
    action = parts[1] if len(parts) > 1 else ""
    uid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    if action == "contacted":
        if uid:
            db.set_status(uid, "contacted", f"DM sent via DM bot by {i.user}")
        gname = (db.get_game_meta(uid) or {}).get("name") or f"Game {uid}"
        await i.response.send_message(f"Lead **{gname}** → contacted (synced to the website).", ephemeral=True)
    elif action == "again":
        kind = parts[3] if len(parts) > 3 else "opener"
        var = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else 0
        await i.response.defer()
        target = f"u:{uid}" if uid else ""
        m = await dm_bot.build_message(target, kind, "", variant=var + 1)
        dm_bot.log_dm(m["uid"], m["game"], m["owner"], m["kind"], m["text"], "dm-bot", str(i.user))
        await i.edit_original_response(embed=dm_bot.fmt(m), view=dm_bot.DMView(m))


async def _dispatch(bot, payload: dict, predeferred_type: int):
    c = bot.client
    t = payload.get("type")
    data = payload.get("data") or {}
    cid = data.get("custom_id", "")

    # Only dashy: panels/modals need guild roles (for Verified role assignment).
    if cid.startswith("dashy:"):
        await _ensure_guild(c, payload)

    i = discord.Interaction(data=payload, state=c._connection)
    if predeferred_type:
        i._cs_response = _AfterDefer(i, i.response, predeferred_type)

    spec = _defer_spec(payload)

    async def guard():   # if the handler is slow to answer, acknowledge for it before Discord's 3s cutoff
        if not spec:
            return
        await asyncio.sleep(max(0.05, ACK_DEADLINE - (asyncio.get_running_loop().time() - _t0[id(payload)])))
        if not i.response.is_done():
            try:
                dtype, eph = spec
                if dtype == 6:
                    await i.response.defer()
                else:
                    await i.response.defer(thinking=True, ephemeral=eph)
                i._cs_response = _AfterDefer(i, i.response, dtype)
            except Exception as e:
                print("guard defer notice:", repr(e))

    g = asyncio.create_task(guard())
    try:
        try:
            import shared
            if shared.enabled() and (i.response.is_done() or t in (2, 5)):
                await asyncio.to_thread(shared.pull)
        except Exception:
            pass

        if t in (2, 4):  # slash command / autocomplete
            await bot.tree._call(i)
        elif t == 3:     # buttons and select menus
            if cid.startswith("lead:"):
                await bot.on_interaction(i)
            elif cid.startswith("dm:"):
                await _handle_dm_button(i, cid)
            elif cid.startswith("agency:ticket:"):
                import discord_hub
                await discord_hub.handle_agency_ticket_action(i, cid)
            elif cid == "dashy:ask:open":
                m = discord.ui.Modal(title="Ask the Gemini AI Scout", custom_id="dashy:ask:modal")
                m.add_item(discord.ui.TextInput(
                    label="Question or Roblox game link",
                    custom_id="question",
                    style=discord.TextStyle.paragraph,
                    placeholder="Paste a Roblox game link or ask anything...",
                ))
                await i.response.send_modal(m)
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
            elif cid == "dashy:ask:modal":
                await answer_in_personal_thread(i, _modal_text(payload), [])
            elif cid == "dashy:ticket:modal":
                await open_or_reply_ticket(i, _modal_text(payload), create_new=True)
            elif cid == "dashy:ticket:reply_modal":
                await open_or_reply_ticket(i, _modal_text(payload), create_new=False)
            elif cid.startswith("agency:ticket:modal:"):
                import discord_hub
                kind = cid.split(":", 3)[3]
                vals = _modal_values(payload)
                await discord_hub.handle_agency_ticket_modal(i, kind, vals.get("field1", ""), vals.get("field2", ""))
            elif cid == "agency:ticket:reply_modal":
                vals = _modal_values(payload)
                txt = vals.get("reply") or _modal_text(payload)
                msg = f"💬 **Update from <@{i.user.id}>:**\n{txt[:1800]}"
                if i.response.is_done():
                    await i.followup.send(msg, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
                else:
                    await i.response.send_message(msg, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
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
_raw_session: aiohttp.ClientSession | None = None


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
    pre = int(request.headers.get("X-Discord-Predeferred") or 0)
    try:
        boot = asyncio.create_task(get_bot(payload.get("application_id")))
        done, _ = await asyncio.wait({boot}, timeout=ACK_DEADLINE)
        if not done and not pre:   # cold start: acknowledge now, finish the work after
            if _raw_session is None:
                _raw_session = aiohttp.ClientSession()
            pre = await _raw_defer(payload, _raw_session)
        bot = await boot
        await _dispatch(bot, payload, pre)
    except Exception as e:
        import traceback
        print("interaction error:", repr(e))
        traceback.print_exc()
    finally:
        _t0.pop(id(payload), None)
    return web.Response(status=202)


async def handle_cron_scan(request: web.Request):
    keys = [k for k in ((os.getenv("CRON_SECRET") or "").strip(), (os.getenv("N8N_KEY") or "").strip()) if k]
    auth_h = request.headers.get("Authorization", "")
    got = [request.query.get("key", ""), auth_h.removeprefix("Bearer "), request.headers.get("X-N8N-Key", "")]
    if not keys or not any(hmac.compare_digest(k.encode(), g.strip().encode()) for k in keys for g in got if g):
        return web.Response(status=401, text="unauthorized")

    bot = await get_bot()
    try:
        import shared
        if shared.enabled():
            await asyncio.to_thread(shared.pull)
    except Exception:
        pass

    from engine import run_scan, analyze, rbx
    import db
    import discord_hub
    import picker
    import pipeline

    # 1. Answer #ask-the-bot and DM messages FIRST so chat replies are never delayed by chart scanning.
    poll_res = None
    try:
        import discord_poll
        poll_res = await discord_poll.poll(rbx)
    except Exception as e:
        print("cron discord_poll error:", repr(e))

    # 2. Scan Roblox charts for new games (only if ?poll_only=1 wasn't passed).
    if request.query.get("poll_only") == "1":
        return web.json_response({"found": 0, "sent": 0, "poll": poll_res})

    import scan_share
    try:   # start the GitHub deep scan if GitHub's 6-hour schedule hasn't run it (safety net)
        print("deep scan:", await asyncio.to_thread(scan_share.maybe_dispatch_deep))
    except Exception as e:
        print("deep scan dispatch error:", e)
    won = await asyncio.to_thread(scan_share.claim_scan, 280)
    if won is False:   # an open browser's auto scan swept in the last ~5 min
        return web.json_response({"found": 0, "sent": 0, "poll": poll_res, "skipped": "scanned recently"})
    found = await run_scan(limit=4, only_new=True, fresh=True)
    sent = 0
    ch = bot.client.get_partial_messageable(int(config.SCOUT_CHANNEL_ID)) if config.SCOUT_CHANNEL_ID else None
    for r in found:
        uid = r["game"]["id"]
        deep_r = await analyze(uid, r["game"], deep=True)
        if deep_r:
            r.update(deep_r)
            if db.get_lead(uid):
                pipeline.save_intel(uid, deep_r)
        v_key = r.get("view_key")
        label = r.get("view") or "Alert"
        try:
            pick = picker.score(r["game"])
        except Exception:
            pick = None
        hot = pick and config.HOT_PICK_SCORE and pick["ai_score"] >= config.HOT_PICK_SCORE
        delivered = 0
        if hot:
            why = ", ".join(pick["why"][:2])
            delivered += await discord_hub.deliver(
                bot.client, "hot",
                f"⚡ **HOT PICK {pick['ai_score']}/100**\nThe AI rates this new game highly"
                f"{f' ({why})' if why else ''}. Reach the owner before other scouts do.",
                bot.build_embed(r), lambda uid=uid: bot.lead_view(uid)
            )
        if v_key:
            delivered += await discord_hub.deliver(
                bot.client, v_key,
                f"🚨 **NEW {label.upper()} ALERT!**\nA new game has just been added to **{label}**!",
                bot.build_embed(r), lambda uid=uid: bot.lead_view(uid)
            )
        if delivered == 0 and ch is not None:
            try:
                await ch.send(content=f"🚨 **NEW {label.upper()} ALERT!**", embed=bot.build_embed(r),
                              view=bot.lead_view(uid))
                delivered = 1
            except Exception as e:
                print("cron send error:", repr(e))
        sent += delivered

    try:
        import shared
        if shared.enabled():
            await asyncio.to_thread(shared.flush)
    except Exception:
        pass

    return web.json_response({"found": len(found), "sent": sent, "poll": poll_res})


async def register_commands():
    """Push slash commands to Discord (run once locally: python discord_http.py)."""
    bot = await get_bot()
    cmds = await bot.tree.sync()
    print(f"Registered {len(cmds)} slash commands for app {bot.client.application_id}")
    await bot.client.http.close()


if __name__ == "__main__":
    asyncio.run(register_commands())
