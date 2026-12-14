"""promote_unit must use the game's PROMOTE command, not GameCore SetPromotion."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState
from civ_mcp.lua.governance import build_promote_unit, build_unit_promotions_query
from civ_mcp.narrate import narrate_unit_promotions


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
    GetCommandTargets = function(u, cmd)
        return {promos = TARGETS}
    end,
    RequestCommand = function(u, cmd, params)
        REQUESTS[#REQUESTS + 1] = {cmd = cmd, value = params.ptype}
    end,
}
"""


def _run(offered: str, has: str = "{}", targets: str = "{}"):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(f"OFFERED = {offered} TARGETS = {targets} HAS = {has}")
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


# ---------------------------------------------------------------------------
# Promotion listing under lupa: the same offer list promote_unit uses
# ---------------------------------------------------------------------------

LIST_FAKE = r"""
CALLS = {can = 0, targets = 0}
local function each(list)
    local i = 0
    return function()
        i = i + 1
        return list[i]
    end
end
local rows = {
    {UnitPromotionType = "PROMOTION_RANGER", Index = 4, Hash = 1004, Name = "Ranger", Description = "Ranger desc", PromotionClass = "PROMOTION_CLASS_RECON"},
    {UnitPromotionType = "PROMOTION_ALPINE", Index = 5, Hash = 1005, Name = "Alpine", Description = "Alpine desc", PromotionClass = "PROMOTION_CLASS_RECON"},
    {UnitPromotionType = "PROMOTION_TORTOISE", Index = 6, Hash = 1006, Name = "Tortoise", Description = "Tortoise desc", PromotionClass = "PROMOTION_CLASS_MELEE"},
}
GameInfo = {
    UnitPromotions = setmetatable({}, {__call = function() return each(rows) end}),
    Units = {[7] = {UnitType = "UNIT_SCOUT", PromotionClass = "PROMOTION_CLASS_RECON"}},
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
    GetExperiencePoints = function() return XP end,
    GetExperienceForNextLevel = function() return 15 end,
}
local unit = {
    GetX = function() return 5 end,
    GetID = function() return 3997715 end,
    GetType = function() return 7 end,
    GetExperience = function() return exp end,
    GetDamage = function() return 0 end,
}
UnitManager = {
    GetUnit = function() return unit end,
    CanStartCommand = function()
        CALLS.can = CALLS.can + 1
        return true, {promos = OFFERED}
    end,
    GetCommandTargets = function()
        CALLS.targets = CALLS.targets + 1
        return {promos = TARGETS}
    end,
}
"""


def _list(offered: str = "{}", targets: str = "{}", has: str = "{}", xp: int = 15):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(f"OFFERED = {offered} TARGETS = {targets} HAS = {has} XP = {xp}")
    lua.execute(LIST_FAKE)
    lua.execute(build_unit_promotions_query(3))
    return lua, lines


def _promo_types(lines: list[str]) -> list[str]:
    return [line.split("|")[1] for line in lines if line.startswith("PROMO|")]


def test_listing_shows_only_what_the_game_offers():
    lua, lines = _list(offered="{5}")
    assert _promo_types(lines) == ["PROMOTION_ALPINE"]
    assert "XP|15|15|0" in lines
    assert lua.eval("CALLS.can") == 1


def test_listing_with_nothing_offered_at_threshold():
    _, lines = _list(offered="{}")
    assert _promo_types(lines) == []
    status = lq.parse_unit_promotions_response(lines)
    assert (status.xp, status.xp_needed, status.promotions) == (15, 15, [])
    assert "offers no promotion" in narrate_unit_promotions(status)


def test_listing_below_threshold_does_not_ask_the_game():
    lua, lines = _list(offered="{5}", xp=5)
    assert _promo_types(lines) == []
    assert "XP|5|15|0" in lines
    assert lua.eval("CALLS.can") == 0


def test_listing_hides_promotions_the_unit_already_has():
    _, lines = _list(offered="{5}", has="{[5] = true}")
    assert _promo_types(lines) == []


def test_listing_falls_back_to_command_targets_when_the_list_is_empty():
    lua, lines = _list(offered="{}", targets="{4}")
    assert _promo_types(lines) == ["PROMOTION_RANGER"]
    assert lua.eval("CALLS.targets") == 1


def test_listing_ignores_command_targets_when_the_game_lists_promotions():
    lua, lines = _list(offered="{5}", targets="{4}")
    assert _promo_types(lines) == ["PROMOTION_ALPINE"]
    assert lua.eval("CALLS.targets") == 0


def test_listing_reads_the_unit_in_ingame_context():
    src = build_unit_promotions_query(3)
    assert "UnitManager.GetUnit(me, 3)" in src
    assert "FindID" not in src
    assert "CanPromote" not in src


def test_promote_uses_command_targets_when_the_list_is_empty():
    lua, lines = _run("{}", targets="{4}")
    assert lines[0] == "OK:PROMOTE_REQUESTED|1|15|false|30|Tortoise"
    assert lua.eval("REQUESTS[1].value") == 4


def test_promote_with_nothing_offered_says_so():
    _, lines = _run("{}")
    assert lines[0] == (
        "ERR:CANNOT_PROMOTE|PROMOTION_TORTOISE is not offered by the game. Offered: none"
    )


def test_get_unit_promotions_reads_the_offer_list_in_ingame_context():
    conn = FakeConn(
        ["UNIT|3|19|UNIT_SCOUT", "XP|15|15|0", "PROMO|PROMOTION_ALPINE|Alpine|desc"],
        [],
    )
    status = asyncio.run(GameState(conn).get_unit_promotions(3997715))  # type: ignore[arg-type]
    assert conn.reads == []
    assert [p.promotion_type for p in status.promotions] == ["PROMOTION_ALPINE"]


def _status(xp: int) -> lq.UnitPromotionStatus:
    return lq.UnitPromotionStatus(
        unit_id=3997715,
        unit_index=19,
        unit_type="UNIT_SCOUT",
        xp=xp,
        xp_needed=15,
    )


def test_narrate_says_when_xp_is_there_but_nothing_is_offered():
    text = narrate_unit_promotions(_status(15))
    assert "offers no promotion" in text
    assert "15/15" in text


def test_narrate_shows_xp_below_the_threshold():
    assert "XP 5/15" in narrate_unit_promotions(_status(5))
