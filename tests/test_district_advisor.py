"""District advisor: rank tiles by the engine's adjacency value and name the district cap.

The generated Lua runs under lupa (Lua 5.1) against a small fake of the game
API, so the ranking, the hand-formula fallback and the cap branch are
exercised, not only the strings.
"""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
import civ_mcp.narrate as nr
from civ_mcp.game_state import GameState

# Patna-like case: (26,30) has a geothermal fissure, a mountain and two
# natural-wonder tiles. The hand formula counts +7 there; the engine says +3.
# (20,28) is a plain tile the engine rates +4, so the engine ranking puts it first.
FAKE = r"""
Game = {GetLocalPlayer = function() return 0 end}
Locale = {Lookup = function(s) return s end}
Players = {[0] = {GetTechs = function() return {HasTech = function() return true end} end}}
CityOperationTypes = {BUILD = 1, PARAM_DISTRICT_TYPE = 2}
CALLS = {}
ENGINE_SCIENCE = {["20,28"] = 4, ["26,30"] = 3}

CityManager = {}
function CityManager.GetCity()
    local districts = {}
    for i, t in ipairs(DISTS) do
        districts[i] = {GetType = function() return t end}
    end
    return {
        GetID = function() return 7 end,
        GetPopulation = function() return POP end,
        GetBuildQueue = function()
            return {CanProduce = function() return CAN_PRODUCE end}
        end,
        GetDistricts = function()
            return {Members = function() return ipairs(districts) end}
        end,
    }
end
function CityManager.GetOperationTargets() return TARGETS end

GameInfo = {}
GameInfo.Yields = {
    YIELD_SCIENCE = {Index = 2, YieldType = "YIELD_SCIENCE"},
    YIELD_FAITH = {Index = 5, YieldType = "YIELD_FAITH"},
}
GameInfo.Districts = {}
for _, d in ipairs({
    {Index = 0, DistrictType = "DISTRICT_CITY_CENTER", RequiresPopulation = false},
    {Index = 2, DistrictType = "DISTRICT_CAMPUS", RequiresPopulation = true},
    {Index = 3, DistrictType = "DISTRICT_AQUEDUCT", RequiresPopulation = false},
    {Index = 4, DistrictType = "DISTRICT_HOLY_SITE", RequiresPopulation = true},
}) do
    d.Hash = d.Index + 1000
    GameInfo.Districts[d.DistrictType] = d
    GameInfo.Districts[d.Index] = d
end

local function rows(list)
    return setmetatable({}, {__call = function()
        local i = 0
        return function() i = i + 1; return list[i] end
    end})
end
GameInfo.District_Adjacencies = rows({
    {DistrictType = "DISTRICT_CAMPUS", YieldChangeId = "Mountains_Science1"},
    {DistrictType = "DISTRICT_CAMPUS", YieldChangeId = "Geothermal_Science"},
    {DistrictType = "DISTRICT_CAMPUS", YieldChangeId = "District_Science"},
    {DistrictType = "DISTRICT_HOLY_SITE", YieldChangeId = "Mountain_Faith1"},
})
GameInfo.Adjacency_YieldChanges = rows({
    {ID = "Mountains_Science1", YieldType = "YIELD_SCIENCE"},
    {ID = "Geothermal_Science", YieldType = "YIELD_SCIENCE"},
    {ID = "District_Science", YieldType = "YIELD_SCIENCE"},
    {ID = "Mountain_Faith1", YieldType = "YIELD_FAITH"},
})
GameInfo.Terrains = {[0] = {Name = "Plains"}}
GameInfo.Features = {
    [10] = {FeatureType = "FEATURE_GEOTHERMAL_FISSURE", Name = "Geothermal Fissure", NaturalWonder = false},
    [11] = {FeatureType = "FEATURE_GIANTS_CAUSEWAY", Name = "Giant's Causeway", NaturalWonder = true},
}
GameInfo.Improvements = {}
GameInfo.Resources = {}
GameInfo.Technologies = {}

local function plot(o)
    o = o or {}
    local p = {}
    function p:GetX() return o.x or 0 end
    function p:GetY() return o.y or 0 end
    function p:IsWater() return false end
    function p:IsImpassable() return false end
    function p:IsMountain() return o.mountain or false end
    function p:IsHills() return false end
    function p:IsRiver() return false end
    function p:GetFeatureType() return o.feature or -1 end
    function p:GetTerrainType() return 0 end
    function p:GetDistrictType() return -1 end
    function p:GetImprovementType() return -1 end
    function p:GetResourceType() return -1 end
    function p:GetWonderType() return -1 end
    if HAS_ENGINE then
        function p:GetAdjacencyYield(pid, cid, dIdx, yIdx)
            CALLS[#CALLS + 1] = cid .. ":" .. dIdx .. ":" .. yIdx
            if yIdx == 2 then return ENGINE_SCIENCE[(o.x or 0) .. "," .. (o.y or 0)] or 0 end
            return 0
        end
    end
    return p
end

PLOTS = {}
PLOTS[28 * 100 + 20] = plot({x = 20, y = 28})
PLOTS[30 * 100 + 26] = plot({x = 26, y = 30})
local NEIGH = {}
NEIGH["20,28"] = {plot(), plot(), plot(), plot(), plot(), plot()}
NEIGH["26,30"] = {
    plot({x = 26, y = 31, feature = 10}),
    plot({x = 27, y = 30, mountain = true}),
    plot({x = 26, y = 29, feature = 11}),
    plot({x = 25, y = 29, feature = 11}),
    plot({x = 25, y = 30}),
    plot({x = 25, y = 31}),
}
Map = {}
function Map.GetPlotByIndex(i) return PLOTS[i] end
function Map.GetAdjacentPlot(x, y, d) return NEIGH[x .. "," .. y][d + 1] end
"""

