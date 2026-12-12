"""set_city_focus lists, lock_tile and get_citizen_audit (Lua under lupa + parsers)."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState
from civ_mcp.narrate import narrate_citizen_audit

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
CityCommandTypes = {SET_FOCUS = 1, MANAGE = 2, PARAM_YIELD_TYPE = "ytype", PARAM_FLAGS = "flags",
    PARAM_DATA0 = "data0", PARAM_MANAGE_CITIZEN = "manage", PARAM_X = "x", PARAM_Y = "y"}
CityCommandResults = {PLOTS = "plots", CITIZENS = "citizens", LOCKED_CITIZENS = "locked", MAX_CITIZENS = "max"}
GameInfo = {Yields = {}}
YROWS = {}
for i, n in ipairs({"FOOD", "PRODUCTION", "GOLD", "SCIENCE", "CULTURE", "FAITH", "TOURISM"}) do
    local row = {YieldType = "YIELD_" .. n, Index = i - 1}
    GameInfo.Yields["YIELD_" .. n] = row
    YROWS[#YROWS + 1] = row
end
setmetatable(GameInfo.Yields, {__call = function()
    local i = 0
    return function() i = i + 1; return YROWS[i] end
end})
CITYNAME = "Rome"
REQ = {}
FAV, DIS = {}, {}
local plots = {}
function AddPlot(id, x, y, yl, dist)
    local p = {id = id, x = x, y = y, yl = yl, dist = dist or -1}
    function p:GetX() return self.x end
    function p:GetY() return self.y end
    function p:GetIndex() return self.id end
    function p:GetDistrictType() return self.dist end
    function p:GetYield(i) return self.yl[i + 1] end
    plots[id] = p
    plots[x .. "," .. y] = p
end
Map = {GetPlotByIndex = function(i) return plots[i] end, GetPlot = function(x, y) return plots[x .. "," .. y] end}
local city = {}
function city:GetID() return 3 end
function city:GetName() return CITYNAME end
function city:GetPopulation() return 6 end
function city:GetGrowth() return {GetFoodSurplus = function() return 2.5 end} end
function city:GetCitizens()
    return {IsFavoredYield = function(_, y) return FAV[y] == true end,
            IsDisfavoredYield = function(_, y) return DIS[y] == true end}
end
CityManager = {
    GetCity = function(me, idx) if idx == 3 then return city end end,
    GetCommandTargets = function(c, cmd, t) return TARGETS end,
    RequestCommand = function(c, cmd, t)
        local r = {cmd = cmd}
        for k, v in pairs(t) do r[k] = v end
        REQ[#REQ + 1] = r
    end,
}
Players = {[0] = {GetCities = function() return {Members = function() return ipairs({city}) end} end}}
-- plot ids 1..5: two worked (one locked), two free, one district
AddPlot(1, 1, 0, {2, 0, 0, 0, 0, 0})     -- worked, v 0
AddPlot(2, 2, 0, {3, 2, 0, 0, 0, 0})     -- worked, locked, v 3
AddPlot(3, 3, 0, {4, 1, 2, 0, 0, 0})     -- free, v 4
AddPlot(4, 4, 0, {1, 0, 0, 0, 0, 0})     -- free, v -1
AddPlot(5, 5, 0, {0, 0, 0, 0, 0, 0}, 4)  -- district: ignored
TARGETS = {plots = {1, 2, 3, 4, 5}, citizens = {1, 1, 0, 0, 1}, locked = {0, 1, 0, 0, 0}, max = {1, 1, 1, 1, 1}}
"""


def _rt():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    return lua, lines


def _reqs(lua):
    return [
        (int(r["ytype"]), int(r["flags"]), int(r["data0"]))
        for r in (lua.eval(f"REQ[{i}]") for i in range(1, int(lua.eval("#REQ")) + 1))
    ]


# focus -------------------------------------------------------------------


def test_parse_focus_list():
    assert lq.parse_focus_list("food, YIELD_PRODUCTION,food") == ["FOOD", "PRODUCTION"]
    assert lq.parse_focus_list("default") == []
    assert lq.parse_focus_list("tourism") == ["TOURISM"]  # not limited to six yields
    for bad in ("", "gold,default", 'x"; os.exit() --'):
        with pytest.raises(ValueError):
            lq.parse_focus_list(bad)


