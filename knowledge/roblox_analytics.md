# Roblox analytics: what every number means and what good looks like

Knowledge base for the Dashy AI scout. Read together with `scouting_guide.md` (golden ratio, auto-decline
rules, partner profiles) and `SCOUTING_PLAYBOOK.md`. Where a number below is a benchmark, its source is
named. When you are not sure a figure is current, say so instead of guessing.

## 0. How to work

1. Identify what you are looking at: which analytics page, which date range, daily or 7-day view,
   which filter (all users, a source, a platform). A 7-day rolling chart hides spikes; RoScouts asks
   for **daily** views for exactly that reason.
2. Read the numbers, then check they agree with each other (section 9). Numbers that don't add up mean a
   wrong filter, a cropped screenshot, or an edited one.
3. Compare with benchmarks (section 8) and with the game's own trend, not with famous hits.
4. Give a verdict: **Submit**, **Maybe (need X)** or **Skip**, with the 2-4 reasons that decided it,
   which partners fit and why, and the exact screenshots or questions still missing.
5. Never invent numbers you can't see. If a screenshot is unreadable or a page is missing, ask for it.

## 1. The full analytics pack RoScouts asks owners for

- **Overview benchmarks, daily view, full page** (including the benchmark snapshots under the charts)
- **Acquisition**: overall and **Home Recommendations**, full page
- **Hourly revenue**
- **Retention**, full page
- **Creator Rewards** (formerly Premium Payouts)
- **Demographics**

An incomplete pack gets ignored by partners. Adding the scout to the game's **analytics role** (a group
role or collaborator with analytics access) is better than screenshots: it can't be cropped or edited.

## 2. Overview / dashboard metrics

| Metric | What it is | How to read it |
|---|---|---|
| **DAU** (daily active users) | Unique users who played that day | The base for everything. Look at the trend over 30-90 days, not one day. |
| **MAU** | Unique users in the last 30 days | DAU / MAU = **stickiness**. Around 10% is ordinary; 20%+ means people come back often. |
| **Concurrent users (CCU)** | Players in the game at one moment; the peak is usually shown | Public too (the "playing" count). Peak CCU vs average CCU shows how spiky the day is. |
| **New users** | First-time players that day | Rising new users with flat DAU = poor retention (a leaky bucket). |
| **Returning users** | Played before | A healthy game has a solid returning base, not only new traffic. |
| **Average session time** | Length of one play session | Very short sessions (1-3 min) with high CCU can mean bad onboarding or low-quality/bot traffic. |
| **Playtime per DAU** (average daily playtime) | Total minutes played / DAU | One of the home-feed signals. Higher is better; compare with the Benchmarks page. |
| **D1 / D7 / D30 retention** | % of new users who came back 1, 7, 30 days after their first day | See section 5. |
| **Payer conversion** | Paying users / DAU | See section 6. |
| **ARPPU** | Revenue / paying users | How much a payer spends. |
| **ARPDAU** | Revenue / DAU | Revenue power per player, comparable across game sizes. |
| **Revenue (Robux)** | Robux earned from passes, developer products, subscriptions, ads, rewards | Look at the daily trend and the split by source. |

## 3. Benchmarks page

Roblox compares the game with **similar experiences** (similar genre and size) and shows where each
metric sits (for example below / around / above the typical range, or percentile bands). Partners read
this first because it removes the "is 12% D1 good?" question.

- "Above similar experiences" on D1, playtime and ARPDAU together is a strong submit signal.
- Strong engagement but weak monetization = a monetization-fix opportunity (Indigo, Increates).
- Strong retention but weak QPTR/impressions = a thumbnail/creative opportunity (Creator Exchange).
- Everything below the benchmark = skip unless the game is days old and still climbing.

## 4. Acquisition

| Metric | What it is | How to read it |
|---|---|---|
| **Impressions** | Times the game's tile was shown to a user | Discovery volume. Rising impressions = Roblox is pushing the game. |
| **Plays / visits** | Times users joined | Public visit count is cumulative. |
| **QPTR** (qualified play-through rate) | Share of impressions that turn into a qualified play (a real session, not an instant leave) | The click-through quality of icon + thumbnails + title. **QPTR naturally falls as impressions grow** (Roblox staff confirmed), so a falling QPTR during a growth spike is normal. Low QPTR with flat impressions = weak icon/thumbnail. |
| **Sources** | Home recommendations, search, sponsored/ads, friends and social, off-platform links, sorts/charts, teleports, notifications | Which one drives the game matters more than the total. |

**Home Recommendations** is the most important source: that's Roblox's algorithm deciding the game
deserves traffic, and it is what buyers expect to keep and grow. Roblox's recommendation ranking uses
signals from players who arrived through recommendations: QPTR, 7-day playtime per user, 7-day play days
per user, 7-day spend days per user, 7-day Robux per user, and 7-day co-play (playing with friends).
RoScouts' own bar for HR traffic: **D1 retention from Home Recs >= 15%** and **HR ARPDAU >= 0.50 Robux**.

Warning signs: traffic mostly **sponsored/ads** (stops when the ad budget stops), one huge off-platform
spike (a YouTuber/TikTok video) with nothing after, or search-only traffic for a copied name.

## 5. Retention

Cohort retention: of the users who first played on day X, the % who played again on day X+1 (D1),
X+7 (D7), X+30 (D30). Read it by cohort over several weeks; one cohort can be noise.

