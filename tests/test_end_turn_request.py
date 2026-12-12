"""end_turn must not send ACTION_ENDTURN the game will drop, and must notice a drop."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.end_turn import _end_turn_preflight, _end_turn_request_dropped

FAKE_UI = r"""
Game = {GetLocalPlayer = function() return 0 end}
Players = {}
for i = 0, 62 do
    local alive = i <= 4
    Players[i] = {IsAlive = function(self) return alive end}
end
PlayerConfigurations = {}
PlayerConfigurations[3] = {GetCivilizationShortDescription = function() return "Egypt" end}
Locale = {Lookup = function(s) return s end}
UI = {
    IsProcessingMessages = function() return CFG_BUSY end,
    CanEndTurn = function() return CFG_CAN end,
}
DiplomacyManager = {FindOpenSessionID = function(me, i)
    if i > 4 then error("dead slot") end
    return CFG_SESSIONS[i] or -1
end}
local controls = {
    ["/InGame/DiplomacyActionView"] = {IsHidden = function() return not CFG_DAV end},
    ["/InGame/DiplomacyDealView"] = {IsHidden = function() return not CFG_DEAL end},
}
ContextPtr = {LookUpControl = function(self, p) return controls[p] end}
"""


def _preflight(busy=False, can=True, sessions="{}", dav=False, deal=False):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    b = lambda v: "true" if v else "false"  # noqa: E731
    lua.execute(
        f"CFG_BUSY = {b(busy)} CFG_CAN = {b(can)} CFG_SESSIONS = {sessions} "
        f"CFG_DAV = {b(dav)} CFG_DEAL = {b(deal)}"
    )
    lua.execute(FAKE_UI)
    lua.execute(lq.build_end_turn_preflight())
    return lines[0]


def test_preflight_ok_when_nothing_is_open():
    assert _preflight() == "ENDTURN_OK"


def test_preflight_reports_open_session_and_screens():
    line = _preflight(sessions="{[3] = 7}", dav=True, deal=True)
    assert line.startswith("ENDTURN_BLOCKED|")
    assert "Egypt" in line
    assert "leader screen is open" in line
    assert "trade deal screen is open" in line


@pytest.mark.parametrize("kw", [{"busy": True}, {"can": False}])
def test_preflight_mirrors_action_panel_checks(kw):
    assert _preflight(**kw).startswith("ENDTURN_BLOCKED|")


class FakeGS:
    def __init__(self, writes=None, reads=None):
        self.conn = self
        self._writes = list(writes or [])
        self._reads = list(reads or [])
        self.write_calls = 0
        self.read_calls = 0

    async def execute_write(self, lua, timeout=5.0):
        self.write_calls += 1
        return self._writes.pop(0) if self._writes else ["ENDTURN_OK"]

    async def execute_read(self, lua, timeout=5.0):
        self.read_calls += 1
        if not self._reads:
            raise RuntimeError("no more samples")
        return self._reads.pop(0)


@pytest.fixture
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def test_preflight_block_is_rechecked(no_sleep):
    gs = FakeGS(writes=[["ENDTURN_BLOCKED|the game is busy processing messages"], ["ENDTURN_OK"]])
    assert asyncio.run(_end_turn_preflight(gs)) is None
    assert gs.write_calls == 2


def test_preflight_persistent_block_returns_reason(no_sleep):
    blocked = ["ENDTURN_BLOCKED|a leader screen is open"]
    gs = FakeGS(writes=[blocked, blocked])
    assert asyncio.run(_end_turn_preflight(gs)) == "a leader screen is open"


def test_preflight_errors_do_not_block(no_sleep):
    class Broken(FakeGS):
        async def execute_write(self, lua, timeout=5.0):
            raise RuntimeError("boom")

    assert asyncio.run(_end_turn_preflight(Broken())) is None


STUCK = ["TURNSTATE|true|0|133"]


def test_dropped_needs_two_stuck_samples(no_sleep):
    gs = FakeGS(reads=[STUCK, STUCK])
    assert asyncio.run(_end_turn_request_dropped(gs, 133)) is True
    assert gs.read_calls == 2


@pytest.mark.parametrize(
    "samples",
    [
        [["TURNSTATE|false|1|133"]],  # we're done, AIs processing
        [["TURNSTATE|true|2|133"]],  # simultaneous-turn timing: others active
        [STUCK, ["TURNSTATE|false|3|133"]],  # accepted between samples
        [STUCK, ["TURNSTATE|true|0|134"]],  # turn advanced between samples
        [["garbage"]],
        [],  # read failure
    ],
)
def test_not_dropped(no_sleep, samples):
    gs = FakeGS(reads=samples)
    assert asyncio.run(_end_turn_request_dropped(gs, 133)) is False


def test_parse_turn_activity():
    assert lq.parse_turn_activity(["x", "TURNSTATE|true|0|133"]) == (True, 0, 133)
    assert lq.parse_turn_activity(["TURNSTATE|true|x|1"]) is None


BLOCKER_FAKE = r"""
EndTurnBlockingTypes = {ENDTURN_BLOCKING_CIVIC = 11, ENDTURN_BLOCKING_RESEARCH = 12}
NotificationManager = {GetFirstEndTurnBlocking = function(me) return CFG_BT end}
"""


def _blocked_line(bt):
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(f"CFG_BUSY = false CFG_CAN = false CFG_SESSIONS = {{}} CFG_DAV = false CFG_DEAL = false CFG_BT = {bt}")
    lua.execute(FAKE_UI)
    lua.execute(BLOCKER_FAKE)
    lua.execute(lq.build_end_turn_preflight())
    return lines[0]


def test_preflight_names_the_blocking_type():
    assert "blocked by ENDTURN_BLOCKING_CIVIC" in _blocked_line(11)


def test_preflight_unknown_blocking_type_still_reports():
    assert "unknown end-turn blocker" in _blocked_line(0)
    assert "unknown end-turn blocker" in _blocked_line(99)
