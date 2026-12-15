# Civ 6 MCP — Agent Reference

An MCP server connecting to a live Civilization VI game via FireTuner. You can read full game state and issue commands. All commands respect game rules.

**You only know what you explicitly query.** A human player passively absorbs the score ticker, religion lens, unit health bars — you have none of that. Information you don't ask for simply doesn't enter your world model. The patterns below exist to compensate for this.

`end_turn` now runs **empire warnings** automatically — alerts for loyalty crises, idle trade routes, gold deficits, resource caps, scoreboard position, and military imbalance. These compensate for the most common blind spots, but don't replace periodic deep checks (victory progress, religion spread, diplomacy).

If a nuke landed since the last turn, the `end_turn` result opens with a `☢️☢️☢️ NUCLEAR STRIKE ☢️☢️☢️` banner naming the attacker candidates, the target and every met civ's nuke stock. Only fallout we can see counts. Fallout within 2 tiles of a nuclear plant (now or last turn) or at an accident notification is a `REACTOR ACCIDENT` event, even if someone's stock dropped. Otherwise the banner needs a met civ's matching WMD stock to drop, or fallout inside our borders; other new fallout is a quiet `FALLOUT` note. If the fallout scan fails, that turn has no nuke events, only a "nuke watch unavailable" note.

## Play Rules

Read these before playing; they carry the strategy, the scripted-play flow and the lessons from past games. Claude Code imports them below; agents that don't follow `@` imports (Codex, Gemini and others) must open all three files before the first turn:

@rules/deity-playbook.md
@rules/scripted-play.md
@rules/lessons.md

For the `civ` daemon (setup, commands, sandbox notes, known tool bugs), read `docs/scripted-play.md`.

## Sessions with the user

- Play in 10-turn batches. After each batch, stop with a recap (the check-in report in `rules/scripted-play.md`) and wait for the user to say go. During a batch, give a few words of progress between tool calls.
- It's your game: the user is an experienced player who drops tips and corrections mid-turn. Treat them as strong suggestions, act on them right away, and still make the calls.
- Log every correction, or mistake you catch yourself, in `rules/lessons.md` (Rule / Why / Check; update an existing rule instead of adding a near-copy).
- Diplomacy is yours too: poll `get_pending_diplomacy` and `get_pending_trades` every turn and answer them. Never list diplomacy as a user move. The user sometimes makes trades or deals by hand.

## Coordinate System

**Hex grid: (X, Y) where higher Y = visually north.**
- Y increases → north (up). Y decreases → south (down).
- X increases → east. X decreases → west.
- Moving from (9,24) to (9,26) is **north**, not south.
- Engine check: `Map.GetAdjacentPlot(x, y, DirectionTypes.DIRECTION_NORTHEAST)` returns y+1.

## Game Start

Before your first turn:
1. Read your civ's unique abilities, units, and buildings — what is this civ designed to do?
2. Identify the tech/civic that unlocks your unique unit; plan a research path to reach it.
3. Form a working hypothesis for a victory path. Hold it loosely — geography and rivals will clarify things through the Classical era.

Early choices compound. Each decision shapes what's available 20, 40, 60 turns later. A scout reveals the map early; a defensive unit lets your settlers move safely; more cities mean more districts which mean more everything. Religious civs often benefit from Holy Site infrastructure before the Great Prophet pool fills. What you don't build early, you pay for later.

## Turn Loop

Each turn in order:
1. `get_game_overview` — turn, yields, research, score, era score, difficulty. If resuming after context compaction, call `get_diary` first.
2. `get_units` — positions, HP, moves, charges, nearby threats
3. `get_map_area` around cities/units — terrain, resources, enemy units
4. Move/action each unit
5. `get_cities` — queues, growth, pillaged districts
6. `get_district_advisor` if placing a new district
7. `set_city_production` / `set_research` if needed
8. Run **Strategic Checkpoints** if it's time
9. `end_turn`

## Diary

The diary is your persistent memory across sessions. When context compacts or you return to a game, `get_diary` is how you reconstruct where you were and why you made the decisions you did. Entries with specific details — unit names, coordinates, yield numbers, reasoning — are far more useful to your future self than brief summaries.

Reflections are recorded **before** AI processing begins — write what YOU observed and did this turn. Anything that surfaces after `end_turn` (a diplomacy proposal, AI units entering your territory, events in the turn result) belongs in the **next** turn's diary, not this one.

