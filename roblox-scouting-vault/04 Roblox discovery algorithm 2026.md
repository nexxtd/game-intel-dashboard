---
tags: [scouting, roblox, algorithm]
updated: 2026-11-25
---
# Roblox discovery algorithm (2026)

Studios buy games they can push through Roblox's Home "Recommended For You" (RFY) feed. Knowing how RFY ranks games tells you which games will keep growing.

## The big 2026 change
- **15 Jun 2026** (Roblox newsroom): RFY moves from a **7-day view to a 28-day view** that measures long-term retention. The old single QPTR signal is split into play-through, session quality and spend signals.
- **20 Aug 2026** (DevForum): the update went live for all players. Roblox: most games see little change; games strong in **both** retention and monetization are best placed to earn more impressions. Games strong in only one still get impressions.

> [!important] Older notes are out of date
> Anything that says RFY ranks on "7-day playtime / 7-day play days / 7-day Robux" describes the pre-August-2026 system. See [[20 Audit of the existing knowledge files]].

## How it works (Creator Docs)
1. **Retrieval**: picks a subset of games a user might like, based on engagement, retention and monetization.
2. **Ranking**: orders them per user.

**Only RFY-acquired users count** in ranking. Players from ads, search, friends, social links, charts or curation don't feed the ranking signals — but they can *accelerate consideration*. Even a few players can get a game into the test pool. Roblox then runs "explore and expand" phases: a good new cohort earns more impressions.

## Signals (per-user averages, not totals)
**Most important**
- Play-through rate (plays after seeing the tile in RFY)
- First-play bounce rate (negative): <60s and 61–180s segments
- Play days per user: Day 1, Day 2–7, Day 8–28
- Playtime per user: same windows, **capped at 60 min per user per game per day**

**Important**
- Intentional co-play days per user (with friends: joins, invites, private servers)
- Qualified play sessions per user (filters accidental clicks and quick bounces; no public numeric threshold)
- Spend days per user
- Robux spent per user

Because signals are averages, Roblox says small games with engaged players are not disadvantaged.

## What hurts discovery
- Default thumbnail only → not eligible for Home recommendations
- Titles/thumbnails promising Robux or giveaways → not prioritized
- Metadata that doesn't match gameplay
- **Place files and metadata that closely resemble existing games** → no longer prioritized (bad news for bare clones; see [[07 Auto-decline rules]])
- Irrelevant keywords
- Low retention (monetization alone won't save it)
- "Quality reduced exposure" reclassification (banner in Creator Dashboard; appealable)
- A temporary drop in play-through rate when impressions surge is **normal**

Impressions also move with things the dev can't control: Roblox algorithm changes, seasonality (Saturday peaks), and competing games getting better.

## What this means for scouts
- Ask for the **Home Recommendations** tab in analytics: that's the traffic a buyer expects to keep.
- D8–28 retention now matters. A game with great D1 and nothing after will fade.
- Clones are now structurally disadvantaged. Originality is worth more than before.
- A game strong in retention but weak in monetization is a classic growth-partner fit (see [[08 Partners and matching]]).
- Heavy ad traffic doesn't feed RFY ranking. See [[06 Sanity checks and fraud detection#Ad-driven growth]].

Related: [[05 Analytics pack and benchmarks]], [[15 Platform changes 2026]].
