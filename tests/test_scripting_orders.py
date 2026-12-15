from __future__ import annotations

import json
from contextlib import contextmanager

from civ_mcp.scripting import orders
from civ_mcp.scripting.errors import Abort


class FakeCiv:
    def __init__(self, tool_results=None, tasks=None, builders=None, lua_lines=None, queries=None):
        self.calls: list[tuple[str, dict]] = []
        self.results = tool_results or {}
        self.tasks = tasks or []
        self.builders = builders or []
        self.lua_lines = lua_lines or []
        self.queries = queries or {}
        self.lua_calls: list[str] = []
        self.aborted: list[dict] = []

    def tool(self, name, **params):
        self.calls.append((name, params))
        key = (name, params.get("item_name") or params.get("tech_or_civic"))
        res = self.results.get(key, self.results.get(name, "OK done"))
        if callable(res):
            res = res()
        return res

    def q(self, method, **params):
        return self.queries.get(method, [])

    def lua(self, code, context="gamecore", readonly=True):
        self.lua_calls.append(code)
        return self.lua_lines

    def builder_tasks(self):
        return {"tasks": self.tasks, "builders": self.builders}

    def snapshot(self):
        raise AssertionError("report should be supplied")

    @contextmanager
    def chain(self, label):
        try:
            yield
        except Abort as e:
            self.aborted.append({"label": label, "error": str(e)})


def _report(cities=None, units=None, research="", civic="CIVIC_X", zones=None):
    return {
        "turn": 12,
        "overview": {"research": research, "civic": civic},
        "cities": cities or [],
        "units": units or [],
        "hot_zones": zones or [],
    }


def _plan(tmp_path, **kw):
    p = orders.Plan.empty("rome_-5", tmp_path / "plan.json")
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def _entry(name, t="BUILDING"):
    return {"item_type": t, "item_name": name, "x": None, "y": None}


def test_plan_roundtrip_and_defaults(tmp_path):
    p = _plan(tmp_path, notes="hi", research_queue=["TECH_A"])
    assert not p.path.exists()
    p.save()
    q = orders.Plan.load("rome_-5", tmp_path / "plan.json")
    assert q.notes == "hi" and q.research_queue == ["TECH_A"]
    assert q.strategy["review_every"] == 5
    data = json.loads(p.path.read_text())
    assert data["game_id"] == "rome_-5" and data["builders"] == "auto"
    # missing file gives an empty plan
    assert orders.Plan.load("x", tmp_path / "nope.json").strategy["last_review_turn"] == 0


def test_review_due(tmp_path):
    p = _plan(tmp_path)
    p.strategy.update(review_every=5, last_review_turn=10)
    assert not orders.review_due(p, 14)
    assert orders.review_due(p, 15)


def test_city_queue_drops_errors_and_saves(tmp_path):
    civ = FakeCiv(tool_results={("set_city_production", "BUILDING_BAD"): "Error: nope"})
    plan = _plan(
        tmp_path,
        city_queues={"1": [_entry("BUILDING_BAD"), _entry("BUILDING_OK"), _entry("BUILDING_LATER")]},
        builders="manual",
    )
    rep = _report(cities=[
        {"city_id": 1, "name": "Rome", "building": "NONE"},
        {"city_id": 2, "name": "Ostia", "building": "BUILDING_X"},
        {"city_id": 3, "name": "Antium", "building": ""},
    ])
    lines = orders.apply_standing_orders(civ, plan, report=rep)
    sets = [c for c in civ.calls if c[0] == "set_city_production"]
    assert [c[1]["item_name"] for c in sets] == ["BUILDING_BAD", "BUILDING_OK"]
    assert all(c[1]["city_id"] == 1 for c in sets)
    assert any("DROP Rome" in ln for ln in lines) and any("SET Rome" in ln for ln in lines)
    assert any("IDLE Antium" in ln for ln in lines)
    saved = json.loads(plan.path.read_text())
    assert [e["item_name"] for e in saved["city_queues"]["1"]] == ["BUILDING_LATER"]


