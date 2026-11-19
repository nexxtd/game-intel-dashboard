# EGM scout cycle (Claude Code)

One scan cycle for the Claude AI picks list, using the Elephant-Goldfish Model
(github.com/google/elephant-goldfish-model). Run it once, or keep it going with `/loop 30m follow prompts/egm-scout.md`.

**Effort.** Read `egm/config.json` → `effort`. Switch it with `python egm_scout.py effort low|medium|high`.
Every goldfish subagent is started at that effort.

1. **Refresh** (removes old picks that went bad or that you handled):
   `python egm_scout.py refresh`
2. **Scan** (new games only; the ledger `egm/scanned.json` makes sure nothing is scanned twice):
   `python egm_scout.py scan`. If it reports `"review": 0`, skip to step 6.
3. **Elephant (you, with full context).** Read `egm/ELEPHANT_BRIEF.md` (the scout's own labels) and
   `egm/STANDARD.md`, then every card in `egm/work/batch.json` (name, description, numbers). For each card
   write `egm/work/drafts.json`: `{"<uid>": {"keep": bool, "concept": "one plain sentence, no numbers",
   "partner": "A / B", "reason": "why not, when keep is false"}}`. Every card needs an entry.
   The scout's labels beat the general guide. Reject IP, clones with nothing new, and the genres the brief lists.
4. **Goldfish (fresh subagents).** `python egm_scout.py packets`, then start one subagent per packet
   (`egm/work/goldfish_<lens>_<n>.json`), with `effort` set from the config, in parallel. Each one reads ONLY
   `egm/STANDARD.md` and its packet, judges through its lens, and writes
   `egm/work/goldfish_<lens>_<n>.verdict.json` = `{"verdicts": [{"uid", "ok", "reason"}]}`.
   Never give a goldfish the brief, the drafts' reasons, or this conversation.
5. **Apply:** `python egm_scout.py collect && python egm_scout.py apply`. A game is added only when the
   elephant kept it and every goldfish said ok. Rejections are recorded so they never come back.
6. **Save:** commit `claude_picks.json`, `egm/scanned.json` (and `egm/ELEPHANT_BRIEF.md` if it changed) with
   the message `Claude AI: EGM scan`, then `git fetch origin main && git merge --no-edit origin/main` and push to
   BOTH the working branch and `main` (`git push && git push origin HEAD:main`). The scout asked for every scan to
   go live on main. Report: removed, scanned, added (names), list size.

Hard rules: public Roblox endpoints only through `roblox_api.py` (it waits out 429s); never touch the
dashboard, Discord or Roblox accounts; never invent numbers.
