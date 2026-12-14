"""City names wherever a tool takes city_id (one shared resolver)."""

from __future__ import annotations

import asyncio
import inspect

import pytest

import civ_mcp.lua as lq
from civ_mcp import server
from civ_mcp.city_ref import as_city_id, resolve_city_ref
from civ_mcp.game_state import GameState
from civ_mcp.scripting.daemon import coerce_params

CITIES = [(65536, "Rome"), (65537, "Roma Nova"), (65538, "Ostia"), (65539, "Antium")]


def test_ids_pass_through():
    assert as_city_id(65536) == 65536
    assert as_city_id("65537") == 65537
    assert as_city_id(" 12 ") == 12
    assert as_city_id("Rome") is None
    assert as_city_id(True) is None


@pytest.mark.parametrize(
    "ref, want",
    [("ostia", 65538), ("OSTIA", 65538), ("Ost", 65538), ("rome", 65536), ("roma", 65537), ("an", 65539)],
)
def test_exact_then_unique_prefix(ref, want):
    # "rome" is exact even though "Roma Nova" shares the prefix "rom"
    assert resolve_city_ref(ref, CITIES) == want


def test_ambiguous_and_unknown_list_our_cities():
    with pytest.raises(ValueError) as e:
        resolve_city_ref("ro", CITIES)
    assert "ambiguous" in str(e.value) and "Rome (id 65536)" in str(e.value)
    with pytest.raises(ValueError) as e:
        resolve_city_ref("Carthage", CITIES)
    assert "no city named 'Carthage'" in str(e.value)
    assert "Ostia (id 65538)" in str(e.value)


def test_ambiguous_lists_all_cities_with_matches_marked():
    with pytest.raises(ValueError) as e:
        resolve_city_ref("ro", CITIES)
    msg = str(e.value)
    assert (
        "Our cities (* = matches): Rome (id 65536) *, Roma Nova (id 65537) *, "
        "Ostia (id 65538), Antium (id 65539)"
    ) in msg
    dup = CITIES + [(65540, "Ostia")]
    with pytest.raises(ValueError) as e:
        resolve_city_ref("ostia", dup)
    assert "Ostia (id 65538) *" in str(e.value) and "Ostia (id 65540) *" in str(e.value)
    assert "Rome (id 65536)," in str(e.value)


def test_unknown_lists_all_cities_unmarked():
    with pytest.raises(ValueError) as e:
        resolve_city_ref("Carthage", CITIES)
    assert str(e.value).endswith(
        "Our cities: Rome (id 65536), Roma Nova (id 65537), Ostia (id 65538), Antium (id 65539)"
    )


def test_names_query_under_lupa():
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(
        """
        Locale = {Lookup = function(s) return s end}
        Game = {GetLocalPlayer = function() return 0 end}
        local function city(id, name) return {GetID = function() return id end, GetName = function() return name end} end
        local cs = {city(65536, "Rome"), city(65538, "Os|tia")}
        Players = {[0] = {GetCities = function() return {Members = function() return ipairs(cs) end} end}}
        """
    )
    lua.execute(lq.build_city_names_query())
    assert lq.parse_city_names(lines) == [(65536, "Rome"), (65538, "Os/tia")]


class _Conn:
    def __init__(self):
        self.calls = 0

    async def execute_write(self, code, timeout=5.0):
        self.calls += 1
        return [f"CITYNAME|{cid}|{name}" for cid, name in CITIES] + ["---END---"]


def _gs():
    gs = GameState.__new__(GameState)
    gs.conn = _Conn()
    return gs


def test_game_state_resolver_skips_lua_for_ids():
    gs = _gs()
    assert asyncio.run(gs.resolve_city_id(65538)) == 65538
    assert asyncio.run(gs.resolve_city_id("65538")) == 65538
    assert gs.conn.calls == 0
    assert asyncio.run(gs.resolve_city_id("ostia")) == 65538
    assert gs.conn.calls == 1
    with pytest.raises(ValueError):
        asyncio.run(gs.resolve_city_id("nowhere"))


def test_with_city_passes_resolved_id():
    gs = _gs()

    async def act(cid):
        return f"acted on {cid}"

    assert asyncio.run(server._with_city(gs, "Antium", act)) == "acted on 65539"


TOOLS_WITH_CITY = [
    "get_city_production",
    "assign_governor",
    "city_action",
    "set_city_production",
    "purchase_item",
    "get_district_advisor",
    "get_wonder_advisor",
    "get_purchasable_tiles",
    "purchase_tile",
    "swap_tile",
    "set_city_focus",
    "lock_tile",
    "get_citizen_audit",
]


@pytest.mark.parametrize("name", TOOLS_WITH_CITY)
def test_every_city_tool_accepts_a_name(name):
    fn = getattr(server, name)
    ann = inspect.signature(fn).parameters["city_id"].annotation
    assert str in getattr(ann, "__args__", ()), f"{name} city_id is {ann}"
    # the daemon still turns digit strings into ints and keeps names as text
    base = {"city_id": "5"}
    assert coerce_params(fn, {**base, **_required(fn)})["city_id"] == 5
    assert coerce_params(fn, {"city_id": "Ostia", **_required(fn)})["city_id"] == "Ostia"


def test_no_other_tool_takes_city_id():
    found = {
        n
        for n, f in vars(server).items()
        if inspect.iscoroutinefunction(f) and "city_id" in inspect.signature(f).parameters
        and "ctx" in inspect.signature(f).parameters
    }
    assert found == set(TOOLS_WITH_CITY)


def _required(fn) -> dict:
    out = {}
    for n, p in inspect.signature(fn).parameters.items():
        if n in ("ctx", "city_id") or p.default is not inspect.Parameter.empty:
            continue
        out[n] = "1" if p.annotation is int else "X"
    return out
