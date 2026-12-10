"""Cross-module test: real daemon + snapshot + store + client + orders.

The unit tests for each module fake the others. Here only the game is fake:
a small world built from the real model dataclasses, and tool functions that
mutate it. Everything else is the shipping code, talking over a unix socket.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Optional

import lupa.lua51 as lua51
import pytest
from mcp.types import ToolAnnotations

from civ_mcp.lua import models as lq
from civ_mcp.scripting import orders, snapshot
from civ_mcp.scripting.client import Civ
from civ_mcp.scripting.daemon import Dispatcher, run_server
from civ_mcp.scripting.errors import DaemonError

ME = 0
BARB = 63


def _unit(uid, name, x, y, hp=100, cs=20, moves=2):
    return lq.UnitInfo(
        unit_id=uid, unit_index=uid % 65536, name=name, unit_type=f"UNIT_{name.upper()}",
        x=x, y=y, moves_remaining=moves, max_moves=2, health=hp, max_health=100,
        combat_strength=cs,
    )


class World:
    """Mutable fake game state, read by FakeGS and changed by fake tools."""

    def __init__(self) -> None:
        self.turn = 20
        self.gold = 300.0
        self.research = ""
        self.units = {
            65536: _unit(65536, "Warrior", 10, 10),
            65537: _unit(65537, "Builder", 11, 10, cs=0),
            65538: _unit(65538, "Archer", 14, 10, hp=40),
        }
        self.building = {1: "NONE"}
        self.threats = [
            lq.ThreatInfo(
                unit_type="UNIT_SPEARMAN", x=15, y=10, hp=100, max_hp=100,
                combat_strength=25, ranged_strength=0, distance=1,
                owner_id=BARB, owner_name="Barbarian", unit_id=7,
            )
        ]
        self.tasks = [
            lq.BuilderTask(priority="high", x=12, y=10, improvement="IMPROVEMENT_FARM",
                           resource="", resource_class="", city_name="Roma"),
            # Inside the barbarian's hot zone, must be skipped.
            lq.BuilderTask(priority="urgent", x=15, y=11, improvement="IMPROVEMENT_MINE",
                           resource="IRON", resource_class="strategic", city_name="Roma"),
        ]


def _hex(ax, ay, bx, by):
    # Odd-r offset distance; good enough for a fake game.
    def cube(x, y):
        q = x - (y - (y & 1)) // 2
        return q, y, -q - y

    a, b = cube(ax, ay), cube(bx, by)
    return max(abs(a[i] - b[i]) for i in range(3))


class FakeConn:
    """Runs GameCore Lua for real (Lua 5.1) with Map.GetPlotDistance stubbed."""

    def __init__(self, world: World) -> None:
        self.world = world

    async def execute_read(self, code: str, timeout: float = 5.0) -> list[str]:
        out: list[str] = []
        rt = lua51.LuaRuntime()
        g = rt.globals()
        g.print = lambda *a: out.append("\t".join(str(x) for x in a))
        g.Map = rt.table_from({"GetPlotDistance": lambda ax, ay, bx, by: _hex(ax, ay, bx, by)})
        rt.execute(code)
        if "---END---" in out:
            out = out[: out.index("---END---")]
        return out

    async def execute_write(self, code: str, timeout: float = 5.0) -> list[str]:
        return ["---END---"]


class FakeGS:
    def __init__(self, world: World) -> None:
        self.w = world
        self.conn = FakeConn(world)

    async def get_game_identity(self):
        return ("rome", 1)

    async def get_game_overview(self):
        return lq.GameOverview(
            turn=self.w.turn, player_id=ME, civ_name="Rome", leader_name="Trajan",
            gold=self.w.gold, gold_per_turn=5, science_yield=10, culture_yield=5,
            faith=1, current_research=self.w.research, current_civic="CIVIC_X",
            num_cities=1, num_units=len(self.w.units),
        )

    async def get_units(self):
        return list(self.w.units.values())

    async def get_cities(self):
        city = lq.CityInfo(
            city_id=1, name="Roma", x=10, y=9, population=4, food=3, production=5,
            gold=2, science=2, culture=1, faith=0, housing=6, amenities=1,
            turns_to_grow=6, currently_building=self.w.building[1],
            garrison_hp=200, garrison_max_hp=200,
        )
        return [city], []

    async def get_threat_scan(self):
        return list(self.w.threats)

    async def get_diplomacy(self):
        return []

    async def get_notifications(self):
        return []

    async def get_builder_tasks(self):
        b = self.w.units[65537]
        info = lq.BuilderInfo(unit_id=b.unit_id, unit_index=b.unit_index, x=b.x, y=b.y,
                              charges=3, moves=b.moves_remaining)
        return list(self.w.tasks), [info]


def make_tools(w: World) -> list[SimpleNamespace]:
    log: list[tuple] = []

    async def unit_action(ctx, unit_id: int, action: str, target_x: Optional[int] = None,
                          target_y: Optional[int] = None, improvement: Optional[str] = None) -> str:
        log.append(("unit_action", unit_id, action, target_x, target_y, improvement))
        u = w.units[unit_id]
        if action == "move":
            w.units[unit_id] = _unit(u.unit_id, u.name, target_x, target_y, u.health,
                                     u.combat_strength, moves=0)
        return f"OK {action}"

    async def set_city_production(ctx, city_id: int, item_type: str, item_name: str,
                                  target_x: Optional[int] = None,
                                  target_y: Optional[int] = None) -> str:
        log.append(("set_city_production", city_id, item_name))
        if item_name == "BUILDING_BOGUS":
            return "Error: cannot build BUILDING_BOGUS"
        w.building[city_id] = item_name
        return f"Producing {item_name}"

    async def set_research(ctx, tech_or_civic: str, category: str = "tech") -> str:
        log.append(("set_research", tech_or_civic, category))
        if category == "tech":
            w.research = tech_or_civic
        return f"Researching {tech_or_civic}"

    async def end_turn(ctx, tactical: str = "", strategic: str = "", tooling: str = "",
                       planning: str = "", hypothesis: str = "") -> str:
        log.append(("end_turn",))
        if not tactical.strip():
            return "Empty reflections: tactical"
        # The "AI turn": the wounded archer dies and a new barbarian shows up.
        del w.units[65538]
        w.threats.append(lq.ThreatInfo(
            unit_type="UNIT_HORSEMAN", x=9, y=11, hp=100, max_hp=100, combat_strength=36,
            ranged_strength=0, distance=2, owner_id=BARB, owner_name="Barbarian", unit_id=8,
        ))
        w.turn += 1
        return "Turn 21 started.\nArcher killed by Barbarian Spearman"

    ro = ToolAnnotations(read_only_hint=True)
    de = ToolAnnotations(destructive_hint=True)
    tools = [
        SimpleNamespace(name=f.__name__, fn=f, annotations=a)
        for f, a in [(unit_action, None), (set_city_production, None),
                     (set_research, None), (end_turn, de)]
    ]
    tools[0].log = log  # type: ignore[attr-defined]
    _ = ro
    return tools


class Daemon:
    def __init__(self, tmp_path) -> None:
        self.sock = tmp_path / "d.sock"
        self.world = World()
        self.app = SimpleNamespace(game=FakeGS(self.world), logger=_Logger())
        self.tools = make_tools(self.world)
        self.log = self.tools[0].log
        self.store = snapshot.SnapshotStore(tmp_path / "snaps")
        self.error: BaseException | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        async def main():
            disp = Dispatcher(self.app, self.tools, calls_file=self.sock.parent / "calls.jsonl",
                              store=self.store, snapshot_module=snapshot,
                              save_dir=self.sock.parent,
                              heartbeat_module=SimpleNamespace(bind_game=lambda c, s: None))
            await run_server(disp, self.sock)

        try:
            asyncio.run(main())
        except BaseException as e:  # surfaced by start()
            self.error = e

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.sock.exists():
            assert time.monotonic() < deadline, f"daemon did not start: {self.error}"
            time.sleep(0.02)


class _Logger:
    _turn = 20

    async def log_tool_call(self, tool, params, result, duration_ms) -> None:
        pass


@pytest.fixture
def daemon(tmp_path):
    d = Daemon(tmp_path)
    d.start()
    yield d
    try:
        Civ(d.sock).shutdown()
    except DaemonError:
        pass
    d.thread.join(5)


def test_snapshot_flags_threats_and_wounded(daemon):
    civ = Civ(daemon.sock, timeout=10)
    rep = civ.snapshot()
    kinds = {t.kind for t in rep.tripwires}
    assert "WOUNDED_EXPOSED" in kinds  # archer at 40 HP next to the spearman
    assert rep.hot_zones and rep.ai_turn_diff == []
    assert "WOUNDED_EXPOSED" in civ.snapshot_text()


def test_standing_orders_through_the_daemon(daemon, tmp_path):
    civ = Civ(daemon.sock, timeout=10)
    plan = orders.Plan.empty("rome_1", tmp_path / "plan.json")
    plan.city_queues = {"1": [
        {"item_type": "BUILDING", "item_name": "BUILDING_BOGUS"},
        {"item_type": "BUILDING", "item_name": "BUILDING_LIBRARY"},
    ]}
    plan.research_queue = ["TECH_WRITING"]
    plan.unit_orders = {"65536": {"type": "march", "x": 12, "y": 9, "then": "fortify"}}

    civ.begin_script(run_id="t1")
    lines = orders.apply_standing_orders(civ, plan)
    result = civ.end_script()
    text = "\n".join(lines)

    calls = daemon.log
    assert ("set_city_production", 1, "BUILDING_LIBRARY") in calls
    assert daemon.world.building[1] == "BUILDING_LIBRARY"
    assert daemon.world.research == "TECH_WRITING"
    # Farm task: builder walks to it. Mine task in the hot zone: skipped.
    assert ("unit_action", 65537, "move", 12, 10, None) in calls
    assert not any(c[0] == "unit_action" and c[3:5] == (15, 11) for c in calls)
    assert "hot zone" in text
    # March re-issued and kept, since the warrior isn't there yet.
    assert ("unit_action", 65536, "move", 12, 9, None) in calls
    assert "65536" in orders.Plan.load("rome_1", tmp_path / "plan.json").unit_orders
    assert len(result.actions) >= 4


def test_dry_run_changes_nothing(daemon, tmp_path):
    civ = Civ(daemon.sock, timeout=10)
    plan = orders.Plan.empty("rome_1", tmp_path / "plan.json")
    plan.city_queues = {"1": [{"item_type": "BUILDING", "item_name": "BUILDING_LIBRARY"}]}
    civ.begin_script(dry_run=True, run_id="t2")
    orders.apply_standing_orders(civ, plan, dry_run=True)
    result = civ.end_script()
    assert daemon.log == []
    assert daemon.world.building[1] == "NONE"
    assert result.dry_run_calls


def test_end_turn_hook_feeds_next_snapshot_diff(daemon):
    civ = Civ(daemon.sock, timeout=10)
    civ.tool("end_turn", tactical="t", strategic="s", tooling="none",
             planning="p", hypothesis="h")
    rep = civ.snapshot()
    kinds = {d.kind for d in rep.ai_turn_diff}
    assert {"UNIT_LOST", "NEW_THREAT"} <= kinds
    assert rep.end_turn_events and "Archer killed" in rep.end_turn_events
    assert any(t.kind == "ENEMY_NEAR_CITY" for t in rep.tripwires)


def test_end_turn_refused_inside_script(daemon):
    civ = Civ(daemon.sock, timeout=10)
    civ.begin_script(run_id="t3")
    with civ.chain("end"):
        civ.tool("end_turn", tactical="t", strategic="s", tooling="n",
                 planning="p", hypothesis="h")
    civ.end_script()
    assert daemon.log == [] and daemon.world.turn == 20
    assert civ.aborted


def test_hot_zone_check_fails_closed_when_lua_is_silent():
    from civ_mcp.scripting import helpers

    class SilentCiv:
        def lua(self, code, context="gamecore", readonly=True):
            return []

    report = {"hot_zones": [{"x": 15, "y": 10, "r": 2, "why": "barb"}]}
    hits = helpers.hot_zone_hits(SilentCiv(), report, [(15, 11), (30, 30)])
    assert hits == {(15, 11)}


_SIEGE_WORLD = """
local dirs_even = {{1,0},{0,1},{-1,1},{-1,0},{-1,-1},{0,-1}}
local dirs_odd  = {{1,0},{1,1},{0,1},{-1,0},{0,-1},{1,-1}}
local function plot(x, y)
    return {GetX = function() return x end, GetY = function() return y end,
            IsImpassable = function() return x == 6 and y == 5 end}
