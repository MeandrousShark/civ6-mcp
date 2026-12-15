"""Builder task scan (flooded, park, owner label) and tile swap tools.

The Lua is run under lupa against small fake worlds; the real API calls were
checked live by hand.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState
from civ_mcp.narrate import (
    narrate_builder_tasks,
    narrate_swappable_tiles,
    narrate_tile_swap_audit,
)

# ---------------------------------------------------------------------------
# Fake world shared by the Lua tests
# ---------------------------------------------------------------------------

WORLD = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
local plots = {}
CITIES = {}
function AddCity(id, name, x, y)
    local c = {id = id, name = name, x = x, y = y}
    function c:GetID() return self.id end
    function c:GetName() return self.name end
    function c:GetX() return self.x end
    function c:GetY() return self.y end
    function c:GetOwner() return 0 end
    CITIES[#CITIES + 1] = c
    return c
end
function AddPlot(x, y, t)
    local p = {x = x, y = y, idx = y * 100 + x, owner = 0, res = -1, imp = -1,
               pil = false, park = false, flooded = false, water = false,
               yields = {0, 0, 0}, city = nil}
    for k, v in pairs(t or {}) do p[k] = v end
    function p:GetX() return self.x end
    function p:GetY() return self.y end
    function p:GetIndex() return self.idx end
    function p:GetOwner() return self.owner end
    function p:IsWater() return self.water end
    function p:IsMountain() return false end
    function p:IsHills() return false end
    function p:IsNationalPark() return self.park end
    function p:GetDistrictType() return -1 end
    function p:GetImprovementType() return self.imp end
    function p:GetResourceType() return self.res end
    function p:IsImprovementPillaged() return self.pil end
    function p:GetFeatureType() return -1 end
    function p:GetTerrainType() return 0 end
    function p:GetYield(i) return self.yields[i + 1] end
    plots[x .. "," .. y] = p
    plots[p.idx] = p
    return p
end
Map = {
    GetPlot = function(x, y) return plots[x .. "," .. y] end,
    GetPlotByIndex = function(i) return plots[i] end,
    GetPlotDistance = function(ax, ay, bx, by)
        return math.max(math.abs(ax - bx), math.abs(ay - by))
    end,
}
Cities = {GetPlotPurchaseCity = function(p) return p.city end}
TerrainManager = {
    IsFlooded = function(p) return p.flooded end,
    IsSubmerged = function(p) return p.submerged == true end,
}
GameInfo = {
    Units = {},
    Resources = {
        [0] = {ResourceType = "RESOURCE_URANIUM", ResourceClassType = "RESOURCECLASS_STRATEGIC", Name = "Uranium"},
    },
    Improvements = {
        [1] = {ImprovementType = "IMPROVEMENT_MINE", Name = "Mine"},
        IMPROVEMENT_MINE = {ImprovementType = "IMPROVEMENT_MINE", Name = "Mine", PrereqTech = "TECH_MINING", Index = 1},
        IMPROVEMENT_FARM = {ImprovementType = "IMPROVEMENT_FARM", Name = "Farm", Index = 2},
    },
    Technologies = {TECH_MINING = {Index = 3}},
    Terrains = {[0] = {TerrainType = "TERRAIN_GRASS"}},
    Features = {},
}
local player = {}
function player:GetCities()
    return {Members = function() return ipairs(CITIES) end}
end
function player:GetResources() return {IsResourceVisible = function() return true end} end
function player:GetTechs() return {HasTech = function() return true end} end
function player:GetUnits() return {Members = function() return ipairs({}) end} end
Players = {[0] = player}
"""


def _runtime():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(WORLD)
    return lua, lines


# ---------------------------------------------------------------------------
# get_builder_tasks
# ---------------------------------------------------------------------------


def test_builder_scan_labels_owner_skips_parks_and_flags_flooded():
    lua, lines = _runtime()
    lua.execute(
        """
        local a = AddCity(1, "Aquileia", 0, 0)
        local s = AddCity(2, "Shedet", 5, 0)
        -- uranium inside Aquileia's scan box but owned by Shedet
        AddPlot(3, 0, {city = s, res = 0})
        -- national park tile with a pillaged improvement: skipped
        AddPlot(1, 0, {city = a, imp = 1, pil = true, park = true})
        -- flooded pillaged mine: info only
        AddPlot(-1, 0, {city = a, imp = 1, pil = true, flooded = true})
        -- flooded uranium: info only, no builder match
        AddPlot(-2, 0, {city = a, res = 0, flooded = true})
        -- flooded empty land: nothing at all
        AddPlot(0, -1, {city = a, flooded = true})
        -- plain empty land: normal farm task
        AddPlot(0, 1, {city = a})
        """
    )
    lua.execute(lq.build_builder_tasks_query())
    tasks = [ln for ln in lines if ln.startswith("TASK|")]
    assert "TASK|urgent|3,0|IMPROVEMENT_MINE|URANIUM|strategic|Shedet|-1|999" in tasks
    assert "TASK|flooded|-1,0|REPAIR|MINE|pillaged|Aquileia|-1|999" in tasks
    assert "TASK|flooded|-2,0|IMPROVEMENT_MINE|URANIUM|strategic|Aquileia|-1|999" in tasks
    assert any(t.startswith("TASK|normal|0,1|IMPROVEMENT_FARM||none|Aquileia|") for t in tasks)
    assert not any("|1,0|" in t or "|0,-1|" in t for t in tasks)
    assert len(tasks) == 4


