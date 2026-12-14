"""end_turn snapshot diff: charge units spent vs units actually killed."""

from __future__ import annotations

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState


def _unit(uid: int, name: str, utype: str, charges: int = 0) -> lq.UnitInfo:
    return lq.UnitInfo(
        unit_id=uid,
        unit_index=uid,
        name=name,
        unit_type=utype,
        x=59,
        y=15,
        moves_remaining=2,
        max_moves=2,
        health=100,
        max_health=100,
        build_charges=charges,
    )


def _city(cid: int, name: str, x: int, y: int) -> lq.CitySnapshot:
    return lq.CitySnapshot(
        city_id=cid, name=name, population=1, currently_building="", x=x, y=y
    )


def _snap(*units: lq.UnitInfo, cities: tuple[lq.CitySnapshot, ...] = ()) -> lq.TurnSnapshot:
    return lq.TurnSnapshot(
        turn=110,
        units={u.unit_id: u for u in units},
        cities={c.city_id: c for c in cities},
        current_research="",
        current_civic="",
    )


def _threat(x: int, y: int) -> lq.ThreatInfo:
    return lq.ThreatInfo(
        unit_type="UNIT_WARRIOR",
        x=x,
        y=y,
        hp=100,
        max_hp=100,
        combat_strength=20,
        ranged_strength=0,
        distance=3,
        owner_id=63,
        owner_name="Barbarian",
    )


def test_builder_with_last_charge_without_threat_data_is_hedged() -> None:
    before = _snap(_unit(1, "Builder", "UNIT_BUILDER", charges=1))
    events = GameState._diff_snapshots(before, _snap())
    assert len(events) == 1
    ev = events[0]
    assert "was killed" not in ev.message
    assert "likely used its last charge; verify it was not captured" in ev.message
    assert "(59,15)" in ev.message
    assert ev.priority == 2


def test_builder_with_last_charge_and_no_hostile_nearby_is_benign() -> None:
    before = _snap(_unit(1, "Builder", "UNIT_BUILDER", charges=1))
    events = GameState._diff_snapshots(before, _snap(), [_threat(70, 15)])
    assert events[0].priority == 3
    assert "no hostile nearby" in events[0].message


def test_builder_vanishing_near_a_threat_is_a_likely_loss() -> None:
    before = _snap(_unit(1, "Builder", "UNIT_BUILDER", charges=1))
    events = GameState._diff_snapshots(before, _snap(), [_threat(61, 15)])
    assert events[0].priority == 1
    assert "likely killed or captured" in events[0].message


def test_great_person_with_one_charge_vanishing_is_killed() -> None:
    before = _snap(_unit(4, "Great Scientist", "UNIT_GREAT_SCIENTIST", charges=1))
    events = GameState._diff_snapshots(before, _snap(), [_threat(70, 15)])
    assert "was killed!" in events[0].message
    assert events[0].priority == 1


def test_hex_distance_odd_r() -> None:
    from civ_mcp.game_state import _hex_distance

    assert _hex_distance(59, 15, 59, 15) == 0
    assert _hex_distance(59, 15, 60, 15) == 1
    # Odd row 15 is shifted right: its north neighbors are x=59 and x=60
    assert _hex_distance(59, 15, 59, 16) == 1
    assert _hex_distance(59, 15, 60, 16) == 1
    assert _hex_distance(59, 15, 58, 16) == 2


def test_unit_without_charges_is_still_reported_killed() -> None:
    before = _snap(_unit(2, "Warrior", "UNIT_WARRIOR"))
    events = GameState._diff_snapshots(before, _snap())
    assert len(events) == 1
    assert "was killed! Last seen at (59,15)" in events[0].message
    assert events[0].priority == 1


def test_builder_with_several_charges_vanishing_is_a_loss() -> None:
    before = _snap(_unit(3, "Builder", "UNIT_BUILDER", charges=2))
    events = GameState._diff_snapshots(before, _snap())
    assert "was killed" in events[0].message


def test_settler_that_founded_a_city_is_not_killed() -> None:
    settler = _unit(5, "Settler", "UNIT_SETTLER")
    after = _snap(cities=(_city(9, "Brundisium", 59, 15),))
    events = GameState._diff_snapshots(_snap(settler), after)
    unit_events = [e for e in events if e.category == "unit"]
    assert len(unit_events) == 1
    assert "founded Brundisium at (59,15)" in unit_events[0].message
    assert unit_events[0].priority == 3


def test_settler_vanishing_away_from_any_city_is_killed() -> None:
    settler = _unit(5, "Settler", "UNIT_SETTLER")
    after = _snap(cities=(_city(9, "Elsewhere", 40, 15),))
    events = GameState._diff_snapshots(_snap(settler), after)
    assert "was killed!" in [e for e in events if e.category == "unit"][0].message
