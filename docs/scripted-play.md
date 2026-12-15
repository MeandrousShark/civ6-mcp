# Scripted play: the `civ` daemon and client

An alternative to the MCP tools for an agent with a shell. A daemon holds the
FireTuner connection and serves every MCP tool over a unix socket; the agent
runs one-off calls with the `civ` CLI and writes Python scripts for whole turn
phases. That cuts model round-trips from about 16 per turn to about 4.

Play guidance (turn flow, when to script, reviews): `rules/scripted-play.md`.

## Setup

```sh
uv sync              # installs the `civ` command
civ daemon start     # background; logs to $CIV_SCRIPTING_DIR/daemon.log
civ daemon status
civ daemon stop
```

`civ daemon run` stays in the foreground. Start the game (with `EnableTuner=1`)
before calling anything; the daemon reconnects on each call like the MCP server.

Restart the daemon (`civ daemon stop`, then `start`) after pulling or editing
code. It imports the package once, so tool fixes don't load until then.
Reloading a save doesn't need a restart.

Paths: state (plan file, `calls.jsonl`, snapshots, daemon log) lives in
`CIV_SCRIPTING_DIR`, which defaults to `~/.civ6-mcp/scripting/`. On this
machine it is set to `.civ-scripting/` in the repo (gitignored) from the fish
and bash startup files, so sandboxed agents can write the plan file. The daemon
and the client must see the same value. The socket is
`$XDG_RUNTIME_DIR/civ6-mcp/daemon.sock` (`CIV_DAEMON_SOCK` overrides).

### Don't run it next to the MCP server

Don't run the MCP server against the same game at the same time. The daemon
enters the same lifespan (telemetry, popup watcher, camera, game-over watchdog),
so the two would duplicate those services and share one FireTuner port.

Just having the MCP server enabled is enough to clash: its popup watcher
connects to the game within about 0.5s of the server starting, with no tool
calls at all. Before `civ daemon start`, disable the civ6 server in every
client that loads it (in Claude Code: `/mcp`, then disable it), or close those
sessions.

### Sandboxed agents (Codex and similar)

- Start the daemon outside the agent's sandbox (a normal terminal, or ask the
  user). It needs a localhost TCP connection to FireTuner and writes telemetry
  and the diary under `~/.civ6-mcp/`, which a workspace-write sandbox blocks.
- Inside the sandbox the agent only runs `civ` client commands. Those need the
  unix socket and write access to `CIV_SCRIPTING_DIR` (the repo, so already
  writable). The socket path has not been tested under Codex's sandbox yet; if
  `civ daemon status` can't reach it, set `CIV_DAEMON_SOCK` to a path inside the
  repo for both the daemon and the client.
- Use `.venv/bin/civ` if `civ` isn't on the sandbox's PATH.

## Commands

| Command | What it does |
|---|---|
| `civ tools [--filter S]` | List every tool with its parameters |
| `civ call TOOL k=v ...` | Call any MCP tool, e.g. `civ call unit_action unit_id=65538 action=attack target_x=15 target_y=10`. `--json '{...}'` for long values |
| `civ q METHOD k=v ...` | Run a GameState read method, print JSON (`civ q get_units`) |
| `civ lua CODE [--ingame] [--write]` | Run Lua; GameCore read-only by default |
| `civ snapshot [--json]` | Turn-start report: overview, cities, units, threats, AI-turn diff, tripwires, hot zones |
| `civ run FILE [--dry-run] [--gold-cap N] [--allow-destructive] [--no-save]` | Run a script with rails and print its report |
| `civ plan [show\|path\|init]` | The per-game plan file (strategy + standing orders) |
| `civ plan user-units [list\|add\|remove] [ID ...]` | Units the user drives by hand; orders, `civ skip` and `move_and_verify` leave them alone. `add` creates the plan file if the game has none |
| `civ orders [--dry-run]` | Apply standing orders (city queues, research, builders, marches) |
| `civ skip [--exclude ID ...]` | Skip every unit with moves left except user units (drops user ids of units that are gone) |
| `civ dump-projects [--dry-run] [--max-turns N]` | Needs the Royal Society (prints `SKIP: no Royal Society` otherwise). Plans all project cities at once: each builder with charges (reachable within N turns, default 2) goes to at most one city, fewest turns first, onto the project's district or a free tile next to it if a civilian holds it, and dumps all its charges (`unit_action project_production`) when it's on the tile with moves left. `--dry-run` prints the plan only |
| `civ review` | Inputs for the 5-turn strategic review |
| `civ stats [--game G] [--last N]` | Seconds per turn (model vs tool), calls per turn, city benchmarks |
| `civ stats --tokens [--game G] [--last N] [--transcripts DIR] [--codex-logs DIR] [--gemini-logs DIR]` | Token usage per turn from Claude Code transcripts (main and subagents), codex and gemini logs; see below |