def test_focus_list_favors_listed_and_clears_other_favored():
    lua, lines = _rt()
    lua.execute("FAV[2] = true; DIS[1] = true; DIS[5] = true")  # gold favored, prod+faith ignored
    lua.execute(lq.build_set_yield_focus(3, "food,production"))
    assert lines[0] == "OK:FOCUS_SET|YIELD_FOOD,YIELD_PRODUCTION|favored"
    reqs = _reqs(lua)
    assert (0, 0, 1) in reqs  # food favored
    assert (1, 1, 0) in reqs and (1, 0, 1) in reqs  # prod: ignore cleared, then favored
    assert (2, 0, 0) in reqs  # gold favor cleared
    assert not any(r[0] == 5 for r in reqs)  # faith ignore untouched
    assert reqs.index((1, 1, 0)) < reqs.index((1, 0, 1))


def test_focus_resolves_yields_from_the_ruleset():
    lua, lines = _rt()
    lua.execute("FAV[6] = true")  # a yield outside the base six is favored
    lua.execute(lq.build_set_yield_focus(3, "food"))
    assert (6, 0, 0) in _reqs(lua)  # cleared through GameInfo.Yields iteration
    lua, lines = _rt()
    lua.execute(lq.build_set_yield_focus(3, "tourism"))
    assert lines[0] == "OK:FOCUS_SET|YIELD_TOURISM|favored" and (6, 0, 1) in _reqs(lua)


def test_focus_noop_when_already_set():
    lua, lines = _rt()
    lua.execute("FAV[0] = true")
    lua.execute(lq.build_set_yield_focus(3, "food"))
    assert _reqs(lua) == []


def test_focus_default_clears_everything():
    lua, lines = _rt()
    lua.execute("FAV[0] = true; DIS[3] = true")
    lua.execute(lq.build_set_yield_focus(3, "default"))
    assert lines[0].startswith("OK:FOCUS_CLEARED")
    assert sorted(_reqs(lua)) == [(0, 0, 0), (3, 1, 0)]


def test_focus_unknown_yield_bails_before_any_request():
    lua, lines = _rt()
    lua.execute("FAV[2] = true")
    lua.execute(lq.build_set_yield_focus(3, "food,wealth"))
    assert lines[0] == "ERR:YIELD_NOT_FOUND|YIELD_WEALTH"
    assert _reqs(lua) == []


def test_set_focus_malformed_is_an_error_without_lua():
    conn = Conn([], [[]])
    with pytest.raises(ValueError):
        asyncio.run(GameState(conn).set_city_focus(1, "a b"))  # type: ignore[arg-type]
    assert conn.writes == []


class Conn:
    def __init__(self, write_reply, reads):
        self.write_reply = write_reply
        self.reads = reads
        self.writes: list[str] = []

    async def execute_write(self, lua, timeout=5.0):
        self.writes.append(lua)
        if "FOCUSEND|" in lua or "TSTATE|" in lua or "OWNER|" in lua:
            return self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        return self.write_reply


@pytest.fixture
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def _focus(*rows, end=None):
    n = len(rows) if end is None else end
    return [*(f"FOCUS|YIELD_{r}" for r in rows), f"FOCUSEND|{n}"]


def test_parse_yield_focus_needs_a_complete_reply():
    full = ["FOCUS|YIELD_FOOD|favored", "FOCUS|YIELD_GOLD|disfavored",
            "FOCUS|YIELD_FAITH|neutral", "FOCUSEND|3"]
    assert lq.parse_yield_focus(full) == ({"FOOD"}, {"GOLD"})
    assert lq.parse_yield_focus([]) is None
    assert lq.parse_yield_focus(["ERR:CITY_NOT_FOUND"]) is None
    assert lq.parse_yield_focus(full[:-1]) is None  # no end marker
    assert lq.parse_yield_focus(["FOCUS|YIELD_FAITH|neutral", "FOCUSEND|2"]) is None  # partial
    assert lq.parse_yield_focus(["FOCUSEND|0"]) is None


def test_focus_query_lua_prints_count_marker():
    lua, lines = _rt()
    lua.execute("FAV[0] = true")
    lua.execute(lq.build_city_yield_focus_query(3))
    assert lines[0] == "FOCUS|YIELD_FOOD|favored" and "FOCUSEND|7" in lines
    assert lq.parse_yield_focus(lines) == ({"FOOD"}, set())


