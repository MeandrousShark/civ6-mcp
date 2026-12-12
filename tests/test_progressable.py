"""Future-era civics the UI refuses (CanProgress false) must not be offered or set."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState
from civ_mcp.scripting import orders
import test_scripting_orders as to

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {}
local civs = {"CIVIC_RAPID_DEPLOYMENT", "CIVIC_SMART_POWER_DOCTRINE", "CIVIC_DIGITAL_DEMOCRACY"}
local techs = {"TECH_POTTERY", "TECH_FUTURE"}
local function tbl(list, field)
    local t = {}
    for i, n in ipairs(list) do
        local row = {Index = i - 1, [field] = n}
        t[i] = row t[n] = row
    end
    return setmetatable(t, {__call = function() local i = 0 return function() i = i + 1 return t[i] end end})
end
GameInfo.Civics = tbl(civs, "CivicType")
GameInfo.Technologies = tbl(techs, "TechnologyType")
REQ = 0
PlayerOperations = {PARAM_CIVIC_TYPE = "c", PARAM_TECH_TYPE = "t", PROGRESS_CIVIC = 1, RESEARCH = 2}
UI = {RequestPlayerOperation = function() REQ = REQ + 1 end}
NotificationManager = {GetList = function() return nil end}
EndTurnBlockingTypes = {}
CAN_C = {[0] = true, [2] = true}
CAN_T = {[0] = true}
Players = {[0] = {
    GetCulture = function() return {
        CanProgress = function(_, i) return CAN_C[i] == true end,
        HasCivic = function() return false end,
    } end,
    GetTechs = function() return {
        CanResearch = function(_, i) return CAN_T[i] == true end,
        HasTech = function() return false end,
    } end,
}}
"""


def _rt():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    return lua, lines


def test_progressable_query_lists_only_what_the_game_accepts():
    lua, lines = _rt()
    lua.execute(lq.build_progressable_query())
    civics, techs = lq.parse_progressable(lines)
    assert civics == {"CIVIC_RAPID_DEPLOYMENT", "CIVIC_DIGITAL_DEMOCRACY"}
    assert techs == {"TECH_POTTERY"}


def test_progressable_unknown_when_api_missing():
    lua, lines = _rt()
    lua.execute("Players[0].GetCulture = function() return {} end")
    lua.execute(lq.build_progressable_query())
    civics, techs = lq.parse_progressable(lines)
    assert civics is None and techs == {"TECH_POTTERY"}
    assert lq.parse_progressable([]) == (None, None)


def test_set_civic_refused_when_cannot_progress():
    lua, lines = _rt()
    lua.execute(lq.build_set_civic("CIVIC_SMART_POWER_DOCTRINE"))
    assert lines[0].startswith("ERR:NOT_AVAILABLE|CIVIC_SMART_POWER_DOCTRINE cannot be progressed")
    assert lua.eval("REQ") == 0


def test_set_civic_goes_through_when_allowed():
    lua, lines = _rt()
    lua.execute(lq.build_set_civic("CIVIC_RAPID_DEPLOYMENT"))
    assert lines[0].startswith("OK:PROGRESSING") and lua.eval("REQ") == 1


def test_set_research_refused_when_cannot_research():
    lua, lines = _rt()
    lua.execute(lq.build_set_research("TECH_FUTURE"))
    assert lines[0].startswith("ERR:NOT_AVAILABLE|TECH_FUTURE cannot be researched")
    assert lua.eval("REQ") == 0


def test_set_proceeds_when_can_api_is_missing():
    lua, lines = _rt()
    lua.execute("Players[0].GetCulture = function() return {HasCivic = function() return false end} end")
    lua.execute(lq.build_set_civic("CIVIC_SMART_POWER_DOCTRINE"))
    assert lines[0].startswith("OK:PROGRESSING")


def test_gamecore_fallback_is_guarded_too():
    lua, lines = _rt()
    lua.execute(
        "Players[0].GetCulture = function() return {CanProgress = function() return false end,"
        " HasCivic = function() return false end, SetProgressingCivic = function() SET = true end} end"
    )
    lua.execute(lq.build_set_civic_gamecore("CIVIC_SMART_POWER_DOCTRINE"))
    assert lines[0].startswith("ERR:NOT_AVAILABLE") and lua.eval("SET") is None


TECHS = [
    "CURRENT|None|-1|None|-1",
    "TECH|Pottery|TECH_POTTERY|100|0|5|UNBOOSTED||x||ERA_ANCIENT",
    "TECH|Future|TECH_FUTURE|100|0|5|UNBOOSTED||x||ERA_FUTURE",
    "CIVIC|Rapid|CIVIC_RAPID_DEPLOYMENT|100|0|5|UNBOOSTED||",
    "CIVIC|Smart|CIVIC_SMART_POWER_DOCTRINE|100|0|5|UNBOOSTED||",
    "COMPLETED|10|10",
]


class Conn:
    def __init__(self, write):
        self.write = write

    async def execute_read(self, code, timeout=5.0):
        return TECHS

    async def execute_write(self, code, timeout=5.0):
        if isinstance(self.write, Exception):
            raise self.write
        return self.write


def test_get_tech_civics_filters_by_the_ingame_gate():
    gs = GameState(Conn(["CANDO|1|1", "CANCIVIC|CIVIC_RAPID_DEPLOYMENT", "CANTECH|TECH_POTTERY"]))
    st = asyncio.run(gs.get_tech_civics())
    assert [c.civic_type for c in st.available_civics] == ["CIVIC_RAPID_DEPLOYMENT"]
    assert [t.tech_type for t in st.available_techs] == ["TECH_POTTERY"]


def test_get_tech_civics_unfiltered_when_gate_unknown():
    for w in (["CANDO|0|0"], [], RuntimeError("boom")):
        st = asyncio.run(GameState(Conn(w)).get_tech_civics())
        assert len(st.available_civics) == 2 and len(st.available_techs) == 2


class SetConn:
    def __init__(self, lines):
        self.lines = lines
        self.reads = 0

    async def execute_write(self, code, timeout=5.0):
        return self.lines

    async def execute_read(self, code, timeout=5.0):
        self.reads += 1
        return ["MATCH"]


def test_game_state_set_civic_returns_the_refusal_without_fallback():
    conn = SetConn(["ERR:NOT_AVAILABLE|CIVIC_X cannot be progressed right now (x)"])
    out = asyncio.run(GameState(conn).set_civic("CIVIC_X"))
    assert out.startswith("Error: NOT_AVAILABLE|CIVIC_X cannot be progressed") and conn.reads == 0
    out = asyncio.run(GameState(conn).set_research("TECH_X"))
    assert out.startswith("Error:") and conn.reads == 0


def test_orders_drop_unavailable_civic_and_take_the_next(tmp_path):
    civ = to.FakeCiv(
        tool_results={
            ("set_research", "CIVIC_SMART_POWER_DOCTRINE"):
                "Error: CIVIC_SMART_POWER_DOCTRINE cannot be progressed right now"
        }
    )
    plan = to._plan(
        tmp_path,
        civic_queue=["CIVIC_SMART_POWER_DOCTRINE", "CIVIC_RAPID_DEPLOYMENT"],
        builders="manual",
    )
    out = orders.apply_standing_orders(civ, plan, report=to._report(research="TECH_X", civic="None"))
    text = "\n".join(out) if isinstance(out, list) else str(out)
    assert "DROP civic: CIVIC_SMART_POWER_DOCTRINE" in text
    assert "SET civic: CIVIC_RAPID_DEPLOYMENT" in text
    assert plan.civic_queue == []
