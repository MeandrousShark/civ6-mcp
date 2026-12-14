"""Diplomacy screen cleanup must go through the view's own Close().

DiplomacyActionView takes an engine event lock in InitializeView and only
releases it in UninitializeView (via Close). Force-hiding the view from InGame
kept the lock, so the next AI diplomacy session hung the AI turn.
"""

from __future__ import annotations

import asyncio

import pytest
from trade_fakes import PROPOSED, TradeConn, response_event

import civ_mcp.lua as lq
from civ_mcp import game_lifecycle
from civ_mcp.game_state import GameState

FORCE_HIDE_MARKERS = (
    "DiplomacyActionView_ShowIngameUI",
    "HideLeaderScreen",
    "SetHide(true)",
)

_DEAL = [{"type": "GOLD", "amount": 10}]


@pytest.mark.parametrize(
    "lua",
    [
        lq.build_diplomacy_respond(1, "EXIT"),
        lq.build_diplomacy_respond(1, "POSITIVE"),
        lq.build_check_diplomacy_session_state(1),
        lq.build_send_diplo_action(1, "DIPLOMATIC_DELEGATION"),
        lq.build_respond_to_deal(1, True),
        lq.build_propose_trade(1, _DEAL, _DEAL),
        lq.build_test_trade(1, _DEAL, _DEAL),
        lq.build_form_alliance(1, "RESEARCH"),
        lq.build_propose_peace(1),
        lq.build_found_city(5),
    ],
)
def test_builders_no_longer_force_hide_the_view(lua):
    for marker in FORCE_HIDE_MARKERS:
        assert marker not in lua


# ---------------------------------------------------------------------------
# Fake game UI (lupa)
# ---------------------------------------------------------------------------

# Shared engine/InGame side: sessions, players, InGame bulk-hide counter,
# the deal view and its DiploPopup_HideDeal listener.
FAKE_ENGINE = r"""
SHOWS = 0
HIDE_DEAL = 0
SCENE_CLOSED = 0
BULK = 0
local sessions = CFG_SESSIONS
Game = {GetLocalPlayer = function() return 0 end}
Players = {}
for i = 0, 62 do
    local alive = i <= 7
    Players[i] = {IsAlive = function(self) return alive end}
end
DiplomacyManager = {
    IsSessionIDOpen = function(sid)
        if CFG_SESSION_ERR then error("boom") end
        for _, s in pairs(sessions) do if s == sid then return true end end
        return false
    end,
    FindOpenSessionID = function(me, other)
        if CFG_SESSION_ERR then error("boom") end
        if CFG_DEAD_THROWS and other > 7 then error("dead slot") end
        return sessions[other] or -1
    end,
}
local dealHidden = not CFG_DEAL_VISIBLE
DEAL_VIEW = {
    IsHidden = function(self) return dealHidden end,
    SetHide = function(self, h) dealHidden = h end,
}
function DEAL_HIDDEN() return dealHidden end
LuaEvents = setmetatable({}, {__index = function(_, k)
    if k == "DiplomacyActionView_ShowIngameUI" then return function() SHOWS = SHOWS + 1 end end
    if k == "DiploPopup_HideDeal" then return function() HIDE_DEAL = HIDE_DEAL + 1; dealHidden = true end end
    if k == "DiploScene_SceneClosed" then return function() SCENE_CLOSED = SCENE_CLOSED + 1 end end
    if k == "DiplomacyActionView_HideCongress" then return function() end end
    if k == "NaturalWonderPopup_Shown" then return function()
        BULK = BULK + 1
        if CFG_SHOWN_ERR then error("listener failed") end
        if VIEW_FORCE_CLOSE then VIEW_FORCE_CLOSE() end
    end end
    if k == "NaturalWonderPopup_Closed" then return function() BULK = BULK - 1 end end
    return nil
end})
ORIGINAL_EVENTS = LuaEvents
"""

