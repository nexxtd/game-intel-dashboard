# Dashy on WhatsApp (official Meta API + n8n): setup

What you get:

- **Chat with the AI scout on WhatsApp**, casually. "yo i have this game's analytics: <link>", then send the
  screenshots: each is saved to that game on the site (Analytics page, sorted by section). Then ask
  "what do you think?". Updates like "just dm'd the owner of <link>", "he replied <link>", "skip <link>",
  "closed the deal <link>" change the game on the site. Questions (anything with a ?) never change anything.
- **Say "good"** (or "this one's fire <link>"): the game is saved as good, the picker is retrained, and the
  full pack (stats, links, owner, contacts found, partner fit, your reason, all analytics screenshots) is
  sent to **your Discord DMs** from your bot (SNipe).
- **Breakout alerts every 10 minutes** and a **morning brief at 9:00**, on WhatsApp, even with your PC off.
- **Send to WhatsApp** button on every game in the app.

Everything uses official APIs only: Meta's WhatsApp Business Cloud API and Discord's bot API. Nothing
automates your personal WhatsApp or Discord account, logs into Roblox, or touches the RoScouts dashboard.

## 1. Meta (WhatsApp Business Cloud API)

1. https://developers.facebook.com → My Apps → Create App → "Connect with customers through WhatsApp"
   (or Other → Business) → name it Dashy.
2. WhatsApp → **API Setup**: note the test **From** number (the bot) and its **Phone number ID**.
   Add +972 52-388-1487 under **To** and confirm the code. Press Send message once to test.
3. Permanent token: business.facebook.com → Settings → Users → **System users** → Add (Admin) →
   Add assets → your app (full control) → **Generate token** for the app with `whatsapp_business_messaging`
   and `whatsapp_business_management`, expiry *Never*. It starts with `EAA`.
4. Template for messages after 24h of silence: WhatsApp Manager → **Message templates** → Create →
   category **Utility**, name `dashy_alert`, language **English**, body exactly `{{1}}` (sample: `Test alert`).
   Submit and wait for "Active" (minutes to a few hours).
   Meta only allows normal messages within 24 hours of your last message to the bot; after that the site
   uses this template automatically, flattened onto one line.
5. App settings → Basic: note the **App ID** and **App secret** (for the n8n trigger).

## 2. Vercel → Settings → Environment Variables (then Redeploy)

| Name | Value |
|---|---|
| `N8N_KEY` | from `.env` |
| `GEMINI_API_KEY` | from `.env` (free AI) |
| `WHATSAPP_ALLOWED` | `972523881487` |
| `WHATSAPP_TO` | `972523881487` |
| `WHATSAPP_USERS` | `972523881487:nexxt` |
| `WHATSAPP_BOT` | the test number, digits only |
| `WHATSAPP_TOKEN` | the permanent `EAA…` token |
| `WHATSAPP_PHONE_ID` | the Phone number ID |
| `WHATSAPP_TEMPLATE` | `dashy_alert` |
| `DISCORD_TOKEN` | from `.env` (the SNipe bot) |
| `DISCORD_TAG_USER` | from `.env` (your Discord ID, nexxt223) |
| `ANTHROPIC_API_KEY` | optional, paid: Claude Opus 5.5 instead of Gemini |

For Discord DMs: you and the SNipe bot must share a server, and Discord → Privacy must allow DMs from
that server's members.

## 3. n8n (n8n Cloud, or your own with a public HTTPS address)

1. Workflows → Import from file → `n8n/dashy-whatsapp.json` (stays on your PC, not in git).
2. Credentials:
   - **Dashy N8N key**: Header Auth, Name `X-N8N-Key`, Value = `N8N_KEY`.
   - **WhatsApp Cloud API token**: Header Auth, Name `Authorization`, Value `Bearer EAA…`.
   - **WhatsApp OAuth account** (trigger): App ID (Client ID) + App secret (Client Secret).
3. Activate. The trigger registers the webhook with Meta. WhatsApp the bot: `help`.

The 10-minute and 9:00 schedules just call the site with `send=1`; the site sends through Meta itself.

## 4. Test

- `GET /api/n8n/alerts?preview=1` with the `X-N8N-Key` header: shows alerts without sending or using them up.
- `GET /api/n8n/brief?user=nexxt&send=1`: sends the brief to your WhatsApp.
- WhatsApp: "yo check this <link>", then "good".

## Making it smarter

`learn: <rule>` adds a lesson used on every answer; `good`/`bad <link> <why>` grades a game and retrains the
picker; `lessons` lists them, `forget 3` removes one. Starting knowledge: `knowledge/roblox_analytics.md` and
`knowledge/scouting_guide.md`.
