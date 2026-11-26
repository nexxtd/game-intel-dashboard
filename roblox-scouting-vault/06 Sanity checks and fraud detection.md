---
tags: [scouting, analytics, fraud]
---
# Sanity checks and fraud detection

Numbers in a game's analytics are linked. If they don't agree, something is wrong: a wrong filter, a cropped range, bots, or an edited screenshot.

## Math that must add up
1. **ARPDAU × DAU ≈ daily revenue.**
2. **ARPPU × payers ≈ daily revenue.**
3. **Payers ÷ DAU ≈ shown conversion.**
4. **Average CCU ≈ DAU × playtime-per-DAU (min) ÷ 1,440** (Little's law: people in the system = arrival rate × time spent).
   - Example: 20,000 DAU × 15 min ÷ 1,440 ≈ **208 average CCU**. Rule of thumb (not a Roblox figure): peak is often ~1.5–3× average, so a peak of 300–600 is plausible; a peak of 5,000 is not.
   - Turned around: public CCU of 1,000 with a claimed 12 min playtime implies ~120,000 DAU. If they say 8,000 DAU, one number is false.
5. **Peak CCU is always far below DAU.** A peak near DAU is impossible.
6. **Daily visits ≈ DAU × sessions per user** (usually 1–2). Visits growing much faster than DAU = rejoin loops or bots.
7. **Golden Ratio arithmetic**: recompute it yourself from public numbers.
8. **Public CCU now** should fit the screenshot's recent CCU curve at the same hour.
9. **Date range** covers the last 30 days and isn't cherry-picked around a spike.
10. **Robux → USD** uses *earned* Robux and the current DevEx rate, not the price players paid ([[11 Deals, money and valuation]]).

## Botted traffic
Signs:
- High CCU with very short sessions (1–3 min average) and near-zero D1
- Odd country mix + low playtime
- CCU flat to the minute around the clock (real games follow time zones)
- Full, old servers that never empty (bots sit in servers; server lists sort by player count)
- Likes or favorites jumping in steps
- Visits soaring while the like count barely moves

Roblox has been improving bot detection (Hyperion, Ban API, alt detection), and has publicly addressed botted followers, favorites and stats. Still assume it happens.

## Ad-driven growth
- Sponsored/ads traffic stops when the budget stops.
- Since 2026, **ad-acquired players don't count toward RFY ranking** — growth bought with ads doesn't prove the algorithm likes the game ([[04 Roblox discovery algorithm 2026]]).
- One developer (Aug 2026, anecdote) reported that turning ads off raised average playtime and D1 sharply — ad traffic can drag the averages down.
- Ask for acquisition by source. If most traffic is "Sponsored", say so in the submission.

## Viral spikes
A YouTuber/TikTok video gives a one-off spike. Check what happened 7 and 14 days later. A spike with no retention behind it is not a lead.

## Edited or misleading screenshots
- Fonts, alignment, cropped axes or missing date pickers that look off
- Filter not set to "All"
- 7-day rolling chosen to hide a drop
- Different screenshots disagree on the same number
→ Ask for the analytics role. Never "fix" or round numbers for the owner.

## Ownership checks
- Is the person you're talking to the **group owner** or the game's creator? Check the game page and group.
- Co-owners and revenue splits? Who can actually sign?

Related: [[19 Logic checks for scouts]], [[12 Scams and safety]].