def test_builder_scan_flood_and_park_calls_are_guarded():
    q = lq.build_builder_tasks_query()
    assert "pcall(function() return plot:IsNationalPark() end)" in q
    assert "TerrainManager.IsFlooded(plot)" in q and "TerrainManager.IsSubmerged(plot)" in q
    assert "GetPlotPurchaseCity" in q
    assert "CanStartOperation(" not in q


def test_parse_flooded_task_and_narrate_section():
    lines = [
        "TASK|urgent|3,0|IMPROVEMENT_MINE|URANIUM|strategic|Shedet|10|2",
        "TASK|flooded|53,7|IMPROVEMENT_MINE|COAL|strategic|Brundisium|-1|999",
        "TASK|flooded|5,5|REPAIR|FARM|pillaged|Rome|-1|999",
        "BUILDER|10|10|1,1|3|2.0",
    ]
    tasks, builders = lq.parse_builder_tasks(lines)
    assert [t.priority for t in tasks] == ["urgent", "flooded", "flooded"]
    out = narrate_builder_tasks(tasks, builders)
    assert "(1 tasks, 1 idle builders)" in out  # flooded not counted
    assert "[city: Shedet]" in out
    assert "FLOODED (needs Flood Barrier, can't repair):" in out
    assert "  (53,7) MINE [Brundisium]" in out
    assert "  (5,5) FARM (pillaged) [Rome]" in out
    assert out.index("URGENT:") < out.index("FLOODED")
    # flooded tiles are never listed as build/repair tasks
    assert "repair FARM" not in out and "build MINE [city: Brundisium]" not in out


def test_narrate_only_flooded_tasks():
    tasks, builders = lq.parse_builder_tasks(
        [
            "TASK|flooded|53,7|IMPROVEMENT_MINE|COAL|strategic|Brundisium|-1|999",
            "BUILDER|10|10|1,1|3|2.0",
        ]
    )
    out = narrate_builder_tasks(tasks, builders)
    assert "No tiles need improvement" in out
    assert "(53,7) MINE [Brundisium]" in out


# Extra rows and overrides for the suggestion rules below. Resource 7 is
# unrevealed; 9 (iron) is strategic and 8 (wine) a luxury. The scan only
# visits tiles within 3 of the test city at (0,0).
SUGGEST_PRELUDE = """
GameInfo.Resources[7] = {ResourceType = "RESOURCE_ALUMINUM", ResourceClassType = "RESOURCECLASS_STRATEGIC"}
GameInfo.Resources[8] = {ResourceType = "RESOURCE_WINE", ResourceClassType = "RESOURCECLASS_LUXURY"}
GameInfo.Resources[9] = {ResourceType = "RESOURCE_IRON", ResourceClassType = "RESOURCECLASS_STRATEGIC"}
GameInfo.Improvements.IMPROVEMENT_PLANTATION = {ImprovementType = "IMPROVEMENT_PLANTATION", Index = 4}
GameInfo.Improvements.IMPROVEMENT_LUMBER_MILL = {ImprovementType = "IMPROVEMENT_LUMBER_MILL", Index = 3}
GameInfo.Resources[10] = {ResourceType = "RESOURCE_OIL", ResourceClassType = "RESOURCECLASS_STRATEGIC"}
GameInfo.Improvements.IMPROVEMENT_OIL_WELL = {ImprovementType = "IMPROVEMENT_OIL_WELL", Index = 5}
GameInfo.Improvements.IMPROVEMENT_OFFSHORE_OIL_RIG = {ImprovementType = "IMPROVEMENT_OFFSHORE_OIL_RIG", Index = 6}
GameInfo.Features[0] = {FeatureType = "FEATURE_FOREST"}
AMT = {[0] = 10, [9] = 3}
CAP = 10
Players[0].GetResources = function() return {
    IsResourceVisible = function(_, r) return r ~= 7 end,
    GetResourceAmount = function(_, r) return AMT[r] or 0 end,
    GetResourceStockpileCap = function(_, r) return CAP end,
} end
"""


