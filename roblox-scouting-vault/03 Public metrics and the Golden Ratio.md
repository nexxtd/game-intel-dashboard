---
tags: [scouting, metrics]
---
# Public metrics and the Golden Ratio

## What anyone can see (no login)
- **Playing now (CCU)**, total **visits**, **favorites**
- **Likes / dislikes** → like ratio
- **Created** and **last updated** dates
- Genre, max players, game passes and their prices
- Owner (user or group) and the group's other games
- Badges (and how many players earned each: a rough funnel)

What you **can't** see publicly: revenue, retention, DAU, playtime, traffic sources, demographics. Those come from the owner ([[05 Analytics pack and benchmarks]]).

## The Golden Ratio: CCU per 1M visits
`ratio = CCU / (visits / 1,000,000)`

Examples from a scout guide:
| Game | CCU | Visits | Ratio | Read |
|---|---|---|---|---|
| Good new | 800 | 250K | 3,200 | New and growing fast |
| Bad new | 150 | 3M | 50 | Slowing down |
| Good old | 4,000 | 25M | 160 | Stable long-term game |
| Bad old | 300 | 50M | 6 | Past its prime |

Rough minimums by size: 150/1M under 1M visits · 80/1M up to 10M · 40/1M up to 100M · 20/1M beyond.

> [!warning] Ratio caveats
> - Bigger and older games always have lower ratios. Compare within an age/size band, never across.
> - CCU moves by hour and weekday. One reading can be 3× off. Use a 24h peak or the same hour each day.
> - A tiny game (e.g. 40 CCU / 10K visits = 4,000) has a huge ratio and still may not be worth a partner's time.
> - Botted CCU inflates the ratio. See [[06 Sanity checks and fraud detection]].
> - These thresholds are a scout-guide rule of thumb, not a Roblox or partner standard.

## Other public signals
- **Like ratio**: under ~80% is a warning; 90%+ is strong. Few votes = noisy.
- **Favorites / visits**: a quick loyalty proxy; compare with games of the same genre.
- **Update cadence**: tags like [UPD], [NEW], [W2] in titles mean active development. Months without updates can mean the owner has given up (or wants to sell).
- **Game passes**: zero public passes is *not* proof of no revenue; many games earn from developer products, which the public API doesn't list.
- **Badge funnel**: % of players earning "Welcome" vs a mid-game badge hints at onboarding drop-off.

Related: [[19 Logic checks for scouts]], [[02 Finding games]].