def test_set_focus_verified(no_sleep):
    ok = ["FOCUS|YIELD_FOOD|favored", "FOCUS|YIELD_PRODUCTION|favored", "FOCUS|YIELD_GOLD|neutral", "FOCUSEND|3"]
    conn = Conn(
        ["OK:FOCUS_SET|YIELD_FOOD,YIELD_PRODUCTION|favored"],
        [["FOCUS|YIELD_FOOD|favored", "FOCUS|YIELD_PRODUCTION|neutral", "FOCUSEND|2"], ok],
    )
    res = asyncio.run(GameState(conn).set_city_focus(1, "food,production"))  # type: ignore[arg-type]
    assert res == "FOCUS_SET|YIELD_FOOD,YIELD_PRODUCTION|favored"


def test_set_focus_not_applied(no_sleep):
    conn = Conn(["OK:FOCUS_SET|YIELD_FOOD|favored"],
                [["FOCUS|YIELD_GOLD|favored", "FOCUS|YIELD_FOOD|neutral", "FOCUSEND|2"]])
    res = asyncio.run(GameState(conn).set_city_focus(1, "food"))  # type: ignore[arg-type]
    assert res.startswith("Error: FOCUS_NOT_APPLIED|favored is now GOLD (wanted FOOD)")


@pytest.mark.parametrize(
    "reads",
    [[[]], [["ERR:CITY_NOT_FOUND"]], [["FOCUS|YIELD_FOOD|neutral", "FOCUSEND|5"]], [["FOCUS|YIELD_FOOD|neutral"]]],
)
def test_default_never_succeeds_on_bad_readback(no_sleep, reads):
    conn = Conn(["OK:FOCUS_CLEARED|1 changes"], reads)
    res = asyncio.run(GameState(conn).set_city_focus(1, "default"))  # type: ignore[arg-type]
    assert res.startswith("Error: FOCUS_NOT_VERIFIED")


def test_set_focus_empty_write_reply_is_an_error(no_sleep):
    conn = Conn([], [["FOCUS|YIELD_FOOD|favored", "FOCUSEND|1"]])
    res = asyncio.run(GameState(conn).set_city_focus(1, "food"))  # type: ignore[arg-type]
    assert res.startswith("Error: FOCUS_UNKNOWN")


def test_set_focus_default_verified_only_when_clear(no_sleep):
    conn = Conn(
        ["OK:FOCUS_CLEARED|1 changes"],
        [["FOCUS|YIELD_GOLD|disfavored", "FOCUSEND|1"], ["FOCUS|YIELD_GOLD|neutral", "FOCUSEND|1"]],
    )
    res = asyncio.run(GameState(conn).set_city_focus(1, "default"))  # type: ignore[arg-type]
    assert res == "FOCUS_CLEARED|1 changes"


# lock_tile -----------------------------------------------------------------


def test_lock_tile_requests_manage_command():
    lua, lines = _rt()
    lua.execute(lq.build_lock_tile(3, 3, 0))
    assert lines[0] == "OK:LOCK_REQUESTED|0|0|2.5"
    assert lua.eval("#REQ") == 1
    assert lua.eval("REQ[1].cmd") == 2 and lua.eval("REQ[1].manage") is True
    assert lua.eval("REQ[1].x") == 3 and lua.eval("REQ[1].y") == 0


def test_lock_tile_is_a_noop_when_already_locked():
    lua, lines = _rt()
    lua.execute(lq.build_lock_tile(3, 2, 0, True))  # worked and locked already
    assert lines[0] == "OK:LOCK_NOOP|1|1|2.5" and lua.eval("#REQ") == 0


def test_lock_tile_unlock_sends_toggle_only_when_locked():
    lua, lines = _rt()
    lua.execute(lq.build_lock_tile(3, 2, 0, False))
    assert lines[0] == "OK:LOCK_REQUESTED|1|1|2.5" and lua.eval("#REQ") == 1
    lua, lines = _rt()
    lua.execute(lq.build_lock_tile(3, 1, 0, False))  # worked, not locked
    assert lines[0] == "OK:LOCK_NOOP|1|0|2.5" and lua.eval("#REQ") == 0
    lua, lines = _rt()
    lua.execute(lq.build_lock_tile(3, 4, 0, False))  # free tile
    assert lines[0].startswith("OK:LOCK_NOOP") and lua.eval("#REQ") == 0


def test_lock_tile_locks_a_worked_unlocked_tile():
    lua, lines = _rt()
    lua.execute(lq.build_lock_tile(3, 1, 0, True))
    assert lines[0] == "OK:LOCK_REQUESTED|1|0|2.5" and lua.eval("#REQ") == 1