def _scan(setup: str) -> list[str]:
    lua, lines = _runtime()
    lua.execute(SUGGEST_PRELUDE + setup)
    lua.execute(lq.build_builder_tasks_query())
    return [ln for ln in lines if ln.startswith("TASK|")]


def test_unrevealed_resource_gets_no_task_or_generic_suggestion():
    tasks = _scan(
        """
        local a = AddCity(1, "Aquileia", 0, 0)
        AddPlot(1, 0, {city = a, res = 7})  -- hidden aluminum on flat grass: no farm
        AddPlot(2, 0, {city = a, res = 9})  -- visible iron
        """
    )
    assert not any("|1,0|" in t for t in tasks)
    assert "TASK|urgent|2,0|IMPROVEMENT_MINE|IRON|strategic|Aquileia|-1|999" in tasks


def test_mines_only_on_bare_hills():
    tasks = _scan(
        """
        local a = AddCity(1, "Aquileia", 0, 0)
        AddPlot(1, 0, {city = a})  -- forested hill: lumber mill, not a mine
        AddPlot(2, 0, {city = a})  -- bare hill: mine
        AddPlot(3, 0, {city = a})  -- flat grass: farm, not a mine
        local fh = Map.GetPlot(1, 0)
        fh.IsHills = function() return true end
        fh.GetFeatureType = function() return 0 end
        Map.GetPlot(2, 0).IsHills = function() return true end
        """
    )
    assert "TASK|normal|1,0|IMPROVEMENT_LUMBER_MILL||none|Aquileia|-1|999" in tasks
    assert "TASK|normal|2,0|IMPROVEMENT_MINE||none|Aquileia|-1|999" in tasks
    assert "TASK|normal|3,0|IMPROVEMENT_FARM||none|Aquileia|-1|999" in tasks
    assert not any("MINE" in t and "|1,0|" in t for t in tasks)
    assert not any("MINE" in t and "|3,0|" in t for t in tasks)


def test_strategic_at_stockpile_cap_gets_no_task():
    tasks = _scan(
        """
        local a = AddCity(1, "Aquileia", 0, 0)
        AddPlot(1, 0, {city = a, res = 0})  -- uranium, stock 10/10
        AddPlot(2, 0, {city = a, res = 8})  -- wine: the cap rule is strategic only
        AddPlot(3, 0, {city = a, res = 9})  -- iron, stock 3/10
        """
    )
    assert not any("|1,0|" in t for t in tasks)
    assert "TASK|high|2,0|IMPROVEMENT_PLANTATION|WINE|luxury|Aquileia|-1|999" in tasks
    assert "TASK|urgent|3,0|IMPROVEMENT_MINE|IRON|strategic|Aquileia|-1|999" in tasks


def _scan_all(setup: str) -> list[str]:
    lua, lines = _runtime()
    lua.execute(SUGGEST_PRELUDE + setup)
    lua.execute(lq.build_builder_tasks_query())
    return lines


def test_oil_scan_emits_alternatives_and_skips_a_locked_well():
    lines = _scan_all(
        """
        local a = AddCity(1, "Aquileia", 0, 0)
        AddPlot(1, 0, {city = a, res = 10})
        GameInfo.Improvements.IMPROVEMENT_OIL_WELL.PrereqTech = "TECH_MINING"
        Players[0].GetTechs = function() return {HasTech = function(_, i) return i ~= 3 end} end
        """
    )
    assert "TASK|urgent|1,0|IMPROVEMENT_OFFSHORE_OIL_RIG|OIL|strategic|Aquileia|-1|999" in lines
    assert "ALT|OIL|IMPROVEMENT_OFFSHORE_OIL_RIG" in lines
    lines = _scan_all('local a = AddCity(1, "Aquileia", 0, 0) AddPlot(1, 0, {city = a, res = 10})')
    assert "TASK|urgent|1,0|IMPROVEMENT_OIL_WELL|OIL|strategic|Aquileia|-1|999" in lines


