"""City amenities, project progress and power: Lua, parsing, narration, snapshot wires."""

from __future__ import annotations

import pytest

import civ_mcp.lua as lq
import civ_mcp.narrate as nr
from civ_mcp.lua import models as m
from civ_mcp.scripting import snapshot as sn

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Projects = {[777] = {ProjectType = "PROJECT_TERRESTRIAL_LASER", Index = 4}}}
local function power(full, req, free, temp, freeSrc, reqSrc, byProject)
    return {
        IsFullyPowered = function() return full end,
        IsFullyPoweredByActiveProject = function() return byProject == true end,
        GetRequiredPower = function() return req end,
        GetFreePower = function() return free end,
        GetTemporaryPower = function() return temp end,
        GetFreePowerSources = function() return freeSrc end,
        GetTemporaryPowerSources = function() return {} end,
        GetRequiredPowerSources = function() return reqSrc end,
    }
end
local function city(id, amH, amN, hash, prog, cost, pw)
    return {
        GetID = function() return id end,
        GetGrowth = function()
            return {GetAmenities = function() return amH end, GetAmenitiesNeeded = function() return amN end}
        end,
        GetBuildQueue = function()
            return {
                GetCurrentProductionTypeHash = function() return hash end,
                GetProjectProgress = function(_, i) return i == 4 and prog or 0 end,
                GetProjectCost = function(_, i) return i == 4 and cost or 0 end,
            }
        end,
        GetPower = pw and function() return pw end or nil,
    }