def test_city_reported_as_nothing_is_idle(tmp_path):
    # get_cities reports an idle city as "nothing", not None.
    civ = FakeCiv()
    plan = _plan(tmp_path, city_queues={"1": [_entry("UNIT_BUILDER")]}, builders="manual")
    rep = _report(cities=[{"city_id": 1, "name": "Arpinum", "building": "nothing"}])
    lines = orders.apply_standing_orders(civ, plan, report=rep)
    assert any("SET Arpinum" in ln for ln in lines)


def test_district_target_passed(tmp_path):
    civ = FakeCiv()
    e = {"item_type": "DISTRICT", "item_name": "DISTRICT_CAMPUS", "x": 4, "y": 5}
    plan = _plan(tmp_path, city_queues={"1": [e]}, builders="manual")
    orders.apply_standing_orders(
        civ, plan, report=_report(cities=[{"city_id": 1, "name": "R", "building": "NONE"}])
    )
    assert civ.calls[0][1]["target_x"] == 4 and civ.calls[0][1]["target_y"] == 5


def test_research_and_civic(tmp_path):
    civ = FakeCiv(tool_results={("set_research", "TECH_BAD"): "Error: already known"})
    plan = _plan(
        tmp_path,
        research_queue=["TECH_BAD", "TECH_GOOD", "TECH_NEXT"],
        civic_queue=["CIVIC_Z"],
        builders="manual",
    )
    orders.apply_standing_orders(civ, plan, report=_report(research="None", civic="NONE"))
    got = [(c[1]["tech_or_civic"], c[1]["category"]) for c in civ.calls]
    assert got == [("TECH_BAD", "tech"), ("TECH_GOOD", "tech"), ("CIVIC_Z", "civic")]
    assert plan.research_queue == ["TECH_NEXT"] and plan.civic_queue == []


def test_research_untouched_when_set(tmp_path):
    civ = FakeCiv()
    plan = _plan(tmp_path, research_queue=["TECH_A"], builders="manual")
    orders.apply_standing_orders(civ, plan, report=_report(research="TECH_X"))
    assert civ.calls == [] and plan.research_queue == ["TECH_A"]


def test_dry_run_does_not_mutate_or_save(tmp_path):
    civ = FakeCiv()
    plan = _plan(tmp_path, research_queue=["TECH_A"], builders="manual")
    orders.apply_standing_orders(civ, plan, report=_report(research=""), dry_run=True)
    assert plan.research_queue == ["TECH_A"] and not plan.path.exists()


def _t(x, y, imp="IMPROVEMENT_MINE", pri="normal", nb=-1):
    return {"x": x, "y": y, "improvement": imp, "priority": pri, "nearest_builder_id": nb}


def _b(uid, x, y, moves=2, charges=3):
    return {"unit_id": uid, "x": x, "y": y, "moves": moves, "charges": charges}


def test_builders_priority_once_each_and_hot_zone(tmp_path):
    civ = FakeCiv(
        tasks=[_t(1, 1, pri="normal"), _t(5, 5, pri="urgent", nb=10), _t(9, 9, pri="high"),
               _t(2, 2, pri="high", nb=11)],
        builders=[_b(10, 5, 5), _b(11, 0, 0, moves=0), _b(12, 8, 8)],
        lua_lines=["HIT|9|9", "HOTZONE_OK"],
    )
    plan = _plan(tmp_path)
    lines = orders.apply_standing_orders(civ, plan, report=_report(zones=[{"x": 9, "y": 9, "r": 2, "why": "b"}]))
    ua = [c[1] for c in civ.calls if c[0] == "unit_action"]
    # urgent: builder 10 is on the tile -> improve; hot-zone task skipped;
    # task (2,2) wants moveless builder 11 so falls to nearest free builder 12
    assert ua[0] == {
        "unit_id": 10, "action": "improve", "improvement": "IMPROVEMENT_MINE",
        "target_x": 5, "target_y": 5,
    }
    assert ua[1]["unit_id"] == 12 and ua[1]["action"] == "move" and (ua[1]["target_x"], ua[1]["target_y"]) == (2, 2)
    assert len(ua) == 2  # no builders left for the normal task
    assert any("hot zone" in ln for ln in lines)
    assert len(civ.lua_calls) == 1


