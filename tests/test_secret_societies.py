"""Secret Societies: SOCIETY lines, governor filtering, narration, SOCIETY_DISCOVERED."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import civ_mcp.lua as lq
import civ_mcp.narrate as nr
from civ_mcp.lua import models as m
from civ_mcp.scripting import snapshot as sn
from civ_mcp.scripting.daemon import ConnState
from test_scripting_fakes import make_dispatcher, req

# Societies are rows 0..3; hashes are negative on purpose. AWARE holds the keys
# IsAwareOfSecretSociety answers true for, MEMBER is what GetSecretSociety returns.
FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
local function rows(list)
    local t = setmetatable({}, {__call = function()
        local i = 0
        return function() i = i + 1 return list[i] end
    end})
    for _, r in ipairs(list) do t[r.Index] = r; t[r.Hash] = r; t[r.GovernorType or r.SecretSocietyType] = r end
    return t
end
local socs = {
    {Index = 0, Hash = -100, SecretSocietyType = "SECRETSOCIETY_OWLS_OF_MINERVA",
     Name = "Owls", Description = "Owl|text", GovernorType = "GOVERNOR_OWLS_OF_MINERVA"},
    {Index = 1, Hash = -101, SecretSocietyType = "SECRETSOCIETY_HERMETIC_ORDER",
     Name = "Hermetic", Description = "Herm", GovernorType = "GOVERNOR_HERMETIC_ORDER"},
}
local socTable = rows(socs)
if SOCIETIES_ON then GameInfo = {SecretSocieties = socTable} else GameInfo = {} end
local govs = {
    {Index = 0, GovernorType = "GOVERNOR_MAGNUS", TransitionStrength = 1, Hash = 1,
     Name = "Magnus", Title = "Steward"},
    {Index = 1, GovernorType = "GOVERNOR_OWLS_OF_MINERVA", TransitionStrength = 1, Hash = 2,
     Name = "Owls gov", Title = "Owl"},
    {Index = 2, GovernorType = "GOVERNOR_HERMETIC_ORDER", TransitionStrength = 1, Hash = 3,
     Name = "Hermetic gov", Title = "Hermit"},
}
GameInfo.Governors = rows(govs)
GameInfo.GovernorPromotionSets = function() return function() return nil end end
local pGovs = {
    GetGovernorPoints = function() return 2 end,
    GetGovernorPointsSpent = function() return 0 end,
    CanAppoint = function() return true end,
    HasGovernor = function(_, h) return HAS and HAS[h] or false end,
    GetGovernor = function() return {GetAssignedCity = function() return nil end,
        HasPromotion = function() return false end} end,
    GetSecretSociety = function() return MEMBER end,
    IsAwareOfSecretSociety = function(_, key)
        if AWARE_ERR then error("boom") end
        return AWARE[key] == true
    end,
}
Players = {[0] = {GetGovernors = function() return pGovs end}}
"""


def _run(query: str, *, on=True, aware=(), member=-1, has=None, aware_err=False) -> list[str]:
    lupa = pytest.importorskip("lupa.lua51")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(f"SOCIETIES_ON = {'true' if on else 'false'}")
    lua.execute(f"MEMBER = {member}")
    lua.execute(f"AWARE_ERR = {'true' if aware_err else 'false'}")
    lua.execute("AWARE = {" + ",".join(f"[{k}]=true" for k in aware) + "}")
    lua.execute("HAS = {" + ",".join(f"[{k}]=true" for k in (has or [])) + "}")
    lua.execute(FAKE)
    lua.execute(query)
    return lines


def _soc(**kw) -> list[m.SecretSociety]:
    return lq.parse_society_lines(_run(lq.build_society_query(), **kw))


def _avail(**kw) -> list[str]:
    st = lq.parse_governors_response(_run(lq.build_governors_query(), **kw))
    return [g.governor_type for g in st.available_to_appoint]


