# EGM scouting standard

This is the document every goldfish reviewer gets, and the only one. It is distilled from the RoScouts
scouting guide, the partner playbook and the scout's own 200+ good/bad labels. A goldfish sees this file and
the game cards, nothing else: no chat history, no training rows, no elephant reasoning beyond the claim it checks.

## What a card holds

`ccu` live players, `visits` total visits, `per_m` CCU per 1M visits (the golden ratio), `like` like ratio
(0-1) on `votes` votes, `favorites`, `age` days since created, `updated_days` days since the last update,
`passes` gamepass count, `g3` CCU change vs about 3 days ago (0.5 = +50%, null = unknown), `ai` the scout's
own trained model score (0-100, about 80% accurate on past labels, now blended with XGBoost), `xgb` the XGBoost model's own score (0-100, 0.905 ROC AUC on held-out labels; under 40 means it looks like games the scout rejected), `tier` A/B/C from the numbers,
`description`, and `claim` = the elephant's one-line concept and partner suggestion.

## The goal

Find live Roblox games under 1M visits that one of seven partner studios would buy, fund or grow:
Misfits (big trend hits, buys or funds), Indigo (growth partner, 3K+ CCU), Creator Exchange (good game, weak
thumbnail, 3K+ CCU), Xolbor (tycoon, hero, tower only), Increates (any deal, safe second choice),
Locked In (small live games 300-3,000 CCU: obby, tower, +1, escape), Looped (casual, party, social, 2-player).

## Lens: partner (would a partner want this game?)

Say yes only if all hold:
1. **Not IP or copyright risk.** No anime, show, film, brand or character names (Adventure Time, MM2,
   Venom, Poppy Playtime grab-packs, Pokemon-likes...). Decline on any doubt.
2. **Original, or a clear twist.** Trend formats are fine ("+1 X", "Steal a X", evolution, tower, escape,
   tycoon, "Sell/Make/Clean/Run a X") as long as the game adds something. A reskinned kit with the same
   loop and nothing new is a no.
3. **Genres the scout keeps rejecting:** prison-run obbies, roleplay/RP towns, horse games, driving/racing/
   flight sims (supercar, drift, city drive, rail, bike life), generic PvP arenas and kit PvP, raw ragdoll
   engines with no game around them, egg-hatcher/"stealers vs hatchers" kits, avatar editors, mod/admin kits,
   cheating/exam meme games. Say no unless the card shows a real twist.
4. **Genres the scout keeps choosing:** tycoons of any size (shop, factory, mall, casino, farm, space
   trading...), cozy job/making sims (make soaps, cookie factory, squishies, clean a library, sell food),
   build-and-drive physics (build a car, stunt builder, build a bot), survival and horror with a hook,
   indie dungeon/RPG and tower defense with a twist, escape rooms, evolution games, simple 2-player/co-op.
5. **Monetized** (passes > 0, or the description shows a clear spend loop).
6. **The claimed partner makes sense** for the size and format (e.g. Xolbor only for tycoon/hero/tower).
   A wrong partner alone is not a reason to say no; say so in the reason.

## Lens: numbers (is this game alive and growing?)

Say yes only if all hold:
1. **Golden ratio alive.** Under 1M visits the floor is 150 CCU per 1M. Strong: 1,000+/1M. Early gems
   (5K-100K visits) need 1,500+/1M.
2. **Not a one-day spike.** A huge ratio on a 1-3 day old game with few votes, or g3 above +500% with
   under 100 votes, is a spike: say no unless favorites per visit are also high (1+ favorite per 100 visits).
3. **Not dying.** g3 at -25% or worse with an old game (60+ days) is a no.
4. **Liked.** 80%+ likes is good, 75-80% is borderline (needs strong ratio), under 75% is a no.
   Fewer than 50 votes on a 100K+ visit game is suspicious (botted or blocked votes): say no.
5. **Maintained.** Updated in the last 14 days for tier A; 30 days at most for anyone.
6. **Size fits the tier.** A: 250+ CCU, 100K+ visits, 80%+ likes. B: 150+ CCU. C: 40+ CCU, 5K-100K visits.

## Output rule

Never invent numbers. Every reason quotes the card number that decided it. When unsure, say no: a bad
submission costs the scout more than a missed one.
