"""Space race reporting: projects come from GetNumProjectsAdvanced, not science VP."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.end_turn import _check_victory_proximity
from civ_mcp.narrate import narrate_victory_progress
from civ_mcp.scripting import snapshot as sn
from civ_mcp.space_race import fetch_space_race

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Projects = {
    PROJECT_LAUNCH_EARTH_SATELLITE = {Index = 0},
    PROJECT_LAUNCH_MOON_LANDING = {Index = 1},
    PROJECT_LAUNCH_MARS_BASE = {Index = 2},
    PROJECT_LAUNCH_EXOPLANET_EXPEDITION = {Index = 3},
}}
ADV = {}      -- ADV[pid] = {[projectIndex] = n}
LY = {}       -- LY[pid] = {ly, needed}
local function mk(pid, name)
    local p = {}
    function p:IsMajor() return true end
    function p:IsAlive() return true end
    function p:GetStats()
        return {
            GetNumProjectsAdvanced = function(_, idx)
                if BROKEN then error("no stats") end
                return (ADV[pid] or {})[idx] or 0
            end,
            GetScienceVictoryPoints = function() return (LY[pid] or {0, 0})[1] end,
            GetScienceVictoryPointsTotalNeeded = function() return (LY[pid] or {0, 0})[2] end,
        }
    end
    Players[pid] = p
    PlayerConfigurations[pid] = {GetCivilizationShortDescription = function() return name end}
end
Players = {}
PlayerConfigurations = {}
mk(0, "Rome"); mk(1, "Japan"); mk(4, "Aus|tralia")
Players[0].GetDiplomacy = function() return {HasMet = function(_, i) return i ~= 5 end} end
"""


def _rt():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    return lua, lines


def test_space_race_lua_reports_projects_not_vp():
    lua, lines = _rt()
    # Rome: Satellite+Moon; Japan: all four; science VP (light years) stays 0 for Rome
    lua.execute("ADV[0] = {[0]=1,[1]=1}; ADV[1] = {[0]=1,[1]=1,[2]=1,[3]=1}; LY[1] = {12, 50}")
    lua.execute(lq.build_space_race_query())
    rows = {r["player_id"]: r for r in lq.parse_space_race(lines)}
    assert rows[0]["done"] == [True, True, False, False] and rows[0]["count"] == 2
    assert rows[0]["lightyears"] == 0
    assert rows[1]["done"] == [True, True, True, True] and rows[1]["lightyears"] == 12
    assert rows[1]["needed"] == 50
    assert rows[4]["name"] == "Aus/tralia" and rows[4]["count"] == 0


def test_space_flags_unknown_when_stats_call_fails():
    lua, lines = _rt()
    lua.execute("BROKEN = true")
    lua.execute(lq.build_space_race_query())
    rows = lq.parse_space_race(lines)
    assert all(r["done"] == [None] * 4 and r["count"] == 0 for r in rows)
    assert lq.parse_space_flags("1") == [True, None, None, None]


def test_space_project_helpers():
    assert lq.space_project_names([True, True, False, None]) == ["Satellite", "Moon"]
    assert lq.parse_space_race(["junk", "SPACEDONE|x|a|1,0,0,0|0|0"]) == []


# victory progress -------------------------------------------------------------

PLAYER = "PLAYER|{pid}|{name}|100|{vp}|{need}|0|4|150|{techs}|5|1|12|false|2|25.5|18.5|30.0"


def _progress(lines):
    return lq.parse_victory_progress_response(lines)


def test_progress_parser_and_narration_show_projects():
    lines = [
        PLAYER.format(pid=0, name="Rome", vp=0, need=50, techs=70),
        "SPACE|Rome|3|0/50",
        "SPACEDONE|0|Rome|1,1,0,0|0|50",
        PLAYER.format(pid=1, name="Japan", vp=20, need=50, techs=80),
        "SPACE|Japan|2|20/50",
        "SPACEDONE|1|Japan|1,1,1,1|20|50",
        PLAYER.format(pid=4, name="Spain", vp=0, need=50, techs=60),
        "SPACE|Spain|0|0/50",
    ]
    vp = _progress(lines)
    assert [p.space_done for p in vp.players] == [[True, True, False, False], [True] * 4, None]
    out = narrate_victory_progress(vp)
    assert "Rome: 2/4 projects (Satellite, Moon) | 3 spaceport(s) | 70 techs" in out
    assert "Japan: 4/4 projects (Satellite, Moon, Mars, Exoplanet) | 2 spaceport(s) | 80 techs | Exoplanet ship 20/50 light years" in out
    assert "Spain: projects unknown" in out
    assert " VP |" not in out and "0/50 VP" not in out
    # Japan leads the science section
    assert out.index("Japan:") < out.index("Rome:")


