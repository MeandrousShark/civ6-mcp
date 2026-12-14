"""The trade-session Lua builders, run under lupa against a fake game."""

from __future__ import annotations

import pytest

import civ_mcp.lua as lq

FAKE_ENV = r"""
local me = 0
Game = {GetLocalPlayer = function() return me end, GetCurrentGameTurn = function() return 70 end}
CALLS = {}
local function note(name, ...) CALLS[#CALLS + 1] = {name, ...} end
SESSION = CFG_SESSION   -- open session id with player 3, or nil
HANDLERS = {}
Events = {DiplomacyStatement = {
    Add = function(h) HANDLERS[#HANDLERS + 1] = h end,
    Remove = function(h)
        for i, x in ipairs(HANDLERS) do if x == h then table.remove(HANDLERS, i) break end end
    end,
}}
if CFG_NO_EVENTS then Events = {} end
Players = {}
for i = 0, 62 do
    local alive = i <= 7
    Players[i] = {
        IsAlive = function() return alive end,
        GetDiplomacy = function() return {
            HasMet = function() return true end,
            IsAtWarWith = function() return false end,
            HasOpenBordersFrom = function() return CFG_OB or false end,
        } end,
        GetTreasury = function() return {
            GetGoldBalance = function() return 500 end,
            GetGoldYield = function() return 40 end,
            GetTotalMaintenance = function() return 10 end,
        } end,
        GetFavor = function() return 45 end,
        GetResources = function() return {GetResourceAmount = function() return 2 end} end,
    }
end
PlayerConfigurations = setmetatable({}, {__index = function()
    return {GetCivilizationShortDescription = function() return "Egypt" end}
end})
Locale = {Lookup = function(s) return s end}
DealDirection = {OUTGOING = 1, INCOMING = 2}
DealItemTypes = {GOLD = 1, RESOURCES = 2, AGREEMENTS = 3, FAVOR = 4, CITIES = 5, GREATWORK = 6}
DealAgreementTypes = {OPEN_BORDERS = 11, JOINT_WAR = 12}
DealProposalAction = {PENDING = 0, PROPOSED = 1, ACCEPTED = 2, REJECTED = 3, ADJUSTED = 4,
    EQUALIZE = 5, INSPECT = 6, EQUALIZE_FAILED = 7}
DiplomacyResponseTypes = {INITIAL = 0, ACKNOWLEDGE = 1, POSITIVE = 2, NEGATIVE = 3}
GameInfo = {
    Resources = {RESOURCE_WINE = {Index = 4, Name = "Wine", ResourceType = "RESOURCE_WINE"}},
    DiplomaticActions = {DIPLOACTION_OPEN_BORDERS = {Duration = CFG_ROW_TURNS}},
}
GameInfo.Resources[4] = GameInfo.Resources.RESOURCE_WINE
local function newItem(kind)
    local it = {kind = kind}
    it.SetAmount = function(_, v) it.amount = v end
    it.SetDuration = function(_, v) it.duration = v; note("SetDuration", kind, v) end
    it.SetSubType = function(_, v) it.sub = v end
    it.SetValueType = function(_, v) it.value = v end
    it.GetFromPlayerID = function() return it.from end
    it.GetType = function() return it.kind end
    it.GetAmount = function() return it.amount or 0 end
    it.GetDuration = function() return it.duration or 0 end
    it.GetSubType = function() return it.sub or -1 end
    it.GetValueTypeID = function() return it.value or -1 end
    it.GetValueType = function() return it.value or -1 end
    it.GetSubTypeID = function() return it.sub or -1 end
    return it
end
ITEMS = {}
OUT = {
    AddItemOfType = function(_, kind, from)
        local it = newItem(kind); it.from = from; ITEMS[#ITEMS + 1] = it; return it
    end,
    GetItemCount = function() return #ITEMS end,
    Items = function()
        local i = 0
        return function() i = i + 1; return ITEMS[i] end
    end,
}
INCOMING_ITEMS = CFG_INCOMING or {}
IN = {
    GetItemCount = function() return #INCOMING_ITEMS end,
    Items = function()
        local i = 0
        return function() i = i + 1; return INCOMING_ITEMS[i] end
    end,
}
DealManager = {
    HasPendingDeal = function() return false end,
    AreWorkingDealsEqual = function() return not CFG_NOT_EQUAL end,
    ClearWorkingDeal = function() note("Clear") end,
    GetWorkingDeal = function(dir) if dir == DealDirection.OUTGOING then return OUT end return IN end,
    SendWorkingDeal = function(action) note("Send", action) end,
    GetPossibleDealItems = function()
        if CFG_POSSIBLE then return CFG_POSSIBLE end
        error("no possible items")
    end,
}
DiplomacyManager = {
    FindOpenSessionID = function(a, other)
        if other == 3 and SESSION then return SESSION end
        return -1
    end,
    RequestSession = function(a, other, kind) note("Request", other, kind) end,
    CloseSession = function(sid) note("Close", sid) end,
    AddResponse = function(sid, p, r) note("Respond", sid, r) end,
    GetKeyName = function(k) return k end,
    GetSessionInfo = function(sid)
        if CFG_INFO_ERR then error("no info") end
        return {FromPlayer = CFG_FROM_ or 0}
    end,
    HasQueuedSession = function()
        if CFG_QUEUE_ERR then error("nope") end
        if CFG_QUEUE_RAW ~= nil then return CFG_QUEUE_RAW end
        return CFG_QUEUED or false
    end,
}
"""