`civ stats --tokens` reads the game's tool-call logs for the turn timeline and joins token usage to it. Analytics only.

- Sources: Claude Code transcripts (main session and `subagents/`; default dir is the project's folder under `~/.claude/projects`, override with `--transcripts` or `CIV_TRANSCRIPTS_DIR`), codex-agent logs (`--codex-logs` / `CIV_CODEX_LOGS_DIR`, default `~/.local/state/codex-agent`, one total per run) and gemini-agent logs (`--gemini-logs` / `CIV_GEMINI_LOGS_DIR`; they carry no counts, so runs show as tokens unknown).
- `--game` must match the game id exactly. `--last N` limits the turn tables (totals, batches, top turns); the "Outside game" line always covers the whole game.
- Tokens count as play when a game tool call is running or ended less than 600s before. A successful `end_turn` ("Turn A -> B") belongs to turn A while it runs and turn B after. Tokens in the game's dates with no such call are "outside game" (coding sessions) and left out of the tables. Malformed rows are skipped and counted in the footer.

## Scripts

`civ run` injects `civ` (a connected `civ_mcp.scripting.Civ`) and `Abort`:

```python
from civ_mcp.scripting.helpers import in_hot_zone, require

rep = civ.snapshot()
for u in civ.units():
    if u.unit_type != "UNIT_ARCHER":
        continue
    with civ.chain(f"archer {u.unit_id}"):
        require(u.moves_remaining > 0, "no moves")
        require(not in_hot_zone(rep, u.x, u.y, civ), "in a hot zone")
        civ.tool("unit_action", unit_id=u.unit_id, action="fortify")
```

- `civ.tool(name, **params)` returns the tool's text, exactly as over MCP.
- `civ.q(method, **params)` returns structured data with attribute access.
- `civ.lua(code, context="gamecore", readonly=True)` returns output lines.
- Shortcuts: `overview()`, `units()`, `cities()`, `threats()`,
  `builder_tasks()`, `snapshot()`, `identity()`.
- `with civ.chain("label"):` catches `Abort`, refused calls and daemon errors
  for that block only, records them, and lets the script continue.
- Helpers (`civ_mcp.scripting.helpers`): `require`, `in_hot_zone`,
  `hot_zone_hits`, `wounded_exposed`, `siege_ring_gaps`, `river_safe_tiles`,
  `move_and_verify` (refuses user units), `user_units`,
  `require_not_user_unit`, `skip_rest` (skip_remaining_units minus user units).

### Rails

Active only inside `civ run` (and `civ orders`):

- Blocked unless `--allow-destructive`: `end_turn`, tools marked destructive
  (restart, load, kill), unit `delete`, city `raze`, war declarations and
  denouncements, `propose_trade` sends, `reject_great_person`.
- `--gold-cap N`: total gold a run may spend (purchases, tiles, patronage,
  upgrades, delegations/embassies). Faith purchases don't count.
- `--dry-run`: writes are recorded, not executed; read-only Lua still runs.
- A save is made before the run where the platform supports custom saves
  (`0_MCPPRE_NNNN`, last 3 kept). On Linux these silently fail, so the game's
  latest AutoSave is the rollback point.

## Snapshot and tripwires

`civ snapshot` makes about 18 Lua round-trips (one more for fuel stock when a city is unpowered). Distances come from the game's
`Map.GetPlotDistance`, not Python math, since the map is an offset hex grid.
The same call reads the map size and east-west wrap into `report["map"]`, which
the Python fallback distance checks use.

- **AI-turn diff:** the daemon snapshots right before `end_turn`; the next
  snapshot compares against it (units lost or damaged, cities lost or damaged,
  pillage, loyalty, new wars, diplomatic changes, new threats, rival military
  jumps) and includes `end_turn`'s own event text. If an `end_turn` was
  blocked and retried, the diff can span two turns; `report["diff_since_turn"]`
  says which turn it starts from.
- **Tripwires:** `ENEMY_NEAR_CITY`, `NEW_WAR`, `CITY_LOST`, `CITY_DAMAGED`,
  `LOYALTY_RISK`, `WOUNDED_EXPOSED`, plus `UNPOWERED` (city short of power,
  with fuel stock; flags a Terrestrial Laser that won't add light years),
  `AMENITY_SHORT` (3+ cities below amenity need), `SPY_SLOT_OPEN` and
  `SOCIETY_DISCOVERED` (Secret Societies mode: a society was discovered; join
  by appointing its governor, permanent and one only), `ERA_DARK_RISK` (era
  score below the Dark Age threshold, any turn, with cheap moments listed),
  `CAVALRY_EXPOSED` (our cavalry within 2 tiles of a hostile anti-cavalry
  unit), `GOODY_HUT` (a revealed hut within 4 tiles of one of our land units).
  Two compare against the stored pre-`end_turn` snapshot: `NEW_UNIT` (our
  military units that weren't there last turn: give them orders before
  skipping) and `IDLE_BUILDER` (builders that ended last turn on the tile and
  with the charges they started it with; it needs a snapshot taken earlier in
  that turn, so it stays quiet after a daemon restart).
  Printed first.
- **Huts and pins:** the report lists revealed goody huts within 8 tiles of
  our units (nearest unit and nearest scout) and the user's map pins.
- **Script helpers:** `idle_builders(report)` (builders with charges and moves
  left) and `cavalry_exposed(report)` in `civ_mcp.scripting.helpers`, for
  end-of-turn checks.
- **Nuclear strikes:** only fallout on plots we have revealed is read. A tile
  is new when its fallout turns went up since the stored snapshot and we could
  see it then (or it was just revealed at a full WMD fallout duration). New
  tiles are clustered into blasts; fallout turns above the nuclear duration
  mean thermonuclear, and a wide nuclear-length blast is labeled "2 or more
  nuclear"; touching nuclear and thermonuclear fallout split into two blasts.
  Each blast is then classed, accident evidence first:
  - `REACTOR_ACCIDENT` (below) wins whenever there is accident evidence.
  - `NUKE_USED` (siren) when a met civ's nuclear or thermonuclear stock
    dropped (compared per kind; unreadable counts never implicate anyone), or
    when it landed in our borders. It prints as a `☢️☢️☢️ NUCLEAR STRIKE ☢️☢️☢️` banner above
    everything, says so when we were hit, lists every met civ's stock (0 and
    unknown included), and the text-mode `civ snapshot` rings the terminal bell.
  - `REACTOR_ACCIDENT` tripwire (no siren) when a revealed Nuclear Power Plant
    is within 2 tiles of the blast center, now or in the baseline (a meltdown
    can destroy it), or a nuclear accident notification is up.
  - `FALLOUT_UNEXPLAINED` diff note for anything else.

  A failed fallout scan is never stored as the baseline (the previous good one
  is kept) and never compared: that look gets only a quiet `NUKE_WATCH` note. A `Nukes in stock | Wars` line follows the era line when anyone
  holds nukes or met civs are at war.
- **Diff notes:** `AMENITY_JUMP` when 3+ more cities fall below amenity need
  than last turn (a war cancelling luxury trades does this), counting only
  cities whose amenities were readable last time. `FALLOUT_UNEXPLAINED` (above).
- **Hot zones:** radius 2 around hostile units, radius 3 around damaged cities.
  Standing orders skip builder tasks and marches inside them. If the exact Lua
  check fails, the hot-zone test falls back to a box test that over-reports.

## Plan file

`civ plan init` creates `plan_<game_id>.json` in the state dir with a
`strategy` section (victory shortlist with confidence and evidence, closing
doors with deadlines, rival threats, commit window, review cadence) and
standing orders (`city_queues`, `research_queue`, `civic_queue`,
`builders: "auto"`, `unit_orders` with `march`/`fortify`/`alert`/`sleep`,
`user_units: [ids]`, `builders_to_projects: true|false`).
Edit it directly; `civ orders` pops queue entries as they're used and re-sends
marches every turn until the unit arrives.

- `user_units`: `civ orders` and `civ skip` leave them alone (orders are kept)
  and drop ids of units that no longer exist, with a note. Ids are only
  dropped after a unit read that confirmed it completed; on a timeout or
  partial reply every id stays.
- A plan file that exists but can't be read or parsed stops `civ orders`,
  `civ skip` and `civ dump-projects` instead of loading as an empty plan, so
  user units are never skipped by accident.
- `builders_to_projects`: `civ orders` runs the `civ dump-projects` pass
  before builder tasks; builders it uses don't get tasks. It ignores hot
  zones, so turn it off during a war near the project cities.

## Measuring

Every daemon call is logged to the same telemetry as the MCP server, plus
`$CIV_SCRIPTING_DIR/calls.jsonl` (tagged `cli` or `script:<run_id>`), so
`civ stats` can tell model time from script time.

## Connection change

`connection.py` no longer waits 0.1s before and 0.2s after every Lua call. Each
chunk is wrapped in a function framed by per-call BEGIN/DONE markers: only
output between our markers is returned, and reading ends at DONE. This speeds
up the MCP server too.

- **Settle gap:** InGame commands (`RequestOperation`) are applied by the game
  core a little later, and tools like `move_unit` and `set_city_production`
  read the result back right away. The old drains hid that, so a call that
  follows a mutating UI-state call waits until 0.25s have passed since it.
  A UI-state chunk counts as mutating if it calls `.Verb(` or `:Verb(` with a
  verb like Request, Send, Set, Add, Remove, Dismiss or Close
  (`_MUTATION_RE`); InGame reads and GameCore calls don't trigger the wait.
  Calls to other UI states (popups) always do.
  Many read tools run in the UI state, so settling after every UI call cost
  about 75% of a snapshot. `CIV_MCP_SETTLE_S` tunes it;
  lower it only after a live check that move and production readbacks still
  report correctly.
- **After a timeout:** if a call ends without its DONE marker, the next call
  first drains for 0.1s (the old behavior), so late output or a late `ERR:`
  can't land in an unrelated call.
- `CIV_MCP_LEGACY_DRAIN=1` restores the old timed drains entirely.

## Diplomacy queue guard

Trade calls run as separate paced steps (`src/civ_mcp/trade_flow.py`): open
the session, wait for the AI's acknowledgement, send the deal, wait for the
answer, then close. After every trade call and before every `end_turn`, the
tools check for an AI diplomacy request queued toward us that never started
(`DiplomacyManager.HasQueuedSession` plus the game's `DiplomacyManager.csv`).
That state hangs the AI's next turn, so `end_turn` refuses with "reload the
last autosave before ending the turn".

`propose_trade` (send mode) follows the deal screen
(`DLC/Expansion2/UI/Replacements/DiplomacyDealView.lua`) and only ever accepts
the exact terms of the deal this call built:

- It sends INSPECT first, as the screen's auto-propose does (lines 144-195),
  and waits for the processed answer. The send chunk prints the keys of the
  deal it built (`SIDE|KIND|amount|name|duration`) and sends nothing if they
  differ from the request, durations included. Only gold, gold per turn,
  resources, favor and Open Borders can be verified; any other item is
  refused before anything is sent.
- An INSPECT refusal (REJECTED or EQUALIZE_FAILED) ends the call with
  `REJECTED`. The screen hides Accept and Propose after a refusal against an
  AI (the `cantAccept` test, lines 441-448); the REJECTED to PROPOSED branch
  at lines 530-535 is reachable only against a human opponent.
- On ACCEPTED, the accept chunk compares the incoming deal with the built keys
  as a multiset (durations too) and calls `DealManager.AreWorkingDealsEqual`
  (the screen's own check before `SendWorkingDeal(ACCEPTED)`, lines 536-545);
  any difference sends nothing. The screen copies the AI's answer into the
  outgoing deal, so that call alone would be circular; the built keys are the
  real reference.
- An ADJUSTED answer is always a counter, even when its terms match the
  built ones, and so is any incoming deal that differs: the call returns
  `COUNTER|...` with its terms (or "terms unreadable" when the game left none)
  and accepts nothing. This is our stricter policy, not the UI's: the screen
  accepts an ADJUSTED answer when `AreWorkingDealsEqual` holds
  (DiplomacyDealView.lua:537), but an ADJUSTED answer means the AI changed the
  deal, so a human should look at it first. To take
  it, send the trade again with the counter's terms. The accept chunk cannot
  run without the built terms (it prints `ERR:NO_EXPECTED_TERMS` and sends
  nothing), and a failed or empty read of the incoming deal stops the call with an
  error instead of looking like "nothing incoming" (only an explicit
  `NO_INCOMING` line allows the PROPOSED second statement).
- Only when INSPECT was accepted with nothing incoming does it send PROPOSED
  as a second statement; that answer is held to the same rule, and an AI that
  enacts the deal by itself is confirmed from state changes.
- It never sends or accepts while `HasPendingDeal` is true (it waits a few
  seconds, then refuses). A bare first-statement PROPOSED is what left the
  AI's reply pending in the live test.

- An AI reply logged "Adding to pending" with no later "Processing Statement"
  with the same turn, sender, receiver, initiator, type, subtype and response
  (seen live: America's POSITIVE after a proposed deal) also makes `end_turn` refuse, even though the
  CSV alone is otherwise warn-only. Only replies to exchanges we started count.
  Rows written since a trade call armed the watch count; the watch is not
  marked when the server starts, so if no trade call or load has marked it in
  this process (the MCP restarted with the game running) the current turn's
  rows anywhere in the log count while the Lua recorder is installed, but only
  block `end_turn` when the game backs them up for that same AI (an open
  session with it or a pending deal with it; `HasQueuedSession` is global and
  never counts); otherwise a warning is logged, since the
  log survives loads and a same-turn reload can leave an old row behind. After a load
  nothing earlier counts. While such a reply is pending the trade flow keeps
  polling, and a pending check runs right before every CloseSession, close
  retry, deal clear and view close (the sweep lists sessions in Lua and closes
  each from Python), as does every diplomacy-view close command (the delayed close, the pre-end-turn close, and each state attempt and the InGame fallback inside the close helper). Nothing is closed, and `end_turn` refuses before the sweep
  and again after it. If it never clears, wait, answer it in the diplomacy
  screen, or reload the last autosave.
  Known limit: `GameConnection._execute_and_collect` (connection.py) resends a
  command once after reconnecting a dead socket, and that resend does not
  re-run the guard, so a reply that lands exactly across a reconnect can still
  see a view-close command sent twice. Restructuring the connection for it was
  judged out of scope.
- `CIV_MCP_DIPLOMACY_LOG` sets the CSV path; otherwise the newest of the
  Proton, Windows and macOS log paths is used. A missing log just means the
  CSV half of the check finds nothing.
- `CIV_MCP_SKIP_DIPLOMACY_QUEUE_CHECK=1` turns the check off, for false
  positives.

## Known issues

Open as of the end of the Rome game (T213); tool-fix batches B and C
(December 2026) didn't cover these.

- `assign_governor` can't target a city-state (for Amani); assign her in the
  game UI or with Lua where `PARAM_PLAYER_ONE` is the city-state's owner.
- A `march` standing order reports OK for a target the unit can't reach (for
  example a sea-domain admiral sent inland). Check with
  `get_pathing_estimate` first.
- A march's `then` action fires the turn after arrival, not on arrival with
  moves left.
- A move onto a tile with any foreign unit, including an ally's, is sent with
  the attack modifier and reported as `CAPTURE_MOVE`.
- `get_world_congress` can't show the agenda before the session opens; read it
  with `Game.GetWorldCongress():GetResolutions(Game.GetLocalPlayer())`
  (InGame) the turn before (see `rules/lessons.md`).
- `get_builder_tasks` can suggest mines on forested or rainforest hills.
- `Plan.load` crashes if `commit_window` in the plan file isn't an object.

## Dev notes

- `docs/notes/batch-b-spec.md` and `batch-c-spec.md`: the coder briefs for the
  post-Rome tool-fix batches (B: space, power, amenities, nuke alarm, spy
  capacity; C: user units, project dumps, city names, policy and Great People
  info, corps and levies). Both shipped; kept as a record of the asks.
- `docs/notes/rome-endgame-turn.sh`: the turn helper used in the Rome endgame,
  kept for reference. Its pieces are now `civ skip`, `civ dump-projects` and
  the plan's `user_units` list.
