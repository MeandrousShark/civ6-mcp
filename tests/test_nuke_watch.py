"""Nuclear strike alarm: fallout/WMD query, blast classification, banners."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import civ_mcp.lua as lq
from civ_mcp import nukes as nk
from civ_mcp.end_turn import _game_over_result, _nuke_report
from civ_mcp.scripting import snapshot as sn

lupa = pytest.importorskip("lupa.lua51")

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
W = 10
FALLOUT = {}   -- FALLOUT[plotIndex] = turns
OWNER = {}     -- OWNER[plotIndex] = player
FOG = {}       -- FOG[plotIndex] = true for unrevealed plots
STOCK = {[0] = {0, 0}, [1] = {2, 1}, [2] = {5, 0}}
WARS = {}
PLANTS = {}    -- PLANTS[player] = true: its first city has a nuclear plant
SCAN_ERROR = false
GameInfo = {
    WMDs = function()
        local rows = {{WeaponType = "WMD_NUCLEAR_DEVICE", Index = 0, BlastRadius = 1, FalloutDuration = 10},
                      {WeaponType = "WMD_THERMONUCLEAR_DEVICE", Index = 1, BlastRadius = 2, FalloutDuration = 20}}
        local i = 0
        return function() i = i + 1; return rows[i] end
    end,
    Buildings = {BUILDING_POWER_PLANT = {Index = 50}},
    Districts = {DISTRICT_INDUSTRIAL_ZONE = {Index = 7}, DISTRICT_HANSA = {Index = 8}},
    DistrictReplaces = function()
        local done = false
        return function()
            if done then return nil end
            done = true
            return {CivUniqueDistrictType = "DISTRICT_HANSA", ReplacesDistrictType = "DISTRICT_INDUSTRIAL_ZONE"}
        end
    end,
}
Map = {
    GetGridSize = function() return W, 8 end,
    IsWrapX = function() return false end,
    GetPlotCount = function() return W * 8 end,
    GetPlotByIndex = function(idx)
        return {GetX = function() return idx % W end, GetY = function() return math.floor(idx / W) end,
                GetOwner = function() return OWNER[idx] or -1 end}
    end,
}
PlayersVisibility = {[0] = {IsRevealed = function(_, a, b)
    local idx = b and (b * W + a) or a
    return not FOG[idx]
end}}
Game.GetFalloutManager = function()
    if SCAN_ERROR then error("boom") end
    return {GetFalloutTurnsRemaining = function(_, idx) return FALLOUT[idx] or 0 end}
end
local function cityList(pid, rows)
    local list = {}
    for k, r in ipairs(rows) do
        list[#list + 1] = {
            GetX = function() return r[1] end, GetY = function() return r[2] end,
            GetName = function() return r[3] end,
            GetBuildings = function()
                return {HasBuilding = function(_, i) return i == 50 and k == 1 and PLANTS[pid] == true end}
            end,
            GetDistricts = function()
                local d = {GetType = function() return 8 end, GetX = function() return r[1] + 1 end,
                           GetY = function() return r[2] end}
                return {Members = function() return ipairs({d}) end}
            end,
        }
    end
    return {Members = function() return ipairs(list) end}
end
local names = {[0] = "Rome", [1] = "Japan", [2] = "Spain", [3] = "Geneva"}
local cities = {[0] = {{2, 2, "Roma"}}, [1] = {{7, 5, "Kyoto"}}, [2] = {}, [3] = {{5, 1, "Geneva"}}}
Players = {}
PlayerConfigurations = {}
for i = 0, 3 do
    Players[i] = {
        IsMajor = function() return i ~= 3 end,
        IsAlive = function() return true end,
        GetWMDs = function() return {GetWeaponCount = function(_, w) return STOCK[i][w + 1] end} end,
        GetCities = function() return cityList(i, cities[i]) end,
        GetDiplomacy = function()
            return {
                HasMet = function(_, j) return j ~= 2 end,
                IsAtWarWith = function(_, j) return WARS[i .. ":" .. j] == true end,
            }
        end,
    }
    PlayerConfigurations[i] = {GetCivilizationShortDescription = function() return names[i] end}
end
"""