def _rt(**cfg):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    for k, v in cfg.items():
        lua.execute(f"CFG_{k.upper()} = {v}")
    lua.execute(FAKE_ENV)
    return lua, lines


def _calls(lua) -> list[str]:
    return [
        "|".join(str(x) for x in lua.eval("CALLS[%d]" % i).values())
        for i in range(1, lua.eval("#CALLS") + 1)
    ]


OB = [{"type": "AGREEMENT", "subtype": "OPEN_BORDERS"}]


def _durations(lua) -> list[int]:
    return [int(c.split("|")[2]) for c in _calls(lua) if c.startswith("SetDuration|3")]


def test_agreement_duration_comes_from_the_possible_item_entry():
    lua, lines = _rt(session=9, possible="{{SubType = 11, Duration = 25}}")
    lua.execute(lq.build_propose_trade(3, OB, OB))
    assert _durations(lua) == [25, 25]
    assert any(l.startswith("SENT|") for l in lines)


def test_agreement_duration_falls_back_to_the_action_row_then_30():
    lua, _ = _rt(session=9, row_turns=20)
    lua.execute(lq.build_propose_trade(3, OB, []))
    assert _durations(lua) == [20]

    lua, _ = _rt(session=9)
    lua.execute(lq.build_propose_trade(3, OB, []))
    assert _durations(lua) == [30]


def test_explicit_agreement_duration_wins():
    lua, _ = _rt(session=9, possible="{{SubType = 11, Duration = 25}}")
    lua.execute(lq.build_propose_trade(3, [{**OB[0], "duration": 10}], []))
    assert _durations(lua) == [10]


def test_deal_chunk_needs_an_open_session_and_sends_once():
    lua, lines = _rt()
    lua.execute(lq.build_propose_trade(3, OB, OB))
    assert any(l.startswith("ERR:NO_SESSION") for l in lines)
    assert not any(c.startswith("Send") for c in _calls(lua))

    lua, lines = _rt(session=9)
    lua.execute(lq.build_test_trade(3, [{"type": "GOLD", "amount": 10}], OB))
    sends = [c for c in _calls(lua) if c.startswith("Send")]
    assert sends == ["Send|5"]
    assert "SENT|5|0" in lines
    assert "PROPOSED_ITEMS" in lines
    assert not any(c.startswith("Close") for c in _calls(lua))


def test_propose_chunk_prints_the_state_snapshot_before_sending():
    lua, lines = _rt(session=9)
    items = [{"type": "RESOURCE", "name": "RESOURCE_WINE", "amount": 1}]
    lua.execute(lq.build_propose_trade(3, items, []))
    assert "SNAP|500|30.0|45|0" in lines
    assert "SNAPRES|RESOURCE_WINE|2" in lines
    assert lines.index("SNAP|500|30.0|45|0") < lines.index("SENT|1|0")


def test_prepare_installs_recorder_closes_stale_and_does_not_request():
    lua, lines = _rt(session=9)
    lua.execute(lq.build_trade_prepare(3))
    assert "REC|1" in lines and "STALE|9" in lines
    calls = _calls(lua)
    assert "Close|9" in calls
    assert not any(c.startswith("Request") for c in calls)


def test_prepare_reports_the_lua_state_generation():
    lua, lines = _rt()
    lua.execute(lq.build_trade_prepare(3))
    gen = next(l for l in lines if l.startswith("GEN|")).split("|")[1]
    assert gen and gen != "nil"
    lines.clear()
    lua.execute(lq.build_diplo_queue_check())
    assert lq.parse_diplo_queue_check(lines).gen == gen


