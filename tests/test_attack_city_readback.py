"""attack_unit on an empty enemy city reads the garrison and owner, not unit kills."""

from __future__ import annotations

import asyncio

import pytest

from civ_mcp.game_state import (
    GameState,
    _attack_resolved,
    _extract_city_owner,
    _extract_city_owner_before,
)

RANGE_LINE = (
    "OK:RANGE_ATTACK|target:CITY_CENTER (TARSUS) at (6,4)|pre_hp:150/200"
    "|your HP:100|range:2 dist:2|from:4,4|city_owner:2"
)
MELEE_LINE = (
    "OK:MELEE_ATTACK|target:CITY_CENTER (TARSUS) at (6,4)|enemy HP:150 -> ?/200"
    "|your HP:100 -> ? CS:45|from:5,4|city_owner:2"
)
SAME_GARRISON = ["ATTACKER|100/100|4,4", "CITY_OWNER|2", "CITY_DEF|wall:0/0|garrison:150/200"]
HIT_GARRISON = ["ATTACKER|100/100|4,4", "CITY_OWNER|2", "CITY_DEF|wall:0/0|garrison:120/200"]


class FakeConn:
    """Serves the attack call, then a scripted sequence of followup reads."""

    def __init__(self, attack_line: str, followups: list[list[str]]):
        self.attack_line = attack_line
        self.followups = followups
        self.reads = 0

    async def execute_write(self, lua: str) -> list[str]:
        if "ESTIMATE|" in lua:
            return []
        if "ATTACKER|" in lua or "CITY_DEF" in lua:
            i = min(self.reads, len(self.followups) - 1)
            self.reads += 1
            return self.followups[i]
        return [self.attack_line]


@pytest.fixture
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def _gs(conn: FakeConn) -> GameState:
    gs = GameState(conn)  # type: ignore[arg-type]

    async def nop() -> str:
        return ""

    gs.dismiss_popup = nop  # type: ignore[method-assign]
    return gs


def test_ranged_hit_on_empty_city_reports_garrison_damage_and_owner(no_sleep) -> None:
    conn = FakeConn(RANGE_LINE, [SAME_GARRISON, HIT_GARRISON])
    out = asyncio.run(_gs(conn).attack_unit(1, 6, 4))
    assert "damage dealt:30" in out
    assert "city owner unchanged (2)" in out
    assert "Target eliminated" not in out
    assert "(killed)" not in out


def test_melee_capture_of_empty_city_reports_captured_not_killed(no_sleep) -> None:
    moved_in = [
        "ATTACKER|100/100|6,4",
        "CITY_OWNER|0",
        "CITY_DEF|wall:0/0|garrison:200/200",
    ]
    out = asyncio.run(_gs(FakeConn(MELEE_LINE, [moved_in])).attack_unit(1, 6, 4))
    assert "CITY CAPTURED (owner 2 -> 0)" in out
    assert "KILLED" not in out
    assert "Target eliminated" not in out


def test_melee_city_with_no_change_is_not_reported_as_killed(no_sleep) -> None:
    still_home = ["ATTACKER|100/100|5,4", "CITY_OWNER|2", "CITY_DEF|wall:0/0|garrison:150/200"]
    out = asyncio.run(_gs(FakeConn(MELEE_LINE, [still_home])).attack_unit(1, 6, 4))
    assert "Target eliminated" not in out
    assert "(killed)" not in out
    assert "city owner unchanged (2)" in out


def test_city_attack_resolves_on_garrison_change_only() -> None:
    assert not _attack_resolved(
        SAME_GARRISON, 0, 150, 100, (4, 4), city_target=True
    )
    assert _attack_resolved(HIT_GARRISON, 0, 150, 100, (4, 4), city_target=True)


def test_city_attack_with_no_garrison_line_is_not_resolved() -> None:
    assert not _attack_resolved(
        ["ATTACKER|100/100|4,4"], 0, 150, 100, (4, 4), city_target=True
    )


def test_owner_parsers_read_the_followup_and_the_result_tag() -> None:
    assert _extract_city_owner(["CITY_OWNER|0", "CITY_DEF|wall:0/0|garrison:1/2"]) == 0
    assert _extract_city_owner(["UNIT|UNIT_WARRIOR|10/10|owner:63"]) is None
    assert _extract_city_owner_before(RANGE_LINE) == 2
    assert _extract_city_owner_before("OK:RANGE_ATTACK|target:UNIT_WARRIOR") is None
