"""improve with a target refuses when the builder is elsewhere, so a stopped move can't build on the wrong tile."""

from __future__ import annotations

import asyncio

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
from civ_mcp.game_state import GameState  # noqa: E402

FAKE = r"""
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {
    Improvements = {IMPROVEMENT_MINE = {Hash = 7, ImprovementType = "IMPROVEMENT_MINE", Buildable = true}},
    Features = {},
    UnitOperations = {},
}
UnitOperationTypes = {PARAM_X = "x", PARAM_Y = "y", PARAM_IMPROVEMENT_TYPE = "imp",
                      BUILD_IMPROVEMENT = "build", REPAIR = "rep"}
POS = {x = START_X, y = START_Y}
local unit = {
    GetX = function() return POS.x end, GetY = function() return POS.y end,
    GetType = function() return 0 end,
    GetMovesRemaining = function() return 2 end,
    GetBuildCharges = function() return 3 end,
}
UnitManager = {
    GetUnit = function() return unit end,
    CanStartOperation = function() return true end,
    RequestOperation = function(_, op) REQ[#REQ + 1] = op end,
}
Map = {
    GetPlot = function(x, y)
        return {
            GetOwner = function() return 0 end,
            IsImprovementPillaged = function() return false end,
            GetImprovementType = function() return -1 end,
            GetFeatureType = function() return -1 end,
        }
    end,
}
"""


def _run(start: tuple[int, int], target: tuple[int, int] | None) -> tuple[list[str], list[str]]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    g = lua.globals()
    g.print = lambda *v: lines.append("\t".join(str(x) for x in v))
    g.START_X, g.START_Y = start
    lua.execute("REQ = {}")
    lua.execute(FAKE)
    if target is None:
        code = lq.build_improve_tile(1, "IMPROVEMENT_MINE")
    else:
        code = lq.build_improve_tile(1, "IMPROVEMENT_MINE", target[0], target[1])
    lua.execute(code)
    req = lua.globals().REQ
    return lines, [req[i] for i in range(1, len(req) + 1)]


def test_builder_off_the_target_tile_builds_nothing() -> None:
    lines, requests = _run((5, 4), (6, 4))
    assert requests == []
    assert (
        "ERR:NOT_AT_TARGET|Builder is at (5,4), not (6,4); improve skipped" in lines
    )


def test_builder_on_the_target_tile_builds_there() -> None:
    lines, requests = _run((6, 4), (6, 4))
    assert requests == ["build"]
    assert "OK:IMPROVING|IMPROVEMENT_MINE|6,4" in lines


def test_without_a_target_the_builder_builds_where_it_stands() -> None:
    lines, requests = _run((5, 4), None)
    assert requests == ["build"]
    assert "OK:IMPROVING|IMPROVEMENT_MINE|5,4" in lines


class _ImproveConn:
    def __init__(self) -> None:
        self.writes: list[str] = []

    async def execute_write(self, lua: str, timeout: float = 5.0):
        self.writes.append(lua)
        if "NOT_AT_TARGET" in lua:
            return ["ERR:NOT_AT_TARGET|Builder is at (5,4), not (6,4); improve skipped"]
        return []

    async def execute_read(self, lua: str, timeout: float = 5.0):
        return []


def test_game_state_passes_the_target_and_returns_the_refusal() -> None:
    conn = _ImproveConn()
    result = asyncio.run(
        GameState(conn).improve_tile(7, "IMPROVEMENT_MINE", 6, 4)  # type: ignore[arg-type]
    )
    assert result == "Error: NOT_AT_TARGET|Builder is at (5,4), not (6,4); improve skipped"
    assert any("not (6,4)" in w for w in conn.writes)
