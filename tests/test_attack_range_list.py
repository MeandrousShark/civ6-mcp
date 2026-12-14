"""CAN ATTACK lists stop at the attacker's range: units use their Range, cities use 2."""

from __future__ import annotations

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402

# Stub distance is Chebyshev, enough to put targets at exactly 2 and 3 tiles.
UNIT_FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Units = {
    [0] = {UnitType = "UNIT_ARCHER", Combat = 15, RangedCombat = 25, Range = 2},
    [1] = {UnitType = "UNIT_WARRIOR", Combat = 20, RangedCombat = 0, Range = 0},
    [2] = {UnitType = "UNIT_GALLEY", Combat = 20, RangedCombat = 0, Range = 0},
}}
Map = {GetPlotDistance = function(x1, y1, x2, y2)
    return math.max(math.abs(x1 - x2), math.abs(y1 - y2))
end}
UnitCommandTypes = {UPGRADE = 1}
UnitOperationTypes = {PARAM_X = 1, PARAM_Y = 2, RANGE_ATTACK = 3}
UnitManager = {
    CanStartCommand = function() return false end,
    CanStartOperation = function() return true end,
}
PlayersVisibility = {[0] = {IsVisible = function() return true end}}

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

ARCHER = unit(1, 5, 4, 0, 0)
WARRIOR = unit(2, 10, 4, 1, 0)
local FOES = {
    ["5,6"] = unit(3, 5, 6, 2, 63),
    ["5,7"] = unit(4, 5, 7, 2, 63),
    ["11,4"] = unit(5, 11, 4, 2, 63),
    ["12,4"] = unit(6, 12, 4, 2, 63),
}
Map.GetUnitsAt = function(x, y)
    local foe = FOES[x .. "," .. y]
    if not foe then return nil end
    return {Units = function()
        local done = false
        return function()
            if done then return nil end
            done = true
            return foe
        end
    end}
end

Players = {[0] = {
    GetUnits = function() return {Members = function() return ipairs({ARCHER, WARRIOR}) end} end,
    GetCities = function() return {Members = function() return ipairs({}) end} end,
    GetDiplomacy = function() return {IsAtWarWith = function() return true end} end,
}}
"""

CITY_FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
DefenseTypes = {DISTRICT_OUTER = 0, DISTRICT_GARRISON = 1}
local function none() return function() return nil end end
GameInfo = {
    Units = setmetatable({[1] = {UnitType = "UNIT_GALLEY", Combat = 20, RangedCombat = 0, Range = 0}}, {__call = none}),
    Buildings = setmetatable({}, {__call = none}),
    Districts = setmetatable({
        [0] = {DistrictType = "DISTRICT_CITY_CENTER", Index = 0},
        DISTRICT_CITY_CENTER = {DistrictType = "DISTRICT_CITY_CENTER", Index = 0},
    }, {__call = none}),
    Projects = setmetatable({}, {__call = none}),
}
Map = {
    GetPlotDistance = function(x1, y1, x2, y2)
        return math.max(math.abs(x1 - x2), math.abs(y1 - y2))
    end,
    GetPlot = function() return nil end,
}
local function foe()
    return {
        GetOwner = function() return 63 end,
        GetType = function() return 1 end,
        GetMaxDamage = function() return 100 end,
        GetDamage = function() return 0 end,
    }
end
local FOES = {["10,12"] = foe(), ["10,13"] = foe()}
Map.GetUnitsAt = function(x, y)
    local f = FOES[x .. "," .. y]
    if not f then return nil end
    return {Units = function()
        local done = false
        return function()
            if done then return nil end
            done = true
            return f
        end
    end}
end

local ring = {IsPillaged = function() return false end, GetType = function() return 0 end,
    GetMaxDamage = function() return 100 end, GetDamage = function() return 0 end,
    GetDefenseStrength = function() return 0 end}
local function zero() return 0 end
local CITY = {
    GetID = function() return 65536 end,
    GetName = function() return "Rome" end,
    GetX = function() return 10 end,
    GetY = function() return 10 end,
    GetPopulation = function() return 5 end,
    GetYield = zero,
    GetBuildQueue = function() return {GetSize = zero} end,
    GetGrowth = function()
        return {
            GetAmenities = zero, GetAmenitiesNeeded = zero, GetHousing = zero,
            GetTurnsUntilGrowth = zero, GetFoodSurplus = zero, GetFood = zero,
            GetGrowthThreshold = function() return 10 end,
        }
    end,
    GetDistricts = function() return {Members = function() return ipairs({ring}) end} end,
    GetBuildings = function()
        return {HasBuilding = function() return false end, IsPillaged = function() return false end}
    end,
}
Players = {[0] = {GetCities = function() return {Members = function() return ipairs({CITY}) end} end}}
"""


def _run(code: str, fake: str) -> list[str]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(fake)
    lua.execute(code)
    return lines


def test_ranged_unit_lists_only_targets_within_its_range() -> None:
    units = lq.parse_units_response(_run(lq.build_units_query(), UNIT_FAKE))
    by_id = {u.unit_id: u.targets for u in units}
    # Archer (Range 2) sees the foe at 2 tiles, not the one at 3
    assert by_id[1] == ["UNIT_GALLEY@5,6(100hp)"]
    # Warrior (melee) sees only the adjacent foe
    assert by_id[2] == ["UNIT_GALLEY@11,4(100hp)"]


def test_walled_city_lists_only_targets_within_range_two() -> None:
    cities, _ = lq.parse_cities_response(_run(lq.build_cities_query(), CITY_FAKE))
    assert [c.attack_targets for c in cities] == [["UNIT_GALLEY@10,12(100hp)"]]