def test_placement_query_verdicts_in_gamecore_world():
    lua, lines = _runtime()
    lua.execute(
        """
        Players[0].GetTeam = function() return 0 end
        GameInfo.Improvements.IMPROVEMENT_OIL_WELL = {ImprovementType = "IMPROVEMENT_OIL_WELL", Index = 5}
        GameInfo.Improvements.IMPROVEMENT_OFFSHORE_OIL_RIG = {ImprovementType = "IMPROVEMENT_OFFSHORE_OIL_RIG", Index = 6}
        AddPlot(1, 0, {}) AddPlot(2, 0, {}) AddPlot(3, 0, {})
        ImprovementBuilder = {CanHaveImprovement = function(plot, idx)
            if idx == 5 then return false end
            if idx == 2 then
                if plot:GetIndex() == 2 then return false end
                error("boom")
            end
            return true
        end}
        """
    )
    lua.execute(
        lq.build_placement_check_query(
            [
                (1, 0, ["IMPROVEMENT_OIL_WELL", "IMPROVEMENT_OFFSHORE_OIL_RIG"]),
                (2, 0, ["IMPROVEMENT_FARM"]),
                (3, 0, ["IMPROVEMENT_FARM"]),
            ]
        )
    )
    assert [ln for ln in lines if ln.startswith("PLACE|")] == [
        "PLACE|1|0|IMPROVEMENT_OFFSHORE_OIL_RIG",
        "PLACE|2|0|NONE",
        "PLACE|3|0|?",
    ]
    assert lines[-1] == "---END---"  # the GameCore read stops at this sentinel
    assert lq.parse_placement_check(lines) == {
        (1, 0): "IMPROVEMENT_OFFSHORE_OIL_RIG",
        (2, 0): "NONE",
        (3, 0): "?",
    }
    # No ImprovementBuilder (InGame): every verdict is unknown
    lua, lines = _runtime()
    lua.execute("Players[0].GetTeam = function() return 0 end")
    lua.execute(lq.build_placement_check_query([(1, 0, ["IMPROVEMENT_FARM"])]))
    assert "PLACE|1|0|?" in lines


def test_alternatives_parser_keeps_only_alt_lines():
    alts = lq.parse_resource_alternatives(["ALT|OIL|IMPROVEMENT_OFFSHORE_OIL_RIG", "junk", "ALT|X"])
    assert alts == {"OIL": ["IMPROVEMENT_OFFSHORE_OIL_RIG"]}


class _PlaceConn:
    """Builder scan (InGame) and placement check (GameCore) with fixed lines."""

    def __init__(self, scan_lines, place_lines=(), read_error=False):
        self.scan_lines = list(scan_lines)
        self.place_lines = list(place_lines)
        self.read_error = read_error
        self.reads: list[str] = []

    async def execute_write(self, lua: str, timeout: float = 5.0):
        if lua == lq.build_builder_tasks_query():
            return self.scan_lines
        return []

    async def execute_read(self, lua: str, timeout: float = 5.0):
        self.reads.append(lua)
        if self.read_error:
            raise RuntimeError("gamecore down")
        return self.place_lines


FARM_IRON = [
    "TASK|normal|0,1|IMPROVEMENT_FARM||none|Aquileia|-1|999",
    "TASK|urgent|3,0|IMPROVEMENT_MINE|IRON|strategic|Aquileia|-1|999",
]


def _placed(conn):
    tasks, _ = asyncio.run(GameState(conn).get_builder_tasks())  # type: ignore[arg-type]
    return tasks


def test_placement_drops_tasks_the_game_refuses():
    conn = _PlaceConn(FARM_IRON, ["PLACE|0|1|IMPROVEMENT_FARM", "PLACE|3|0|NONE"])
    tasks = _placed(conn)
    assert [(t.x, t.y, t.improvement) for t in tasks] == [(0, 1, "IMPROVEMENT_FARM")]


def test_placement_swaps_oil_well_for_offshore_rig():
    conn = _PlaceConn(
        [
            "TASK|urgent|1,0|IMPROVEMENT_OIL_WELL|OIL|strategic|Aquileia|-1|999",
            "ALT|OIL|IMPROVEMENT_OFFSHORE_OIL_RIG",
        ],
        ["PLACE|1|0|IMPROVEMENT_OFFSHORE_OIL_RIG"],
    )
    tasks = _placed(conn)
    assert [t.improvement for t in tasks] == ["IMPROVEMENT_OFFSHORE_OIL_RIG"]
    assert '"IMPROVEMENT_OIL_WELL","IMPROVEMENT_OFFSHORE_OIL_RIG"' in conn.reads[0]


def test_unknown_or_missing_verdicts_keep_tasks():
    conn = _PlaceConn(FARM_IRON, ["PLACE|0|1|?"])  # the iron tile has no verdict line
    tasks = _placed(conn)
    assert [t.improvement for t in tasks] == ["IMPROVEMENT_FARM", "IMPROVEMENT_MINE"]


def test_repairs_and_unworkable_tasks_are_not_checked():
    conn = _PlaceConn(
        [
            "TASK|urgent|2,0|REPAIR|MINE|pillaged|Aquileia|-1|999",
            "TASK|archaeology|4,0|ARCHAEOLOGIST|SHIPWRECK|artifact|Aquileia|-1|999",
            "TASK|flooded|5,0|IMPROVEMENT_MINE|COAL|strategic|Aquileia|-1|999",
        ]
    )
    assert len(_placed(conn)) == 3
    assert conn.reads == []


