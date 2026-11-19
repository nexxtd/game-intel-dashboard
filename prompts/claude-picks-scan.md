You are the scouting lead for my RoScouts Roblox scouting tool (this project folder). Your job: scan
Roblox's PUBLIC API for the best games to submit to RoScouts partners, using my training data, and
write the result to `claude_picks.json` (the site's "Claude AI" page reads it). Use several subagents
working in parallel, as described below.

## 1. Study first (you, before any subagent)

Read these and build a short scoring brief (max ~60 lines) that every subagent will get:
- `knowledge/scouting_guide.md`: golden ratio, auto-decline rules, partner profiles
- `knowledge/roblox_analytics.md`: metrics, benchmarks, red flags
- `SCOUTING_PLAYBOOK.md`: what each of the 7 partners buys
- `config.py` and the `settings` table in `scout.db` (keys `cfg:*`): my current limits (MIN_CCU, MIN/MAX_VISITS, blocked words)
- My training data in `scout.db` (open read-only with Python `sqlite3`, `file:scout.db?mode=ro`):
  - `picker_labels`: games I marked good (+1) or bad (-1), with `game_json` and reason `tags`
  - `feedback`: my older 👍/👎 verdicts with reasons
  - `leads` with status `bad`/`contacted`/`deal`: what I rejected or chose
- My WhatsApp lessons: table `ai_lessons` in Turso (use `cloud_db.connect()` from this project with
  `.env` loaded; if it fails, skip it)
- The current `claude_picks.json` (its `method` notes say how the last list was built; keep that style)

Work out the patterns in MY labels: which genres, sizes, ratios, like ratios and title words I call good or
bad. My labels beat the general guide when they disagree.

## 2. Hard rules (give these to every subagent word for word)

- Public Roblox endpoints only, no login, no cookies (games.roblox.com, apis.roblox.com, thumbnails,
  groups/users public info). Reuse `roblox_api.py` (`Roblox().discover()`, `.games()`, `.votes()`,
  `.gamepasses()`) instead of writing new HTTP code: it already waits out rate limits correctly.
- If Roblox returns 429, WAIT the full time it asks (Retry-After) before trying again. Never hammer it,
  never run more than ~20 requests a second in total across all agents.
- Never touch the RoScouts dashboard, never send Discord messages, never log into Roblox.
- Skip anything already handled: `leads` with status contacted/replied/interested/deal/bad, the
  `dismissed` table, and games marked contacted/skipped in Turso's `scout_marks`.
- Never invent numbers. Every number in a pick comes from an API response made during this run.

## 3. Subagents

1. **Discovery (1 agent):** collect candidate universe IDs from `Roblox().discover(force=True)`, the
   `watchlist` table (status watching/breakout), and new games (created in the last ~60 days) from the
   discovery sorts. Target 2,000+ candidates. Return the ID list.
2. **Enrichment (3-4 agents, split the IDs evenly):** for each batch fetch live CCU, visits, created,
   updated, favorites, votes (like ratio), gamepass count, creator; compute CCU per 1M visits, age in days,
   and growth vs the oldest snapshot in `scout.db` from ~3 days ago (`snapshots` table). Return compact JSON rows.
3. **Judging (2-3 agents, split the enriched rows):** apply the scoring brief. Drop everything that fails
   a hard rule (visit window, CCU floor, dead ratio, not updated in 30 days, uncopylocked/IP/blocked words,
   clone kits I label bad). Read the name and description of each survivor and judge originality like I do.
   Assign tier A (top picks), B (backups) or C (early gems: small new games, e.g. 40+ CCU, 5K-100K visits,
   1,500+ CCU per 1M, 80%+ likes), the best partner(s), and a one-line `why` with the real numbers.
   Also run the project's picker model for an `ai` score: `import picker; picker.ensure_trained(); picker.score(game)["ai_score"]`.
4. **You:** merge, remove duplicates, rank (tier, then your judgment), and sanity-check 10 random picks
   against the live API yourself before saving.

Quality over quantity: stop at the games that genuinely pass (the last list had 170). Don't pad.

## 4. Output

Overwrite `claude_picks.json` with exactly this shape (the site depends on it):

```json
{
  "generated": <unix seconds>,
  "method": ["5-8 plain-English lines: data used, filters, what you removed and why, counts per tier"],
  "picks": [
    {"rank": 1, "uid": 0, "place_id": 0, "name": "", "creator": "", "ccu": 0, "visits": 0,
     "per_m": 0, "like": 0.0, "g3": 0.0, "ai": 0, "tier": "A", "partner": "Misfits / Increates",
     "why": "", "age": 0, "nite": false}
  ]
}
```

`per_m` = CCU per 1M visits (integer), `like` = like ratio 0-1, `g3` = growth vs 3 days ago as a fraction
(0.76 = +76%), `age` = days since created, `nite` = true for tier C early gems.

## 5. Save it

Validate the file with `python -c "import json; json.load(open('claude_picks.json'))"`, then in ONE command
`git add claude_picks.json && git commit -m "Claude AI: refresh picks" && git push`. Stage only that file
and never leave anything staged. Do not add `scout.db` (it lives in Turso now).

Finish with a short report: candidates scanned, how many passed per tier, the top 10 with one line each,
and any Roblox rate-limit waits that slowed the run.
