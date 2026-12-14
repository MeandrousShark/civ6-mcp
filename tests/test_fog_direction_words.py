"""Strategic map fog directions: higher Y is north, so the words must follow the ray vectors."""

from __future__ import annotations

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
from civ_mcp.narrate import narrate_strategic_map  # noqa: E402

W, H = 40, 40
CITY_X, CITY_Y = 20, 20
# Tiles with y >= 18 are explored; the south (lower Y) side is fogged.
REVEALED_FROM = 18 * W

FAKE = f"""
Locale = {{Lookup = function(s) return s end}}
Game = {{GetLocalPlayer = function() return 0 end}}
GameInfo = {{Resources = {{}}, Technologies = {{}}}}
Map = {{}}
function Map.GetGridSize() return {W}, {H} end
function Map.GetPlot(x, y)
    if x < 0 or y < 0 or x >= {W} or y >= {H} then return nil end
    return {{
        GetIndex = function() return y * {W} + x end,
        GetOwner = function() return -1 end,
        GetResourceType = function() return -1 end,
    }}
end
PlayersVisibility = {{[0] = {{IsRevealed = function(_, idx) return idx >= {REVEALED_FROM} end}}}}
local city = {{
    GetX = function() return {CITY_X} end,
    GetY = function() return {CITY_Y} end,
    GetName = function() return "Delhi" end,
}}
Players = {{[0] = {{
    GetTechs = function() return {{HasTech = function() return false end}} end,
    GetCities = function() return {{Members = function() return ipairs({{city}}) end}} end,
}}}}
"""


def _run(code: str) -> list[str]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    lua.execute(code)
    return lines


def test_fog_words_match_the_ray_directions() -> None:
    data = lq.parse_strategic_map_response(_run(lq.build_strategic_map_query()))
    text = narrate_strategic_map(data)
    # Fogged rays run toward lower Y (south): S, SE and SW. The north rays are clear.
    assert "  Delhi (20,20): S:3 SE:3 NE:clear N:clear NW:clear SW:3 <- EXPLORE S/SE/SW!" in text


def test_fog_labels_follow_the_vector_order_in_lua() -> None:
    data = lq.StrategicMapData(
        fog_boundaries=[lq.FogBoundary("Delhi", 20, 20, [1, 2, 3, 4, 5, 6])],
        unclaimed_resources=[],
    )
    assert "S:1 SE:2 NE:3 N:4 NW:5 SW:6" in narrate_strategic_map(data)
