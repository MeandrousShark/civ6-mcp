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


# ---------------------------------------------------------------------------
# Session already open: cast the queued votes now (Stage1 already fired)
# ---------------------------------------------------------------------------

IN_SESSION = r"""
ActionTypes = {ACTION_ENDTURN = "ENDTURN"}
UI.RequestAction = function(a) ops[#ops + 1] = {op = a} end
DB = {MakeHash = function(s) return "H:" .. s end}
SEGMENT = "H:TURNSEG_WORLDCONGRESS_1"
Game.GetCurrentTurnSegment = function() return SEGMENT end
"""


def _session(votes, segment: str | None = "TURNSEG_WORLDCONGRESS_1", register=True):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE_GAME.replace("local ops = {}", "ops = {}"))
    lua.execute(IN_SESSION)
    lua.execute(f'SEGMENT = {"nil" if segment is None else repr("H:" + segment)}')
    if register:
        lua.execute(lq.build_register_wc_voter(votes))
    lines.clear()
    lua.execute(lq.build_cast_wc_votes_now())
    ops = [dict(o) for o in (lua.eval("OPS")[i] for i in range(1, len(lua.eval("OPS")) + 1))]
    return lua, lines, ops


def test_open_session_casts_queued_votes_and_resumes() -> None:
    lua, lines, ops = _session(
        [
            {"hash": 111, "option": 2, "target": 2, "votes": 3},
            {"hash": 222, "option": 1, "target": "LOC_MINOR_CIV_RELIGIOUS_TRAIT_NAME", "votes": 1},
        ]
    )
    assert lines[0] == "OK:WC_VOTES_CAST|3|30"
    votes = {o["type"]: o for o in ops if o["op"] == "VOTE"}
    assert votes[111]["votes"] == 3 and votes[111]["option"] == 2 and votes[111]["sel"] == 1
    assert votes[222]["sel"] == 1  # string target resolved
    assert votes[333]["votes"] == 1  # unlisted: free vote
    assert [o["op"] for o in ops[-2:]] == ["SUBMIT", "ENDTURN"]  # like OnAccept
    assert lua.eval("__civmcp_wc_handler == nil")
    assert lua.eval("__civmcp_wc_voted_turn") == 110


def test_cast_now_does_nothing_outside_the_session() -> None:
    _, lines, ops = _session([{"hash": 111, "votes": 2}], segment="TURNSEG_PLAYERS")
    assert lines[0] == "WC_NOT_IN_PROGRESS"
    assert ops == []


def test_cast_now_reports_special_session() -> None:
    _, lines, ops = _session([{"hash": 111}], segment="TURNSEG_WORLDCONGRESS_2")
    assert lines[0] == "WC_SPECIAL_SESSION"
    assert ops == []


def test_cast_now_needs_a_registered_voter() -> None:
    _, lines, ops = _session(None, register=False)
    assert lines[0] == "WC_NO_VOTER"
    assert ops == []


def test_cast_now_does_not_vote_twice() -> None:
    lua, _, _ = _session([{"hash": 111}])
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(lq.build_cast_wc_votes_now())
    assert lines[0] == "WC_ALREADY_VOTED"


# ---------------------------------------------------------------------------
# get_world_congress lists this session's resolutions
# ---------------------------------------------------------------------------

QUERY_GAME = r"""
DB = {MakeHash = function(s) return "H:" .. s end}
SEGMENT = "H:TURNSEG_WORLDCONGRESS_1"
Game.GetCurrentTurnSegment = function() return SEGMENT end
Locale = {Lookup = function(s) return s end}
GameInfo = {Resolutions = function()
    local done = false
    return function()
        if done then return nil end
        done = true
        return {Hash = 111, ResolutionType = "WC_RES_DIPLOVICTORY", Name = "Diplomatic Victory",
                TargetKind = "PLAYER", Effect1Description = "+2 DVP", Effect2Description = "-2 DVP"}
    end
end}
PlayerConfigurations = {}
for i = 0, 3 do
    PlayerConfigurations[i] = {GetCivilizationShortDescription = function() return "Civ" .. i end}
end
Players[0].GetDiplomacy = function() return {HasMet = function() return true end} end
local base = Game.GetWorldCongress
Game.GetWorldCongress = function()
    local wc = base()
    -- The engine flag can lag the congress turn segment
    wc.IsInSession = function() return false end
    wc.GetMeetingStatus = function() return {TurnsLeft = 0} end
    local all = wc.GetResolutions
    wc.GetResolutions = function(self, who)
        -- Only the per-player call returns this session's list
        if who ~= 0 then return {} end
        return {all()[1]}
    end
    wc.GetProposals = function() return {} end
    return wc
end
"""


def test_query_lists_open_session_resolutions() -> None:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE_GAME)
    lua.execute(QUERY_GAME)
    lua.execute(lq.build_world_congress_query())
    status = lq.parse_world_congress_response(lines)
    assert status.is_in_session
    assert [r.resolution_hash for r in status.resolutions] == [111]
    assert not status.resolutions[0].is_passed
    assert status.resolutions[0].possible_targets == ["0:Civ0 (you)", "2:Civ2", "3:Civ3"]


def test_query_outside_session_reports_passed_effects() -> None:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE_GAME)
    lua.execute(QUERY_GAME)
    lua.execute('SEGMENT = "H:TURNSEG_PLAYERS"')
    lua.execute(lq.build_world_congress_query())
    status = lq.parse_world_congress_response(lines)
    assert not status.is_in_session
    assert status.resolutions[0].is_passed