def test_failed_placement_query_keeps_tasks_and_logs(caplog):
    conn = _PlaceConn(FARM_IRON, read_error=True)
    with caplog.at_level(logging.WARNING):
        tasks = _placed(conn)
    assert [t.improvement for t in tasks] == ["IMPROVEMENT_FARM", "IMPROVEMENT_MINE"]
    assert "Placement check failed" in caplog.text


def test_placement_is_one_extra_round_trip():
    conn = _PlaceConn(
        FARM_IRON + ["TASK|high|2,0|IMPROVEMENT_PLANTATION|WINE|luxury|Aquileia|-1|999"],
        ["PLACE|0|1|IMPROVEMENT_FARM", "PLACE|3|0|IMPROVEMENT_MINE", "PLACE|2|0|NONE"],
    )
    _placed(conn)
    assert len(conn.reads) == 1


class _TaskConn:
    """Answers the builder scan and the city status query with fixed lines."""

    def __init__(self, status_lines, status_error=False):
        self.status_lines = status_lines
        self.status_error = status_error

    async def execute_write(self, lua: str, timeout: float = 5.0):
        if lua == lq.build_builder_tasks_query():
            return AMEN_TASK_LINES
        if self.status_error:
            raise RuntimeError("status query failed")
        return self.status_lines

    async def execute_read(self, lua: str, timeout: float = 5.0):
        return []  # no PLACE lines: every task is kept


AMEN_TASK_LINES = [
    "TASK|high|3,0|IMPROVEMENT_PLANTATION|WINE|luxury|Aquileia|10|2",
    "TASK|urgent|4,0|IMPROVEMENT_MINE|URANIUM|strategic|Aquileia|10|3",
    "TASK|normal|5,0|IMPROVEMENT_FARM||none|Aquileia|10|4",
    "BUILDER|10|10|3,1|3|2.0",
]
SHORT_A = "CITYSTAT|1|2|5|||0|0|1|0|0||"  # 2 of 5 amenities
SHORT_B = "CITYSTAT|2|1|4|||0|0|1|0|0||"  # 1 of 4
MET = "CITYSTAT|3|6|5|||0|0|1|0|0||"  # 6 of 5


def _tasks_for(conn):
    return asyncio.run(GameState(conn).get_builder_tasks())  # type: ignore[arg-type]


def test_luxuries_jump_the_queue_when_two_cities_short():
    tasks, _ = _tasks_for(_TaskConn([SHORT_A, SHORT_B, MET]))
    assert {t.resource: t.priority for t in tasks} == {
        "WINE": "amenity",
        "URANIUM": "urgent",
        "": "normal",
    }


def test_one_short_city_keeps_priorities():
    tasks, _ = _tasks_for(_TaskConn([SHORT_A, MET]))
    assert {t.resource: t.priority for t in tasks}["WINE"] == "high"


def test_unreadable_status_keeps_priorities():
    tasks, _ = _tasks_for(_TaskConn([], status_error=True))
    assert {t.resource: t.priority for t in tasks}["WINE"] == "high"


def test_narrate_puts_luxuries_first_under_their_header():
    tasks, builders = _tasks_for(_TaskConn([SHORT_A, SHORT_B, MET]))
    out = narrate_builder_tasks(tasks, builders)
    assert out.index("LUXURIES FIRST") < out.index("URGENT:")
    assert out.index("LUXURIES FIRST") < out.index("(3,0): WINE+")
    assert "build PLANTATION" in out


# ---------------------------------------------------------------------------
# swap_tile Lua
# ---------------------------------------------------------------------------

SWAP_FAKE = r"""
CityCommandTypes = {SWAP_TILE_OWNER = 9, PARAM_SWAP_TILE_OWNER = "swap", PARAM_X = "x", PARAM_Y = "y"}
CityCommandResults = {PLOTS = "plots"}
REQUESTS = {}
CityManager = {
    GetCity = function(me, idx)
        for _, c in ipairs(CITIES) do if c.id == idx then return c end end
    end,
    GetCommandTargets = function(city, cmd, params)
        assert(cmd == 9 and params.swap == true)
        return {plots = TARGETS[city.id] or {}}
    end,
    RequestCommand = function(city, cmd, params)
        REQUESTS[#REQUESTS + 1] = {city = city.id, cmd = cmd, x = params.x, y = params.y, swap = params.swap}
    end,
}
"""


def _swap_world():
    lua, lines = _runtime()
    lua.execute(SWAP_FAKE)
    lua.execute(
        """
        local a = AddCity(1, "Aquileia", 0, 0)
        local b = AddCity(2, "Shedet", 5, 0)
        local p1 = AddPlot(4, 0, {city = a, yields = {2, 1, 0}})
        local p2 = AddPlot(4, 1, {city = a, water = true, flooded = true, yields = {1, 0, 2}, res = 0, imp = 1})
        AddPlot(2, 0, {city = a})
        TARGETS = {[2] = {p1.idx}}
        """
    )
    return lua, lines


