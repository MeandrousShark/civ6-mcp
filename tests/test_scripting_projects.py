"""Builder project march and dump, user-controlled units, civ skip."""

from __future__ import annotations

import argparse
from contextlib import contextmanager

import pytest

import civ_mcp.lua as lq
from civ_mcp.scripting import cli, helpers, orders, projects
from civ_mcp.scripting.errors import Abort
from test_scripting_orders import _plan, _report

# ---------------------------------------------------------------------------
# get_project_sites Lua
# ---------------------------------------------------------------------------

SITES = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
local function unit(id, owner, t, x, y, ch, mv)
    return {GetID = function() return id end, GetOwner = function() return owner end,
            GetType = function() return t end, GetX = function() return x end, GetY = function() return y end,
            GetBuildCharges = function() return ch end, GetMovesRemaining = function() return mv end}
end
UNITS = {
    unit(100, 0, 1, 10, 10, 3, 2),   -- builder on Rome's spaceport
    unit(101, 0, 1, 20, 20, 2, 2),   -- builder far away
    unit(102, 0, 2, 11, 10, 0, 2),   -- settler next to the spaceport
    unit(103, 0, 3, 9, 10, 0, 2),    -- our tank next to the spaceport (builder can share)
    unit(104, 5, 1, 10, 11, 3, 2),   -- foreign builder next to it
}
GameInfo = {
    Units = {[1] = {UnitType = "UNIT_BUILDER", FormationClass = "FORMATION_CLASS_CIVILIAN"},
             [2] = {UnitType = "UNIT_SETTLER", FormationClass = "FORMATION_CLASS_CIVILIAN"},
             [3] = {UnitType = "UNIT_TANK", FormationClass = "FORMATION_CLASS_LAND_COMBAT"}},
    Projects = {[700] = {ProjectType = "PROJECT_LAUNCH_MARS_BASE", Index = 4, PrereqDistrict = "DISTRICT_SPACEPORT"},
                [701] = {ProjectType = "PROJECT_CARBON_RECAPTURE", Index = 5}},
    Districts = {[1] = {DistrictType = "DISTRICT_SPACEPORT"}, [2] = {DistrictType = "DISTRICT_CAMPUS"}},
    DistrictReplaces = function() return function() return nil end end,
}
local function district(t, x, y, done)
    return {GetType = function() return t end, GetX = function() return x end, GetY = function() return y end,
            IsComplete = function() return done end}
end
local function city(id, name, hash, districts)
    return {GetID = function() return id end, GetName = function() return name end,
            GetBuildQueue = function() return {
                GetCurrentProductionTypeHash = function() return hash end,
                GetProjectProgress = function() return 500 end,
                GetProjectCost = function() return 1500 end} end,
            GetDistricts = function() return {Members = function() return ipairs(districts) end} end}
end
CITIES = {
    city(1, "Rome", 700, {district(2, 12, 12, true), district(1, 10, 10, true)}),
    city(2, "Ostia", 701, {}),
    city(3, "Antium", 0, {}),
}
local plots = {}
local function plot(x, y, owner, water)
    local p = {GetX = function() return x end, GetY = function() return y end,
               GetOwner = function() return owner end, IsWater = function() return water end,
               IsImpassable = function() return false end}
    plots[x .. "," .. y] = p
    return p
end
plot(10, 10, 0, false)
local adj = {plot(11, 10, 0, false), plot(9, 10, 0, false), plot(10, 11, 0, false),
             plot(10, 9, 0, true), plot(11, 9, 3, false), plot(9, 11, 0, false)}