def test_replayed_lock_chunk_is_harmless_once_state_applied():
    # A reconnect replays the same chunk; once the first request has been
    # applied the replay sees the wanted state and sends nothing.
    lua, lines = _rt()
    code = lq.build_lock_tile(3, 3, 0, True)
    lua.execute(code)
    assert lua.eval("#REQ") == 1
    lua.execute("TARGETS.citizens[3] = 1; TARGETS.locked[3] = 1")  # the game applied it
    lua.execute(code)
    assert lua.eval("#REQ") == 1 and lines[-2].startswith("OK:LOCK_NOOP")


def test_lock_tile_refuses_unmanageable_tile():
    lua, lines = _rt()
    lua.execute(lq.build_lock_tile(3, 9, 9))
    assert lines[0].startswith("ERR:NO_TILE")
    lua, lines = _rt()
    lua.execute("AddPlot(9, 9, 9, {1,1,1,1,1,1})")
    lua.execute(lq.build_lock_tile(3, 9, 9))
    assert lines[0].startswith("ERR:NOT_MANAGEABLE")
    assert lua.eval("#REQ") == 0


def test_lock_tile_state_query_and_missing_tile():
    lua, lines = _rt()
    lua.execute(lq.build_tile_citizen_state(3, 2, 0))
    assert lq.parse_tile_citizen_state(lines) == (1, 1, 2.5)
    lua, lines = _rt()
    lua.execute("AddPlot(9, 9, 9, {1,1,1,1,1,1})")
    lua.execute(lq.build_tile_citizen_state(3, 9, 9))
    assert "TSTATE|MISSING" in lines and lq.parse_tile_citizen_state(lines) is None
    assert lq.parse_tile_citizen_state(["x"]) is None


def test_parse_lock_requested():
    assert lq.parse_lock_requested("LOCK_REQUESTED|0|0|2.5") == (True, 0, 0, 2.5)
    assert lq.parse_lock_requested("LOCK_NOOP|1|1|2.5") == (False, 1, 1, 2.5)
    assert lq.parse_lock_requested("Action completed (no response).") is None


def test_lock_tile_verified_with_food_change(no_sleep):
    conn = Conn(["OK:LOCK_REQUESTED|0|0|3.0"], [["TSTATE|0|0|3.0"], ["TSTATE|1|1|1.0"]])
    res = asyncio.run(GameState(conn).lock_tile(3, 4, 0))  # type: ignore[arg-type]
    assert res == "LOCKED|(4,0)|worked:true locked:true|food:+3.0->+1.0"


def test_lock_request_not_confirmed_by_a_half_applied_state(no_sleep):
    # worked but not locked is not "locked"
    conn = Conn(["OK:LOCK_REQUESTED|0|0|3.0"], [["TSTATE|1|0|3.0"]])
    res = asyncio.run(GameState(conn).lock_tile(3, 4, 0))  # type: ignore[arg-type]
    assert res.startswith("Error: LOCK_NOT_APPLIED")


def test_unlock_confirmed_and_not_applied(no_sleep):
    conn = Conn(["OK:LOCK_REQUESTED|1|1|2.0"], [["TSTATE|1|0|2.0"]])
    res = asyncio.run(GameState(conn).lock_tile(3, 2, 0, False))  # type: ignore[arg-type]
    assert res == "UNLOCKED|(2,0)|worked:true locked:false|food:+2.0->+2.0"
    conn = Conn(["OK:LOCK_REQUESTED|1|1|2.0"], [["TSTATE|1|1|2.0"]])
    res = asyncio.run(GameState(conn).lock_tile(3, 2, 0, False))  # type: ignore[arg-type]
    assert res.startswith("Error: LOCK_NOT_APPLIED")


def test_missing_tile_after_request_is_an_error_not_unlocked(no_sleep):
    conn = Conn(["OK:LOCK_REQUESTED|1|1|2.0"], [["TSTATE|MISSING"]])
    res = asyncio.run(GameState(conn).lock_tile(3, 2, 0, False))  # type: ignore[arg-type]
    assert res.startswith("Error: LOCK_NOT_VERIFIED")


def test_lock_noop_does_not_poll(no_sleep):
    conn = Conn(["OK:LOCK_NOOP|1|1|2.0"], [["TSTATE|0|0|0.0"]])
    res = asyncio.run(GameState(conn).lock_tile(3, 2, 0, True))  # type: ignore[arg-type]
    assert res == "NOOP|(2,0)|already locked|food:+2.0"
    assert len(conn.writes) == 1


def test_lock_empty_reply_is_an_error(no_sleep):
    conn = Conn([], [["TSTATE|1|1|1.0"]])
    res = asyncio.run(GameState(conn).lock_tile(3, 2, 0))  # type: ignore[arg-type]
    assert res.startswith("Error: LOCK_UNKNOWN")


