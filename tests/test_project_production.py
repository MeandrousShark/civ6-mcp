"""Royal Society builder dump (unit_action project_production)."""

from __future__ import annotations

import asyncio

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
from civ_mcp.game_state import GameState  # noqa: E402

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
UnitCommandTypes = {PROJECT_PRODUCTION = 9001}
GameInfo = {
    Projects = {[777] = {ProjectType = "PROJECT_LAUNCH_MARS_BASE", Index = 2}},
    UnitCommands = {},
    Buildings = {BUILDING_GOV_SCIENCE = {Index = 42}},  -- the Royal Society
}
STATE = {charges = 3, moves = 2, district = 5, hash = 777, can = true, prog = 500, cost = 1500}
QUEUE_HASH = nil  -- set to change what the city builds after the request
REQ = {}
local district = {GetX = function() return 10 end, GetY = function() return 4 end}
local city = {
    GetID = function() return 65540 end,
    GetName = function() return "Arretium" end,
    GetBuildings = function() return {HasBuilding = function(_, i) return i == 42 end} end,
    GetDistricts = function() return {Members = function() return ipairs({district}) end} end,
    GetBuildQueue = function()
        return {
            GetCurrentProductionTypeHash = function() return QUEUE_HASH or STATE.hash end,
            GetProjectProgress = function(_, i)
                if STATE.broken_queue and #REQ > 0 then error("queue gone") end
                return STATE.prog
            end,
            GetProjectCost = function(_, i) return STATE.cost end,
        }
    end,
}
local unit = {
    GetX = function() return 10 end, GetY = function() return 4 end,
    GetBuildCharges = function() return STATE.charges end,
    GetMovesRemaining = function() return STATE.moves end,
}
Map = {GetPlot = function(x, y) return {GetDistrictType = function() return STATE.district end} end}
UnitManager = {
    GetUnit = function(_, idx) if STATE.gone then return nil end return unit end,
    CanStartCommand = function(u, h, p, results)
        if STATE.can then return true end
        return false, {FailureReasons = {"LOC_ALREADY_USED"}}
    end,
    RequestCommand = function(u, h, p)
        REQ[#REQ + 1] = h
        -- Royal Society: every charge goes in at once, the unit is used up
        if STATE.apply then
            STATE.prog = STATE.prog + 150 * STATE.charges
            STATE.charges = 0
            STATE.gone = true
        end
        if STATE.free_progress then
            STATE.prog = STATE.prog + 150  -- progress without spending charges
        end
        if STATE.finish then
            STATE.prog = 0
            STATE.charges = 0
            STATE.gone = true
            QUEUE_HASH = 555
        end
    end,
}
CityManager = {GetCity = function() return city end}
Players = {[0] = {GetCities = function() return {Members = function() return ipairs({city}) end} end}}
"""


def _rt(**state):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    for k, v in state.items():
        lua.execute(f"STATE.{k} = {str(v).lower() if isinstance(v, bool) else v}")
    return lua, lines


def test_dump_sends_one_command_and_reports_state():
    lua, lines = _rt()
    lua.execute(lq.build_project_production(7))
    assert lines[0] == "OK:SENT|65540|Arretium|PROJECT_LAUNCH_MARS_BASE|500|1500|3|2|777"
    assert list(lua.eval("REQ").values()) == [9001]
    sent = lq.parse_project_production_sent(lines[0][3:])
    assert sent == {
        "city_id": 65540, "city": "Arretium", "project": "PROJECT_LAUNCH_MARS_BASE",
        "progress": 500, "cost": 1500, "charges": 3, "index": 2, "hash": 777,
    }


@pytest.mark.parametrize(
    "state, err",
    [
        ({"district": -1}, "ERR:NOT_ON_DISTRICT"),
        ({"hash": 0}, "ERR:NO_PROJECT|Arretium is not building a project"),
        ({"charges": 0}, "ERR:NO_CHARGES"),
        ({"moves": 0}, "ERR:NO_MOVES"),
        ({"can": False}, "ERR:CANNOT_DUMP|LOC_ALREADY_USED. Arretium is building PROJECT_LAUNCH_MARS_BASE (500/1500)"),
    ],
)
def test_dump_refusals(state, err):
    lua, lines = _rt(**state)
    lua.execute(lq.build_project_production(7))
    assert lines[0].startswith(err)
    assert list(lua.eval("REQ").values()) == []
    if "can" in state:
        assert "already dumped" in lines[0] and "once per city per turn" in lines[0]
        assert "no Royal Society" not in lines[0]


def test_dump_unsupported_ruleset():
    lua, lines = _rt()
    lua.execute("UnitCommandTypes = {}")
    lua.execute(lq.build_project_production(7))
    assert lines[0].startswith(lq.UNSUPPORTED_PREFIX)


def test_readback_is_pinned_to_the_project():
    lua, lines = _rt(gone=True)
    lua.execute("QUEUE_HASH = 555")  # the city moved on to something else
    lua.execute(lq.build_project_production_readback(7, 65540, 2, 777))
    assert lq.parse_project_production_now(lines) == {
        "progress": 500, "cost": 1500, "current": False, "charges": -1,
    }


class _LuaConn:
    """Runs builders in the fake; the request applies on the first readback."""

    def __init__(self, lua, lines):
        self.lua, self.lines = lua, lines

    async def execute_write(self, code, timeout=5.0):
        self.lines.clear()
        self.lua.execute(code)
        return list(self.lines)


def _gs(**state):
    lua, lines = _rt(**state)
    gs = GameState.__new__(GameState)
    gs.conn = _LuaConn(lua, lines)
    return gs


def test_game_state_reports_before_after(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    out = asyncio.run(_gs(apply=True).project_production(7))
    assert out == (
        "PROJECT_PRODUCTION|Arretium PROJECT_LAUNCH_MARS_BASE: 500/1500 -> 950/1500 "
        "(+450), all charges spent (unit used up)"
    )


def test_game_state_reports_finished_project(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    out = asyncio.run(_gs(finish=True).project_production(7))
    assert "PROJECT_LAUNCH_MARS_BASE finished (left the queue)" in out
    assert out.startswith("PROJECT_PRODUCTION|")


def test_readback_failure_after_send_does_not_raise(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    gs = _gs()
    real = gs.conn.execute_write

    async def flaky(code, timeout=5.0):
        if code.lstrip().startswith("local me = Game.GetLocalPlayer()\nlocal city"):
            raise TimeoutError("tuner timed out")
        return await real(code, timeout)

    gs.conn.execute_write = flaky
    out = asyncio.run(gs.project_production(7))
    assert out.startswith("PROJECT_PRODUCTION_SENT|Arretium PROJECT_LAUNCH_MARS_BASE: 500/1500")
    assert "readback failed (TimeoutError: tuner timed out)" in out


def test_game_state_unconfirmed_and_errors(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    out = asyncio.run(_gs().project_production(7))
    assert out.startswith("PROJECT_PRODUCTION_UNCONFIRMED|Arretium")
    assert "no progress on that project" in out
    assert "3 charges left" in out
    out = asyncio.run(_gs(district=-1).project_production(7))
    assert out.startswith("Error: NOT_ON_DISTRICT")


def _no_sleep(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)


def test_progress_without_spent_charges_is_unconfirmed(monkeypatch):
    _no_sleep(monkeypatch)
    out = asyncio.run(_gs(free_progress=True).project_production(7))
    assert out.startswith("PROJECT_PRODUCTION_UNCONFIRMED|")
    assert "progress rose but no charges were spent" in out


def test_unreadable_queue_is_readback_failed_not_finished(monkeypatch):
    _no_sleep(monkeypatch)
    out = asyncio.run(_gs(broken_queue=True, apply=True).project_production(7))
    assert out.startswith("PROJECT_PRODUCTION_SENT|")
    assert "build queue unreadable" in out and "finished" not in out
