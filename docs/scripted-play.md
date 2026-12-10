# Scripted play: the `civ` daemon and client

An alternative to the MCP tools for an agent with a shell. A daemon holds the
FireTuner connection and serves every MCP tool over a unix socket; the agent
runs one-off calls with the `civ` CLI and writes Python scripts for whole turn
phases. That cuts model round-trips from about 16 per turn to about 4.

Play guidance (turn flow, when to script, reviews): `.claude/rules/scripted-play.md`.

## Setup

```sh
uv sync              # installs the `civ` command
civ daemon start     # background; logs to ~/.civ6-mcp/scripting/daemon.log
civ daemon status
civ daemon stop
```

`civ daemon run` stays in the foreground. Start the game (with `EnableTuner=1`)
before calling anything; the daemon reconnects on each call like the MCP server.

Don't run the MCP server against the same game at the same time. The daemon
enters the same lifespan (telemetry, popup watcher, camera, game-over watchdog),
so the two would duplicate those services and share one FireTuner port.

Paths: state lives in `~/.civ6-mcp/scripting/` (`CIV_SCRIPTING_DIR` overrides).
The socket is `$XDG_RUNTIME_DIR/civ6-mcp/daemon.sock` (`CIV_DAEMON_SOCK` overrides).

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
| `civ orders [--dry-run]` | Apply standing orders (city queues, research, builders, marches) |
| `civ review` | Inputs for the 5-turn strategic review |
| `civ stats [--game G] [--last N]` | Seconds per turn (model vs tool), calls per turn, city benchmarks |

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
  `move_and_verify`.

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

`civ snapshot` makes about 8 Lua round-trips. Distances come from the game's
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
  `LOYALTY_RISK`, `WOUNDED_EXPOSED`. Printed first.
- **Hot zones:** radius 2 around hostile units, radius 3 around damaged cities.
  Standing orders skip builder tasks and marches inside them. If the exact Lua
  check fails, the hot-zone test falls back to a box test that over-reports.

## Plan file

`civ plan init` creates `plan_<game_id>.json` in the state dir with a
`strategy` section (victory shortlist with confidence and evidence, closing
doors with deadlines, rival threats, commit window, review cadence) and
standing orders (`city_queues`, `research_queue`, `civic_queue`,
`builders: "auto"`, `unit_orders` with `march`/`fortify`/`alert`/`sleep`).
Edit it directly; `civ orders` pops queue entries as they're used and re-sends
marches every turn until the unit arrives.

## Measuring

Every daemon call is logged to the same telemetry as the MCP server, plus
`~/.civ6-mcp/scripting/calls.jsonl` (tagged `cli` or `script:<run_id>`), so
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
