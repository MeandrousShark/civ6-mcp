# Scripted play (civ daemon)

How to play when the `civ` daemon is in use instead of the MCP tools. Setup and
command reference: `docs/scripted-play.md`. Game rules and strategy still come
from `CLAUDE.md`, `deity-playbook.md` and `lessons.md`.

Don't run the daemon and the MCP server against the same game at once; they
would both drive the one FireTuner connection. An enabled but idle MCP server
counts: its popup watcher connects on its own, so disable it first (see
`docs/scripted-play.md`). Restart the daemon after any code change.

## Turn flow

1. `civ snapshot`: overview, cities, units, threats, the AI-turn diff and
   tripwires in one call. Tripwires are printed first; read them before
   planning.
   Then the every-turn checks the snapshot doesn't cover:
   - `get_pending_diplomacy` and `get_pending_trades`: diplomacy is ours to
     handle, never hand it to the user.
   - `get_builder_tasks` when the plan has `builders: "manual"`: dispatch every
     idle builder, top priority first (and right after capturing a city).
   - A tech AND a civic are both in progress (an empty civic queue leaves
     culture idle with no blocker).
2. If `civ review` says a review is due (every 5 turns, or a trigger below
   fired), do the strategic review first.
3. Plan and script in one step: write the turn plan (it becomes the diary's
   `planning`/`tactical` text), then one script for the routine phase.
4. `civ run <script> --gold-cap N`: executes with rails and prints a report.
5. Handle what the report hands back: aborted chains, refused calls, anything
   in a hot zone. Replan only those.
6. Combat as individual `civ call unit_action ...` calls (see below).
7. `civ call end_turn tactical=... strategic=... tooling=... planning=... hypothesis=...`
8. Clear blockers it returns (diplomacy, promotions, governors, envoys) with
   individual calls, then call `end_turn` again.

## Script or individual call

**If a step's outcome changes what the next step should be, use an individual
call. Otherwise script it.**

- Script: builders, city production, research/civics, trade routes,
  fortify/heal/alert, marches between known tiles, retreating wounded units,
  end-of-turn safety checks (siege ring, wounded in range).
- Individual: attacks, the melee hit that takes a city, any move next to an
  enemy where a bad roll means pulling back, first-contact diplomacy.
- Hybrid war turn (the usual case): scripted approach, individual attacks with
  a fresh look between them, scripted cleanup.
- Tripwires (`ENEMY_NEAR_CITY`, `NEW_WAR`, `CITY_LOST`, `CITY_DAMAGED`,
  `WOUNDED_EXPOSED`, `LOYALTY_RISK`, `CAVALRY_EXPOSED`) flip their area to
  individual calls. Scripts skip anything inside the snapshot's `hot_zones`.
- Empire-wide tripwires get handled before the routine script: `NUKE_USED`
  (printed first as a banner: stop and re-plan, check our cities and every
  civ's nuke stock), `REACTOR_ACCIDENT` (fallout next to a nuclear plant
  with no nuke launched: move units and builders off it, check our
  reactors' age), `UNPOWERED` (fix power before a powered project like
  the Terrestrial Laser), `AMENITY_SHORT` (trade or build for amenities),
  `SPY_SLOT_OPEN` (build or buy a spy), `SOCIETY_DISCOVERED` (a secret society
  found: decide whether to join with `appoint_governor`; joining is permanent
  and only one society ever), `IDLE_BUILDER` (give each one a job this turn),
  `NEW_UNIT` (marching orders before any `skip_remaining_units`),
  `ERA_DARK_RISK` (schedule the cheapest moments in the next 3-5 turns),
  `GOODY_HUT` (send the nearest scout or spare unit).

## Writing scripts

- `civ` and `Abort` are injected. Wrap each unit or city in
  `with civ.chain("label"):` so one surprise stops only that chain.
- Guard assumptions with `require(cond, msg)` from `civ_mcp.scripting.helpers`
  (unit still there, still has moves, target tile still empty, tile not hot).
- Re-issue every multi-turn move each turn; standing orders do this for marches.
- Encode `lessons.md` checks as helpers instead of remembering them:
  `siege_ring_gaps`, `river_safe_tiles`, `wounded_exposed`, `in_hot_zone`.
  When a new lesson is a mechanical check, add a helper for it.
- Try a new or risky script with `--dry-run` first.

## Rails

Inside `civ run`, unless `--allow-destructive` is passed: no `end_turn`, no
unit delete, no raze, no war declarations or denouncements, no trade sends, no
save loading or game restarts. `--gold-cap N` limits total gold spending per run (accepted trades and
policy changes count, measured as the drop in gold). Write Lua
(`civ.lua(..., readonly=False)`) is allowed in scripts on purpose, since the
pillage and empty-city attack recipes in `lessons.md` need it; it bypasses
every rail, so keep it to those recipes and dry-run refuses it.
Before a run, a save is made where the platform supports it; on Linux the
game's latest AutoSave is the rollback point.

## Standing orders

The plan file (`civ plan show`) holds city build queues, research/civic queues,
builder automation and unit marches. `civ orders` applies them. Keep it
current: most turns' scripts should be "apply orders + a few deltas".

## Strategic review (every 5 turns, plus triggers)

Triggers for an off-cycle review: war declared on or by us, a city captured or
lost, a new era, a victory-proximity warning, a closing door within 10 turns.

`civ review` prints the inputs. Update the plan's `strategy` section:

- **Victory shortlist:** every viable path with a confidence and the evidence
  (campus adjacency, wonders in reach, religion founded or not, allies, terrain).
  Early game this stays a ranked list; expansion, science and gold serve all paths.
- **Closing doors:** decisions that expire whether or not we decide. Religion
  (Great Prophet pool, about T30-60 on Deity), key wonders, early-war windows
  against a boxing-in neighbor. Each gets a deadline turn and a decision.
- **Commit window:** around the end of the Medieval era (about T100-120), the
  shortlist leader becomes the committed path. Record it in `commit_window`.
- **Rival threats:** each rival's closest victory and what stops it.
- Spy count vs `GetSpyCapacity()`, governor points, unspent faith/gold.
- Tile swap audit: tiles a city owns in ring 4+ (unworkable) that another of our
  cities could work; swap them over (`swap_tile`).
- Citizen audit (`get_citizen_audit`): every city on food + production focus;
  lock clearly better free tiles (`lock_tile`). A citizen eats 2 food, so a
  tile's value is its yield beyond those 2 food.
- Re-check the deity-playbook benchmarks and the 10/20/30-turn checkpoints
  from `CLAUDE.md` that fall due.

The user checks in every 10 turns, so every second review is also the
check-in report: shortlist and confidence changes, closing doors, benchmark
status vs Deity targets, and the plan for the next 10 turns.

## Measuring

`civ stats --last 10` shows seconds per turn (model vs tool time), calls per
turn and the city benchmarks. Check it at check-ins; if turns get faster but
benchmarks slip, slow down and play more turns by hand.