def test_prepare_never_closes_a_session_the_ai_started():
    lua, lines = _rt(session=9, from_=3)
    lua.execute(lq.build_trade_prepare(3))
    assert any(l.startswith("ERR:AI_SESSION") for l in lines)
    assert not any(c.startswith("Close") for c in _calls(lua))

    lua, lines = _rt(session=9, info_err="true")
    lua.execute(lq.build_trade_prepare(3))
    assert any(l.startswith("ERR:AI_SESSION") for l in lines)
    assert not any(c.startswith("Close") for c in _calls(lua))


def test_close_own_session_skips_an_ai_session():
    lua, lines = _rt(session=9, from_=3)
    lua.execute(lq.build_close_own_session(3))
    assert "NOT_OWN_SESSION|9" in lines
    assert not any(c.startswith("Close") for c in _calls(lua))
    lua, lines = _rt(session=9)
    lua.execute(lq.build_close_own_session(3))
    assert "OK:SESSION_CLOSED" in lines and "Close|9" in _calls(lua)


def test_prepare_without_events_reports_no_recorder():
    lua, lines = _rt(no_events="true")
    lua.execute(lq.build_trade_prepare(3))
    assert "REC|0" in lines


def test_request_session_is_alone_and_refuses_an_open_session():
    lua, lines = _rt()
    lua.execute(lq.build_trade_request_session(3))
    assert _calls(lua) == ["Request|3|MAKE_DEAL"]

    lua, lines = _rt(session=9)
    lua.execute(lq.build_trade_request_session(3))
    assert _calls(lua) == []
    assert any(l.startswith("ERR:SESSION_EXISTS") for l in lines)


def test_recorder_feeds_the_events_poll():
    lua, lines = _rt(session=9)
    lua.execute(lq.build_trade_prepare(3))
    handler = lua.eval("HANDLERS[1]")
    ack = lua.eval(
        "{SessionID = 9, StatementType = 'MAKE_DEAL', StatementSubType = 'NONE', "
        "DealAction = 0, RespondingToDealAction = 0, ResponseType = 1}"
    )
    other = lua.eval(
        "{SessionID = 4, StatementType = 'MAKE_DEAL', StatementSubType = 'NONE', "
        "DealAction = 0, RespondingToDealAction = 0, ResponseType = 1}"
    )
    handler(3, 0, ack)
    handler(5, 6, other)  # not ours
    lines.clear()
    lua.execute(lq.build_trade_events(3, 0))
    poll = lq.parse_trade_events(lines)
    assert poll.recorder and poll.session_open
    assert [(e.frm, e.to, e.statement, e.rtype) for e in poll.events] == [
        (3, 0, "MAKE_DEAL", "ACKNOWLEDGE")
    ]
    assert poll.seq == 1
    lines.clear()
    lua.execute(lq.build_trade_events(3, 1))
    assert lq.parse_trade_events(lines).events == []


def test_recorder_is_installed_once():
    lua, _ = _rt()
    lua.execute(lq.build_trade_prepare(3))
    lua.execute(lq.build_trade_prepare(3))
    assert lua.eval("#HANDLERS") == 1


_GOLD_KEYS = ["THEM|GOLD|5||0"]


def test_accept_sends_the_incoming_deal_and_lists_terms():
    incoming = (
        "{{GetFromPlayerID = function() return 0 end, GetType = function() return 1 end,"
        " GetSubType = function() return 0 end, GetAmount = function() return 10 end,"
        " GetDuration = function() return 0 end},"
        "{GetFromPlayerID = function() return 3 end, GetType = function() return 4 end,"
        " GetSubType = function() return 0 end, GetAmount = function() return 5 end,"
        " GetDuration = function() return 0 end}}"
    )
    lua, lines = _rt(session=9, incoming=incoming)
    lua.execute(lq.build_trade_accept(3, None, ["US|GOLD|10||0", "THEM|FAVOR|5||0"]))
    assert "WEGIVE|10 gold" in lines
    assert "THEYGIVE|5 Diplomatic Favor" in lines
    assert any(l.startswith("ACCEPT_SENT|") for l in lines)
    assert [c for c in _calls(lua) if c.startswith("Send")] == ["Send|2"]


def test_accept_with_nothing_incoming_sends_nothing():
    lua, lines = _rt(session=9)
    lua.execute(lq.build_trade_accept(3, None, _GOLD_KEYS))
    assert "NO_INCOMING" in lines
    assert not any(c.startswith("Send") for c in _calls(lua))


