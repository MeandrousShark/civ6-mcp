"""The unit-id record moves forward only when the turn actually advances.

A dropped or refused ACTION_ENDTURN leaves us on the same turn, so the ids read
before the request must not become the record that skip_remaining_units checks.
"""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp import end_turn as et
from civ_mcp.game_state import GameState

UNITS_BEFORE = [
    "UNIT|10|UNIT_WARRIOR|5|6|2|1|1|1",
    "UNIT|12|UNIT_SOWAR|7|8|4|1|1|1",
    "UNITEND|2",
]


class Conn:
    """Serves the unit list and scripts the turn: ACTION_ENDTURN may advance it."""

    def __init__(self, units=UNITS_BEFORE, advances=True):
        self.units = units
        self.advances = advances
        self.turn = 5
        self.sent: list[str] = []

    async def execute_write(self, lua, timeout=5.0):
        if lua == lq.build_our_units_list():
            if self.units is None:
                raise RuntimeError("unit list read failed")
            return self.units
        if lua == lq.build_end_turn():
            self.sent.append(lua)
            if self.advances:
                self.turn = 6
        return []

    async def execute_read(self, lua, timeout=5.0):
        return []


class EndTurnState(GameState):
    """GameState with the end_turn collaborators stubbed out."""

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


@pytest.fixture
def stubs(monkeypatch):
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


def _run(monkeypatch, conn, dropped=False, known=None, pending=None):
    gs = EndTurnState(conn)  # type: ignore[arg-type]
    gs._known_unit_ids = known

    async def turn_number(_gs):
        return conn.turn

    async def request_dropped(_gs, _turn_before):
        return dropped

    monkeypatch.setattr(et, "_get_turn_number", turn_number)
    monkeypatch.setattr(et, "_end_turn_request_dropped", request_dropped)
    if pending is not None:
        gs._pending_end_turn = True
        gs._pending_end_turn_from = 5
        gs._pending_unit_ids = pending
    out = asyncio.run(et.execute_end_turn(gs))
    return gs, out


def test_a_dropped_request_does_not_commit_the_snapshot(stubs, monkeypatch):
    conn = Conn(advances=False)
    gs, out = _run(monkeypatch, conn, dropped=True, known={10})
    assert conn.sent, "the request was sent"
    assert out.startswith("End turn request was not accepted")
    assert gs._known_unit_ids == {10}
    assert gs._pending_unit_ids is None
    assert gs._pending_end_turn is False


def test_after_a_dropped_request_a_new_unit_is_still_refused(stubs, monkeypatch):
    conn = Conn(advances=False)
    gs, _ = _run(monkeypatch, conn, dropped=True, known={10})
    out = asyncio.run(gs.skip_remaining_units())
    assert out.startswith("Refused: new military unit(s) not given orders yet (full moves): 12 UNIT_SOWAR")


def test_an_advanced_turn_commits_the_snapshot(stubs, monkeypatch):
    conn = Conn(advances=True)
    gs, _ = _run(monkeypatch, conn, known=None)
    assert conn.sent
    assert gs._known_unit_ids == {10, 12}
    assert gs._pending_unit_ids is None


def test_a_failed_read_disables_the_check_once_the_turn_advances(stubs, monkeypatch):
    conn = Conn(units=None, advances=True)
    gs, _ = _run(monkeypatch, conn, known={10})
    assert gs._known_unit_ids is None


def test_a_request_still_in_flight_commits_its_snapshot_when_the_turn_advances(stubs, monkeypatch):
    # Turn paused by a blocker on the first call; the retry sees the advance.
    conn = Conn(advances=True)
    conn.turn = 6
    gs, _ = _run(monkeypatch, conn, known={10}, pending={10, 12})
    assert conn.sent == []  # not re-sent
    assert gs._known_unit_ids == {10, 12}
    assert gs._pending_unit_ids is None


def test_a_request_still_in_flight_that_never_advances_commits_nothing(stubs, monkeypatch):
    conn = Conn(advances=False)
    gs, _ = _run(monkeypatch, conn, known={10}, pending={10, 12})
    assert gs._known_unit_ids == {10}
    assert gs._pending_unit_ids == {10, 12}  # kept for a later advance


def test_ids_are_read_before_the_request_and_staged_after_it():
    import inspect

    src = inspect.getsource(et.execute_end_turn)
    assert src.index("_read_unit_ids(gs)") < src.index("gs.conn.execute_write(lua)")
    assert src.index("gs.conn.execute_write(lua)") < src.index("gs._pending_unit_ids = unit_ids")
