from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from civ_mcp.lua import models as lq
from civ_mcp.scripting import snapshot as sn


def _ov(turn=10):
    return lq.GameOverview(
        turn=turn, player_id=0, civ_name="Rome", leader_name="Trajan", gold=100.0,
        gold_per_turn=5.0, science_yield=10.0, culture_yield=4.0, faith=3.0,
        current_research="TECH_X", current_civic="CIVIC_Y", num_cities=2, num_units=3,
        era_name="Ancient", era_score=5, era_dark_threshold=9, era_golden_threshold=22,
        enabled_victories={"VICTORY_SCORE"},
    )


def _unit(uid, x, y, hp=100, cs=20, name="Warrior"):
    return lq.UnitInfo(
        unit_id=uid, unit_index=uid % 65536, name=name, unit_type="UNIT_WARRIOR",
        x=x, y=y, moves_remaining=2, max_moves=2, health=hp, max_health=100,
        combat_strength=cs,
    )


def _city(cid, name, x, y, **kw):
    base = dict(
        city_id=cid, name=name, x=x, y=y, population=3, food=0, production=0, gold=0,
        science=0, culture=0, faith=0, housing=0, amenities=0, turns_to_grow=5,
        currently_building="BUILDING_X", garrison_hp=200, garrison_max_hp=200,
        wall_hp=100, wall_max_hp=100,
    )
    base.update(kw)
    return lq.CityInfo(**base)


def _threat(uid, x, y, owner=63, name="Barbarian", cs=20, rs=0):
    return lq.ThreatInfo(
        unit_type="UNIT_SPEARMAN", x=x, y=y, hp=100, max_hp=100, combat_strength=cs,
        ranged_strength=rs, distance=3, owner_id=owner, owner_name=name, unit_id=uid,
    )


def _civ(pid, war=False, state="NEUTRAL", mil=100, met=True):
    return lq.CivInfo(
        player_id=pid, civ_name=f"Civ{pid}", leader_name="L", has_met=met,
        is_at_war=war, diplomatic_state=state, military_strength=mil, num_cities=4,
    )


class FakeConn:
    def __init__(self, lines):
        self.lines = lines
        self.space: list[str] = []
        self.codes: list[str] = []

    async def execute_read(self, code, timeout=5.0):
        self.codes.append(code)
        return self.lines

    async def execute_write(self, code, timeout=5.0):
        return self.space


class FakeGS:
    def __init__(self, units, cities, threats, civs, lines, turn=10):
        self._a = (units, cities, threats, civs)
        self.turn = turn
        self.conn = FakeConn(lines)

    async def get_game_identity(self):
        return ("rome", -5)

    async def get_game_overview(self):
        return _ov(self.turn)

    async def get_units(self):
        return self._a[0]

    async def get_cities(self):
        return self._a[1], ["unimproved"]

    async def get_threat_scan(self):
        return self._a[2]

    async def get_diplomacy(self):
        return self._a[3]

    async def get_notifications(self):
        return [lq.GameNotification(type_name="NOTIFICATION_X", message="hi", turn=10, x=0, y=0)]


def test_capture_shapes_and_distances():
    gs = FakeGS(
        [_unit(65536, 5, 5), _unit(65537, 6, 6, cs=0, name="Builder")],
        [_city(1, "Rome", 4, 4)],
        [_threat(7, 8, 8)],
        [_civ(1), _civ(2, met=False)],
        ["CT|1|63:7|3", "UT|65536|63:7|4", "junk", "---END---"],
    )
    snap = asyncio.run(sn.capture(gs))
    json.dumps(snap)
    assert snap["game_id"] == "rome_-5" and snap["turn"] == 10
    assert [c["player_id"] for c in snap["civs"]] == [1]
    assert snap["threats"][0]["key"] == "63:7"
    assert snap["distances"] == {
        "city_threat": [[1, "63:7", 3]],
        "unit_threat": [[65536, "63:7", 4]],
    }
    assert snap["notifications"] == [{"type_name": "NOTIFICATION_X", "message": "hi"}]
    assert "targets" not in snap["units"][0]
    code = gs.conn.codes[0]
    assert "GetPlotDistance" in code and "---END---" in code
    # civilian excluded from the unit x threat table
    assert "65537" not in code and "65536" in code and '"63:7",8,8' in code