def test_swap_targets_lists_tiles_with_owner():
    lua, lines = _swap_world()
    lua.execute(lq.build_swap_tile_targets(2))
    assert lines == ["STILE|4,0|Aquileia|4", "---END---"]
    tiles = lq.parse_swappable_tiles(lines)
    assert [(t.x, t.y, t.owner_city, t.owner_distance) for t in tiles] == [(4, 0, "Aquileia", 4)]
    assert "(4,0): owned by Aquileia (4 tiles away)" in narrate_swappable_tiles(2, tiles)


def test_swap_targets_none_is_a_normal_empty_result():
    lua, lines = _swap_world()
    lua.execute(lq.build_swap_tile_targets(1))
    assert lines == ["---END---"]
    assert lq.parse_swappable_tiles(lines) == []
    assert narrate_swappable_tiles(1, []) == "No tiles can be swapped to this city."
    conn = FakeConn(["---END---"], [])
    assert asyncio.run(GameState(conn).get_swappable_tiles(1)) == []  # type: ignore[arg-type]


def test_swap_targets_query_failure_is_an_error():
    lua, lines = _swap_world()
    lua.execute("CityManager.GetCommandTargets = function() error('boom') end")
    lua.execute(lq.build_swap_tile_targets(2))
    assert lines[0].startswith("ERR:TARGETS_QUERY_FAILED")
    lua, lines = _swap_world()
    lua.execute("CityManager.GetCommandTargets = function() error('boom') end")
    lua.execute(lq.build_swap_tile(2, 4, 0))
    assert lines[0].startswith("ERR:TARGETS_QUERY_FAILED") and lua.eval("#REQUESTS") == 0


def test_swap_requests_command_for_valid_target():
    lua, lines = _swap_world()
    lua.execute(lq.build_swap_tile(2, 4, 0))
    assert lines[0] == "OK:SWAP_REQUESTED|Aquileia|Shedet"
    assert lua.eval("#REQUESTS") == 1
    assert lua.eval("REQUESTS[1].city") == 2 and lua.eval("REQUESTS[1].x") == 4
    assert lua.eval("REQUESTS[1].y") == 0 and lua.eval("REQUESTS[1].swap") is True


def test_swap_refuses_tile_not_in_target_list():
    lua, lines = _swap_world()
    lua.execute(lq.build_swap_tile(2, 4, 1))
    assert lines[0].startswith("ERR:NOT_SWAPPABLE|Tile (4,1)")
    assert lua.eval("#REQUESTS") == 0


def test_swap_missing_city_and_tile():
    lua, lines = _swap_world()
    lua.execute(lq.build_swap_tile(9, 4, 0))
    assert lines[0] == "ERR:CITY_NOT_FOUND"
    lua, lines = _swap_world()
    lua.execute(lq.build_swap_tile(2, 40, 40))
    assert lines[0].startswith("ERR:NO_TILE")


def test_tile_owner_query_and_parser():
    lua, lines = _swap_world()
    lua.execute(lq.build_tile_owner_query(4, 0))
    assert lq.parse_tile_owner(lines) == (1, "Aquileia")
    assert lq.parse_tile_owner(["OWNER|-1|"]) == (-1, "")
    assert lq.parse_tile_owner(["junk"]) is None


# ---------------------------------------------------------------------------
# swap_tile verification in GameState
# ---------------------------------------------------------------------------


class FakeConn:
    def __init__(self, request_reply, owners):
        self.request_reply = request_reply
        self.owners = owners
        self.writes: list[str] = []

    async def execute_write(self, lua: str, timeout: float = 5.0):
        self.writes.append(lua)
        if "OWNER|" in lua:
            o = self.owners.pop(0) if len(self.owners) > 1 else self.owners[0]
            return [o, "---END---"]
        return self.request_reply


@pytest.fixture
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


REQ = ["OK:SWAP_REQUESTED|Aquileia|Shedet"]


def test_swap_verified_when_owner_changes(no_sleep):
    conn = FakeConn(REQ, ["OWNER|1|Aquileia", "OWNER|2|Shedet"])
    res = asyncio.run(GameState(conn).swap_tile(2 + 65536 * 3, 4, 0))  # type: ignore[arg-type]
    assert res == "SWAPPED|(4,0)|Aquileia->Shedet"


def test_swap_not_applied_is_an_error(no_sleep):
    conn = FakeConn(REQ, ["OWNER|1|Aquileia"])
    res = asyncio.run(GameState(conn).swap_tile(2, 4, 0))  # type: ignore[arg-type]
    assert res.startswith("Error: SWAP_NOT_APPLIED|(4,0) is still owned by Aquileia")


