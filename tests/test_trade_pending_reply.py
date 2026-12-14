"""An AI reply the game logs as pending and never processes (live T125, send mode).

The flow keeps pumping until the reply is processed, never closes a session
while a reply is queued, and end_turn refuses instead of hanging the AI turn.
"""

from __future__ import annotations

import asyncio

import pytest
from trade_fakes import PROPOSED, TradeConn, response_event

from civ_mcp.diplo_log import DiplomacyLogWatch
from civ_mcp.end_turn import _end_turn_gate
from civ_mcp.game_state import GameState

GOLD_10 = [{"type": "GOLD", "amount": 10}]
HEADER = "Game Turn, From, To, Initiator, Type, SubType, Message\n"
PENDING_ROW = "70, 3, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Adding to pending\n"
PROCESSED_ROW = "70, 3, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Processing Statement\n"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


class PendingConn(TradeConn):
    """The AI's reply to the sent deal is logged as pending, then maybe processed."""

    def __init__(self, csv, release_after_events: int | None = None,
                 release_after_dq: int | None = None) -> None:
        super().__init__()
        self.csv = csv
        self.release_after_events = release_after_events
        self.release_after_dq = release_after_dq
        self.release_response: list[str] | None = None
        self.event_polls = 0
        self.dq_polls = 0
        self.released = False

    def _append(self, row: str) -> None:
        with open(self.csv, "a") as fh:
            fh.write(row)

    def _release(self) -> None:
        if not self.released:
            self.released = True
            self._append(PROCESSED_ROW)
            if self.release_response is not None:
                self.response = self.release_response

    async def execute_write(self, lua, timeout=5.0):
        if 'print("DIAG|' in lua:
            return ["DIAG|pending_deal=true incoming_items=2 session=9 queued=false"]
        out = await super().execute_write(lua, timeout)
        if 'print("SENT|"' in lua and "SNAP|" in lua:
            self._append(PENDING_ROW)
        elif 'print("EVT|"' in lua and self.sent:
            self.event_polls += 1
            if (
                self.release_after_events is not None
                and self.event_polls > self.release_after_events
            ):
                self._release()
                return await super().execute_write(lua, timeout)
        elif 'print("DQ|"' in lua and self.sent:
            self.dq_polls += 1
            if self.release_after_dq is not None and self.dq_polls > self.release_after_dq:
                self._release()
        return out


def _csv(tmp_path):
    csv = tmp_path / "DiplomacyManager.csv"
    csv.write_text(HEADER)
    return csv


def _gs(conn, csv):
    gs = GameState(conn)  # type: ignore[arg-type]
    gs._diplo_log = DiplomacyLogWatch(csv)
    return gs


def test_an_accept_that_arrives_pending_is_pumped_until_processed_then_enacted(tmp_path):
    csv = _csv(tmp_path)
    conn = PendingConn(csv, release_after_events=40)
    conn.release_response = [response_event("ACCEPTED", "AI_ACCEPT_DEAL", PROPOSED)]
    out = asyncio.run(_gs(conn, csv).propose_trade(3, GOLD_10, []))
    assert out.startswith("ACCEPTED|Trade accepted with Egypt"), out
    assert "WARNING" not in out
    assert conn.event_polls > 40  # past the normal answer window
    assert "accept" in conn.steps and conn.steps[-1] == "close"
    assert conn.clears == 1