MI = {"w": 10, "wrap_x": False}


def _watch(fallout=(), turns=10, owners=None, stock=None, wars=(), fog=(), plants=(),
           error=False) -> dict:
    """fallout: tiles (turns each) or {tile: turns}."""
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    items = fallout.items() if isinstance(fallout, dict) else [(t, turns) for t in fallout]
    for (x, y), n in items:
        lua.execute(f"FALLOUT[{y * 10 + x}] = {n}")
    for x, y in fog:
        lua.execute(f"FOG[{y * 10 + x}] = true")
    for (x, y), o in (owners or {}).items():
        lua.execute(f"OWNER[{y * 10 + x}] = {o}")
    for pid, (n, t) in (stock or {}).items():
        lua.execute(f"STOCK[{pid}] = {{{n}, {t}}}")
    for a, b in wars:
        lua.execute(f'WARS["{a}:{b}"] = true')
    for pid in plants:
        lua.execute(f"PLANTS[{pid}] = true")
    if error:
        lua.execute("SCAN_ERROR = true")
    lua.execute(lq.build_nuke_watch_query())
    assert lines[-1] == lq.SENTINEL
    return lq.parse_nuke_watch(lines)


def _ring(cx, cy, r):
    return [
        (x, y) for x in range(10) for y in range(8) if nk.hex_distance((cx, cy), (x, y), MI) <= r
    ]


# query ------------------------------------------------------------------------


def test_watch_reads_stock_wars_fallout_plants_and_revealed():
    w = _watch(fallout=[(7, 5)], owners={(7, 5): 1}, wars=[(1, 0)], fog=[(0, 0)], plants=[1])
    assert w["ok"] and w["me"] == 0 and w["map"] == {"w": 10, "h": 8, "wrap_x": False}
    assert w["wmd"] == {"nuclear": {"radius": 1, "duration": 10},
                        "thermo": {"radius": 2, "duration": 20}}
    civs = {c["player_id"]: c for c in w["civs"]}
    assert set(civs) == {0, 1, 2}  # city-state is not a major
    assert (civs[1]["nuclear"], civs[1]["thermo"], civs[1]["met"]) == (2, 1, True)
    assert w["wars"] == [[0, 1]]  # checked both ways; Spain is unmet
    assert w["fallout"] == [[7, 5, 1, 10]]
    assert [1, 7, 5, "Kyoto", "Japan"] in w["cities"]
    assert w["plants"] == [[1, 8, 5]]  # on the (Hansa) industrial zone tile
    assert len(w["revealed"]) == 20
    assert not nk._revealed(w, 0, 0) and nk._revealed(w, 1, 0) and nk._revealed(w, 9, 7)


def test_watch_without_fallout_skips_city_scan():
    w = _watch(wars=[(0, 1)])
    assert w["ok"] and w["fallout"] == [] and w["cities"] == [] and w["plants"] == []
    assert nk.wmd_war_line(w) == (
        "Nukes in stock: Rome nuclear 0, thermonuclear 0; "
        "Japan nuclear 2, thermonuclear 1 | Wars: Rome-Japan"
    )


def test_fallout_in_fog_is_not_listed():
    blast = _ring(6, 5, 1)
    w = _watch(fallout=blast, fog=blast[1:])
    assert [f[:2] for f in w["fallout"]] == [list(blast[0])]


def test_scan_error_marks_watch_failed():
    w = _watch(error=True)
    assert not w["ok"] and w["error"] and not nk.valid(w)
    assert not nk.valid(lq.parse_nuke_watch([]))
    assert nk.classify(_watch(), w) == [] and nk.classify(w, _watch(fallout=_ring(6, 5, 1))) == []