def test_progress_lua_marks_completed_by_projects_not_by_vp():
    # the SPACEPROJ "completed" logic must not rely on science VP
    from civ_mcp.lua.victory import build_victory_progress_query

    q = build_victory_progress_query()
    assert "GetNumProjectsAdvanced" in q and "completedCount < sciVP" not in q


# end_turn warning -----------------------------------------------------------


class GS:
    """Fake GameState: the proximity query answers VENABLED, space rows come from get_space_race."""

    def __init__(self, rows, enabled=None):
        self.rows = rows
        self.conn = Conn(["VENABLED|" + v for v in (enabled or [])])

    async def get_space_race(self):
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows


class Conn:
    def __init__(self, lines):
        self.lines = lines

    async def execute_write(self, lua, timeout=5.0):
        return self.lines


def _row(pid, name, flags, ly=0, me=False):
    done = lq.parse_space_flags(flags)
    return {"player_id": pid, "name": name, "done": done, "count": sum(1 for d in done if d),
            "lightyears": ly, "needed": 50, "me": me}


def _events(rows, enabled=None):
    return asyncio.run(_check_victory_proximity(GS(rows, enabled)))


def test_proximity_scan_warns_for_rival_projects():
    ev = _events([_row(1, "Japan", "1,1,0,0")])
    assert len(ev) == 1 and ev[0].priority == 2
    assert "Japan has 2/4 (Satellite, Moon) space projects" in ev[0].message
    ev = _events([_row(1, "Japan", "1,1,1,0")])
    assert ev[0].priority == 1 and "Exoplanet Expedition is next" in ev[0].message
    ev = _events([_row(1, "Japan", "1,1,1,1", ly=7)])
    assert ev[0].priority == 1 and "IMMINENT" in ev[0].message and "7/50 light years" in ev[0].message
    assert _events([_row(1, "Japan", "0,0,0,0")]) == []
    assert _events([_row(1, "Japan", "?,?,?,?")]) == []
    assert _events([_row(0, "Rome", "1,1,0,0", me=True)]) == []  # never warn about ourselves
    assert _events([_row(1, "Japan", "1,1,0,0")], enabled=["VICTORY_SCORE"]) == []
    assert _events(RuntimeError("down")) == []


def test_proximity_lua_no_longer_reads_projects():
    q = lq.build_victory_proximity_query()
    assert "GetNumProjectsAdvanced" not in q and "SPACE_THREAT" not in q


def test_space_query_marks_our_player():
    lua, lines = _rt()
    lua.execute(lq.build_space_race_query())
    rows = lq.parse_space_race(lines)
    assert [r["player_id"] for r in rows if r["me"]] == [0]


# fetching: some Lua states lack GetNumProjectsAdvanced ------------------------

KNOWN = ["SPACEME|0", "SPACEDONE|0|Rome|1,1,0,0|0|50", "SPACEDONE|1|Japan|1,0,0,0|0|50"]
UNKNOWN = ["SPACEME|0", "SPACEDONE|0|Rome|?,?,?,?|0|50", "SPACEDONE|1|Japan|?,?,?,?|0|50"]


class MultiConn:
    def __init__(self, answers, states=None):
        self.answers = answers  # state index -> lines
        self.lua_states = states or {}
        self.gamecore_index = 1
        self.ingame_index = 2
        self.calls: list[int] = []

    async def execute_write(self, code, timeout=5.0):
        return await self.execute_in_state(2, code)

    async def execute_in_state(self, idx, code, timeout=5.0):
        self.calls.append(idx)
        a = self.answers[idx]
        if isinstance(a, Exception):
            raise a
        return a