def test_a_reply_that_never_processes_leaves_the_session_open_and_says_so(tmp_path):
    csv = _csv(tmp_path)
    conn = PendingConn(csv)
    gs = _gs(conn, csv)
    out = asyncio.run(gs.propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "did not answer" in out
    assert "left open on purpose" in out and "end_turn will refuse" in out
    assert "player 3 MAKE_DEAL POSITIVE/POSITIVE on turn 70" in out
    assert "pending_deal=true incoming_items=2" in out  # live diagnostics
    # nothing was closed, cleared or accepted
    assert "close" not in conn.steps and "accept" not in conn.steps
    assert conn.clears == 0 and conn.state_calls == 0
    assert conn.recloses == 0


def test_end_turn_refuses_while_the_reply_is_stuck_and_passes_once_processed(tmp_path):
    csv = _csv(tmp_path)
    conn = PendingConn(csv)
    gs = _gs(conn, csv)
    asyncio.run(gs.propose_trade(3, GOLD_10, []))
    out = asyncio.run(_end_turn_gate(gs))
    assert out is not None and out.startswith("Cannot end turn: an AI diplomacy reply")
    assert "never processed" in out and "reload the last autosave" in out
    assert "preflight" not in conn.gate_steps
    # an open session of ours does not hide it
    conn.queue_reply = ["DQ|0|70|0|1|g1"]
    assert asyncio.run(_end_turn_gate(gs)) is not None
    # the game finally processes it
    conn._append(PROCESSED_ROW)
    assert asyncio.run(_end_turn_gate(gs)) is None


def test_the_sweep_and_the_next_trade_call_leave_the_stuck_session_alone(tmp_path):
    csv = _csv(tmp_path)
    conn = PendingConn(csv)
    gs = _gs(conn, csv)
    asyncio.run(gs.propose_trade(3, GOLD_10, []))
    steps_before = list(conn.steps)
    conn.own_reply = ["OWN_SESSION|3|9"]
    assert asyncio.run(gs.close_own_sessions()) == []
    out = asyncio.run(gs.propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "still queued unprocessed" in out
    assert conn.steps == steps_before  # no prepare, no stale-session close
    out = asyncio.run(gs.test_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and conn.steps == steps_before


def test_session_is_closed_normally_once_a_pending_reply_clears_in_wrap_up(tmp_path):
    csv = _csv(tmp_path)
    conn = PendingConn(csv, release_after_dq=3)
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    out = asyncio.run(_gs(conn, csv).propose_trade(3, GOLD_10, []))
    assert out == "REJECTED|Trade rejected with Egypt"
    assert conn.steps[-1] == "close" and conn.clears == 1


def test_gate_ignores_pending_rows_when_not_armed_or_from_another_turn(tmp_path):
    csv = _csv(tmp_path)
    conn = TradeConn()
    gs = _gs(conn, csv)
    gs.arm_diplomacy_watch("g1")
    with open(csv, "a") as fh:
        fh.write(PENDING_ROW)
    gs.disarm_diplomacy_watch()  # a load: earlier rows no longer count
    assert asyncio.run(_end_turn_gate(gs)) is None
    gs.arm_diplomacy_watch("g1")
    with open(csv, "a") as fh:
        fh.write(PENDING_ROW.replace("70,", "69,", 1))
    assert asyncio.run(_end_turn_gate(gs)) is None
    conn.queue_reply = ["DQ|0|70|0|0|g2"]  # a rebuilt Lua state
    with open(csv, "a") as fh:
        fh.write(PENDING_ROW)
    assert asyncio.run(_end_turn_gate(gs)) is None


def test_stuck_reply_is_checked_before_the_sweep_and_screen_close():
    import inspect

    from civ_mcp import end_turn

    src = inspect.getsource(end_turn.execute_end_turn)
    assert src.index("_stuck_reply_refusal(gs)") < src.index("close_own_sessions()")
    assert src.index("close_own_sessions()") < src.index("_close_diplomacy_before_end_turn(gs)")


class DiagConn(TradeConn):
    """Answers the per-player corroboration read with a canned DIAG line."""

    diag = "DIAG|pending_deal=true incoming_items=2 session=9 queued=false"

    async def execute_write(self, lua, timeout=5.0):
        if 'print("DIAG|' in lua:
            return [self.diag]
        return await super().execute_write(lua, timeout)


def test_a_stuck_reply_is_seen_after_an_mcp_restart_but_not_after_a_load(tmp_path, monkeypatch):
    # The row was written before this process ever armed the watch (MCP
    # restarted with the game running); the Lua recorder (gen g1) is installed.
    # Uses the real GameState constructor and log lookup, no swapped watch.
    csv = _csv(tmp_path)
    csv.write_text(HEADER + PENDING_ROW)
    monkeypatch.setenv("CIV_MCP_DIPLOMACY_LOG", str(csv))
    conn = DiagConn()
    gs = GameState(conn)  # type: ignore[arg-type]
    out = asyncio.run(_end_turn_gate(gs))
    assert out is not None and out.startswith("Cannot end turn: an AI diplomacy reply")
    # a rebuilt Lua state (no recorder generation) is not scanned
    conn.queue_reply = ["DQ|0|70|0|0|"]
    assert asyncio.run(_end_turn_gate(gs)) is None
    # a load marks the log, so what was there before no longer counts
    conn.queue_reply = ["DQ|0|70|0|0|g1"]
    gs.disarm_diplomacy_watch()
    assert asyncio.run(_end_turn_gate(gs)) is None
    # another turn's row is not seen by the blind scan
    csv.write_text(HEADER + PENDING_ROW.replace("70,", "69,", 1))
    assert asyncio.run(_end_turn_gate(GameState(DiagConn()))) is None  # type: ignore[arg-type]


def test_a_stale_row_without_game_state_behind_it_does_not_block_after_a_restart(
    tmp_path, monkeypatch, caplog
):
    # Same-turn reload after a stuck reply, then a new trade, then an MCP
    # restart: the old row is still in the log, but the game shows nothing.
    csv = _csv(tmp_path)
    csv.write_text(HEADER + PENDING_ROW)
    monkeypatch.setenv("CIV_MCP_DIPLOMACY_LOG", str(csv))
    for diag in (
        "DIAG|pending_deal=false incoming_items=none session=-1 queued=false",
        "DIAG|pending_deal=false incoming_items=? session=? queued=?",
        # HasQueuedSession is global (some other AI), so it never corroborates
        "DIAG|pending_deal=false incoming_items=none session=-1 queued=true",
    ):
        conn = DiagConn()
        conn.diag = diag
        gs = GameState(conn)  # type: ignore[arg-type]
        with caplog.at_level("WARNING"):
            assert asyncio.run(_end_turn_gate(gs)) is None
        assert "treating it as stale" in caplog.text
    # any one corroborating fact blocks again
    for diag in (
        "DIAG|pending_deal=true incoming_items=none session=-1 queued=false",
        "DIAG|pending_deal=false incoming_items=none session=9 queued=false",
    ):
        conn = DiagConn()
        conn.diag = diag
        gs = GameState(conn)  # type: ignore[arg-type]
        assert asyncio.run(_end_turn_gate(gs)) is not None


def test_the_armed_path_still_blocks_without_corroboration(tmp_path):
    csv = _csv(tmp_path)
    conn = DiagConn()
    conn.diag = "DIAG|pending_deal=false incoming_items=none session=-1 queued=false"
    gs = _gs(conn, csv)
    gs.arm_diplomacy_watch("g1")
    with open(csv, "a") as fh:
        fh.write(PENDING_ROW)
    assert asyncio.run(_end_turn_gate(gs)) is not None


def test_another_ais_open_or_queued_session_does_not_corroborate_a_stale_row(
    tmp_path, monkeypatch, caplog
):
    # Stale row from AI 3; the global queue check shows a queued session and an
    # open session (belonging to other AIs), while the reads about AI 3 are empty.
    csv = _csv(tmp_path)
    csv.write_text(HEADER + PENDING_ROW)
    monkeypatch.setenv("CIV_MCP_DIPLOMACY_LOG", str(csv))
    conn = DiagConn()
    conn.diag = "DIAG|pending_deal=false incoming_items=none session=-1 queued=true"
    conn.queue_reply = ["DQ|0|70|true|2|g1"]
    gs = GameState(conn)  # type: ignore[arg-type]
    with caplog.at_level("WARNING"):
        assert asyncio.run(gs.pending_ai_statements()) == []
    assert "treating it as stale" in caplog.text
