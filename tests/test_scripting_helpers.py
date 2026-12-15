from __future__ import annotations

import pytest

from civ_mcp.scripting import helpers
from civ_mcp.scripting.errors import Abort


class FakeCiv:
    def __init__(self, lines=None, tool_result="Moved"):
        self.lines = lines or []
        self.lua_calls: list[tuple[str, str, bool]] = []
        self.tool_calls: list[tuple[str, dict]] = []
        self.tool_result = tool_result

    def lua(self, code, context="gamecore", readonly=True):
        self.lua_calls.append((code, context, readonly))
        return self.lines

    def tool(self, name, **params):
        self.tool_calls.append((name, params))
        return self.tool_result


def test_require():
    helpers.require(True, "x")
    with pytest.raises(Abort, match="boom"):
        helpers.require(False, "boom")


def test_distance():
    civ = FakeCiv(["7", "---END---"])
    assert helpers.distance(civ, 1, 2, 3, 4) == 7
    code, ctx, ro = civ.lua_calls[0]
    assert "Map.GetPlotDistance(1, 2, 3, 4)" in code and code.rstrip().endswith('print("---END---")')
    assert ctx == "gamecore" and ro
    with pytest.raises(Abort):
        helpers.distance(FakeCiv(["---END---"]), 0, 0, 1, 1)


REPORT = {
    "hot_zones": [{"x": 10, "y": 10, "r": 2, "why": "t"}],
    "tripwires": [{"kind": "WOUNDED_EXPOSED", "x": 1, "y": 1}, {"kind": "NEW_WAR"}],
}


def test_hot_zone_hits_batches_one_call():
    civ = FakeCiv(["HIT|10|11", "HOTZONE_OK", "---END---"])
    hits = helpers.hot_zone_hits(civ, REPORT, [(10, 11), (20, 20), (10, 11)])
    assert hits == {(10, 11)}
    assert len(civ.lua_calls) == 1
    assert "{10,10,2}" in civ.lua_calls[0][0]


def test_in_hot_zone_paths():
    civ = FakeCiv(["---END---"])
    assert helpers.in_hot_zone({"hot_zones": []}, 1, 1, civ) is False
    assert civ.lua_calls == []
    assert helpers.in_hot_zone(REPORT, 10, 11, FakeCiv(["HIT|10|11", "HOTZONE_OK"])) is True
    assert helpers.in_hot_zone(REPORT, 10, 11, FakeCiv(["HOTZONE_OK"])) is False
    # No completion marker: fail closed with the box test.
    assert helpers.in_hot_zone(REPORT, 10, 11, FakeCiv([])) is True
    # no civ: conservative box test, never misses a real hit
    assert helpers.in_hot_zone(REPORT, 12, 12) is True
    assert helpers.in_hot_zone(REPORT, 13, 10) is False


def test_wounded_exposed():
    assert helpers.wounded_exposed(REPORT) == [REPORT["tripwires"][0]]
    assert helpers.wounded_exposed({}) == []


def test_siege_ring_gaps():
    civ = FakeCiv(["GAP|5|6", "GAP|6|6", "garbage", "---END---"])
    assert helpers.siege_ring_gaps(civ, 5, 5) == [(5, 6), (6, 6)]
    code, ctx, ro = civ.lua_calls[0]
    assert ctx == "ingame" and ro
    assert "GetAdjacentPlot(5, 5, d)" in code and code.rstrip().endswith('print("---END---")')


def test_river_safe_tiles():
    civ = FakeCiv(["SAFE|1|2", "SAFE|3|4", "---END---"])
    assert helpers.river_safe_tiles(civ, 2, 2) == [(1, 2), (3, 4)]
    code, ctx, ro = civ.lua_calls[0]
    assert "IsRiverCrossingToPlot" in code and ctx == "ingame" and ro