# Mirrors the parts of Base/Assets/UI/DiplomacyActionView.lua the snippet
# relies on (file-local state, global UninitializeView/Close) plus XP2's
# Close() override wrapping BASE_Close.
FAKE_VIEW = r"""
CLOSES = 0
RELEASED = nil
local ms_bIsViewInitialized = CFG_INIT
local m_eventID = CFG_LOCK
local ms_bShowingDeal = CFG_SHOWING_DEAL
local hidden = CFG_HIDDEN
local mode = CFG_MODE
ms_ActiveSessionID = CFG_SID
ms_SelectedPlayerID = CFG_SELECTED
VIEW = {
    IsHidden = function(self) return hidden end,
    SetHide = function(self, h) hidden = h end,
    GetID = function(self) return "DiplomacyActionView" end,
    LookUpControl = function(self, path)
        if path == "/InGame/DiplomacyDealView" then return DEAL_VIEW end
        if path == "/InGame/DiplomacyActionView" then return VIEW end
        return nil
    end,
}
ContextPtr = VIEW
InputContext = {World = 1, Diplomacy = 7, Popup = 9}
Input = {GetActiveContext = function()
    if CFG_CONTEXT_ERR then error("no input") end
    return CFG_CONTEXT
end}
function UninitializeView()
    if ms_bIsViewInitialized == false then return false end
    ContextPtr:SetHide(true)
    ms_bIsViewInitialized = false
    ms_bShowingDeal = false
    ms_ActiveSessionID = nil
    ms_SelectedPlayerID = -1
    RELEASED = m_eventID
    m_eventID = 0
    return true
end
function Close()
    CLOSES = CLOSES + 1
    if CFG_CLOSE_ERR then error("close failed") end
    local isCleanExit = UninitializeView()
    LuaEvents.DiploScene_SceneClosed()
    if isCleanExit then LuaEvents.DiplomacyActionView_ShowIngameUI() end
end
BASE_Close = Close
function Close()
    BASE_Close()
    LuaEvents.DiplomacyActionView_HideCongress()
end
-- OnForceClose: cinema mode only fades, otherwise closes.
function VIEW_FORCE_CLOSE()
    if hidden then return end
    if mode == "CINEMA" then return end
    Close()
end
function IS_HIDDEN() return hidden end
"""


def _lua_bool(v: bool) -> str:
    return "true" if v else "false"


def _runtime(
    *,
    init: bool = True,
    hidden: bool = False,
    lock: int = 42,
    sid: int | None = None,
    sessions: dict[int, int] | None = None,
    session_err: bool = False,
    context: str = "InputContext.Diplomacy",
    context_err: bool = False,
    selected: int = 2,
    showing_deal: bool = False,
    deal_visible: bool = False,
    mode: str = "OVERVIEW",
    close_err: bool = False,
    shown_err: bool = False,
    dead_throws: bool = False,
):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    sess = "{" + ", ".join(f"[{k}] = {v}" for k, v in (sessions or {}).items()) + "}"
    lua.execute("InputContext = {World = 1, Diplomacy = 7, Popup = 9}")
    lua.execute(
        f"CFG_INIT = {_lua_bool(init)} "
        f"CFG_HIDDEN = {_lua_bool(hidden)} "
        f"CFG_LOCK = {lock} "
        f"CFG_SID = {'nil' if sid is None else sid} "
        f"CFG_SESSIONS = {sess} "
        f"CFG_SESSION_ERR = {_lua_bool(session_err)} "
        f"CFG_CONTEXT = {context} "
        f"CFG_CONTEXT_ERR = {_lua_bool(context_err)} "
        f"CFG_SELECTED = {selected} "
        f"CFG_SHOWING_DEAL = {_lua_bool(showing_deal)} "
        f"CFG_DEAL_VISIBLE = {_lua_bool(deal_visible)} "
        f'CFG_MODE = "{mode}" '
        f"CFG_CLOSE_ERR = {_lua_bool(close_err)} "
        f"CFG_SHOWN_ERR = {_lua_bool(shown_err)} "
        f"CFG_DEAD_THROWS = {_lua_bool(dead_throws)}"
    )
    lua.execute(FAKE_ENGINE)
    lua.execute(FAKE_VIEW)
    return lua, lines


def _run_view(no_debug: bool = False, define_close: bool = True, **kw):
    lua, lines = _runtime(**kw)
    if not define_close:
        lua.execute("Close = nil")
    if no_debug:
        lua.execute("debug = nil")
    lua.execute(lq.build_close_diplomacy_view())
    return lua, lines


def _run_ingame(**kw):
    lua, lines = _runtime(**kw)
    lua.execute(lq.build_close_diplomacy_view_ingame())
    return lua, lines


