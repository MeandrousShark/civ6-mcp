"""An empty enemy city center is a valid attack target; a melee unit must reach a tile beside it with a move to spare."""

from __future__ import annotations

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402

MAN_AT_ARMS = 0
ARCHER = 1

FAKE = r"""
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {
    Units = {
        [0] = {UnitType = "UNIT_MAN_AT_ARMS", Combat = 45, RangedCombat = 0, Range = 0, ZoneOfControl = true},
        [1] = {UnitType = "UNIT_ARCHER", Combat = 15, RangedCombat = 25, Range = 2},
    },
    Districts = {DISTRICT_CITY_CENTER = {Index = 5}},
    Features = {},
}
UnitOperationTypes = {PARAM_X = "x", PARAM_Y = "y", PARAM_MODIFIERS = "m",
                      RANGE_ATTACK = "ra", AIR_ATTACK = "aa", MOVE_TO = "mv"}
UnitOperationMoveModifiers = {ATTACK = 1}
DefenseTypes = {DISTRICT_OUTER = "outer", DISTRICT_GARRISON = "garrison"}
Locale = {Lookup = function(s) return s end}
PlayerConfigurations = {}

POS = {x = START_X, y = START_Y}
local unit = {
    GetX = function() return POS.x end, GetY = function() return POS.y end,
    GetType = function() return ATTACKER_TYPE end,
    GetMaxDamage = function() return 100 end, GetDamage = function() return 0 end,
    GetMovesRemaining = function() return MOVES end,
    HasMovedIntoZOC = function() return false end,
}
UnitManager = {
    GetUnit = function() return unit end,
    CanStartOperation = function(_, op)
        if op == "ra" then return CAN_RANGE end
        if op == "aa" then return false end
        return true
    end,
    GetMoveToPath = function(_, idx) return PATHS[idx] or {} end,
    RequestOperation = function(_, op, p)
        if type(p) == "table" then
            REQ[#REQ + 1] = op .. "@" .. tostring(p.x) .. "," .. tostring(p.y) .. ":" .. tostring(p.m)
        else
            REQ[#REQ + 1] = op
        end
        -- MOVE_TO with ATTACK leaves the unit on the approach tile
        if op == "mv" then POS.x, POS.y = 5, 4 end
    end,
}
local function plotAt(x, y)
    local isCity = (x == 6 and y == 4)
    return {
        GetX = function() return x end, GetY = function() return y end,
        GetIndex = function() return y * 100 + x end,
        IsWater = function() return false end,
        IsMountain = function() return false end,
        IsHills = function() return false end,
        GetFeatureType = function() return -1 end,
        GetRouteType = function() return -1 end,
        IsRiverCrossingToPlot = function() return false end,
        IsCity = function() return isCity end,
        GetOwner = function() return isCity and CITY_OWNER or -1 end,
    }
end
Map = {
    GetPlotDistance = function(x1, y1, x2, y2)
        return math.max(math.abs(x1 - x2), math.abs(y1 - y2))
    end,
    GetUnitsAt = function() return nil end,
    GetPlot = plotAt,
    GetPlotByIndex = function(i) return plotAt(i % 100, math.floor(i / 100)) end,
    GetAdjacentPlot = function(x, y, d)
        local dx = {1, 0, -1, -1, 0, 1}
        local dy = {0, 1, 1, 0, -1, -1}
        return plotAt(x + dx[d + 1], y + dy[d + 1])
    end,
}
local garrison = {
    GetType = function() return 5 end,
    GetMaxDamage = function(_, t) return t == DefenseTypes.DISTRICT_GARRISON and 200 or 0 end,
    GetDamage = function(_, t) return t == DefenseTypes.DISTRICT_GARRISON and GARRISON_DMG or 0 end,
}
local city = {
    GetX = function() return 6 end, GetY = function() return 4 end,
    GetName = function() return "TARSUS" end,
    GetDistricts = function() return {Members = function() return ipairs({garrison}) end} end,
}
Players = {
    [0] = {GetDiplomacy = function() return {IsAtWarWith = function() return true end} end},
    [2] = {GetCities = function() return {Members = function() return ipairs({city}) end} end},
}
"""


