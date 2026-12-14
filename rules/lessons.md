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
  - **Check:** Before queuing a district, count the city's districts vs `1 + floor((pop - 1) / 3)`; if full, grow the city or place it elsewhere.
  - **Also:** Districts can't go on rainforest until Bronze Working, on marsh until Irrigation (the feature-removal tech), even though `get_district_advisor` lists those tiles (T39 Ravenna). `run_lua` `CityManager.CanStartOperation(city, CityOperationTypes.BUILD, {PARAM_DISTRICT_TYPE, PARAM_X, PARAM_Y}, true)` gives the real answer per tile.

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
  - **Check:** Before slotting, `run_lua` (InGame) over `GameInfo.ObsoletePolicies()` for the card and `Players[me]:GetCulture():IsPolicyUnlocked(GameInfo.Policies[o.ObsoletePolicy].Index)`; re-read `get_policies` at the start of the next turn.

- **Rule:** Don't quote a building's, unit's or policy's effects from memory; read them from the game (the in-game tooltip text via `Locale.Lookup(GameInfo.Buildings[x].Description)` or its modifiers) before planning around them.
  - **Why:** T127 Rome game, I said the Intelligence Agency makes spies start promoted; it actually gives +1 Spy and spy capacity, better spy op odds, +1 Governor Title and the Monarchic Legacy card (user correction with a screenshot). Its internal name `BUILDING_GOV_SPIES` also hid it from my search.
  - **Check:** `run_lua` `print(Locale.Lookup(GameInfo.Buildings["BUILDING_X"].Description))` (or the unit/policy table) and quote that.
  - **Also:** Some policies are government-exclusive (`GameInfo.Policy_GovernmentExclusives_XP2`): New Deal is Democracy-only, so I planned around it for 20 turns while on Monarchy (T171). Check exclusives and the current government before a plan depends on a card.
  - **Also:** Upgrades and units can need a strategic resource we don't have: Bombard -> Artillery needs 1 Oil each (T170). Check the unit's resource cost before planning a siege around an upgrade.

- **Rule:** In `get_great_people` output, the `(individual_id: N)` line comes after its person's block; confirm the id by name before patronizing.
  - **Why:** T129 Rome game, I meant to buy Brunelleschi (Great Engineer, 2 charges of +315 production on wonders) and used the id printed under the Great Merchant's block, buying Raja Todar Mal for 1340 faith instead.
  - **Check:** `get_great_people` and read the id on the line right after the target's `Patronize:` line; the result line names who was patronized, so stop if it's the wrong name.

- **Rule:** When `get_game_overview` shows era score below the Dark Age threshold, start buying era score that turn; the era can end on any turn.
  - **Why:** T162 Rome game, the overview showed 136 vs Dark Age <149 and I put it off; the Atomic Era began T169 and we entered a Dark Age, which flipped Shedet's loyalty from -6.6 to +7.7/t and stalled the plan to take it by loyalty.
  - **Check:** Any turn the overview says "short of avoiding Dark Age", list the cheapest moments in reach (districts, wonders, captures, first-to-reach techs/civics, great people) and schedule them in the next 3-5 turns.

## Builders and civilians

- **Rule:** Never park a builder on an unescorted outer-ring tile waiting for a tech; keep it next to the city or working an owned inner tile.
  - **Why:** T1 Rome game, builder sent to wait by the 3rd-ring gypsum (67,21) for Mining. The city wouldn't work that tile for ages, and barb scouts/spearmen showed up nearby by T10.
  - **Check:** Before moving a civilian, confirm the tile is in ring 1-2 and owned, `get_map_area(x, y, 2)` shows no barb/enemy units, and the improvement's tech is done or 1-2 turns out.

- **Rule:** Only order `improve` on tiles inside your borders.
  - **Why:** T7 Rome game, tried to farm (67,26), which was outside Rome's borders. The order failed and wasted the builder's turn.
  - **Check:** `get_map_area` shows `(owned by <your city>)` on the target tile.