def test_capture_no_threats_still_reads_map_info():
    gs = FakeGS(
        [_unit(65536, 5, 5)], [_city(1, "Rome", 4, 4)], [], [], ["MAP|84|54|1", "---END---"]
    )
    snap = asyncio.run(sn.capture(gs))
    assert len(gs.conn.codes) == 1 and "GetGridSize" in gs.conn.codes[0]
    assert snap["distances"] == {"city_threat": [], "unit_threat": []}
    assert snap["map"] == {"w": 84, "h": 54, "wrap_x": True}
    assert sn.build_report(snap, None, None)["map"] == snap["map"]


def test_map_info_missing_defaults():
    assert sn.parse_map(["---END---"]) == {"w": None, "h": None, "wrap_x": True}
    assert sn.parse_map(["MAP|10|8|0"])["wrap_x"] is False


def test_capture_distance_failure_is_recorded():
    gs = FakeGS([_unit(65536, 5, 5)], [_city(1, "Rome", 4, 4)], [_threat(7, 8, 8)], [], [])

    async def boom(code, timeout=5.0):
        raise RuntimeError("lua down")

    gs.conn.execute_read = boom
    snap = asyncio.run(sn.capture(gs))
    assert any("distances" in e for e in snap["errors"])


def _snap(turn=10, units=None, cities=None, threats=None, civs=None, dist=None):
    gs = FakeGS(
        units if units is not None else [_unit(65536, 5, 5)],
        cities if cities is not None else [_city(1, "Rome", 4, 4)],
        threats or [],
        civs or [],
        [],
        turn=turn,
    )
    snap = asyncio.run(sn.capture(gs))
    snap["distances"] = dist or snap["distances"]
    return snap


def test_report_no_prev_has_no_diff():
    rep = sn.build_report(_snap(), None, None)
    assert rep["ai_turn_diff"] == [] and rep["end_turn_events"] is None
    assert rep["overview"]["gold"] == 100.0 and rep["overview"]["era_golden"] == 22


def test_report_diff_kinds():
    prev = _snap(
        turn=9,
        units=[_unit(65536, 5, 5), _unit(65537, 6, 6)],
        cities=[
            _city(1, "Rome", 4, 4, loyalty=90.0),
            _city(2, "Ostia", 9, 9),
        ],
        civs=[_civ(1, mil=100), _civ(2, state="NEUTRAL")],
    )
    cur = _snap(
        turn=10,
        units=[_unit(65536, 5, 5, hp=60)],
        cities=[
            _city(1, "Rome", 4, 4, garrison_hp=150, wall_hp=50, loyalty=80.0,
                  loyalty_per_turn=-2.0, pillaged_districts=["DISTRICT_CAMPUS"]),
        ],
        threats=[_threat(7, 8, 8)],
        civs=[_civ(1, mil=130, war=True), _civ(2, state="UNFRIENDLY")],
    )
    rep = sn.build_report(cur, prev, (9, "Turn 9 events"))
    kinds = [d["kind"] for d in rep["ai_turn_diff"]]
    for k in ("UNIT_LOST", "UNIT_DAMAGED", "CITY_LOST", "CITY_DAMAGED", "PILLAGED",
              "LOYALTY", "NEW_WAR", "DIPLO_STATE", "NEW_THREAT", "RIVAL_MILITARY"):
        assert k in kinds, k
    assert rep["end_turn_events"] == "Turn 9 events"
    wires = {w["kind"] for w in rep["tripwires"]}
    assert {"NEW_WAR", "CITY_LOST", "CITY_DAMAGED"} <= wires


def test_report_diff_skipped_for_stale_prev_and_events():
    prev = _snap(turn=7)
    rep = sn.build_report(_snap(turn=10), prev, (7, "old"))
    assert rep["ai_turn_diff"] == [] and rep["end_turn_events"] is None