# classification ---------------------------------------------------------------


def test_thermonuclear_strike_with_attacker():
    prev = _watch()
    blast = _ring(6, 5, 2)
    cur = _watch(fallout=blast, turns=20, owners={t: 1 for t in blast}, stock={1: (2, 0)})
    [e] = nk.classify(prev, cur)
    assert e["class"] == "nuke" and e["label"] == "thermonuclear" and e["attackers"] == ["Japan"]
    assert (e["x"], e["y"], e["radius"], e["tiles"]) == (6, 5, 2, len(blast))
    lines = nk.banner_lines([e], cur)
    assert lines[0] == nk.NUKE_BANNER
    assert lines[1] == (
        f"Japan nuked Kyoto (Japan) at (6,5): {len(blast)} tiles of fallout "
        "(thermonuclear, radius 2)"
    )
    assert lines[-1] == (
        "Nukes in stock: Rome nuclear 0, thermonuclear 0; Japan nuclear 2, thermonuclear 0"
    )


def test_stocks_compared_per_kind():
    # Japan fires a nuclear device and builds a thermonuclear one: the total is unchanged.
    cur = _watch(fallout=_ring(6, 5, 1), stock={1: (1, 2)})
    [e] = nk.classify(_watch(), cur)
    assert e["class"] == "nuke" and e["attackers"] == ["Japan"] and e["label"] == "nuclear"


def test_unreadable_count_never_implicates():
    prev = _watch(stock={1: (-1, -1)})
    cur = _watch(fallout=_ring(6, 5, 1), stock={1: (0, 0)})
    [e] = nk.classify(prev, cur)
    assert e["attackers"] == [] and e["class"] == "unexplained"
    cur = _watch(fallout=_ring(6, 5, 1), stock={1: (-1, -1)})
    assert nk.classify(_watch(), cur)[0]["attackers"] == []


def test_reactor_accident_is_not_a_siren():
    blast = _ring(7, 5, 1)  # Japan's plant sits at (8,5)
    cur = _watch(fallout=blast, turns=10, plants=[1])
    [e] = nk.classify(_watch(), cur)
    assert e["class"] == "accident" and e["plant"] == [1, 8, 5]
    assert nk.banner_lines([e], cur) == []
    assert nk.event_line(e).startswith("Reactor accident fallout near Kyoto (Japan)")
    rep = sn.build_report(_snap(cur), _prev(), None)
    assert [w["kind"] for w in rep["tripwires"]] == ["REACTOR_ACCIDENT"]
    assert nk.NUKE_BANNER not in sn.render(rep)


def test_accident_notification_confirms():
    cur = _watch(fallout=_ring(4, 4, 1))
    [e] = nk.classify(_watch(), cur, ["NOTIFICATION_NUCLEAR_ACCIDENT_SEV2"])
    assert e["class"] == "accident" and e["confirmed"]


def test_unexplained_fallout_is_quiet():
    cur = _watch(fallout=_ring(4, 4, 1))
    [e] = nk.classify(_watch(), cur)
    assert e["class"] == "unexplained"
    rep = sn.build_report(_snap(cur), _prev(), None)
    assert rep["tripwires"] == []
    assert [d["kind"] for d in rep["ai_turn_diff"]] == ["FALLOUT_UNEXPLAINED"]


def test_hit_in_our_borders_without_our_plant_sirens():
    hit = _ring(2, 2, 1)
    cur = _watch(fallout=hit, owners={t: 0 for t in hit})
    [e] = nk.classify(_watch(), cur)
    assert e["class"] == "nuke" and e["ours"] and e["attackers"] == []
    lines = nk.banner_lines([e], cur)
    assert lines[1] == f"!!! WE WERE HIT: {len(hit)} fallout tiles inside our borders !!!"
    assert lines[2].startswith("Unknown attacker nuked Roma (Rome)")
    # our own plant next door: our reactor, not a strike
    cur = _watch(fallout=hit, owners={t: 0 for t in hit}, plants=[0])
    assert nk.classify(_watch(), cur)[0]["class"] == "accident"


