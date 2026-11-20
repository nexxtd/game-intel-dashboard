# Claude on Discord (via a Claude Code session)

A Claude Code session answers Discord as the SNipe bot. `watch.py` polls the server channels and the
bot's DMs every ~2s and exits with the new messages (in channels: @mentions or replies to the bot; in
DMs: every message). The session writes the answer and posts it with
`echo "answer" | python3 reply.py <channel_id> <message_id>`, then starts `watch.py` again.

The bot token is never in code: the session's network proxy adds it to requests to discord.com.
Replies never ping anyone (`allowed_mentions` is empty). Only runs while the session is alive.

## How to answer
For analytics, game checks and "is this worth submitting" questions, answer from the project's own
training material, not general knowledge: `knowledge/roblox_analytics.md`, `knowledge/scouting_guide.md`,
`SCOUTING_PLAYBOOK.md`, the lessons in Turso `ai_lessons`, and the team's graded games / XGBoost picker.
Use its benchmarks (golden ratio, D1 median 10.3% / top 15%+, Home Recs D1 >= 15%, HR ARPDAU >= 0.50),
its auto-decline rules and partner fits, and end with **Submit / Maybe (need X) / Skip** plus reasons.
Never invent numbers; ask for the missing screenshots.

## Model routing
Easy messages (greetings, finding a game link, quick facts: no stats to read or judge) are answered by
Sonnet 5.5; anything with analytics, screenshots, game judging or partner/deal advice stays on the main model.
The same rule is in the app (`wa_scout._is_easy`, model `EASY_MODEL`, default `claude-sonnet-5-5`).

## Threads
In #ask-the-bot every question gets its own thread (`reply.py` creates it from the question and answers
inside). `watch.py` also watches the active threads under that channel, so follow-ups in a thread are answered.

## Running on Vercel instead (no session needed)
`discord_poll.py` + `/api/discord/poll` do the same job from the site. See the repo README, "Discord on Vercel".