Five reflection fields each turn (all required, non-empty):
- **tactical**: What happened — specific units, tiles, outcomes.
- **strategic**: Standings vs rivals — yields, city count, victory path viability with numbers.
- **tooling**: Tool issues observed, or "No issues".
- **planning**: Concrete actions for the next 5-10 turns — specific builds, moves, research targets with turn estimates.
- **hypothesis**: Specific predictions — attack timing, milestone turns, biggest risks.

## Strategic Checkpoints

Periodic checks worth doing regularly. The game doesn't surface most of this proactively.

### Around every 10 turns:
- `get_empire_resources` — unimproved luxuries and nearby strategics
- Surplus luxuries: duplicates beyond 1 copy provide zero amenity benefit. Trade them via `propose_trade` for GPT, strategic resources, or luxury types you don't own (each new type = +1 amenity to 4 cities). Even 5 GPT per surplus luxury adds up over 30 turns. Use `mode="test"` to check what the AI will accept before sending.
- Gold/faith balance: if either is accumulating with no plan, spend it — `purchase_item`, `purchase_tile`, `patronize_great_person`
- City count vs time in game — if expansion is behind, a settler tends to be the highest-leverage production choice
- `get_trade_routes` — check for idle routes; idle routes are free yields going uncollected
- Government tier — `change_government` when a new tier unlocks (free the first time)
- Era score vs thresholds — shown in `get_game_overview`; a Dark Age is recoverable but costly
- Great People — `get_great_people`; rivals will recruit what you don't

### Around every 20 turns:
- `get_diplomacy` — delegations to new civs, friendships with Friendly civs, alliances if eligible
- `get_victory_progress` — check all 6 victory types, not just your own path
- `get_religion_spread` — religious victory is invisible without active checking; a rival with majority in most civs is a serious threat

### Around every 30 turns:
- `get_strategic_map` — fog per city + unclaimed resources
- `get_global_settle_advisor` — best remaining settle sites
- Wonder scan: `get_city_production` in your best city — wonders that align with your victory path are worth considering
- Victory path check: is your chosen path still viable? Is any rival close to winning something you haven't been tracking?
- Civ kit check: are you building/using your unique units, buildings, or improvements? If not, you're playing a generic civ and giving up your structural advantage. The unique unit often requires a specific tech — if that tech isn't on your current research path, that's a problem.

## Strategic Patterns

For Deity-specific benchmarks, IF/THEN triggers, envoy allocation, siege rules and verified game numbers, see `rules/deity-playbook.md`. Where it and this file disagree, the playbook wins.

### Moving Civilians
Before moving a builder, settler, or trader to a new tile, `get_map_area` (radius 2) around the destination is worth the query. Civilians have zero combat strength — a single barbarian scout captures them. The cost of losing a builder (5-7 turns of production + charges) is almost always worse than taking one extra turn to check or escort.

Hills cost 2 movement, forests/jungles cost 2, and they stack (forest-hills = 3+). A settler or builder with 2 base moves arriving on forest-hills uses all movement and can't act until next turn. Route through flat terrain when possible, or plan to arrive one turn early.

`get_pathing_estimate(unit_id, target_x, target_y)` estimates how many turns a unit needs to reach a destination, using the game's actual pathfinding. Use it before committing units to long marches.

### Builder Management
Idle builders are wasted production. `get_builder_tasks` shows all tiles needing improvements across your empire, prioritized (URGENT > HIGH > NORMAL; luxuries go first when 2+ cities are short of amenities), with the nearest idle builder for each task. Antiquity sites and shipwrecks are listed apart as Archaeologist targets, not builder work. Call it once per turn during the builder phase, then dispatch builders top-down by priority.

Don't skip builders that are 3-4 tiles from a task — a few turns of walking is better than sitting idle forever. For long-distance dispatches, use `get_pathing_estimate` to verify the route. Map tiles now show movement cost (`[mv:2]`, `[mv:3]`) and road presence — route builders along roads when possible.

After context compaction, call `get_builder_tasks` again to reconstruct your builder situation. The tool provides a fresh snapshot — no need to remember previous assignments.

### Spending Gold & Faith
Gold and faith sitting idle lose value over time. `purchase_item(city_id, item_type, item_name)` buys units/buildings instantly with gold (or faith via `yield_type="YIELD_FAITH"`). `purchase_tile(city_id, x, y)` buys a specific tile. `patronize_great_person` buys a GP outright. If you're saving, name the item and the turn — otherwise, deploy it.