def test_builders_repair_unknown_and_unit_order_and_hot_builder(tmp_path):
    civ = FakeCiv(
        tasks=[_t(5, 5, imp="REPAIR", pri="urgent", nb=10), _t(6, 6, imp="UNKNOWN", pri="high"),
               _t(3, 3, imp="IMPROVEMENT_FARM", nb=11), _t(4, 4, imp="IMPROVEMENT_MINE", nb=12)],
        builders=[_b(10, 5, 5), _b(11, 3, 3), _b(12, 4, 4), _b(13, 9, 9)],
        lua_lines=["HIT|9|9", "HOTZONE_OK"],
    )
    plan = _plan(tmp_path, unit_orders={"11": {"type": "fortify"}})
    rep = _report(
        units=[_unit(11, 3, 3)], zones=[{"x": 9, "y": 9, "r": 1, "why": "b"}]
    )
    lines = orders.apply_standing_orders(civ, plan, report=rep)
    ua = [c[1] for c in civ.calls if c[0] == "unit_action"]
    # REPAIR on the tile uses action=repair with no improvement
    assert ua[0] == {"unit_id": 10, "action": "repair"}
    assert any("UNKNOWN" in ln and "SKIP" in ln for ln in lines)
    # builder 11 has a unit order (only its fortify order acts), so the farm task
    # goes to another builder; builder 13 stands in the hot zone and is never used
    builder_calls = [u for u in ua if u.get("improvement") or u.get("action") == "move"]
    assert all(u["unit_id"] not in (11, 13) for u in builder_calls)
    assert any(u["unit_id"] == 12 and u.get("target_x") == 3 for u in builder_calls)
    assert any("builder 13" in ln and "hot zone" in ln for ln in lines)
    assert any("builder 11" in ln and "unit order" in ln for ln in lines)


def test_hot_zone_fallback_when_lua_not_ok(tmp_path):
    # No HOTZONE_OK line: fall back to the conservative box test (over-reports).
    civ = FakeCiv(tasks=[_t(8, 8)], builders=[_b(10, 8, 8)], lua_lines=["---END---"])
    lines = orders.apply_standing_orders(
        civ, _plan(tmp_path), report=_report(zones=[{"x": 9, "y": 9, "r": 2, "why": "b"}])
    )
    assert not [c for c in civ.calls if c[0] == "unit_action"]
    assert any("hot zone" in ln for ln in lines)


def test_builders_manual_skips(tmp_path):
    civ = FakeCiv(tasks=[_t(1, 1)], builders=[_b(10, 1, 1)])
    orders.apply_standing_orders(civ, _plan(tmp_path, builders="manual"), report=_report())
    assert civ.calls == []


def _unit(uid, x, y, moves=2):
    return {"unit_id": uid, "x": x, "y": y, "moves": moves}


def test_unit_orders(tmp_path):
    civ = FakeCiv(lua_lines=["HOTZONE_OK"])
    plan = _plan(
        tmp_path,
        builders="manual",
        unit_orders={
            "100": {"type": "march", "x": 9, "y": 9, "then": "fortify"},
            "101": {"type": "march", "x": 3, "y": 3, "then": "alert"},
            "102": {"type": "march", "x": 4, "y": 4, "then": None},
            "103": {"type": "fortify"},
            "999": {"type": "march", "x": 1, "y": 1, "then": None},
            "104": {"type": "march", "x": 7, "y": 7, "then": None},
        },
    )
    rep = _report(units=[_unit(100, 2, 2), _unit(101, 3, 3), _unit(102, 3, 2),
                         _unit(103, 5, 5), _unit(104, 1, 1, moves=0)])
    lines = orders.apply_standing_orders(civ, plan, report=rep)
    ua = {c[1]["unit_id"]: c[1] for c in civ.calls}
    assert ua[100]["action"] == "move" and (ua[100]["target_x"], ua[100]["target_y"]) == (9, 9)
    assert ua[101] == {"unit_id": 101, "action": "alert"}
    assert ua[102]["action"] == "move"
    assert ua[103] == {"unit_id": 103, "action": "fortify"}
    assert 104 not in ua
    assert set(plan.unit_orders) == {"100", "102", "104"}
    assert any("999" in ln and "no longer exists" in ln for ln in lines)
    saved = json.loads(plan.path.read_text())
    assert set(saved["unit_orders"]) == {"100", "102", "104"}


