"""promote_unit must use the game's PROMOTE command, not GameCore SetPromotion."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState
from civ_mcp.lua.governance import build_promote_unit


def test_promote_heals_by_game_parameter_not_to_full():
    lua = build_promote_unit(3, "PROMOTION_TORTOISE")
    assert "SetDamage(0)" not in lua
    # The engine applies EXPERIENCE_PROMOTE_HEALED itself on a real promote.
    assert "SetDamage" not in lua
    assert "EXPERIENCE_PROMOTE_HEALED" not in lua


def test_promote_uses_the_ui_command_path():
    lua = build_promote_unit(3, "PROMOTION_TORTOISE")
    assert "UnitManager.CanStartCommand(" in lua or "UnitManager.CanStartCommand," in lua
    assert "UnitCommandResults.PROMOTIONS" in lua
    assert "UnitManager.RequestCommand(unit, UnitCommandTypes.PROMOTE, params)" in lua
    assert "params[UnitCommandTypes.PARAM_PROMOTION_TYPE] = value" in lua
    assert "SetPromotion" not in lua
    assert "StoredPromotions" not in lua


# ---------------------------------------------------------------------------
# Builder under lupa against a fake InGame unit
# ---------------------------------------------------------------------------

FAKE = r"""
REQUESTS = {}
GameInfo = {UnitPromotions = {}}
local rows = {
    {UnitPromotionType = "PROMOTION_TORTOISE", Index = 4, Hash = 1004, Name = "Tortoise"},
    {UnitPromotionType = "PROMOTION_BATTLECRY", Index = 5, Hash = 1005, Name = "Battlecry"},
}
for _, r in ipairs(rows) do
    GameInfo.UnitPromotions[r.UnitPromotionType] = r
    GameInfo.UnitPromotions[r.Index] = r
end
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
UnitCommandTypes = {PROMOTE = 77, PARAM_PROMOTION_TYPE = "ptype"}
UnitCommandResults = {PROMOTIONS = "promos"}
local exp = {
    HasPromotion = function(self, i) return HAS[i] == true end,
    GetLevel = function() return 1 end,
    GetExperienceForNextLevel = function() return 15 end,
}
local unit = {
    GetX = function() return 5 end,
    GetExperience = function() return exp end,
    GetDamage = function() return 30 end,
}
UnitManager = {
    GetUnit = function() return unit end,
    CanStartCommand = function(u, cmd, test, results)
        return true, {promos = OFFERED}
    end,
    RequestCommand = function(u, cmd, params)
        REQUESTS[#REQUESTS + 1] = {cmd = cmd, value = params.ptype}
    end,
}
"""


def _run(offered: str, has: str = "{}"):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(f"OFFERED = {offered} HAS = {has}")
    lua.execute(FAKE)
    lua.execute(build_promote_unit(3, "PROMOTION_TORTOISE"))
    return lua, lines


def test_passes_the_value_the_game_lists():
    lua, lines = _run("{4, 5}")
    assert lines[0] == "OK:PROMOTE_REQUESTED|1|15|false|30|Tortoise"
    assert lua.eval("#REQUESTS") == 1
    assert lua.eval("REQUESTS[1].cmd") == 77
    assert lua.eval("REQUESTS[1].value") == 4


def test_matches_a_hash_listing_too():
    lua, _ = _run("{1004}")
    assert lua.eval("REQUESTS[1].value") == 1004


def test_not_offered_is_a_clear_error():
    lua, lines = _run("{5}")
    assert lines[0].startswith("ERR:CANNOT_PROMOTE|")
    assert "PROMOTION_BATTLECRY" in lines[0]
    assert lua.eval("#REQUESTS") == 0


def test_already_has_and_not_offered():
    lua, lines = _run("{}", has="{[4] = true}")
    assert lines[0] == "ERR:ALREADY_HAS_PROMOTION|PROMOTION_TORTOISE"
    assert lua.eval("#REQUESTS") == 0


def test_phantom_promotion_still_requested_if_game_offers_it():
    # SetPromotion left the promotion without a level-up; if the game still
    # lists it, the real command is what fixes the level.
    lua, lines = _run("{4}", has="{[4] = true}")
    assert lines[0].startswith("OK:PROMOTE_REQUESTED|1|15|true|")
    assert lua.eval("#REQUESTS") == 1


# ---------------------------------------------------------------------------
# GameState verification
# ---------------------------------------------------------------------------


class FakeConn:
    def __init__(self, request_reply: list[str], states: list[list[str]]):
        self.request_reply = request_reply
        self.states = states
        self.writes: list[str] = []
        self.reads: list[str] = []

    async def execute_write(self, lua: str, timeout: float = 5.0):
        self.writes.append(lua)
        if "PROMO_STATE|" in lua:
            return self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return self.request_reply

    async def execute_read(self, lua: str, timeout: float = 5.0):
        self.reads.append(lua)
        return []


@pytest.fixture
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


REQ = ["OK:PROMOTE_REQUESTED|1|15|false|30|Helmsman"]


def test_verified_when_level_advances(no_sleep):
    conn = FakeConn(REQ, [["PROMO_STATE|false|1|15|30"], ["PROMO_STATE|true|2|30|0"]])
    result = asyncio.run(GameState(conn).promote_unit(3997715, "PROMOTION_HELMSMAN"))  # type: ignore[arg-type]
    assert result == "PROMOTED|Helmsman|level:1->2|next_xp:15->30|damage:30->0"
    assert conn.reads == []  # no GameCore SetPromotion path


def test_promotion_without_level_up_is_an_error(no_sleep):
    conn = FakeConn(REQ, [["PROMO_STATE|true|1|15|30"]])
    result = asyncio.run(GameState(conn).promote_unit(3997715, "PROMOTION_HELMSMAN"))  # type: ignore[arg-type]
    assert result.startswith("Error: PROMOTION_NOT_APPLIED|")
    assert not any("SetPromotion" in w for w in conn.writes)


def test_request_errors_pass_through(no_sleep):
    conn = FakeConn(["ERR:CANNOT_PROMOTE|x"], [["PROMO_STATE|true|2|30|0"]])
    result = asyncio.run(GameState(conn).promote_unit(1, "PROMOTION_HELMSMAN"))  # type: ignore[arg-type]
    assert result == "Error: CANNOT_PROMOTE|x"
    assert len(conn.writes) == 1


def test_parsers():
    assert lq.parse_promote_requested("PROMOTE_REQUESTED|1|15|true|20|A|B") == (
        1,
        15,
        True,
        20,
        "A|B",
    )
    assert lq.parse_promote_requested("PROMOTED|x") is None
    assert lq.parse_unit_promotion_state(["noise", "PROMO_STATE|true|2|30|0"]) == (
        True,
        2,
        30,
        0,
    )