def _events_restored(lua) -> bool:
    return bool(lua.eval("LuaEvents == ORIGINAL_EVENTS"))


# ---------------------------------------------------------------------------
# Close snippet in the DiplomacyActionView state
# ---------------------------------------------------------------------------


def test_visible_view_is_closed_and_lock_released():
    lua, lines = _run_view(sid=9)
    result = lq.parse_close_diplomacy_view(lines)
    assert result.startswith("CLOSED|lock_before=42|lock_after=0")
    g = lua.globals()
    assert g.CLOSES == 1
    assert g.RELEASED == 42
    assert g.SHOWS == 1  # Close's own ShowIngameUI balances InitializeView
    assert _events_restored(lua)


def test_force_hidden_view_is_recovered_without_double_show():
    # Old cleanup hid the view and already fired ShowIngameUI (back to World).
    lua, lines = _run_view(hidden=True, context="InputContext.World")
    result = lq.parse_close_diplomacy_view(lines)
    assert result.startswith("CLOSED|")
    assert "suppressed_show=true" in result
    g = lua.globals()
    assert g.RELEASED == 42
    assert g.SHOWS == 0
    assert g.SCENE_CLOSED == 1
    assert _events_restored(lua)


@pytest.mark.parametrize(
    "kw",
    [
        {"context": "InputContext.Diplomacy"},  # leader still loading
        {"context": "InputContext.Popup"},  # another modal on top
        {"context_err": True},
    ],
)
def test_show_event_kept_unless_context_is_world(kw):
    lua, lines = _run_view(hidden=True, **kw)
    assert "suppressed_show=false" in lq.parse_close_diplomacy_view(lines)
    assert lua.globals().SHOWS == 1


def test_idle_view_is_left_alone():
    lua, lines = _run_view(init=False, hidden=True, lock=0, selected=-1)
    assert lq.parse_close_diplomacy_view(lines).startswith("IDLE")
    assert lua.globals().CLOSES == 0


def test_own_open_session_is_not_closed():
    lua, lines = _run_view(sid=9, sessions={3: 9})
    assert lq.parse_close_diplomacy_view(lines).startswith("SESSION_OPEN|9")
    assert lua.globals().CLOSES == 0
    assert lua.globals().RELEASED is None


def test_open_session_with_another_player_bails():
    # View idle in OVERVIEW (no active session) while civ 5 has a session open.
    lua, lines = _run_view(sid=None, sessions={5: 11})
    assert lq.parse_close_diplomacy_view(lines).startswith("SESSION_OPEN|11")
    assert lua.globals().CLOSES == 0


def test_session_check_error_fails_closed():
    lua, lines = _run_view(sid=9, session_err=True)
    assert lq.parse_close_diplomacy_view(lines).startswith("SESSION_CHECK_FAILED")
    assert lua.globals().CLOSES == 0


def test_dead_slots_are_skipped_by_the_session_scan():
    # A dead or barbarian slot that throws must not make the scan fail closed.
    lua, lines = _run_view(dead_throws=True)
    assert lq.parse_close_diplomacy_view(lines).startswith("CLOSED|")
    assert lua.globals().RELEASED == 42
    _, lines = _run_ingame(dead_throws=True)
    assert lq.parse_close_diplomacy_view(lines).startswith("CLOSED_VIA_EVENT")


def test_deal_mode_hides_the_deal_view_before_close():
    lua, lines = _run_view(showing_deal=True, deal_visible=True, mode="DEAL")
    result = lq.parse_close_diplomacy_view(lines)
    assert result.startswith("CLOSED|")
    assert "deal_hidden=true" in result
    assert lua.globals().HIDE_DEAL == 1
    assert lua.eval("DEAL_HIDDEN()")


def test_no_deal_no_hide_deal_event():
    lua, _ = _run_view()
    assert lua.globals().HIDE_DEAL == 0


def test_close_error_restores_lua_events():
    lua, lines = _run_view(hidden=True, context="InputContext.World", close_err=True)
    assert lq.parse_close_diplomacy_view(lines).startswith("ERROR|")
    assert _events_restored(lua)


def test_without_debug_library_falls_back_to_view_state():
    lua, lines = _run_view(no_debug=True)
    result = lq.parse_close_diplomacy_view(lines)
    assert result.startswith("CLOSED|")
    assert "via=guess" in result
    assert lua.globals().RELEASED == 42


