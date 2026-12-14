"""World Congress special sessions: agenda, voting guards, end_turn handling."""

from __future__ import annotations

import asyncio

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
import civ_mcp.narrate as nr  # noqa: E402
from civ_mcp.end_turn import (  # noqa: E402
    _first_blocker_hint,
    _poll_special_session,
    _special_session_message,
    _world_congress_gate,
)
from civ_mcp.game_state import GameState  # noqa: E402

FAKE = r"""
SEGMENT = "H:TURNSEG_WORLDCONGRESS_2"
FAVOR = 62
BLOCKED = true
FIRST_UNITS = false
NO_PROPS = false
COSTS = {MaxVotes = 5, [0] = 0, [1] = 6, [2] = 18, [3] = 36}
OPS = {}
ACTIONS = {}
Locale = {Lookup = function(s, a) return a and (s .. ":" .. a) or s end}
DB = {MakeHash = function(s) return "H:" .. s end}
EndTurnBlockingTypes = {ENDTURN_BLOCKING_UNITS = 5, ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION = 9}
NotificationManager = {
    GetList = function() return {1} end,
    Find = function(_, id)
        return {IsDismissed = function() return not BLOCKED end,
                GetEndTurnBlocking = function() return 9 end}
    end,
    GetFirstEndTurnBlocking = function() return FIRST_UNITS and 5 or (BLOCKED and 9 or 0) end,
}
GameInfo = {
    Resolutions = function()
        local done = false
        return function()
            if done then return nil end
            done = true
            return {Hash = 111, ResolutionType = "WC_RES_X", Name = "Old Result",
                    TargetKind = "PLAYER", Effect1Description = "Effect A", Effect2Description = "Effect B"}
        end
    end,
    VotingBlockers = {NO_UP = {NoUpvote = true}, NO_DOWN = {NoDownvote = true}},
    EmergencyAlliances = {[7] = {EmergencyType = "EMERGENCY_NUCLEAR"}, [8] = {EmergencyType = "EMERGENCY_SEND_AID"}},
    Emergencies_XP2 = {
        EMERGENCY_NUCLEAR = {Hostile = true}, EMERGENCY_SEND_AID = {Hostile = false},
    },
}
PlayerOperations = {
    WORLD_CONGRESS_DISCUSSION_VOTE = "DVOTE", WORLD_CONGRESS_SUBMIT_TURN = "SUBMIT",
    PARAM_PLAYER_ONE = "p1", PARAM_PLAYER_TWO = "p2", PARAM_WORLD_CONGRESS_VOTES = "votes",
}
ActionTypes = {ACTION_ENDTURN = "ENDTURN"}
UI = {
    RequestPlayerOperation = function(_, op, p) OPS[#OPS + 1] = {op = op, p1 = p.p1, p2 = p.p2, votes = p.votes} end,
    RequestAction = function(a) ACTIONS[#ACTIONS + 1] = a end,
}
ContextPtr = {LookUpControl = function() return {SetHide = function() end} end}
PlayerConfigurations = {}
for i = 0, 6 do
    PlayerConfigurations[i] = {GetCivilizationShortDescription = function() return "Civ" .. i end}
end
Players = {[0] = {
    GetFavor = function() return FAVOR end,
    GetDiplomacy = function() return {HasMet = function(_, i) return i ~= 6 end} end,
}}
Game = {
    GetLocalPlayer = function() return 0 end,
    GetCurrentGameTurn = function() return 191 end,
    GetCurrentTurnSegment = function() return SEGMENT end,
    GetEmergencyManager = function()
        return {GetSingleEmergency = function(_, target, etype)
            return {NameText = "Nuclear Emergency", GoalDescription = "Disarm [ICON_X]\nnow",
                    ExtraBuffs = "All Members will go to War with the Target.", TurnsLeft = 30}
        end}
    end,
    GetWorldCongress = function()
        return {
            IsInSession = function() return true end,
            GetMeetingStatus = function() return {TurnsLeft = 0} end,
            GetVotesandFavorCost = function() return COSTS end,
            GetResolutions = function()
                return {{Type = 111, IsNew = false, Winner = 0, TargetType = "PlayerType",
                         PossibleTargets = {"0"}, ChosenThing = "0"}}
            end,
            GetProposals = function()
                if NO_PROPS then return {Proposals = {}} end
                return {Proposals = {
                    [1001] = {ProposalsOfType = {
                        {TypeName = "WC_EMERGENCY_NUCLEAR", Name = "Nuke", Description = "Stop them",
                         Sender = 1, Target = 2, EmergencyType = 7, Type = 4},
                        {TypeName = "WC_EMERGENCY_NUCLEAR", Name = "Nuke", Description = "Stop us",
                         Sender = 1, Target = 0, EmergencyType = 7, VotingRestriction = "NO_UP", Type = 4},
                    }},
                    [1002] = {ProposalsOfType = {
                        {TypeName = "WC_EMERGENCY_REQUEST_AID", Name = "Aid", Description = "Help",
                         Sender = 3, Target = 4, EmergencyType = 8, Type = 5},
                    }},
                }}
            end,
        }
    end,
}
Players[0].GetUnits = nil
"""