def test_rival_growth_threshold_not_tripped_at_20_percent():
    prev = _snap(turn=9, civs=[_civ(1, mil=100)])
    cur = _snap(turn=10, civs=[_civ(1, mil=120)])
    assert not [d for d in sn.build_report(cur, prev, None)["ai_turn_diff"] if d["kind"] == "RIVAL_MILITARY"]


def test_enemy_near_city_and_hot_zones():
    cur = _snap(
        threats=[_threat(7, 8, 8), _threat(8, 9, 9, owner=1, name="Civ1"),
                 _threat(9, 3, 3, cs=0, rs=0)],
        civs=[_civ(1, war=False)],
        units=[_unit(65536, 5, 5, hp=40)],
        cities=[_city(1, "Rome", 4, 4, wall_hp=10)],
        dist={
            "city_threat": [[1, "63:7", 3], [1, "1:8", 2], [1, "63:9", 1]],
            "unit_threat": [[65536, "63:7", 2], [65536, "1:8", 1]],
        },
    )
    rep = sn.build_report(cur, None, None)
    near = [w for w in rep["tripwires"] if w["kind"] == "ENEMY_NEAR_CITY"]
    # peaceful civ unit ignored; civilian-like (cs 0 rs 0) ignored; barb counted
    assert len(near) == 1 and near[0]["distance"] == 3 and (near[0]["x"], near[0]["y"]) == (8, 8)
    wounded = [w for w in rep["tripwires"] if w["kind"] == "WOUNDED_EXPOSED"]
    assert len(wounded) == 1 and wounded[0]["distance"] == 2
    assert any(w["kind"] == "CITY_DAMAGED" for w in rep["tripwires"])
    zones = rep["hot_zones"]
    assert {"x": 8, "y": 8, "r": 2, "why": "Barbarian UNIT_SPEARMAN"} in zones
    assert any(z["r"] == 3 and (z["x"], z["y"]) == (4, 4) for z in zones)
    assert not any((z["x"], z["y"]) == (9, 9) for z in zones)


def test_loyalty_risk():
    cur = _snap(cities=[_city(1, "Rome", 4, 4, loyalty=40.0, loyalty_per_turn=-3.0,
                              turns_to_loyalty_flip=6)])
    wires = sn.build_report(cur, None, None)["tripwires"]
    assert [w["kind"] for w in wires] == ["LOYALTY_RISK"]
    cur = _snap(cities=[_city(1, "Rome", 4, 4, loyalty_per_turn=-3.0, turns_to_loyalty_flip=20)])
    assert sn.build_report(cur, None, None)["tripwires"] == []


def test_idle_research_and_civic_tripwires():
    cur = _snap()
    assert sn.build_report(cur, None, None)["tripwires"] == []
    cur["overview"]["current_research"] = "None"
    wires = sn.build_report(cur, None, None)["tripwires"]
    assert [w["kind"] for w in wires] == ["NO_RESEARCH"]
    cur["overview"]["current_civic"] = "NONE"
    rep = sn.build_report(cur, None, None)
    assert [w["kind"] for w in rep["tripwires"]] == ["NO_RESEARCH", "NO_CIVIC"]
    lines = sn.render(rep).splitlines()
    assert lines[1].startswith("!! NO_RESEARCH") and lines[2].startswith("!! NO_CIVIC")


def test_missing_overview_research_is_not_a_tripwire():
    cur = _snap()
    cur["overview"] = {}
    assert sn.build_report(cur, None, None)["tripwires"] == []


def _era(cur, score, dark, left):
    cur["overview"].update(era_score=score, era_dark_threshold=dark, era_turns_left=left)
    return sn.build_report(cur, None, None)


def test_era_dark_risk_tripwire():
    rep = _era(_snap(), 161, 166, 8)
    wires = [w for w in rep["tripwires"] if w["kind"] == "ERA_DARK_RISK"]
    assert [w["msg"] for w in wires] == [
        "161 era score, 5 short of 166 (avoid Dark Age), era ends in 8 turns"
    ]
    text = sn.render(rep)
    assert text.splitlines()[1].startswith("!! ERA_DARK_RISK")
    assert "ends in 8 turns" in text
    assert rep["overview"]["era_turns_left"] == 8


