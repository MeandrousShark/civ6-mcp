"""skip_remaining_units leaves excluded unit ids alone."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState

lupa = pytest.importorskip("lupa.lua51")

FAKE = r"""
FINISHED = {}
FORTIFIED = {}
UnitOperationTypes = {FORTIFY = "FORTIFY"}
GameInfo = {Units = {[1] = {Combat = 20}, [2] = {Combat = 0}}, UnitOperations = {}}
UnitManager = {
    FinishMoves = function(u) FINISHED[#FINISHED + 1] = u:GetID() end,
    CanStartOperation = function() return true end,
    RequestOperation = function(u) FORTIFIED[#FORTIFIED + 1] = u:GetID() end,
}
local function unit(id, utype)
    return {
        GetX = function() return 5 end, GetID = function() return id end,
        GetMovesRemaining = function() return 2 end, GetType = function() return utype end,
        GetDamage = function() return 0 end,
    }
end
local units = {unit(10, 1), unit(11, 1), unit(12, 2), unit(13, 2)}
Game = {GetLocalPlayer = function() return 0 end}
Players = {[0] = {GetUnits = function() return {Members = function()
    local i = 0
    return function() i = i + 1 if units[i] then return i, units[i] end end
end} end}}
"""


def _run(builder, exclude):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    lua.execute(builder(exclude))
    done = lua.eval("FINISHED")
    fort = lua.eval("FORTIFIED")
    return (
        lines,
        sorted(done[i] for i in range(1, len(done) + 1)),
        sorted(fort[i] for i in range(1, len(fort) + 1)),
    )


def test_skip_without_exclusions_finishes_everything() -> None:
    lines, done, _ = _run(lq.build_skip_remaining_units, [])
    assert done == [10, 11, 12, 13]
    assert lines[0] == "OK:SKIPPED|4 units"


def test_skip_leaves_excluded_units_alone() -> None:
    lines, done, _ = _run(lq.build_skip_remaining_units, [11, 13])
    assert done == [10, 12]
    assert lines[0] == "OK:SKIPPED|2 units, 2 left alone (excluded)"


def test_fortify_leaves_excluded_units_alone() -> None:
    _, _, fort = _run(lq.build_fortify_remaining_units, [10])
    assert fort == [11]


class FakeConn:
    def __init__(self):
        self.luas: list[str] = []

    async def execute_write(self, lua, timeout=5.0):
        self.luas.append(lua)
        return ["OK:FORTIFIED|0 fortified, 0 healing"]

    async def execute_read(self, lua, timeout=5.0):
        self.luas.append(lua)
        return ["OK:SKIPPED|0 units"]


def test_game_state_parses_exclude_ids() -> None:
    conn = FakeConn()
    asyncio.run(GameState(conn).skip_remaining_units("12, 40,12"))  # type: ignore[arg-type]
    assert all("[12]=true,[40]=true" in lua for lua in conn.luas)


def test_game_state_rejects_bad_exclude_ids() -> None:
    with pytest.raises(ValueError):
        asyncio.run(GameState(FakeConn()).skip_remaining_units("12,abc"))  # type: ignore[arg-type]