def _rt(extra: str = ""):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    if extra:
        lua.execute(extra)
    return lua, lines


def _status(extra: str = "") -> lq.WorldCongressStatus:
    lua, lines = _rt(extra)
    lua.execute(lq.build_world_congress_query())
    return lq.parse_world_congress_response(lines)


# --- agenda -----------------------------------------------------------------


def test_query_reads_special_session_agenda() -> None:
    st = _status()
    assert st.is_in_session and st.special_session and st.session_blocked
    by_target = {p.target_id: p for p in st.proposals}
    assert set(by_target) == {0, 2, 4}
    nuke = by_target[2]
    assert nuke.hostile and nuke.can_upvote and nuke.can_downvote
    assert nuke.sender_id == 1 and nuke.type_name == "WC_EMERGENCY_NUCLEAR"
    assert nuke.emergency_name == "Nuclear Emergency"
    assert "\n" not in nuke.emergency_goal and "Disarm" in nuke.emergency_goal
    assert "go to War" in nuke.emergency_buffs and nuke.emergency_turns_left == 30
    assert by_target[0].can_upvote is False and by_target[0].can_downvote
    assert by_target[4].hostile is False


def test_last_session_results_are_not_votable() -> None:
    st = _status()
    assert [r.is_passed for r in st.resolutions] == [True]
    assert st.resolutions[0].winner == 0


def test_regular_session_not_flagged_special() -> None:
    st = _status('SEGMENT = "H:TURNSEG_WORLDCONGRESS_1"; BLOCKED = false')
    assert not st.special_session and not st.session_blocked


def test_narration_warns_about_war_and_labels_results() -> None:
    text = nr.narrate_world_congress(_status())
    assert "SPECIAL SESSION OPEN" in text
    assert "YES = you join and go to WAR with Civ2" in text
    assert "up BLOCKED" in text
    assert "Last session's results (already decided, NOT up for vote)" in text
    assert "vote_special_session" in text
    assert "Resolution #" not in text
    assert "3 votes=18" in text


# --- voting -----------------------------------------------------------------


def _vote(votes, confirm_war=False, submit=True, extra: str = ""):
    lua, lines = _rt(extra)
    lua.execute(lq.build_special_session_vote(votes, confirm_war, submit))
    ops = [dict(lua.eval("OPS")[i]) for i in range(1, len(lua.eval("OPS")) + 1)]
    actions = [lua.eval("ACTIONS")[i] for i in range(1, len(lua.eval("ACTIONS")) + 1)]
    return lines, ops, actions


# Eligible proposals: (1,2) hostile, (1,0) down only, (3,4) aid.
def _ballot(**over):
    base = {(1, 2): -1, (1, 0): -1, (3, 4): 1}
    for k, v in over.items():
        base[tuple(int(x) for x in k[1:].split("_"))] = v  # key "p1_2" -> (1, 2)
    return [(a, b, n) for (a, b), n in base.items() if n]


def test_full_ballot_is_sent_and_submitted() -> None:
    lines, ops, actions = _vote(_ballot(p3_4=3))
    assert lines[0] == "OK:SPECIAL_VOTES|3|18|62|1"
    assert {"op": "DVOTE", "p1": 3, "p2": 4, "votes": 3} in ops
    assert ops[-1]["op"] == "SUBMIT" and actions == ["ENDTURN"]