def test_wrong_state_is_reported():
    lua, lines = _run_view(define_close=False)
    assert lq.parse_close_diplomacy_view(lines).startswith("WRONG_STATE")


# ---------------------------------------------------------------------------
# InGame fallback
# ---------------------------------------------------------------------------


def test_fallback_closes_visible_view_and_balances_bulk_hide():
    lua, lines = _run_ingame()
    assert lq.parse_close_diplomacy_view(lines).startswith("CLOSED_VIA_EVENT")
    assert lua.globals().RELEASED == 42
    assert lua.globals().BULK == 0


def test_fallback_reports_cinema_mode_honestly():
    lua, lines = _run_ingame(mode="CINEMA")
    assert lq.parse_close_diplomacy_view(lines).startswith("NOT_CLOSED")
    assert lua.globals().BULK == 0


def test_fallback_listener_error_still_fires_closed():
    lua, lines = _run_ingame(shown_err=True)
    result = lq.parse_close_diplomacy_view(lines)
    assert "shown_err=" in result
    assert lua.globals().BULK == 0


def test_fallback_hides_our_deal_view():
    lua, lines = _run_ingame(deal_visible=True, mode="DEAL")
    assert "deal_hidden=true" in lq.parse_close_diplomacy_view(lines)
    assert lua.eval("DEAL_HIDDEN()")


def test_fallback_skips_hidden_view_and_open_sessions():
    _, lines = _run_ingame(hidden=True)
    assert lq.parse_close_diplomacy_view(lines).startswith("NO_STATE")
    lua, lines = _run_ingame(sessions={4: 8})
    assert lq.parse_close_diplomacy_view(lines).startswith("SESSION_OPEN|8")
    assert lua.globals().BULK == 0


# ---------------------------------------------------------------------------
# Python routing
# ---------------------------------------------------------------------------


class FakeConn:
    def __init__(self, states: dict[int, str], state_reply=None, ingame_reply=None):
        self.lua_states = states
        self.state_reply = state_reply or ["DAV|IDLE"]
        self.ingame_reply = ingame_reply or ["DAV|NO_STATE|x"]
        self.state_calls: list[tuple[int, str]] = []
        self.writes: list[str] = []
        self.action_reply = ["OK:PROPOSED|Trade proposed with Egypt"]
        self.renumber_to: dict[int, str] | None = None

    async def ensure_game_states(self) -> None:
        return None

    async def execute_in_state(self, idx: int, lua: str, timeout: float = 5.0):
        self.state_calls.append((idx, lua))
        if self.renumber_to is not None:
            # Simulate a reconnect that shifted the state indexes.
            self.lua_states = self.renumber_to
            self.renumber_to = None
            return ["DAV|WRONG_STATE|Other"]
        return self.state_reply

    async def execute_write(self, lua: str, timeout: float = 5.0):
        self.writes.append(lua)
        if "DAV|" in lua:
            return self.ingame_reply
        return self.action_reply

    async def execute_read(self, lua: str, timeout: float = 5.0):
        return []


@pytest.fixture
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def _close(conn) -> str:
    return asyncio.run(game_lifecycle.close_diplomacy_view(conn))


def test_close_runs_in_the_view_state():
    conn = FakeConn({210: "InGame", 149: "DiplomacyActionView"}, ["DAV|CLOSED|x"])
    assert _close(conn).startswith("CLOSED")
    assert conn.state_calls == [(149, lq.build_close_diplomacy_view())]
    assert conn.writes == []


def test_close_falls_back_to_ingame_event_without_the_state():
    conn = FakeConn({210: "InGame"}, ingame_reply=["DAV|CLOSED_VIA_EVENT"])
    assert _close(conn) == "CLOSED_VIA_EVENT"
    assert conn.writes == [lq.build_close_diplomacy_view_ingame()]


def test_close_relooks_up_state_after_renumbering():
    conn = FakeConn({149: "DiplomacyActionView"}, ["DAV|CLOSED|x"])
    conn.renumber_to = {150: "DiplomacyActionView"}
    assert _close(conn).startswith("CLOSED")
    assert [i for i, _ in conn.state_calls] == [149, 150]
    assert conn.writes == []


class TradeViewConn(TradeConn):
    """Scripted trade replies that also record the view-state calls."""

    def __init__(self):
        super().__init__()
        self.view_calls: list[tuple[int, str]] = []

    async def execute_in_state(self, idx, lua, timeout=5.0):
        self.view_calls.append((idx, lua))
        return ["DAV|CLOSED|x"]