def test_swap_request_error_passes_through(no_sleep):
    conn = FakeConn(["ERR:NOT_SWAPPABLE|nope"], ["OWNER|2|Shedet"])
    res = asyncio.run(GameState(conn).swap_tile(2, 4, 0))  # type: ignore[arg-type]
    assert res == "Error: NOT_SWAPPABLE|nope"
    assert len(conn.writes) == 1


def test_get_swappable_tiles_raises_on_error():
    conn = FakeConn(["ERR:NO_TARGETS|No tiles"], [])
    with pytest.raises(ValueError, match="NO_TARGETS"):
        asyncio.run(GameState(conn).get_swappable_tiles(1))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


def test_audit_lua_lists_out_of_range_tiles_with_candidates():
    lua, lines = _swap_world()
    lua.execute(lq.build_tile_swap_audit_query())
    rows = lq.parse_tile_swap_audit(lines)
    by_xy = {(r.x, r.y): r for r in rows}
    # (2,0) is within 3 of its owner, so it is not listed
    assert set(by_xy) == {(4, 0), (4, 1)}
    r = by_xy[(4, 0)]
    assert (r.owner_city, r.owner_distance) == ("Aquileia", 4)
    assert (r.candidate_city, r.candidate_city_id, r.candidate_distance) == ("Shedet", 2, 1)
    assert r.swappable is True and (r.food, r.production, r.gold) == (2, 1, 0)
    assert not r.is_water and not r.is_flooded
    w = by_xy[(4, 1)]
    assert w.swappable is False and w.is_water and w.is_flooded
    assert (w.resource, w.improvement) == ("Uranium", "Mine")
    assert (w.food, w.production, w.gold) == (1, 0, 2)


def test_audit_parser_skips_malformed():
    assert lq.parse_tile_swap_audit(["AUDIT|1,1|a", "junk", "AUDIT|x"]) == []


def test_narrate_audit():
    rows = lq.parse_tile_swap_audit(
        [
            "AUDIT|4,1|Aquileia|4|Shedet|2|1|0|1,0,2|Uranium|Mine|1|1",
            "AUDIT|4,0|Aquileia|4|Shedet|2|1|1|2,1,0|||0|0",
        ]
    )
    out = narrate_tile_swap_audit(rows)
    assert "2 (tile, candidate city) pairs, 1 swappable now" in out
    assert out.index("(4,0)") < out.index("(4,1)")  # swappable first
    assert "(4,0) 2F/1P/0G: owner Aquileia (4) -> Shedet id:2 (1) SWAPPABLE" in out
    assert "[Uranium, Mine, WATER, FLOODED]" in out and "not swappable" in out
    assert "No owned tiles" in narrate_tile_swap_audit([])


def test_tools_registered_and_read_only_flags():
    from civ_mcp.server import mcp

    tools = {t.name: t for t in mcp._tool_manager.list_tools()}
    assert "swap_tile" in tools and "get_tile_swap_audit" in tools
    from civ_mcp.scripting.daemon import is_read_only

    assert is_read_only(tools["get_tile_swap_audit"])
    assert not is_read_only(tools["swap_tile"])


# ---------------------------------------------------------------------------
# Review regressions
# ---------------------------------------------------------------------------


def test_swap_empty_or_garbled_reply_is_an_error_not_swapped(no_sleep):
    for reply in ([], ["OK:SWAP_REQUESTED"], ["junk"]):
        conn = FakeConn(reply, ["OWNER|2|Shedet"])
        res = asyncio.run(GameState(conn).swap_tile(2, 4, 0))  # type: ignore[arg-type]
        assert res.startswith("Error: SWAP_UNKNOWN"), reply
        assert "?" not in res.split("|")[0]


def test_swap_reports_owner_name_from_readback(no_sleep):
    conn = FakeConn(["OK:SWAP_REQUESTED||Shedet"], ["OWNER|2|Shedet Prime"])
    res = asyncio.run(GameState(conn).swap_tile(2, 4, 0))  # type: ignore[arg-type]
    assert res == "SWAPPED|(4,0)|->Shedet Prime"


