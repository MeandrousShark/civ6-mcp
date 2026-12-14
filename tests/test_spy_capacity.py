"""Spy capacity (N/M spies), SPY_SLOT_OPEN, and the snapshot capture of batch B data."""

from __future__ import annotations

import asyncio
import sys

import pytest

import civ_mcp.lua as lq
import civ_mcp.narrate as nr
from civ_mcp.lua import models as m
from civ_mcp.scripting import snapshot as sn

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Units = {[1] = {UnitType = "UNIT_SPY", Spy = true}, [2] = {UnitType = "UNIT_WARRIOR"}}}
local function unit(t) return {GetType = function() return t end} end
local myDip = {
    GetSpyCapacity = function() return CAP end,
    GetNumSpiesOffMap = function() return 2 end,
    GetNthOffMapSpy = function(_, p, i) return {ReturnTurn = i == 0 and 55 or -1} end,
    GetNumSpiesCaptured = function() return 0 end,
}
local otherDip = {
    GetNumSpiesCaptured = function() return 1 end,
    GetNthCapturedSpy = function(_, p, i) return {OwningPlayer = 0} end,
}
Players = {[0] = {
    GetDiplomacy = function() return myDip end,
    GetUnits = function() return {Members = function() return ipairs({unit(1), unit(2), unit(1)}) end} end,
}}
Game.GetPlayers = function()
    return {{GetDiplomacy = function() return myDip end, GetID = function() return 0 end},
            {GetDiplomacy = function() return otherDip end, GetID = function() return 1 end}}
end
"""


def _run(cap: int, broken: bool = False) -> list[str]:
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(f"CAP = {cap}")
    lua.execute(FAKE)
    if broken:
        lua.execute("Players[0].GetDiplomacy = nil")
    lua.execute(lq.build_spy_capacity_query())
    return lines


def test_count_matches_espionage_overview():
    # 2 spy units + 1 travelling (ReturnTurn ~= -1) + 1 captured by player 1
    assert lq.parse_spy_capacity(_run(5)) == (4, 5)
    assert _run(5)[-1] == lq.SENTINEL


def test_missing_api_gives_none():
    assert lq.parse_spy_capacity(_run(5, broken=True)) is None
    assert lq.parse_spy_capacity(["SPYCAP|x|2|1"]) is None


def test_failed_captured_lookup_means_unknown():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute("CAP = 5")
    lua.execute(FAKE)
    lua.execute("Game.GetPlayers = function() error('no players') end")
    lua.execute(lq.build_spy_capacity_query())
    assert lines[0] == "SPYCAP|3|5|0"
    assert lq.parse_spy_capacity(lines) is None
    base = {"turn": 5, "game_id": "g", "overview": {}, "cities": [], "units": [],
            "threats": [], "civs": [], "distances": {}, "spies": None}
    assert not [w for w in sn.build_report(base, None, None)["tripwires"]
                if w["kind"] == "SPY_SLOT_OPEN"]


def test_get_spies_query_includes_capacity_line():
    q = lq.build_get_spies_query()
    assert "SPYCAP|" in q and "GetSpyCapacity" in q
    # the SPYCAP line is not mistaken for a spy row
    assert lq.parse_spies_response(["SPYCAP|1|3|1"]) == []


def _spy():
    return m.SpyInfo(
        unit_id=65537, unit_index=1, name="Ortensia", x=1, y=2, rank=1, xp=0, moves=2,
        city_name="none", city_owner=-1, available_ops=[],
    )


def test_narrate_spies_shows_capacity():
    out = nr.narrate_spies([_spy()], (1, 3))
    assert out.startswith("1/3 spies (2 slots open: build or buy a spy)\nSpies (1):")
    assert nr.narrate_spies([_spy()], (3, 3)).startswith("3/3 spies\n")
    assert nr.narrate_spies([], (0, 1)).startswith("0/1 spies (1 slot open")
    assert nr.narrate_spies([]) == "No spies available yet."


def test_spy_slot_open_tripwire():
    base = {"turn": 5, "game_id": "g", "overview": {}, "cities": [], "units": [],
            "threats": [], "civs": [], "distances": {}}
    rep = sn.build_report(dict(base, spies={"count": 2, "capacity": 4}), None, None)
    w = next(w for w in rep["tripwires"] if w["kind"] == "SPY_SLOT_OPEN")
    assert w["msg"] == "2/4 spies: 2 slots open, build or buy a spy"
    for sp in ({"count": 4, "capacity": 4}, None):
        rep = sn.build_report(dict(base, spies=sp), None, None)
        assert not [w for w in rep["tripwires"] if w["kind"] == "SPY_SLOT_OPEN"]


# capture ----------------------------------------------------------------------


FAIL_SCAN = False


class _Conn:
    def __init__(self):
        self.reads: list[str] = []

    async def execute_read(self, code, timeout=5.0):
        return ["MAP|10|8|0"]

    async def execute_write(self, code, timeout=5.0):
        if "SPYCAP|" in code:
            return ["SPYCAP|1|2|1"]
        if "NWME|" in code:
            if FAIL_SCAN:
                return ["NWME|0", "NWMAP|10|8|0", "NWREV|ff", "NWFALLERR|boom"]
            return ["NWME|0", "NWMAP|10|8|0", "NWCIV|0|1|0|0|Rome", "NWREV|ff",
                    "NWFALL|3|3|0|10", "NWDONE"]
        if "STOCKPILE|" in code:
            return ["STOCKPILE|COAL|7|50|0|0|0", "STOCKPILE|OIL|0|50|0|0|0"]
        return []


class _GS:
    def __init__(self, city):
        self.conn = _Conn()
        self.city = city

    async def get_game_identity(self):
        return ("rome", 1)

    async def get_game_overview(self):
        return m.GameOverview(
            turn=10, player_id=0, civ_name="Rome", leader_name="T", gold=1.0,
            gold_per_turn=1.0, science_yield=1.0, culture_yield=1.0, faith=1.0,
            current_research="X", current_civic="Y", num_cities=1, num_units=0,
        )

    async def get_units(self):
        return []

    async def get_cities(self):
        return [self.city], []

    async def get_threat_scan(self):
        return []

    async def get_diplomacy(self):
        return []

    async def get_notifications(self):
        return []


def _city(**kw):
    base = dict(
        city_id=1, name="Rome", x=1, y=1, population=5, food=0, production=0, gold=0,
        science=0, culture=0, faith=0, housing=6, amenities=0, turns_to_grow=5,
    )
    base.update(kw)
    return m.CityInfo(**base)


def test_capture_stores_spies_nukes_and_fuel_when_unpowered():
    snap = asyncio.run(sn.capture(_GS(_city(power_required=4.0, power_have=1.0, power_full=False))))
    assert snap["spies"] == {"count": 1, "capacity": 2}
    assert snap["nukes"]["fallout"] == [[3, 3, 0, 10]]
    assert snap["fuel"] == {"COAL": 7, "OIL": 0}
    assert snap["cities"][0]["power_required"] == 4.0


def test_capture_skips_fuel_when_powered():
    snap = asyncio.run(sn.capture(_GS(_city())))
    assert snap["fuel"] == {}


def test_capture_failed_fallout_scan_is_not_a_baseline(monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "FAIL_SCAN", True)
    snap = asyncio.run(sn.capture(_GS(_city())))
    assert snap["nukes"] is None
    assert any("fallout scan failed (boom)" in e for e in snap["errors"])
