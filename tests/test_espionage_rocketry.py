"""Spy DISRUPT_ROCKETRY targets the Spaceport district tile, not the city center."""

from __future__ import annotations

import zlib

import pytest

import civ_mcp.lua as lq
from civ_mcp.lua import espionage as esp

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
UnitOperationTypes = {PARAM_X0 = "X0", PARAM_Y0 = "Y0"}
GameInfo = {
    Units = {[1] = {UnitType = "UNIT_SPY"}},
    Districts = {DISTRICT_SPACEPORT = {Index = 9}, DISTRICT_CITY_CENTER = {Index = 1}},
    UnitOperations = function() return function() return nil end end,
}
CAN = {}      -- CAN["hash@x,y"] = true
REQ = {}
SP = SP_TILE  -- {x, y} or nil
local function district(t, x, y)
    return {GetType = function() return t end, GetX = function() return x end, GetY = function() return y end}
end
local city = {
    GetName = function() return "Canberra" end,
    GetOwner = function() return 1 end,
    GetDistricts = function()
        return {Members = function()
            local list = {district(1, 12, 25)}
            if SP then list[#list + 1] = district(9, SP[1], SP[2]) end
            return ipairs(list)
        end}
    end,
}
CityManager = {GetCityAt = function(x, y) if x == 12 and y == 25 then return city end end}
local spy = {
    GetType = function() return 1 end, GetX = function() return 12 end, GetY = function() return 25 end,
    GetName = function() return "Spy" end, GetID = function() return 3 end,
    GetExperience = function() return nil end, GetMovesRemaining = function() return 2 end,
    GetSpyOperation = function() return -1 end,
}
UnitManager = {
    GetUnit = function() return spy end,
    CanStartOperation = function(u, h, _, p) return CAN[h .. "@" .. p.X0 .. "," .. p.Y0] == true end,
    RequestOperation = function(u, h, p) REQ[#REQ + 1] = h .. "@" .. p.X0 .. "," .. p.Y0 end,
}
Players = {[0] = {GetUnits = function()
    return {Members = function() return ipairs({spy}) end, FindID = function() return spy end}
end}}
"""

HASH = -1021949976


def _run(code_fn, sp_tile="{14, 26}", can=()):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(f"SP_TILE = {sp_tile}")
    lua.execute(FAKE)
    for c in can:
        lua.execute(f'CAN["{c}"] = true')
    lua.execute(code_fn())
    reqs = list(lua.eval("REQ").values())
    return lines, reqs


def test_hash_matches_game_hashing():
    crc = lambda n: ~zlib.crc32(n.encode()) & 0xFFFFFFFF  # noqa: E731
    signed = lambda v: v - (1 << 32) if v >= 1 << 31 else v  # noqa: E731
    assert signed(crc("UNITOPERATION_SPY_DISRUPT_ROCKETRY")) == esp._SPY_OP_HASHES["DISRUPT_ROCKETRY"]
    assert signed(crc("UNITOPERATION_SPY_COUNTERSPY")) == esp._SPY_OP_HASHES["COUNTERSPY"]


def test_listing_shows_rocketry_when_spaceport_tile_allows_it():
    lines, _ = _run(lq.build_get_spies_query, can=[f"{HASH}@14,26"])
    ops = lines[0].split("|")[9].split(",")
    assert "DISRUPT_ROCKETRY" in ops


def test_listing_omits_rocketry_when_only_city_center_allows_it_or_no_spaceport():
    lines, _ = _run(lq.build_get_spies_query, can=[f"{HASH}@12,25"])
    assert "DISRUPT_ROCKETRY" not in lines[0].split("|")[9]
    lines, _ = _run(lq.build_get_spies_query, sp_tile="nil", can=[f"{HASH}@14,26"])
    assert "DISRUPT_ROCKETRY" not in lines[0].split("|")[9]


def test_mission_targets_the_spaceport_tile_from_the_city_center():
    lines, reqs = _run(
        lambda: lq.build_spy_mission(3, "DISRUPT_ROCKETRY", 12, 25), can=[f"{HASH}@14,26"]
    )
    assert reqs == [f"{HASH}@14,26"]
    assert lines[0].startswith("OK:SPY_MISSION")


def test_mission_accepts_the_district_tile_directly():
    lines, reqs = _run(
        lambda: lq.build_spy_mission(3, "disrupt_rocketry", 14, 26), can=[f"{HASH}@14,26"]
    )
    assert reqs == [f"{HASH}@14,26"] and lines[0].startswith("OK:")


def test_mission_refused_without_a_spaceport():
    lines, reqs = _run(
        lambda: lq.build_spy_mission(3, "DISRUPT_ROCKETRY", 12, 25), sp_tile="nil", can=[]
    )
    assert reqs == [] and lines[0].startswith("ERR:CANNOT_MISSION")


def test_other_missions_still_use_the_given_tile():
    h = esp._SPY_OP_HASHES["GAIN_SOURCES"]
    lines, reqs = _run(lambda: lq.build_spy_mission(3, "GAIN_SOURCES", 12, 25), can=[f"{h}@12,25"])
    assert reqs == [f"{h}@12,25"] and lines[0].startswith("OK:")


def test_unknown_mission_lists_rocketry():
    lines, _ = _run(lambda: lq.build_spy_mission(3, "NOPE", 12, 25))
    assert "DISRUPT_ROCKETRY" in lines[0]