# Candidate tiles as plot indices (y * 100 + x): (26,30) and (20,28).
BOTH_TILES = "{[0] = {3026, 2820}}"
UNICODE_DASHES = (chr(0x2013), chr(0x2014))


def _run(
    *,
    pop: int = 4,
    districts: tuple[int, ...] = (0, 2),  # 0 = city center, 2 = campus
    can_produce: bool = True,
    targets: str = BOTH_TILES,
    engine: bool = True,
    district_type: str = "DISTRICT_CAMPUS",
) -> tuple[list[str], str]:
    """Run the generated advisor Lua. Returns (printed lines, engine calls)."""
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(f"HAS_ENGINE = {'true' if engine else 'false'}")
    lua.execute(FAKE)
    lua.execute(f"POP = {pop}")
    lua.execute("DISTS = {" + ", ".join(str(d) for d in districts) + "}")
    lua.execute(f"CAN_PRODUCE = {'true' if can_produce else 'false'}")
    lua.execute(f"TARGETS = {targets}")
    lua.execute(lq.build_district_advisor_query(65536, district_type))
    return lines, lua.eval("table.concat(CALLS, ' ')")


def _places(lines: list[str]) -> list[lq.DistrictPlacement]:
    return lq.parse_district_advisor_response(lines)


# Ranking and engine values -----------------------------------------------------


def test_ranks_by_engine_value_not_hand_formula():
    lines, _ = _run()
    places = _places(lines)
    assert [(p.x, p.y) for p in places] == [(20, 28), (26, 30)]
    assert places[0].adjacency == {"science": 4}
    assert places[0].total_adjacency == 4
    # Engine says +3 at (26,30); the hand formula said +7.
    assert places[1].adjacency == {"science": 3}
    assert places[1].total_adjacency == 3
    assert lines[-1] == lq.SENTINEL


def test_only_the_district_yields_are_queried_once_per_tile():
    _, calls = _run()
    # Campus rows give science only: one call per tile (three science rows
    # dedupe to one yield), cityID 7, Campus index 2, science index 2. No faith.
    assert calls.split() == ["7:2:2", "7:2:2"]


def test_hand_formula_used_when_engine_method_missing():
    lines, _ = _run(engine=False)
    places = _places(lines)
    assert [(p.x, p.y) for p in places] == [(26, 30), (20, 28)]
    # Fallback reproduces the old handwritten numbers (this is the +7 that was wrong).
    assert places[0].adjacency == {"science": 7}
    assert places[0].total_adjacency == 7
    assert places[1].adjacency == {}


# District cap ----------------------------------------------------------------


def test_cap_reached_says_so_instead_of_no_tiles():
    lines, _ = _run(districts=(0, 2, 4), targets="{}")
    assert lines[0].startswith("ERR:DISTRICT_CAP|")
    assert "2 of 2" in lines[0]
    assert "pop 4" in lines[0]
    assert "pop 7 unlocks another" in lines[0]
    assert lines[-1] == lq.SENTINEL


def test_cap_reached_with_cannot_produce_still_reports_cap():
    lines, _ = _run(districts=(0, 2, 4), can_produce=False)
    assert lines[0].startswith("ERR:DISTRICT_CAP|")


