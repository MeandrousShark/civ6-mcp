"""get_policies: obsolete and government-exclusive cards, free changes; set_policies refuses obsolete cards."""

from __future__ import annotations

import pytest

import civ_mcp.lua as lq
from civ_mcp.narrate import narrate_policies

lupa = pytest.importorskip("lupa.lua51")

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
POL = {}
local function policy(i, t, slot)
    local p = {Index = i, Hash = 1000 + i, PolicyType = t, Name = t .. "_NAME",
               Description = t .. "_DESC", GovernmentSlotType = slot}
    POL[i] = p; POL[t] = p
    return p
end
policy(0, "POLICY_URBAN_PLANNING", "SLOT_ECONOMIC")
policy(1, "POLICY_RATIONALISM", "SLOT_ECONOMIC")
policy(2, "POLICY_NEW_DEAL", "SLOT_ECONOMIC")
policy(3, "POLICY_AGOGE", "SLOT_MILITARY")
policy(4, "POLICY_OLD", "SLOT_MILITARY")
policy(5, "POLICY_MID", "SLOT_MILITARY")
policy(6, "POLICY_NEW", "SLOT_MILITARY")
policy(7, "POLICY_CYC_A", "SLOT_MILITARY")
policy(8, "POLICY_CYC_B", "SLOT_MILITARY")
local order = {POL[0], POL[1], POL[2], POL[3], POL[4], POL[5], POL[6], POL[7], POL[8]}
setmetatable(POL, {__call = function() local i = 0 return function() i = i + 1 return order[i] end end})
local obsRows = {{PolicyType = "POLICY_URBAN_PLANNING", ObsoletePolicy = "POLICY_RATIONALISM"},
                 {PolicyType = "POLICY_AGOGE", ObsoletePolicy = "POLICY_NOT_YET"},
                 {PolicyType = "POLICY_OLD", ObsoletePolicy = "POLICY_MID"},
                 {PolicyType = "POLICY_MID", ObsoletePolicy = "POLICY_NEW"},
                 {PolicyType = "POLICY_CYC_A", ObsoletePolicy = "POLICY_CYC_B"},
                 {PolicyType = "POLICY_CYC_B", ObsoletePolicy = "POLICY_CYC_A"}}
