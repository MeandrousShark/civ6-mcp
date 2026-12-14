"""World Congress countdown is hidden until the Congress convenes (Medieval era)."""

from __future__ import annotations

import asyncio

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402
import civ_mcp.narrate as nr  # noqa: E402
import test_scripting_snapshot as ts  # noqa: E402
from civ_mcp.end_turn import _world_congress_gate  # noqa: E402
from civ_mcp.scripting import snapshot as sn  # noqa: E402

FAKE = r"""
MEETING = {TurnsLeft = 3}
IN_SESSION = false
ERA = 1
DB = {MakeHash = function(s) return s end}
EndTurnBlockingTypes = {ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION = 9}
NotificationManager = {GetList = function() return {} end}
Locale = {Lookup = function(s) return s end}
PlayerConfigurations = {}
Players = {[0] = {GetFavor = function() return 45 end,
    GetDiplomacy = function() return {HasMet = function() return true end} end}}
GlobalParameters = {WORLD_CONGRESS_INITIAL_ERA = 2}
Game = {
    GetLocalPlayer = function() return 0 end,
    GetEras = function() return {GetCurrentEra = function() return ERA end} end,
    GetWorldCongress = function()
        return {
            IsInSession = function() return IN_SESSION end,
            GetMeetingStatus = function() return MEETING end,
            GetVotesandFavorCost = function() return {MaxVotes = 1, [0] = 0, [1] = 6} end,
            GetResolutions = function() return {} end,
            GetProposals = function() return {Proposals = {}} end,
        }
    end,
}
"""


def _status(extra: str = "") -> lq.WorldCongressStatus:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    if extra:
        lua.execute(extra)
    lua.execute(lq.build_world_congress_query())
    return lq.parse_world_congress_response(lines)


def _resolution() -> lq.CongressResolution:
    return lq.CongressResolution(
        resolution_type="WC_RES_X",
        resolution_hash=111,
        name="X",
        target_kind="PLAYER",
        effect_a="",
        effect_b="",
        possible_targets=[],
        is_passed=False,
    )


def _not_convened(**kw) -> lq.WorldCongressStatus:
    base = dict(
        is_in_session=False,
        turns_until_next=-1,
        favor=45,
        max_votes=1,
        favor_costs=[],
        resolutions=[],
        proposals=[],
    )
    base.update(kw)
    return lq.WorldCongressStatus(**base)  # type: ignore[arg-type]


class _GS:
    def __init__(self, status):
        self.status = status
        self.conn = self

    async def get_world_congress(self):
        return self.status

    async def execute_write(self, lua, timeout=5.0):
        return []


def test_countdown_hidden_before_the_congress_convenes() -> None:
    st = _status("ERA = 1")
    assert st.turns_until_next == -1 and not st.is_in_session


def test_countdown_kept_once_the_era_is_reached() -> None:
    assert _status("ERA = 2").turns_until_next == 3
    assert _status("ERA = 5").turns_until_next == 3


def test_session_under_way_is_never_hidden() -> None:
    st = _status("ERA = 1; IN_SESSION = true; MEETING = {TurnsLeft = 0}")
    assert st.is_in_session and st.turns_until_next == 0


def test_no_era_api_keeps_the_countdown() -> None:
    assert _status("Game.GetEras = nil").turns_until_next == 3


def test_narrate_says_not_convened_and_never_fires_for_hidden_countdown() -> None:
    text = nr.narrate_world_congress(_not_convened())
    assert "Not yet convened" in text
    assert "FIRES THIS TURN" not in text and "IN SESSION" not in text


def test_end_turn_gate_ignores_a_congress_that_has_not_convened() -> None:
    st = _not_convened(resolutions=[_resolution()])
    assert asyncio.run(_world_congress_gate(_GS(st))) is None  # type: ignore[arg-type]
    st = _not_convened(turns_until_next=0, resolutions=[_resolution()])
    msg = asyncio.run(_world_congress_gate(_GS(st)))  # type: ignore[arg-type]
    assert msg and "fires this turn" in msg


def test_snapshot_has_no_wc_header_or_tripwire_before_the_congress() -> None:
    gs = ts.FakeGS([ts._unit(65536, 5, 5)], [ts._city(1, "Rome", 4, 4)], [], [], ["---END---"])

    async def wc():
        return _status("ERA = 1")

    gs.get_world_congress = wc
    snap = asyncio.run(sn.capture(gs))
    assert snap["wc"] is None and sn._wc_note(snap["wc"]) == ""
    rep = sn.build_report(snap, None, None)
    assert not [w for w in rep["tripwires"] if w["kind"] == "WC_SOON"]

    async def convened():
        return _status("ERA = 2")

    gs.get_world_congress = convened
    snap = asyncio.run(sn.capture(gs))
    assert sn._wc_note(snap["wc"]) == " | WC in 3 turns"
