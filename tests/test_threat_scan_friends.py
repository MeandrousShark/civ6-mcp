"""Threat scan: allies and declared friends are not threats."""

from __future__ import annotations

import asyncio

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
from civ_mcp.game_state import GameState  # noqa: E402

FAKE_GAME = r"""
local function iter(list)
    return function()
        local i = 0
        return function() i = i + 1; if list[i] then return i, list[i] end end
    end
end
GameInfo = {Units = {[0] = {UnitType = "UNIT_WARRIOR", Combat = 20, RangedCombat = 0}}}
Map = {GetPlotDistance = function() return 4 end}
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
PlayersVisibility = {[0] = {IsVisible = function() return true end}}

local function mkUnit(id)
    return {
        GetX = function() return 20 + id end, GetY = function() return 5 end,
        GetType = function() return 0 end, GetID = function() return id end,
        GetMaxDamage = function() return 100 end, GetDamage = function() return 0 end,
    }
end
-- pid -> {diplomatic state index, at war}
local relations = {[1] = {0, false}, [2] = {1, false}, [3] = {3, false}, [4] = {6, true}, [63] = {-1, true}}
Players = {}
PlayerConfigurations = {}
Players[0] = {
    GetCities = function() return {Members = iter({})} end,
    GetUnits = function() return {Members = iter({})} end,
    GetDiplomacy = function()
        return {IsAtWarWith = function(_, pid) return relations[pid][2] end}
    end,
}
for pid, rel in pairs(relations) do
    Players[pid] = {
        IsAlive = function() return true end,
        IsMajor = function() return pid ~= 63 end,
        GetUnits = function() return {Members = iter({mkUnit(pid)})} end,
    }
    -- The real GameCore state has no GetDiplomaticAI; only InGame does
    if IN_GAME then
        Players[pid].GetDiplomaticAI = function()
            return {GetDiplomaticStateIndex = function() return rel[1] end}
        end
    end
    PlayerConfigurations[pid] = {GetCivilizationShortDescription = function() return "Civ" .. pid end}
end
"""


def _run(code: str, *, in_game: bool) -> list[str]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.globals().IN_GAME = in_game
    lua.execute(FAKE_GAME)
    lua.execute(code)
    return lines


class FakeConn:
    """execute_read is GameCore, execute_write is InGame, like the real one."""

    def __init__(self, ingame_fails: bool = False):
        self.ingame_fails = ingame_fails

    async def execute_read(self, code: str, timeout: float = 5.0) -> list[str]:
        return _run(code, in_game=False)

    async def execute_write(self, code: str, timeout: float = 5.0) -> list[str]:
        if self.ingame_fails:
            raise RuntimeError("InGame unavailable")
        return _run(code, in_game=True)


def _scan(**kw) -> list[lq.ThreatInfo]:
    return asyncio.run(GameState(FakeConn(**kw)).get_threat_scan())  # type: ignore[arg-type]


def test_gamecore_scan_alone_cannot_see_diplomatic_state() -> None:
    # Guards the fake: the raw scan must run in GameCore without GetDiplomaticAI
    lines = _run(lq.build_threat_scan_query(), in_game=False)
    owners = {t.owner_id for t in lq.parse_threat_scan_response(lines)}
    assert owners == {1, 2, 3, 4, 63}


def test_friendly_query_lists_allies_and_declared_friends() -> None:
    lines = _run(lq.build_friendly_players_query(), in_game=True)
    assert lq.parse_friendly_players(lines) == {1, 2}


def test_allies_and_declared_friends_are_not_threats() -> None:
    owners = {t.owner_id for t in _scan()}
    assert 1 not in owners  # allied
    assert 2 not in owners  # declared friend


def test_neutral_war_and_barbarian_units_stay_threats() -> None:
    owners = {t.owner_id for t in _scan()}
    assert owners == {3, 4, 63}


def test_scan_is_unfiltered_when_the_friend_lookup_fails() -> None:
    owners = {t.owner_id for t in _scan(ingame_fails=True)}
    assert owners == {1, 2, 3, 4, 63}
