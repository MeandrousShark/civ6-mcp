"""A reply that turns up late must stop every close, retry and clear.

QA of the send-mode rework found that the pending check ran once up front and
the cleanup could still orphan a reply that arrived afterwards.
"""

from __future__ import annotations

import asyncio

import pytest
from test_trade_pending_reply import PENDING_ROW, _csv, _gs
from trade_fakes import TradeConn

from civ_mcp import end_turn as et
from civ_mcp import trade_flow as tf
from civ_mcp.game_state import GameState

GOLD_10 = [{"type": "GOLD", "amount": 10}]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


class LateConn(TradeConn):
    """Appends the AI's pending reply to the log when a chosen call happens."""

    def __init__(self, csv, on: str, after: int = 0) -> None:
        super().__init__()
        self.csv = csv
        self.on = on
        self.after = after
        self.hits = 0
        self.own_reply = ["OWN_SESSION|3|9"]

    async def execute_write(self, lua, timeout=5.0):
        out = await super().execute_write(lua, timeout)
        if self.on in lua:
            self.hits += 1
            if self.hits == self.after + 1:
                with open(self.csv, "a") as fh:
                    fh.write(PENDING_ROW)
        return out


class EndTurnState(GameState):
    """GameState with the heavy end_turn collaborators stubbed out."""

    async def check_game_over(self):
        return None

    async def get_diplomacy_sessions(self):
        return []

    async def get_pending_deals(self):
        return []

    async def dismiss_popup(self, close_diplomacy=True):
        return ""

    async def _take_snapshot(self):
        raise RuntimeError("no snapshot in tests")

    async def get_threat_scan(self):
        return []


def _end_turn_state(conn, csv):
    gs = EndTurnState(conn)  # type: ignore[arg-type]
    from civ_mcp.diplo_log import DiplomacyLogWatch

    gs._diplo_log = DiplomacyLogWatch(csv)
    gs.arm_diplomacy_watch("g1")
    return gs


def test_end_turn_refuses_when_the_reply_appears_during_the_sweep(tmp_path):
    csv = _csv(tmp_path)
    # clean at the early check; the reply shows up as the sweep lists sessions
    conn = LateConn(csv, 'print("OWN_SESSION|"')
    gs = _end_turn_state(conn, csv)
    out = asyncio.run(et.execute_end_turn(gs))
    assert out.startswith("Cannot end turn: an AI diplomacy reply"), out
    assert "close" not in conn.steps  # the sweep did not close the session
    assert not any("ACTION_ENDTURN" in w or "EndTurn" in w for w in conn.writes[-3:])
    assert not gs._pending_end_turn  # nothing was sent
    # no screen cleanup either
    assert conn.state_calls == 0


def test_end_turn_passes_through_the_sweep_when_nothing_is_pending(tmp_path):
    csv = _csv(tmp_path)
    conn = LateConn(csv, "never-matches")
    gs = _end_turn_state(conn, csv)
    asyncio.run(et.execute_end_turn(gs))
    assert "close" in conn.steps  # the leftover own session was closed


def test_a_reply_arriving_while_a_close_settles_blocks_the_reclose(tmp_path):
    csv = _csv(tmp_path)
    conn = LateConn(csv, "SESSION_OPEN|", after=2)
    conn.open_polls_before_send = 1000  # the close is slow to show
    gs = _gs(conn, csv)
    gs.arm_diplomacy_watch("g1")
    closed = asyncio.run(gs.close_own_sessions())
    assert closed == [3]
    assert conn.recloses == 1  # the first close only, never a re-issue
    assert conn.clears == 0 and conn.state_calls == 0


def test_a_reply_arriving_before_the_deal_clear_blocks_the_clear(tmp_path):
    csv = _csv(tmp_path)
    conn = LateConn(csv, "SESSION_OPEN|", after=0)
    conn.open_polls_before_send = 0
    gs = _gs(conn, csv)
    gs.arm_diplomacy_watch("g1")
    out = asyncio.run(gs._finish_trade_session(3, close_view=True, session_id=9))
    assert out is not None and "still queued unprocessed" in out
    assert conn.clears == 0 and conn.state_calls == 0


def test_wrap_up_rechecks_right_before_the_close(tmp_path, monkeypatch):
    csv = _csv(tmp_path)
    conn = TradeConn()
    gs = _gs(conn, csv)
    gs.arm_diplomacy_watch("g1")

    async def quiet(_gs):
        # clean here; the reply lands before the close is sent
        with open(csv, "a") as fh:
            fh.write(PENDING_ROW)
        return []

    monkeypatch.setattr(tf, "_await_no_pending", quiet)
    out = asyncio.run(tf._wrap_up(gs, 3, True, 9))
    assert "left open on purpose" in out
    assert "close" not in conn.steps and conn.clears == 0


def test_a_reply_arriving_during_the_view_close_delay_keeps_the_view_up(tmp_path, monkeypatch):
    csv = _csv(tmp_path)
    conn = TradeConn()
    gs = _gs(conn, csv)
    gs.arm_diplomacy_watch("g1")
    real_sleep = asyncio.sleep

    async def sleep(s):
        if s == 0.3:  # the delay right before the view close
            with open(csv, "a") as fh:
                fh.write(PENDING_ROW)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    out = asyncio.run(gs._finish_trade_session(3, close_view=True, session_id=9))
    assert out is not None and "still queued unprocessed" in out
    assert conn.state_calls == 0  # the diplomacy view was not touched


def test_pre_end_turn_cleanup_rechecks_after_the_war_cleanup(tmp_path, monkeypatch):
    csv = _csv(tmp_path)
    conn = TradeConn()
    gs = _gs(conn, csv)
    gs.arm_diplomacy_watch("g1")
    gs._war_cleanup_player = 4
    gs._war_cleanup_task = asyncio.new_event_loop().create_future()
    real_sleep = asyncio.sleep

    async def sleep(s):
        if s == 1:  # finish_war_cleanup's wait for the view to settle
            with open(csv, "a") as fh:
                fh.write(PENDING_ROW)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    out = asyncio.run(et._close_diplomacy_before_end_turn(gs))
    assert out is not None and out.startswith("Cannot end turn: an AI diplomacy reply")
    assert conn.state_calls == 0