def test_mode_off_prints_nothing_and_governors_unchanged():
    lines = _run(lq.build_society_query(), on=False)
    assert lines == [lq.SENTINEL]
    assert _soc(on=False) == []
    gl = _run(lq.build_governors_query(), on=False)
    assert not [x for x in gl if x.startswith("SOCIETY|")]
    st = lq.parse_governors_response(gl)
    assert st.societies == []
    assert _avail(on=False) == [
        "GOVERNOR_MAGNUS", "GOVERNOR_OWLS_OF_MINERVA", "GOVERNOR_HERMETIC_ORDER",
    ]


def test_flags_and_pipe_replacement():
    socs = _soc(aware=[0])
    assert [(s.society_type, s.aware, s.member) for s in socs] == [
        ("SECRETSOCIETY_OWLS_OF_MINERVA", True, False),
        ("SECRETSOCIETY_HERMETIC_ORDER", False, False),
    ]
    assert socs[0].governor_type == "GOVERNOR_OWLS_OF_MINERVA"
    assert socs[0].name == "Owls"
    assert socs[0].description == "Owl/text"
    assert _run(lq.build_society_query(), aware=[0])[-1] == lq.SENTINEL


def test_hash_fallback_and_errors():
    assert [s.aware for s in _soc(aware=[-101])] == [False, True]
    # every awareness lookup failing reads as not aware, not as a crash
    assert [s.aware for s in _soc(aware_err=True)] == [False, False]


def test_member_flag_and_implied_awareness():
    socs = _soc(member=1)
    assert [(s.aware, s.member) for s in socs] == [(False, False), (True, True)]
    # GetSecretSociety may return the hash instead of the index
    assert [s.member for s in _soc(member=-100)] == [True, False]


def test_undiscovered_society_governors_are_not_available():
    assert _avail() == ["GOVERNOR_MAGNUS"]
    assert _avail(aware=[1]) == ["GOVERNOR_MAGNUS", "GOVERNOR_HERMETIC_ORDER"]
    assert _avail(aware=[0, 1]) == [
        "GOVERNOR_MAGNUS", "GOVERNOR_OWLS_OF_MINERVA", "GOVERNOR_HERMETIC_ORDER",
    ]


def test_member_hides_other_society_governors():
    # member of Hermetic (appointed, so HasGovernor puts it under APPOINTED), aware of Owls
    lines = _run(lq.build_governors_query(), member=1, aware=[0], has=[3])
    st = lq.parse_governors_response(lines)
    assert [g.governor_type for g in st.available_to_appoint] == ["GOVERNOR_MAGNUS"]
    assert [g.governor_type for g in st.appointed] == ["GOVERNOR_HERMETIC_ORDER"]
    assert len(st.societies) == 2


def _gov_status(societies):
    return m.GovernorStatus(points_available=1, points_spent=0, can_appoint=True, societies=societies)


def _s(name, gov, aware, member=False, desc=""):
    return m.SecretSociety("T_" + name, gov, name, aware, member, desc)


def test_narrate_join_and_undiscovered():
    out = nr.narrate_governors(
        _gov_status([_s("Owls", "GOVERNOR_OWLS", True, desc="Wise"), _s("Hermetic", "GOVERNOR_H", False)])
    )
    assert "Secret Societies:" in out
    assert (
        'Owls - discovered, can JOIN: appoint_governor("GOVERNOR_OWLS") '
        "(permanent, only one society ever)"
    ) in out
    assert "    Wise" in out
    assert "Not yet discovered: Hermetic" in out
    assert "MEMBER" not in out


def test_narrate_member():
    out = nr.narrate_governors(
        _gov_status([_s("Owls", "GOVERNOR_OWLS", True), _s("Hermetic", "GOVERNOR_H", True, member=True)])
    )
    assert "MEMBER of Hermetic" in out
    assert "Owls - discovered, can't join (already in Hermetic)" in out
    assert "can JOIN" not in out
    assert "no longer be joined" in out


