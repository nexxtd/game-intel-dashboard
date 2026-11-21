# Game Intel & Scouting Suite 🎯

מערכת מלאה לסנַייפינג וסקוטינג של משחקי רובלוקס: **אתר ווב מודרני בזמן אמת** (Web Dashboard) + **בוט דיסקורד אוטומטי** (Discord Bot).
המערכת סורקת את רובלוקס, מסננת לפי יחסי הזהב (Golden Ratio), בודקת AI עם גיבוי מלא, מוצאת פרטי קשר של המפתחים, ומייצרת סקריפטים מוכנים לפנייה (Outreach).

---

## 🚀 איך להפעיל (How to Run)

### אפשרות 1: להפעיל את אתר הווב (Dashboard)
האתר עובד מיד ללא צורך בבוט דיסקורד:
```powershell
.\.venv\Scripts\python web.py
```
פתח בדפדפן: **http://localhost:8080**

### אפשרות 2: להפעיל את בוט הדיסקורד + האתר ביחד
```powershell
.\.venv\Scripts\python bot.py
```
*(אם מוגדר `DISCORD_TOKEN` ב-`.env`, הבוט יעלה בדיסקורד ויריץ את אתר הווב במקביל!)*

---

## 🌐 מה יש באתר (Web Dashboard)?

1. **תצוגות סנייפר מהירות (Sniper Views):**
   - 💎 **Rare Finds:** משחקים נדירים (51+ CCU, עד 200,000 כניסות, יעילות 5.0 ומעלה)
   - 💪 **Stronger Games:** משחקים חזקים (300+ CCU, מתחת ל-1M כניסות, יעילות 1.0+)
   - 🌱 **Small Games:** משחקים קטנים בהתחלה (51–299 CCU, עד 250K כניסות)
   - 🎯 **Main Sniper:** סריקה רחבה (51+ CCU, מתחת ל-1M כניסות, יעילות 0.6+)
   - 🆕 **Brand New:** משחקים חדשים שנוצרו ב-45 הימים האחרונים עם 100+ שחקנים
   - 📈 **Rising Fast:** משחקים שקפצו ב-30%+ בכמות השחקנים
   - 🪙 **Mid-Size Gems:** משחקים יציבים (1M–10M כניסות עם 800+ CCU)
2. **Deep Scout מיידי:**
   - הדבק קישור למשחק או Place ID בתיבת החיפוש -> קבל מיד ניתוח מעמיק, יחס שחקנים, תמונת משחק, והערכת AI.
3. **פרטי קשר והעתקת סקריפטים בקליק:**
   - 💬 קישור לשרת דיסקורד (אם מופיע בעמוד המשחק/קבוצה)
   - 🏢 קישור לקבוצה (כדי להצטרף ולפנות למפתחים נוספים)
   - 🔎 וריאציות של שם המפתח לחיפוש בדיסקורד וב-X
   - 📨 כפתור **"Copy DM Script"** – מעתיק הודעת פתיחה מותאמת אישית עם מחמאה ספציפית למשחק!
   - 📊 כפתור **"Copy Stats Request"** – מעתיק את בקשת הסטטיסטיקות כשמפתח מגיב בחיוב.
4. **ניהול עסקאות סגורות (Closed Deals Tracker):**
   - רישום עסקאות שנסגרו: שם המשחק, סכום העסקה ($), העמלה שלך ($) והערות.
   - מעקב בזמן אמת אחרי מחזור העסקאות הכולל והעמלות.
5. **אימון ה-AI Scout:**
   - כפתורי 👍 ו-👎 ללימוד העדפות (נשמרים ב-SQLite ומשפרים את החלטות ה-AI).

---

## 🤖 פקודות בוט הדיסקורד (Slash Commands)

| פקודה | מה היא עושה |
|---|---|
| `/snipe <view>` | מציג את תוצאות הסנייפר (Rare, Strong, Small, Main, Fresh, Rising, Gems) |
| `/scout <game>` | ניתוח עמוק של משחק רובלוקס + פרטי קשר + כפתורי סקריפט |
| `/discover` | סורק את טבלאות רובלוקס עכשיו ומציג את המשחקים הטובים ביותר |
| `/closed_deal` | רישום עסקה שנסגרה + שידור אוטומטי לערוץ העסקאות |
| `/deals` | הצגת סיכום העסקאות הכספיות וההיסטוריה |
| `/leads [status]` | צפייה בלידים לפי סטטוס (`new`, `contacted`, `replied`, `interested`, `deal`, `bad`) |
| `/script <kind>` | קבלת סקריפט מוכן לפנייה, תגובה או פולו-אפ |
| `/teach <game> <verdict> <reason>` | אימון ה-AI על משחק מסוים |

---

## ⚙️ הגדרות (config.py / .env)