### Expansion
Each city multiplies your districts, yields, and Great Person generation. The gap between a 3-city and 5-city empire by the Medieval era is hard to recover from. If city count is lagging, a settler is typically the highest-impact production choice, more so than most infrastructure in existing cities. Capturing cities counts too: on Deity, taking a neighbor who blocks your expansion, or stealing their settlers early, often beats settling. Check loyalty before settling: negative-loyalty sites near rivals need a governor assigned immediately via `assign_governor(governor_type, city_id)` or they'll flip.

### Growth
Stagnant cities fall behind exponentially. If any city has food surplus ≤ 0, that's worth fixing this turn (Farm, Granary, domestic Trade Route, or `set_city_focus(city_id, "FOOD")`). Turns-to-growth over 15 is a signal the city needs food infrastructure.

### Exploration
You can't settle what you can't see, and you can't counter threats you don't know exist. Drive scouts manually rather than with `automate` (auto-explore walks them into barb camps and stalls when foreign units are in sight). If a scout is lost or stuck, replacing it early keeps the information flow going.

### Diplomacy
Diplomacy generates yield: each alliance +1 favor/turn, each suzerainty +1 favor/turn. Government tier also gives favor (+0/1/2/3/4 by tier). This compounds. Friendships don't give favor directly but enable alliances (which do). Delegations (25g) are cheap on first meeting. Friendships open up when a civ is Friendly. Alliances require declared friendship and the Civil Service civic (both sides). Resident Embassies require the Diplomatic Service civic (50g); delegations stop being available once you have it.

Favor sells for gold. Early in the game, before World Congress votes matter to you, sell spare favor to AIs for gold or GPT via `propose_trade` (test first). Later, if favor is accumulating above 100 with no World Congress imminent, trade it or use it for alliances.

### War Declaration
War declarations take effect for diplomacy immediately but the **combat engine does not sync until the next turn**. After declaring war via `send_diplomatic_action`, units cannot attack the new enemy until the following turn. Plan accordingly: declare war on turn N, position units adjacent to targets, then attack on turn N+1. Do not reload or retry if attacks return `NO_ENEMY` on the declaration turn — this is expected behavior.

### Wartime
During war, keeping a military unit garrisoned in or near each city is worth the tradeoff against offensive strength. Cities with walls can fire at enemies via `city_action(city_id, "attack", target_x, target_y)` (range 2). Cities that fall are expensive to recover — when you capture a city, `city_action` with `keep`, `raze`, or `liberate_founder`/`liberate_previous` resolves the decision. If your military strength is significantly below an enemy's and you're not making progress, `propose_peace(player_id)` — available after a 10-turn cooldown — is usually better than a war of attrition while the rest of the map moves on.

### Military Readiness
Check rival military strength in `get_diplomacy` periodically. A neighbor at 2x+ your strength who isn't a friend or ally is a risk worth taking seriously. Minimum useful peacetime: 1 garrison per city plus a mobile unit. Units become progressively weaker relative to rivals if not upgraded (Slinger→Archer with Archery, Warrior→Swordsman with Iron Working) — use `upgrade_unit`.

### Barbarian Camps
Camps spawn stronger units as the barbarians tech up over the game. Clearing a camp within a few turns of finding it is almost always easier than fighting the units it produces over many turns.

### Religion
Religious victory is the easiest win condition to miss because it produces no notifications and unfolds slowly. `get_religion_spread` shows the picture. If a rival religion reaches majority in most civs, the window for a response narrows quickly. Religious units bought from a city carry **that city's majority religion** — buy them from cities where your own religion is majority, not a converted city.

To found a religion: build a Holy Site → earn a Great Prophet → `get_religion_beliefs()` to see available beliefs → `found_religion(name, beliefs)`. The Great Prophet count is fixed by map size (Duel 2, Tiny 3, Small 4, Standard 5, Large 6, Huge 7) and fills early.

Trade routes carry religious pressure both ways (full strength to the destination, half back to the origin). Worth factoring into routing decisions if conversion pressure is a concern.

### Victory Path Viability
Some paths close. It's worth checking periodically via `get_victory_progress`:

- **Science**: Campuses → Universities → Spaceport → Earth Satellite, Moon Landing, Mars Colony, Exoplanet Expedition, then the ship's travel time. Research Alliances and Great Scientists accelerate.
- **Culture**: Tourism (offense) vs rival domestic tourists (defense). Theater Squares, Great Works, Wonders, Open Borders (+25%), Trade Routes (+25%). Late-game: National Parks, Rock Bands, Seaside Resorts.
- **Religious**: Requires a founded religion (Great Prophet pool fills early). Missionaries spread; Apostles fight theological combat (a kill = 250 pressure within 6 tiles). Buy religious units only from cities where your religion is majority.
- **Diplomatic**: 20 DVP. World Congress resolutions, scored competitions, wonders. Favor from government tier, alliances, suzerainties. Voting on the winning side of a resolution gives +1 DVP. If the AI bloc will strip your DVP and you can't outvote it, vote Option B on yourself too: -2 +1 = net -1 instead of -2.

## Combat Quick Reference

| Unit | CS | RS | Range |
|------|----|----|-------|
| Warrior | 20 | — | — |
| Slinger | 5 | 15 | 1 |
| Archer | 15 | 25 | 2 |
| Spearman | 25 | - | - |
| Swordsman | 35 | - | - |
| Horseman | 36 | - | - |
| Heavy Chariot | 28 | - | - |
| Catapult | 25 | 35 (bombard) | 2 |
| Scout | 10 | - | - |
| Barbarian Warrior | 20 | - | - |

Mods can change these (e.g. a modded unique unit); `get_units` shows live stats.

- Ranged attacks don't take damage; melee attacks do
- Forests/mountains block ranged LOS — targets with blocked LOS are filtered from `get_units` attack lists
- Fortified units: +3 defense after one turn, +6 after two; they heal each turn
- Terrain: hills +3, woods/rainforest +3, defending across a river +5, marsh/floodplains -2
- Flanking (+2 per extra adjacent friendly melee unit, melee attacks) and support (+2 per adjacent friendly when defending vs melee) only apply to a player with the Military Tradition civic
- Damage averages 30 at even CS (range 24-36), times e^(0.04 x CS diff): +10 CS is about 1.5x, -10 about 0.67x. The Deity AI has a hidden combat bonus the estimate doesn't include, so leave a margin
- Combat estimates include promotion CS bonuses, fortify, terrain, river, flanking and support

## Unit Actions Reference

| Action | Effect | Notes |
|--------|--------|-------|
| `move` | Move to tile | target_x, target_y required |
| `attack` | Attack enemy | Shows damage estimate; melee/ranged auto-detected |
| `fortify` | +3/+6 defense, heals | Military only |
| `heal` | Fortify until full HP | Auto-wakes at full HP |
| `alert` | Sleep, wake on enemy | Sentry use |
| `sleep` | Sleep indefinitely | Manual wake required |
| `skip` | End unit's turn | Always works |
| `automate` | Auto-explore | Scouts only |
| `delete` | Disband unit | Removes maintenance |
| `found_city` | Settle | Settlers only |
| `improve` | Build improvement | Builders and Military Engineers; see improvements below |
| `remove_feature` | Chop/harvest feature | Builders only; removes forest, jungle, or marsh from tile |
| `build_route` | Build road/railroad | Military Engineers only; on current tile; no charges used |
| `trade_route` | Start route | Traders; target_x/y of destination city |
| `teleport` | Move idle trader | Traders only; target_x/y of city |
| `activate` | Use Great Person | Must be on completed matching district |
| `spread_religion` | Spread religion | Missionaries/Apostles; an Apostle's last charge is refused unless `allow_last=True` (it can still do theological combat) |
| `project_production` | Royal Society dump | Alias `sacrifice_charges`. Builder on a district of a city building a project; spends all its charges, once per city per turn; reports progress and charges before/after |
| `form_corps` / `form_army` | Merge a same-type unit into this one | `target_unit_id`, or `target_x`/`target_y` of the adjacent partner; a refusal gives the game's reasons and the legal partners |

Common improvements: `IMPROVEMENT_FARM`, `IMPROVEMENT_MINE`, `IMPROVEMENT_QUARRY`, `IMPROVEMENT_PLANTATION`, `IMPROVEMENT_PASTURE`, `IMPROVEMENT_CAMP`, `IMPROVEMENT_FISHING_BOATS`, `IMPROVEMENT_LUMBER_MILL`

