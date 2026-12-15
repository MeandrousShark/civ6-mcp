"""skip_remaining_units refuses to skip awake military units built since the last end_turn."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp import game_lifecycle, server
from civ_mcp.end_turn import _read_unit_ids
from civ_mcp.game_state import GameState
from civ_mcp.scripting.snapshot import _is_mil
from test_auto_recover import failing_read, harness  # noqa: F401  (fixture)


def row(uid, utype, x, y, moves, military=1, awake=1, full=1):
    return f"UNIT|{uid}|{utype}|{x}|{y}|{moves}|{military}|{awake}|{full}"


UNITS = [
    row(10, "UNIT_WARRIOR", 5, 6, 2),
    row(12, "UNIT_SOWAR", 7, 8, 4),
    row(13, "UNIT_BUILDER", 5, 6, 2, military=0),
    "UNITEND|3",
]


class FakeConn:
    def __init__(self, units=UNITS):
        self.units = units
        self.luas: list[str] = []

    async def execute_write(self, lua, timeout=5.0):
        self.luas.append(lua)
        if lua == lq.build_our_units_list():
            if self.units is None:
                raise RuntimeError("unit list read failed")
            return self.units
        return ["OK:FORTIFIED|0 fortified, 0 healing"]

    async def execute_read(self, lua, timeout=5.0):
        self.luas.append(lua)
        return ["OK:SKIPPED|0 units"]


def _skip(conn, known=None, exclude="", allow_new=False):
    gs = GameState(conn)  # type: ignore[arg-type]
    gs._known_unit_ids = known
    return asyncio.run(gs.skip_remaining_units(exclude, allow_new))


def test_fresh_server_has_no_record_so_nothing_is_checked():
    conn = FakeConn()
    out = _skip(conn, known=None)
    assert not out.startswith("Refused")
    assert lq.build_our_units_list() not in conn.luas


def test_new_military_unit_is_refused_and_nothing_is_skipped():
    conn = FakeConn()
    out = _skip(conn, known={10, 13})
    assert out == (
        "Refused: new military unit(s) not given orders yet (full moves): 12 UNIT_SOWAR (7,8). "
        "Give them orders, pass their ids in exclude_ids, or call with allow_new=true."
    )
    assert conn.luas == [lq.build_our_units_list()]  # no fortify or skip sent


def test_every_new_military_unit_is_listed():
    conn = FakeConn(
        [
            row(10, "UNIT_WARRIOR", 5, 6, 2),
            row(14, "UNIT_WARRIOR", 5, 6, 2),
            row(12, "UNIT_SOWAR", 7, 8, 4),
            "UNITEND|3",
        ]
    )
    out = _skip(conn, known={10})
    assert out.startswith(
        "Refused: new military unit(s) not given orders yet (full moves): "
        "14 UNIT_WARRIOR (5,6), 12 UNIT_SOWAR (7,8). "
    )


def test_a_new_ranged_only_unit_is_refused():
    conn = FakeConn([row(12, "UNIT_RANGED_ONLY", 7, 8, 2), "UNITEND|1"])
    assert _skip(conn, known={10}).startswith(
        "Refused: new military unit(s) not given orders yet (full moves): 12 UNIT_RANGED_ONLY (7,8)."
    )


def test_a_new_unit_already_moved_with_moves_left_does_not_block():
    # Moved partway: moves left, but not full, so it already has orders.
    conn = FakeConn(
        [row(10, "UNIT_WARRIOR", 5, 6, 2), row(12, "UNIT_SOWAR", 12, 19, 1, full=0), "UNITEND|2"]
    )
    assert not _skip(conn, known={10}).startswith("Refused")


def test_units_already_known_are_skipped_normally():
    conn = FakeConn()
    out = _skip(conn, known={10, 12, 13})
    assert not out.startswith("Refused")
    assert lq.build_skip_remaining_units() in conn.luas


def test_excluding_the_new_unit_lets_the_skip_run():
    conn = FakeConn()
    out = _skip(conn, known={10, 13}, exclude="12")
    assert not out.startswith("Refused")


def test_allow_new_skips_without_checking_units():
    conn = FakeConn()
    out = _skip(conn, known={10}, allow_new=True)
    assert not out.startswith("Refused")
    assert lq.build_our_units_list() not in conn.luas


def test_a_new_unit_with_an_order_does_not_block():
    # Fortified, sleeping or sentried units are awake == 0.
    conn = FakeConn(
        [row(10, "UNIT_WARRIOR", 5, 6, 2), row(12, "UNIT_SOWAR", 7, 8, 4, awake=0), "UNITEND|2"]
    )
    assert not _skip(conn, known={10}).startswith("Refused")


def test_new_civilians_and_spent_units_do_not_block():
    conn = FakeConn(
        [
            row(10, "UNIT_WARRIOR", 5, 6, 2),
            row(13, "UNIT_BUILDER", 5, 6, 2, military=0),  # civilian
            row(14, "UNIT_WARRIOR", 5, 6, 0),  # military but no moves left
            "UNITEND|3",
        ]
    )
    assert not _skip(conn, known={10}).startswith("Refused")


def test_units_off_the_map_are_ignored():
    conn = FakeConn([row(15, "UNIT_ARCHER", -9999, -9999, 2), "UNITEND|1"])
    assert not _skip(conn, known={10}).startswith("Refused")


def test_a_failed_unit_list_read_does_not_block():
    conn = FakeConn(units=None)
    out = _skip(conn, known={10})
    assert not out.startswith("Refused")


def test_truncated_unit_list_does_not_block():
    conn = FakeConn([row(12, "UNIT_SOWAR", 7, 8, 4), "UNITEND|2"])
    assert not _skip(conn, known={10}).startswith("Refused")


def test_read_unit_ids_returns_our_ids():
    gs = GameState(FakeConn())  # type: ignore[arg-type]
    assert asyncio.run(_read_unit_ids(gs)) == {10, 12, 13}


def test_read_unit_ids_is_empty_when_the_list_is_empty():
    gs = GameState(FakeConn(["UNITEND|0"]))  # type: ignore[arg-type]
    assert asyncio.run(_read_unit_ids(gs)) == set()


def test_read_unit_ids_is_empty_when_the_read_fails():
    gs = GameState(FakeConn(units=None))  # type: ignore[arg-type]
    assert asyncio.run(_read_unit_ids(gs)) == set()


def test_read_unit_ids_is_empty_for_a_truncated_list():
    gs = GameState(FakeConn([row(10, "UNIT_WARRIOR", 5, 6, 2), "UNITEND|2"]))  # type: ignore[arg-type]
    assert asyncio.run(_read_unit_ids(gs)) == set()


def test_parse_our_units_reads_every_field():
    units = lq.parse_our_units(UNITS)
    assert units[1] == lq.OwnedUnit(12, "UNIT_SOWAR", 7, 8, 4.0, True, True, True)
    assert units[2].military is False


def test_parse_reads_the_awake_flag():
    units = lq.parse_our_units([row(12, "UNIT_SOWAR", 7, 8, 4, awake=0), "UNITEND|1"])
    assert units[0].awake is False


@pytest.mark.parametrize(
    "lines",
    [
        [],
        ["UNIT|10|UNIT_WARRIOR|5|6|2|1|1"],
        ["UNITEND|1"],
        ["UNIT|10|UNIT_WARRIOR|5|6|2|1|1", "UNITEND|1"],  # no full_moves column
        ["UNIT|10|UNIT_WARRIOR|5|6|2|1", "UNITEND|1"],  # no awake column
    ],
)
def test_parse_our_units_requires_the_end_count(lines):
    with pytest.raises(ValueError):
        lq.parse_our_units(lines)


UNIT_LIST_FAKE = r"""
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Units = {
    [1] = {UnitType = "UNIT_WARRIOR", Combat = 20, RangedCombat = 0},
    [2] = {UnitType = "UNIT_BUILDER", Combat = 0, RangedCombat = 0},
    [3] = {UnitType = "UNIT_RANGED_ONLY", Combat = 0, RangedCombat = 25},
}}
ACTIVITY_TYPES
UnitManager = {GetActivityType = function(u)
    if u.bad then error("no activity") end
    return u.act
end}
local function unit(id, utype, x, y, moves, act, bad, maxm)
    local mm = maxm or moves
    return {GetID = function() return id end, GetType = function() return utype end,
        GetX = function() return x end, GetY = function() return y end,
        GetMovesRemaining = function() return moves end,
        GetMaxMoves = function() return mm end, act = act, bad = bad}