Benchmarks (GameAnalytics, 500+ Roblox games, Aug 2025 to Jul 2026):

| | Median game | Top 1% |
|---|---|---|
| D1 | 10.3% | 22.2% |
| D7 | 1.6% | 9.1% |
| D30 | 0.5% | 4.7% |

- D1 15%+ is clearly above average, 20%+ is top tier. The often-quoted "20% good / 40% excellent"
  comes from small samples of hits and is inflated.
- D7 / D1 ratio shows depth: a game with 20% D1 but 1% D7 has a fun first session and nothing to come
  back for (needs progression/live-ops).
- Retention by source: Home Recs retention is what partners care about; friend/social traffic retains
  better than ads.
- Retention that rises on new cohorts after an update = the team can improve the game (good sign).

## 6. Monetization

| Metric | Formula / meaning |
|---|---|
| Revenue | Robux from game passes, developer products, subscriptions, immersive ads, plus Creator Rewards |
| Paying users | Users who spent anything that day |
| Payer conversion | Paying users / DAU. Low single-digit % is common; compare with Benchmarks. |
| ARPPU | Revenue / paying users |
| ARPDAU | Revenue / DAU (= conversion x ARPPU) |
| Hourly revenue | Revenue by hour: shows whether money is steady or a few spikes (sales, whales, events) |

Reading it:
- Revenue spread across many products and hours = healthy. One product or a few big purchases = fragile
  (whales). Ask for the top products list.
- Many strong games earn mainly from **developer products** (consumables) that the public API doesn't show;
  0 public game passes is not a reason to reject a healthy game.
- No monetization at all on a game with good retention = an opportunity for growth partners, but say so.
- Robux to USD: creators cash out through DevEx at a fixed rate per Robux (it has been about $0.0035 and
  Roblox has adjusted it; check the current rate before converting). Platform fees mean a sale's Robux
  price is not what the creator keeps (creators typically keep about 70% of a game pass or developer product price).

## 7. Creator Rewards (formerly Premium Payouts) and other pages

- **Creator Rewards** replaced Engagement-Based / Premium Payouts in 2025. It pays creators for engagement
  from users who spend on Roblox (daily engagement rewards) and for bringing new or returning users to
  Roblox through the game's own links (audience expansion rewards). It is extra income on top of sales;
  high rewards relative to sales means a highly engaging game with under-built monetization.
- **Demographics**: age bands, gender, platform (phone, tablet, desktop, console, VR), country and language.
  Mostly phone is normal. Matters for partners: a younger audience limits some monetization and ad
  options; a big share of 13+ and 17+ widens them. Strange country mixes with low playtime can mean bots.
- **Performance**: crash rate, memory, server health, join success. High crash/leave rates kill
  retention; a fixable technical problem is an opportunity, not always a reason to skip.
- **Engagement**: sessions per user, session length distribution, play days per user.
- **Funnels / custom events / economy**: only present if the dev instrumented them; a sign of a serious team.

## 8. Public data you can always check (no login)

- CCU (playing now), total visits, favorites, likes/dislikes (like ratio), created and last-updated dates,
  genre, game passes, owner (user or group) and the group's other games.
- **Golden ratio**: CCU per 1M visits (see `scouting_guide.md` for minimums by size). Young games with a
  high ratio are the best early finds.
- Like ratio under ~80% is a warning; 90%+ is strong.
- Last update: within two weeks = active team. Months without updates = owner may want to sell (or has given up).
- Update tags in titles ([UPD], [NEW], [W2]) mean active development.

## 9. Sanity checks on screenshots

- ARPDAU x DAU should be close to daily revenue; ARPPU x payers should equal revenue; payers / DAU
  should equal the conversion shown. Big mismatches = wrong filter or edited numbers.
- CCU vs DAU: peak CCU is usually a small fraction of DAU. A peak CCU near DAU is impossible.
- The public CCU right now should look plausible against the screenshot's recent CCU chart.
- Check the date range covers the last 30 days and isn't cherry-picked around a spike.
- Fonts, alignment and cropped axes that look off: ask for the analytics role instead.

## 10. Red flags (each one needs an explanation before submitting)

- Botted or bought traffic: high CCU, very short sessions, near-zero D1, odd country mix.
- Spike then flat: one viral moment, no retention behind it.
- Sponsored-ads-only growth.
- Revenue from one whale or one product.
- Copyright/IP risk, copied map or kit with no twist (see auto-decline rules).
- Owner isn't the real owner (check the group owner or the creator on the game page).
- Declining impressions and declining HR traffic over 30 days.

## 11. Matching to partners

Use `scouting_guide.md` partner profiles. Short version:
- Wants to **sell**: Misfits (bigger/fast trend games), Locked In (300-3,000 CCU obbies/towers/+1/escape),
  Looped (casual, party, social, 2-player), Increates (any).
- Wants to **keep and grow**: Indigo (DAU, retention, monetization; bigger games), Creator Exchange
  (good retention, weak QPTR/thumbnails; 3K+ CCU), Increates (any).
- Xolbor: tycoon, hero and tower games.
Submit to two or three partners, best fit first, and say why each fits.

## 12. Price talk

Never name a price first and never quote a valuation to an owner. The only sourced figure: a single hit
game can sell for as little as one to two months of revenue because one game's popularity is fragile.
Use it only to recognise offers that are far off.
