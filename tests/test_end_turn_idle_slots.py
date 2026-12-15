"""end_turn refuses while the research or civic slot is empty and the game can fill it."""

from __future__ import annotations

import asyncio

import pytest

from civ_mcp.end_turn import IDLE_SLOTS_LUA, _end_turn_gate, _idle_slot_refusal

FAKE = r"""
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {}
local function rows_of(names, field)
    local t = {}
    for i, n in ipairs(names) do t[i] = {Index = i - 1, [field] = n} end
    return setmetatable(t, {__call = function()
        local i = 0
        return function() i = i + 1 return t[i] end
    end})
end
GameInfo.Technologies = rows_of({"TECH_POTTERY", "TECH_WRITING"}, "TechnologyType")
GameInfo.Civics = rows_of({"CIVIC_CODE_OF_LAWS", "CIVIC_CRAFTSMANSHIP"}, "CivicType")
Players = {[0] = {
    GetTechs = function() return {
        GetResearchingTech = function() return TECH_NOW end,
        CanResearch = function(_, i)
            if TECH_ERR then error("boom") end
            return CAN_TECH[i] == true
        end,
    } end,
    GetCulture = function() return {
        GetProgressingCivic = function() return CIVIC_NOW end,
        CanProgress = function(_, i) return CAN_CIVIC[i] == true end,
    } end,
}}
"""


def _index_set(indices):
    return "{" + ",".join(f"[{i}]=true" for i in indices) + "}"


def _run_lua(tech_now=-1, civic_now=3, can_tech=(0,), can_civic=(), tech_err=False):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    lua.execute(
        f"TECH_NOW = {tech_now} CIVIC_NOW = {civic_now} "
        f"CAN_TECH = {_index_set(can_tech)} CAN_CIVIC = {_index_set(can_civic)} "
        f"TECH_ERR = {'true' if tech_err else 'false'}"
    )
    lua.execute(IDLE_SLOTS_LUA)
    return lines


def test_lua_reports_empty_tech_slot_with_something_to_research():
    assert _run_lua(tech_now=-1, civic_now=3)[0] == "IDLE|-1|3|1|0"


def test_lua_reports_empty_civic_slot_with_something_to_progress():
    assert _run_lua(tech_now=5, civic_now=-1, can_civic=(1,))[0] == "IDLE|5|-1|0|1"


def test_lua_full_slots_are_not_scanned_for_options():
    assert _run_lua(tech_now=5, civic_now=3)[0] == "IDLE|5|3|0|0"


def test_lua_empty_slot_with_nothing_left_reports_no_option():
    assert _run_lua(tech_now=-1, civic_now=3, can_tech=())[0] == "IDLE|-1|3|0|0"


def test_lua_failing_can_research_counts_as_unavailable():
    assert _run_lua(tech_now=-1, civic_now=3, tech_err=True)[0] == "IDLE|-1|3|0|0"


class FakeConn:
    def __init__(self, lines=None, error=None):
        self.lines = lines
        self.error = error
        self.luas: list[str] = []

    async def execute_write(self, lua, timeout=5.0):
        self.luas.append(lua)
        if self.error is not None:
            raise self.error
        return self.lines


class FakeGS:
    def __init__(self, conn):
        self.conn = conn

    async def diplomacy_queue_risk(self):
        return None


def _refusal(lines):
    return asyncio.run(_idle_slot_refusal(FakeGS(FakeConn(lines))))


def test_empty_tech_slot_refuses_and_names_the_tools():
    out = _refusal(["IDLE|-1|3|1|0", "---END---"])
    assert out.startswith("Cannot end turn: no tech is being researched.")
    assert "set_research" in out and "end_turn again" in out


def test_empty_civic_slot_refuses_and_names_the_category():
    out = _refusal(["IDLE|5|-1|0|1"])
    assert out.startswith("Cannot end turn: no civic is being progressed.")
    assert "category=civic" in out


def test_both_slots_empty_refuses_once_with_both_named():
    out = _refusal(["IDLE|-1|-1|1|1"])
    assert "no tech is being researched and no civic is being progressed" in out


@pytest.mark.parametrize(
    "lines",
    [
        ["IDLE|2|-1|0|0"],  # civic empty, nothing left to progress
        ["IDLE|-1|2|0|0"],  # tech empty, nothing left to research
        ["IDLE|2|3|1|1"],  # both set: options are irrelevant
        ["IDLE|x|y|1|0"],  # unreadable numbers
        ["IDLE|-1|3|1"],  # short row
        ["something else"],
        [],
    ],
)
def test_no_refusal_when_nothing_is_missing_or_reply_is_unreadable(lines):
    assert _refusal(lines) is None


def test_a_failed_read_never_blocks():
    gs = FakeGS(FakeConn(error=RuntimeError("lua error")))
    assert asyncio.run(_idle_slot_refusal(gs)) is None


def test_gate_returns_the_idle_refusal():
    gs = FakeGS(FakeConn(["IDLE|-1|3|1|0"]))
    out = asyncio.run(_end_turn_gate(gs))
    assert out is not None and out.startswith("Cannot end turn: no tech is being researched.")
    assert IDLE_SLOTS_LUA in gs.conn.luas
