"""CAN ATTACK targets and the threat list only use enemies on tiles we can see now."""

from __future__ import annotations

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Units = {
    [0] = {UnitType = "UNIT_WARRIOR", Combat = 20, RangedCombat = 0, Range = 0},
    [1] = {UnitType = "UNIT_SCOUT", Combat = 10, RangedCombat = 0, Range = 0},
}}
Map = {GetPlotDistance = function() return 1 end}
UnitCommandTypes = {UPGRADE = 1}
UnitManager = {CanStartCommand = function() return false end}

local function unit(id, x, y, typeIdx, owner)
    local u = {}
    function u:GetID() return id end
    function u:GetX() return x end
    function u:GetY() return y end
    function u:GetType() return typeIdx end
    function u:GetOwner() return owner end
    function u:GetName() return "Unit" .. id end
    function u:GetBuildCharges() return 0 end
    function u:GetGreatPerson() return nil end
    function u:GetMovesRemaining() return 2 end
    function u:GetMaxMoves() return 2 end
    function u:GetMaxDamage() return 100 end
    function u:GetDamage() return 0 end
    return u
end

MINE = unit(1, 5, 4, 0, 0)
ENEMY = unit(2, 6, 4, 1, 63)

PlayersVisibility = {[0] = {IsVisible = function(_, x, y) return SEEN[x .. "," .. y] == true end}}
Map.GetUnitsAt = function(x, y)
    if x == 6 and y == 4 then
        return {Units = function()
            local done = false
            return function()
                if done then return nil end
                done = true
                return ENEMY
            end
        end}
    end
    return nil
end

Players = {}
Players[0] = {
    GetUnits = function() return {Members = function() return ipairs({MINE}) end} end,
    GetCities = function() return {Members = function() return ipairs({}) end} end,
    GetDiplomacy = function() return {IsAtWarWith = function() return true end} end,
}
Players[63] = {
    IsAlive = function() return true end,
    IsMajor = function() return false end,
    GetUnits = function() return {Members = function() return ipairs({ENEMY}) end} end,
}
"""


def _run(code: str, visible: set[tuple[int, int]]) -> list[str]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    seen = ", ".join(f'["{x},{y}"] = true' for x, y in visible)
    lua.execute(f"SEEN = {{{seen}}}")
    lua.execute(FAKE)
    lua.execute(code)
    return lines


def test_can_attack_lists_only_an_enemy_on_a_visible_tile() -> None:
    units = lq.parse_units_response(_run(lq.build_units_query(), {(6, 4)}))
    assert [u.targets for u in units] == [["UNIT_SCOUT@6,4(100hp)"]]

    units = lq.parse_units_response(_run(lq.build_units_query(), set()))
    assert [u.targets for u in units] == [[]]


def test_threat_list_drops_an_enemy_on_a_fogged_tile() -> None:
    threats = lq.parse_threat_scan_response(_run(lq.build_threat_scan_query(), set()))
    assert threats == []

    threats = lq.parse_threat_scan_response(_run(lq.build_threat_scan_query(), {(6, 4)}))
    assert [(t.unit_type, t.x, t.y) for t in threats] == [("UNIT_SCOUT", 6, 4)]