def test_counter_reports_rejected_when_nothing_came_back():
    lua, lines = _rt(session=9)
    lua.execute(lq.build_trade_counter(3))
    assert lines[:2] == ["AI_COUNTER", "REJECTED"]


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [
        ({"queued": "true"}, "DQ|0|70|1|0|nil"),
        ({}, "DQ|0|70|0|0|nil"),
        ({"queue_err": "true"}, "DQ|0|70|?|0|nil"),
        ({"queued": "true", "session": 9}, "DQ|0|70|1|1|nil"),
    ],
)
def test_queue_check_line(cfg, expected):
    lua, lines = _rt(**cfg)
    lua.execute(lq.build_diplo_queue_check())
    assert expected in lines
    check = lq.parse_diplo_queue_check(lines)
    assert check is not None and check.turn == 70


def test_close_helper_sends_one_negative_and_one_close():
    lua, _ = _rt(session=9)
    lua.execute(lq.build_respond_to_deal(3, False))
    calls = _calls(lua)
    assert [c for c in calls if c.startswith("Respond")] == ["Respond|9|NEGATIVE"]
    assert [c for c in calls if c.startswith("Close")] == ["Close|9"]


_DEAL = [{"type": "GOLD", "amount": 10}]
_GOLD_IN = (
    "{{kind = 1, from = 3, amount = 5, GetFromPlayerID = function() return 3 end,"
    " GetType = function() return 1 end, GetAmount = function() return 5 end,"
    " GetDuration = function() return 0 end, GetSubType = function() return -1 end,"
    " GetValueType = function() return -1 end}}"
)


def test_send_chunk_does_not_touch_a_replaced_session():
    lua, lines = _rt(session=9)
    lua.execute(lq.build_propose_trade(3, _DEAL, _DEAL, session_id=5))
    assert any(l.startswith("ERR:SESSION_CHANGED") for l in lines)
    assert not any(c.startswith(("Send", "Close")) for c in _calls(lua))
    lua, lines = _rt(session=9)
    lua.execute(lq.build_test_trade(3, _DEAL, _DEAL, session_id=5))
    assert any(l.startswith("ERR:SESSION_CHANGED") for l in lines)
    assert not any(c.startswith(("Send", "Close")) for c in _calls(lua))
    lua, lines = _rt(session=9)
    lua.execute(lq.build_propose_trade(3, _DEAL, _DEAL, session_id=9))
    assert any(l.startswith("SENT|") for l in lines)


def test_accept_chunk_does_not_accept_a_replaced_sessions_offer():
    gold = _GOLD_IN
    lua, lines = _rt(session=9, incoming=gold)
    lua.execute(lq.build_trade_accept(3, 5, _GOLD_KEYS))
    assert "SESSION_CHANGED|9" in lines
    assert not any(c.startswith("Send") for c in _calls(lua))
    lua, lines = _rt(session=9, incoming=gold)
    lua.execute(lq.build_trade_accept(3, 9, _GOLD_KEYS))
    assert any(l.startswith("ACCEPT_SENT|") for l in lines)
    assert "AITEM|THEM|GOLD|5|0|" in lines
    assert any(l.startswith("SNAP|") for l in lines)
    assert any(c.startswith("Send") for c in _calls(lua))


def test_close_own_session_skips_a_session_with_another_id():
    lua, lines = _rt(session=9)
    lua.execute(lq.build_close_own_session(3, session_id=5))
    assert "NOT_OWN_SESSION|9" in lines
    assert not any(c.startswith("Close") for c in _calls(lua))
    lua, lines = _rt(session=9)
    lua.execute(lq.build_close_own_session(3, session_id=9))
    assert "Close|9" in _calls(lua)


def test_send_and_accept_refuse_a_matching_id_not_started_by_us():
    for from_ in (3, None):
        cfg = {"session": 9, "incoming": _GOLD_IN}
        cfg.update({"from_": from_} if from_ is not None else {"info_err": "true"})
        lua, lines = _rt(**cfg)
        lua.execute(lq.build_propose_trade(3, _DEAL, _DEAL, session_id=9))
        assert any(l.startswith("ERR:SESSION_CHANGED") for l in lines)
        lua, lines = _rt(**cfg)
        lua.execute(lq.build_trade_accept(3, 9, _GOLD_KEYS))
        assert "SESSION_CHANGED|9" in lines
        assert not any(c.startswith(("Send", "Close")) for c in _calls(lua))


def test_queue_check_needs_a_boolean_from_has_queued_session():
    for raw, want in (("0", "?"), ("1", "?"), ('"yes"', "?"), ("true", "1"), ("false", "0")):
        lua, lines = _rt(queue_raw=raw)
        lua.execute(lq.build_diplo_queue_check())
        assert lq.parse_diplo_queue_check(lines).queued == {"?": None, "1": True, "0": False}[want]
