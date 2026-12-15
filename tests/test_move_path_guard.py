"""A move with no engine path is refused before MOVE_TO, so the unit keeps its moves."""

from __future__ import annotations

import asyncio

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
from civ_mcp.game_state import GameState  # noqa: E402

FAKE = r"""
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Units = {[0] = {UnitType = "UNIT_WARRIOR", FormationClass = "FORMATION_CLASS_LAND_COMBAT"}}}
UnitOperationTypes = {PARAM_X = "x", PARAM_Y = "y", PARAM_MODIFIERS = "m", MOVE_TO = "mv"}
UnitOperationMoveModifiers = {ATTACK = 1}
Locale = {Lookup = function(s) return s end}
PlayerConfigurations = {}
local unit = {
    GetX = function() return 5 end, GetY = function() return 4 end,
    GetType = function() return 0 end,
    GetMovesRemaining = function() return 2 end,
}
UnitManager = {
    GetUnit = function() return unit end,
    CanStartOperation = function() return true end,
    GetMoveToPath = function(_, idx) return PATHS[idx] end,
    RequestOperation = function(_, op) REQ[#REQ + 1] = op end,
}
local enemyUnit = {GetOwner = function() return 63 end}
local enemyList = {Units = function()
    local done = false
    return function()
        if done then return nil end
        done = true
        return enemyUnit
    end
end}
Map = {
    GetUnitsAt = function() if ENEMY_AT_TARGET then return enemyList end return nil end,
    GetPlot = function(x, y)
        return {GetIndex = function() return y * 100 + x end}
    end,
    GetPlotByIndex = function(i)
        return {GetX = function() return i % 100 end, GetY = function() return math.floor(i / 100) end}
    end,
}
"""


def _run_move(path: list[int], enemy: bool = False) -> tuple[list[str], list[str]]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    g = lua.globals()
    g.print = lambda *v: lines.append("\t".join(str(x) for x in v))
    g.ENEMY_AT_TARGET = enemy
    lua.execute("REQ = {}")
    lua.execute("PATHS = {[406] = " + "{" + ", ".join(str(i) for i in path) + "}}")
    lua.execute(FAKE)
    lua.execute(lq.build_move_unit(1, 6, 4))
    req = lua.globals().REQ
    return lines, [req[i] for i in range(1, len(req) + 1)]


def test_move_with_no_path_is_refused_and_no_order_is_sent() -> None:
    lines, requests = _run_move([])
    assert requests == []
    assert "ERR:BLOCKED|No path to (6,4) this turn. No order was given." in lines


def test_move_whose_path_stops_short_of_the_target_is_refused() -> None:
    lines, requests = _run_move([405])
    assert requests == []
    assert any(l.startswith("ERR:BLOCKED|") for l in lines)


def test_move_with_a_path_to_the_target_is_ordered() -> None:
    lines, requests = _run_move([406])
    assert requests == ["mv"]
    assert "OK:MOVING_TO|6,4|from:5,4" in lines


def test_capture_move_onto_a_hostile_tile_is_not_path_checked() -> None:
    # The path query can't see the ATTACK modifier, so hostile targets skip the guard
    lines, requests = _run_move([], enemy=True)
    assert requests == ["mv"]
    assert any(l.startswith("OK:CAPTURE_MOVE|6,4") for l in lines)


class _BlockedMoveConn:
    def __init__(self) -> None:
        self.writes: list[str] = []

    async def execute_write(self, lua: str, timeout: float = 5.0):
        self.writes.append(lua)
        if "GetMoveToPath" in lua:
            return ["ERR:BLOCKED|No path to (6,4) this turn. No order was given."]
        return []

    async def execute_read(self, lua: str, timeout: float = 5.0):
        return ["POS|5|4", "DIAG|MOUNTAIN|impassable mountain"]


def test_blocked_move_result_names_the_reason_and_keeps_moves() -> None:
    conn = _BlockedMoveConn()
    result = asyncio.run(GameState(conn).move_unit(7, 6, 4))  # type: ignore[arg-type]
    assert result == (
        "Error: BLOCKED|No path to (6,4) this turn. No order was given. "
        "Reason: impassable mountain. Unit keeps its moves."
    )


def test_stacking_guard_compares_formation_class():
    # Support units (siege towers, rams) stack with land combat and civilians.
    lua = lq.build_move_unit(0, 5, 5)
    assert "otherInfo.FormationClass == myClass" in lua
    assert "FORMATION_CLASS_CIVILIAN" not in lua.split("STACKING_CONFLICT")[0].split("Pre-check")[-1]
