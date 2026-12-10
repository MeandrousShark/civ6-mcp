"""attack_unit polls for the real combat outcome instead of reporting pre-combat HP."""

from __future__ import annotations

import asyncio

import pytest

from civ_mcp.game_state import GameState

MELEE_LINE = (
    "OK:MELEE_ATTACK|target:UNIT_WARRIOR at (52,8)|enemy HP:100 -> ?/100"
    "|your HP:100 -> ? CS:72|from:52,9"
)
RANGE_LINE = (
    "OK:RANGE_ATTACK|target:UNIT_WARRIOR at (52,8)|pre_hp:100/100"
    "|your HP:100|range:2 dist:2|from:52,10"
)


class FakeConn:
    """Serves the attack call, then a scripted sequence of followup reads."""

    def __init__(self, attack_line: str, followups: list[list[str]]):
        self.attack_line = attack_line
        self.followups = followups
        self.reads = 0

    async def execute_write(self, lua: str) -> list[str]:
        if "ESTIMATE|" in lua:
            return []  # no combat estimate
        if "ATTACKER|" in lua or "CITY_DEF" in lua:
            i = min(self.reads, len(self.followups) - 1)
            self.reads += 1
            return self.followups[i]
        return [self.attack_line]


@pytest.fixture
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def _gs(conn: FakeConn) -> GameState:
    gs = GameState(conn)  # type: ignore[arg-type]

    async def nop() -> str:
        return ""

    gs.dismiss_popup = nop  # type: ignore[method-assign]
    return gs


STALE = ["ATTACKER|100/100|52,9", "UNIT|UNIT_WARRIOR|100/100|owner:63"]
KILL = ["ATTACKER|92/100|52,9", "EMPTY"]
STALE_R = ["ATTACKER|100/100|52,10", "UNIT|UNIT_WARRIOR|100/100|owner:63"]


def test_melee_kill_reports_real_outcome(no_sleep) -> None:
    conn = FakeConn(MELEE_LINE, [STALE, STALE, KILL])
    out = asyncio.run(_gs(conn).attack_unit(1, 52, 8))
    assert "enemy HP:100 -> KILLED" in out
    assert "your HP:100 -> 92" in out
    assert "100 -> ?" not in out and "100 -> 100" not in out
    assert "Target eliminated" in out
    assert conn.reads == 3


def test_melee_partial_damage(no_sleep) -> None:
    hit = ["ATTACKER|84/100|52,9", "UNIT|UNIT_WARRIOR|55/100|owner:63"]
    out = asyncio.run(_gs(FakeConn(MELEE_LINE, [hit])).attack_unit(1, 52, 8))
    assert "enemy HP:100 -> 55/100" in out
    assert "your HP:100 -> 84" in out


def test_melee_poll_times_out_and_says_unconfirmed(no_sleep) -> None:
    conn = FakeConn(MELEE_LINE, [STALE])
    out = asyncio.run(_gs(conn).attack_unit(1, 52, 8))
    assert "enemy HP:100 -> unconfirmed" in out
    assert "your HP:100 -> 100" in out  # attacker read was clean, just unchanged
    assert conn.reads == 5  # t = 0, .25, .5, .75, 1.0


def test_melee_attacker_gone_is_reported(no_sleep) -> None:
    dead = ["ATTACKER|GONE", "UNIT|UNIT_WARRIOR|80/100|owner:63"]
    out = asyncio.run(_gs(FakeConn(MELEE_LINE, [dead])).attack_unit(1, 52, 8))
    assert "your HP:100 -> DEAD" in out


def test_ranged_reads_attacker_and_target(no_sleep) -> None:
    hit = ["ATTACKER|100/100|52,10", "UNIT|UNIT_WARRIOR|60/100|owner:63"]
    out = asyncio.run(_gs(FakeConn(RANGE_LINE, [STALE_R, hit])).attack_unit(1, 52, 8))
    assert "damage dealt:40" in out
    assert "your HP now:100/100" in out



def test_ranged_kill(no_sleep) -> None:
    out = asyncio.run(
        _gs(FakeConn(RANGE_LINE, [["ATTACKER|100/100|52,10", "EMPTY"]])).attack_unit(
            1, 52, 8
        )
    )
    assert "(killed)" in out
    assert "Target eliminated" in out


MELEE_FAKE = r"""
Game = {GetLocalPlayer = function() return 0 end}
GameInfo = {Units = {[0] = {UnitType = "UNIT_MAN_AT_ARMS", Combat = 45, RangedCombat = 0, Range = 0},
                     [1] = {UnitType = "UNIT_WARRIOR", Combat = 20}}}
UnitOperationTypes = {PARAM_X = "x", PARAM_Y = "y", PARAM_MODIFIERS = "m", RANGE_ATTACK = "ra",
                      AIR_ATTACK = "aa", MOVE_TO = "mv"}
UnitOperationMoveModifiers = {ATTACK = 1}
Locale = {Lookup = function(s) return s end}
PlayerConfigurations = {}
Players = {[0] = {GetDiplomacy = function() return {IsAtWarWith = function() return true end} end}}
local pos = {x = START_X, y = 10}
local enemy = {
    GetOwner = function() return 63 end, GetType = function() return 1 end,
    GetMaxDamage = function() return 100 end, GetDamage = function() return 0 end,
}
local unit = {
    GetX = function() return pos.x end, GetY = function() return pos.y end,
    GetType = function() return 0 end,
    GetMaxDamage = function() return 100 end, GetDamage = function() return 0 end,
    GetMovesRemaining = function() return 2 end, HasMovedIntoZOC = function() return false end,
}
UnitManager = {
    GetUnit = function() return unit end,
    CanStartOperation = function(_, op) return op == "mv" end,
    -- MOVE_TO with ATTACK moves next to the target synchronously
    RequestOperation = function(_, op) if op == "mv" then pos.x = 51 end end,
}
Map = {
    GetPlotDistance = function(x1, _, x2) return math.abs(x1 - x2) end,
    GetUnitsAt = function()
        return {Units = function()
            local i = 0
            return function() i = i + 1; if i == 1 then return enemy end end
        end}
    end,
}
"""


def test_melee_from_tile_is_the_post_move_tile() -> None:
    import lupa.lua51 as lua51

    import civ_mcp.lua as lq
    from civ_mcp.game_state import _extract_origin

    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.globals().START_X = 49  # two tiles from the target at (52,10)
    lua.execute(MELEE_FAKE)
    lua.execute(lq.build_attack_unit(1, 52, 10))
    attack = next(l for l in lines if l.startswith("OK:MELEE_ATTACK"))
    assert _extract_origin(attack[3:]) == (51, 10)


def test_attacker_position_equal_to_origin_is_not_resolved(no_sleep) -> None:
    # Pre-combat read at the post-move origin must keep polling
    line = MELEE_LINE.replace("from:52,9", "from:51,9")
    stale = ["ATTACKER|100/100|51,9", "UNIT|UNIT_WARRIOR|100/100|owner:63"]
    conn = FakeConn(line, [stale])
    out = asyncio.run(_gs(conn).attack_unit(1, 52, 8))
    assert "moved to" not in out
    assert conn.reads == 5
