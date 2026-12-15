"""spread_religion: an Apostle keeps its last charge unless allow_last is set."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState

lupa = pytest.importorskip("lupa.lua51")

FAKE = r"""
Game = {GetLocalPlayer = function() return 0 end}
Locale = {Lookup = function(s) return s end}
GameInfo = {
    Units = {[7] = {UnitType = UNIT_TYPE}},
    UnitOperations = {UNITOPERATION_SPREAD_RELIGION = {Hash = 99}},
}
UnitOperationTypes = {PARAM_X = "x", PARAM_Y = "y"}
REQUESTS = 0
UNIT = {
    GetX = function() return 3 end,
    GetY = function() return 4 end,
    GetType = function() return 7 end,
    -- Stale on purpose: the readback does not move after a spread
    GetSpreadCharges = function() return START end,
    GetMovesRemaining = function() return 1 end,
    GetName = function() return "Apostle" end,
}
UnitManager = {
    GetUnit = function() return UNIT end,
    CanStartOperation = function() return true end,
    RequestOperation = function()
        REQUESTS = REQUESTS + 1
        -- A spent last charge removes the unit
        if START - REQUESTS == 0 then
            UNIT.GetName = function() error("unit is gone") end
        end
    end,
}
"""


def _run(unit_type: str, charges: int, allow_last: bool = False) -> tuple[list[str], int]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    # Before FAKE: its GameInfo table captures UNIT_TYPE when it runs
    lua.execute(f'UNIT_TYPE = "{unit_type}" START = {charges}')
    lua.execute(FAKE)
    lua.execute(lq.build_spread_religion(0, allow_last))
    return lines, lua.eval("REQUESTS")


def test_apostle_keeps_its_last_charge_by_default() -> None:
    lines, requests = _run("UNIT_APOSTLE", 1)
    assert lines[0].startswith("ERR:LAST_CHARGE|Apostle has 1 spread charge left")
    assert "Pass allow_last=true" in lines[0]
    assert requests == 0


def test_apostle_last_charge_is_spent_with_allow_last() -> None:
    lines, requests = _run("UNIT_APOSTLE", 1, allow_last=True)
    assert lines[0] == "OK:RELIGION_SPREAD|Apostle spread religion at 3,4 (charges remaining: 0)"
    assert requests == 1


def test_apostle_with_two_charges_spreads_by_default() -> None:
    lines, requests = _run("UNIT_APOSTLE", 2)
    assert lines[0].endswith("(charges remaining: 1)")
    assert requests == 1


def test_missionary_last_charge_is_spent_by_default() -> None:
    lines, requests = _run("UNIT_MISSIONARY", 1)
    assert lines[0].endswith("(charges remaining: 0)")
    assert requests == 1


def test_readback_reports_the_pre_spread_count() -> None:
    # GetSpreadCharges still says 3 after the spread, so 3 would be wrong
    lines, _ = _run("UNIT_APOSTLE", 3)
    assert lines[0].endswith("(charges remaining: 2)")


def test_no_charges_is_still_refused() -> None:
    lines, requests = _run("UNIT_APOSTLE", 0, allow_last=True)
    assert lines[0].startswith("ERR:NO_CHARGES|")
    assert requests == 0


def test_build_defaults_keep_the_guard_on() -> None:
    assert "not false then" in lq.build_spread_religion(0)
    assert "not true then" in lq.build_spread_religion(0, True)


class _Conn:
    def __init__(self, reply: list[str]) -> None:
        self.reply = reply
        self.writes: list[str] = []

    async def execute_write(self, lua: str, timeout: float = 5.0):
        self.writes.append(lua)
        return self.reply


def test_game_state_passes_allow_last_to_the_builder() -> None:
    conn = _Conn(["OK:RELIGION_SPREAD|Apostle"])
    result = asyncio.run(GameState(conn).spread_religion(5, allow_last=True))  # type: ignore[arg-type]
    assert result == "RELIGION_SPREAD|Apostle"
    assert "not true then" in conn.writes[0]


def test_game_state_refusal_is_an_error_line() -> None:
    conn = _Conn(["ERR:LAST_CHARGE|Apostle has 1 spread charge left"])
    result = asyncio.run(GameState(conn).spread_religion(5))  # type: ignore[arg-type]
    assert result.startswith("Error: LAST_CHARGE|")


def test_unit_action_forwards_allow_last(monkeypatch) -> None:
    from civ_mcp import server

    calls: list[tuple[int, bool]] = []

    class _Game:
        async def spread_religion(self, unit_index: int, allow_last: bool = False) -> str:
            calls.append((unit_index, allow_last))
            return "ok"

    async def _logged(ctx, name, params, run):
        return await run()

    monkeypatch.setattr(server, "_get_game", lambda ctx: _Game())
    monkeypatch.setattr(server, "_logged", _logged)
    asyncio.run(server.unit_action(None, 65541, "spread_religion", allow_last=True))
    asyncio.run(server.unit_action(None, 65541, "spread_religion"))
    assert calls == [(5, True), (5, False)]
