"""Trade calls must leave no diplomacy session or working deal behind.

Live (T134-T140): after test/rejected trades the next AI turn hung with our
MAKE_DEAL session still open. Every trade path now verifies the session is
gone and clears the working deal, and end_turn closes sessions we started.
"""

from __future__ import annotations

import asyncio

import pytest
from trade_fakes import PROPOSED, TradeConn, response_event

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState
from civ_mcp.server import _parse_trade_resources

_DEAL = [{"type": "GOLD", "amount": 10}]

FAKE_ENV = r"""
local me = 0
Game = {GetLocalPlayer = function() return me end}
Players = {}
for i = 0, 62 do
    local alive = i <= 7
    Players[i] = {
        IsAlive = function() return alive end,
        GetDiplomacy = function() return {
            HasMet = function() return true end,
            IsAtWarWith = function() return false end,
        } end,
    }
end
PlayerConfigurations = setmetatable({}, {__index = function()
    return {GetCivilizationShortDescription = function() return "CIV" end}
end})
Locale = {Lookup = function(s) return s end}
DealDirection = {OUTGOING = 1, INCOMING = 2}
CLEARED = 0
SESSIONS = {}   -- [other] = {sid, from}
CLOSED = {}
DiplomacyManager = {
    FindOpenSessionID = function(a, other)
        if CFG_LOST_CLOSE and CFG_LOST_CLOSE[other] then return 5 end
        local s = SESSIONS[other]
        return s and s.sid or -1
    end,
    GetSessionInfo = function(sid)
        if CFG_INFO_ERR then error("no info") end
        for _, s in pairs(SESSIONS) do if s.sid == sid then return {FromPlayer = s.from} end end
        error("no session")
    end,
    CloseSession = function(sid)
        for k, s in pairs(SESSIONS) do
            if s.sid == sid then CLOSED[#CLOSED + 1] = k; SESSIONS[k] = nil end
        end
    end,
    RequestSession = function(a, other, kind) SESSIONS[other] = {sid = 9, from = a} end,
}
DealManager = {
    ClearWorkingDeal = function() CLEARED = CLEARED + 1 end,
    GetWorkingDeal = function() return nil end,
    HasPendingDeal = function() return false end,
}
"""


def _rt(**cfg):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE_ENV)
    if cfg.get("lost_close"):
        lua.execute("CFG_LOST_CLOSE = {[%d] = true}" % cfg["lost_close"])
    if cfg.get("info_err"):
        lua.execute("CFG_INFO_ERR = true")
    return lua, lines


def test_close_own_sessions_leaves_ai_started_ones():
    lua, lines = _rt()
    lua.execute("SESSIONS[2] = {sid = 11, from = 0} SESSIONS[3] = {sid = 12, from = 3}")
    lua.execute(lq.build_close_own_sessions())
    assert "OWN_SESSION|2|11" in lines
    assert not any("|3|" in l for l in lines if l.startswith("OWN_SESSION"))
    assert lua.eval("SESSIONS[3] ~= nil") and lua.eval("SESSIONS[2] == nil")


def test_close_own_sessions_ignores_unreadable_initiator():
    lua, lines = _rt(info_err=True)
    lua.execute("SESSIONS[2] = {sid = 11, from = 0}")
    lua.execute(lq.build_close_own_sessions())
    assert not any(l.startswith("OWN_SESSION") for l in lines)
    assert lua.eval("SESSIONS[2] ~= nil")


def test_clear_trade_deal_only_when_session_gone():
    lua, lines = _rt()
    lua.execute(lq.build_clear_trade_deal(2))
    assert "TRADE_CLEANED|CLOSED" in lines
    assert lua.eval("CLEARED") == 1

    lua, lines = _rt()
    lua.execute("SESSIONS[2] = {sid = 11, from = 2}")
    lua.execute(lq.build_clear_trade_deal(2))
    assert "TRADE_CLEANED|OPEN" in lines
    assert lua.eval("CLEARED") == 0


def test_missing_working_deal_reports_the_open_session_and_leaves_closing_to_python():
    # Lua no longer closes here: a reply may be queued for this session, and
    # only the Python wrap-up (which checks the log first) may close it.
    lua, lines = _rt()
    lua.execute("SESSIONS[2] = {sid = 11, from = 0}")
    lua.execute(lq.build_test_trade(2, _DEAL, _DEAL))
    assert any(l.startswith("ERR:NO_DEAL_OBJECT") for l in lines)
    assert "NO_DEAL_OBJECT_SESSION_OPEN|11" in lines
    assert lua.eval("SESSIONS[2] ~= nil")


# ---------------------------------------------------------------------------
# Python flow
# ---------------------------------------------------------------------------


@pytest.fixture
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def _rejected_conn(**kw):
    conn = TradeConn()
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    for k, v in kw.items():
        setattr(conn, k, v)
    return conn


def _equalize_conn(**kw):
    conn = TradeConn()
    conn.response = [response_event("EQUALIZE_FAILED")]
    for k, v in kw.items():
        setattr(conn, k, v)
    return conn