def test_newly_revealed_old_fallout_is_not_new():
    blast = _ring(6, 5, 1)
    prev = _watch(fog=blast)
    assert nk.classify(prev, _watch(fallout=blast, turns=7, stock={1: (1, 1)})) == []
    # just revealed but at full duration: a fresh blast
    [e] = nk.classify(prev, _watch(fallout=blast, turns=10, stock={1: (1, 1)}))
    assert e["class"] == "nuke"


def test_refresh_counts_and_decay_does_not():
    blast = _ring(6, 5, 1)
    prev = _watch(fallout=blast, turns=4)
    assert nk.classify(prev, _watch(fallout=blast, turns=3)) == []
    [e] = nk.classify(prev, _watch(fallout=blast, turns=10, stock={1: (1, 1)}))
    assert e["class"] == "nuke" and e["tiles"] == len(blast)


def test_two_adjacent_small_blasts_are_labeled_honestly():
    tiles = sorted(set(_ring(3, 4, 1)) | set(_ring(5, 4, 1)))
    [e] = nk.classify(_watch(), _watch(fallout=tiles, stock={1: (0, 1)}))
    assert e["label"] == "2 or more nuclear" and e["kind"] == "nuclear"
    assert e["attackers"] == ["Japan"]


def test_banner_lists_every_met_civ_stock():
    w = _watch(stock={0: (0, 0), 1: (-1, 0)})
    assert nk.stock_text(w) == (
        "Nukes in stock: Rome nuclear 0, thermonuclear 0; Japan nuclear ?, thermonuclear 0"
    )


def test_wrapped_distance_is_symmetric():
    mi = {"w": 10, "wrap_x": True}
    for a in [(0, 0), (0, 1), (9, 3), (4, 6)]:
        for b in [(9, 0), (5, 1), (0, 4), (9, 7), (5, 6)]:
            assert nk.hex_distance(a, b, mi) == nk.hex_distance(b, a, mi)
    assert nk.hex_distance((0, 2), (9, 2), mi) == 1
    assert nk.hex_distance((0, 2), (9, 2), MI) == 9


# snapshot / end_turn ---------------------------------------------------------


def _prev(nukes=None):
    return {"turn": 9, "nukes": nukes or _watch(), "cities": [], "units": [], "threats": []}


def _snap(nukes):
    return {
        "turn": 10, "game_id": "g", "overview": {"player_id": 0}, "cities": [], "units": [],
        "threats": [], "civs": [], "distances": {}, "nukes": nukes,
    }


def test_snapshot_banner_first():
    cur = _watch(fallout=_ring(6, 5, 1), stock={1: (1, 1)})
    rep = sn.build_report(_snap(cur), _prev(), None)
    w = rep["tripwires"][0]
    assert w["kind"] == "NUKE_USED" and not w["ours"]
    text = sn.render(rep)
    assert text.startswith(nk.NUKE_BANNER + "\nJapan nuked Kyoto")
    assert text.index("== Turn 10") > text.index("Nukes in stock")
    assert "!! NUKE_USED" not in text and "\a" not in text
    assert not [x for x in sn.build_report(_snap(cur), None, None)["tripwires"]]


def test_failed_scan_keeps_old_baseline():
    good = _watch()
    snap = {"nukes": None}
    assert sn.keep_nuke_baseline(snap, {"nukes": good})["nukes"] is good
    snap = {"nukes": None}
    assert sn.keep_nuke_baseline(snap, {"nukes": _watch(error=True)})["nukes"] is None