def test_cap_reached_with_nil_targets_reports_cap():
    lines, _ = _run(districts=(0, 2, 4), targets="nil")
    assert lines[0].startswith("ERR:DISTRICT_CAP|")


@pytest.mark.parametrize(
    "pop, districts, expected",
    [
        (4, (0, 2), "ERR:NO_TILES|"),  # 1 specialty, cap 2: room left
        (6, (0, 2, 4), "ERR:DISTRICT_CAP|"),  # cap 2 at pop 6
        (7, (0, 2, 4), "ERR:NO_TILES|"),  # cap 3 at pop 7: room left
        (7, (0, 2, 4, 4), "ERR:DISTRICT_CAP|"),  # 3 of 3 at pop 7
    ],
)
def test_cap_boundaries_follow_population(pop, districts, expected):
    lines, _ = _run(pop=pop, districts=districts, targets="{}")
    assert lines[0].startswith(expected)


def test_city_center_and_aqueduct_do_not_count_toward_cap():
    # Aqueduct is not a specialty district, so 1 specialty + the rest is not at cap.
    lines, _ = _run(districts=(0, 3, 2), targets="{}")
    assert lines[0].startswith("ERR:NO_TILES|")


def test_non_specialty_request_never_reports_cap():
    lines, _ = _run(districts=(0, 2, 4), targets="{}", district_type="DISTRICT_AQUEDUCT")
    assert lines[0].startswith("ERR:NO_TILES|")


# Query text and validation ----------------------------------------------------


def test_query_wires_engine_call_with_pcall_and_fallback():
    q = lq.build_district_advisor_query(65536, "DISTRICT_CAMPUS")
    assert "GetAdjacencyYield(me, pCity:GetID(), dist.Index, yIdx)" in q
    assert "pcall(function()" in q
    assert "GameInfo.District_Adjacencies()" in q
    assert "GameInfo.Adjacency_YieldChanges()" in q
    assert "ERR:DISTRICT_CAP|" in q
    assert not any(d in q for d in UNICODE_DASHES)


def test_invalid_district_type_rejected():
    with pytest.raises(ValueError):
        lq.build_district_advisor_query(65536, "DISTRICT_CAMPUS]; os.exit()")


# Parser -----------------------------------------------------------------------


def test_parse_engine_line_keeps_terrain_with_spaces():
    (p,) = _places(["DPLOT|26,30|3|science=3|Plains Hills Geothermal Fissure"])
    assert (p.x, p.y, p.total_adjacency) == (26, 30, 3)
    assert p.adjacency == {"science": 3}
    assert p.terrain_desc == "Plains Hills Geothermal Fissure"


def test_parse_no_yield_tile_and_multiple_yields():
    none, multi = _places(["DPLOT|1,2|0||Grassland", "DPLOT|5,6|5|science=2;faith=3;gold=0|Desert"])
    assert none.adjacency == {} and none.total_adjacency == 0
    assert multi.adjacency == {"science": 2, "faith": 3}
    assert multi.total_adjacency == 5


def test_parse_ignores_error_and_other_lines():
    assert _places(["ERR:NO_TILES|none", "---END---", "NEARBY|x"]) == []


# Output text and GameState wiring ---------------------------------------------


def test_narrate_shows_engine_adjacency_in_adj_format():
    places = _places(["DPLOT|26,30|3|science=3|Plains"])
    out = nr.narrate_district_advisor(places, "DISTRICT_CAMPUS")
    assert "Adj: +3 (3 science)" in out
    assert not any(d in out for d in UNICODE_DASHES)


class _Conn:
    def __init__(self, lines):
        self._lines = lines

    async def execute_write(self, lua):
        return self._lines


def _gs(lines) -> GameState:
    gs = GameState.__new__(GameState)
    gs.conn = _Conn(lines)
    gs._advisor_calls_this_turn = 0
    gs._advisor_budget_warning = None
    return gs


def test_game_state_returns_engine_ranked_placements():
    lines, _ = _run()
    result = asyncio.run(_gs(lines).get_district_advisor(7, "DISTRICT_CAMPUS"))
    assert isinstance(result, list)
    assert [p.total_adjacency for p in result] == [4, 3]


def test_game_state_passes_cap_error_through():
    lines, _ = _run(districts=(0, 2, 4), targets="{}")
    result = asyncio.run(_gs(lines).get_district_advisor(7, "DISTRICT_CAMPUS"))
    assert isinstance(result, str)
    assert result.startswith("ERR:DISTRICT_CAP|")