def test_march_skipped_in_hot_zone(tmp_path):
    civ = FakeCiv(lua_lines=["HIT|9|9", "HOTZONE_OK"])
    plan = _plan(tmp_path, builders="manual", unit_orders={"100": {"type": "march", "x": 9, "y": 9}})
    lines = orders.apply_standing_orders(
        civ, plan, report=_report(units=[_unit(100, 2, 2)], zones=[{"x": 9, "y": 9, "r": 2, "why": "b"}])
    )
    assert civ.calls == [] and any("hot zone" in ln for ln in lines)
    assert "100" in plan.unit_orders


def test_render_plan_and_digest(tmp_path):
    plan = _plan(tmp_path)
    plan.strategy["victory_shortlist"] = [{"type": "science", "confidence": 60, "evidence": "campus"}]
    plan.strategy["closing_doors"] = [
        {"item": "religion", "deadline_turn": 50, "decision": "undecided", "note": ""},
        {"item": "wonders", "deadline_turn": 200, "decision": "undecided", "note": ""},
    ]
    plan.strategy["commit_window"] = {"from_turn": 40, "to_turn": 60, "committed": None}
    plan.strategy["last_review_turn"] = 38
    text = orders.render_plan(plan)
    assert "science 60%" in text and "religion by T50" in text

    class DigestCiv(FakeCiv):
        def identity(self):
            return {"game_id": "rome_-5", "turn": 45, "civ": "rome", "seed": -5}

        def overview(self):
            return {"gold": 10, "gold_per_turn": 2, "science_yield": 5, "culture_yield": 3,
                    "num_cities": 4, "current_research": "TECH_X", "era_name": "Ancient", "era_score": 3}

    civ = DigestCiv(tool_results={"get_victory_progress": "VICTORY\nline", "get_diplomacy": "\n".join(f"d{i}" for i in range(100))})
    out = orders.review_digest(civ, plan=plan)
    assert "DOOR religion: deadline T50 in 5 turns" in out
    assert "wonders" in out and "DOOR wonders" not in out
    assert "Commit window OPEN: DECIDE NOW" in out
    assert "REVIEW DUE" in out
    assert "VICTORY" in out and "more lines" in out


def _civ_row(pid, name, **kw):
    row = {
        "player_id": pid, "civ_name": name, "has_met": True, "is_at_war": False,
        "diplomatic_state": "NEUTRAL", "has_delegation": False, "has_embassy": False,
        "available_actions": [],
    }
    row.update(kw)
    return row


class DiploCiv(FakeCiv):
    def identity(self):
        return {"game_id": "rome_-5", "turn": 45}

    def overview(self):
        return {}


def test_digest_diplomacy_block_lists_sends(tmp_path):
    rows = [
        _civ_row(3, "Egypt", available_actions=["DIPLOMATIC_DELEGATION", "DECLARE_FRIENDSHIP"]),
        _civ_row(5, "Persia", diplomatic_state="FRIENDLY", available_actions=["RESIDENT_EMBASSY"]),
        _civ_row(7, "Sumeria", has_delegation=True, diplomatic_state="DECLARED_FRIEND"),
        _civ_row(8, "Gaul", is_at_war=True),
        _civ_row(9, "Unmet", has_met=False),
    ]
    civ = DiploCiv(queries={"get_diplomacy": rows})
    lines = orders.review_digest(civ, plan=_plan(tmp_path)).splitlines()
    start = lines.index("Diplomacy:") + 1
    block = lines[start : lines.index("-- Diplomacy --")]
    assert "- send DIPLOMATIC_DELEGATION (25g) to Egypt (player 3)" in block
    assert "- send RESIDENT_EMBASSY (50g) to Persia (player 5)" in block
    assert "- send DECLARE_FRIENDSHIP to Persia (player 5), unless a war target" in block
    assert not any("Sumeria" in ln or "Gaul" in ln or "Unmet" in ln for ln in block)
    assert "Diplomacy: nothing pending" not in lines