def test_fetch_uses_primary_state_when_it_works():
    conn = MultiConn({2: KNOWN}, {1: "GameCore_Tuner", 2: "InGame", 5: "Other"})
    rows = asyncio.run(fetch_space_race(conn))
    assert rows[0]["done"][:2] == [True, True] and conn.calls == [2]


def test_fetch_falls_back_to_another_state_and_remembers_it():
    conn = MultiConn(
        {2: UNKNOWN, 4: RuntimeError("no Players"), 5: KNOWN},
        {1: "GameCore_Tuner", 2: "InGame", 4: "Menu", 5: "WorldRankings"},
    )
    rows = asyncio.run(fetch_space_race(conn))
    assert rows[0]["done"][:2] == [True, True] and conn.calls == [2, 4, 5]
    conn.calls.clear()
    rows = asyncio.run(fetch_space_race(conn))
    assert rows[0]["done"][:2] == [True, True] and conn.calls == [5]  # cached state


def test_fetch_returns_unknown_rows_when_no_state_has_the_api_and_backs_off():
    conn = MultiConn({2: UNKNOWN, 5: UNKNOWN}, {1: "GameCore_Tuner", 2: "InGame", 5: "X"})
    rows = asyncio.run(fetch_space_race(conn))
    assert not lq.space_flags_known(rows) and conn.calls == [2, 5]
    conn.calls.clear()
    asyncio.run(fetch_space_race(conn))
    assert conn.calls == [2]  # scan not repeated right away


def test_victory_progress_merges_project_flags():
    from civ_mcp.game_state import GameState

    main = [
        PLAYER.format(pid=0, name="Rome", vp=0, need=50, techs=70),
        "SPACE|Rome|3|0/50",
        "SPACEDONE|0|Rome|0,0,?,?|0|50",
        "SPACEPROJ|PROJECT_LAUNCH_EARTH_SATELLITE|Launch Earth Satellite|locked|0|0|0|TECH_ROCKETRY|true|",
        "SPACEPROJ|PROJECT_LAUNCH_MOON_LANDING|Launch Moon Landing|ready|0|0|0|TECH_SATELLITES|true|",
        PLAYER.format(pid=1, name="Japan", vp=0, need=50, techs=80),
        "SPACE|Japan|2|0/50",
    ]

    class C(MultiConn):
        async def execute_write(self, code, timeout=5.0):
            if "SPACEDONE" in code and "PLAYER|" not in code:
                return KNOWN
            return main

    gs = GameState(C({}, {}))
    vp = asyncio.run(gs.get_victory_progress())
    assert vp.players[0].space_done[:2] == [True, True]
    assert vp.players[1].space_done[:2] == [True, False]
    assert [sp.status for sp in vp.space_projects] == ["completed", "completed"]
    out = narrate_victory_progress(vp)
    assert "Rome: 2/4 projects (Satellite, Moon)" in out and "projects unknown" not in out


# snapshot tripwire ----------------------------------------------------------


def _snap(me_done, rival_done, ly=0, turn=10):
    def row(pid, name, done):
        return {"player_id": pid, "name": name, "done": done,
                "count": sum(1 for d in done if d), "lightyears": ly if pid == 1 else 0,
                "needed": 50}

    return {
        "turn": turn, "game_id": "g", "overview": {"player_id": 0}, "units": [],
        "cities": [], "threats": [], "civs": [], "distances": {"city_threat": [], "unit_threat": []},
        "space": [row(0, "Rome", me_done), row(1, "Japan", rival_done)], "errors": [],
    }


def test_space_race_tripwire_on_new_rival_project():
    prev = _snap([False] * 4, [True, False, False, False], turn=9)
    cur = _snap([False] * 4, [True, True, False, False], turn=10)
    rep = sn.build_report(cur, prev, None)
    wires = [w for w in rep["tripwires"] if w["kind"] == "SPACE_RACE"]
    assert [w["msg"] for w in wires] == ["Japan completed Moon (2/4 space projects)"]
    assert any(d["kind"] == "SPACE_RACE" for d in rep["ai_turn_diff"])
    assert "!! SPACE_RACE" in sn.render(rep)