def test_no_submit_only_sends_votes() -> None:
    lines, ops, actions = _vote(_ballot(), submit=False)
    assert lines[0].endswith("|0")
    assert {o["op"] for o in ops} == {"DVOTE"} and len(ops) == 3
    assert actions == []


def test_missing_eligible_votes_are_listed_and_nothing_is_sent() -> None:
    lines, ops, actions = _vote([(3, 4, 1)])
    assert lines[0].startswith("ERR:MISSING_VOTES")
    assert "sender=1 target=2 (Nuke)" in lines[0] and "sender=1 target=0 (Nuke)" in lines[0]
    assert "sender=3" not in lines[0]
    assert ops == [] and actions == []


def test_empty_ballot_is_fine_when_nothing_is_eligible() -> None:
    lines, ops, actions = _vote([], extra="NO_PROPS = true")
    assert lines[0] == "OK:SPECIAL_VOTES|0|0|62|1"
    assert [o["op"] for o in ops] == ["SUBMIT"] and actions == ["ENDTURN"]
    assert lq.normalize_special_votes([]) == []


def test_hostile_up_vote_needs_confirm_war() -> None:
    lines, ops, actions = _vote(_ballot(p1_2=2))
    assert lines[0].startswith("ERR:WAR_NOT_CONFIRMED") and "WAR with player 2" in lines[0]
    assert ops == [] and actions == []
    lines, ops, _ = _vote(_ballot(p1_2=2), confirm_war=True)
    assert lines[0].startswith("OK:SPECIAL_VOTES")
    assert {"op": "DVOTE", "p1": 1, "p2": 2, "votes": 2} in ops


def test_hostile_down_vote_needs_no_confirmation() -> None:
    lines, ops, _ = _vote(_ballot(p1_2=-2))
    assert lines[0].startswith("OK:SPECIAL_VOTES")


def test_unreadable_emergency_terms_fail_closed() -> None:
    # No game data at all for the emergency: the aid up vote needs confirm_war
    lines, ops, _ = _vote(_ballot(), extra="GameInfo.Emergencies_XP2 = nil")
    assert lines[0].startswith("ERR:WAR_NOT_CONFIRMED")
    assert "could not confirm emergency terms; treat as war" in lines[0].lower()
    assert ops == []
    lines, ops, _ = _vote(_ballot(), confirm_war=True, extra="GameInfo.Emergencies_XP2 = nil")
    assert lines[0].startswith("OK:SPECIAL_VOTES")
    # Hostile flag missing (nil) is unknown too, not "no"
    lines, _, _ = _vote(_ballot(), extra="GameInfo.Emergencies_XP2.EMERGENCY_SEND_AID = {}")
    assert lines[0].startswith("ERR:WAR_NOT_CONFIRMED")


def test_unreadable_emergency_terms_show_in_the_agenda() -> None:
    st = _status("GameInfo.Emergencies_XP2 = nil")
    assert all(p.hostile_unknown and not p.hostile for p in st.proposals)
    assert "COULD NOT CONFIRM EMERGENCY TERMS" in nr.narrate_world_congress(st)


def test_missing_vote_cost_is_an_error_not_free() -> None:
    lines, ops, _ = _vote(_ballot(p3_4=3), extra="COSTS[2] = nil")
    assert lines[0].startswith("ERR:NO_COST") and ops == []


def test_unknown_voting_restriction_is_refused() -> None:
    lines, ops, _ = _vote(_ballot(), extra="GameInfo.VotingBlockers = {}")
    assert lines[0].startswith("ERR:VOTE_BLOCKED") and "Unknown voting restriction" in lines[0]
    assert ops == []
    # Also when the ballot skips that proposal
    lines, ops, _ = _vote(
        [(1, 2, -1), (3, 4, 1)], extra="GameInfo.VotingBlockers = {}"
    )
    assert "Unknown voting restriction" in lines[0] and ops == []


def test_blocked_direction_is_refused_before_anything_is_sent() -> None:
    lines, ops, _ = _vote(_ballot(p1_0=1), confirm_war=True)
    assert lines[0].startswith("ERR:VOTE_BLOCKED")
    assert ops == []