def test_narrate_without_societies_has_no_section():
    assert "Secret Societies" not in nr.narrate_governors(_gov_status([]))


# tripwire ---------------------------------------------------------------------


def _row(name, aware, member=False):
    return {"type": "T_" + name, "governor": "GOV_" + name.upper(), "name": name,
            "aware": aware, "member": member}


def _cur(societies):
    return {"turn": 6, "game_id": "g", "overview": {}, "cities": [], "units": [],
            "threats": [], "civs": [], "distances": {}, "societies": societies}


def _wires(cur, prev):
    return [w for w in sn.build_report(cur, prev, None)["tripwires"]
            if w["kind"] == "SOCIETY_DISCOVERED"]


def test_discovery_fires_once():
    before = dict(_cur([_row("Owls", False), _row("Hermetic", False)]), turn=5)
    after = _cur([_row("Owls", True), _row("Hermetic", False)])
    ws = _wires(after, before)
    assert len(ws) == 1
    assert ws[0]["msg"] == (
        'Discovered secret society Owls: join with appoint_governor("GOV_OWLS") '
        "if it fits the plan (permanent, one only)"
    )
    assert ws[0]["x"] is None and ws[0]["y"] is None
    # the next turn the baseline already knows it
    assert _wires(dict(after, turn=7), after) == []


def test_no_baseline_reports_every_aware_society():
    cur = _cur([_row("Owls", True), _row("Hermetic", False)])
    assert len(_wires(cur, None)) == 1
    prev_without = {"turn": 5, "game_id": "g", "societies": None}
    assert len(_wires(cur, prev_without)) == 1


def test_already_member_message():
    before = dict(_cur([_row("Owls", False), _row("Hermetic", True, True)]), turn=5)
    after = _cur([_row("Owls", True), _row("Hermetic", True, True)])
    ws = _wires(after, before)
    assert [w["msg"] for w in ws] == ["Discovered Owls (already in Hermetic, can't join)"]


def test_mid_turn_discovery_fires_once_per_report():
    # met during our own turn, so the pre-end_turn baseline already shows it aware
    pre = dict(_cur([_row("Owls", True), _row("Hermetic", True)]), turn=5)
    cur = dict(_cur([_row("Owls", True), _row("Hermetic", True)]), turn=6)
    reported = {"T_Hermetic"}
    rep = sn.build_report(cur, pre, None, reported_societies=reported)
    fired = [w["msg"] for w in rep["tripwires"] if w["kind"] == "SOCIETY_DISCOVERED"]
    assert len(fired) == 1 and fired[0].startswith("Discovered secret society Owls")
    reported = sn.reported_after(cur, reported)
    assert reported == {"T_Owls", "T_Hermetic"}
    rep = sn.build_report(cur, pre, None, reported_societies=reported)
    assert not [w for w in rep["tripwires"] if w["kind"] == "SOCIETY_DISCOVERED"]


def test_no_persisted_set_falls_back_to_prev():
    pre = dict(_cur([_row("Owls", True)]), turn=5)
    cur = dict(_cur([_row("Owls", True)]), turn=6)
    assert _wires(cur, pre) == []
    assert len(_wires(cur, None)) == 1


def test_reported_after_keeps_state_when_scan_fails():
    assert sn.reported_after(_cur(None), {"T_Owls"}) is None
    assert sn.reported_after(_cur(None), None) is None
    assert sn.reported_after(_cur([_row("Owls", False)]), None) == set()


def test_reported_societies_roundtrip(tmp_path):
    st = sn.SnapshotStore(tmp_path / "snaps")
    assert st.load_reported_societies("rome_42") is None
    st.save_reported_societies("rome_42", {"T_Owls", "T_Hermetic"})
    assert st.load_reported_societies("rome_42") == {"T_Owls", "T_Hermetic"}
    assert st.load_reported_societies("other_1") is None
    st.save_reported_societies("rome_42", set())
    assert st.load_reported_societies("rome_42") == set()