def test_propose_trade_closes_the_view_instead_of_hiding_it(no_sleep):
    conn = TradeViewConn()
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    gs = GameState(conn)  # type: ignore[arg-type]
    asyncio.run(gs.propose_trade(3, _DEAL, _DEAL))
    assert [idx for idx, _ in conn.view_calls] == [149]
    for lua in conn.writes:
        for marker in FORCE_HIDE_MARKERS:
            assert marker not in lua


def test_test_trade_closes_the_view(no_sleep):
    conn = TradeViewConn()
    conn.response = [response_event("ADJUSTED")]
    gs = GameState(conn)  # type: ignore[arg-type]
    asyncio.run(gs.test_trade(3, _DEAL, _DEAL))
    assert [idx for idx, _ in conn.view_calls] == [149]


def test_no_close_after_early_error(no_sleep):
    conn = FakeConn({149: "DiplomacyActionView"})
    conn.action_reply = ["ERR:NOT_MET|Have not met player 1"]
    gs = GameState(conn)  # type: ignore[arg-type]
    asyncio.run(gs.propose_trade(1, _DEAL, _DEAL))
    assert conn.state_calls == []


def test_no_close_while_end_turn_in_flight(no_sleep):
    conn = FakeConn({149: "DiplomacyActionView"})
    gs = GameState(conn)  # type: ignore[arg-type]
    gs._pending_end_turn = True
    asyncio.run(gs.respond_to_deal(1, True))
    assert conn.state_calls == []


def test_failed_war_declaration_schedules_no_cleanup(no_sleep):
    conn = FakeConn({149: "DiplomacyActionView"})
    conn.action_reply = ["ERR:ALREADY_AT_WAR|Already at war with this player"]
    gs = GameState(conn)  # type: ignore[arg-type]
    result = asyncio.run(gs.send_diplomatic_action(1, "DECLARE_SURPRISE_WAR"))
    assert result.startswith("Error")
    assert gs._war_cleanup_task is None
    assert conn.state_calls == []


def test_war_cleanup_skips_ui_calls_once_end_turn_requested(no_sleep):
    conn = FakeConn({149: "DiplomacyActionView"})
    gs = GameState(conn)  # type: ignore[arg-type]
    gs._pending_end_turn = True
    asyncio.run(gs._cleanup_war_diplomacy(1))
    assert conn.writes == []
    assert conn.state_calls == []


def test_end_turn_cancels_war_cleanup():
    async def go():
        gs = GameState(FakeConn({}))  # type: ignore[arg-type]
        gs._war_cleanup_task = asyncio.create_task(asyncio.sleep(60))
        task = gs._war_cleanup_task
        gs.cancel_war_cleanup()
        await asyncio.sleep(0)
        return task, gs._war_cleanup_task

    task, after = asyncio.run(go())
    assert task.cancelled()
    assert after is None


def test_end_turn_closes_pending_war_session_before_the_view(no_sleep):
    from civ_mcp.end_turn import _close_diplomacy_before_end_turn

    events: list[str] = []

    class OrderConn(FakeConn):
        async def execute_in_state(self, idx, lua, timeout=5.0):
            events.append("close_view")
            return ["DAV|CLOSED|x"]

        async def execute_write(self, lua, timeout=5.0):
            if "OK:SESSION_CLOSED" in lua:
                events.append("close_war_session")
            return ["OK:SESSION_CLOSED"]

    async def go():
        gs = GameState(OrderConn({149: "DiplomacyActionView"}))  # type: ignore[arg-type]
        gs._war_cleanup_player = 4
        gs._war_cleanup_task = asyncio.get_running_loop().create_future()
        task = gs._war_cleanup_task
        await _close_diplomacy_before_end_turn(gs)
        return task, gs._war_cleanup_task

    task, after = asyncio.run(go())
    assert events == ["close_war_session", "close_view"]
    assert task.cancelled()
    assert after is None


def test_end_turn_without_pending_war_only_closes_the_view(no_sleep):
    from civ_mcp.end_turn import _close_diplomacy_before_end_turn

    conn = FakeConn({149: "DiplomacyActionView"})
    gs = GameState(conn)  # type: ignore[arg-type]
    asyncio.run(_close_diplomacy_before_end_turn(gs))
    assert [i for i, _ in conn.state_calls] == [149]
    # the only writes are queue checks made right before the view close
    assert conn.writes and all('print("DQ|"' in w for w in conn.writes)