def test_refuses_unknown_proposal_cost_and_wrong_session() -> None:
    assert _vote([(5, 5, 1)])[0][0].startswith("ERR:NO_PROPOSAL")
    assert _vote(_ballot(p3_4=3), extra="FAVOR = 10")[0][0].startswith("ERR:NOT_ENOUGH_FAVOR")
    assert _vote(_ballot(p3_4=9))[0][0].startswith("ERR:TOO_MANY_VOTES")
    lines, ops, _ = _vote(_ballot(), extra='SEGMENT = "H:TURNSEG_WORLDCONGRESS_1"')
    assert lines[0].startswith("ERR:NOT_SPECIAL_SESSION") and ops == []


NIL_SENDER = (
    "local base = Game.GetWorldCongress\n"
    "Game.GetWorldCongress = function()\n"
    "  local w = base(); local gp = w.GetProposals\n"
    "  w.GetProposals = function(...)\n"
    "    local r = gp(...)\n"
    "    r.Proposals[1002].ProposalsOfType[1].Sender = nil\n"
    "    return r\n"
    "  end\n"
    "  return w\n"
    "end\n"
)


def test_nil_sender_uses_one_key_for_display_and_vote() -> None:
    st = _status(NIL_SENDER)
    aid = next(p for p in st.proposals if p.target_id == 4)
    assert aid.sender_id == -1
    lines, ops, _ = _vote([(1, 2, -1), (1, 0, -1), (aid.sender_id, 4, 1)], extra=NIL_SENDER)
    assert lines[0].startswith("OK:SPECIAL_VOTES")
    # Like the popup, a missing sender goes out as nil, not -1
    sent = next(o for o in ops if o.get("p2") == 4)
    assert "p1" not in sent and sent["votes"] == 1


def test_vote_input_validation() -> None:
    assert lq.normalize_special_votes([{"sender": 3, "target": "4", "votes": -2}]) == [
        (3, 4, -2)
    ]
    for bad in (
        "x",
        [{"sender": 1, "target": 2}],
        [{"sender": 1, "target": 2, "votes": 0}],
        [{"sender": 1, "target": 2, "votes": 1}, {"sender": 1, "target": 2, "votes": 2}],
    ):
        with pytest.raises(ValueError):
            lq.normalize_special_votes(bad)


class FakeConn:
    def __init__(self, vote, state):
        self.vote = vote
        self.state = state
        self.writes: list[str] = []

    async def execute_write(self, lua: str, timeout: float = 5.0):
        self.writes.append(lua)
        return self.state if "WC_SS|" in lua else self.vote

    async def execute_read(self, lua: str, timeout: float = 5.0):
        return ["WC_SEGMENT|special"]


@pytest.fixture
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def _vote_msg(vote, state, **kw):
    gs = GameState(FakeConn(vote, state))  # type: ignore[arg-type]
    return asyncio.run(
        gs.vote_special_session([{"sender": 3, "target": 4, "votes": 3}], **kw)
    )


def test_vote_reports_favor_spent_and_blocker(no_sleep) -> None:
    msg = _vote_msg(["OK:SPECIAL_VOTES|1|18|62|1"], ["WC_SS|44|0||191"])
    assert "spent 18" in msg and "No end-turn blocker remains" in msg


def test_vote_warns_when_session_blocker_stays(no_sleep) -> None:
    msg = _vote_msg(
        ["OK:SPECIAL_VOTES|1|18|62|1"],
        ["WC_SS|62|1|ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION|191|1"],
    )
    assert "WARNING" in msg


def test_vote_warns_even_when_another_blocker_is_first(no_sleep) -> None:
    msg = _vote_msg(
        ["OK:SPECIAL_VOTES|1|18|62|1"],
        ["WC_SS|62|1|ENDTURN_BLOCKING_UNITS|191|1"],
    )
    assert "WARNING" in msg


def test_state_scans_all_blockers_not_just_the_first() -> None:
    lua, lines = _rt("FIRST_UNITS = true")
    lua.execute(lq.build_special_session_state())
    state = lq.parse_special_session_state(lines)
    assert state["blocker"] == "ENDTURN_BLOCKING_UNITS"
    assert state["session_blocked"] is True and state["special"] is True
    lua, lines = _rt("BLOCKED = false")
    lua.execute(lq.build_special_session_state())
    assert lq.parse_special_session_state(lines)["session_blocked"] is False