def test_city_names_with_pipes_are_sanitized_in_swap_output():
    lua, lines = _swap_world()
    lua.execute('CITIES[1].name = "Aqui|leia"; CITIES[2].name = "She|det"')
    lua.execute(lq.build_swap_tile_targets(2))
    assert lq.parse_swappable_tiles(lines)[0].owner_city == "Aqui/leia"
    lua, lines = _swap_world()
    lua.execute('CITIES[1].name = "Aqui|leia"; CITIES[2].name = "She|det"')
    lua.execute(lq.build_swap_tile(2, 4, 0))
    assert lines[0] == "OK:SWAP_REQUESTED|Aqui/leia|She/det"
    lua, lines = _swap_world()
    lua.execute('CITIES[1].name = "Aqui|leia"; CITIES[2].name = "She|det"')
    lua.execute(lq.build_tile_owner_query(4, 0))
    assert lq.parse_tile_owner(lines) == (1, "Aqui/leia")
    assert lq.parse_tile_owner(["OWNER|1|A|B"]) == (1, "A|B")
    lua, lines = _swap_world()
    lua.execute('CITIES[1].name = "Aqui|leia"; CITIES[2].name = "She|det"')
    lua.execute(lq.build_tile_swap_audit_query())
    rows = lq.parse_tile_swap_audit(lines)
    assert {(r.x, r.y) for r in rows} == {(4, 0), (4, 1)}
    assert {r.owner_city for r in rows} == {"Aqui/leia"} and {r.candidate_city for r in rows} == {"She/det"}


def test_audit_failed_query_is_unknown_and_empty_targets_are_not():
    lua, lines = _swap_world()
    # Shedet (id 2) query errors out; Aquileia (id 1) has no targets
    lua.execute(
        """
        local orig = CityManager.GetCommandTargets
        CityManager.GetCommandTargets = function(c, cmd, p)
            if c.id == 2 then error("boom") end
            return nil
        end
        """
    )
    lua.execute(lq.build_tile_swap_audit_query())
    rows = lq.parse_tile_swap_audit(lines)
    assert rows and all(r.swappable is None for r in rows)  # candidate is Shedet
    out = narrate_tile_swap_audit(rows)
    assert "swappable unknown" in out and "not swappable" not in out
    assert "0 swappable now" in out
    # a successful query with no result means no targets: a plain "0"
    lua, lines = _swap_world()
    lua.execute("CityManager.GetCommandTargets = function() return nil end")
    lua.execute(lq.build_tile_swap_audit_query())
    assert all(r.swappable is False for r in lq.parse_tile_swap_audit(lines))


def test_builder_scan_reports_submerged_water_tiles_separately():
    lua, lines = _runtime()
    lua.execute(
        """
        local a = AddCity(1, "Aqui|leia", 0, 0)
        -- a pillaged mine that sank: water, but still reported
        AddPlot(1, 0, {city = a, imp = 1, pil = true, water = true, submerged = true})
        -- plain water is still ignored
        AddPlot(2, 0, {city = a, imp = 1, pil = true, water = true})
        -- a submerged resource tile
        AddPlot(0, 1, {city = a, res = 0, water = true, submerged = true})
        AddPlot(0, 2, {city = a, res = 0, flooded = true})
        """
    )
    lua.execute(lq.build_builder_tasks_query())
    tasks = [ln for ln in lines if ln.startswith("TASK|")]
    assert "TASK|submerged|1,0|REPAIR|MINE|pillaged|Aqui/leia|-1|999" in tasks
    assert "TASK|submerged|0,1|IMPROVEMENT_MINE|URANIUM|strategic|Aqui/leia|-1|999" in tasks
    assert "TASK|flooded|0,2|IMPROVEMENT_MINE|URANIUM|strategic|Aqui/leia|-1|999" in tasks
    assert len(tasks) == 3


def test_parser_keeps_unworkable_rows_with_unmet_tech():
    tasks, _ = lq.parse_builder_tasks(
        [
            "TASK|flooded|5,5|IMPROVEMENT_MINE_LOCKED|IRON|strategic|Rome|-1|999",
            "TASK|submerged|6,6|IMPROVEMENT_PLANTATION_LOCKED|WINE|luxury|Rome|-1|999",
            "TASK|urgent|7,7|IMPROVEMENT_MINE_LOCKED|IRON|strategic|Rome|3|2",
        ]
    )
    assert [(t.priority, t.improvement) for t in tasks] == [
        ("flooded", "IMPROVEMENT_MINE"),
        ("submerged", "IMPROVEMENT_PLANTATION"),
    ]


def test_unworkable_sections_show_with_zero_builders_and_differ():
    tasks, builders = lq.parse_builder_tasks(
        [
            "TASK|flooded|53,7|IMPROVEMENT_MINE|COAL|strategic|Brundisium|-1|999",
            "TASK|submerged|1,2|REPAIR|FARM|pillaged|Rome|-1|999",
        ]
    )
    assert builders == []
    out = narrate_builder_tasks(tasks, builders)
    assert "No builders with charges available." in out
    assert "FLOODED (needs Flood Barrier, can't repair):" in out
    assert "(53,7) MINE [Brundisium]" in out
    assert "SUBMERGED (lost to the sea, can't be improved):" in out
    assert "(1,2) FARM (pillaged) [Rome]" in out
    assert out.index("FLOODED") < out.index("(53,7)") < out.index("SUBMERGED") < out.index("(1,2)")
    assert narrate_builder_tasks([], []) == "No builders with charges available."