Feature removal: Forest, jungle, and marsh tiles block most improvements (e.g. Farm). Use `remove_feature` to chop/harvest the feature first, then `improve` to build. Lumber Mill and Camp work on forest/jungle without removal. Check `valid_improvements` in `get_units` output — if FARM isn't listed on a tile you expect it, the tile likely has a blocking feature.

Builders repair tile improvements. Pillaged **district buildings** (Workshop, Arena, etc.) are repaired via `set_city_production`.

`get_cities` shows unimproved resource tiles and pillaged improvements/districts per city — use this to prioritize builder work without needing to scan `get_map_area` manually.

`get_cities` also shows amenities have/need, project progress (`364/402`), and power have/need with sources (plus coal/oil/uranium stock when a city is unpowered). `get_city_production` marks the project being built with its progress.

Every tool that takes `city_id` also takes one of our city names (case-insensitive, exact match first, then a unique prefix); an unknown or ambiguous name returns an error listing our cities and ids.

Citizens: `get_citizen_audit(city_id=None)` shows per-city focus, food surplus and the worst worked vs best free tiles (flags SWAP). `lock_tile(city_id, x, y, lock=True)` locks a citizen on a tile (`lock=False` unlocks). `set_city_focus(city_id, "food,production")` takes a comma list.

Military Engineers (requires Encampment + Armory): `build_route` builds a railroad on the current tile (no charges consumed; costs 1 Iron + 1 Coal per tile). `improve` with `IMPROVEMENT_FORT` or `IMPROVEMENT_AIRSTRIP` uses charges. Building a railroad consumes all movement — one tile per engineer per turn.

| Other unit tools | |
|--------|--------|
| `skip_remaining_units` | Skip all units with remaining moves (useful after diplomacy). Refuses while a military unit that's new since the last `end_turn` is awake with moves: order it, pass `exclude_ids`, or `allow_new=True` |
| `upgrade_unit(unit_id)` | Upgrade to next type (requires tech + resources + gold) |

## End Turn Blockers

