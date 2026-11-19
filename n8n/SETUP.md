# Dashy on WhatsApp (n8n): setup

What you get:

- **Chat with the AI scout on WhatsApp.** Send a game link (or several) and ask anything. Send analytics
  screenshots: send all of them first, then ask your question, and it reads them together.
  Teach it with `learn: <rule>`, grade games with `good <link> <why>` / `bad <link> <why>`,
  see what it knows with `lessons`, remove one with `forget 3`, list commands with `help`.
- **Breakout alerts every 10 minutes**, even when your PC is off. The site checks live player counts on
  Roblox's public API. When Roblox rate-limits it, it waits and continues on the next run.
- **Morning brief at 9:00**: DMs left, follow-ups due, best games with a contact found.

Nothing here sends Discord DMs, logs into Roblox or touches the RoScouts dashboard. It reads public data
and messages only you.

## 1. Server settings (Vercel, and `.env` on the PC)

In Vercel → Project → Settings → Environment Variables, add these (the PC's `.env` already has the
first three), then redeploy:

| Name | Value |
|---|---|
| `N8N_KEY` | copy it from `.env` (a long random password n8n uses to call the site) |
| `WHATSAPP_ALLOWED` | `972523881487` (only this number may talk to the AI; add more with commas) |
| `WHATSAPP_TO` | `972523881487` |
| `GEMINI_API_KEY` | **free**, from https://aistudio.google.com → Get API key. This is what answers you by default. |
| `ANTHROPIC_API_KEY` | optional, paid (console.anthropic.com). If set, the scout uses Claude Opus 5.5 instead (smarter, a few cents per question) and falls back to Gemini if Claude fails. |

| `WHATSAPP_USERS` | `972523881487:nexxt` (which site account each WhatsApp number acts as; comma-separate more) |
| `WHATSAPP_BOT` | the bot's WhatsApp number from Meta (step 3). The app's **Send to WhatsApp** button opens a chat with it. |
| `CALLMEBOT_KEY` | optional (step 4): with it, **Send to WhatsApp** sends the game straight to your phone instead |

Talk to it normally: "yo i have this game's analytics: <link>", then send the screenshots. Each one is
filed under that game on the site (Analytics page, sorted by section); then ask "what do you think?".
"just dm'd the owner of <link>", "he replied <link>", "skip <link>", "closed the deal <link>" update the
game on the site. Questions (anything with a ?) never change a status.

Order the AI is tried in: Claude (if a key is set), then Gemini (free), then OpenRouter's free models
(`OPENROUTER_API_KEY`, already set; it has a small daily limit).

`TURSO_DATABASE_URL` / `TURSO_AUTH_TOKEN` must stay set: lessons, chat memory and alert history are kept in Turso.

## 2. n8n

Use n8n Cloud (easiest, it already has a public HTTPS address, which WhatsApp needs) or your own n8n
with a public HTTPS URL.

1. Workflows → Import from file → `n8n/dashy-whatsapp.json` (this file stays on your PC, not in git).
2. Create the credentials the nodes ask for:
   - **Dashy N8N key**: type *Header Auth*, Name `X-N8N-Key`, Value = your `N8N_KEY`.
   - **WhatsApp Cloud API token**: type *Header Auth*, Name `Authorization`, Value `Bearer <your WhatsApp access token>`.
   - **WhatsApp OAuth account** (for the trigger): your Meta app's Client ID and Client Secret.

## 3. WhatsApp (Meta's official WhatsApp Business Cloud API, free to start)

1. https://developers.facebook.com → My Apps → Create app → type *Business* → add the **WhatsApp** product.
2. In WhatsApp → API Setup you get a free **test number**. Add `+972 52-388-1487` as a recipient and confirm the code.
   This test number is the bot: you message it, it answers.
3. Create a permanent token: Business Settings → System users → add one → Generate token with
   `whatsapp_business_messaging` and `whatsapp_business_management`. Put it in the *WhatsApp Cloud API token* credential.
4. Activate the workflow. The *WhatsApp message in* trigger registers its webhook with Meta by itself.
5. Send the test number "help" from your phone.

Use the official API only. Tools that drive WhatsApp Web on your personal number break WhatsApp's terms
and can get the number banned.

## 4. Alerts and brief (CallMeBot, free)

Meta only lets a business number message you first with pre-approved templates, so the scheduled
messages go through CallMeBot, a free service that sends WhatsApp messages to your own number:

1. Open https://www.callmebot.com/blog/free-api-whatsapp-messages/ , save the WhatsApp number shown there
   (it changes from time to time), and send it: `I allow callmebot to send me messages`
2. It replies with your API key. Put it in the **Send to my WhatsApp** node in place of `PUT_YOUR_CALLMEBOT_KEY_HERE`.

(If you'd rather use only Meta: make a *utility* template in WhatsApp Manager and change that node to send it.)

## 5. Test

- n8n → *Check breakouts* → Execute node: you should get `{"count": ..., "text": ...}`.
- *Morning brief* → Execute node, then *Send to my WhatsApp* → you get the brief on your phone.
- WhatsApp the bot a game link with "is this worth submitting?".

## Making it smarter over time

It can't retrain Claude itself; it learns the way a new scout does, from you:
- `learn: ...` rules are kept forever and used on every answer.
- `good <link> why` / `bad <link> why` saves the call as a lesson, labels the game for the picker model
  and retrains it right away (the same model behind the site's AI scores).
- When it gets something wrong, tell it why with `learn:`. After a few dozen lessons and graded games it
  will judge games much more like you do.
- The analytics knowledge it starts with is in `knowledge/roblox_analytics.md` and `knowledge/scouting_guide.md`.