end
CITIES = {
    city(65536, 3, 5, 777, 364.6, 402, power(false, 8, 2, 1, {{["Coal|Plant"] = 2}}, {{Factory = 2}, {["Research Lab"] = 6}})),
    city(65537, 4, 4, 123, 0, 0, power(true, 0, 0, 0, {}, {})),
    city(65538, 2, 2, 0, 0, 0, nil),
    city(65539, 1, 1, 0, 0, 0, power(false, 6, 1, 0, {}, {}, true)),
}
Players = {[0] = {GetCities = function() return {Members = function() return ipairs(CITIES) end} end}}
"""


def _run_status() -> list[str]:
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    lua.execute(lq.build_city_status_query())
    return lines


def _city(cid, name, **kw):
    base = dict(
        city_id=cid, name=name, x=1, y=2, population=5, food=0, production=0, gold=0,
        science=0, culture=0, faith=0, housing=6, amenities=0, turns_to_grow=5,
    )
    base.update(kw)
    return m.CityInfo(**base)


def test_status_query_reads_amenities_project_and_power():
    lines = _run_status()
    assert lines[-1] == lq.SENTINEL
    st = lq.parse_city_status(lines)
    a = st[65536]
    assert (a["amenities_have"], a["amenities_need"]) == (3, 5)
    assert a["project"] == "PROJECT_TERRESTRIAL_LASER"
    assert (a["project_progress"], a["project_cost"]) == (364, 402)
    assert a["power_full"] is False
    assert (a["power_required"], a["power_have"]) == (8.0, 3.0)
    assert a["power_sources"] == ["Coal/Plant:2.0"]
    assert sorted(a["power_needs"]) == ["Factory:2.0", "Research Lab:6.0"]
    # not a project, no power needed
    b = st[65537]
    assert b["project"] == "" and b["project_progress"] is None
    assert b["power_full"] is True and b["power_required"] == 0.0
    # no GetPower (pre-Gathering Storm): defaults, no crash
    assert st[65538]["power_full"] is True and st[65538]["power_sources"] == []


def test_apply_status_and_narrate_cities():
    st = lq.parse_city_status(_run_status())
    laser = _city(65536, "Rome", currently_building="PROJECT_TERRESTRIAL_LASER",
                  production_turns_left=1)
    other = _city(65537, "Ostia", currently_building="BUILDING_X")
    lq.apply_city_status([laser, other], st)
    assert (laser.project_progress, laser.project_cost) == (364, 402)
    assert other.project_progress is None
    assert lq.power_shortfall(laser) == 5.0 and lq.power_shortfall(other) == 0
    assert lq.amenity_shortfall(laser) == 2 and lq.amenity_shortfall(other) == 0

    out = nr.narrate_cities([laser, other], [], {"COAL": 12, "OIL": 0, "URANIUM": 4})
    assert "Building: PROJECT_TERRESTRIAL_LASER 364/402 (1 turns)" in out
    assert "Amenities 3/5 SHORT" in out and "Amenities 4/4 |" in out
    assert "!! Power 3/8 UNPOWERED (short 5) from Coal/Plant:2.0" in out
    assert "fuel: Coal 12, Oil 0, Uranium 4" in out
    assert "PROJECT_TERRESTRIAL_LASER needs full power" in out


def test_narrate_cities_without_status_keeps_old_amenities():
    out = nr.narrate_cities([_city(1, "Rome", amenities=-2)])
    assert "Amenities -2 |" in out and "Power" not in out


def test_fuel_stock_from_stockpiles():
    rows = lq.parse_stockpile_response(
        ["STOCKPILE|COAL|12|50|2|1|0", "STOCKPILE|IRON|9|50|1|0|0", "STOCKPILE|URANIUM|4|50|0|0|0"]
    )
    fuel = lq.fuel_stock(rows)
    assert fuel == {"COAL": 12, "URANIUM": 4}
    assert lq.format_fuel(fuel) == "Coal 12, Uranium 4"


def test_city_production_marks_current_project():
    lines = [
        "PROJECTS:",
        "PROJECT|PROJECT_TERRESTRIAL_LASER|402|1|-1",
        "PROJECT|PROJECT_CARBON_RECAPTURE|300|5|-1",
        "CURPROJ|PROJECT_TERRESTRIAL_LASER|364|402|1",
    ]
    opts = lq.parse_city_production_response(lines)
    laser = next(o for o in opts if o.item_name == "PROJECT_TERRESTRIAL_LASER")
    assert laser.progress == 364
    out = nr.narrate_city_production(opts)
    assert out.startswith("Current project: PROJECT_TERRESTRIAL_LASER 364/402 1t")
    assert "PROJECT_TERRESTRIAL_LASER [BUILDING NOW: 364/402, 1 turns]" in out
    assert "PROJECT_CARBON_RECAPTURE (cost 300, 5 turns)" in out


def test_city_production_adds_current_project_missing_from_list():
    opts = lq.parse_city_production_response(["CURPROJ|PROJECT_X|10|100|9"])
    assert [(o.item_name, o.progress, o.cost, o.turns) for o in opts] == [
        ("PROJECT_X", 10, 100, 9)
    ]


def test_city_production_query_reads_progress():
    q = lq.build_city_production_query(65536)
    assert "CURPROJ|" in q and "GetProjectProgress" in q


# snapshot ---------------------------------------------------------------------


def _snap(cities, turn=10, fuel=None, spies=None):
    return {
        "turn": turn,
        "game_id": "g",
        "overview": {"player_id": 0},
        "cities": cities,
        "units": [],
        "threats": [],
        "civs": [],
        "distances": {},
        "fuel": fuel or {},
        "spies": spies,
        "nukes": None,
    }


def _crow(cid, name, have=None, need=None, **kw):
    row = {
        "city_id": cid, "name": name, "x": cid, "y": 0, "population": 5,
        "currently_building": "BUILDING_X", "production_turns_left": 3,
        "amenities_have": have, "amenities_need": need,
    }
    row.update(kw)
    return row


def test_unpowered_tripwire_flags_laser_and_fuel():
    cities = [
        _crow(1, "Rome", power_required=8.0, power_have=3.0, power_full=False,
              currently_building="PROJECT_TERRESTRIAL_LASER", project_progress=364,
              project_cost=402, production_turns_left=1),
        _crow(2, "Ostia", power_required=4.0, power_have=4.0, power_full=True),
    ]
    rep = sn.build_report(_snap(cities, fuel={"COAL": 0, "OIL": 3}), None, None)
    wires = [w for w in rep["tripwires"] if w["kind"] == "UNPOWERED"]
    assert len(wires) == 1
    w = wires[0]
    assert w["msg"].startswith("Rome power 3/8 (short 5); fuel: Coal 0, Oil 3")
    assert "building PROJECT_TERRESTRIAL_LASER" in w["msg"] and w["powered_project"]
    text = sn.render(rep)
    assert "Rome (1,0) pop 5 | PROJECT_TERRESTRIAL_LASER 364/402 1t" in text
    assert "power 3/8" in text


def test_amenity_short_needs_three_cities():
    two = [_crow(1, "A", 1, 3), _crow(2, "B", 2, 3), _crow(3, "C", 4, 3)]
    rep = sn.build_report(_snap(two), None, None)
    assert not [w for w in rep["tripwires"] if w["kind"] == "AMENITY_SHORT"]
    three = two + [_crow(4, "D", 0, 4)]
    rep = sn.build_report(_snap(three), None, None)
    w = next(w for w in rep["tripwires"] if w["kind"] == "AMENITY_SHORT")
    assert (w["count"], w["total"]) == (3, 7)
    assert w["msg"] == "3 cities below amenity need, total short 7: D -4, A -2, B -1"
    assert "amenities 0/4" in sn.render(rep)


def test_amenity_jump_diff():
    prev = _snap([_crow(i, f"C{i}", 5, 4) for i in range(5)], turn=9)
    cur = _snap([_crow(i, f"C{i}", 2, 4) for i in range(5)], turn=10)
    rep = sn.build_report(cur, prev, None)
    jump = [d for d in rep["ai_turn_diff"] if d["kind"] == "AMENITY_JUMP"]
    assert jump and jump[0]["msg"].startswith("Cities below amenity need 0 -> 5")
    # a rise of 2 is not a jump; unknown previous amenities never are
    small = _snap([_crow(i, f"C{i}", 2 if i < 2 else 5, 4) for i in range(5)])
    assert not [d for d in sn.build_report(small, prev, None)["ai_turn_diff"]
                if d["kind"] == "AMENITY_JUMP"]
    blind = _snap([_crow(i, f"C{i}") for i in range(5)], turn=9)
    assert not [d for d in sn.build_report(cur, blind, None)["ai_turn_diff"]
                if d["kind"] == "AMENITY_JUMP"]


def test_powered_by_active_project_shows_supplied_equals_required():
    st = lq.parse_city_status(_run_status())[65539]
    assert st["power_full"] is True and st["power_have"] == st["power_required"] == 6.0


def test_non_finite_fields_are_skipped_per_field():
    st = lq.parse_city_status(
        ["CITYSTAT|7|nan|3|PROJECT_X|-nan|inf|0|inf|2.0|a:1.0|b:2.0"]
    )[7]
    assert st["amenities_have"] is None and st["amenities_need"] == 3
    assert st["project_progress"] is None and st["project_cost"] is None
    # unreadable requirement: no shortfall claimed, the rest still read
    assert st["power_full"] is True and st["power_have"] == 2.0
    assert st["power_sources"] == ["a:1.0"]


def test_current_project_turns_win_over_list_estimate():
    opts = lq.parse_city_production_response(
        ["PROJECT|PROJECT_X|100|5|-1", "CURPROJ|PROJECT_X|90|100|1"]
    )
    assert opts[0].turns == 1


def test_amenity_jump_ignores_cities_unreadable_last_time():
    prev = _snap([_crow(1, "A", 5, 4)] + [_crow(i, f"C{i}") for i in range(2, 6)], turn=9)
    cur = _snap([_crow(i, f"C{i}", 2, 4) for i in range(1, 6)], turn=10)
    rep = sn.build_report(cur, prev, None)
    assert not [d for d in rep["ai_turn_diff"] if d["kind"] == "AMENITY_JUMP"]
