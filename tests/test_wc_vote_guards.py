"""World Congress vote guards (last-session rows, unknown hashes), the end_turn gate, and vote sizing."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp import narrate as nr
from civ_mcp.end_turn import _world_congress_gate
from civ_mcp.game_state import GameState

lupa = pytest.importorskip("lupa.lua51")

GAME = r"""
Locale = {Lookup = function(s) return s end}
Game = {
    GetLocalPlayer = function() return 0 end,
    GetCurrentGameTurn = function() return 110 end,
    GetWorldCongress = function()
        return {
            IsInSession = function() return SESSION end,
            GetResolutions = function() return RESOLUTIONS end,
        }
    end,
}
Events = {WorldCongressStage1 = {
    Add = function(h) HANDLER = h end,
    Remove = function() HANDLER = nil end,
}}
PlayerOperations = {}
UI = {RequestPlayerOperation = function() end}
ROWS = {{Hash = 111, Name = "Diplomatic Victory"}}
GameInfo = {Resolutions = function()
    local i = 0
    return function()
        i = i + 1
        return ROWS[i]
    end
end}
"""


def _register(resolutions: str, votes: list[dict] | None, in_session: bool = False):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(GAME)
    lua.execute(f"RESOLUTIONS = {resolutions} SESSION = {'true' if in_session else 'false'}")
    lua.execute(lq.build_register_wc_voter(votes))
    return lua, lines


def test_last_session_row_is_refused_during_a_session_and_nothing_registers() -> None:
    lua, lines = _register(
        "{{Type = 111, IsNew = false}}", [{"hash": 111, "votes": 2}], in_session=True
    )
    assert "WC_REFUSED|111|Diplomatic Victory" in lines
    assert not any(line.startswith("OK:WC_VOTER_REGISTERED") for line in lines)
    assert lua.eval("HANDLER == nil")


def test_last_session_row_before_a_session_registers_with_a_warning() -> None:
    lua, lines = _register("{{Type = 111, IsNew = false}}", [{"hash": 111, "votes": 2}])
    assert "WC_STALE|111|Diplomatic Victory" in lines
    assert "OK:WC_VOTER_REGISTERED" in lines
    assert not any("WC_REFUSED" in line for line in lines)
    assert lua.eval("HANDLER ~= nil")


def test_new_hash_registers_and_unknown_hash_is_reported() -> None:
    lua, lines = _register(
        "{{Type = 111, IsNew = true}}",
        [{"hash": 111, "votes": 2}, {"hash": 999, "votes": 1}],
    )
    assert "OK:WC_VOTER_REGISTERED" in lines
    assert "WC_UNMATCHED|999" in lines
    assert not any("WC_REFUSED" in line or "WC_STALE" in line for line in lines)
    assert lua.eval("HANDLER ~= nil")


def test_unknown_isnew_is_not_refused() -> None:
    _, lines = _register("{{Type = 111}}", [{"hash": 111, "votes": 1}], in_session=True)
    assert "OK:WC_VOTER_REGISTERED" in lines


def test_guard_lines_parse() -> None:
    refused, stale, unmatched = lq.parse_wc_vote_check(
        [
            "WC_REFUSED|111|Diplomatic Victory",
            "WC_STALE|222|Luxury Policy",
            "WC_UNMATCHED|999",
            "OK:X",
        ]
    )
    assert refused == [("111", "Diplomatic Victory")]
    assert stale == [("222", "Luxury Policy")]
    assert unmatched == ["999"]


class _Conn:
    def __init__(self, replies: dict[str, list[str]]) -> None:
        self.replies = replies
        self.writes: list[str] = []

    async def execute_write(self, lua: str, timeout: float = 5.0):
        self.writes.append(lua)
        for key, reply in self.replies.items():
            if key in lua:
                return reply
        return []


class _FailingConn(_Conn):
    """Raises for any builder whose Lua contains one of ``fail_on``."""

    def __init__(self, replies: dict[str, list[str]], fail_on: list[str]) -> None:
        super().__init__(replies)
        self.fail_on = fail_on

    async def execute_write(self, lua: str, timeout: float = 5.0):
        if any(marker in lua for marker in self.fail_on):
            self.writes.append(lua)
            raise RuntimeError("connection dropped")
        return await super().execute_write(lua, timeout)


class _LuaConn:
    """Runs each builder in one Lua runtime, as the game does."""

    def __init__(self, game_lua: str) -> None:
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(game_lua)

    async def execute_write(self, lua: str, timeout: float = 5.0):
        lines: list[str] = []
        self.lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
        self.lua.execute(lua)
        return lines


def _queue(replies: dict[str, list[str]], votes: list[dict]) -> tuple[str, _Conn]:
    conn = _Conn(replies)
    result = asyncio.run(GameState(conn).queue_wc_votes(votes))  # type: ignore[arg-type]
    return result, conn


def test_queue_refuses_a_last_session_row_during_a_session() -> None:
    result, conn = _queue(
        {"VOTER": ["WC_REFUSED|111|Diplomatic Victory"]},
        [{"hash": 111, "votes": 2}],
    )
    assert result == (
        "Refused: resolution 111 (Diplomatic Victory) is last session's result "
        "(IsNew=false), not on the coming agenda. Read get_world_congress again "
        "once the session's agenda is out."
    )
    assert len(conn.writes) == 1  # no vote cast after the refusal


def test_queue_refusal_lists_every_refused_hash() -> None:
    result, _ = _queue(
        {"VOTER": ["WC_REFUSED|111|Diplomatic Victory", "WC_REFUSED|222|Luxury Policy"]},
        [{"hash": 111}, {"hash": 222}],
    )
    assert result.startswith(
        "Refused: resolution 111 (Diplomatic Victory); resolution 222 (Luxury Policy) are"
    )


def test_queue_warns_about_a_last_session_row_before_a_session() -> None:
    result, _ = _queue(
        {"VOTER": ["WC_STALE|111|Diplomatic Victory", "OK:WC_VOTER_REGISTERED"]},
        [{"hash": 111}],
    )
    assert result == (
        "WC_VOTER_REGISTERED\nWarning: resolution 111 (Diplomatic Victory) is last "
        "session's row; the vote only counts if the same resolution is on the new agenda."
    )


def test_queue_warns_about_an_unknown_hash_but_still_queues() -> None:
    result, _ = _queue(
        {"VOTER": ["WC_UNMATCHED|999", "OK:WC_VOTER_REGISTERED"]},
        [{"hash": 999}],
    )
    assert result.splitlines()[0] == "WC_VOTER_REGISTERED"
    assert "Warning: resolution hash 999 is on no current resolution" in result


# The pre-session case end to end: the gate stops end_turn until a handler is
# registered, and the rows it sees are last session's (IsNew false).
PRE_SESSION_GAME = r"""
Locale = {Lookup = function(s) return s end}
Game = {
    GetLocalPlayer = function() return 0 end,
    GetCurrentGameTurn = function() return 110 end,
    GetWorldCongress = function() return WC end,
}
Players = {[0] = {
    GetFavor = function() return 40 end,
    GetDiplomacy = function() return {HasMet = function() return false end} end,
}}
WC = {
    IsInSession = function() return false end,
    GetMeetingStatus = function() return {TurnsLeft = 0} end,
    GetVotesandFavorCost = function()
        return {MaxVotes = 5, [0] = 0, [1] = 10, [2] = 30, [3] = 60, [4] = 100}
    end,
    GetResolutions = function() return RESOLUTIONS end,
}
Events = {WorldCongressStage1 = {
    Add = function(h) HANDLER = h end,
    Remove = function() HANDLER = nil end,
}}
PlayerOperations = {}
UI = {RequestPlayerOperation = function() end}
ROWS = {{Hash = 111, Name = "Diplomatic Victory"}}
GameInfo = {Resolutions = function()
    local i = 0
    return function()
        i = i + 1
        return ROWS[i]
    end
end}
RESOLUTIONS = {{Type = 111, IsNew = false}}
"""


def test_pre_session_queue_then_end_turn_proceeds() -> None:
    gs = GameState(_LuaConn(PRE_SESSION_GAME))  # type: ignore[arg-type]
    # Before queuing, the gate blocks: no handler is registered yet
    assert asyncio.run(_world_congress_gate(gs)) is not None
    result = asyncio.run(
        gs.queue_wc_votes([{"hash": 111, "option": 1, "target": 0, "votes": 2}])
    )
    assert not result.startswith("Refused")
    assert "is last session's row" in result
    # The registered handler clears the gate, so end_turn can reach ACTION_ENDTURN
    assert asyncio.run(_world_congress_gate(gs)) is None


def _rivals_status(favors: list[tuple[str, int]], favor_costs=None, in_session=True):
    # The query prints MaxVotes + 1 cost entries; the last one is nil (read as 0)
    return lq.WorldCongressStatus(
        is_in_session=in_session,
        turns_until_next=0,
        favor=100,
        max_votes=5,
        favor_costs=favor_costs if favor_costs is not None else [0, 10, 30, 60, 100, 0],
        resolutions=[],
        proposals=[],
        rival_favor=favors,
    )


def test_rival_line_sizes_the_strongest_rival() -> None:
    line = nr._wc_rival_line(_rivals_status([("Egypt", 40), ("Rome", 10)]))
    assert line == (
        "Rivals: Egypt 40 favor -> max 3 votes; Rome 10 favor -> max 2 votes. "
        "To beat any single rival on a resolution: 4 votes (60 favor)"
    )


def test_rival_with_no_favor_still_has_the_free_vote() -> None:
    line = nr._wc_rival_line(_rivals_status([("Egypt", 0)]))
    assert line.endswith("To beat any single rival on a resolution: 2 votes (10 favor)")


def test_rival_who_can_afford_the_cap_cannot_be_beaten_by_votes() -> None:
    line = nr._wc_rival_line(_rivals_status([("Egypt", 500)]))
    assert line.endswith("No vote count beats the strongest rival (they can afford the full cap).")


def test_placeholder_cost_entry_does_not_add_a_vote() -> None:
    assert nr._wc_max_votes(_rivals_status([]), 10_000) == 5


def test_padded_costs_stop_sizing_at_the_first_missing_vote() -> None:
    # MaxVotes 5, costs only for votes 1-3; the query pads the rest with 0
    status = _rivals_status([], favor_costs=[0, 10, 30, 0, 0, 0])
    assert nr._wc_max_votes(status, 10_000) == 3
    assert nr._wc_max_votes(status, 40) == 3
    assert nr._wc_max_votes(status, 20) == 2


def test_truncated_costs_stop_sizing_at_the_first_missing_vote() -> None:
    status = _rivals_status([], favor_costs=[0, 10, 30])
    assert nr._wc_max_votes(status, 10_000) == 3


def test_rival_line_when_the_next_vote_is_not_sold() -> None:
    line = nr._wc_rival_line(
        _rivals_status([("Egypt", 10_000)], favor_costs=[0, 10, 30, 0, 0, 0])
    )
    assert line == (
        "Rivals: Egypt 10000 favor -> max 3 votes. "
        "No vote count beats the strongest rival (no vote above 3 is sold)."
    )


def test_no_rivals_no_line() -> None:
    assert nr._wc_rival_line(_rivals_status([])) is None


def test_narration_shows_the_rival_line_when_the_vote_is_open() -> None:
    text = nr.narrate_world_congress(_rivals_status([("Egypt", 40)]))
    assert "Rivals: Egypt 40 favor -> max 3 votes." in text


def test_narration_skips_the_rival_line_in_a_special_session() -> None:
    status = _rivals_status([("Egypt", 40)])
    status.special_session = True
    assert "Rivals:" not in nr.narrate_world_congress(status)


def test_narration_has_no_rival_line_before_the_vote_window() -> None:
    status = _rivals_status([("Egypt", 40)], in_session=False)
    status.turns_until_next = 5
    assert "Rivals:" not in nr.narrate_world_congress(status)


STATUS_LINE = "WC_STATUS|true|-1|40|5|0,10,30,60,100,150"
PRE_STATUS_LINE = "WC_STATUS|false|0|40|5|0,10,30,60,100,0"
PRE_ROW_LINE = "WC_RES|111|WC_RES_DIPLOVICTORY|Diplomatic Victory|NONE|A|B|1|-1||"


def test_get_world_congress_reads_rivals_only_when_voting() -> None:
    conn = _Conn({"WC_STATUS|": [STATUS_LINE], "WC_RIVAL|": ["WC_RIVAL|1|Egypt|40"]})
    status = asyncio.run(GameState(conn).get_world_congress())  # type: ignore[arg-type]
    assert status.rival_favor == [("Egypt", 40)]
    assert len(conn.writes) == 2


def test_get_world_congress_skips_the_rival_query_outside_the_window() -> None:
    conn = _Conn({"WC_STATUS|": ["WC_STATUS|false|5|40|5|0,10,30"]})
    status = asyncio.run(GameState(conn).get_world_congress())  # type: ignore[arg-type]
    assert status.rival_favor == []
    assert len(conn.writes) == 1


def test_rival_query_failure_keeps_the_status() -> None:
    conn = _FailingConn({"WC_STATUS|": [STATUS_LINE]}, fail_on=["WC_RIVAL|"])
    status = asyncio.run(GameState(conn).get_world_congress())  # type: ignore[arg-type]
    assert status.is_in_session and status.favor == 40
    assert status.rival_favor == []


def test_malformed_rival_row_is_skipped_not_raised() -> None:
    conn = _Conn(
        {
            "WC_STATUS|": [STATUS_LINE],
            "WC_RIVAL|": ["WC_RIVAL|2|Rome|nil", "WC_RIVAL|3|Greece|12"],
        }
    )
    status = asyncio.run(GameState(conn).get_world_congress())  # type: ignore[arg-type]
    assert status.rival_favor == [("Greece", 12)]


def test_rival_query_failure_does_not_let_the_gate_pass() -> None:
    conn = _FailingConn(
        {
            "WC_STATUS|": [PRE_STATUS_LINE, PRE_ROW_LINE],
            "__civmcp_wc_handler": ["NO_HANDLER"],
        },
        fail_on=["WC_RIVAL|"],
    )
    msg = asyncio.run(_world_congress_gate(GameState(conn)))  # type: ignore[arg-type]
    assert msg is not None and "World Congress fires this turn" in msg


def test_rival_query_parses_only_well_formed_rows() -> None:
    lines = [
        "WC_RIVAL|3|Rome|7",
        "OK:x",
        "WC_RIVAL|bad",
        "WC_RIVAL|2|Rome|nil",
        "WC_RIVAL|x|Rome|4",
        "WC_RIVAL|4||5",
    ]
    assert lq.parse_wc_rival_favor(lines) == [("Rome", 7)]


def test_cost_line_stops_at_padded_entries() -> None:
    status = _rivals_status([], favor_costs=[0, 10, 30, 0, 0, 0])
    status.favor = 10_000
    line = nr._wc_cost_line(status)
    assert line.endswith("1 vote=free, 2 votes=10, 3 votes=30")


# ---------------------------------------------------------------------------
# Handler with prefs that match nothing, non-player targets, and a stalled session
# ---------------------------------------------------------------------------

SESSION_GAME = r"""
OPS = {}
ACTIONS = {}
HANDLERS = {}
TURN = 147
SEGMENT = "H:TURNSEG_WORLDCONGRESS_1"
DB = {MakeHash = function(s) return "H:" .. s end}
ActionTypes = {ACTION_ENDTURN = "ENDTURN"}
Events = {WorldCongressStage1 = {
    Add = function(h) HANDLERS[#HANDLERS + 1] = h end,
    Remove = function(h)
        for i, x in ipairs(HANDLERS) do if x == h then table.remove(HANDLERS, i) end end
    end,
}}
PlayerOperations = {
    WORLD_CONGRESS_RESOLUTION_VOTE = "VOTE", WORLD_CONGRESS_SUBMIT_TURN = "SUBMIT",
    PARAM_RESOLUTION_TYPE = "type", PARAM_WORLD_CONGRESS_VOTES = "votes",
    PARAM_RESOLUTION_OPTION = "option", PARAM_RESOLUTION_SELECTION = "sel",
}
UI = {
    RequestPlayerOperation = function(_, op, p)
        OPS[#OPS + 1] = {op = op, type = p and p.type, votes = p and p.votes,
                         option = p and p.option, sel = p and p.sel}
    end,
    RequestAction = function(a) ACTIONS[#ACTIONS + 1] = a end,
}
Game = {
    GetLocalPlayer = function() return 0 end,
    GetCurrentGameTurn = function() return TURN end,
    GetCurrentTurnSegment = function() return SEGMENT end,
    GetWorldCongress = function()
        return {
            IsInSession = function() return true end,
            GetVotesandFavorCost = function()
                return {MaxVotes = 5, [1] = 10, [2] = 30, [3] = 60, [4] = 100}
            end,
            GetResolutions = function()
                return {
                    {Type = 111, IsNew = true, TargetType = "PlayerType",
                     PossibleTargets = {0, 1, 4, 5}},
                    {Type = 222, IsNew = true, TargetType = "YieldType",
                     PossibleTargets = {"LOC_YIELD_PRODUCTION_NAME", "LOC_YIELD_GOLD_NAME",
                                        "LOC_YIELD_FAITH_NAME"}},
                }
            end,
        }
    end,
}
Players = {[0] = {GetFavor = function() return 500 end}}
GameInfo = {Resolutions = function() return function() return nil end end}
Locale = {Lookup = function(s) return s end}
"""


def _wc_session(votes: list[dict]):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(SESSION_GAME)
    lua.execute(lq.build_register_wc_voter(votes))
    lines.clear()
    return lua, lines


def _ops(lua) -> list[dict]:
    ops = lua.eval("OPS")
    return [dict(ops[i]) for i in range(1, len(ops) + 1)]


def _fire_handler(lua) -> None:
    lua.execute("for _, h in ipairs(HANDLERS) do h() end")


def _cast_now(lua, lines: list[str], recast: bool = False) -> list[str]:
    lines.clear()
    lua.execute(lq.build_cast_wc_votes_now(recast))
    return [l for l in lines if l != "---END---"]


def test_handler_with_prefs_matching_nothing_leaves_the_session_open() -> None:
    lua, _ = _wc_session([{"hash": 999, "option": 2, "votes": 3}])
    _fire_handler(lua)
    assert _ops(lua) == []  # no vote, no SUBMIT
    assert lua.eval("__civmcp_wc_voted_turn == nil")
    assert lua.eval("__civmcp_wc_handler ~= nil")  # still registered
    assert lua.eval("#ACTIONS") == 0


def test_cast_now_with_prefs_matching_nothing_reports_and_casts_nothing() -> None:
    lua, lines = _wc_session([{"hash": 999}])
    assert _cast_now(lua, lines) == ["WC_NO_MATCH"]
    assert _ops(lua) == []


def test_no_queued_prefs_still_get_the_default_spread() -> None:
    lua, _ = _wc_session(None)
    _fire_handler(lua)
    ops = _ops(lua)
    assert [o["op"] for o in ops] == ["VOTE", "VOTE", "SUBMIT"]
    assert lua.eval("__civmcp_wc_voted_turn") == 147


def test_one_matching_pref_keeps_the_free_vote_on_the_rest() -> None:
    lua, _ = _wc_session([{"hash": 222, "option": 2, "target": 1, "votes": 2}])
    _fire_handler(lua)
    votes = {o["type"]: o for o in _ops(lua) if o["op"] == "VOTE"}
    assert votes[222]["votes"] == 2 and votes[111]["votes"] == 1
    assert _ops(lua)[-1]["op"] == "SUBMIT"


def test_a_requeue_after_a_held_session_casts_the_real_agenda() -> None:
    lua, lines = _wc_session([{"hash": 999}])
    _fire_handler(lua)
    lua.execute(lq.build_register_wc_voter([{"hash": 111, "target": 4, "votes": 2}]))
    out = _cast_now(lua, lines)
    assert out[0].startswith("OK:WC_VOTES_CAST")
    votes = {o["type"]: o for o in _ops(lua) if o["op"] == "VOTE"}
    assert votes[111]["sel"] == 2 and votes[111]["votes"] == 2


def test_yield_target_by_index_selects_that_entry() -> None:
    lua, lines = _wc_session([{"hash": 222, "option": 1, "target": 1, "votes": 1}])
    out = _cast_now(lua, lines)
    assert out[0].startswith("OK:WC_VOTES_CAST")
    votes = {o["type"]: o for o in _ops(lua) if o["op"] == "VOTE"}
    assert votes[222]["sel"] == 1  # Gold, not Production


def test_yield_target_by_raw_value_still_works() -> None:
    lua, lines = _wc_session([{"hash": 222, "target": "LOC_YIELD_FAITH_NAME"}])
    _cast_now(lua, lines)
    votes = {o["type"]: o for o in _ops(lua) if o["op"] == "VOTE"}
    assert votes[222]["sel"] == 2


def test_player_target_is_still_a_player_id() -> None:
    lua, lines = _wc_session([{"hash": 111, "target": 5}])
    _cast_now(lua, lines)
    votes = {o["type"]: o for o in _ops(lua) if o["op"] == "VOTE"}
    assert votes[111]["sel"] == 3  # PossibleTargets 0,1,4,5


def test_omitted_target_defaults_to_the_first_entry() -> None:
    lua, lines = _wc_session([{"hash": 222}, {"hash": 111}])
    _cast_now(lua, lines)
    votes = {o["type"]: o for o in _ops(lua) if o["op"] == "VOTE"}
    assert votes[222]["sel"] == 0 and votes[111]["sel"] == 0


def test_unknown_target_is_refused_and_nothing_is_cast() -> None:
    lua, lines = _wc_session([{"hash": 111, "target": 1}, {"hash": 222, "target": 7}])
    out = _cast_now(lua, lines)
    assert out == ["WC_BAD_TARGET|222|7"]
    assert _ops(lua) == []  # not even the valid resolution is voted or submitted
    assert lua.eval("__civmcp_wc_voted_turn == nil")
    assert lua.eval("#ACTIONS") == 0


def test_unknown_player_target_is_refused() -> None:
    lua, lines = _wc_session([{"hash": 111, "target": 3}])  # player 3 is not a target
    assert _cast_now(lua, lines) == ["WC_BAD_TARGET|111|3"]


def test_unknown_string_target_is_refused() -> None:
    lua, lines = _wc_session([{"hash": 222, "target": "LOC_YIELD_NOPE_NAME"}])
    assert _cast_now(lua, lines) == ["WC_BAD_TARGET|222|LOC_YIELD_NOPE_NAME"]


def test_in_session_requeue_recasts_when_still_in_the_first_stage() -> None:
    lua, lines = _wc_session([{"hash": 111}])
    assert _cast_now(lua, lines)[0].startswith("OK:WC_VOTES_CAST")
    lua.execute(lq.build_register_wc_voter([{"hash": 222, "target": 2, "votes": 1}]))
    # end_turn's own path never re-votes
    assert _cast_now(lua, lines) == ["WC_ALREADY_VOTED"]
    out = _cast_now(lua, lines, recast=True)
    assert out[0].startswith("OK:WC_VOTES_CAST")
    assert [o["sel"] for o in _ops(lua) if o["op"] == "VOTE"][-2:] == [0, 2]


def test_recast_does_not_apply_outside_the_first_stage() -> None:
    lua, lines = _wc_session([{"hash": 111}])
    _cast_now(lua, lines)
    lua.execute('SEGMENT = "H:TURNSEG_PLAYERS"')
    assert _cast_now(lua, lines, recast=True) == ["WC_ALREADY_VOTED"]


def test_queue_reports_no_match_and_bad_target() -> None:
    result, _ = _queue(
        {"OK:WC_VOTES_CAST": ["WC_NO_MATCH"], "VOTER": ["OK:WC_VOTER_REGISTERED"]},
        [{"hash": 999}],
    )
    assert "Nothing was cast" in result and "still open" in result
    result, _ = _queue(
        {"OK:WC_VOTES_CAST": ["WC_BAD_TARGET|222|7"], "VOTER": ["OK:WC_VOTER_REGISTERED"]},
        [{"hash": 222, "target": 7}],
    )
    assert "resolution 222 target '7'" in result and "[target=N]" in result


def test_status_target_list_and_suggested_call_match_the_cast() -> None:
    from civ_mcp.lua.models import CongressResolution

    res = CongressResolution(
        resolution_type="WC_RES_MERCENARY_COMPANIES",
        resolution_hash=222,
        name="Mercenary Companies",
        target_kind="YieldType",
        effect_a="A",
        effect_b="B",
        possible_targets=["0:Production", "1:Gold", "2:Faith"],
    )
    status = _rivals_status([])
    status.resolutions = [res]
    text = nr.narrate_world_congress(status)
    assert "[target=1] Gold" in text
    assert '"hash": 222, "option": 1or2, "target": 0' in text


# --- end_turn: an open session holds the turn ---------------------------------

from civ_mcp import end_turn as et  # noqa: E402
from civ_mcp.lua.models import CongressResolution  # noqa: E402


def _open_status() -> lq.WorldCongressStatus:
    status = _rivals_status([])
    status.resolutions = [
        CongressResolution(
            resolution_type="WC_RES_X",
            resolution_hash=222,
            name="Mercenary Companies",
            target_kind="YieldType",
            effect_a="A",
            effect_b="B",
            possible_targets=["0:Production", "1:Gold"],
        )
    ]
    return status


class _SessConn:
    """Scripts the game around an open session: probes, resume and the turn."""

    def __init__(self, in_stage1: bool, voted: bool, resume_advances: bool = True) -> None:
        self.state = f"WC_SESSION_STATE|{int(in_stage1)}|{int(voted)}"
        self.stage1 = "WC_STAGE1|1" if in_stage1 else "WC_STAGE1|0"
        self.resume_advances = resume_advances
        self.turn = 147
        self.sent: list[str] = []
        self.resumed = 0
        self.units = ["UNITEND|0"]

    async def execute_write(self, lua, timeout=5.0):
        if lua == lq.build_wc_session_probe():
            return [self.state]
        if lua == lq.build_wc_resume():
            self.resumed += 1
            if self.resume_advances:
                self.turn = 148
            return ["OK:WC_RESUMED"]
        if lua == lq.build_end_turn():
            self.sent.append(lua)
        return []

    async def execute_read(self, lua, timeout=5.0):
        if lua == lq.build_wc_stage1_probe():
            return [self.stage1]
        return []


class _SessGS(GameState):
    async def check_game_over(self):
        return None

    async def close_own_sessions(self):
        return []

    async def get_diplomacy_sessions(self):
        return []

    async def get_pending_deals(self):
        return []

    async def dismiss_popup(self, close_diplomacy=True):
        return ""

    async def get_threat_scan(self):
        return []

    async def _take_snapshot(self):
        raise RuntimeError("no snapshot in tests")

    async def get_world_congress(self):
        return _open_status()


@pytest.fixture
def end_turn_stubs(monkeypatch):
    async def none(*_a, **_k):
        return None

    async def empty(*_a, **_k):
        return ""

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    monkeypatch.setattr(et, "_end_turn_gate", none)
    monkeypatch.setattr(et, "_close_diplomacy_before_end_turn", none)
    monkeypatch.setattr(et, "_stuck_reply_refusal", none)
    monkeypatch.setattr(et, "_world_congress_gate", none)
    monkeypatch.setattr(et, "_special_session_message", none)
    monkeypatch.setattr(et, "_first_blocker_hint", empty)


def _end_turn(monkeypatch, conn: _SessConn, dropped: bool):
    gs = _SessGS(conn)  # type: ignore[arg-type]

    async def turn_number(_gs):
        return conn.turn

    async def request_dropped(_gs, _turn_before):
        return dropped

    async def read_units(_gs):
        return set()

    monkeypatch.setattr(et, "_get_turn_number", turn_number)
    monkeypatch.setattr(et, "_end_turn_request_dropped", request_dropped)
    monkeypatch.setattr(et, "_read_unit_ids", read_units)
    gs._pending_end_turn = True  # request already in flight, as after the first call
    gs._pending_end_turn_from = 147
    return asyncio.run(et.execute_end_turn(gs)), gs


def test_end_turn_pauses_for_an_open_unvoted_session_instead_of_stuck(
    end_turn_stubs, monkeypatch
) -> None:
    conn = _SessConn(in_stage1=True, voted=False)
    out, _ = _end_turn(monkeypatch, conn, dropped=False)
    assert out.startswith("Turn paused: World Congress session open, vote required")
    assert "queue_wc_votes" in out and "Mercenary Companies" in out
    assert "stuck" not in out and conn.resumed == 0


def test_end_turn_pauses_early_when_the_request_looks_dropped(
    end_turn_stubs, monkeypatch
) -> None:
    conn = _SessConn(in_stage1=True, voted=False)
    gs = _SessGS(conn)  # type: ignore[arg-type]

    async def turn_number(_gs):
        return conn.turn

    async def dropped(_gs, _t):
        return True

    async def read_units(_gs):
        return set()

    monkeypatch.setattr(et, "_get_turn_number", turn_number)
    monkeypatch.setattr(et, "_end_turn_request_dropped", dropped)
    monkeypatch.setattr(et, "_read_unit_ids", read_units)
    out = asyncio.run(et.execute_end_turn(gs))
    assert out.startswith("Turn paused: World Congress session open, vote required")
    assert conn.sent  # the request was sent, then the pause replaced "not accepted"


def test_end_turn_resumes_a_voted_session_still_in_the_first_stage(
    end_turn_stubs, monkeypatch
) -> None:
    conn = _SessConn(in_stage1=True, voted=True)
    out, _ = _end_turn(monkeypatch, conn, dropped=False)
    assert conn.resumed == 1  # ACTION_ENDTURN like OnAccept
    assert "Turn paused" not in out and "HANG" not in out and "stuck" not in out


def test_end_turn_reports_a_voted_session_that_resume_did_not_move(
    end_turn_stubs, monkeypatch
) -> None:
    conn = _SessConn(in_stage1=True, voted=True, resume_advances=False)
    out, _ = _end_turn(monkeypatch, conn, dropped=False)
    assert conn.resumed == 1  # once only
    assert out.startswith("Turn paused: World Congress session is still open")
    assert "HANG" not in out


def test_end_turn_ignores_stage_one_probe_when_not_in_session(
    end_turn_stubs, monkeypatch
) -> None:
    conn = _SessConn(in_stage1=False, voted=False)
    out, _ = _end_turn(monkeypatch, conn, dropped=False)
    assert out.startswith("HANG:147:")
    assert conn.resumed == 0


def test_cast_in_session_pauses_with_the_agenda_on_no_match_and_bad_target() -> None:
    class GS(_SessGS):
        reply = "WC_NO_MATCH"

        async def cast_wc_votes_now(self, allow_recast=False):
            return self.reply

    gs = GS(_SessConn(True, False))  # type: ignore[arg-type]
    msg, voted = asyncio.run(et._cast_wc_votes_if_in_session(gs))
    assert not voted and msg is not None
    assert msg.startswith("Turn paused: World Congress session open, vote required")
    assert "match no resolution" in msg and "Mercenary Companies" in msg
    gs.reply = "WC_BAD_TARGET|222|7"
    msg, voted = asyncio.run(et._cast_wc_votes_if_in_session(gs))
    assert not voted and msg is not None
    assert "resolution 222 target '7'" in msg and "nothing was cast" in msg


def test_gate_pauses_for_an_open_session_with_no_handler() -> None:
    status = _open_status()
    conn = _Conn({"__civmcp_wc_handler": ["NO_HANDLER"]})

    class GS(GameState):
        async def get_world_congress(self):
            return status

    msg = asyncio.run(_world_congress_gate(GS(conn)))  # type: ignore[arg-type]
    assert msg is not None
    assert msg.startswith("Turn paused: World Congress session open, vote required")