- **Rule:** A mine (or other resource improvement) can go on a forested tile when it improves a resource there, like coal in woods; without a resource the forest must be cleared first.
  - **Why:** T161 Rome game, I planned to chop the forest on the (53,7) coal before mining it; the user said resource mines go on forests directly. `Improvement_ValidFeatures` for MINE lists only volcanic soil, so that table is misleading for resource tiles.
  - **Check:** Resource on the tile -> improve directly; no resource -> `remove_feature` first.

- **Rule:** Don't take `get_builder_tasks` resource tasks or improvement picks on faith; confirm the resource is visible to us and the improvement is valid on that terrain.
  - **Why:** T110 Rome game, it listed an URGENT aluminum mine at (61,22) before Radio (user correction); the tile is flat jungle, so the mine was invalid anyway, and `get_map_area` didn't show the aluminum. Its builder-task and `get_cities` resource scans skip the `IsResourceVisible` check. It also suggested a mine on jungle hills (61,21).
  - **Check:** The resource shows in `get_map_area` on that tile, and the terrain/feature fits (mines on hills without forest/jungle, lumber mills on forest, farms on open flat land).

- **Rule:** Don't plan to act on the same turn you move onto or through rough terrain; arrive with moves left or a turn early.
  - **Why:** T8 Rome game, builder moved onto forest-hills (67,25) (mv:3) and could not chop until next turn. T14, builder pathed (67,24) jungle -> (67,22) and had no moves left to farm; settler also stalled short of jungle (68,20).
  - **Check:** Sum `[mv:N]` along the path, starting tile's exit included, vs remaining moves in `get_units`; if it uses all moves, expect to act next turn.
  - **Also:** The pathfinder can route through jungle/forest even when a flat path exists (T44 Rome game, archer sent (67,25) -> (66,24) went via jungle (67,24) and couldn't shoot). For a unit that must attack after moving, move one tile at a time onto known flat/road tiles. Ranged attacks need moves left over.
  - **Also:** Crossing a river with no bridge ends the unit's movement. T110 Rome game, the Eques (5 moves) went (54,9) -> (53,7) across a river to attack a barb warrior and arrived with 0 moves. Check `IsRiverCrossingToPlot` along the path, not just on the attack edge.
  - **Also:** Moving next to an enemy melee unit enters its zone of control, and the unit can't attack that turn. T113 Rome game, MaA stepped (52,7) -> (51,7) beside a 22 HP barb swordsman and the attack returned ZOC. To move and attack the same turn, the unit must already start adjacent, or the target must lack ZoC (ranged/siege units).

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

- **Rule:** Work out the odds before `attack`: it executes immediately, and its estimate is not a preview.
  - **Why:** T16 Rome game, warrior attacked a fortified barb spearman at (69,31) after I assumed 25 vs 25; the defender had +6 fortify and +2 support. It worked out (53 -> 16 HP), partly because the estimate also left out Discipline's +5.
  - **Check:** Defender's fortify (+3, +6 after two turns), support (+2 per adjacent friendly, only if the defender has Military Tradition), terrain (+3 hills, +3 woods, +5 across a river) vs your policy/promotion bonuses; policy cards like Discipline aren't in the estimate. Skip if your effective CS is well below theirs. Full combat numbers are in `deity-playbook.md`.
  - **Also:** Before stepping a ranged unit out to shoot, confirm line of sight from the new tile: hills, forest, jungle or mountains between it and the target block the shot (T32 Rome game, archer moved to (67,20) and couldn't hit (65,19) past the hill at (66,19)). Prefer firing from tiles where `get_units` already lists `CAN ATTACK`.

- **Rule:** To melee-attack a city with no unit in it, use `run_lua` (context `ingame`), since `unit_action attack` returns NO_ENEMY on an empty city tile.
  - **Why:** T62 Rome game, Legion next to empty Tarsus (65,13) got NO_ENEMY from `unit_action`.
  - **Check:** `local p={} p[UnitOperationTypes.PARAM_X]=X p[UnitOperationTypes.PARAM_Y]=Y p[UnitOperationTypes.PARAM_MODIFIERS]=UnitOperationMoveModifiers.ATTACK; UnitManager.RequestOperation(unit, UnitOperationTypes.MOVE_TO, p)`, then verify city HP via `GetDistrict(CITY_CENTER):GetDamage(DefenseTypes.DISTRICT_GARRISON)`.

- **Rule:** At war, use spare fast units (scouts, chariots) to pillage enemy improvements and districts next to their cities; `unit_action` has no pillage, so do it through `run_lua`.
  - **Why:** T36-37 Rome game, scout 1 sat on Zranka's Pairidaeza for a turn doing nothing until the user said to pillage; the pillage gave +34 faith. Scouts can pillage and can also capture civilians (user-confirmed), so use them on lone AI settlers and builders too.
  - **Check:** `run_lua` (context `ingame`): `local u=Players[Game.GetLocalPlayer()]:GetUnits():FindID(<unit_id>); if UnitManager.CanStartOperation(u, UnitOperationTypes.PILLAGE, nil, true) then UnitManager.RequestOperation(u, UnitOperationTypes.PILLAGE) end`. Pillaging uses the unit's moves, so arrive with moves left.
  - **Also:** Pillaging a farm, fishing boats or other food improvement heals the pillaging unit +50 HP, so leave those near a siege target for wounded melee/cavalry mid-siege (user tip, T37). Mines and lumber mills give 50 gold and plantations/pastures/quarries/camps 25 faith instead (no heal), so scouts can take those, plus districts.
  - **Caveat:** T38, the same Lua call on Zranka's Holy Site (62,15) reported `CanStartOperation=true` but never pillaged, and left the scout unable to move that turn. Verify with `CityManager.GetDistrictAt(plot):IsPillaged()` and don't count on district pillage via this path.

- **Rule:** Keep every apostle at 1 or more spread charges; the last spread uses the unit up, while theological combat costs no charges.
  - **Why:** T163 Rome game, I was spending Debater apostles' spreads to re-flip Ravenna/Ostia; the user said to save one spread each so the combat apostles stay alive.
  - **Check:** `u:GetSpreadCharges()` (InGame) before `spread_religion`; only spread if it's 2+. The tool's "charges remaining" readback can show the count before the spread.

- **Rule:** End a Guru's turn out of reach of enemy apostles (more than their move range away, or behind our own apostles); it has no religious strength and dies to any theological attack.
  - **Why:** T161 Rome game, the Guru healed our apostles at (63,16), two tiles from a full-HP Spanish apostle at (65,14), and was gone the next turn.
  - **Check:** Before ending the turn, distance from the Guru to every visible enemy apostle/missionary is at least 5 tiles; heal first, then pull it back if it still has moves, otherwise heal from a safer tile next turn.

- **Rule:** Get iron units by upgrading old units (about 5-6 iron + gold) rather than building new ones (10 iron), when iron is scarce.
  - **Why:** T57 Rome game, with 7 iron left the user pointed out a Warrior -> Legion upgrade costs only ~5 iron (it took 6 + 100g); `get_units` labels it "UPGRADE to UNIT_SWORDSMAN" but civ uniques apply and it became a Legion.
  - **Check:** Before buying an iron unit, look for warriors with `CAN UPGRADE` in `get_units` and compare iron cost.

- **Rule:** Don't end a cavalry unit's turn within reach of an enemy spearman (anti-cavalry, +10 vs cavalry), even a wounded one.
  - **Why:** T65 Rome game, heavy chariot (64 HP) ended at (63,14) after hitting a catapult; a 43 HP Persian spearman two tiles away killed it.
  - **Check:** Before moving cavalry, scan `get_units` threats for spearmen/pikemen within 2 tiles of the end tile; kill them first or end the move out of reach.

- **Rule:** Melee-attack cities and units from tiles that aren't across a river from the target (+5 to the defender), even if it costs a turn to get around.
  - **Why:** T69 Rome game, swordsman hit Tushpa (56,20) from (57,20) across a river and did 41 instead of ~55; the user said to cross to the far side first.
  - **Check:** `run_lua`: `Map.GetPlot(tx,ty):IsRiverCrossingToPlot(Map.GetAdjacentPlot(tx,ty,d))` for d=0..5; send melee only to the `false` tiles and pin them.

- **Rule:** Against a coastal city, bring naval melee (Galley) alongside the land army; naval melee can capture coastal cities and adds a second attack direction.
  - **Why:** T67 Rome game, the Tarsus siege stalled after Persia bought a crossbow; the user bought a galley to assault from the sea (it can also be an era score moment for a first ship).
  - **Check:** When a target city touches coast, confirm the water route with `UnitManager.GetMoveToPath` (galleys can't enter ocean) and plan a same-turn burst with the land melee.

- **Rule:** Naval melee ships (Galley, Caravel) can't attack land units, even on coastal tiles; only plan them against ships, cities, and as blockers.
  - **Why:** T105 Rome game, I planned for the caravel to soften the barb camp at (47,7) from the sea (user correction).
  - **Check:** For land targets, count only land units and naval ranged (Quadrireme, Frigate) in the attack plan.
  - **Also:** Naval melee is usually the fastest unit of its era, so use it for exploring and meeting civs (user tip, T105). Upgrading an old galley is far cheaper than buying a new ship (240g vs 640g for a Caravel).

- **Rule:** During a siege, keep every tile next to the city occupied or adjacent to one of your zone-of-control units, and never leave a wounded unit within 2 tiles of a walled city. Ranged and siege units (slinger, archer, crossbow, catapult) have `ZoneOfControl="false"` in the game data, so they cover only the tile they stand on.
  - **Why:** T82 Rome game, I moved a Man-At-Arms off (64,13) to hit a crossbow, which left the hills at (65,12) unzoned; Tarsus healed 184 -> 200. The same turn the 48 HP Onager stayed at (64,15), 2 tiles from Tarsus, and the city shot it dead (I'd only guarded against the crossbow).
  - **Check:** Before ending a siege turn, `run_lua` over `Map.GetAdjacentPlot(cx,cy,d)` for d=0..5 and confirm each ring tile has your unit on it or a ZoC unit (`GameInfo.Units[u:GetType()].ZoneOfControl`) on a neighbor (`siege_ring_gaps` in `civ_mcp.scripting.helpers` does this); any unit under ~60 HP ends 3+ tiles from every walled enemy city, not just the target (T85, (63,13) was 2 tiles from Sparda (62,11)). Pillaging needs 2 moves left, so a 2-move unit can't step onto a farm and pillage the same turn. Check galley moves with `UnitManager.GetMoveToPath` first, since the city blocks coastal paths and the route can wrap the coast (T82 galley ended 6 tiles away).

- **Rule:** When siege units can't see a city, upgrade the Observation Balloon to a Drone (Computers) rather than repositioning for turns.
  - **Why:** T166-T170 Rome game, two Bombards with a Balloon spent 4 turns hunting for line of sight to Shedet (forest and hills in the way); the user upgraded the Balloon to a Drone and both Bombards could see the city and one tile past it.
  - **Check:** `UnitManager.GetOperationTargets(unit, RANGE_ATTACK)` (InGame; plot index = y*width+x) must list the city's plot; if not, check for a Drone upgrade before moving the siege. Balloons can't stack with Bombards or DLV Mortars (same formation class).

- **Rule:** Promote melee that will face crossbows/archers with Tortoise (+10 vs ranged attacks) before a siege.
  - **Why:** T67 Rome game, the user gave both Legions Tortoise after crossbows shredded the Tarsus attackers.
  - **Check:** Before pushing a city, look at the defenders in `get_units` threats; if ranged units defend, the next melee promotion goes to Tortoise.

- **Rule:** Pull ranged units below ~50 HP out of enemy reach before ending the turn; don't leave them on open ground next to enemy units.
  - **Why:** T56 Rome game, archer 720902 (36 HP) stayed on grass at (64,18) next to a Persian skirmisher after shooting, and died (first loss of the war).
  - **Check:** At end of turn, any archer under 50 HP within 2 tiles of an enemy moves back, or doesn't attack that turn so it can retreat.

## Diplomacy and threats

- **Rule:** Send a delegation the same turn you meet a civ, regardless of gold reserve.
  - **Why:** T27 Rome game, met Egypt and held the 25g delegation to protect the war-chest; on Deity the delegation's +3 nearly cancels the AI's built-in negative modifiers (user correction). Sent T28.
  - **Check:** After any first-meeting diplomacy popup, `send_diplomatic_action(player_id, "DIPLOMATIC_DELEGATION")` before ending the turn. Once you have the Diplomatic Service civic delegations are gone; send a Resident Embassy (50g) instead.

- **Rule:** Check neighbors' diplomatic state every ~5 turns early; treat Unfriendly as "war in 10-20 turns" and start defense prep right away.
  - **Why:** T18 Rome game, Persia (3x military, cities 4-8 tiles away) slid from Neutral to Unfriendly after I settled Ravenna near them, and I hadn't rechecked since T7 (user caught it).
  - **Check:** `get_diplomacy` state + military ratio. On Unfriendly with 2x+ military: walls (Masonry), ranged unit per border city, units on hills near likely approach, and fill the AI's agenda if cheap.

- **Rule:** Size the war-chest from the real purchase price; keep enough to insta-buy one ranged defender (~200g in the Ancient era).
  - **Why:** T21 Rome game, I called ~100g an emergency reserve, but an Archer costs 160g to buy (user correction).
  - **Check:** `get_city_production(city_id)` buy price for the defender you'd need, then hold that much plus a margin before spending on anything else. Exception: first-meet delegations (25g) always go out, even below the reserve.

- **Rule:** Declare friendship with every AI that is at Friendly status, unless it's a likely war target in the next ~30 turns. Friends can't declare war on you, which also stops pile-ons mid-war.
  - **Why:** T49 Rome game, mid-war with Persia; the user suggested befriending Egypt (1.5x our military) and it accepted. Per the user, the AI only accepts at Friendly; Neutral or Unfriendly will refuse (the tool lists `Can: Declare Friendship` even at Neutral, so don't trust that).
  - **Check:** At each ~5-turn diplomacy check, `get_diplomacy`; any non-target civ at FRIENDLY gets `send_diplomatic_action(..., "DECLARE_FRIENDSHIP")`. If Neutral, work toward Friendly (delegation, embassy, its agenda).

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
  - **Check:** Before calling it, `get_units` and confirm no unit with full moves still has a destination this turn.

- **Rule:** Read the user's map pins (tacks) at the start of each batch and after they mention one; they mark settle spots and plans.
  - **Why:** T55 Rome game, the user asked if I could see their tacks; they'd pinned the fresh-water settle tile (63,22).
  - **Check:** `run_lua` (context `ingame`): `for _,p in pairs(PlayerConfigurations[Game.GetLocalPlayer()]:GetMapPins()) do print(p:GetHexX(), p:GetHexY(), p:GetName(), p:GetIconName()) end`. `#pins` reports 0 even when pins exist, so iterate with `pairs`.

- **Rule:** Drop map pins on every target, attack tile and settle site I'm planning around, and name them.
  - **Why:** T68 Rome game, I read Tushpa's location from game data through the fog; the user only saw borders and couldn't tell where I meant.
  - **Check:** `run_lua` (context `ingame`): `local p=PlayerConfigurations[Game.GetLocalPlayer()]:GetMapPin(x,y); p:SetName("..."); p:SetIconName("ICON_MAP_PIN_STRENGTH"); p:SetVisibility(ChatTargetTypes.CHATTARGET_ALL); Network.BroadcastPlayerInfo()`. Read existing pins first so I don't overwrite the user's.

- **Rule:** After moving ships or scouts into unexplored areas, check `get_pending_diplomacy` before `end_turn`; a first-meet greeting opened mid-move can hang `end_turn` and black out the map.
  - **Why:** T122 Rome game, the galley met Australia during `civ orders`. The first `end_turn` forced past a units blocker and never returned, saving was disabled and the user had to reload; after the reload the map rendered black until the greeting was answered.
  - **Check:** `get_pending_diplomacy` after any exploration move; answer it, then delegation/embassy and luxury sales the same turn.

- **Rule:** Queue World Congress votes the turn before the session, before the `end_turn` call that opens it; votes queued after `end_turn` reports "World Congress fires this turn" are never cast.
  - **Why:** T138 Rome game, `end_turn` opened the session and returned, I queued votes (scientist patronage, Gypsum), and the retry ended the turn without them. Tea and B-on-Artists passed and none of our 708 favor (or free votes) was used.
  - **Check:** When `get_world_congress` shows 1 turn to the next session, read the agenda with `Game.GetWorldCongress():GetResolutions(Game.GetLocalPlayer())` (InGame) and `queue_wc_votes` before ending that turn. Afterwards confirm favor dropped.

- **Rule:** Never upvote a hostile emergency (Nuclear, Military, Religious, etc.) in a World Congress special session unless we want war with its target; voting yes made us a member, and members go to war with the target.
  - **Why:** T203 Rome game, I upvoted Egypt's Nuclear Emergency against Australia (our space rival) thinking it only isolated them; it passed and T204 opened with NEW_WAR: War with Australia (1 nuke in stock, GDRs, jets) mid space race.
  - **Check:** Read the emergency's `ExtraBuffs` (`Game.GetEmergencyManager():GetEmergencyInfoTable(me)` or the proposal's text) before voting; if it says members go to war, vote no or abstain. Special-session votes go through `WORLD_CONGRESS_DISCUSSION_VOTE` (Sender, Target, +/-votes), then `WORLD_CONGRESS_SUBMIT_TURN` and `ACTION_ENDTURN`, as the popup does.

- **Rule:** Size World Congress votes to beat the most any rival can afford, plus one; don't dump favor.
  - **Why:** T188 Rome game, I put 13 votes (468 favor) on Diplomatic Victory A-Rome; the user pointed out no AI could buy more than 8, so 9 votes (216 favor) would have won the same +4 DVP.
  - **Check:** Before `queue_wc_votes`, `run_lua` (InGame) `Players[i]:GetFavor()` for each rival, convert to max votes with the cost table from `get_world_congress` (1 free + cumulative costs), and buy max+1. Add more only if several rivals clearly back the same target (their votes add up).

- **Rule:** When a spy arrives in a new foreign city, run Gain Sources there before any offensive op (Steal Tech Boost, Siphon Funds, etc.).
  - **Why:** T144 Rome game, I sent recruit spy Ortensia straight into Steal Tech Boost in Sydney; the user said to gather sources first, which improves later ops in that city. The user then cancelled the running mission by selecting the spy unit and switched it to Gain Sources.
  - **Check:** `get_spies`; if the spy hasn't run GAIN_SOURCES in its current city, that's the mission to launch. A wrong mission can be cancelled from the spy unit (the user can do it in the UI).

- **Rule:** Leave the spy escape-route choice to the user in the game UI; don't send `SET_ESCAPE_ROUTE` or hide `/InGame/EspionageEscape` from Lua.
  - **Why:** T141 Rome game, I sent `PlayerOperations.SET_ESCAPE_ROUTE` (city center) and hid the EspionageEscape context by hand; the game crashed right after and T141's moves were lost.
  - **Check:** On a "Choose Escape Route" blocker, ask the user to pick it, then continue.

- **Rule:** Don't chain `end_turn` in the same command as purchases, attacks or other actions whose result matters; read their results first.
  - **Why:** T160 Rome game, a Bombard buy for the Edfu siege failed (another Bombard stood on the city tile) and the same command ended the turn, losing a turn of siege prep.
  - **Check:** `end_turn` runs in its own call, after every PURCHASED/attack/production line has been read.

- **Rule:** FireTuner doesn't work in hotseat, and probing it there crashes the game. Never send `LSQ:` (or anything past `APP:`) to the tuner unless it's a single-player game.
  - **Why:** 2026-12-13, two hotseat probes. In hotseat the tuner listens on 4319 (not 4318) and answers `APP:` as Civ 6, but `LSQ:` returns no Lua states and the game crashes right after (EXCEPTION_ACCESS_VIOLATION reading 0x0). It happened at the "Player 1's turn" curtain and again mid-turn on the map.
  - **Check:** A listener on 4319 instead of 4318 means a multiplayer/hotseat session: report it and stop. Multi-agent play needs the single-player puppeteer design in `docs/agent-vs-agent.md`.

- **Rule:** When `end_turn` pauses for diplomacy, resend all 5 reflection fields on the retry.
  - **Why:** T6 Rome game, the retry after a Persia greeting with empty reflections was rejected.
  - **Check:** Every `end_turn` call carries non-empty tactical/strategic/tooling/planning/hypothesis.
