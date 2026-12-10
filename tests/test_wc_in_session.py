"""World Congress already in session: queued votes are cast now, end_turn won't skip it."""

from __future__ import annotations

import asyncio

from civ_mcp.end_turn import _can_end_despite_blockers, _cast_wc_votes_if_in_session
from civ_mcp.game_state import GameState

WC_BLOCKER = [("ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION", "Vote")]


class FakeConn:
    def __init__(self, register: list[str], cast: list[str], can_end: bool = True):
        self.register = register
        self.cast = cast
        self.can_end = can_end
        self.writes: list[str] = []

    async def execute_write(self, lua: str, timeout: float = 5.0):
        self.writes.append(lua)
        if "OK:WC_VOTES_CAST" in lua:
            return self.cast
        if "WC_VOTER_REGISTERED" in lua:
            return self.register
        if "UI.CanEndTurn()" in lua:
            return ["CAN_END" if self.can_end else "CANNOT_END"]
        return []


def test_queue_casts_now_when_session_is_open() -> None:
    conn = FakeConn(["OK:WC_VOTER_REGISTERED"], ["OK:WC_VOTES_CAST|3|30"])
    result = asyncio.run(GameState(conn).queue_wc_votes([{"hash": 1}]))  # type: ignore[arg-type]
    assert result.startswith("WC_VOTES_CAST|3|30")
    assert "already in progress" in result


def test_queue_only_registers_before_the_session() -> None:
    conn = FakeConn(["OK:WC_VOTER_REGISTERED"], ["WC_NOT_IN_PROGRESS"])
    result = asyncio.run(GameState(conn).queue_wc_votes([{"hash": 1}]))  # type: ignore[arg-type]
    assert result == "WC_VOTER_REGISTERED"


def test_queue_does_not_cast_after_a_registration_error() -> None:
    conn = FakeConn(["ERR:UNSUPPORTED|no congress"], ["OK:WC_VOTES_CAST|3|30"])
    result = asyncio.run(GameState(conn).queue_wc_votes([{"hash": 1}]))  # type: ignore[arg-type]
    assert result.startswith("Error")
    assert len(conn.writes) == 1


def test_queue_flags_a_special_session() -> None:
    conn = FakeConn(["OK:WC_VOTER_REGISTERED"], ["WC_SPECIAL_SESSION"])
    result = asyncio.run(GameState(conn).queue_wc_votes([{"hash": 1}]))  # type: ignore[arg-type]
    assert "special session" in result


def test_end_turn_cast_stops_with_a_message() -> None:
    gs = GameState(FakeConn([], ["OK:WC_VOTES_CAST|2|10"]))  # type: ignore[arg-type]
    msg, voted = asyncio.run(_cast_wc_votes_if_in_session(gs))
    assert voted and msg and "2 resolution(s)" in msg and "10 favor" in msg


def test_end_turn_cast_already_voted_proceeds() -> None:
    gs = GameState(FakeConn([], ["WC_ALREADY_VOTED"]))  # type: ignore[arg-type]
    assert asyncio.run(_cast_wc_votes_if_in_session(gs)) == (None, True)


def test_end_turn_cast_without_voter_is_unvoted() -> None:
    gs = GameState(FakeConn([], ["WC_NO_VOTER"]))  # type: ignore[arg-type]
    assert asyncio.run(_cast_wc_votes_if_in_session(gs)) == (None, False)


def test_can_end_turn_ignored_for_unvoted_session() -> None:
    conn = FakeConn([], [], can_end=True)
    gs = GameState(conn)  # type: ignore[arg-type]
    assert asyncio.run(_can_end_despite_blockers(gs, WC_BLOCKER, True)) is False
    assert not any("UI.CanEndTurn()" in w for w in conn.writes)


def test_can_end_turn_still_used_for_other_blockers() -> None:
    gs = GameState(FakeConn([], [], can_end=True))  # type: ignore[arg-type]
    assert asyncio.run(_can_end_despite_blockers(gs, WC_BLOCKER, False)) is True
    gs = GameState(FakeConn([], [], can_end=False))  # type: ignore[arg-type]
    assert asyncio.run(_can_end_despite_blockers(gs, WC_BLOCKER, False)) is False