def test_vote_error_is_returned_as_is(no_sleep) -> None:
    msg = _vote_msg(["ERR:WAR_NOT_CONFIRMED|nope"], [])
    assert msg == "Error: WAR_NOT_CONFIRMED|nope"


# --- end_turn ---------------------------------------------------------------


class FakeStatusGS:
    def __init__(self, status, writes=None):
        self.status = status
        self.conn = self
        self._writes = writes or []
        self.handler_checks = 0

    async def get_world_congress(self):
        return self.status

    async def execute_write(self, lua, timeout=5.0):
        if "__civmcp_wc_handler" in lua:
            self.handler_checks += 1
        return self._writes.pop(0) if self._writes else []


def test_special_session_message_only_while_blocked() -> None:
    st = _status()
    msg = asyncio.run(_special_session_message(FakeStatusGS(st)))  # type: ignore[arg-type]
    assert msg and "vote_special_session" in msg and msg.startswith("Turn paused")
    st.session_blocked = False
    assert asyncio.run(_special_session_message(FakeStatusGS(st))) is None  # type: ignore[arg-type]


def test_gate_returns_agenda_for_open_special_session() -> None:
    msg = asyncio.run(_world_congress_gate(FakeStatusGS(_status())))  # type: ignore[arg-type]
    assert msg and "SPECIAL SESSION" in msg


def test_gate_opens_once_special_votes_are_in() -> None:
    st = _status()
    st.session_blocked = False
    assert asyncio.run(_world_congress_gate(FakeStatusGS(st))) is None  # type: ignore[arg-type]


def test_gate_ignores_zero_resolution_session() -> None:
    st = lq.WorldCongressStatus(
        is_in_session=True,
        turns_until_next=0,
        favor=44,
        max_votes=5,
        favor_costs=[],
        resolutions=[],
        proposals=[],
    )
    assert asyncio.run(_world_congress_gate(FakeStatusGS(st))) is None  # type: ignore[arg-type]


# --- first blocker ----------------------------------------------------------


def test_first_blocker_lua_and_hint() -> None:
    lua, lines = _rt()
    lua.execute(lq.build_first_end_turn_blocker())
    assert lq.parse_first_end_turn_blocker(lines) == "ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION"
    lua, lines = _rt("BLOCKED = false")
    lua.execute(lq.build_first_end_turn_blocker())
    assert lq.parse_first_end_turn_blocker(lines) is None

    gs = FakeStatusGS(None, writes=[["FIRST_BLOCKER|ENDTURN_BLOCKING_UNITS"]])
    hint = asyncio.run(_first_blocker_hint(gs))  # type: ignore[arg-type]
    assert "Units" in hint and "skip" in hint.lower()
    assert asyncio.run(_first_blocker_hint(FakeStatusGS(None, writes=[["FIRST_BLOCKER|"]]))) == ""  # type: ignore[arg-type]


# --- regular-session gate ---------------------------------------------------


def _regular(**kw) -> lq.WorldCongressStatus:
    res = lq.CongressResolution(
        resolution_type="WC_RES_X",
        resolution_hash=111,
        name="X",
        target_kind="PLAYER",
        effect_a="",
        effect_b="",
        possible_targets=[],
        is_passed=kw.pop("is_passed", False),
    )
    base = dict(
        is_in_session=True,
        turns_until_next=0,
        favor=50,
        max_votes=5,
        favor_costs=[],
        resolutions=[res],
        proposals=[],
    )
    base.update(kw)
    return lq.WorldCongressStatus(**base)  # type: ignore[arg-type]


def test_gate_history_only_rows_do_not_prompt_in_an_open_session() -> None:
    gs = FakeStatusGS(_regular(is_passed=True))
    assert asyncio.run(_world_congress_gate(gs)) is None  # type: ignore[arg-type]
    assert gs._writes == [] and gs.handler_checks == 0


def test_gate_open_session_without_live_rows_is_left_to_the_blocker() -> None:
    # The blocker loop (not this gate) holds the turn while the blocker is up
    gs = FakeStatusGS(_regular(is_passed=True, session_blocked=True))
    assert asyncio.run(_world_congress_gate(gs)) is None  # type: ignore[arg-type]


