"""Nuclear reactor age watcher: query, snapshot tripwire, render and end_turn warning."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.end_turn import _check_empire_warnings
from civ_mcp.scripting import snapshot as sn
import test_scripting_snapshot as ts

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Buildings = {BUILDING_POWER_PLANT = {Index = 7}}}
AGE = {}; TH = {}
local function city(id, name, plant)
    local c = {}
    function c:GetID() return id end
    function c:GetName() return name end
    function c:GetBuildings() return {HasBuilding = function(_, idx) return plant and idx == 7 end} end
    return c
end
CITIES = {city(1, "Aquileia", true), city(2, "Rome", false), city(3, "Os|tia", true)}
Players = {[0] = {GetCities = function() return {Members = function() return ipairs(CITIES) end} end}}
Game.GetFalloutManager = function()
    return {
        GetReactorAge = function(_, c) return AGE[c:GetID()] or 0 end,
        GetReactorAccidentThreshold = function(_, c) return TH[c:GetID()] or 0 end,
    }
end
"""


def _rt():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    return lua, lines


def test_reactor_query_lists_only_nuclear_plants():
    lua, lines = _rt()
    lua.execute("AGE[1] = 9; TH[3] = 1; AGE[3] = 21")
    lua.execute(lq.build_reactor_query())
    rows = lq.parse_reactors(lines)
    assert [(r["name"], r["age"], r["threshold"]) for r in rows] == [
        ("Aquileia", 9, 0),
        ("Os/tia", 21, 1),
    ]


def test_reactor_query_is_silent_without_the_fallout_manager():
    lua, lines = _rt()
    lua.execute("Game.GetFalloutManager = nil")
    lua.execute(lq.build_reactor_query())
    assert lq.parse_reactors(lines) == []
    lua, lines = _rt()
    lua.execute("Game.GetFalloutManager = function() error('base game') end")
    lua.execute(lq.build_reactor_query())
    assert lq.parse_reactors(lines) == []
    lua, lines = _rt()
    lua.execute("GameInfo.Buildings.BUILDING_POWER_PLANT = nil")
    lua.execute(lq.build_reactor_query())
    assert lq.parse_reactors(lines) == []


def test_reactor_helpers():
    assert not lq.reactor_at_risk(7, 0)
    assert lq.reactor_at_risk(8, 0) and lq.reactor_at_risk(3, 1)
    msg = lq.reactor_risk_message("Aquileia", 9, 0)
    assert msg == (
        "Aquileia reactor age 9: minor accident risk at 10, major 20, "
        "catastrophic 30; queue PROJECT_RECOMMISSION_REACTOR"
    )
    assert "accident tier 2/3 possible now" in lq.reactor_risk_message("X", 25, 2)
    assert lq.parse_reactors(["REACTOR|x", "junk", "REACTOR|4|9|0|A|B"])[0]["name"] == "A|B"


def _snap(reactors, cities=None):
    return {
        "turn": 10, "game_id": "g", "overview": {}, "units": [], "cities": cities or [],
        "threats": [], "civs": [], "distances": {"city_threat": [], "unit_threat": []},
        "reactors": reactors, "errors": [],
    }


def _r(name, age, th=0, cid=1):
    return {"city_id": cid, "age": age, "threshold": th, "name": name}


def test_snapshot_tripwire_and_reactors_line():
    rep = sn.build_report(_snap([_r("Aquileia", 9), _r("Ostia", 3, cid=2)]), None, None)
    wires = [w for w in rep["tripwires"] if w["kind"] == "REACTOR_RISK"]
    assert [w["msg"] for w in wires] == [lq.reactor_risk_message("Aquileia", 9, 0)]
    text = sn.render(rep)
    assert "Reactors: Aquileia age 9, Ostia age 3" in text
    assert text.splitlines()[1].startswith("!! REACTOR_RISK")


def test_tripwire_thresholds_and_recommission_in_progress():
    assert not [w for w in sn.build_report(_snap([_r("A", 7)]), None, None)["tripwires"]
                if w["kind"] == "REACTOR_RISK"]
    assert [w for w in sn.build_report(_snap([_r("A", 5, th=1)]), None, None)["tripwires"]
            if w["kind"] == "REACTOR_RISK"]
    # already recommissioning: still listed in the Reactors line, but no tripwire
    cities = [{"city_id": 65537, "name": "A", "x": 1, "y": 1,
               "currently_building": "PROJECT_RECOMMISSION_REACTOR"}]
    rep = sn.build_report(_snap([_r("A", 12, cid=1)], cities), None, None)
    assert not [w for w in rep["tripwires"] if w["kind"] == "REACTOR_RISK"]
    assert "Reactors: A age 12" in sn.render(rep)
    # live reactor rows carry the full city id, not the % 65536 form
    rep = sn.build_report(_snap([_r("A", 12, cid=458758)],
                                [dict(cities[0], city_id=458758)]), None, None)
    assert not [w for w in rep["tripwires"] if w["kind"] == "REACTOR_RISK"]
    assert "Reactors:" not in sn.render(sn.build_report(_snap([]), None, None))


class Conn:
    def __init__(self, lines):
        self.lines = lines

    async def execute_write(self, lua, timeout=5.0):
        if isinstance(self.lines, Exception):
            raise self.lines
        return self.lines


class GS:
    def __init__(self, lines):
        self.conn = Conn(lines)


def test_end_turn_warning():
    async def run(lines):
        return [e for e in (await _check_empire_warnings(GS(lines), None))[0] if "REACTOR" in e.message]

    ev = asyncio.run(run(["REACTOR|1|9|0|Aquileia", "REACTOR|2|3|0|Rome"]))
    assert len(ev) == 1 and ev[0].priority == 2
    assert "REACTOR RISK: Aquileia reactor age 9" in ev[0].message
    ev = asyncio.run(run(["REACTOR|1|22|2|Aquileia"]))
    assert ev[0].priority == 1
    assert asyncio.run(run(RuntimeError("lua down"))) == []


def test_capture_records_reactors_and_survives_failure():
    gs = ts.FakeGS([ts._unit(65536, 5, 5)], [ts._city(1, "Rome", 4, 4)], [], [], [])
    gs.conn.space = ["REACTOR|1|9|0|Aquileia", "---END---"]
    snap = asyncio.run(sn.capture(gs))
    assert snap["reactors"] == [{"city_id": 1, "age": 9, "threshold": 0, "name": "Aquileia"}]

    async def boom(code, timeout=5.0):
        raise RuntimeError("lua down")

    gs.conn.execute_write = boom
    snap = asyncio.run(sn.capture(gs))
    assert snap["reactors"] == [] and any(e.startswith("reactors:") for e in snap["errors"])