def test_end_turn_banner_and_events():
    base = _watch()
    banner, events = _nuke_report(base, _watch(fallout=_ring(6, 5, 1), stock={1: (1, 1)}))
    assert banner.startswith(nk.NUKE_BANNER + "\nJapan nuked") and events == []
    assert _nuke_report(None, _watch(fallout=_ring(6, 5, 1)))[0] == ""
    acc = _watch(fallout=_ring(7, 5, 1), plants=[1])
    banner, events = _nuke_report(base, acc)
    assert banner == "" and events[0].message.startswith("REACTOR ACCIDENT: ")
    assert events[0].priority == 1


def test_failed_fresh_scan_never_compares_a_cached_one():
    # A cached scan (10 turns) vs the next good one (9 turns, decaying) is no
    # increase, and a failed fresh scan gives no nuke events, just a note.
    blast = _ring(6, 5, 1)
    good = _watch(fallout=blast, turns=10)
    banner, events = _nuke_report(good, None)
    assert banner == "" and [e.message for e in events] == [
        "Nuke watch unavailable this turn (fallout scan failed)"
    ]
    assert _nuke_report(good, _watch(error=True))[1][0].priority == 3
    assert _nuke_report(good, _watch(fallout=blast, turns=9, stock={1: (1, 1)})) == ("", [])


def test_take_snapshot_failed_scan_is_none_and_keeps_baseline():
    from civ_mcp.game_state import GameState

    def lines_for(**kw):
        out: list[str] = []
        lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        lua.globals().print = lambda *v: out.append("\t".join(str(x) for x in v))
        lua.execute(FAKE)
        if kw.get("error"):
            lua.execute("SCAN_ERROR = true")
        lua.execute(lq.build_nuke_watch_query())
        return out

    scans = [lines_for(), lines_for(error=True)]

    class Conn:
        async def execute_read(self, code, timeout=5.0):
            return []

        async def execute_write(self, code, timeout=5.0):
            return scans.pop(0) if "NWME|" in code else []

    gs = GameState.__new__(GameState)
    gs.conn = Conn()
    gs._last_snapshot = None
    ov = SimpleNamespace(turn=5, current_research="X", current_civic="Y")
    first = asyncio.run(gs._take_snapshot(ov))
    assert nk.valid(first.nukes) and gs._nuke_baseline is first.nukes
    second = asyncio.run(gs._take_snapshot(ov))
    assert second.nukes is None and gs._nuke_baseline is first.nukes


def test_accident_evidence_beats_stock_drop():
    blast = _ring(7, 5, 1)
    cur = _watch(fallout=blast, plants=[1], stock={1: (1, 1)})
    [e] = nk.classify(_watch(), cur)
    assert e["class"] == "accident" and e["attackers"] == []
    # the plant was destroyed by the meltdown: the baseline still has it
    [e] = nk.classify(_watch(plants=[1]), _watch(fallout=blast, stock={1: (1, 1)}))
    assert e["class"] == "accident" and e["plant"] == [1, 8, 5]
    # an accident notification at the spot also wins; one far away does not
    note = [("NOTIFICATION_NUCLEAR_ACCIDENT_SEV3", 7, 5)]
    assert nk.classify(_watch(), _watch(fallout=blast, stock={1: (1, 1)}), note)[0]["class"] == "accident"
    far = [("NOTIFICATION_NUCLEAR_ACCIDENT_SEV3", 0, 0)]
    assert nk.classify(_watch(), _watch(fallout=blast, stock={1: (1, 1)}), far)[0]["class"] == "nuke"


def test_touching_nuclear_and_thermonuclear_split():
    thermo = _ring(3, 4, 2)
    nuclear = [t for t in _ring(7, 4, 1) if t not in thermo]
    fall = {t: 20 for t in thermo}
    fall.update({t: 10 for t in nuclear})
    assert nk._clusters(list(fall), MI) and len(nk._clusters(list(fall), MI)) == 1
    cur = _watch(fallout=fall, stock={1: (1, 0), 0: (0, 0)})
    events = nk.classify(_watch(), cur)
    labels = sorted((e["label"], tuple(e["attackers"])) for e in events)
    assert labels == [("nuclear", ("Japan",)), ("thermonuclear", ("Japan",))]