def test_gate_live_rows_need_a_handler() -> None:
    gs = FakeStatusGS(_regular(), writes=[["NO_HANDLER"]])
    msg = asyncio.run(_world_congress_gate(gs))  # type: ignore[arg-type]
    assert msg and "queue_wc_votes" in msg


def test_gate_before_the_session_opens_still_needs_a_handler() -> None:
    gs = FakeStatusGS(
        _regular(is_in_session=False, is_passed=True), writes=[["NO_HANDLER"]]
    )
    assert asyncio.run(_world_congress_gate(gs)) is not None  # type: ignore[arg-type]
    gs = FakeStatusGS(_regular(is_in_session=False, turns_until_next=3, is_passed=True))
    assert asyncio.run(_world_congress_gate(gs)) is None  # type: ignore[arg-type]


# --- polling for a late special session -------------------------------------


class PollGS:
    def __init__(self, segments, status):
        self.conn = self
        self.segments = list(segments)
        self.status = status
        self.reads = 0
        self.confirms = 0
        self.fail_confirms = 0

    async def execute_read(self, lua, timeout=5.0):
        self.reads += 1
        seg = self.segments.pop(0) if len(self.segments) > 1 else self.segments[0]
        return [f"WC_SEGMENT|{seg}"]

    async def get_world_congress(self):
        self.confirms += 1
        if self.fail_confirms:
            self.fail_confirms -= 1
            raise RuntimeError("transient")
        return self.status


def test_poll_keeps_probing_until_the_session_shows_up() -> None:
    gs = PollGS(["other", "other", "special"], _status())
    st: dict[str, float] = {}
    assert asyncio.run(_poll_special_session(gs, st, 10)) is None  # type: ignore[arg-type]
    assert asyncio.run(_poll_special_session(gs, st, 55)) is None  # type: ignore[arg-type]
    assert gs.confirms == 0
    msg = asyncio.run(_poll_special_session(gs, st, 70))  # type: ignore[arg-type]
    assert msg and "vote_special_session" in msg


def test_poll_without_segment_support_confirms_every_interval_after_45s() -> None:
    gs = PollGS(["unknown"], lq.WorldCongressStatus(False, 5, 0, 5, [], [], []))
    st: dict[str, float] = {}
    for waited in (10, 30, 45, 50, 60, 75):
        assert asyncio.run(_poll_special_session(gs, st, waited)) is None  # type: ignore[arg-type]
    assert gs.confirms == 3  # 45, 60, 75


def test_poll_retries_after_a_transient_failure() -> None:
    gs = PollGS(["special"], _status())
    gs.fail_confirms = 1
    st: dict[str, float] = {}
    assert asyncio.run(_poll_special_session(gs, st, 60)) is None  # type: ignore[arg-type]
    assert asyncio.run(_poll_special_session(gs, st, 65)) is None  # type: ignore[arg-type]  # inside interval
    assert asyncio.run(_poll_special_session(gs, st, 76)) is not None  # type: ignore[arg-type]


# --- second review round ----------------------------------------------------

NO_TYPES = (
    "local base = Game.GetWorldCongress\n"
    "Game.GetWorldCongress = function()\n"
    "  local w = base(); local gp = w.GetProposals\n"
    "  w.GetProposals = function(...)\n"
    "    local r = gp(...)\n"
    "    for _, cat in pairs(r.Proposals) do for _, p in ipairs(cat.ProposalsOfType) do\n"
    "      p.TypeName = nil; p.EmergencyType = nil end end\n"
    "    return r\n"
    "  end\n"
    "  return w\n"
    "end\n"
)


def test_special_session_proposal_without_type_fields_is_unknown_not_safe() -> None:
    lines, ops, _ = _vote(_ballot(), extra=NO_TYPES)
    assert lines[0].startswith("ERR:WAR_NOT_CONFIRMED") and ops == []
    lines, _, _ = _vote(_ballot(), confirm_war=True, extra=NO_TYPES)
    assert lines[0].startswith("OK:SPECIAL_VOTES")
    st = _status(NO_TYPES)
    assert all(p.hostile_unknown for p in st.proposals)


