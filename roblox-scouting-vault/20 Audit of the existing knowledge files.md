---
tags: [scouting, audit]
updated: 2026-11-25
---
# Audit of the existing knowledge files

Logic and accuracy problems found in this repo's own scouting guides (checked 2026-11-25). Nothing has been changed in those files yet.

## High — things that can hurt deals or reputation
1. **Price ranges told to owners.** `knowledge/negotiation_psychology.md` (lines 37, 54) and the app's reply copilot `ai.py:469` and `ai.py:474` say "we've seen deals from $15k up to $500k+" / "Valuations range from $15k to $500k+". This:
   - has no source,
   - contradicts the playbook ("never name a price first") and `roblox_analytics.md` §12 ("never quote a valuation"),
   - anchors the owner high: small games actually trade for hundreds to low thousands (Atlas listings ~$100–170; Studio Scouts "$1,250 for 80%"). When a partner offers $2K, the scout looks like a liar.
2. **"Our partners" / "we" language** in the same file and `ai.py:471` ("our partner funds") implies the scout is part of the studios. The app's own positioning is *independent scout*. It's a contradiction an owner can catch.
3. **Promises the scout can't keep**: "Deals are done via standard legal contracts … funds wired directly via escrow/bank transfer", "competitive counter-offer", "life-changing payout", "price it as high as possible". The scout doesn't control any of these.
4. **Shopping other offers**: "share what range they offered, our partners can often provide a much higher counter-offer" — unbacked; encourages the owner to disclose for no guaranteed benefit.

## Medium — out of date
5. **RFY signals**: `SCOUTING_PLAYBOOK.md` §2 and `roblox_analytics.md` §4 describe the **7-day** QPTR-based ranking. Since **20 Aug 2026** RFY uses a 28-day view (D1, D2–7, D8–28 play days and playtime, play-through, first-play bounce, co-play, spend days, Robux per user). See [[04 Roblox discovery algorithm 2026]].
6. **DevEx**: `roblox_analytics.md` §6 says "about $0.0035". Standard rate is **$0.0038** since Sep 2025, with a higher US 18+ rate since Jun 2026.
7. **Unsourced thresholds**: `roblox_analytics.md` §4 "D1 from Home Recs ≥ 15% and HR ARPDAU ≥ 0.50 Robux" — no source given; Roblox publishes no such bar. Label it as a house rule or remove.

## Low — inconsistencies
8. `scouting_guide.md` says "No monetization = huge red flag"; `roblox_analytics.md` §6 says 0 public passes isn't a reason to reject. The second is right (dev products are invisible); the first should say "no monetization at all, confirmed by the owner".
9. `scouting_guide.md` auto-declines "Mount games" with no reason given. Fine as an org rule — label it so.
10. Golden Ratio minimums (150/80/40/20 per 1M) are a scout-guide rule of thumb; worth labelling as such and comparing within age bands.
11. Discord DM limits (~10/day, 3–5 min gaps) come from a scout guide, not Discord; Discord publishes no safe number.

## Checked and correct
- Golden Ratio example math (3,200 / 50 / 160 / 6).
- GameAnalytics retention benchmarks.
- Play-through falling during impression surges (Roblox confirms).
- Creator Rewards replacing Premium Payouts.

Related: [[19 Logic checks for scouts]].