Map = {
    GetPlot = function(x, y) return plots[x .. "," .. y] end,
    GetAdjacentPlot = function(x, y, d) return adj[d + 1] end,
    GetPlotDistance = function(ax, ay, bx, by) return math.max(math.abs(ax - bx), math.abs(ay - by)) end,
}
Units = {GetUnitsInPlot = function(p)
    local out = {}
    for _, u in ipairs(UNITS) do if u.GetX() == p:GetX() and u.GetY() == p:GetY() then out[#out + 1] = u end end
    return out
end}
Players = {[0] = {
    GetCities = function() return {Members = function() return ipairs(CITIES) end} end,
    GetUnits = function()
        local mine = {}
        for _, u in ipairs(UNITS) do if u.GetOwner() == 0 then mine[#mine + 1] = u end end
        return {Members = function() return ipairs(mine) end}
    end,
}}
"""


def test_project_sites_query():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(SITES)
    lua.execute(lq.build_project_sites_query())
    data = lq.parse_project_sites(lines)
    rome, ostia = data["sites"]
    assert (rome["city"], rome["project"], rome["x"], rome["y"]) == ("Rome", "PROJECT_LAUNCH_MARS_BASE", 10, 10)
    assert rome["occupants"] == [{"unit_id": 100, "mine": True, "builder": True, "charges": 3, "moves": 2.0}]
    # settler, foreign builder, water and foreign-owned tiles are out; the tank's tile is fine
    assert rome["free_adjacent"] == [[9, 10], [9, 11]]
    assert rome["distances"] == {"100": 0, "101": 10}
    assert ostia["x"] is None and ostia["note"] == "project has no district"
    assert [b["unit_id"] for b in data["builders"]] == [100, 101]


# ---------------------------------------------------------------------------
# dump_projects with a fake client
# ---------------------------------------------------------------------------


class ProjCiv:
    def __init__(self, sites, builders, paths=None, after=None, dump_result=None):
        self.data = {"sites": sites, "builders": builders, "royal_society": True}
        self.after = after
        self.paths = paths or {}
        self.dump_result = dump_result or "PROJECT_PRODUCTION|Rome X: 500/1500 -> 950/1500 (+450), all charges spent"
        self.calls: list[tuple[str, dict]] = []
        self.queries: list[tuple[str, dict]] = []
        self.aborted: list[dict] = []

    def q(self, method, **params):
        self.queries.append((method, params))
        if method == "get_project_sites":
            n = sum(1 for m, _ in self.queries if m == "get_project_sites")
            return self.after if (n > 1 and self.after is not None) else self.data
        if method == "get_pathing_estimate":
            return {"turns": self.paths.get(params["unit_index"], -1)}
        raise AssertionError(method)

    def tool(self, name, **params):
        self.calls.append((name, params))
        if params.get("action") == "project_production":
            return self.dump_result
        return "OK moving"

    @contextmanager
    def chain(self, label):
        try:
            yield
        except Abort as e:
            self.aborted.append({"label": label, "error": str(e)})


def _site(**kw):
    s = {
        "city_id": 1, "city": "Rome", "project": "PROJECT_X", "progress": 500, "cost": 1500,
        "x": 10, "y": 10, "note": "", "occupants": [], "free_adjacent": [[9, 10]], "distances": {},
    }
    s.update(kw)
    return s


def _b(uid, x, y, moves=2.0, charges=3, max_moves=2.0):
    return {"unit_id": uid, "x": x, "y": y, "charges": charges, "moves": moves, "max_moves": max_moves}


def _occ(uid, mine=True, builder=True, charges=3, moves=2.0):
    return {"unit_id": uid, "mine": mine, "builder": builder, "charges": charges, "moves": moves}


def test_builder_on_tile_dumps():
    civ = ProjCiv([_site(occupants=[_occ(100)])], [_b(100, 10, 10)])
    lines, used = projects.dump_projects(civ)
    assert used == {100}
    assert civ.calls == [("unit_action", {"unit_id": 100, "action": "project_production"})]
    assert lines == ["DUMPED Rome PROJECT_X 500/1500 -> 950/1500: builder 100"]


def test_dump_refusal_is_not_dumped():
    civ = ProjCiv([_site(occupants=[_occ(100)])], [_b(100, 10, 10)], dump_result="Error: CANNOT_DUMP|once per city")
    lines, _ = projects.dump_projects(civ)
    assert lines == ["NOT DUMPED Rome PROJECT_X 500/1500: builder 100 (Error: CANNOT_DUMP|once per city)"]
    long = "Error: CANNOT_DUMP|" + "reason " * 40 + "END"
    civ = ProjCiv([_site(occupants=[_occ(100)])], [_b(100, 10, 10)], dump_result=long)
    assert projects.dump_projects(civ)[0] == [f"NOT DUMPED Rome PROJECT_X 500/1500: builder 100 ({long})"]
    civ = ProjCiv([_site(occupants=[_occ(100)])], [_b(100, 10, 10)], dump_result="PROJECT_PRODUCTION_UNCONFIRMED|x")
    assert projects.dump_projects(civ)[0][0].startswith("NOT DUMPED")


def test_nearest_reachable_builder_marches_then_dumps_on_arrival():
    sites = [_site(distances={"101": 2, "102": 1})]
    after = {"sites": [_site(occupants=[_occ(101, moves=1.0)])], "builders": []}
    # 102 is nearer but can't get there in time; 101 arrives this turn
    civ = ProjCiv(sites, [_b(101, 12, 10), _b(102, 11, 11)], paths={101: 0, 102: 4}, after=after)
    lines, used = projects.dump_projects(civ)
    assert used == {101}
    assert civ.calls[0] == ("unit_action", {"unit_id": 101, "action": "move", "target_x": 10, "target_y": 10})
    assert civ.calls[1] == ("unit_action", {"unit_id": 101, "action": "project_production"})
    assert lines[0] == "MARCHING Rome PROJECT_X 500/1500: builder 101 -> the district, this turn"
    assert lines[1].startswith("DUMPED")


def test_occupied_district_sends_builder_next_to_it():
    sites = [_site(occupants=[_occ(55, builder=False, charges=0)], distances={"101": 3})]
    civ = ProjCiv(sites, [_b(101, 13, 10)], paths={101: 1})
    lines, _ = projects.dump_projects(civ, max_turns=2)
    assert civ.calls == [("unit_action", {"unit_id": 101, "action": "move", "target_x": 9, "target_y": 10})]
    assert "free tile (9,10) next to it, ~2 turn(s)" in lines[0]


def test_none_in_range_no_district_and_excluded():
    sites = [_site(distances={"101": 9}), _site(city_id=2, city="Ostia", x=None, y=None, note="no completed DISTRICT_SPACEPORT")]
    civ = ProjCiv(sites, [_b(101, 19, 10), _b(102, 10, 11)], paths={101: 5, 102: 0})
    lines, used = projects.dump_projects(civ, exclude=[102])
    assert used == set() and civ.calls == []
    assert lines == [
        "NONE Rome PROJECT_X 500/1500: no builder with charges within 2 turn(s)",
        "SKIP Ostia PROJECT_X 500/1500: no completed DISTRICT_SPACEPORT",
    ]


def test_dry_run_sends_nothing():
    sites = [_site(distances={"101": 2}), _site(city_id=2, city="Ostia", occupants=[_occ(100)], x=20, y=20)]
    civ = ProjCiv(sites, [_b(101, 12, 10), _b(100, 20, 20)], paths={101: 1})
    lines, _ = projects.dump_projects(civ, dry_run=True)
    assert civ.calls == []
    assert lines == [
        "PLAN MARCH Rome PROJECT_X 500/1500: builder 101 -> the district, ~2 turn(s)",
        "PLAN DUMP Ostia PROJECT_X 500/1500: builder 100 is on the district",
    ]


def test_user_builder_on_tile_blocks_instead_of_dumping():
    sites = [_site(occupants=[_occ(100)], free_adjacent=[])]
    civ = ProjCiv(sites, [_b(100, 10, 10)])
    lines, used = projects.dump_projects(civ, exclude=[100])
    assert civ.calls == [] and used == set()
    assert lines[0].startswith("BLOCKED Rome")


# ---------------------------------------------------------------------------
# Standing orders: user units and builders_to_projects
# ---------------------------------------------------------------------------


class OrdersCiv(ProjCiv):
    def __init__(self, *a, tasks=None, builders=None, unit_ids=None, **kw):
        super().__init__(*a, **kw)
        self.tasks, self.bt_builders = tasks or [], builders or []
        self.unit_ids = unit_ids  # None: the confirmed read fails

    def q(self, method, **params):
        if method == "get_unit_ids":
            if self.unit_ids is None:
                raise ValueError("unit id list incomplete")
            return self.unit_ids
        return super().q(method, **params)

    def builder_tasks(self):
        return {"tasks": self.tasks, "builders": self.bt_builders}

    def lua(self, code, context="gamecore", readonly=True):
        return []


def test_orders_leave_user_units_alone_and_drop_dead_ones(tmp_path):
    plan = _plan(
        tmp_path,
        user_units=[7, 8, 99],
        unit_orders={"7": {"type": "march", "x": 1, "y": 1}, "9": {"type": "fortify"}},
    )
    task = {"priority": "high", "x": 3, "y": 3, "improvement": "IMPROVEMENT_FARM", "nearest_builder_id": 8}
    civ = OrdersCiv(
        [], [], tasks=[task], builders=[{"unit_id": 8, "x": 0, "y": 0, "moves": 2, "charges": 3}],
        unit_ids=[7, 8, 9],
    )
    rep = _report(units=[
        {"unit_id": 7, "x": 0, "y": 0, "moves": 2},
        {"unit_id": 8, "x": 0, "y": 0, "moves": 2},
        {"unit_id": 9, "x": 0, "y": 0, "moves": 2},
    ])
    lines = orders.apply_standing_orders(civ, plan, report=rep)
    assert [c[1]["unit_id"] for c in civ.calls] == [9]
    assert "DROP user unit 99: no longer exists" in lines
    assert "SKIP builder 8: user-controlled" in lines
    assert "SKIP unit 7: user-controlled, order kept" in lines
    saved = orders.Plan.load("rome_-5", tmp_path / "plan.json")
    assert saved.user_units == [7, 8] and "7" in saved.unit_orders


def test_orders_send_builders_to_projects_first(tmp_path):
    plan = _plan(tmp_path, builders_to_projects=True)
    task = {"priority": "high", "x": 3, "y": 3, "improvement": "IMPROVEMENT_FARM", "nearest_builder_id": 100}
    civ = OrdersCiv(
        [_site(occupants=[_occ(100)])], [_b(100, 10, 10)],
        tasks=[task],
        builders=[{"unit_id": 100, "x": 10, "y": 10, "moves": 2, "charges": 3}],
    )
    lines = orders.apply_standing_orders(civ, plan, report=_report())
    assert [c[1]["action"] for c in civ.calls] == ["project_production"]
    assert any(ln.startswith("DUMPED Rome") for ln in lines)


def test_plan_roundtrip_and_render(tmp_path):
    p = _plan(tmp_path, user_units=[5], builders_to_projects=True)
    p.save()
    q = orders.Plan.load("rome_-5", tmp_path / "plan.json")
    assert q.user_units == [5] and q.builders_to_projects is True
    text = orders.render_plan(q)
    assert "User units (left alone): 5" in text and "Builders to projects: on" in text
    (tmp_path / "bad.json").write_text('{"user_units": ["x", 3, null]}')
    assert orders.Plan.load("g", tmp_path / "bad.json").user_units == [3]


# ---------------------------------------------------------------------------
# Helpers and CLI
# ---------------------------------------------------------------------------


class SkipCiv:
    def __init__(self, units, confirmed=True):
        self._units = units
        self.confirmed = confirmed
        self.calls: list[tuple[str, dict]] = []

    def q(self, method, **params):
        assert method == "get_unit_ids"
        if not self.confirmed:
            raise ValueError("unit id list incomplete")
        return [u["unit_id"] for u in self._units]

    def identity(self):
        return {"game_id": "rome_-5", "turn": 50}

    def units(self):
        return self._units

    def tool(self, name, **params):
        self.calls.append((name, params))
        return "Skipped 4 units"


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CIV_SCRIPTING_DIR", str(tmp_path))
    return tmp_path


def _saved_plan(user_units):
    p = orders.Plan.load("rome_-5")
    p.user_units = list(user_units)
    p.save()
    return p


def test_helpers_skip_rest_and_move_guard(state_dir):
    _saved_plan([7, 12])
    civ = SkipCiv([])
    assert helpers.user_units(civ) == {7, 12}
    helpers.skip_rest(civ, extra_exclude=[3])
    assert civ.calls == [("skip_remaining_units", {"exclude_ids": "3,7,12"})]
    with pytest.raises(Abort):
        helpers.move_and_verify(civ, 7, 1, 1)


def test_civ_skip_prunes_and_excludes(state_dir, monkeypatch, capsys):
    _saved_plan([7, 99])
    civ = SkipCiv([{"unit_id": 7}, {"unit_id": 8}])
    monkeypatch.setattr(cli, "_civ", lambda: civ)
    assert cli.cmd_skip(argparse.Namespace(exclude=[8])) == 0
    out = capsys.readouterr().out
    assert "DROP user unit 99: no longer exists" in out
    assert civ.calls == [("skip_remaining_units", {"exclude_ids": "7,8"})]
    assert orders.Plan.load("rome_-5").user_units == [7]


def test_plan_user_units_cli(state_dir, monkeypatch, capsys):
    _saved_plan([])
    monkeypatch.setattr(cli, "_civ", lambda: SkipCiv([]))
    parse = cli.build_parser().parse_args
    assert cli.cmd_plan(parse(["plan", "user-units", "add", "5", "6"])) == 0
    assert cli.cmd_plan(parse(["plan", "user-units", "remove", "5"])) == 0
    assert cli.cmd_plan(parse(["plan", "user-units"])) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "User units: 6"
    assert cli.cmd_plan(parse(["plan", "user-units", "add"])) == 2
    assert cli.cmd_plan(parse(["plan", "user-units", "add", "x"])) == 2


def test_plan_user_units_add_creates_missing_plan(state_dir, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_civ", lambda: SkipCiv([]))
    parse = cli.build_parser().parse_args
    assert not cli.paths.plan_path("rome_-5").exists()
    # remove/list and bad input keep saying there is no plan, and create nothing
    for argv in (["remove", "5"], [], ["add"], ["add", "x"]):
        with pytest.raises(SystemExit, match="no plan for rome_-5"):
            cli.cmd_plan(parse(["plan", "user-units", *argv]))
        assert not cli.paths.plan_path("rome_-5").exists()
    assert cli.cmd_plan(parse(["plan", "user-units", "add", "5", "6"])) == 0
    out = capsys.readouterr().out
    assert "created it" in out and out.splitlines()[-1] == "User units: 5, 6"
    assert orders.Plan.load("rome_-5").user_units == [5, 6]


def test_dump_projects_cli_parser():
    args = cli.build_parser().parse_args(["dump-projects", "--dry-run", "--max-turns", "3"])
    assert args.dry_run and args.max_turns == 3 and args.fn is cli.cmd_dump_projects


# ---------------------------------------------------------------------------
# Review fixes: global planning, Royal Society gate, BLOCKED/FINISHED results
# ---------------------------------------------------------------------------


class PathCiv(ProjCiv):
    """Pathing estimates keyed by (unit_index, x, y)."""

    def q(self, method, **params):
        if method == "get_pathing_estimate":
            self.queries.append((method, params))
            return {"turns": self.paths.get((params["unit_index"], params["target_x"], params["target_y"]), -1)}
        return super().q(method, **params)


def test_assignment_is_global_by_fewest_turns():
    rome = _site(city_id=1, city="Rome", x=10, y=10, distances={"1": 1, "2": 3})
    ostia = _site(city_id=2, city="Ostia", x=14, y=10, distances={"1": 3, "2": 9})
    # builder 1 reaches Ostia in 1 turn (est 0) and Rome in 2; builder 2 only Rome in 2
    paths = {(1, 10, 10): 1, (1, 14, 10): 0, (2, 10, 10): 1}
    civ = PathCiv([rome, ostia], [_b(1, 11, 10), _b(2, 13, 10)], paths=paths)
    lines, used = projects.dump_projects(civ, dry_run=True)
    assert used == {1, 2}
    assert lines == [
        "PLAN MARCH Rome PROJECT_X 500/1500: builder 2 -> the district, ~2 turn(s)",
        "PLAN MARCH Ostia PROJECT_X 500/1500: builder 1 -> the district, this turn",
    ]


def test_every_builder_in_hex_range_is_considered_and_far_ones_skipped():
    dist = {str(i): i for i in range(1, 7)}
    dist["50"] = 50
    builders = [_b(i, 10 + i, 10) for i in range(1, 7)] + [_b(50, 60, 10)]
    civ = PathCiv([_site(distances=dist)], builders, paths={(6, 10, 10): 1})
    lines, used = projects.dump_projects(civ, dry_run=True)
    assert used == {6}
    asked = {p["unit_index"] for m, p in civ.queries if m == "get_pathing_estimate"}
    assert asked == {1, 2, 3, 4, 5, 6}  # 50 tiles is past 2 turns even on railroads


def test_staging_tiles_share_one_reservation_set():
    occ = [_occ(77, builder=False, charges=0)]
    a = _site(city_id=1, city="Rome", occupants=occ, free_adjacent=[[9, 10], [9, 11]], distances={"1": 2})
    b = _site(city_id=2, city="Veii", x=8, y=10, occupants=occ, free_adjacent=[[9, 10]], distances={"2": 2})
    paths = {(2, 9, 10): 0, (1, 9, 10): 1, (1, 9, 11): 1}
    civ = PathCiv([a, b], [_b(1, 12, 10), _b(2, 7, 10)], paths=paths)
    lines, _ = projects.dump_projects(civ, dry_run=True)
    assert "builder 1 -> free tile (9,11) next to it" in lines[0]
    assert "builder 2 -> free tile (9,10) next to it" in lines[1]


def test_builder_on_a_district_stays_with_that_city():
    rome = _site(city_id=1, city="Rome", occupants=[_occ(1, moves=0.0)], distances={"1": 0})
    ostia = _site(city_id=2, city="Ostia", x=11, y=10, distances={"1": 1})
    civ = PathCiv([rome, ostia], [_b(1, 10, 10, moves=0.0)], paths={(1, 11, 10): 0})
    lines, used = projects.dump_projects(civ)
    assert used == {1} and civ.calls == []
    assert lines[0].startswith("WAITING Rome") and lines[1].startswith("NONE Ostia")


def test_dump_only_from_fresh_occupancy_and_once_per_builder():
    sites = [_site(distances={"101": 1})]
    after = {"sites": [_site()], "builders": [], "royal_society": True}  # not there yet
    civ = ProjCiv(sites, [_b(101, 11, 10)], paths={101: 0}, after=after)
    lines, _ = projects.dump_projects(civ)
    assert [c[1]["action"] for c in civ.calls] == ["move"]
    assert lines == ["MARCHING Rome PROJECT_X 500/1500: builder 101 -> the district, this turn"]


def test_no_royal_society_does_nothing():
    civ = ProjCiv([_site(occupants=[_occ(100)])], [_b(100, 10, 10)])
    civ.data["royal_society"] = False
    assert projects.dump_projects(civ) == ([projects.NO_ROYAL_SOCIETY], set())
    civ.data["royal_society"] = None
    lines, _ = projects.dump_projects(civ)
    assert lines[0].startswith("SKIP: could not confirm the Royal Society")
    assert civ.calls == [] and all(m == "get_project_sites" for m, _ in civ.queries)


def test_orders_skip_projects_without_royal_society(tmp_path):
    plan = _plan(tmp_path, builders_to_projects=True)
    civ = OrdersCiv([_site(occupants=[_occ(100)])], [_b(100, 10, 10)])
    civ.data["royal_society"] = False
    lines = orders.apply_standing_orders(civ, plan, report=_report())
    assert projects.NO_ROYAL_SOCIETY in lines and civ.calls == []


def test_blocked_move_is_blocked_not_marching():
    civ = ProjCiv([_site(distances={"101": 2})], [_b(101, 12, 10)], paths={101: 0})
    civ.tool = lambda name, **p: (civ.calls.append((name, p)), "MOVING_TO|10,10|from:12,10|now_at:12,10|BLOCKED (zoc)")[1]
    lines, _ = projects.dump_projects(civ)
    assert lines[0].startswith("BLOCKED Rome PROJECT_X 500/1500: builder 101 could not move")
    assert len(civ.calls) == 1


def test_finished_project_prints_finished():
    civ = ProjCiv(
        [_site(occupants=[_occ(100)])], [_b(100, 10, 10)],
        dump_result="PROJECT_PRODUCTION|Rome X: 1400/1500 -> X finished (left the queue), all charges spent",
    )
    assert projects.dump_projects(civ)[0] == ["FINISHED Rome PROJECT_X 500/1500: builder 100 completed the project"]


ROYAL = r"""
GameInfo.Buildings = {BUILDING_GOV_SCIENCE = {Index = 42}}
HAS = false
for _, c in ipairs(CITIES) do
    c.GetBuildings = function() return {HasBuilding = function(_, i) return HAS and i == 42 end} end
end
"""


@pytest.mark.parametrize("has, want", [(True, True), (False, False)])
def test_sites_query_reports_royal_society(has, want):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(SITES)
    lua.execute(ROYAL + f"HAS = {str(has).lower()}")
    lua.execute(lq.build_project_sites_query())
    assert lq.parse_project_sites(lines)["royal_society"] is want


def test_dump_lua_refuses_without_royal_society():
    lupa = pytest.importorskip("lupa.lua51")
    from test_project_production import FAKE

    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    lua.execute(
        'GameInfo.Buildings = {BUILDING_GOV_SCIENCE = {Index = 42}}\n'
        'local c = CityManager.GetCity()\n'
        'c.GetBuildings = function() return {HasBuilding = function() return false end} end'
    )
    lua.execute(lq.build_project_production(7))
    assert lines[0].startswith("ERR:NO_ROYAL_SOCIETY|")
    assert list(lua.eval("REQ").values()) == []


def test_user_units_fails_closed_and_does_not_cache(state_dir, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk gone")

    monkeypatch.setattr(orders.Plan, "load", classmethod(lambda cls, *a, **k: boom()))
    civ = SkipCiv([])
    with pytest.raises(Abort, match="user_units"):
        helpers.user_units(civ)
    assert getattr(civ, "_user_units", None) is None
    with pytest.raises(Abort):
        helpers.skip_rest(civ)
    with pytest.raises(Abort):
        helpers.move_and_verify(civ, 7, 1, 1)
    assert civ.calls == []


def test_prune_user_units_read_vs_unknown(tmp_path):
    plan = _plan(tmp_path, user_units=[7, 8])
    assert orders.prune_user_units(plan, None) == [] and plan.user_units == [7, 8]
    assert orders.prune_user_units(plan, []) == [
        "DROP user unit 7: no longer exists",
        "DROP user unit 8: no longer exists",
    ]
    assert plan.user_units == []


def test_orders_prune_only_after_confirmed_unit_read(tmp_path):
    plan = _plan(tmp_path, user_units=[7])
    # the snapshot says no units (e.g. a cut-off read), but nothing confirms it
    lines = orders.apply_standing_orders(OrdersCiv([], []), plan, report=_report(units=[]))
    assert plan.user_units == [7] and not any("DROP" in ln for ln in lines)
    lines = orders.apply_standing_orders(OrdersCiv([], [], unit_ids=[]), plan, report=_report())
    assert "DROP user unit 7: no longer exists" in lines and plan.user_units == []


def test_civ_skip_keeps_user_units_when_unit_read_unconfirmed(state_dir, monkeypatch, capsys):
    _saved_plan([7, 99])
    civ = SkipCiv([], confirmed=False)
    monkeypatch.setattr(cli, "_civ", lambda: civ)
    assert cli.cmd_skip(argparse.Namespace(exclude=[])) == 0
    assert "keeping all user units" in capsys.readouterr().out
    assert orders.Plan.load("rome_-5").user_units == [7, 99]
    assert civ.calls == [("skip_remaining_units", {"exclude_ids": "7,99"})]


def test_civ_skip_empty_unit_list_drops_all(state_dir, monkeypatch, capsys):
    _saved_plan([7, 99])
    civ = SkipCiv([])
    monkeypatch.setattr(cli, "_civ", lambda: civ)
    assert cli.cmd_skip(argparse.Namespace(exclude=[])) == 0
    out = capsys.readouterr().out
    assert "DROP user unit 7" in out and "DROP user unit 99" in out
    assert orders.Plan.load("rome_-5").user_units == []


def _unreadable_plan(state_dir, how):
    import os

    from civ_mcp.scripting.paths import plan_path

    p = plan_path("rome_-5")
    _saved_plan([7])
    if how == "perm":
        if os.geteuid() == 0:
            pytest.skip("root can read any file")
        p.chmod(0)
    elif how == "garbage":
        p.write_text("{not json")
    else:
        p.unlink()
        p.mkdir()
    return p


@pytest.mark.parametrize("how", ["perm", "garbage", "dir"])
def test_user_units_real_unreadable_plan_fails_closed(state_dir, how):
    p = _unreadable_plan(state_dir, how)
    try:
        civ = SkipCiv([])
        with pytest.raises(Abort, match="user_units"):
            helpers.user_units(civ)
        with pytest.raises(Abort):
            helpers.skip_rest(civ)
        assert civ.calls == []
        # the lenient load still returns an empty plan for other callers
        assert orders.Plan.load("rome_-5").user_units == []
    finally:
        if how == "perm":
            p.chmod(0o644)


@pytest.mark.parametrize("how", ["perm", "garbage"])
def test_civ_skip_and_dump_refuse_unreadable_plan(state_dir, monkeypatch, how):
    p = _unreadable_plan(state_dir, how)
    try:
        civ = SkipCiv([])
        monkeypatch.setattr(cli, "_civ", lambda: civ)
        with pytest.raises(SystemExit, match="unreadable"):
            cli.cmd_skip(argparse.Namespace(exclude=[]))
        with pytest.raises(SystemExit, match="unreadable"):
            cli.cmd_dump_projects(argparse.Namespace(dry_run=True, max_turns=2))
        assert civ.calls == []
    finally:
        if how == "perm":
            p.chmod(0o644)


def test_missing_plan_is_still_empty_when_strict(state_dir):
    assert orders.Plan.load("nope", strict=True).user_units == []


# -- confirmed unit id read (Lua + parser) ----------------------------------


def test_unit_ids_query_and_end_marker():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(SITES)
    lua.execute(lq.build_unit_ids_query())
    assert lq.parse_unit_ids(lines) == [100, 101, 102, 103]
    # a cut-off reply (no end marker, or fewer rows than counted) is not a unit list
    with pytest.raises(ValueError):
        lq.parse_unit_ids(lines[:2])
    with pytest.raises(ValueError):
        lq.parse_unit_ids([])
    with pytest.raises(ValueError):
        lq.parse_unit_ids(["UID|1", "UIDEND|2"])
    assert lq.parse_unit_ids(["UIDEND|0"]) == []


def test_confirmed_unit_ids_helper():
    assert helpers.confirmed_unit_ids(SkipCiv([{"unit_id": 4}])) == [4]
    assert helpers.confirmed_unit_ids(SkipCiv([], confirmed=False)) is None


# -- fix-check round: unknown Royal Society, exact moves, staging, FINISHED, batch pathing


def test_dump_lua_bails_when_royal_society_unknown():
    lupa = pytest.importorskip("lupa.lua51")
    from test_project_production import FAKE

    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    lua.execute("GameInfo.Buildings = nil")
    lua.execute(lq.build_project_production(7))
    assert lines[0].startswith("ERR:ROYAL_SOCIETY_UNKNOWN|Could not confirm")
    assert list(lua.eval("REQ").values()) == []


def _sites_lines(extra=""):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(SITES)
    lua.execute(ROYAL + "HAS = true\n" + extra)
    lua.execute(lq.build_project_sites_query())
    return lq.parse_project_sites(lines)


def test_quarter_moves_print_exactly_and_one_railroad_hex_passes_prefilter():
    data = _sites_lines(
        "UNITS[2] = (function() local u = UNITS[2]; u.GetMovesRemaining = function() return 0.25 end;"
        " u.GetMaxMoves = function() return 2 end; return u end)()"
    )
    far = next(b for b in data["builders"] if b["unit_id"] == 101)
    assert far["moves"] == 0.25 and far["max_moves"] == 2.0
    b = _b(1, 11, 10, moves=0.25, max_moves=2.0)
    assert projects._may_reach(b, 1, 1)  # one railroad hex on 0.25 moves
    assert not projects._may_reach(b, 2, 1)
    assert not projects._may_reach(_b(1, 11, 10, moves=0.2, max_moves=2.0), 1, 1)  # the old rounding


def test_one_railroad_hex_is_planned_with_max_turns_1():
    civ = PathCiv([_site(distances={"1": 1})], [_b(1, 11, 10, moves=0.25)], paths={(1, 10, 10): 0})
    lines, used = projects.dump_projects(civ, max_turns=1, dry_run=True)
    assert used == {1} and lines[0].startswith("PLAN MARCH Rome")


def test_sites_query_reports_builder_on_staging_tile():
    # our builder 101 stands on (9,10) next to Rome's spaceport, a settler holds it
    data = _sites_lines(
        "UNITS[2] = (function() local u = UNITS[2]; u.GetX = function() return 9 end;"
        " u.GetY = function() return 10 end; return u end)()\n"
        "UNITS[3].GetX = function() return 10 end"
    )
    rome = data["sites"][0]
    assert rome["staged"] == [{"unit_id": 101, "x": 9, "y": 10}]
    assert [9, 10] not in rome["free_adjacent"]


def test_staged_builder_stays_instead_of_moving_sideways():
    occ = [_occ(77, builder=False, charges=0)]
    site = _site(occupants=occ, free_adjacent=[[9, 11]], staged=[{"unit_id": 5, "x": 9, "y": 10}], distances={"5": 1})
    civ = PathCiv([site], [_b(5, 9, 10, moves=0.0)], paths={(5, 9, 11): 0})
    lines, used = projects.dump_projects(civ)
    assert used == {5} and civ.calls == []
    assert lines == ["WAITING Rome PROJECT_X 500/1500: builder 5 staged on (9,10) next to the district until it clears"]
    assert not any(m == "get_pathing_estimate" for m, _ in civ.queries)


def test_finished_marker_past_display_cut():
    long = "PROJECT_PRODUCTION|" + "x" * 200 + " -> PROJECT_X finished (left the queue)"
    civ = ProjCiv([_site(occupants=[_occ(100)])], [_b(100, 10, 10)], dump_result=long)
    assert projects.dump_projects(civ)[0][0].startswith("FINISHED Rome")


class BatchCiv(PathCiv):
    def __init__(self, *a, batch_fails=False, **kw):
        super().__init__(*a, **kw)
        self.batch_fails = batch_fails

    def q(self, method, **params):
        if method == "get_pathing_estimates":
            self.queries.append((method, params))
            if self.batch_fails:
                raise RuntimeError("timeout")
            out = []
            for item in params["pairs"].split(","):
                u, x, y = (int(v) for v in item.split(":"))
                out.append({"unit_index": u, "x": x, "y": y, "turns": self.paths.get((u, x, y), -1)})
            return out
        return super().q(method, **params)


def _many():
    sites = [
        _site(city_id=i, city=f"C{i}", x=10 * i, y=10, distances={str(u): 1 for u in range(1, 9)})
        for i in range(1, 5)
    ]
    builders = [_b(u, 0, 0) for u in range(1, 9)]
    paths = {(u, 10 * i, 10): (u + i) % 3 for u in range(1, 9) for i in range(1, 5)}
    return sites, builders, paths


def test_pathing_estimates_batched_into_one_call():
    sites, builders, paths = _many()
    civ = BatchCiv(sites, builders, paths=paths)
    lines, used = projects.dump_projects(civ, dry_run=True)
    kinds = [m for m, _ in civ.queries]
    assert kinds.count("get_pathing_estimates") == 1 and "get_pathing_estimate" not in kinds
    assert len(civ.queries[1][1]["pairs"].split(",")) == 32
    # same plan as the per-pair fallback
    fb = BatchCiv(sites, builders, paths=paths, batch_fails=True)
    assert projects.dump_projects(fb, dry_run=True) == (lines, used)
    assert [m for m, _ in fb.queries].count("get_pathing_estimate") == 32


def test_pathing_batch_lua_matches_single_estimate():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(r"""
Game = {GetLocalPlayer = function() return 0 end}
local function plot(x, y) return {GetX = function() return x end, GetY = function() return y end,
                                  GetIndex = function() return y * 100 + x end} end
Map = {GetPlot = function(x, y) return plot(x, y) end,
       GetPlotByIndex = function(i) return plot(i % 100, math.floor(i / 100)) end}
local units = {[1] = {GetMovesRemaining = function() return 2 end},
               [2] = {GetMovesRemaining = function() return 0 end}}
UnitManager = {
    GetUnit = function(_, i) return units[i] end,
    -- straight line east along y = 0 from x = 0
    GetMoveToPath = function(u, idx) local t = {} for x = 1, idx % 100 do t[#t + 1] = x end return t end,
    GetReachableMovement = function(u) return {1, 2} end,
}
""")
    lua.execute(lq.build_pathing_estimates_query([(1, 2, 0), (1, 5, 0), (2, 3, 0), (9, 1, 0)]))
    rows = lq.parse_pathing_estimates(lines)
    assert [r["turns"] for r in rows] == [0, 2, -2, -1]
    with pytest.raises(ValueError):
        lq.parse_pathing_estimates(lines[:2])