DUP = (
    "local base = Game.GetWorldCongress\n"
    "Game.GetWorldCongress = function()\n"
    "  local w = base(); local gp = w.GetProposals\n"
    "  w.GetProposals = function(...)\n"
    "    local r = gp(...)\n"
    "    table.insert(r.Proposals[1002].ProposalsOfType,\n"
    "      {TypeName = 'WC_EMERGENCY_REQUEST_AID', Name = 'Aid2', Sender = 3, Target = 4, EmergencyType = 8})\n"
    "    return r\n"
    "  end\n"
    "  return w\n"
    "end\n"
)


def test_duplicate_sender_target_is_ambiguous() -> None:
    lines, ops, actions = _vote(_ballot(), extra=DUP)
    assert lines[0].startswith("ERR:AMBIGUOUS_PROPOSALS")
    assert "sender=3 target=4 (Aid) + sender=3 target=4 (Aid2)" in lines[0]
    assert ops == [] and actions == []


CAT_COST = (
    "local base = Game.GetWorldCongress\n"
    "Game.GetWorldCongress = function()\n"
    "  local w = base(); local gp = w.GetProposals\n"
    "  w.GetProposals = function(...)\n"
    "    local r = gp(...)\n"
    "    r.Proposals[1002].FavorCost = {MaxVotes = 3, [0] = 0, [1] = 40, [2] = 70}\n"
    "    return r\n"
    "  end\n"
    "  return w\n"
    "end\n"
)


def test_category_favor_cost_overrides_the_session_table() -> None:
    # The session table prices 3 votes at 18; the category table says 70
    lines, ops, _ = _vote(_ballot(p3_4=3), extra=CAT_COST)
    assert lines[0].startswith("ERR:NOT_ENOUGH_FAVOR") and "70" in lines[0] and ops == []
    lines, _, _ = _vote(_ballot(p3_4=3), extra=CAT_COST + "FAVOR = 100")
    assert lines[0] == "OK:SPECIAL_VOTES|3|70|100|1"
    # The category MaxVotes applies too
    assert _vote(_ballot(p3_4=4), extra=CAT_COST + "FAVOR = 100")[0][0].startswith(
        "ERR:TOO_MANY_VOTES"
    )
    # Other categories still use the session table
    lines, _, _ = _vote(_ballot(p1_2=-3), extra=CAT_COST)
    assert lines[0] == "OK:SPECIAL_VOTES|3|18|62|1"


def test_non_table_category_cost_is_refused() -> None:
    bad = CAT_COST.replace("{MaxVotes = 3, [0] = 0, [1] = 40, [2] = 70}", "70")
    assert _vote(_ballot(), extra=bad)[0][0].startswith("ERR:NO_COST")


NO_AGENDA = (
    "local base = Game.GetWorldCongress\n"
    "Game.GetWorldCongress = function()\n"
    "  local w = base()\n"
    "  w.GetProposals = function() %s end\n"
    "  return w\n"
    "end\n"
)


@pytest.mark.parametrize("body", ["return nil", "error('boom')", "return {}"])
def test_missing_agenda_is_refused_not_an_empty_ballot(body) -> None:
    lines, ops, actions = _vote([], extra=NO_AGENDA % body)
    assert lines[0].startswith("ERR:NO_AGENDA")
    assert ops == [] and actions == []


def test_numeric_zero_is_new_means_history() -> None:
    zero = (
        "local base = Game.GetWorldCongress\n"
        "Game.GetWorldCongress = function()\n"
        "  local w = base(); local gr = w.GetResolutions\n"
        "  w.GetResolutions = function(...)\n"
        "    local r = gr(...); r[1].IsNew = 0; return r\n"
        "  end\n"
        "  return w\n"
        "end\n"
    )
    assert [r.is_passed for r in _status(zero).resolutions] == [True]


def test_state_falls_back_to_first_blocker_when_the_scan_throws() -> None:
    boom = "NotificationManager.GetList = function() error('scan') end"
    lua, lines = _rt(boom)
    lua.execute(lq.build_special_session_state())
    state = lq.parse_special_session_state(lines)
    assert state["scan_failed"] is True and state["session_blocked"] is True
    lua, lines = _rt(boom + "; FIRST_UNITS = true")
    lua.execute(lq.build_special_session_state())
    state = lq.parse_special_session_state(lines)
    assert state["scan_failed"] is True and state["session_blocked"] is False
    lua, lines = _rt()
    lua.execute(lq.build_special_session_state())
    assert lq.parse_special_session_state(lines)["scan_failed"] is False