def test_digest_diplomacy_nothing_pending(tmp_path):
    civ = DiploCiv(queries={"get_diplomacy": [_civ_row(3, "Egypt", has_embassy=True)]})
    out = orders.review_digest(civ, plan=_plan(tmp_path))
    assert "Diplomacy: nothing pending" in out.splitlines()


def test_digest_diplomacy_failure_is_reported_not_fatal(tmp_path):
    class Broken(DiploCiv):
        def q(self, method, **params):
            raise orders.helpers.Abort("daemon busy")

    out = orders.review_digest(Broken(), plan=_plan(tmp_path))
    assert "Diplomacy: unavailable (daemon busy)" in out
    assert "-- Victory progress --" in out


class BoomCiv(FakeCiv):
    def tool(self, name, **params):
        self.calls.append((name, params))
        raise orders.helpers.Abort("daemon down")


def test_research_kept_when_call_raises(tmp_path):
    civ = BoomCiv()
    plan = _plan(tmp_path, research_queue=["TECH_A"], civic_queue=["CIVIC_B"], builders="manual")
    orders.apply_standing_orders(civ, plan, report=_report(research="None", civic="None"))
    assert plan.research_queue == ["TECH_A"] and plan.civic_queue == ["CIVIC_B"]
    assert len(civ.aborted) == 2


def test_march_arrival_keeps_order_when_then_fails(tmp_path):
    civ = FakeCiv(tool_results={"unit_action": "Error: cannot fortify"})
    plan = _plan(
        tmp_path, builders="manual",
        unit_orders={"100": {"type": "march", "x": 3, "y": 3, "then": "fortify"}},
    )
    lines = orders.apply_standing_orders(civ, plan, report=_report(units=[_unit(100, 3, 3)]))
    assert "100" in plan.unit_orders
    assert any("order kept" in ln for ln in lines)
    civ2 = FakeCiv()
    orders.apply_standing_orders(civ2, plan, report=_report(units=[_unit(100, 3, 3)]))
    assert "100" not in plan.unit_orders


def test_cheb_wraps_with_map_info():
    wrap = {"w": 40, "h": 20, "wrap_x": True}
    assert orders._cheb(1, 5, 39, 5) == 38
    assert orders._cheb(1, 5, 39, 5, wrap) == 2
    assert orders._cheb(1, 5, 39, 5, {"w": 40, "h": 20, "wrap_x": False}) == 38
    assert orders._cheb(1, 5, 39, 5, {"w": None, "wrap_x": True}) == 38


def test_builder_pick_uses_wrap(tmp_path):
    civ = FakeCiv(
        tasks=[_t(1, 5)], builders=[_b(10, 20, 5), _b(11, 39, 5)], lua_lines=["HOTZONE_OK"]
    )
    rep = _report()
    rep["map"] = {"w": 40, "h": 20, "wrap_x": True}
    orders.apply_standing_orders(civ, _plan(tmp_path), report=rep)
    ua = [c[1] for c in civ.calls if c[0] == "unit_action"]
    assert ua[0]["unit_id"] == 11


def test_flooded_tasks_are_never_dispatched(tmp_path):
    civ = FakeCiv(
        tasks=[_t(5, 5, pri="flooded", nb=10), _t(6, 6, imp="REPAIR", pri="flooded"),
               _t(7, 7, pri="submerged")],
        builders=[_b(10, 5, 5)],
        lua_lines=["HOTZONE_OK"],
    )
    lines = orders.apply_standing_orders(civ, _plan(tmp_path), report=_report())
    assert not [c for c in civ.calls if c[0] == "unit_action"]
    assert not any("builder" in ln for ln in lines)
