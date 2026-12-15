"""Purchases and production prices follow the production panel's offer rules.

Walls has no PurchaseYield in the game data, so the panel never sells it for
gold, although the engine's CanStartCommand accepts it. The builders check the
panel's rule (ProductionPanel.lua, Compose*ForPurchase) before the engine.
"""

from __future__ import annotations

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
from civ_mcp import narrate as nr  # noqa: E402

PURCHASE_FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
CityCommandTypes = {
    PURCHASE = 1, PARAM_BUILDING_TYPE = "building", PARAM_UNIT_TYPE = "unit",
    PARAM_DISTRICT_TYPE = "district", PARAM_PROJECT_TYPE = "project",
    PARAM_YIELD_TYPE = "yield", PARAM_MILITARY_FORMATION_TYPE = "formation",
}
MilitaryFormationTypes = {STANDARD_MILITARY_FORMATION = 0}
GameInfo = {
    Yields = {YIELD_GOLD = {Index = 0}, YIELD_FAITH = {Index = 1}, YIELD_FOOD = {Index = 2}},
    Buildings = {
        BUILDING_WALLS = {Hash = 100, Index = 10, IsWonder = false},
        BUILDING_LIBRARY = {Hash = 101, Index = 11, PurchaseYield = "YIELD_GOLD"},
        BUILDING_SHRINE = {Hash = 102, Index = 12, PurchaseYield = "YIELD_GOLD"},
    },
    Units = {
        UNIT_WARRIOR = {Hash = 200, Index = 20, PurchaseYield = "YIELD_GOLD", FormationClass = "LAND"},
        UNIT_SCOUT = {Hash = 201, Index = 21, FormationClass = "LAND"},
    },
    Districts = {DISTRICT_CAMPUS = {Hash = 300, Index = 30}},
    Projects = {PROJECT_X = {Hash = 400, Index = 40}},
}
STATE = {visible = true, can = true, cost = 120, gold = 500, faith = 90}
FAITH_ENABLED = {}
REQ = {}
local gold = {
    GetPurchaseCost = function() return STATE.cost end,
    IsBuildingFaithPurchaseEnabled = function(_, h) return FAITH_ENABLED[h] == true end,
    IsUnitFaithPurchaseEnabled = function(_, h) return FAITH_ENABLED[h] == true end,
}
local city = {
    GetID = function() return 65536 end,
    GetX = function() return 3 end,
    GetY = function() return 4 end,
    GetGold = function() return gold end,
}
CityManager = {
    GetCity = function() return city end,
    CanStartCommand = function(_, _, visibleOnly)
        if visibleOnly then return STATE.visible end
        if STATE.can then return true, {} end
        return false, {FailureReasons = {"LOC_NOT_ENOUGH_GOLD"}}
    end,
    RequestCommand = function(_, _, params) REQ[#REQ + 1] = params end,
}
Map = {GetUnitsAt = function() return nil end}
Players = {[0] = {
    GetTreasury = function() return {GetGoldBalance = function() return STATE.gold end} end,
    GetReligion = function() return {GetFaithBalance = function() return STATE.faith end} end,
}}
"""

WALLS_NO_GOLD = (
    "ERR:CANNOT_PURCHASE|BUILDING_WALLS can't be bought with gold "
    "(the game only allows production)"
)


def _runtime(fake: str):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(fake)
    return lua, lines


def _buy(item_type, item_name, yield_type="YIELD_GOLD", setup=""):
    lua, lines = _runtime(PURCHASE_FAKE)
    if setup:
        lua.execute(setup)
    lua.execute(lq.build_purchase_item(7, item_type, item_name, yield_type))
    return lua, lines


@pytest.mark.parametrize(
    "item_type, item_name, yield_type, setup, expected",
    [
        # Walls: no PurchaseYield, so gold is refused even though the engine allows it
        ("BUILDING", "BUILDING_WALLS", "YIELD_GOLD", "", WALLS_NO_GOLD),
        (
            "BUILDING", "BUILDING_WALLS", "YIELD_GOLD", "FAITH_ENABLED[100] = true",
            WALLS_NO_GOLD,
        ),
        (
            "BUILDING", "BUILDING_WALLS", "YIELD_FAITH", "",
            "ERR:CANNOT_PURCHASE|BUILDING_WALLS can't be bought with faith "
            "(the game only allows production)",
        ),
        (
            "UNIT", "UNIT_SCOUT", "YIELD_GOLD", "",
            "ERR:CANNOT_PURCHASE|UNIT_SCOUT can't be bought with gold "
            "(the game only allows production)",
        ),
        (
            "PROJECT", "PROJECT_X", "YIELD_GOLD", "",
            "ERR:CANNOT_PURCHASE|PROJECT_X can't be bought with gold "
            "(the game only allows production)",
        ),
        (
            "BUILDING", "BUILDING_LIBRARY", "YIELD_FAITH", "",
            "ERR:CANNOT_PURCHASE|BUILDING_LIBRARY can't be bought with faith "
            "(the game only allows production)",
        ),
        (
            "BUILDING", "BUILDING_LIBRARY", "YIELD_GOLD", "STATE.visible = false",
            "ERR:CANNOT_PURCHASE|BUILDING_LIBRARY is not offered for purchase in this city",
        ),
    ],
)
def test_refused_purchases(item_type, item_name, yield_type, setup, expected):
    lua, lines = _buy(item_type, item_name, yield_type, setup)
    assert lines[0] == expected
    assert lua.eval("#REQ") == 0


@pytest.mark.parametrize(
    "item_type, item_name, yield_type, setup, shown",
    [
        ("BUILDING", "BUILDING_LIBRARY", "YIELD_GOLD", "", "BUILDING_LIBRARY"),
        ("BUILDING", "BUILDING_SHRINE", "YIELD_GOLD", "", "BUILDING_SHRINE"),
        ("BUILDING", "BUILDING_SHRINE", "YIELD_FAITH", "FAITH_ENABLED[102] = true", "BUILDING_SHRINE"),
        ("BUILDING", "BUILDING_WALLS", "YIELD_FAITH", "FAITH_ENABLED[100] = true", "BUILDING_WALLS"),
        ("UNIT", "UNIT_WARRIOR", "YIELD_GOLD", "", "UNIT_WARRIOR"),
        ("UNIT", "UNIT_SCOUT", "YIELD_FAITH", "FAITH_ENABLED[201] = true", "UNIT_SCOUT"),
        ("DISTRICT", "DISTRICT_CAMPUS", "YIELD_GOLD", "", "DISTRICT_CAMPUS"),
    ],
)
def test_offered_purchases_go_through(item_type, item_name, yield_type, setup, shown):
    lua, lines = _buy(item_type, item_name, yield_type, setup)
    assert lines[0].startswith(f"OK:PURCHASED|{shown}|cost=120")
    assert lua.eval("#REQ") == 1
    expected_yield = 1 if yield_type == "YIELD_FAITH" else 0
    assert lua.eval("REQ[1].yield") == expected_yield


def test_faith_flag_does_not_open_gold_for_walls():
    lua, lines = _buy("BUILDING", "BUILDING_WALLS", "YIELD_GOLD", "FAITH_ENABLED[100] = true")
    assert lines[0] == WALLS_NO_GOLD
    assert lua.eval("#REQ") == 0


def test_engine_refusal_still_reported_after_offer_check():
    lua, lines = _buy("BUILDING", "BUILDING_LIBRARY", "YIELD_GOLD", "STATE.can = false")
    assert lines[0] == "ERR:CANNOT_PURCHASE|LOC_NOT_ENOUGH_GOLD"
    assert lua.eval("#REQ") == 0


def test_only_gold_and_faith_can_buy():
    lua, lines = _buy("BUILDING", "BUILDING_LIBRARY", "YIELD_FOOD")
    assert lines[0] == (
        "ERR:INVALID_YIELD|Can only purchase with YIELD_GOLD or YIELD_FAITH, got YIELD_FOOD"
    )
    assert lua.eval("#REQ") == 0


# production listing -----------------------------------------------------------

PRODUCTION_FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
CityOperationTypes = {
    BUILD = 1, PARAM_UNIT_TYPE = "unit", PARAM_BUILDING_TYPE = "building",
    PARAM_DISTRICT_TYPE = "district", PARAM_PROJECT_TYPE = "project",
    PARAM_X = "x", PARAM_Y = "y", PARAM_INSERT_MODE = "mode", VALUE_EXCLUSIVE = 1,
}
MilitaryFormationTypes = {STANDARD_MILITARY_FORMATION = 0}
local function listed(rows)
    local byName = {}
    for _, r in ipairs(rows) do byName[r.Name] = r end
    return setmetatable(byName, {__call = function()
        local i = 0
        return function() i = i + 1; return rows[i] end
    end})
end
GameInfo = {
    Yields = {YIELD_GOLD = {Index = 0}},
    Units = listed({
        {Name = "UNIT_WARRIOR", Hash = 200, Index = 20, UnitType = "UNIT_WARRIOR", Cost = 10, PurchaseYield = "YIELD_GOLD"},
        {Name = "UNIT_SCOUT", Hash = 201, Index = 21, UnitType = "UNIT_SCOUT", Cost = 20},
    }),
    Buildings = listed({
        {Name = "BUILDING_WALLS", Hash = 100, Index = 10, BuildingType = "BUILDING_WALLS", Cost = 80, IsWonder = false},
        {Name = "BUILDING_LIBRARY", Hash = 101, Index = 11, BuildingType = "BUILDING_LIBRARY", Cost = 90, IsWonder = false, PurchaseYield = "YIELD_GOLD"},
    }),
    Districts = listed({}),
    Projects = listed({}),
}
-- The engine prices everything; the listing must hide the ones the panel doesn't sell
GOLD_COST = {[100] = 160, [101] = 180, [200] = 40, [201] = 50}
local gold = {GetPurchaseCost = function(_, _, h) return GOLD_COST[h] or -1 end}
local bq = {
    CanProduce = function() return true end,
    GetTurnsLeft = function() return 3 end,
    GetProductionCost = function() return 0 end,
    GetCurrentProductionTypeHash = function() return 0 end,
}
local city = {
    GetID = function() return 65536 end,
    GetName = function() return "Rome" end,
    GetBuildQueue = function() return bq end,
    GetGold = function() return gold end,
    GetBuildings = function()
        return {HasBuilding = function() return false end, IsPillaged = function() return false end}
    end,
    GetDistricts = function() return {Members = function() return ipairs({}) end} end,
}
CityManager = {
    GetCity = function() return city end,
    CanStartOperation = function() return true end,
}
Players = {[0] = {
    GetTrade = function() return {GetOutgoingRouteCapacity = function() return 5 end} end,
    GetUnits = function() return {Members = function() return ipairs({}) end} end,
}}
"""


def _production():
    lua, lines = _runtime(PRODUCTION_FAKE)
    lua.execute(lq.build_city_production_query(65536))
    return lines, lq.parse_city_production_response(lines)


def test_production_listing_omits_gold_price_for_walls():
    lines, opts = _production()
    assert "BUILDING|BUILDING_WALLS|80|3|-1" in lines
    walls = next(o for o in opts if o.item_name == "BUILDING_WALLS")
    assert walls.gold_cost == -1
    text = nr.narrate_city_production(opts)
    walls_line = next(x for x in text.splitlines() if "BUILDING_WALLS" in x)
    assert "buy" not in walls_line


def test_production_listing_keeps_gold_price_where_panel_sells_it():
    _, opts = _production()
    library = next(o for o in opts if o.item_name == "BUILDING_LIBRARY")
    warrior = next(o for o in opts if o.item_name == "UNIT_WARRIOR")
    scout = next(o for o in opts if o.item_name == "UNIT_SCOUT")
    assert library.gold_cost == 180
    assert warrior.gold_cost == 40
    assert scout.gold_cost == -1
    text = nr.narrate_city_production(opts)
    assert "BUILDING_LIBRARY (cost 90, 3 turns, buy: 180g)" in text