def test_readback_warns_when_the_scan_failed(no_sleep) -> None:
    msg = _vote_msg(
        ["OK:SPECIAL_VOTES|1|18|62|1"],
        ["WC_SS|44|1||191|0|1"],
    )
    assert "blocker scan failed" in msg


# --- third review round -----------------------------------------------------

COUNT_THEN_THROW = (
    "CALLS = 0\n"
    "local base = Game.GetWorldCongress\n"
    "Game.GetWorldCongress = function()\n"
    "  local w = base(); local gp = w.GetProposals\n"
    "  w.GetProposals = function(...)\n"
    "    CALLS = CALLS + 1\n"
    "    if CALLS > 1 then error('later read failed') end\n"
    "    return gp(...)\n"
    "  end\n"
    "  return w\n"
    "end\n"
)


def test_vote_reads_the_agenda_once() -> None:
    lua, lines = _rt(COUNT_THEN_THROW)
    lua.execute(lq.build_special_session_vote(_ballot(), False, True))
    assert lines[0].startswith("OK:SPECIAL_VOTES|3|")
    assert lua.eval("CALLS") == 1


def test_vote_never_submits_an_empty_ballot_after_a_late_read_failure() -> None:
    # A first read that succeeds and later reads that throw must not turn a
    # full ballot into an empty submit; the snapshot is reused for every step.
    lua, lines = _rt(COUNT_THEN_THROW)
    lua.execute(lq.build_special_session_vote([], False, True))
    assert lines[0].startswith("ERR:MISSING_VOTES")
    assert lua.eval("CALLS") == 1
    assert len(lua.eval("OPS")) == 0 and len(lua.eval("ACTIONS")) == 0


def _with_disabled_twin(front: bool) -> str:
    where = "table.insert(l, 1, d)" if front else "table.insert(l, d)"
    return (
        "local base = Game.GetWorldCongress\n"
        "Game.GetWorldCongress = function()\n"
        "  local w = base(); local gp = w.GetProposals\n"
        "  w.GetProposals = function(...)\n"
        "    local r = gp(...)\n"
        "    local l = r.Proposals[1002].ProposalsOfType\n"
        "    local d = {TypeName = 'WC_EMERGENCY_REQUEST_AID', Name = 'Dead', Sender = 3,\n"
        "               Target = 4, EmergencyType = 8, Disabled = true}\n"
        f"    {where}\n"
        "    return r\n"
        "  end\n"
        "  return w\n"
        "end\n"
    )


@pytest.mark.parametrize("front", [True, False])
def test_disabled_duplicate_does_not_shadow_the_eligible_proposal(front) -> None:
    extra = _with_disabled_twin(front)
    lines, ops, _ = _vote(_ballot(p3_4=2), extra=extra)
    assert lines[0].startswith("OK:SPECIAL_VOTES"), lines[0]
    assert {"op": "DVOTE", "p1": 3, "p2": 4, "votes": 2} in ops


def test_vote_on_a_disabled_only_proposal_says_so() -> None:
    only_disabled = (
        "local base = Game.GetWorldCongress\n"
        "Game.GetWorldCongress = function()\n"
        "  local w = base(); local gp = w.GetProposals\n"
        "  w.GetProposals = function(...)\n"
        "    local r = gp(...)\n"
        "    r.Proposals[1002].ProposalsOfType[1].Disabled = true\n"
        "    return r\n"
        "  end\n"
        "  return w\n"
        "end\n"
    )
    lines, ops, _ = _vote([(1, 2, -1), (1, 0, -1), (3, 4, 1)], extra=only_disabled)
    assert lines[0].startswith("ERR:VOTE_BLOCKED") and "disabled" in lines[0]
    assert ops == []


def test_agenda_query_survives_a_throwing_get_proposals() -> None:
    st = _status(
        "local base = Game.GetWorldCongress\n"
        "Game.GetWorldCongress = function()\n"
        "  local w = base()\n"
        "  w.GetProposals = function() error('boom') end\n"
        "  return w\n"
        "end\n"
    )
    assert st.special_session and st.proposals == []