def test_unreleased_close_results_warn(caplog):
    from civ_mcp.game_state import log_diplomacy_view_close

    with caplog.at_level("INFO", logger="civ_mcp.game_state"):
        for r in ("SESSION_CHECK_FAILED|x", "UNKNOWN", "NOT_CLOSED|x", "IDLE", "CLOSED|x"):
            log_diplomacy_view_close(r, "test")
    warned = [rec.getMessage() for rec in caplog.records if rec.levelname == "WARNING"]
    assert len(warned) == 3
    assert not any("IDLE" in m for m in (rec.getMessage() for rec in caplog.records))


# ---------------------------------------------------------------------------
# Live game Lua has no debug library: the guess path must hold up alone
# ---------------------------------------------------------------------------


def test_guess_path_recovers_force_hidden_view():
    lua, lines = _run_view(no_debug=True, hidden=True, context="InputContext.World")
    result = lq.parse_close_diplomacy_view(lines)
    assert result.startswith("CLOSED|")
    assert "via=guess" in result
    assert "suppressed_show=true" in result
    assert lua.globals().RELEASED == 42
    assert lua.globals().SHOWS == 0


def test_guess_path_leaves_idle_hidden_view_alone():
    lua, lines = _run_view(no_debug=True, init=False, hidden=True, selected=-1)
    assert lq.parse_close_diplomacy_view(lines).startswith("IDLE")
    assert lua.globals().CLOSES == 0


def test_guess_path_hides_visible_deal_view():
    lua, lines = _run_view(no_debug=True, deal_visible=True, mode="DEAL")
    assert "deal_hidden=true" in lq.parse_close_diplomacy_view(lines)
    assert lua.eval("DEAL_HIDDEN()")


# ---------------------------------------------------------------------------
# Waiting for the scripted session to end before closing the view
# ---------------------------------------------------------------------------


class SessionConn(FakeConn):
    """Session check reports open for the first ``open_polls`` checks."""

    def __init__(self, open_polls: int, close_on_reclose: bool = False):
        super().__init__({149: "DiplomacyActionView"}, ["DAV|CLOSED|x"])
        self.open_polls = open_polls
        self.close_on_reclose = close_on_reclose
        self.checks = 0
        self.recloses = 0

    async def execute_write(self, lua, timeout=5.0):
        if "SESSION_OPEN|" in lua and "SESSION_CLOSED" in lua and "CloseSession" not in lua:
            self.checks += 1
            if self.checks <= self.open_polls:
                return ["SESSION_OPEN|3"]
            return ["SESSION_CLOSED"]
        if "OK:SESSION_CLOSED" in lua:
            self.recloses += 1
            if self.close_on_reclose:
                self.open_polls = self.checks
            return ["OK:SESSION_CLOSED"]
        return await super().execute_write(lua, timeout)


def test_waits_for_session_then_closes_view(no_sleep):
    conn = SessionConn(open_polls=2)
    gs = GameState(conn)  # type: ignore[arg-type]
    asyncio.run(gs._close_diplomacy_view_after(3))
    assert conn.checks == 3
    assert conn.recloses == 0
    assert [i for i, _ in conn.state_calls] == [149]


def test_recloses_once_when_session_lingers(no_sleep):
    # Live T134: test_trade's in-chunk CloseSession was lost; a later one worked.
    conn = SessionConn(open_polls=99, close_on_reclose=True)
    gs = GameState(conn)  # type: ignore[arg-type]
    asyncio.run(gs._close_diplomacy_view_after(3))
    assert conn.recloses == 1
    assert [i for i, _ in conn.state_calls] == [149]


def test_session_that_never_closes_warns_and_skips_view(no_sleep, caplog):
    conn = SessionConn(open_polls=99)
    gs = GameState(conn)  # type: ignore[arg-type]
    with caplog.at_level("WARNING", logger="civ_mcp.game_state"):
        asyncio.run(gs._close_diplomacy_view_after(3))
    assert conn.recloses == 1
    assert conn.state_calls == []
    assert any("still open" in r.getMessage() for r in caplog.records)