end
Map = {GetAdjacentPlot = function(x, y, d)
    local t = (y % 2 == 0) and dirs_even or dirs_odd
    local o = t[d + 1]
    return plot(x + o[1], y + o[2])
end}
GameInfo = {Units = {
    UNIT_ARCHER = {Combat = 15, RangedCombat = 25, ZoneOfControl = false},
    UNIT_WARRIOR = {Combat = 20, RangedCombat = 0, ZoneOfControl = true},
}}
UNITS = {}
Players = {[0] = {GetUnits = function() return {Members = function() return ipairs(UNITS) end} end}}
Game = {GetLocalPlayer = function() return 0 end}
"""


def _ring_gaps_with(units):
    from civ_mcp.scripting import helpers

    class LuaCiv:
        def lua(self, code, context="gamecore", readonly=True):
            out = []
            rt = lua51.LuaRuntime()
            rt.globals().print = lambda *a: out.append("\t".join(str(x) for x in a))
            rt.execute(_SIEGE_WORLD)
            for i, (t, x, y) in enumerate(units, 1):
                rt.execute(f'UNITS[{i}] = (function() local t,x,y = "{t}",{x},{y} '
                           'return {GetType=function() return t end, GetX=function() return x end, '
                           'GetY=function() return y end} end)()')
            rt.execute(code)
            return out

    return set(helpers.siege_ring_gaps(LuaCiv(), 4, 4))


def test_siege_ring_ranged_units_do_not_zone_neighbors():
    # City at (4,4). Its ring (even row): (5,4) (4,5) (3,5) (3,4) (3,3) (4,3).
    ring = {(5, 4), (4, 5), (3, 5), (3, 4), (3, 3), (4, 3)}
    assert _ring_gaps_with([]) == ring
    # Archer on (5,4): occupies it, but its ZoC=false covers no neighbors.
    assert _ring_gaps_with([("UNIT_ARCHER", 5, 4)]) == ring - {(5, 4)}
    # Warrior on (5,4) zones its ring neighbors (4,5) and (4,3) too.
    assert _ring_gaps_with([("UNIT_WARRIOR", 5, 4)]) == ring - {(5, 4), (4, 5), (4, 3)}