def test_game_over_result_still_sirens():
    good = _watch()
    after = SimpleNamespace(nukes=_watch(fallout=_ring(6, 5, 1), stock={1: (1, 1)}))

    class GS:
        _last_snapshot = None
        _nuke_baseline = good

        async def _take_snapshot(self):
            return after

        async def get_notifications(self):
            return []

    gs = GS()
    out = asyncio.run(_game_over_result(gs, "GAME OVER - DEFEAT."))
    assert out.startswith(nk.NUKE_BANNER) and out.endswith("GAME OVER - DEFEAT.")
    assert gs._last_snapshot is after

    class Accident(GS):
        async def _take_snapshot(self):
            return SimpleNamespace(nukes=_watch(fallout=_ring(6, 5, 1), stock={1: (1, 1)}))

        async def get_notifications(self):
            return [SimpleNamespace(type_name="NOTIFICATION_NUCLEAR_ACCIDENT_SEV2", x=6, y=5)]

    out = asyncio.run(_game_over_result(Accident(), "GAME OVER"))
    assert out.startswith("GAME OVER\nREACTOR ACCIDENT: ")

    class Broken:
        async def _take_snapshot(self):
            raise RuntimeError("x")

    assert asyncio.run(_game_over_result(Broken(), "GAME OVER")) == "GAME OVER"


def test_cli_snapshot_rings_bell(monkeypatch, capsys):
    import argparse

    from civ_mcp.scripting import cli

    class FakeCiv:
        def __init__(self, text):
            self.text = text

        def snapshot_text(self):
            return self.text

    monkeypatch.setattr(cli, "_civ", lambda: FakeCiv(nk.NUKE_BANNER + "\n== Turn 5 =="))
    cli.cmd_snapshot(argparse.Namespace(json=False))
    assert capsys.readouterr().out.startswith("\a" + nk.NUKE_BANNER)
    monkeypatch.setattr(cli, "_civ", lambda: FakeCiv("== Turn 5 =="))
    cli.cmd_snapshot(argparse.Namespace(json=False))
    assert capsys.readouterr().out == "== Turn 5 ==\n"


def test_narrate_watch_for_get_diplomacy():
    out = nk.narrate_watch(_watch(wars=[(1, 0)], stock={0: (-1, -1)}))
    assert "  Japan: 2 nuclear, 1 thermonuclear" in out and "Spain" not in out
    assert "  Rome: unknown nuclear, unknown thermonuclear" in out
    assert "Wars: Rome-Japan" in out


def test_snapshot_failed_scan_is_a_quiet_note():
    rep = sn.build_report(_snap(None), _prev(_watch(fallout=_ring(6, 5, 1))), None)
    assert rep["tripwires"] == []
    assert [d["kind"] for d in rep["ai_turn_diff"]] == ["NUKE_WATCH"]


def test_plants_kept_in_scan_without_fallout():
    assert _watch(plants=[1])["plants"] == [[1, 8, 5]]


def test_entry_time_game_over_goes_through_the_siren():
    from civ_mcp.end_turn import execute_end_turn

    class GS:
        _run_aborted = False
        _pending_end_turn = False
        _pending_end_turn_from = None
        _last_game_over = None
        _last_snapshot = None
        _nuke_baseline = _watch()

        async def check_game_over(self):
            return SimpleNamespace(
                victory_type="VICTORY_SCIENCE", is_defeat=True, winner_leader="L",
                winner_name="Japan",
            )

        async def _take_snapshot(self):
            return SimpleNamespace(nukes=_watch(fallout=_ring(6, 5, 1), stock={1: (1, 1)}))

        async def get_notifications(self):
            return []

    out = asyncio.run(execute_end_turn(GS()))
    assert out.startswith(nk.NUKE_BANNER) and "GAME OVER" in out
