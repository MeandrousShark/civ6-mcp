"""A melee unit that isn't next to its target moves in only if a tile beside it is reached with a move to spare."""

from __future__ import annotations

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402

WARRIOR_ZOC = 2  # enemy with zone of control
SETTLER = 1  # civilian, no zone of control

FAKE = r"""
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {
    Units = {
        [0] = {UnitType = "UNIT_MAN_AT_ARMS", Combat = 45, RangedCombat = 0, Range = 0, ZoneOfControl = true},
        [1] = {UnitType = "UNIT_SETTLER", Combat = 0, RangedCombat = 0, Range = 0, ZoneOfControl = false},
        [2] = {UnitType = "UNIT_WARRIOR", Combat = 20, RangedCombat = 0, Range = 0, ZoneOfControl = true},
    },
    Features = {[3] = {FeatureType = "FEATURE_FOREST", MovementChange = 1}},
}
UnitOperationTypes = {PARAM_X = "x", PARAM_Y = "y", PARAM_MODIFIERS = "m",
                      RANGE_ATTACK = "ra", AIR_ATTACK = "aa", MOVE_TO = "mv"}
UnitOperationMoveModifiers = {ATTACK = 1}
Locale = {Lookup = function(s) return s end}
PlayerConfigurations = {}

POS = {x = START_X, y = START_Y}
local unit = {
    GetX = function() return POS.x end, GetY = function() return POS.y end,
    GetType = function() return 0 end,
    GetMaxDamage = function() return 100 end, GetDamage = function() return 0 end,
    GetMovesRemaining = function() return MOVES end,
    HasMovedIntoZOC = function() return false end,
}
local enemy = {
    GetOwner = function() return 2 end,
    GetType = function() return TARGET_TYPE end,
    GetMaxDamage = function() return 100 end, GetDamage = function() return 0 end,
}
local function oneUnit(u)
    return {Units = function()
        local done = false
        return function()
            if done then return nil end
            done = true
            return u
        end
    end}
end
UnitManager = {
    GetUnit = function() return unit end,
    CanStartOperation = function(_, op) return op == "mv" end,
    GetMoveToPath = function(_, idx) return PATHS[idx] or {} end,
    RequestOperation = function(_, op)
        REQ[#REQ + 1] = op
        if op == "mv" then POS.x, POS.y = 5, 4 end
    end,
}
local function plotAt(x, y)
    return {
        GetX = function() return x end, GetY = function() return y end,
        GetIndex = function() return y * 100 + x end,
        IsWater = function() return false end,
        IsMountain = function() return false end,
        IsHills = function() return HILLS[x .. "," .. y] == true end,
        GetFeatureType = function() return FOREST[x .. "," .. y] and 3 or -1 end,
        GetRouteType = function() return -1 end,
        IsRiverCrossingToPlot = function(_, o) return RIVER[o:GetX() .. "," .. o:GetY()] == true end,
        IsCity = function() return false end,
        GetOwner = function() return -1 end,
    }
end
Map = {
    GetPlotDistance = function(x1, y1, x2, y2)
        return math.max(math.abs(x1 - x2), math.abs(y1 - y2))
    end,
    GetUnitsAt = function(x, y)
        if x == 6 and y == 4 then return oneUnit(enemy) end
        return nil
    end,
    GetPlot = plotAt,
    GetPlotByIndex = function(i) return plotAt(i % 100, math.floor(i / 100)) end,
    GetAdjacentPlot = function(x, y, d)
        local dx = {1, 0, -1, -1, 0, 1}
        local dy = {0, 1, 1, 0, -1, -1}
        return plotAt(x + dx[d + 1], y + dy[d + 1])
    end,
}
Players = {[0] = {GetDiplomacy = function() return {IsAtWarWith = function() return true end} end}}
"""


def _run(
    start: tuple[int, int],
    target_type: int,
    *,
    moves: int = 2,
    paths: dict[int, list[int]] | None = None,
    hills: tuple[str, ...] = (),
    forest: tuple[str, ...] = (),
    rivers: tuple[str, ...] = (),
) -> tuple[list[str], list[str]]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    g = lua.globals()
    g.print = lambda *v: lines.append("\t".join(str(x) for x in v))
    g.START_X, g.START_Y = start
    g.TARGET_TYPE = target_type
    g.MOVES = moves
    path_lua = ", ".join(
        f"[{idx}] = {{{', '.join(str(p) for p in path)}}}"
        for idx, path in (paths or {}).items()
    )
    set_lua = {k: ", ".join(f'["{v}"] = true' for v in vals) for k, vals in
               (("HILLS", hills), ("FOREST", forest), ("RIVER", rivers))}
    lua.execute(
        f"REQ = {{}}; PATHS = {{{path_lua}}}; "
        f"HILLS = {{{set_lua['HILLS']}}}; FOREST = {{{set_lua['FOREST']}}}; RIVER = {{{set_lua['RIVER']}}}"
    )
    lua.execute(FAKE)
    lua.execute(lq.build_attack_unit(1, 6, 4))
    req = lua.globals().REQ
    return lines, [req[i] for i in range(1, len(req) + 1)]


FLAT_APPROACH = {405: [405]}  # (5,4) is beside the target at (6,4)


def test_zoc_defender_blocks_the_approach_because_entering_its_zoc_ends_movement() -> None:
    lines, requests = _run((4, 4), WARRIOR_ZOC, paths=FLAT_APPROACH)
    assert requests == []
    err = next(l for l in lines if l.startswith("ERR:NOT_REACHABLE|"))
    assert err.startswith("ERR:NOT_REACHABLE|Target at (6,4) is 2 tiles away")
    assert (
        "every tile next to the target is in enemy zone of control; start the turn adjacent"
        in err
    )


def test_target_without_zoc_allows_a_flat_approach_with_a_spare_move() -> None:
    lines, requests = _run((4, 4), SETTLER, paths=FLAT_APPROACH)
    assert requests == ["mv"]
    assert any(l.startswith("OK:MELEE_ATTACK|target:UNIT_SETTLER") for l in lines)


def test_approach_that_uses_every_move_is_refused() -> None:
    lines, requests = _run((4, 4), SETTLER, paths=FLAT_APPROACH, moves=1)
    assert requests == []
    err = next(l for l in lines if l.startswith("ERR:NOT_REACHABLE|"))
    assert "no tile next to it is reachable this turn with a move to spare" in err
    assert "every tile next to the target" not in err


def test_hills_approach_costs_two_moves() -> None:
    _, refused = _run((4, 4), SETTLER, paths=FLAT_APPROACH, hills=("5,4",), moves=2)
    assert refused == []
    _, allowed = _run((4, 4), SETTLER, paths=FLAT_APPROACH, hills=("5,4",), moves=3)
    assert allowed == ["mv"]


def test_forest_approach_costs_two_moves() -> None:
    _, refused = _run((4, 4), SETTLER, paths=FLAT_APPROACH, forest=("5,4",), moves=2)
    assert refused == []


def test_river_crossing_on_the_path_is_refused() -> None:
    lines, requests = _run((4, 4), SETTLER, paths=FLAT_APPROACH, rivers=("5,4",))
    assert requests == []
    assert any(l.startswith("ERR:NOT_REACHABLE|") for l in lines)


def test_unit_already_beside_the_target_attacks_without_a_path_check() -> None:
    lines, requests = _run((5, 4), WARRIOR_ZOC, paths={})
    assert requests == ["mv"]
    assert any(l.startswith("OK:MELEE_ATTACK|") for l in lines)