def _run(
    start: tuple[int, int],
    attacker: int,
    target: tuple[int, int] = (6, 4),
    *,
    can_range: bool = False,
    owner: int = 2,
    moves: int = 2,
    paths: dict[int, list[int]] | None = None,
) -> tuple[list[str], list[str]]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    g = lua.globals()
    g.print = lambda *v: lines.append("\t".join(str(x) for x in v))
    g.START_X, g.START_Y = start
    g.ATTACKER_TYPE = attacker
    g.CAN_RANGE = can_range
    g.CITY_OWNER = owner
    g.GARRISON_DMG = 50
    g.MOVES = moves
    path_lua = ", ".join(
        f"[{idx}] = {{{', '.join(str(p) for p in path)}}}"
        for idx, path in (paths or {}).items()
    )
    lua.execute(f"REQ = {{}}; PATHS = {{{path_lua}}}")
    lua.execute(FAKE)
    lua.execute(lq.build_attack_unit(1, target[0], target[1]))
    req = lua.globals().REQ
    return lines, [req[i] for i in range(1, len(req) + 1)]


def test_melee_from_adjacent_tile_attacks_the_empty_city_garrison() -> None:
    lines, requests = _run((5, 4), MAN_AT_ARMS)
    assert requests == ["mv@6,4:1"]
    attack = next(l for l in lines if l.startswith("OK:MELEE_ATTACK"))
    assert attack.startswith("OK:MELEE_ATTACK|target:CITY_CENTER (TARSUS) at (6,4)")
    assert "|enemy HP:150 -> ?/200" in attack
    assert attack.endswith("|city_owner:2")


def test_melee_two_tiles_away_with_no_reachable_approach_is_refused() -> None:
    lines, requests = _run((4, 4), MAN_AT_ARMS)
    assert requests == []
    assert any(l.startswith("ERR:NOT_REACHABLE|Target at (6,4) is 2 tiles away") for l in lines)


def test_melee_two_tiles_away_with_a_spare_move_to_the_approach_attacks() -> None:
    # (5,4) is a flat tile beside the city, reached with 2 moves (1 spare)
    lines, requests = _run((4, 4), MAN_AT_ARMS, paths={405: [405]})
    assert requests == ["mv@6,4:1"]
    assert any(l.startswith("OK:MELEE_ATTACK|target:CITY_CENTER") for l in lines)


def test_melee_approach_with_no_spare_move_is_refused() -> None:
    lines, requests = _run((4, 4), MAN_AT_ARMS, paths={405: [405]}, moves=1)
    assert requests == []
    assert any(l.startswith("ERR:NOT_REACHABLE|") for l in lines)


def test_ranged_unit_fires_at_the_empty_city_in_range() -> None:
    lines, requests = _run((4, 4), ARCHER, can_range=True)
    assert requests == ["ra@6,4:nil"]
    attack = next(l for l in lines if l.startswith("OK:RANGE_ATTACK"))
    assert "target:CITY_CENTER (TARSUS) at (6,4)|pre_hp:150/200" in attack
    assert attack.endswith("|city_owner:2")


def test_empty_tile_that_is_not_a_city_is_still_no_enemy() -> None:
    lines, requests = _run((5, 4), MAN_AT_ARMS, target=(7, 4))
    assert requests == []
    assert any(l.startswith("ERR:NO_ENEMY|No hostile unit at (7,4)") for l in lines)


def test_own_city_is_not_attacked_as_an_enemy() -> None:
    lines, requests = _run((5, 4), MAN_AT_ARMS, owner=0)
    assert requests == []
    assert any(l.startswith("ERR:NO_ENEMY|No hostile unit at (6,4)") for l in lines)
