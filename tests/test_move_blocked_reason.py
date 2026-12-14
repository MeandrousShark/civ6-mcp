"""A blocked move names the real reason: city centers are never entered, and only non-religious units get the Open Borders hint."""

from __future__ import annotations

import asyncio

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
from civ_mcp.game_state import GameState  # noqa: E402

WARRIOR = 1
MISSIONARY = 2

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Units = {
    [1] = {UnitType = "UNIT_WARRIOR", ReligiousStrength = 0},
    [2] = {UnitType = "UNIT_MISSIONARY", ReligiousStrength = 100},
}}
PlayerConfigurations = {[2] = {GetCivilizationShortDescription = function() return "Macedon" end}}
local unit = {
    GetX = function() return 5 end,
    GetY = function() return 4 end,
    GetType = function() return UNIT_TYPE end,
}
Map = {GetPlot = function(x, y)
    return {
        IsWater = function() return false end,
        IsMountain = function() return false end,
        IsImpassable = function() return false end,
        IsCity = function() return IS_CITY end,
        GetOwner = function() return OWNER end,
    }
end}
Players = {
    [0] = {
        GetUnits = function() return {FindID = function() return unit end} end,
        GetDiplomacy = function() return {IsAtWarWith = function() return AT_WAR end} end,
    },
    [2] = {IsMajor = function() return MAJOR end},
}
"""


def _lua_lines(code: str, unit_type: int, city: bool, major: bool = True, at_war: bool = False) -> list[str]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    g = lua.globals()
    g.print = lambda *v: lines.append("\t".join(str(x) for x in v))
    g.UNIT_TYPE = unit_type
    g.IS_CITY = city
    g.OWNER = 2
    g.MAJOR = major
    g.AT_WAR = at_war
    lua.execute(FAKE)
    lua.execute(code)
    return lines


def _diagnose(unit_type: int, city: bool, major: bool = True, at_war: bool = False) -> str:
    lines = _lua_lines(
        lq.build_unit_position_query(7, move_target_x=6, move_target_y=4),
        unit_type,
        city,
        major,
        at_war,
    )
    return lq.parse_blocked_diagnostic(lines)


def test_foreign_city_center_is_named_as_the_block_for_any_unit() -> None:
    expected = "target is Macedon's city center; move to an adjacent tile instead"
    assert _diagnose(MISSIONARY, city=True) == expected
    assert _diagnose(WARRIOR, city=True) == expected


def test_city_center_wins_over_war() -> None:
    expected = "target is Macedon's city center; move to an adjacent tile instead"
    assert _diagnose(WARRIOR, city=True, at_war=True) == expected


def test_warrior_on_foreign_territory_still_gets_the_open_borders_hint() -> None:
    reason = _diagnose(WARRIOR, city=False)
    assert reason == "foreign territory (Macedon) - need Open Borders via propose_trade"


def test_missionary_on_foreign_territory_gets_no_open_borders_hint() -> None:
    reason = _diagnose(MISSIONARY, city=False)
    assert "need Open Borders" not in reason
    assert "propose_trade" not in reason
    assert "foreign territory (Macedon)" in reason


def test_city_state_territory_hint_is_not_given_to_religious_units() -> None:
    reason = _diagnose(MISSIONARY, city=False, major=False)
    assert "suzerainty" not in reason
    assert "need Open Borders" not in reason


def test_city_state_territory_keeps_its_hint_for_other_units() -> None:
    reason = _diagnose(WARRIOR, city=False, major=False)
    assert reason == "city-state territory (Macedon) - need suzerainty or Open Borders"


def test_move_result_carries_the_city_center_reason() -> None:
    class FakeConn:
        async def execute_write(self, lua: str, timeout: float = 5.0):
            if "MOVE_TO" in lua:
                return ["OK:MOVING_TO|6,4|from:5,4"]
            return []

        async def execute_read(self, lua: str, timeout: float = 5.0):
            return _lua_lines(lua, MISSIONARY, city=True)

    result = asyncio.run(GameState(FakeConn()).move_unit(7, 6, 4))  # type: ignore[arg-type]
    assert result.endswith(
        "|BLOCKED (target is Macedon's city center; move to an adjacent tile instead)"
    )
    assert "Open Borders" not in result
