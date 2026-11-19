# Claude on Discord (via a Claude Code session)

A Claude Code session answers Discord as the SNipe bot. `watch.py` polls the server channels and the
bot's DMs every ~2s and exits with the new messages (in channels: @mentions or replies to the bot; in
DMs: every message). The session writes the answer and posts it with
`echo "answer" | python3 reply.py <channel_id> <message_id>`, then starts `watch.py` again.

The bot token is never in code: the session's network proxy adds it to requests to discord.com.
Replies never ping anyone (`allowed_mentions` is empty). Only runs while the session is alive.