end
local units = UNITS_LUA
Players = {[0] = {GetUnits = function() return {Members = function()
    local i = 0
    return function() i = i + 1 if units[i] then return i, units[i] end end
end} end}}
"""

SLEEP_AND_AWAKE = "ActivityTypes = {ACTIVITY_AWAKE = 0, ACTIVITY_SLEEP = 1}"


def _run_unit_list(units_lua, activity_types=SLEEP_AND_AWAKE):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    fake = UNIT_LIST_FAKE.replace("ACTIVITY_TYPES", activity_types).replace("UNITS_LUA", units_lua)
    lua.execute(fake)
    lua.execute(lq.build_our_units_list())
    return lq.parse_our_units(lines)


def test_unit_list_lua_matches_the_parser():
    units = _run_unit_list("{unit(10, 1, 5, 6, 2, 0), unit(13, 2, 5, 6, 0, 1)}")
    assert units == [
        lq.OwnedUnit(10, "UNIT_WARRIOR", 5, 6, 2.0, True, True, True),
        lq.OwnedUnit(13, "UNIT_BUILDER", 5, 6, 0.0, False, False, True),
    ]


def test_lua_military_flag_counts_ranged_only_units_like_the_snapshot():
    units = _run_unit_list("{unit(10, 1, 5, 6, 2, 0), unit(11, 2, 5, 6, 2, 0), unit(12, 3, 5, 6, 2, 0)}")
    stats = {"UNIT_WARRIOR": (20, 0), "UNIT_BUILDER": (0, 0), "UNIT_RANGED_ONLY": (0, 25)}
    for u in units:
        combat, ranged = stats[u.unit_type]
        assert u.military == _is_mil({"combat_strength": combat, "ranged_strength": ranged})
    assert [u.military for u in units] == [True, False, True]


def test_lua_full_moves_flag_is_false_after_a_partial_move():
    units = _run_unit_list("{unit(10, 1, 5, 6, 1, 0, false, 2), unit(11, 1, 5, 6, 2, 0, false, 2)}")
    assert [u.full_moves for u in units] == [False, True]


def test_unreadable_activity_counts_as_awake():
    units = _run_unit_list("{unit(10, 1, 5, 6, 2, 1, true)}")
    assert units[0].awake is True


def test_missing_activity_types_counts_as_awake():
    units = _run_unit_list("{unit(10, 1, 5, 6, 2, 1)}", activity_types="ActivityTypes = nil")
    assert units[0].awake is True


# save loads and restarts drop the unit record


def test_save_load_record_clears_the_unit_record():
    gs = GameState(FakeConn())  # type: ignore[arg-type]
    gs._known_unit_ids = {10}
    gs._pending_unit_ids = {10, 12}
    gs._record_save_load("AutoSave_0001")
    assert gs._known_unit_ids is None
    assert gs._pending_unit_ids is None


def test_successful_load_game_save_clears_the_unit_record(monkeypatch):
    async def loaded(conn, name):
        return "Loaded AutoSave_0001"

    monkeypatch.setattr(game_lifecycle, "load_game_save", loaded)
    gs = GameState(FakeConn())  # type: ignore[arg-type]
    gs._known_unit_ids = {10}
    asyncio.run(gs.load_game_save("AutoSave_0001"))
    assert gs._known_unit_ids is None


def test_failed_load_keeps_the_unit_record(monkeypatch):
    async def failed(conn, name):
        return "Error: save not found"

    monkeypatch.setattr(game_lifecycle, "load_game_save", failed)
    gs = GameState(FakeConn())  # type: ignore[arg-type]
    gs._known_unit_ids = {10}
    asyncio.run(gs.load_game_save("AutoSave_0001"))
    assert gs._known_unit_ids == {10}


def test_restart_and_load_tool_clears_the_unit_record(harness):  # noqa: F811
    asyncio.run(server.restart_and_load(harness.ctx, "AutoSave_0001"))
    assert harness.game.forget_turn_state.called


def test_load_save_from_menu_tool_clears_the_unit_record(harness):  # noqa: F811
    asyncio.run(server.load_save_from_menu(harness.ctx, "AutoSave_0001"))
    assert harness.game.forget_turn_state.called


def test_connection_auto_recover_clears_the_unit_record(harness):  # noqa: F811
    harness.enable()
    failing_read(harness, 5)
    assert harness.calls == [("restart_and_load", "0_MCP_0042")]
    assert harness.game.forget_turn_state.called


def _skip_pending(conn, pending, known=None):
    gs = GameState(conn)  # type: ignore[arg-type]
    gs._known_unit_ids = known
    gs._pending_unit_ids = pending
    return asyncio.run(gs.skip_remaining_units())


def test_staged_ids_guard_a_turn_that_advanced_outside_end_turn():
    # A special session resumed the game into the next turn before end_turn committed.
    out = _skip_pending(FakeConn(), pending={10, 13}, known=None)
    assert out.startswith("Refused") and "12 UNIT_SOWAR" in out


def test_empty_staged_ids_fall_back_to_the_known_record():
    out = _skip_pending(FakeConn(), pending=set(), known={10, 12, 13})
    assert not out.startswith("Refused")