# audit ----------------------------------------------------------------------


def test_audit_lua_picks_worst_unlocked_worked_best_free_and_locked():
    lua, lines = _rt()
    lua.execute("FAV[0] = true")
    lua.execute(lq.build_citizen_audit_query(3))
    audits = lq.parse_citizen_audit(lines)
    assert len(audits) == 1
    a = audits[0]
    assert (a.city_id, a.name, a.population, a.food_surplus) == (3, "Rome", 6, 2.5)
    assert a.favored == ["FOOD"] and a.disfavored == []
    assert (a.worked_count, a.free_count) == (2, 2)  # district tile ignored
    # the locked worked tile (2,0) is not a replacement candidate
    assert [(t.x, t.value) for t in a.worst_worked] == [(1, 0.0)]
    assert [(t.x, t.value) for t in a.best_free] == [(3, 4.0), (4, -1.0)]
    assert [(t.x, t.locked) for t in a.locked_tiles] == [(2, True)]
    assert (a.best_free[0].food, a.best_free[0].gold) == (4, 2)


def test_audit_never_suggests_replacing_a_locked_tile():
    lua, lines = _rt()
    lua.execute("TARGETS.locked[1] = 1")  # now both worked tiles are locked
    lua.execute(lq.build_citizen_audit_query(3))
    a = lq.parse_citizen_audit(lines)[0]
    assert a.worst_worked == [] and len(a.locked_tiles) == 2 and a.worked_count == 2
    assert "SWAP" not in narrate_citizen_audit([a])


def test_city_name_with_pipe_does_not_break_audit_parsing():
    lua, lines = _rt()
    lua.execute('CITYNAME = "Rome|North"')
    lua.execute(lq.build_citizen_audit_query(None))
    a = lq.parse_citizen_audit(lines)
    assert [x.name for x in a] == ["Rome/North"] and len(a[0].best_free) == 2
    # a raw "|" in the name (older Lua) still parses, since the name comes last
    raw = lq.parse_citizen_audit(["CITY|3|6|2.5|FOOD||2|2|Ro|me", "CTILE|F|3,0|4,1,2,0,0,0|4.00|0"])
    assert raw[0].name == "Ro|me" and len(raw[0].best_free) == 1


def test_audit_lua_filters_by_city_id():
    lua, lines = _rt()
    lua.execute(lq.build_citizen_audit_query(4))
    assert lq.parse_citizen_audit(lines) == []
    lua, lines = _rt()
    lua.execute(lq.build_citizen_audit_query(None))
    assert len(lq.parse_citizen_audit(lines)) == 1


def test_narrate_audit_flags():
    lines = [
        "CITY|3|6|2.5|FOOD||2|2|Rome",
        "CTILE|W|1,0|2,0,0,0,0,0|0.00|0",
        "CTILE|F|3,0|4,1,2,0,0,0|4.00|0",
        "CTILE|L|2,0|3,2,0,0,0,0|3.00|1",
        "CITY|4|3|1.0|FOOD,PRODUCTION|GOLD|1|1|Ostia",
        "CTILE|W|1,1|3,2,0,0,0,0|3.00|0",
        "CTILE|F|2,2|2,0,0,0,0,0|0.00|0",
    ]
    out = narrate_citizen_audit(lq.parse_citizen_audit(lines))
    rome, ostia = out.split("Ostia")
    assert "focus: food," in rome and "!! focus is not food+production" in rome
    assert "worst unlocked worked: (1,0)" in rome
    assert "!! SWAP: free (3,0) v=4.0 beats worked (1,0) v=0.0 -> lock_tile(3, 3, 0)" in rome
    assert "locked: (2,0) 3F 2P 0G 0S 0C 0Fa v=3.0 LOCKED" in rome
    assert "ignoring gold" in ostia
    assert "SWAP" not in ostia and "focus is not" not in ostia
    assert narrate_citizen_audit([]) == "No cities found."


def test_tools_registered():
    from civ_mcp.scripting.daemon import is_read_only
    from civ_mcp.server import mcp

    tools = {t.name: t for t in mcp._tool_manager.list_tools()}
    assert is_read_only(tools["get_citizen_audit"])
    assert not is_read_only(tools["lock_tile"])
    import inspect

    assert inspect.signature(tools["lock_tile"].fn).parameters["lock"].default is True
    assert "weakest" not in tools["lock_tile"].description