def test_snapshot_op_reports_mid_turn_discovery_once(tmp_path):
    store = sn.SnapshotStore(tmp_path / "snaps")
    store.save_pre_end_turn("rome_42", dict(_cur([_row("Owls", True), _row("Hermetic", True)]), turn=5))
    store.save_reported_societies("rome_42", {"T_Hermetic"})
    cur = dict(_cur([_row("Owls", True), _row("Hermetic", True)]), turn=6)

    async def capture(gs):
        return cur

    mod = SimpleNamespace(capture=capture, build_report=sn.build_report,
                          reported_after=sn.reported_after, render=sn.render)
    disp, _ = make_dispatcher(tmp_path, store=store, snapshot_module=mod)

    def fired():
        r = asyncio.run(disp.handle(req("snapshot"), ConnState()))
        rep = r["result"]["report"]
        return [w["msg"] for w in rep["tripwires"] if w["kind"] == "SOCIETY_DISCOVERED"]

    first = fired()
    assert len(first) == 1 and "Owls" in first[0]
    assert store.load_reported_societies("rome_42") == {"T_Owls", "T_Hermetic"}
    assert fired() == []


def test_report_and_render_summary():
    rep = sn.build_report(_cur([_row("Owls", True), _row("Hermetic", False)]), None, None)
    assert rep["societies"][0]["name"] == "Owls"
    assert "Societies: discovered Owls; none joined" in sn.render(rep)
    rep = sn.build_report(_cur([_row("Owls", True), _row("Hermetic", True, True)]), None, None)
    assert "Societies: member Hermetic" in sn.render(rep)
    rep = sn.build_report(_cur(None), None, None)
    assert "Societies" not in sn.render(rep)
    assert not _wires(_cur(None), None)


# capture ----------------------------------------------------------------------

SOC_REPLY: list[str] | Exception = []


class _Conn:
    async def execute_read(self, code, timeout=5.0):
        return ["MAP|10|8|0"]

    async def execute_write(self, code, timeout=5.0):
        if "SOCIETY|" in code or "SecretSocieties" in code:
            if isinstance(SOC_REPLY, Exception):
                raise SOC_REPLY
            return SOC_REPLY
        if "NWME|" in code:
            return ["NWME|0", "NWMAP|10|8|0", "NWCIV|0|1|0|0|Rome", "NWREV|ff", "NWDONE"]
        return []


class _GS:
    conn = _Conn()

    async def get_game_identity(self):
        return ("rome", 1)

    async def get_game_overview(self):
        return m.GameOverview(
            turn=10, player_id=0, civ_name="Rome", leader_name="T", gold=1.0,
            gold_per_turn=1.0, science_yield=1.0, culture_yield=1.0, faith=1.0,
            current_research="X", current_civic="Y", num_cities=1, num_units=0,
        )

    async def get_units(self):
        return []

    async def get_cities(self):
        return [], []

    async def get_threat_scan(self):
        return []

    async def get_diplomacy(self):
        return []

    async def get_notifications(self):
        return []


def _capture(reply):
    global SOC_REPLY
    SOC_REPLY = reply
    return asyncio.run(sn.capture(_GS()))


def test_capture_stores_societies():
    snap = _capture([
        "SOCIETY|T_OWLS|GOV_OWLS|Owls|1|0|d",
        "SOCIETY|T_HERM|GOV_HERM|Hermetic|0|0|d",
    ])
    assert snap["societies"] == [
        {"type": "T_OWLS", "governor": "GOV_OWLS", "name": "Owls", "aware": True, "member": False},
        {"type": "T_HERM", "governor": "GOV_HERM", "name": "Hermetic", "aware": False, "member": False},
    ]


def test_capture_mode_off_and_failure_give_none():
    assert _capture([])["societies"] is None
    snap = _capture(RuntimeError("boom"))
    assert snap["societies"] is None
    assert any(e.startswith("societies:") for e in snap["errors"])