def test_space_race_tripwire_ignores_us_and_unchanged_rivals():
    prev = _snap([True, False, False, False], [True, True, False, False], turn=9)
    cur = _snap([True, True, False, False], [True, True, False, False], turn=10)
    assert not [w for w in sn.build_report(cur, prev, None)["tripwires"] if w["kind"] == "SPACE_RACE"]
    assert not [w for w in sn.build_report(cur, None, None)["tripwires"] if w["kind"] == "SPACE_RACE"]


def test_space_race_tripwire_stays_on_for_mars_and_exoplanet():
    cur = _snap([False] * 4, [True, True, True, False])
    msg = [w["msg"] for w in sn.build_report(cur, None, None)["tripwires"] if w["kind"] == "SPACE_RACE"]
    assert msg == ["Japan has 3/4 space projects (Satellite, Moon, Mars)"]
    cur = _snap([False] * 4, [True, True, True, True], ly=12)
    msg = [w["msg"] for w in sn.build_report(cur, None, None)["tripwires"] if w["kind"] == "SPACE_RACE"]
    assert msg == ["Japan has 4/4 space projects (Satellite, Moon, Mars, Exoplanet), Exoplanet ship 12/50 light years"]
    # when a new project is also in the diff, only one wire per rival
    prev = _snap([False] * 4, [True, True, False, False], turn=9)
    cur = _snap([False] * 4, [True, True, True, False], turn=10)
    wires = [w for w in sn.build_report(cur, prev, None)["tripwires"] if w["kind"] == "SPACE_RACE"]
    assert len(wires) == 1 and "completed Mars" in wires[0]["msg"]



# live float light years -------------------------------------------------------

LIVE = [
    "SPACEME|0",
    "SPACEDONE|0|Rome|1,1,0,0|0|33.5",
    "SPACEDONE|1|Australia|1,1,0,0|0|33.5",
    "SPACEDONE|3|Egypt|1,0,0,0|0|33.5",
    "SPACEDONE|4|Japan|1,1,0,0|0|33.5",
    "SPACEDONE|5|Spain|1,1,0,0|0|33.5",
]


def test_space_rows_accept_fractional_light_years():
    rows = lq.parse_space_race(LIVE)
    assert [r["player_id"] for r in rows] == [0, 1, 3, 4, 5]
    assert all(r["needed"] == 33.5 and r["lightyears"] == 0 for r in rows)
    assert lq.space_flags_known(rows)
    assert [r["done"][:2] for r in rows][2] == [True, False]


def test_space_rows_keep_whole_and_float_numbers_distinct():
    rows = lq.parse_space_race(["SPACEDONE|1|Japan|1,1,1,1|12.0|33.5"])
    assert rows[0]["lightyears"] == 12 and rows[0]["needed"] == 33.5


def test_unparseable_space_row_is_logged(caplog):
    with caplog.at_level("WARNING"):
        rows = lq.parse_space_race(["SPACEDONE|1|Japan|1,1,0,0|abc|33.5", "SPACEDONE|x"])
    assert rows == []
    assert "Unparseable SPACEDONE" in caplog.text and "Short SPACEDONE" in caplog.text


def test_victory_progress_parses_fractional_light_years():
    lines = [
        "PLAYER|0|Rome|100|4.5|33.5|0|4|150|70|5|1|12|false|2|25.5|18.5|30.0",
        "SPACEDONE|0|Rome|1,1,0,0|4.5|33.5",
    ]
    vp = _progress(lines)
    assert vp.players[0].science_vp == 4.5 and vp.players[0].science_vp_needed == 33.5
    assert vp.players[0].space_done[:2] == [True, True]
    assert "Exoplanet ship 4.5/33.5 light years" in narrate_victory_progress(vp)


def test_fetch_with_live_float_rows_uses_primary_state():
    conn = MultiConn({2: LIVE}, {1: "GameCore_Tuner", 2: "InGame", 5: "Other"})
    rows = asyncio.run(fetch_space_race(conn))
    assert len(rows) == 5 and conn.calls == [2]
    assert lq.space_threat_events(rows) is not None