def test_rejected_send_verifies_session_clears_deal_and_closes_view(no_sleep):
    conn = _rejected_conn()
    gs = GameState(conn)  # type: ignore[arg-type]
    out = asyncio.run(gs.propose_trade(3, _DEAL, _DEAL))
    assert out.startswith("REJECTED|")
    assert "WARNING" not in out
    assert conn.clears == 1
    assert conn.state_calls == 1


def test_test_trade_recloses_lost_close_before_clearing(no_sleep):
    # The session never closes after the probe: warning, no clear, no view close.
    conn = _equalize_conn(open_polls_after_send=99)
    gs = GameState(conn)  # type: ignore[arg-type]
    out = asyncio.run(gs.test_trade(3, _DEAL, _DEAL))
    assert "WARNING" in out and "player 3" in out
    assert conn.recloses >= 2
    assert conn.clears == 0
    assert conn.state_calls == 0


def test_close_that_lands_late_is_accepted(no_sleep):
    conn = _equalize_conn(open_polls_after_send=8)
    gs = GameState(conn)  # type: ignore[arg-type]
    out = asyncio.run(gs.test_trade(3, _DEAL, _DEAL))
    assert "WARNING" not in out
    assert conn.recloses >= 1
    assert conn.clears == 1


def test_session_still_open_after_clear_is_reported(no_sleep):
    conn = _rejected_conn(clear_reply=["TRADE_CLEANED|OPEN"])
    gs = GameState(conn)  # type: ignore[arg-type]
    out = asyncio.run(gs.propose_trade(3, _DEAL, _DEAL))
    assert "WARNING" in out
    assert conn.state_calls == 0


def test_cleanup_runs_when_the_trade_call_raises(no_sleep):
    conn = _rejected_conn(raise_on="test")
    gs = GameState(conn)  # type: ignore[arg-type]
    with pytest.raises(ConnectionError):
        asyncio.run(gs.test_trade(3, _DEAL, _DEAL))
    assert conn.checks >= 1
    assert conn.clears == 1


def test_error_result_cleans_up_without_closing_the_view(no_sleep):
    conn = _equalize_conn(error_on={"test": "ERR:NO_DEAL_OBJECT|Failed to get working deal"})
    gs = GameState(conn)  # type: ignore[arg-type]
    out = asyncio.run(gs.test_trade(3, _DEAL, _DEAL))
    assert out.startswith("Error: NO_DEAL_OBJECT")
    assert conn.clears == 1
    assert conn.state_calls == 0


def test_close_own_sessions_reports_and_verifies(no_sleep):
    conn = TradeConn()
    conn.open_polls_before_send = 1
    conn.own_reply = ["OWN_SESSION|2|11", "OWN_SESSION|5|12"]
    gs = GameState(conn)  # type: ignore[arg-type]
    assert asyncio.run(gs.close_own_sessions()) == [2, 5]
    assert conn.clears == 2


def test_close_own_sessions_never_raises(no_sleep):
    class Boom(TradeConn):
        async def execute_write(self, lua, timeout=5.0):
            raise ConnectionError("down")

    gs = GameState(Boom())  # type: ignore[arg-type]
    assert asyncio.run(gs.close_own_sessions()) == []


def test_end_turn_calls_the_own_session_sweep_before_the_view_close():
    import inspect

    from civ_mcp import end_turn

    src = inspect.getsource(end_turn.execute_end_turn)
    assert src.index("close_own_sessions()") < src.index("_close_diplomacy_before_end_turn(gs)")


# ---------------------------------------------------------------------------
# Resource amounts
# ---------------------------------------------------------------------------


def test_resource_amount_suffix_sets_the_deal_amount():
    assert _parse_trade_resources("RESOURCE_HORSES:10") == [
        {"type": "RESOURCE", "name": "RESOURCE_HORSES", "amount": 10, "duration": 30}
    ]


def test_plain_resource_names_keep_amount_one():
    items = _parse_trade_resources("RESOURCE_SILK, RESOURCE_TEA:3 ,")
    assert [(i["name"], i["amount"]) for i in items] == [("RESOURCE_SILK", 1), ("RESOURCE_TEA", 3)]
    assert _parse_trade_resources("") == []


@pytest.mark.parametrize("bad", ["RESOURCE_IRON:0", "RESOURCE_IRON:-2", "RESOURCE_IRON:x", "RESOURCE_IRON:"])
def test_bad_resource_amounts_are_rejected(bad):
    with pytest.raises(ValueError):
        _parse_trade_resources(bad)


def test_resource_amount_reaches_the_lua_item():
    items = _parse_trade_resources("RESOURCE_HORSES:10")
    lua = lq.build_propose_trade(1, items, [])
    assert "ri:SetAmount(10)" in lua


def test_hostile_resource_name_still_rejected():
    items = _parse_trade_resources('RESOURCE_X"]:5')
    with pytest.raises(ValueError):
        lq.build_propose_trade(1, items, [])
