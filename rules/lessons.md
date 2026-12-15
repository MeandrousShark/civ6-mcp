# Lessons (cross-game runbook)

Mistakes to avoid in any game. Add an entry as soon as the user corrects you or you catch your own mistake. Update an existing rule instead of adding a near-copy.

## Strategy

- **Rule:** Keep a written long-term plan (victory path, expansion/war target, phase milestones with turns) and make each turn's choices serve it; review it at every 10-turn check-in.
  - **Why:** T1-T32 Rome game, I played reactively (barbs, goody huts, Persia's mood) with no war or snowball plan while boxed in by Persia, who sits on the best land (user correction). Deity AI leads science/culture early; the comeback has to be planned.
  - **Check:** The diary `planning` field names the current phase, its target, and the next milestone turn; if it doesn't, stop and write the plan before moving units.

- **Rule:** Scout the gaps next to your own cities, not just far away.
  - **Why:** T32 Rome game, both scouts went far west/south while the land directly west of Rome and south of Ravenna was still unexplored (user correction).
  - **Check:** `get_map_area` radius 4 around each city; any `[fog]` within ~6 tiles of a city gets a scout or spare unit.

- **Rule:** Plan districts against the population cap (1 district + 1 per 3 pop); a city's first slot should go to its highest-value district.
  - **Why:** T37 Rome game, Rome's only slot (pop 3) went to a Government Plaza, so the planned Campus couldn't start; `get_district_advisor` returned "no valid tiles" without saying why.
  - **Check:** `get_district_advisor` returns `ERR:DISTRICT_CAP` when the city is full; grow the city or place it elsewhere.
  - **Also:** Districts can't go on rainforest until Bronze Working, on marsh until Irrigation (the feature-removal tech), even though `get_district_advisor` lists those tiles (T39 Ravenna). `run_lua` `CityManager.CanStartOperation(city, CityOperationTypes.BUILD, {PARAM_DISTRICT_TYPE, PARAM_X, PARAM_Y}, true)` gives the real answer per tile.
  - **Also:** T130 India game, the advisor's adjacency once counted Giant's Causeway for a Campus ("+7" vs the real +3). It now reads the engine's `GetAdjacencyYield`, so its numbers are quotable.

- **Rule:** Settle on fresh water (river, lake, oasis) whenever a site within a tile or two of the advisor's pick has it.
  - **Why:** T54 Rome game, `get_settle_advisor` ranked dry (64,23) top; the user pointed out (63,22) next to it is river floodplains with fresh water (5 base housing vs 3 coastal, 2 dry).
  - **Check:** Before founding, `run_lua` `Map.GetPlot(x,y):IsFreshWater()` on the pick and its neighbors; prefer a fresh-water tile unless it loses a key resource.

- **Rule:** Every review, move tiles a city owns in ring 4+ (it can't work them) to a neighbor that has them within 3 tiles.
  - **Why:** T181 Rome game, user tip: tightly packed cities grow borders into each other's workable range. The first audit found 6 such tiles (best 3 food 1 production at (55,12), Mashhad -> Anzio).
  - **Check:** The swap_tile audit (or Lua over owned plots: `Cities.GetPlotPurchaseCity` distance > 3 and another city within 3 whose SWAP_TILE_OWNER `GetCommandTargets` includes the plot), then swap.

- **Rule:** Keep every city on food + production focus, and at each review lock clearly better tiles the auto-assign skips.
  - **Why:** T181 Rome game, user tip; 9 of 17 cities had no focus or production only. Value a tile by its surplus: each citizen eats 2 food, so a 2 food 2 production tile pays for itself plus 2 production, and 4 food 5 production is +2 food +5 production.
  - **Check:** `get_citizen_audit` (or Lua: `c:GetCitizens():IsFavoredYield(0/1)`, `CityManager.GetCommandTargets(c, CityCommandTypes.MANAGE, ...)`); set focus with SET_FOCUS, lock with the MANAGE command on the tile.

- **Rule:** Place districts for regional buildings (Zoo/Stadium 6 tiles, Aquarium/Aquatics Center 9, Factory/power plants 6) on the tile whose range covers the most of our cities, and plan the next one to cover the cities it misses.
  - **Why:** T151 Rome game, choosing a Water Park site; the user reminded me to look for city overlap. Candidate tiles ranged from 4 to 8 cities covered. `get_district_advisor` also said "no valid tiles" for the Water Park while the game accepted 9.
  - **Check:** `run_lua` over candidate tiles (from `CityManager.CanStartOperation`), count our cities with `Map.GetPlotDistance <= range`, pick the max, and pin it.

- **Rule:** Don't gold-buy buildings in a district on floodplains until that river has a Dam (or the city has Liang's Reinforced Materials); Dams protect only their own river.
  - **Why:** T152-153 Rome game, I bought Caesaraugusta's Factory (880g) in its floodplain IZ (60,17) the turn after floods hit Arretium; a Major River Flood pillaged the IZ, Workshop and Factory next turn. Arretium's Dam is on the Karun, Caesaraugusta is on the Ofanto.
  - **Check:** `run_lua` `RiverManager.GetRiverName(plot)` for the district tile vs the river of any Dam; if the district is floodplain and unprotected, place/build a Dam first or build normally instead of buying.

- **Rule:** A National Park's 4 tiles must all be owned by the same city; swap tiles in first (`swap_tile`, or Lua `CityManager.RequestCommand(city, CityCommandTypes.SWAP_TILE_OWNER, {PARAM_SWAP_TILE_OWNER=true, PARAM_X, PARAM_Y})`) before the Naturalist designates.
  - **Why:** T156 Rome game, park at (57,15)/(57,16)/(57,17)/(58,16): (57,15) belonged to Mashhad and the rest to Caesaraugusta. `CanStartOperation(DESIGNATE_PARK, nil, true)` said true but `RequestOperation` was silently dropped; the user fixed ownership and designated it.
  - **Check:** `Cities.GetPlotPurchaseCity(plot)` for all 4 tiles returns the same city; also no improvements, Charming+ appeal. Forests planted with Conservation can be park tiles.

- **Rule:** To lock a district's price without delaying the current build, place it with `set_city_production` (DISTRICT + target tile), then immediately set the previous item back; the district stays placed.
  - **Why:** T71 Rome game, the user pinned harbor tiles for Rome (69,24) and Ostia (69,28) and asked for place-then-swap.
  - **Check:** After swapping back, `CityManager.GetDistrictAt(Map.GetPlot(x,y))` returns the district with `IsComplete()` false.

- **Rule:** Don't slot a policy card that a newer unlocked card makes obsolete; the game strips it at turn processing even though `set_policies` reports success.
  - **Why:** T113-T116 Rome game, Urban Planning went into wildcard slot 4 three times and was gone each next turn, because The Enlightenment had unlocked Rationalism (which obsoletes it). The slot sat empty for 3 turns.
  - **Check:** `get_policies` tags obsolete cards `[OBSOLETE: replaced by X]` and `set_policies` refuses them (`ERR:POLICY_OBSOLETE`); still re-read `get_policies` at the start of the next turn.

- **Rule:** Don't quote a building's, unit's or policy's effects from memory; read them from the game (the in-game tooltip text via `Locale.Lookup(GameInfo.Buildings[x].Description)` or its modifiers) before planning around them.
  - **Why:** T127 Rome game, I said the Intelligence Agency makes spies start promoted; it actually gives +1 Spy and spy capacity, better spy op odds, +1 Governor Title and the Monarchic Legacy card (user correction with a screenshot). Its internal name `BUILDING_GOV_SPIES` also hid it from my search.
  - **Check:** `run_lua` `print(Locale.Lookup(GameInfo.Buildings["BUILDING_X"].Description))` (or the unit/policy table) and quote that.
  - **Also:** Some policies are government-exclusive (`GameInfo.Policy_GovernmentExclusives_XP2`): New Deal is Democracy-only, so I planned around it for 20 turns while on Monarchy (T171). Check exclusives and the current government before a plan depends on a card.
  - **Also:** Upgrades and units can need a strategic resource we don't have: Bombard -> Artillery needs 1 Oil each (T170). Check the unit's resource cost before planning a siege around an upgrade.

- **Rule:** Read the buy price in its own call before any `purchase_item`, and compare it with the turns to build and what the gold is reserved for.
  - **Why:** T142 India game, I bought a Spy in Delhi for 1200g (of 1230g) in the same command that printed the price; Delhi could build it in 11 turns, and the gold was earmarked for Cuirassier upgrades at Ballistics.
  - **Check:** Price check and purchase are separate calls; if a buy costs more than ~25% of the treasury or the item builds in under ~12 turns, build it instead unless the turn count is the point.

- **Rule:** Only buy what the game's own UI offers for that yield; the engine's purchase check is looser than the rules.
  - **Why:** T138 India game, `purchase_item` bought Mpinda's Walls for 320g; the user pointed out walls can't be bought in the GUI. `CityManager.CanStartCommand(PURCHASE)` said yes, but the Production Panel also requires the item's `PurchaseYield` to match (`YIELD_GOLD`, or `YIELD_FAITH`/faith purchase enabled), and walls have none.
  - **Also:** T142, a Spy (no PurchaseYield either) went through for 1200g because the daemon still ran the pre-fix code; the user caught it, and I deleted the spy and refunded the gold by Lua. Restart the daemon as soon as a fix lands, before the next call.
  - **Check:** `purchase_item` and `get_city_production` now apply the PurchaseYield rule; if a buy price looks surprising (walls, wonders, districts), check `GameInfo.Buildings[x].PurchaseYield` before spending.

- **Rule:** Confirm a Great Person's id by name before patronizing.
  - **Why:** T129 Rome game, I meant to buy Brunelleschi (Great Engineer, 2 charges of +315 production on wonders) and used the id printed under the Great Merchant's block, buying Raja Todar Mal for 1340 faith instead.
  - **Check:** `get_great_people` now prints `(individual_id: N)` on each person's header line; match the id to the name there. The result line names who was patronized, so stop if it's the wrong name.

- **Rule:** When `get_game_overview` shows era score below the Dark Age threshold, start buying era score that turn; the era can end on any turn.
  - **Why:** T162 Rome game, the overview showed 136 vs Dark Age <149 and I put it off; the Atomic Era began T169 and we entered a Dark Age, which flipped Shedet's loyalty from -6.6 to +7.7/t and stalled the plan to take it by loyalty.
  - **Check:** The `ERA_DARK_RISK` tripwire now fires any turn we're below the threshold; when it does, list the cheapest moments in reach (districts, wonders, captures, first-to-reach techs/civics, great people) and schedule them in the next 3-5 turns.

- **Rule:** Higher Y is north on the map; describe directions to the user with that convention.
  - **Why:** T96 India game, I called the barbarian camp at (19-21,34-35) "south of Delhi" (19,32); the user said I was looking at the map upside down. The old AGENTS.md note said higher Y = south, and the tool's lost-contact hints used it too. The engine says `DIRECTION_NORTHEAST` from (19,32) is (19,33).
  - **Check:** When unsure, `Map.GetAdjacentPlot(x, y, DirectionTypes.DIRECTION_NORTHEAST)` and compare Y.

- **Rule:** Levied city-state units go back to the city-state when the levy ends; plan a war's army without them past that turn.
  - **Why:** T120 India game, two Men-at-Arms and a Heavy Chariot levied from Bandar Brunei vanished mid-march to the Kongo border; I took them for losses (user explained).
  - **Check:** When levying, note the end turn in the plan; when units vanish with no combat, check whether they were levied before reporting them killed.

## Builders and civilians

- **Rule:** Every turn, list builders with charges and moves and give each one a job; an idle builder wastes its production every turn it sits.
  - **Why:** T101-115 India game, two builders (one bought for Madurai, one new from Calcutta) sat idle for turns while I focused on the war (user correction).
  - **Check:** The `IDLE_BUILDER` tripwire names builders that did nothing last turn; `idle_builders(report)` lists ones with charges and moves before a script ends. `get_builder_tasks` already puts luxuries first when amenities are short and skips strategics at their cap.
  - **Also:** Pass `target_x`/`target_y` to `improve` after a move; it refuses with `NOT_AT_TARGET` if the builder stopped short (T131 India game, a niter mine landed on the wrong hill).

- **Rule:** Never park a builder on an unescorted outer-ring tile waiting for a tech; keep it next to the city or working an owned inner tile.
  - **Why:** T1 Rome game, builder sent to wait by the 3rd-ring gypsum (67,21) for Mining. The city wouldn't work that tile for ages, and barb scouts/spearmen showed up nearby by T10.
  - **Check:** Before moving a civilian, confirm the tile is in ring 1-2 and owned, `get_map_area(x, y, 2)` shows no barb/enemy units, and the improvement's tech is done or 1-2 turns out.

- **Rule:** Only order `improve` on tiles inside your borders.
  - **Why:** T7 Rome game, tried to farm (67,26), which was outside Rome's borders. The order failed and wasted the builder's turn.
  - **Check:** `get_map_area` shows `(owned by <your city>)` on the target tile.
  - **Also:** T2 India game, same mistake: moved the builder onto Maize (17,32), ring 2 but outside the T1 borders, and lost the action. A new city owns ring 1 only; check the `(owned by` tag before moving, not just before improving.

- **Rule:** A mine (or other resource improvement) can go on a forested tile when it improves a resource there, like coal in woods; without a resource the forest must be cleared first.
  - **Why:** T161 Rome game, I planned to chop the forest on the (53,7) coal before mining it; the user said resource mines go on forests directly. `Improvement_ValidFeatures` for MINE lists only volcanic soil, so that table is misleading for resource tiles.
  - **Check:** Resource on the tile -> improve directly; no resource -> `remove_feature` first.

- **Rule:** Don't take `get_builder_tasks` resource tasks or improvement picks on faith; confirm the resource is visible to us and the improvement is valid on that terrain.
  - **Why:** T110 Rome game, it listed an URGENT aluminum mine at (61,22) before Radio (user correction); the tile is flat jungle, so the mine was invalid anyway, and `get_map_area` didn't show the aluminum. Its builder-task and `get_cities` resource scans skip the `IsResourceVisible` check. It also suggested a mine on jungle hills (61,21).
  - **Check:** `get_builder_tasks` now drops hidden resources and asks the game (`CanHaveImprovement`) before suggesting; if a pick still looks wrong, confirm in `get_map_area`.

- **Rule:** Don't plan to act on the same turn you move onto or through rough terrain; arrive with moves left or a turn early.
  - **Why:** T8 Rome game, builder moved onto forest-hills (67,25) (mv:3) and could not chop until next turn. T14, builder pathed (67,24) jungle -> (67,22) and had no moves left to farm; settler also stalled short of jungle (68,20).
  - **Check:** Sum `[mv:N]` along the path, starting tile's exit included, vs remaining moves in `get_units`; if it uses all moves, expect to act next turn.
  - **Also:** The pathfinder can route through jungle/forest even when a flat path exists (T44 Rome game, archer sent (67,25) -> (66,24) went via jungle (67,24) and couldn't shoot). For a unit that must attack after moving, move one tile at a time onto known flat/road tiles. Ranged attacks need moves left over.
  - **Also:** Crossing a river with no bridge ends the unit's movement. T110 Rome game, the Eques (5 moves) went (54,9) -> (53,7) across a river to attack a barb warrior and arrived with 0 moves. Check `IsRiverCrossingToPlot` along the path, not just on the attack edge.
  - **Also:** T18 India game, the warrior crossed a river to reach a barb scout and every attack (tool and direct Lua) silently did nothing; I also kept targeting the tile the scout had left (user correction). Before an attack, confirm the target is visible right now (`PlayersVisibility[me]:IsVisible(x,y)` and a unit actually on the tile) and approach from the same river bank.
  - **Also:** T45-46 India game, I bought a Builder to build the first Stepwell (+4 era score) on the era's last turn; the 2-tile walk to (21,32) used both moves and the build slipped a turn (the user had warned "not enough turns"). For a deadline build, `get_pathing_estimate` must show the tile reachable with a move to spare, or buy the tile next to the city.
  - **Also:** Melee attacks at targets out of reach (zone of control, distance) now refuse with `NOT_REACHABLE` and keep the unit's moves (T113 Rome, T125-128 India). A melee kill still advances the attacker onto the target's tile, so attacking out of a just-captured city leaves it empty (T128 Mbanza Mpangu); attack from outside, or have a second unit ready to garrison.

- **Rule:** A pillaged coastal improvement that a builder can't repair (REPAIR and BUILD_IMPROVEMENT both refused) has likely been lost to sea level rise; it needs a Flood Barrier in that city, not more builder turns.
  - **Why:** T176-T180 Rome game, the (53,7) coal mine near Brundisium refused repair for 3 turns while coal sat at 0; the user said sea level rise took it.
  - **Check:** If a coastal-lowland tile won't repair, check the city's Flood Barrier option in `get_city_production` and plan around the lost resource (other fuel, trades).

## Units

- **Rule:** Don't trust multi-turn move orders to carry over; re-issue the move for every unit still en route each turn.
  - **Why:** T27-28 Rome game, settler 851973 was ordered to (68,29) but sat at (67,26) with full moves the next turn, costing a turn on city 3.
  - **Check:** `get_units` at turn start; any unit not at its destination with moves left gets its `move` re-sent.

- **Rule:** Drive scouts manually; don't use `automate`.
  - **Why:** Auto-explore walks scouts into barb camps and enemy units, so they die fast (user correction). Also, T5-T10 Rome game, the automated scout stalled at (65,19) for ~4 turns while Persia and two barb camps went unspotted; likely cause is that the game blocks auto-explore while foreign units are in sight (a Persian scout was 1-2 tiles away), per the user.
  - **Check:** Before each scout move, `get_map_area` around the destination (radius 2) for barb/enemy units; end on hills or forest when possible, and confirm the scout's position changed in `get_units`.

- **Rule:** Scan for goody huts every turn while exploring, and send the nearest scout or unit to any hut it can reach before moving on.
  - **Why:** T8 and T15 India game, scouts walked right past huts at (19,25) and another (user correction). Huts gave +20 faith/+20 gold each, which bought the T11 pantheon, and each is a Voidsingers society roll.
  - **Check:** The snapshot lists huts near our units and fires `GOODY_HUT` within 4 tiles; that hut gets the nearest scout or spare unit this turn.

- **Rule:** Promote a unit the turn its promotion comes up, scouts above all; XP earned while a promotion is pending (goody huts, exploring) is lost.
  - **Why:** T11-T18 India game, the north scout sat at 15/15 XP for 7 turns because `promote_unit` was refusing it; the user promoted it by hand (Ranger) and pointed out the lost hut XP.
  - **Check:** On any "Unit available for promotion" notice, promote before moving the unit. If the tool refuses, use the UI's check: `UnitManager.CanStartCommand(u, UnitCommandTypes.PROMOTE, true, true)` returns the offered list in `res[UnitCommandResults.PROMOTIONS]`, then `UnitManager.RequestCommand(u, UnitCommandTypes.PROMOTE, {[UnitCommandTypes.PARAM_PROMOTION_TYPE]=promo.Hash or Index})`.

- **Rule:** Work out the odds before `attack`: it executes immediately, and its estimate is not a preview.
  - **Why:** T16 Rome game, warrior attacked a fortified barb spearman at (69,31) after I assumed 25 vs 25; the defender had +6 fortify and +2 support. It worked out (53 -> 16 HP), partly because the estimate also left out Discipline's +5.
  - **Check:** Defender's fortify (+3, +6 after two turns), support (+2 per adjacent friendly, only if the defender has Military Tradition), terrain (+3 hills, +3 woods, +5 across a river) vs your policy/promotion bonuses; policy cards like Discipline aren't in the estimate. Skip if your effective CS is well below theirs. Full combat numbers are in `deity-playbook.md`.
  - **Also:** Before stepping a ranged unit out to shoot, confirm line of sight from the new tile: hills, forest, jungle or mountains between it and the target block the shot (T32 Rome game, archer moved to (67,20) and couldn't hit (65,19) past the hill at (66,19)). Prefer firing from tiles where `get_units` already lists `CAN ATTACK`.

- **Rule:** At war, use spare fast units (scouts, chariots) to pillage enemy improvements and districts next to their cities; `unit_action` has no pillage, so do it through `run_lua`.
  - **Why:** T36-37 Rome game, scout 1 sat on Zranka's Pairidaeza for a turn doing nothing until the user said to pillage; the pillage gave +34 faith. Scouts can pillage and can also capture civilians (user-confirmed), so use them on lone AI settlers and builders too.
  - **Check:** `run_lua` (context `ingame`): `local u=Players[Game.GetLocalPlayer()]:GetUnits():FindID(<unit_id>); if UnitManager.CanStartOperation(u, UnitOperationTypes.PILLAGE, nil, true) then UnitManager.RequestOperation(u, UnitOperationTypes.PILLAGE) end`. Pillaging uses the unit's moves, so arrive with moves left.
  - **Also:** Pillaging a farm, fishing boats or other food improvement heals the pillaging unit +50 HP, so leave those near a siege target for wounded melee/cavalry mid-siege (user tip, T37). Mines and lumber mills give 50 gold and plantations/pastures/quarries/camps 25 faith instead (no heal), so scouts can take those, plus districts.
  - **Caveat:** T38, the same Lua call on Zranka's Holy Site (62,15) reported `CanStartOperation=true` but never pillaged, and left the scout unable to move that turn. Verify with `CityManager.GetDistrictAt(plot):IsPillaged()` and don't count on district pillage via this path.

- **Rule:** Religious units don't need Open Borders; send them to a tile next to (or inside the borders of) the target city, never onto the foreign city center itself.
  - **Why:** T69 India game, I targeted Alexandria Prophthasia's and Mpinda's city tiles, got 0-length paths and a tool message saying Open Borders were needed, and paid Kongo 13g for Open Borders I didn't need (user correction).
  - **Check:** Move missionaries to an adjacent tile with a non-empty `UnitManager.GetMoveToPath`; spread from within the city's borders.

- **Rule:** Keep every apostle at 1 or more spread charges; the last spread uses the unit up, while theological combat costs no charges.
  - **Why:** T163 Rome game, I was spending Debater apostles' spreads to re-flip Ravenna/Ostia; the user said to save one spread each so the combat apostles stay alive.
  - **Check:** `spread_religion` refuses an Apostle's last charge unless `allow_last=True`; only pass that when the apostle is meant to be used up.

- **Rule:** End a Guru's turn out of reach of enemy apostles (more than their move range away, or behind our own apostles); it has no religious strength and dies to any theological attack.
  - **Why:** T161 Rome game, the Guru healed our apostles at (63,16), two tiles from a full-HP Spanish apostle at (65,14), and was gone the next turn.
  - **Check:** Before ending the turn, distance from the Guru to every visible enemy apostle/missionary is at least 5 tiles; heal first, then pull it back if it still has moves, otherwise heal from a safer tile next turn.

- **Rule:** Don't end a cavalry unit's turn within reach of an enemy spearman (anti-cavalry, +10 vs cavalry), even a wounded one.
  - **Why:** T65 Rome game, heavy chariot (64 HP) ended at (63,14) after hitting a catapult; a 43 HP Persian spearman two tiles away killed it.
  - **Check:** `CAVALRY_EXPOSED` fires at turn start; before ending a turn, `cavalry_exposed(report)` in scripts, or check threats within 2 tiles of the cavalry's end tile.

- **Rule:** When siege units can't see a city, upgrade the Observation Balloon to a Drone (Computers) rather than repositioning for turns.
  - **Why:** T166-T170 Rome game, two Bombards with a Balloon spent 4 turns hunting for line of sight to Shedet (forest and hills in the way); the user upgraded the Balloon to a Drone and both Bombards could see the city and one tile past it.
  - **Check:** `UnitManager.GetOperationTargets(unit, RANGE_ATTACK)` (InGame; plot index = y*width+x) must list the city's plot; if not, check for a Drone upgrade before moving the siege. Balloons can't stack with Bombards or DLV Mortars (same formation class).


## Diplomacy and threats

- **Rule:** Send a delegation the same turn you meet a civ, regardless of gold reserve.
  - **Why:** T27 Rome game, met Egypt and held the 25g delegation to protect the war-chest; on Deity the delegation's +3 nearly cancels the AI's built-in negative modifiers (user correction). Sent T28.
  - **Check:** After any first-meeting diplomacy popup, `send_diplomatic_action(player_id, "DIPLOMATIC_DELEGATION")` before ending the turn. Once you have the Diplomatic Service civic delegations are gone; send a Resident Embassy (50g) instead. The `civ review` Diplomacy block lists any met civ still missing one.

- **Rule:** Check neighbors' diplomatic state every ~5 turns early; treat Unfriendly as "war in 10-20 turns" and start defense prep right away.
  - **Why:** T18 Rome game, Persia (3x military, cities 4-8 tiles away) slid from Neutral to Unfriendly after I settled Ravenna near them, and I hadn't rechecked since T7 (user caught it).
  - **Check:** `get_diplomacy` state + military ratio. On Unfriendly with 2x+ military: walls (Masonry), ranged unit per border city, units on hills near likely approach, and fill the AI's agenda if cheap.

- **Rule:** Size the war-chest from the real purchase price; keep enough to insta-buy one ranged defender (~200g in the Ancient era).
  - **Why:** T21 Rome game, I called ~100g an emergency reserve, but an Archer costs 160g to buy (user correction).
  - **Check:** `get_city_production(city_id)` buy price for the defender you'd need, then hold that much plus a margin before spending on anything else. Exception: first-meet delegations (25g) always go out, even below the reserve.

- **Rule:** Declare friendship with every AI that is at Friendly status, unless it's a likely war target in the next ~30 turns. Friends can't declare war on you, which also stops pile-ons mid-war.
  - **Why:** T49 Rome game, mid-war with Persia; the user suggested befriending Egypt (1.5x our military) and it accepted. Per the user, the AI only accepts at Friendly; Neutral or Unfriendly will refuse (the tool lists `Can: Declare Friendship` even at Neutral, so don't trust that).
  - **Check:** The `civ review` Diplomacy block lists FRIENDLY civs we haven't befriended; any non-target one gets `send_diplomatic_action(..., "DECLARE_FRIENDSHIP")`. If Neutral, work toward Friendly (delegation, embassy, its agenda).

- **Rule:** On meeting a civ from another continent, sell it surplus luxuries the same turn, and probe the price upward in `propose_trade` test mode before sending.
  - **Why:** T111 Rome game, user tip after meeting Spain. Spain took 1 Coffee for Jade (a new luxury for us) plus all 88 of its favor; Egypt (ally) paid all 392 of its favor for a duplicate Tobacco. Both civs were near broke on gold, so favor was the currency.
  - **Check:** `get_trade_options` for their gold, favor and luxuries we lack; test the ask at their full favor or gold balance first and step down only if refused.

## Turn flow

- **Rule:** Handle all diplomacy myself; poll for it every turn instead of leaving it to the user.
  - **Why:** T181 Rome game, I listed "diplomacy" as a user move at check-in; the user said the popup bugs were fixed and I should just poll for it.
  - **Check:** Each turn before `end_turn`: `get_pending_diplomacy` and `get_pending_trades`; answer them, and run the delegation/friendship/luxury-sale checks from this file at each review.

- **Rule:** Keep every spy slot filled; check capacity at each review.
  - **Why:** T181 Rome game, spy capacity was 5 with only 1 spy alive (user caught it).
  - **Check:** `run_lua` (InGame) `Players[me]:GetDiplomacy():GetSpyCapacity()` vs `get_spies`; build or buy the difference.

- **Rule:** Only call `skip_remaining_units` after every unit that should move has been ordered; it zeroes the moves of all unmoved units, including marching armies and civilians.
  - **Why:** T64 Rome game, called it after the Tarsus fight and it froze 5 levied swordsmen, the settler, builder and scout for a turn.
  - **Check:** It now refuses while an awake military unit that's new since the last `end_turn` has moves (`NEW_UNIT` tripwire lists them); civilians and marching armies still need a look at `get_units` first.
  - **Also:** A newly built military unit gets marching orders to the front the turn it appears; scan `end_turn` events for finished units before skipping. T136 India game, the first Mughal Sowar came out of Delhi mid-war and I skipped it in place (user correction).

- **Rule:** Read the user's map pins (tacks) at the start of each batch and after they mention one; they mark settle spots and plans.
  - **Why:** T55 Rome game, the user asked if I could see their tacks; they'd pinned the fresh-water settle tile (63,22).
  - **Check:** `civ snapshot` prints the pins (`Pins:` line); outside the daemon, `run_lua` `for _,p in pairs(PlayerConfigurations[Game.GetLocalPlayer()]:GetMapPins()) do print(p:GetHexX(), p:GetHexY(), p:GetName()) end` (`#pins` reports 0, so use `pairs`).

- **Rule:** Drop map pins on every target, attack tile and settle site I'm planning around, and name them.
  - **Why:** T68 Rome game, I read Tushpa's location from game data through the fog; the user only saw borders and couldn't tell where I meant.
  - **Check:** `run_lua` (context `ingame`): `local p=PlayerConfigurations[Game.GetLocalPlayer()]:GetMapPin(x,y); p:SetName("..."); p:SetIconName("ICON_MAP_PIN_STRENGTH"); p:SetVisibility(ChatTargetTypes.CHATTARGET_ALL); Network.BroadcastPlayerInfo()`. Read existing pins first so I don't overwrite the user's.
  - **Also:** Pin settle sites with the city-center icon (`ICON_DISTRICT_CITY_CENTER`); a mod in the user's setup removes that pin when a city is founded there (user tip, T59 India game). District pins use `ICON_<DISTRICT_TYPE>`.

- **Rule:** After moving ships or scouts into unexplored areas, check `get_pending_diplomacy` before `end_turn`; a first-meet greeting opened mid-move can hang `end_turn` and black out the map.
  - **Why:** T122 Rome game, the galley met Australia during `civ orders`. The first `end_turn` forced past a units blocker and never returned, saving was disabled and the user had to reload; after the reload the map rendered black until the greeting was answered.
  - **Check:** `get_pending_diplomacy` after any exploration move; answer it, then delegation/embassy and luxury sales the same turn.

- **Rule:** Queue World Congress votes the turn before the session, before the `end_turn` call that opens it; votes queued after `end_turn` reports "World Congress fires this turn" are never cast.
  - **Why:** T138 Rome game, `end_turn` opened the session and returned, I queued votes (scientist patronage, Gypsum), and the retry ended the turn without them. Tea and B-on-Artists passed and none of our 708 favor (or free votes) was used.
  - **Also:** T147 India game, the stale-hash vote I queued the turn before matched nothing, so the handler cast default votes (A, target 0) and left the congress stuck in its turn segment; `end_turn` called it a stuck AI turn. I cast by hand with `__civmcp_wc_cast(prefs, true)`. Yield targets are matched by value (`LOC_YIELD_GOLD_NAME`), so `target: 1` would have voted Production. Until the WC fixes land, don't pre-queue stale hashes; when the session opens, check `Game.GetCurrentTurnSegment()` against `TURNSEG_WORLDCONGRESS_1` and vote on the new rows.
  - **Check:** When `get_world_congress` shows 1 turn to the next session, read the agenda with `Game.GetWorldCongress():GetResolutions(Game.GetLocalPlayer())` (InGame) and `queue_wc_votes` before ending that turn. Afterwards confirm favor dropped.
  - **Also:** Only vote on resolutions with `IsNew == true`; until the session is active, `GetResolutions` and `get_world_congress` return last session's results (`IsNew false`, `ChosenThing` set). T117 India game, I keyed votes to the old World Religion/Luxury hashes, so they matched nothing; the real agenda (Urban Development, Military Advisory) got only default free votes for target 0, and the 3 bought votes were never spent (user correction). `queue_wc_votes` warns on `IsNew=false` hashes before the session and refuses them once it's open (it casts at once then); if `end_turn` pauses with the session open, re-read the agenda and vote on the new rows. Non-player targets are LOC keys (`LOC_RELIGION_CUSTOM`, `LOC_RESOURCE_OLIVES_NAME`).

- **Rule:** On Border Control Treaty, put 2 votes on Option A for ourselves (our new districts become culture bombs); don't spend favor on resolutions that don't matter much, like Mercenary Companies.
  - **Why:** T147 India game, I voted B on Gaul and B-Gold on Mercenary Companies; A went to Kongo, the civ we're at war with (user correction). The AI splits its votes across targets, so 2 votes on ourselves usually wins. Our own player showed as "Unmet Player" in the target list, and the tool printed each outcome as the other option, so I never saw the self target.
  - **Check:** `get_world_congress` now labels us "(you)" and reads outcomes from `ChosenOption`; find our target on every player-targeted resolution before choosing.

- **Rule:** Never upvote a hostile emergency (Nuclear, Military, Religious, etc.) in a World Congress special session unless we want war with its target; voting yes made us a member, and members go to war with the target.
  - **Why:** T203 Rome game, I upvoted Egypt's Nuclear Emergency against Australia (our space rival) thinking it only isolated them; it passed and T204 opened with NEW_WAR: War with Australia (1 nuke in stock, GDRs, jets) mid space race.
  - **Check:** Read the emergency's `ExtraBuffs` (`Game.GetEmergencyManager():GetEmergencyInfoTable(me)` or the proposal's text) before voting; if it says members go to war, vote no or abstain. Special-session votes go through `WORLD_CONGRESS_DISCUSSION_VOTE` (Sender, Target, +/-votes), then `WORLD_CONGRESS_SUBMIT_TURN` and `ACTION_ENDTURN`, as the popup does.

- **Rule:** Size World Congress votes to beat the most any rival can afford, plus one; don't dump favor.
  - **Why:** T188 Rome game, I put 13 votes (468 favor) on Diplomatic Victory A-Rome; the user pointed out no AI could buy more than 8, so 9 votes (216 favor) would have won the same +4 DVP.
  - **Check:** In the vote window, `get_world_congress` prints each rival's favor, its max affordable votes and the count that beats any single rival; buy that. Add more only if several rivals clearly back the same target (their votes add up).

- **Rule:** When a spy arrives in a new foreign city, run Gain Sources there before any offensive op (Steal Tech Boost, Siphon Funds, etc.).
  - **Why:** T144 Rome game, I sent recruit spy Ortensia straight into Steal Tech Boost in Sydney; the user said to gather sources first, which improves later ops in that city. The user then cancelled the running mission by selecting the spy unit and switched it to Gain Sources.
  - **Check:** `get_spies`; if the spy hasn't run GAIN_SOURCES in its current city, that's the mission to launch. A wrong mission can be cancelled from the spy unit (the user can do it in the UI).

- **Rule:** Leave the spy escape-route choice to the user in the game UI; don't send `SET_ESCAPE_ROUTE` or hide `/InGame/EspionageEscape` from Lua.
  - **Why:** T141 Rome game, I sent `PlayerOperations.SET_ESCAPE_ROUTE` (city center) and hid the EspionageEscape context by hand; the game crashed right after and T141's moves were lost.
  - **Check:** On a "Choose Escape Route" blocker, ask the user to pick it, then continue.

- **Rule:** Don't chain `end_turn` in the same command as purchases, attacks or other actions whose result matters; read their results first.
  - **Why:** T160 Rome game, a Bombard buy for the Edfu siege failed (another Bombard stood on the city tile) and the same command ended the turn, losing a turn of siege prep.
  - **Check:** `end_turn` runs in its own call, after every PURCHASED/attack/production line has been read.
  - **Also:** Never truncate `end_turn` output (`| head -2`). T110 India game, the first call didn't advance and its "Choose a Civic" blocker was cut off; I retried without reading it and ended a turn with culture idle (user caught it). At T107 a boosted Feudalism had also finished in 1 turn with the slot left empty. T140 India game, I piped `end_turn` through `tail -14`; the call had advanced to T141 and returned T141's blockers, and I cleared them thinking it was still T140, so T141 ended with the whole siege army idle. If the turn didn't advance, read the whole result and clear every blocker; at turn start, treat `NO_CIVIC`/`NO_RESEARCH` tripwires as must-fix and confirm with `GetProgressingCivic()`/`GetResearchingTech()` (not -1).

- **Rule:** FireTuner doesn't work in hotseat, and probing it there crashes the game. Never send `LSQ:` (or anything past `APP:`) to the tuner unless it's a single-player game.
  - **Why:** 2026-12-13, two hotseat probes. In hotseat the tuner listens on 4319 (not 4318) and answers `APP:` as Civ 6, but `LSQ:` returns no Lua states and the game crashes right after (EXCEPTION_ACCESS_VIOLATION reading 0x0). It happened at the "Player 1's turn" curtain and again mid-turn on the map.
  - **Check:** No listener on 4318 (only 4319, which is up in single-player too) means a multiplayer/hotseat session: report it and stop. Multi-agent play needs the single-player puppeteer design in `docs/agent-vs-agent.md`.

- **Rule:** Don't call `propose_trade` (test or send) until the event-paced trade flow has passed a live check; until then leave trades to the user, who trades by hand without trouble.
  - **Why:** T48 India game, two Macedon trade tests (one needed a forced CloseSession) hung the turn on Alexander's AI turn; after a reload, a Kongo send plus test hung it again on Kongo's turn (user caught both).
  - **Also:** T69, after the session-cleanup fix: a Kongo test plus an accepted Open Borders deal (and a rejected Macedon one) hung Kongo's turn again, with no open sessions, empty working deals and all diplomacy views hidden. The session theory was wrong or incomplete.
  - **Root cause (T80):** the old builders opened the session, sent the deal and closed it in one Lua chunk. The UI handles session statements only after a chunk returns, so the close was dropped (the daemon logged "re-issuing CloseSession"), and the AI's own MAKE_DEAL request toward us ("Requesting Session (B)", "Adding to pending" in the game's `Logs/DiplomacyManager.csv`) was never started. Its AI turn then waited forever. Every hang matched a trade call that logged the re-issue.
  - **Live test (T125):** the paced flow fixed test mode (two clean tests, no open or queued session after), but a `mode=send` to America timed out: the AI's POSITIVE reply was logged `Adding to pending` and never `Processing`, the deal wasn't enacted, and `end_turn` then hung with that row as the log's last line (the gate only watches `Requesting Session (B)`). The user reloaded the quicksave. Sends stay banned until this is fixed and re-tested.
  - **Also:** Any diplomacy call that requests, sends and closes in one chunk can do this (`build_form_alliance`, `build_send_diplo_action`, `build_propose_peace` still do). Pace multi-step diplomacy across separate calls, waiting for the AI's statements in between.
  - **Check:** No `propose_trade` calls until the user OKs a live test of the new flow. During that test, `tail` `DiplomacyManager.csv` after each call for an unprocessed `Requesting Session (B)` row toward us; `end_turn` now refuses to end the turn when it sees one (reload the autosave instead).

- **Rule:** Leave game restarts and reloads to the user; don't call `restart_and_load` or `kill_game`.
  - **Why:** T48 India game, `restart_and_load` didn't actually close the running game, so Steam tried to start a second instance (user correction). My `pgrep -f` kill also matched my own shell.
  - **Check:** On a hang, stop the daemon by its exact PID (`pgrep -a python`), tell the user which autosave to load, and wait.

- **Rule:** When `end_turn` pauses for diplomacy, resend all 5 reflection fields on the retry.
  - **Why:** T6 Rome game, the retry after a Persia greeting with empty reflections was rejected.
  - **Check:** Every `end_turn` call carries non-empty tactical/strategic/tooling/planning/hypothesis.