local exclRows = {{PolicyType = "POLICY_NEW_DEAL", GovernmentType = "GOVERNMENT_DEMOCRACY"}}
local function rows(t) return function() local i = 0 return function() i = i + 1 return t[i] end end end
GameInfo = {
    Policies = POL,
    ObsoletePolicies = rows(obsRows),
    Policy_GovernmentExclusives_XP2 = rows(exclRows),
    Governments = {[0] = {GovernmentType = "GOVERNMENT_MONARCHY", Name = "Monarchy"}},
}
STATE = {engine = true, civic = false, govch = false, made = false, cost = 150, open = 0, lockdeal = false}
REQ = {}
local slotPolicy = {[0] = 0, [1] = 3}
local culture = {
    GetCurrentGovernment = function() return 0 end,
    GetNumPolicySlots = function() return 2 end,
    GetSlotType = function(_, s) return s == 0 and 0 or 1 end,
    GetSlotPolicy = function(_, s) return slotPolicy[s] end,
    IsPolicyUnlocked = function(_, idx) return idx >= 0 and idx <= 8 end,
    CanSlotPolicy = function(_, idx) return not (STATE.lockdeal and idx == 2) end,
    IsPolicyObsolete = function(_, h)
        if not STATE.engine then error("no such method") end
        return h == 1000
    end,
    CivicCompletedThisTurn = function() return STATE.civic end,
    GovernmentChangeMade = function() return STATE.govch end,
    PolicyChangeMade = function() return STATE.made end,
    GetCostToUnlockPolicies = function() return STATE.cost end,
    GetNumPolicySlotsOpen = function() return STATE.open end,
    RequestPolicyChanges = function(_, c, a) REQ[#REQ + 1] = "change" end,
}
Players = {[0] = {GetCulture = function() return culture end}}
UI = {RequestPlayerOperation = function() REQ[#REQ + 1] = "unlock" end}
PlayerOperations = {UNLOCK_POLICIES = 1}
"""


def _rt(**state):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    for k, v in state.items():
        lua.execute(f"STATE.{k} = {str(v).lower() if isinstance(v, bool) else v}")
    return lua, lines


def _status(**state):
    lua, lines = _rt(**state)
    lua.execute(lq.build_policies_query())
    return lq.parse_policies_response(lines)


def test_obsolete_and_exclusive_marks():
    gov = _status()
    avail = {p.policy_type: p for p in gov.available_policies}
    assert avail["POLICY_URBAN_PLANNING"].obsolete_by == "POLICY_RATIONALISM"
    assert avail["POLICY_AGOGE"].obsolete_by == ""
    assert avail["POLICY_NEW_DEAL"].exclusive_to == ["GOVERNMENT_DEMOCRACY"]
    assert gov.slots[0].obsolete_by == "POLICY_RATIONALISM"
    out = narrate_policies(gov)
    assert "POLICY_URBAN_PLANNING) [OBSOLETE: replaced by POLICY_RATIONALISM" in out
    assert "[GOV only: GOVERNMENT_DEMOCRACY, not our government]" in out
    assert "Card changes: not free this turn" in out and "costs 150 gold" in out


def test_table_fallback_when_engine_check_missing():
    gov = _status(engine=False)
    avail = {p.policy_type: p for p in gov.available_policies}
    assert avail["POLICY_URBAN_PLANNING"].obsolete_by == "POLICY_RATIONALISM"
    assert avail["POLICY_AGOGE"].obsolete_by == ""  # its newer card is not unlocked


def test_obsolete_chain_names_newest_card():
    gov = _status(engine=False)
    avail = {p.policy_type: p for p in gov.available_policies}
    assert avail["POLICY_OLD"].obsolete_by == "POLICY_NEW"  # not the intermediate POLICY_MID
    assert avail["POLICY_MID"].obsolete_by == "POLICY_NEW"
    assert avail["POLICY_NEW"].obsolete_by == ""
    assert avail["POLICY_CYC_A"].obsolete_by == "POLICY_CYC_B"  # cycle does not hang


def test_set_policies_obsolete_refusal_names_newest_card():
    lua, lines = _rt(engine=False)
    lua.execute(lq.build_set_policies({1: "POLICY_OLD"}))
    assert "ERR:POLICY_OBSOLETE|POLICY_OLD is obsolete (replaced by POLICY_NEW)" in lines[0]


@pytest.mark.parametrize(
    "state, why",
    [
        ({"civic": True, "cost": 0}, "civic completed"),
        ({"govch": True, "cost": 0}, "government changed"),
        ({"cost": 0}, "no unlock cost"),
    ],
)
def test_free_change(state, why):
    out = narrate_policies(_status(**state))
    assert f"Card changes: FREE this turn ({why})" in out


def test_unknown_change_state_is_not_claimed():
    gov = lq.parse_policies_response(["GOV|GOVERNMENT_X|X|1", "POLCHANGE|?|?|?|?|?"])
    assert lq.policy_change_free(gov.change) is None
    assert "Card changes" not in narrate_policies(gov)


def test_set_policies_refuses_obsolete_card():
    lua, lines = _rt()
    lua.execute(lq.build_set_policies({0: "POLICY_URBAN_PLANNING"}))
    assert lines[0].startswith("ERR:POLICY_OBSOLETE|POLICY_URBAN_PLANNING is obsolete (replaced by POLICY_RATIONALISM)")
    assert list(lua.eval("REQ").values()) == []


def test_set_policies_still_sets_current_card():
    lua, lines = _rt()
    lua.execute(lq.build_set_policies({0: "POLICY_RATIONALISM"}))
    assert lines[0].startswith("OK:POLICIES_SET")
    assert list(lua.eval("REQ").values()) == ["unlock", "change"]


@pytest.mark.parametrize(
    "state, free",
    [
        ({"civic": True, "cost": 150}, False),  # flags don't override a positive cost
        ({"govch": True, "cost": 150}, False),
        ({"civic": True, "cost": 0, "made": True}, True),  # cost 0 is free even after a change
        ({"cost": 0, "made": True}, True),
        ({"cost": 150, "made": True}, False),
        ({"cost": 0}, True),
    ],
)
def test_free_follows_unlock_cost(state, free):
    gov = _status(**state)
    assert lq.policy_change_free(gov.change) is free
    out = narrate_policies(gov)
    assert ("Card changes: FREE" in out) is free


def test_change_made_line():
    out = narrate_policies(_status(made=True))
    assert "not free this turn (a change was already made)" in out


def test_change_made_but_zero_cost_is_free():
    out = narrate_policies(_status(made=True, cost=0))
    assert "Card changes: FREE this turn (no unlock cost; a change was already made" in out
    assert "set_policies still applies them" in out


def test_unslottable_unlocked_cards_are_listed_with_flags():
    gov = _status(lockdeal=True)
    deal = {p.policy_type: p for p in gov.available_policies}["POLICY_NEW_DEAL"]
    assert deal.slottable is False and deal.exclusive_to == ["GOVERNMENT_DEMOCRACY"]
    out = narrate_policies(gov)
    avail, locked = out.split("Unlocked but not slottable now:")
    assert "POLICY_NEW_DEAL" not in avail
    assert "New Deal" not in avail and "POLICY_NEW_DEAL_NAME (POLICY_NEW_DEAL) [GOV only: GOVERNMENT_DEMOCRACY, not our government]" in locked


def test_slotted_exclusive_card_is_flagged():
    gov = lq.parse_policies_response(
        ["GOV|GOVERNMENT_MONARCHY|Monarchy|1", "SLOT|0|SLOT_ECONOMIC|POLICY_NEW_DEAL|New Deal||GOVERNMENT_DEMOCRACY"]
    )
    assert gov.slots[0].exclusive_to == ["GOVERNMENT_DEMOCRACY"]
    assert "New Deal (POLICY_NEW_DEAL) [GOV only: GOVERNMENT_DEMOCRACY, not our government]" in narrate_policies(gov)