def test_move_and_verify():
    civ = FakeCiv(tool_result="Moving to (3,4)")
    assert helpers.move_and_verify(civ, 65536, 3, 4) == "Moving to (3,4)"
    assert civ.tool_calls == [
        ("unit_action", {"unit_id": 65536, "action": "move", "target_x": 3, "target_y": 4})
    ]
    with pytest.raises(Abort):
        helpers.move_and_verify(FakeCiv(tool_result="Error: blocked"), 1, 1, 1)


def test_cheb_wrap_and_fallback_with_map():
    m = {"w": 40, "h": 20, "wrap_x": True}
    assert helpers.cheb(1, 5, 39, 5, m) == 2
    assert helpers.cheb(1, 5, 39, 5) == 38
    assert helpers.cheb(1, 5, 39, 5, {"w": 40, "wrap_x": False}) == 38
    rep = {"hot_zones": [{"x": 1, "y": 5, "r": 2, "why": "t"}], "map": m}
    assert helpers.in_hot_zone(rep, 39, 5) is True
    rep["map"] = {"w": None, "h": None, "wrap_x": True}
    assert helpers.in_hot_zone(rep, 39, 5) is False


def test_hot_zone_hits_fail_closed_without_marker():
    rep = {"hot_zones": [{"x": 10, "y": 10, "r": 2, "why": "t"}]}
    civ = FakeCiv(["---END---"])
    assert helpers.hot_zone_hits(civ, rep, [(11, 11), (30, 30)]) == {(11, 11)}
    ok = FakeCiv(["HOTZONE_OK"])
    assert helpers.hot_zone_hits(ok, rep, [(11, 11)]) == set()


def test_siege_ring_gaps_skips_impassable_in_lua():
    civ = FakeCiv(["---END---"])
    helpers.siege_ring_gaps(civ, 5, 5)
    assert "IsImpassable" in civ.lua_calls[0][0]


def test_cavalry_exposed():
    rep = {"tripwires": [{"kind": "CAVALRY_EXPOSED", "unit_id": 1}, {"kind": "WOUNDED_EXPOSED"}]}
    assert helpers.cavalry_exposed(rep) == [rep["tripwires"][0]]
    assert helpers.cavalry_exposed({}) == []


def test_idle_builders_from_snapshot_report_and_objects():
    from types import SimpleNamespace

    snap = {
        "units": [
            {"unit_id": 1, "unit_type": "UNIT_BUILDER", "build_charges": 2, "moves_remaining": 2},
            {"unit_id": 2, "unit_type": "UNIT_BUILDER", "build_charges": 2, "moves_remaining": 0},
            {"unit_id": 3, "unit_type": "UNIT_BUILDER", "build_charges": 0, "moves_remaining": 2},
            {"unit_id": 4, "unit_type": "UNIT_MILITARY_ENGINEER", "build_charges": 1, "moves_remaining": 1},
            {"unit_id": 5, "unit_type": "UNIT_GREAT_ENGINEER", "build_charges": 2, "moves_remaining": 2},
            {"unit_id": 6, "unit_type": "UNIT_WARRIOR", "build_charges": 0, "moves_remaining": 2},
        ]
    }
    assert [u["unit_id"] for u in helpers.idle_builders(snap)] == [1, 4]
    # a snapshot's own class data adds modded builder types
    snap["unit_classes"] = {"builder": ["UNIT_GREAT_ENGINEER"]}
    assert [u["unit_id"] for u in helpers.idle_builders(snap)] == [1, 4, 5]
    assert helpers.idle_builders(snap, builder_types=["UNIT_BUILDER"])[0]["unit_id"] == 1
    # report rows use charges/moves
    rep_units = [
        {"unit_id": 7, "unit_type": "UNIT_BUILDER", "charges": 3, "moves": 2},
        {"unit_id": 8, "unit_type": "UNIT_BUILDER", "charges": 3, "moves": 0},
    ]
    assert [u["unit_id"] for u in helpers.idle_builders(rep_units)] == [7]
    obj = SimpleNamespace(unit_id=9, unit_type="UNIT_BUILDER", build_charges=1, moves_remaining=1.0)
    assert helpers.idle_builders([obj]) == [obj]
    assert helpers.idle_builders({}) == [] and helpers.idle_builders(None) == []