- `DISCORD_TOKEN` – טוקן בוט הדיסקורד
- `SCOUT_CHANNEL_ID` – מזהה ערוץ לשידורי סריקה אוטומטיים
- `DEALS_CHANNEL_ID` – מזהה ערוץ לשידור עסקאות שנסגרו
- `SCOUT_NAME` – השם שלך שמופיע בהודעת ה-DM
- `OPENROUTER_API_KEY` – מפתח OpenRouter למודלים חינמיים (כולל גיבוי רב-מודלים אוטומטי)
- מפתחות גיבוי לצ'אט ה-AI (WhatsApp/Discord): `GEMINI_API_KEY`, `GROQ_API_KEY`, `CEREBRAS_API_KEY`, `MISTRAL_API_KEY`, `GLM_API_KEY`. כשאחד מגיע למגבלה, עוברים מיד לבא בתור. אפשר כמה מפתחות לכל ספק: `GEMINI_API_KEY=k1,k2` או `GEMINI_API_KEY_2=k2`. סדר: `AI_ORDER=gemini,groq,cerebras,mistral,glm,openrouter`
- `WEB_PORT` – פורט אתר הווב (ברירת מחדל: 8080)
- `SCAN_INTERVAL_MIN` – מרווח סריקה אוטומטי בדקות (ברירת מחדל: 30)

## ☁️ Shared marks (Turso)

Contacted / skipped / queued marks are shared between the cloud site, your PC and the Claude AI
list through a free Turso database. Without it each site keeps its own marks (and Vercel forgets them).

1. turso.tech → create a database → copy its **URL** (`libsql://...`) and create a **database token**
   (Database → Generate token). Not the organization API token.
2. Put both in `.env` on your PC and in Vercel → Project → Settings → Environment Variables:
   `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`. Redeploy Vercel and restart the bot.
3. Once, on your PC, send your existing marks up: `.venv/Scripts/python.exe cloud_sync.py seed`

## 👥 Accounts for the whole team (up to 100+ people)

Everyone signs in with their own username and password. New people join with an **invite code**.
Every copy of the site shares accounts and work through Turso (set it up as above first; on Vercel it is required).

- **Shared pool with claims:** everyone sees the same new games. Once someone marks a game contacted
  (or logs the DM) it is theirs: it disappears for everyone else and only they (or an admin) can change it.
- **Private per person:** what you type about a game (where you DM the owner, notes, offer, other studios),
  your DM pacing, your scoreboard and your deals. Admins see the whole team's deals and scoreboard.
- **Admins only (detrix, nexxt):** Settings limits, views, alerts, the Discord DM bot, studio list,
  deleting leads/training, scans and retraining, the invite code and turning accounts off.

One-time setup, on the PC, with `TURSO_DATABASE_URL` / `TURSO_AUTH_TOKEN` in `.env`:

1. Send the team's existing work to Turso: `.venv/Scripts/python.exe shared.py seed` (and `cloud_sync.py seed` if you never did)
2. Give each admin a password (min 8 characters, asked twice, never shown):
   `.venv/Scripts/python.exe auth.py set-admin nexxt` and `.venv/Scripts/python.exe auth.py set-admin detrix`
3. Set the invite code: `.venv/Scripts/python.exe auth.py invite <code>` (or later in the app: Settings → Team access,
   which also gives you a ready-to-send invite link). An empty code closes sign-up.
4. Optional in Vercel: `SESSION_SECRET` (any long random text). Without it a secret is created once and kept in Turso.

`.venv/Scripts/python.exe auth.py users` lists everyone.

## Discord on Vercel (always on, no PC or Claude session)
`/api/discord/poll` reads new Discord messages with the bot's REST API and answers them with the AI scout
(`discord_poll.py`). It answers every message in #ask-the-bot (one thread per question, follow-ups in the thread
too) and DMs from `DISCORD_TAG_USER` + `DISCORD_ALLOWED`. The bot shows offline in Discord (that needs a live
connection Vercel can't hold) but answers within about a minute.

1. Vercel env: `DISCORD_TOKEN`, `DISCORD_TAG_USER`, optional `DISCORD_ALLOWED=id1,id2`, an AI key
   (`ANTHROPIC_API_KEY` or the free ones), `N8N_KEY` (16+ characters), Turso settings as before.
2. Something must call the URL every minute. Vercel Cron every minute needs the Pro plan (Hobby is once a day).
   Free alternative: cron-job.org, GET `https://<your-site>/api/discord/poll?key=<N8N_KEY>` every minute.
   (On Pro, add `"crons": [{"path": "/api/discord/poll", "schedule": "* * * * *"}]` to vercel.json and set `CRON_SECRET`.)
3. Stop any other copy answering (the Claude Code session watcher, `bot.py`) or messages get answered twice.

## Keep the Discord bot online
Buttons, slash commands and auto-scan posts only work while `bot.py` runs. When it stops (PC asleep or off, a
crash, a network drop that kills the process) the bot goes offline and old cards say "This interaction failed".
Run `python run_forever.py` instead of `python bot.py`: it restarts the bot whenever it exits.
Start it at boot so a reboot doesn't leave it off:
- **Windows:** Task Scheduler, trigger "At log on" (or "At startup"), action `python run_forever.py`, start in the
  project folder, tick "Run whether user is logged on or not", and in Power Options turn off sleep.
- **Linux server:** a systemd service with `Restart=always`, `ExecStart=/usr/bin/python3 /path/run_forever.py`.
- **Docker / Railway / Fly / any VPS:** `CMD ["python", "run_forever.py"]` with restart policy "always".
A laptop that sleeps is the usual cause: a small always-on server is the real fix.
