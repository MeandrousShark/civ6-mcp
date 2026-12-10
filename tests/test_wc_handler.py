"""World Congress vote handler and end_turn gate, run under lupa."""

from __future__ import annotations

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
from civ_mcp.end_turn import WC_HANDLER_CHECK_LUA  # noqa: E402

FAKE_GAME = r"""
local ops = {}
OPS = ops
local handlers = {}
Events = {WorldCongressStage1 = {
    Add = function(h) handlers[#handlers + 1] = h end,
    Remove = function(h)
        for i, x in ipairs(handlers) do if x == h then table.remove(handlers, i) end end
    end,
}}
HANDLERS = handlers
TURN = 110
PlayerOperations = {
    WORLD_CONGRESS_RESOLUTION_VOTE = "VOTE", WORLD_CONGRESS_SUBMIT_TURN = "SUBMIT",
    PARAM_RESOLUTION_TYPE = "type", PARAM_WORLD_CONGRESS_VOTES = "votes",
    PARAM_RESOLUTION_OPTION = "option", PARAM_RESOLUTION_SELECTION = "sel",
}
UI = {RequestPlayerOperation = function(_, op, p)
    ops[#ops + 1] = {op = op, type = p and p.type, votes = p and p.votes,
                     option = p and p.option, sel = p and p.sel}
end}
Game = {
    GetLocalPlayer = function() return 0 end,
    GetCurrentGameTurn = function() return TURN end,
    GetWorldCongress = function()
        return {
            IsInSession = function() return true end,
            -- cumulative cost of 1..5 total votes
            GetVotesandFavorCost = function() return {MaxVotes = 5, [1] = 10, [2] = 30, [3] = 60, [4] = 100} end,
            GetResolutions = function()
                return {
                    {Type = 111, TargetType = "PlayerType", PossibleTargets = {"0", "2", "3"}},
                    {Type = 222, TargetType = "MinorCivBonusType",
                     PossibleTargets = {"LOC_A", "LOC_MINOR_CIV_RELIGIOUS_TRAIT_NAME"}},
                    {Type = 333, TargetType = "PlayerType", PossibleTargets = {"0", "2"}},
                }
            end,
        }
    end,
}
Players = {[0] = {GetFavor = function() return 500 end}}
"""


def _setup(votes):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE_GAME)
    lua.execute(lq.build_register_wc_voter(votes))
    assert "OK:WC_VOTER_REGISTERED" in lines
    return lua


def _fire(lua):
    lua.execute("for _, h in ipairs(HANDLERS) do h() end")
    return [
        dict(o)
        for o in (lua.eval("OPS")[i] for i in range(1, len(lua.eval("OPS")) + 1))
    ]


def test_unpreferenced_resolutions_get_one_free_vote() -> None:
    lua = _setup(
        [{"hash": 111, "option": 2, "target": 2, "votes": 3}]
    )
    ops = _fire(lua)
    votes = {o["type"]: o for o in ops if o["op"] == "VOTE"}
    assert votes[111]["votes"] == 3 and votes[111]["option"] == 2
    assert votes[111]["sel"] == 1  # player 2 is the second target
    assert votes[222]["votes"] == 1  # no pref: free vote only, not maxV
    assert votes[333]["votes"] == 1
    assert ops[-1]["op"] == "SUBMIT"


def test_string_target_selects_a_non_player_resolution_target() -> None:
    lua = _setup(
        [{"hash": 222, "option": 1, "target": "LOC_MINOR_CIV_RELIGIOUS_TRAIT_NAME", "votes": 1}]
    )
    votes = {o["type"]: o for o in _fire(lua) if o["op"] == "VOTE"}
    assert votes[222]["sel"] == 1


def test_handler_records_the_vote_turn_and_removes_itself() -> None:
    lua = _setup([{"hash": 111, "votes": 1}])
    assert lua.eval("__civmcp_wc_handler ~= nil")
    _fire(lua)
    assert lua.eval("__civmcp_wc_handler == nil")
    assert lua.eval("__civmcp_wc_voted_turn") == 110


def _gate(lua) -> str:
    out: list[str] = []
    lua.globals().print = lambda *v: out.append("\t".join(str(x) for x in v))
    lua.execute(WC_HANDLER_CHECK_LUA)
    return out[0]


def test_gate_passes_after_the_handler_voted_this_turn() -> None:
    lua = _setup([{"hash": 111, "votes": 1}])
    assert _gate(lua) == "HANDLER_SET"  # registered
    _fire(lua)
    assert _gate(lua) == "HANDLER_SET"  # voted this turn, handler gone
    lua.execute("TURN = 111")
    assert _gate(lua) == "NO_HANDLER"  # next turn needs a fresh vote


def test_gate_blocks_when_nothing_registered() -> None:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(FAKE_GAME)
    assert _gate(lua) == "NO_HANDLER"


def test_target_literals() -> None:
    lua = lq.build_register_wc_voter(
        [
            {"hash": 1, "target": "LOC_X_NAME", "votes": 2},
            {"hash": 2, "target": "4"},
        ]
    )
    assert '["1"] = {o=1, t="LOC_X_NAME", v=2}' in lua
    assert '["2"] = {o=1, t=4, v=5}' in lua
