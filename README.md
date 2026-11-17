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
- `WEB_PORT` – פורט אתר הווב (ברירת מחדל: 8080)
- `SCAN_INTERVAL_MIN` – מרווח סריקה אוטומטי בדקות (ברירת מחדל: 30)

## ☁️ Logins on Vercel (Turso)

Vercel throws away `scout.db` whenever the app restarts or redeploys, so accounts made on the
cloud site disappear. To keep them, accounts and sessions go to a free Turso database:

1. Vercel dashboard → your project → **Storage** (or **Integrations**) → add **Turso** and connect it.
   That adds `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` to the project.
   (Or create a DB at turso.tech and add those two environment variables yourself.)
2. Add `SESSION_SECRET` (any long random string) in Project → Settings → Environment Variables.
3. Redeploy, then **Sign up** again on the cloud site. Old cloud accounts were already wiped.

Only the `users` and `sessions` tables use Turso. Without these variables, everything stays in
`scout.db` like before (the local bot doesn't need them).