def test_era_dark_risk_not_raised_when_safe_far_or_unknown():
    for score, dark, left in (
        (166, 166, 8),  # at the threshold
        (170, 166, 3),  # above it
        (161, 166, 11),  # era ends in more than 10 turns
        (161, 166, 10),  # boundary is inclusive: handled below
        (161, 166, 0),  # countdown not started / unknown
        (0, 0, 5),  # ruleset without era scores
    ):
        kinds = [w["kind"] for w in _era(_snap(), score, dark, left)["tripwires"]]
        assert ("ERA_DARK_RISK" in kinds) == (left == 10 and score == 161), (score, dark, left)
    assert "ends in" not in sn.render(_era(_snap(), 161, 166, 0))


def test_era_dark_risk_last_turn_message():
    msg = [w for w in _era(_snap(), 160, 166, 1)["tripwires"] if w["kind"] == "ERA_DARK_RISK"][0]["msg"]
    assert msg.endswith("era ends in 1 turn")


def test_capture_reads_space_race_and_survives_failure():
    gs = FakeGS([_unit(65536, 5, 5)], [_city(1, "Rome", 4, 4)], [], [], [])
    gs.conn.space = ["SPACEDONE|1|Japan|1,1,0,0|0|50", "---END---"]
    snap = asyncio.run(sn.capture(gs))
    assert snap["space"][0]["name"] == "Japan" and snap["space"][0]["count"] == 2
    json.dumps(snap)

    async def boom(code, timeout=5.0):
        raise RuntimeError("lua down")

    gs.conn.execute_write = boom
    snap = asyncio.run(sn.capture(gs))
    assert snap["space"] == [] and any(e.startswith("space:") for e in snap["errors"])


def test_store_roundtrip(tmp_path):
    st = sn.SnapshotStore(tmp_path / "snaps")
    assert st.load_pre_end_turn("rome_-5") is None
    assert st.load_end_turn_result("rome_-5") is None
    snap = _snap()
    st.save_pre_end_turn("rome_-5", snap)
    assert st.load_pre_end_turn("rome_-5")["turn"] == 10
    st.save_end_turn_result("rome_-5", 10, "text")
    assert st.load_end_turn_result("rome_-5") == (10, "text")
    (tmp_path / "snaps" / "pre_end_turn_rome_-5.json").write_text("{bad")
    assert st.load_pre_end_turn("rome_-5") is None


def test_render_compact_and_tripwires_first():
    cur = _snap(
        threats=[_threat(7, 8, 8)],
        cities=[_city(1, "Rome", 4, 4), _city(2, "Ostia", 9, 9, currently_building="NONE")],
        dist={"city_threat": [[1, "63:7", 3]], "unit_threat": []},
    )
    text = sn.render(sn.build_report(cur, None, None))
    lines = text.splitlines()
    assert lines[1].startswith("!! ENEMY_NEAR_CITY")
    assert "IDLE" in text and "Hot zones:" in text
    assert len(lines) < 60


def test_prev_two_turns_back_and_end_turn_text():
    prev = _snap(turn=8, units=[_unit(65536, 5, 5), _unit(65537, 6, 6)])
    cur = _snap(turn=10, units=[_unit(65536, 5, 5)])
    rep = sn.build_report(cur, prev, (8, "events"))
    assert rep["diff_since_turn"] == 8
    assert [d["kind"] for d in rep["ai_turn_diff"]] == ["UNIT_LOST"]
    assert rep["end_turn_events"] == "events"
    assert "Since T8" in sn.render(rep)
    # three turns back is too stale; so is the same turn
    assert sn.build_report(_snap(turn=11), prev, (8, "x"))["ai_turn_diff"] == []
    assert sn.build_report(_snap(turn=11), prev, (8, "x"))["end_turn_events"] is None
    assert sn.build_report(_snap(turn=8), prev, None)["diff_since_turn"] is None
    one = sn.build_report(_snap(turn=9), prev, None)
    assert one["diff_since_turn"] == 8
