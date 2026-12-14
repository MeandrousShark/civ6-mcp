You're working in the civ6-mcp repo (Python MCP server driving Civ 6 via FireTuner Lua; branch civ-daemon-and-tool-fixes). Offline only: do NOT run `civ`, the daemon, or touch the game; do NOT commit. Run `.venv/bin/python -m pytest -q` before reporting. No unicode em/en dashes in code, comments or docs. Short comments. Follow existing patterns (Lua builders in src/civ_mcp/lua/*.py, GameState methods in game_state.py, tools in server.py, narration in narrate.py, snapshot/tripwires in src/civ_mcp/scripting/snapshot.py, lupa-fake tests like tests/test_space_race.py, tests/test_wc_special_session.py). Tool-count asserts are in tests/test_mcp_sdk.py. Update AGENTS.md briefly for new/changed tools. Batch A (World Congress special sessions, skip exclude_ids) is already in the working tree uncommitted: build on it, don't revert it.

Game install for reading the game's own UI Lua (the best source for real API names): "~/.local/share/Steam/steamapps/common/Sid Meier's Civilization VI". rg it for each API before using it, and cite the file you copied a call from in your report. Mark anything you could not find there as unverified.

This is batch B: gaps found playing the endgame. Facts marked (live) were verified in the InGame Lua state.

1. Royal Society builder dump. New tool `builder_project_dump(unit_id)` (or an `action="project_production"` on unit_action if that fits the existing dispatch better): the builder must stand on a district tile whose city is building a project. (live) `UnitManager.CanStartCommand(u, UnitCommandTypes.PROJECT_PRODUCTION, nil, true)` then `UnitManager.RequestCommand(u, UnitCommandTypes.PROJECT_PRODUCTION)` in InGame. Once per city per turn; it spends a charge and adds a % of the project cost. Report project progress before/after and charges left. Refuse with a clear reason if CanStartCommand is false (not on a district, city not on a project, already dumped this turn if detectable).

2. Project progress in city tools. get_cities / get_city_production show for a city building a project: `bq:GetProjectProgress(idx)` / `bq:GetProjectCost(idx)` and turns left (live: `GameInfo.Projects[bq:GetCurrentProductionTypeHash()]`). Snapshot city lines should show "PROJECT_X 364/402 1t" instead of just the name.

3. City power. (live) `c:GetPower()` has IsFullyPowered, GetRequiredPower, GetFreePower, GetTemporaryPower, GetFreePowerSources, GetTemporaryPowerSources, GetRequiredPowerSources. Add power (have/need, sources) to get_cities output for cities that need power, and an UNPOWERED tripwire in the snapshot naming the city and shortfall, with an extra flag when that city is building a power-dependent project (Terrestrial Laser) since it won't progress the ship. Also list strategic fuel stock (coal, oil, uranium) on that line.

4. Amenities. get_cities shows amenities have/need (rg GetAmenitiesNeeded in the UI files for the pattern). New AMENITY_SHORT tripwire when 3+ cities are below need, with the count and total shortfall; and a per-turn diff note when the number of short cities jumps (it went 0 -> 13 when a war cancelled luxury trades and science dropped 15% with no warning).

5. Nukes: the jump scare. The user wants a loud alarm like the game's own siren.
   - NUKE_USED tripwire, printed FIRST in the snapshot and at the top of end_turn's result, as a banner:
     `☢️☢️☢️ NUCLEAR STRIKE ☢️☢️☢️` then a line "<attacker> nuked <city> (<owner>) at (x,y): <n> tiles of fallout" and "Nukes in stock: A n, B m". Emit a terminal bell `\a` in the CLI snapshot output only (not in MCP tool text).
   - Detection between turns: new fallout tiles vs the previous snapshot (rg HasFallout / GetFalloutTurnsRemaining / GetFalloutManager in the UI files for the plot API), clustered by distance, center = cluster centroid, victim = nearest city's owner. Attacker = a civ whose WMD count dropped since last snapshot (rg GetWMDs / GetWeaponCount), else "unknown". Blast radius 1 vs 2 -> nuclear vs thermonuclear. If any fallout tile is inside our borders, the banner says WE were hit and goes above everything.
   - Also add to get_diplomacy (or a compact line in the snapshot) each civ's WMD stock and a who-is-at-war-with-whom list (`Players[i]:GetDiplomacy():IsAtWarWith(j)`). Only for met civs.

6. Spy capacity: get_spies shows "N/M spies" using (live) `Players[me]:GetDiplomacy():GetSpyCapacity()`, and a SPY_SLOT_OPEN tripwire when spies < capacity.

Tests for each with lupa fakes. Report concisely: files changed, tool signatures, tests added, suite result, unverified API calls.