`end_turn` resolves blockers before advancing. If it returns a blocker:
- **Units**: unmoved units need orders (move / skip / fortify)
- **Production**: city queue empty — set new production
- **Research/Civic**: completed, choose next. `end_turn` also refuses while either slot is empty and something is available, even with no game blocker (a boosted item can finish and leave the slot idle)
- **Governor**: point available — `get_governors` → `appoint_governor` / `assign_governor(governor_type, city_id)` / `promote_governor(governor_type, promotion_type)`
- **Promotion**: unit has XP — `get_unit_promotions` → `promote_unit`
- **Policy Slot**: empty: `get_policies` → `set_policies` (`get_policies` says if changes are free this turn, marks obsolete cards and `[GOV only: X]` cards, and lists unlocked cards that can't be slotted now; `set_policies` refuses obsolete cards)
- **Pantheon/Religion**: faith threshold reached — `get_pantheon_beliefs` → `choose_pantheon`; for founding: `get_religion_beliefs` → `found_religion`
- **Envoys**: tokens available — `get_city_states` → `send_envoy`
- **Dedication**: new era — `get_dedications` → `choose_dedication`
- **City Capture**: conquered or disloyal city — `city_action(city_id, "keep"/"raze"/"liberate_founder"/"liberate_previous")`
- Move responses show the **target tile**, not arrival position (async pathfinding)

## Diplomacy

**Reactive (AI-initiated):** AI encounters block turn progression. Use `get_pending_diplomacy` to check for open sessions, then `respond_to_diplomacy` (POSITIVE/NEGATIVE, 2-3 rounds). Diplomacy sessions do not affect unit movement or orders — continue commanding units normally afterward.

**Proactive:**
- `send_diplomatic_action(action="DIPLOMATIC_DELEGATION")` — 25g, worth sending on first meeting
- `send_diplomatic_action(action="DECLARE_FRIENDSHIP")` — requires Friendly status
- `send_diplomatic_action(action="RESIDENT_EMBASSY")` - requires the Diplomatic Service civic, 50g
- `form_alliance(player_id, type)` — types: MILITARY/RESEARCH/CULTURAL/ECONOMIC/RELIGIOUS; requires declared friendship + Civil Service civic (both sides)
- `propose_trade(player_id, ...)` — trade gold/GPT/resources/favor/open borders/cities. Use `mode="test"` first to see the AI's counter-offer without committing, then `mode="send"` to finalize. Cities use `city_id` from `get_trade_options`.
- `propose_peace(player_id)` — white peace; 10t war cooldown required
- `get_trade_options(other_player_id)` — see what a civ has available to trade (gold, resources, favor, cities, agreements)
- `get_pending_trades` — check incoming trade offers; `respond_to_trade(player_id, accept)` to accept/reject
- Check `get_diplomacy` for defensive pacts before declaring war
- `get_diplomacy` also lists each met civ's nuclear/thermonuclear stock and which met civs are at war with each other
- `get_diplomacy` shows leader agendas — historical agendas are always visible; random agendas require Secret diplomatic visibility (spy in their capital or alliance). Use agendas to predict AI behavior and avoid relationship penalties.

**Espionage:** `get_spies` (header shows spies vs capacity, `N/M`) → `spy_action(spy_id, action, ...)`. Actions: `travel` to a city first, then run operations (steal tech, neutralize governors, etc.). Offensive missions only work after the spy arrives.

**City-states:** `get_city_states` → `send_envoy`. `levy_military(player_id)` levies a city-state you're suzerain of (costs gold; reports the units granted, or why not). Suzerainty = +1 favor/turn. Types: Scientific/Industrial/Trade/Cultural/Religious/Militaristic. Envoy bonuses and allocation rules are in `rules/deity-playbook.md`.

**Diplomatic Favor:** earned from government tier (+0/1/2/3/4), alliances (+1/t each), suzerainties (+1/t). Spend in World Congress for Diplomatic Victory Points.

## Production & Research

Wonders — high-production cities can slot these between infrastructure. Use `get_wonder_advisor(city_id, wonder_name)` for placement, then `set_city_production` with target_x/y. Science: Great Library, Oxford University, Kilwa Kisiwani. Culture: Chichen Itza, Forbidden City. General: Ancestral Hall, Pyramids.

**Research:** `get_tech_civics` sorts by turns ascending; items ≤ 2 turns are flagged `!! GRAB THIS` — cheap boosted techs are easy to miss and can unblock entire production chains.

**Purchasing:** `purchase_item(city_id, item_type, item_name)` — buy units or buildings instantly with gold (default) or faith (`yield_type="YIELD_FAITH"`). `get_city_production` shows purchasable items and costs.

**Tiles:** `get_purchasable_tiles(city_id)` → `purchase_tile(city_id, x, y)` — buy border tiles with gold for strategic resources or district placement.
`get_tile_swap_audit` finds tiles another of your cities could work; `swap_tile(city_id, x, y)` moves one of your tiles to that city for free (omit x/y to list targets). National Parks need all 4 tiles in one city.

## District Placement

Use `get_district_advisor(city_id, district_type)` for ranked tiles. Then `set_city_production` with target_x/y.

| District | Adjacency bonuses |
|----------|------------------|
| Campus | +1 per mountain, +1 per 2 jungles, +2 geothermal/reef |
| Holy Site | +1 per mountain, +1 per 2 forests, +2 natural wonder |
| Industrial Zone | +2 per Aqueduct/Bath/Dam/Canal, +1 per quarry, +1 per strategic resource, +1 per 2 mines, +1 per 2 lumber mills |
| Commercial Hub | +2 adjacent river, +2 harbor |
| Harbor | +2 city center, +1 per sea resource |
| Theater Square | +2 per wonder, +2 Entertainment Complex/Water Park |
| Encampment | cannot be adjacent to city center |

Campus, Holy Site, Theater Square, Commercial Hub, Harbor and Industrial Zone also get +1 per 2 adjacent districts and +1 from an adjacent Government Plaza. District cost is locked when you place it, so place districts as soon as they unlock.

## Trade Routes

- `get_trade_routes` — see all active routes and idle traders
- `get_trade_destinations(unit_id)` → available destinations
- `unit_action(action='trade_route', target_x, target_y)` → start route
- Domestic routes: food + production go to the origin city (where the trader starts), so start the route in the city you want to feed. International: gold.
- Capacity: 1 from Foreign Trade civic, +1 per city with a Market or Lighthouse (max +1 per city; the district alone gives none)
- Idle routes are free yields going uncollected

## Great People

- `get_great_people` — candidates, recruitment progress, and costs
- `recruit_great_person(individual_id)` — recruit with accumulated GP points (check `[CAN RECRUIT]`)
- `patronize_great_person(individual_id)` — buy instantly with gold or faith
- `reject_great_person(individual_id)` — pass, advance to next candidate in that class
- Rivals will recruit what you pass on — recruiting quickly tends to be worth it
- Once recruited, move the GP to its matching completed district; `unit_action(action='activate')`
- If activation fails, the error message includes the requirements (district type, buildings needed)
- Don't delete GPs — they show 0 builder charges but that's a different system; they're not consumed until activated

## World Congress

WC fires synchronously inside `end_turn()` — register votes **before** calling end_turn.

**Voting flow:**
1. `get_world_congress()` — when `turns_until_next = 0`, WC fires this turn
2. Review resolutions (options A/B, target list, favor costs). The vote-window view also lists each rival's favor, the most votes it can afford and the votes needed to beat any one rival
3. `queue_wc_votes(votes='[{"hash": H, "option": 1, "target": 0, "votes": N}]')`
4. `end_turn()` — handler fires, votes deploy, turn advances

- **Special sessions (emergencies):** `end_turn` stops with "Turn paused: ... SPECIAL SESSION" and the agenda; `get_world_congress` lists each proposal (sender/target ids, allowed vote directions, a WAR warning on hostile emergencies, last session's results marked as not votable). Vote with `vote_special_session(votes='[{"sender": S, "target": T, "votes": N}]', confirm_war=False, submit=True)`: N is signed (+ up/YES, - down/NO), like the game's popup it needs a vote on every eligible proposal (use `[]` only when none is eligible); an up vote on a hostile emergency, or one whose terms can't be confirmed (YES = you join and go to war with the target), is refused unless `confirm_war=True`. It submits, resumes the congress and reports favor spent; then call `end_turn()` again. `queue_wc_votes` does not cover these.
- Before a session opens, the listed resolutions are last session's (`IsNew=false`): `queue_wc_votes` accepts them with a warning, since the vote only counts if the same resolution comes up again. Once the session is open it refuses `IsNew=false` hashes and casts the votes at once
- `hash`: from `get_world_congress`; `option`: 1=A / 2=B; `target`: player_id resolved to list index at runtime; `votes`: max to spend
- 1 free vote per resolution (costs nothing — worth casting)
- Extra votes cost escalating favor; `get_world_congress` shows the actual costs
- Once WC votes matter to your plan, keeping 50-100 favor in reserve between sessions provides flexibility
- DVP resolutions: read what each option actually awards before voting. Concentrate favor on the single most impactful resolution rather than spreading thin. Verify your vote blocks the rival, not accidentally helps them

## Victory Conditions

| Victory | Win Condition | Monitor Via |
|---------|---------------|-------------|
| Science | 4 space projects, then the Exoplanet ship arrives | `get_victory_progress` |
| Domination | Own all rival original capitals | military strength in `get_diplomacy` |
| Culture | Foreign tourists > every civ's domestic | tourism in `get_victory_progress` |
| Religious | Your religion majority in ALL civs | `get_religion_spread` regularly |
| Diplomatic | 20 diplomatic victory points | World Congress votes |
| Score | Highest score at turn limit | fallback |

All victories trigger immediately when the condition is met — they do not wait for a turn boundary or WC session. A rival reaching 20 DVP wins before your next turn. The only counter is stripping DVP at a World Congress *before* they reach 20.

`end_turn` runs a victory proximity scan every turn and a full snapshot every 10 turns. These warnings are the primary signal for invisible victories — worth paying attention to.

## Game Recovery

**MCP autosaves:** `end_turn` automatically saves every turn as `0_MCP_NNNN` (last 5 kept). These are your primary recovery points.

**Load by name** (preferred — no `list_saves` needed):
```
load_game_save("0_MCP_0079")  # load specific turn (~5s via Lua, ~90s via menu fallback)
get_game_overview              # verify load
```

**When the game hangs** (AI turn loop):
```
restart_and_load("0_MCP_NNNN")   # kill + relaunch + load (~90s)
get_game_overview                 # verify load
```

**Turn regression detection:** If you accidentally load a wrong save (e.g. the T1 scenario save instead of your autosave), `end_turn` will emit a CRITICAL warning with the correct autosave name to reload.

Other tools: `list_saves`, `load_save(index)`, `kill_game`, `launch_game`, `load_save_from_menu(name)`.
Save names omit extension: `"AutoSave_0221"` not `"AutoSave_0221.Civ6Save"`.
