"""Combat estimate: promotion modifiers apply only when their requirements hold.

Runs the generated estimate Lua under lupa against a tiny fake game that
carries the real Battlecry, Tortoise and Urban Warfare modifier data.
"""

from __future__ import annotations

import pytest

lupa = pytest.importorskip("lupa.lua51")

import civ_mcp.lua as lq  # noqa: E402

FAKE_GAME = r"""
local function gi(rows, key)
    local t = {}
    for i, r in ipairs(rows) do t[i] = r; if key then t[r[key]] = r end end
    return setmetatable(t, {__call = function()
        local i = 0
        return function() i = i + 1; return rows[i] end
    end})
end

local units = {
    [0] = {UnitType = "UNIT_MAN_AT_ARMS", Combat = 45, RangedCombat = 0,
           PromotionClass = "PROMOTION_CLASS_MELEE", Domain = "DOMAIN_LAND", FormationClass = "FORMATION_CLASS_LAND_COMBAT"},
    [1] = {UnitType = "UNIT_WARRIOR", Combat = 20, RangedCombat = 0,
           PromotionClass = "PROMOTION_CLASS_MELEE", Domain = "DOMAIN_LAND", FormationClass = "FORMATION_CLASS_LAND_COMBAT"},
    [2] = {UnitType = "UNIT_ARCHER", Combat = 15, RangedCombat = 25,
           PromotionClass = "PROMOTION_CLASS_RANGED", Domain = "DOMAIN_LAND", FormationClass = "FORMATION_CLASS_LAND_COMBAT"},
}
local promos = {
    {UnitPromotionType = "PROMOTION_BATTLECRY", Index = 0},
    {UnitPromotionType = "PROMOTION_TORTOISE", Index = 1},
    {UnitPromotionType = "PROMOTION_URBAN_WARFARE", Index = 2},
}
local mods = {
    {ModifierId = "BATTLECRY_BONUS_VS_MELEE_RANGED", ModifierType = "MODIFIER_UNIT_ADJUST_COMBAT_STRENGTH", SubjectRequirementSetId = "BATTLECRY_REQUIREMENTS"},
    {ModifierId = "TORTOISE_DEFENSE_BONUS_VS_RANGED_COMBAT", ModifierType = "MODIFIER_UNIT_ADJUST_COMBAT_STRENGTH", SubjectRequirementSetId = "TORTOISE_REQUIREMENTS"},
    {ModifierId = "URBAN_WARFARE_BONUS", ModifierType = "MODIFIER_UNIT_ADJUST_COMBAT_STRENGTH", SubjectRequirementSetId = "URBAN_WARFARE_REQUIREMENTS"},
}
local reqSets = {
    {RequirementSetId = "BATTLECRY_REQUIREMENTS", RequirementSetType = "REQUIREMENTSET_TEST_ALL"},
    {RequirementSetId = "BATTLECRY_OPPONENT_REQUIREMENTS", RequirementSetType = "REQUIREMENTSET_TEST_ANY"},
    {RequirementSetId = "TORTOISE_REQUIREMENTS", RequirementSetType = "REQUIREMENTSET_TEST_ALL"},
    {RequirementSetId = "URBAN_WARFARE_REQUIREMENTS", RequirementSetType = "REQUIREMENTSET_TEST_ALL"},
}
local setReqs = {
    {RequirementSetId = "BATTLECRY_REQUIREMENTS", RequirementId = "PLAYER_IS_ATTACKER_REQUIREMENTS"},
    {RequirementSetId = "BATTLECRY_REQUIREMENTS", RequirementId = "BATTLECRY_OPPONENT_REQUIREMENTS_MET"},
    {RequirementSetId = "BATTLECRY_OPPONENT_REQUIREMENTS", RequirementId = "OPPONENT_IS_PROMOTION_CLASS_MELEE"},
    {RequirementSetId = "BATTLECRY_OPPONENT_REQUIREMENTS", RequirementId = "OPPONENT_RANGED_REQUIREMENT"},
    {RequirementSetId = "TORTOISE_REQUIREMENTS", RequirementId = "RANGED_COMBAT_REQUIREMENTS"},
    {RequirementSetId = "TORTOISE_REQUIREMENTS", RequirementId = "PLAYER_IS_DEFENDER_REQUIREMENTS"},
    {RequirementSetId = "URBAN_WARFARE_REQUIREMENTS", RequirementId = "MELEE_COMBAT_REQUIREMENTS"},
    {RequirementSetId = "URBAN_WARFARE_REQUIREMENTS", RequirementId = "DEFENDER_IS_OCCUPYING_DISTRICT_REQUIREMENT"},
}
local reqs = {
    {RequirementId = "PLAYER_IS_ATTACKER_REQUIREMENTS", RequirementType = "REQUIREMENT_PLAYER_IS_ATTACKING"},
    {RequirementId = "PLAYER_IS_DEFENDER_REQUIREMENTS", RequirementType = "REQUIREMENT_PLAYER_IS_ATTACKING", Inverse = true},
    {RequirementId = "BATTLECRY_OPPONENT_REQUIREMENTS_MET", RequirementType = "REQUIREMENT_REQUIREMENTSET_IS_MET"},
    {RequirementId = "OPPONENT_IS_PROMOTION_CLASS_MELEE", RequirementType = "REQUIREMENT_OPPONENT_UNIT_PROMOTION_CLASS_MATCHES"},
    {RequirementId = "OPPONENT_RANGED_REQUIREMENT", RequirementType = "REQUIREMENT_OPPONENT_UNIT_PROMOTION_CLASS_MATCHES"},
    {RequirementId = "RANGED_COMBAT_REQUIREMENTS", RequirementType = "REQUIREMENT_COMBAT_TYPE_MATCHES"},
    {RequirementId = "MELEE_COMBAT_REQUIREMENTS", RequirementType = "REQUIREMENT_COMBAT_TYPE_MATCHES"},
    {RequirementId = "DEFENDER_IS_OCCUPYING_DISTRICT_REQUIREMENT", RequirementType = "REQUIREMENT_PLOT_HAS_ANY_DISTRICT"},
}
local reqArgs = {
    {RequirementId = "BATTLECRY_OPPONENT_REQUIREMENTS_MET", Name = "RequirementSetId", Value = "BATTLECRY_OPPONENT_REQUIREMENTS"},
    {RequirementId = "OPPONENT_IS_PROMOTION_CLASS_MELEE", Name = "UnitPromotionClass", Value = "PROMOTION_CLASS_MELEE"},
    {RequirementId = "OPPONENT_RANGED_REQUIREMENT", Name = "UnitPromotionClass", Value = "PROMOTION_CLASS_RANGED"},
    {RequirementId = "RANGED_COMBAT_REQUIREMENTS", Name = "CombatType", Value = "COMBAT_RANGED"},
    {RequirementId = "MELEE_COMBAT_REQUIREMENTS", Name = "CombatType", Value = "COMBAT_MELEE"},
}
local modArgs = {
    {ModifierId = "BATTLECRY_BONUS_VS_MELEE_RANGED", Name = "Amount", Value = "7"},
    {ModifierId = "TORTOISE_DEFENSE_BONUS_VS_RANGED_COMBAT", Name = "Amount", Value = "10"},
    {ModifierId = "URBAN_WARFARE_BONUS", Name = "Amount", Value = "10"},
}
local promoMods = {
    {UnitPromotionType = "PROMOTION_BATTLECRY", ModifierId = "BATTLECRY_BONUS_VS_MELEE_RANGED"},
    {UnitPromotionType = "PROMOTION_TORTOISE", ModifierId = "TORTOISE_DEFENSE_BONUS_VS_RANGED_COMBAT"},
    {UnitPromotionType = "PROMOTION_URBAN_WARFARE", ModifierId = "URBAN_WARFARE_BONUS"},
}
GameInfo = {
    Units = units,
    UnitPromotions = gi(promos, "UnitPromotionType"),
    UnitPromotionModifiers = gi(promoMods),
    Modifiers = gi(mods, "ModifierId"),
    ModifierArguments = gi(modArgs),
    Features = {},
    Civics = {},
}
if not NO_REQ_TABLES then
    GameInfo.RequirementSets = gi(reqSets, "RequirementSetId")
    GameInfo.RequirementSetRequirements = gi(setReqs)
    GameInfo.Requirements = gi(reqs, "RequirementId")
    GameInfo.RequirementArguments = gi(reqArgs)
end
DirectionTypes = {NUM_DIRECTION_TYPES = 6}

local function mkUnit(owner, utype, x, y, promoSet)
    return {
        GetOwner = function() return owner end,
        GetType = function() return utype end,
        GetX = function() return x end,
        GetY = function() return y end,
        GetMaxDamage = function() return 100 end,
        GetDamage = function() return 0 end,
        GetFortifyTurns = function() return 0 end,
        GetExperience = function()
            return {HasPromotion = function(_, idx) return promoSet[idx] == true end}
        end,
    }
end
local att = mkUnit(0, ATT_TYPE, 10, 10, ATT_PROMOS)
local def = mkUnit(63, 1, TGT_X, 10, DEF_PROMOS)

Game = {GetLocalPlayer = function() return 0 end}
UnitManager = {GetUnit = function() return att end}
Players = {[0] = {
    GetDiplomacy = function() return {IsAtWarWith = function() return true end} end,
    GetCulture = function() return {HasCivic = function() return false end} end,
}, [63] = {GetCulture = function() return {HasCivic = function() return false end} end}}
PlayerConfigurations = {}
local plot = {
    IsHills = function() return false end,
    GetFeatureType = function() return -1 end,
    IsRiverCrossingToPlot = function() return false end,
    GetDistrictType = function() return DISTRICT end,
}
Map = {
    GetPlotDistance = function(x1, _, x2) return math.abs(x1 - x2) end,
    GetPlot = function() return plot end,
    GetAdjacentPlot = function() return nil end,
    GetUnitsAt = function(x)
        local list = {}
        if x == TGT_X then list = {def} end
        return {Units = function()
            local i = 0
            return function() i = i + 1; return list[i] end
        end}
    end,
}
"""


def _estimate(
    *,
    att_type: int = 0,
    att_promos: tuple[int, ...] = (),
    def_promos: tuple[int, ...] = (),
    district: int = -1,
    target_x: int = 11,
    req_tables: bool = True,
) -> lq.CombatEstimate:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    g = lua.globals()
    lines: list[str] = []
    g.print = lambda *v: lines.append("\t".join(str(x) for x in v))
    g.ATT_TYPE = att_type
    g.TGT_X = target_x
    g.DISTRICT = district
    g.NO_REQ_TABLES = not req_tables
    g.ATT_PROMOS = lua.table_from({p: True for p in att_promos})
    g.DEF_PROMOS = lua.table_from({p: True for p in def_promos})
    lua.execute(FAKE_GAME)
    lua.execute(lq.build_combat_estimate_query(1, target_x, 10))
    est = lq.parse_combat_estimate(lines, 0, 0)
    assert est is not None, lines
    return est


BATTLECRY, TORTOISE, URBAN = 0, 1, 2


def _names(est: lq.CombatEstimate) -> str:
    return ";".join(est.modifiers)


def test_open_field_melee_only_battlecry_applies() -> None:
    est = _estimate(att_promos=(BATTLECRY, TORTOISE, URBAN))
    mods = _names(est)
    assert "BATTLECRY_BONUS_VS_MELEE_RANGED +7" in mods
    assert "TORTOISE" not in mods
    assert "URBAN_WARFARE" not in mods
    assert "unverified" not in mods
    assert est.attacker_cs == 45 + 7


def test_urban_warfare_applies_against_a_district_tile() -> None:
    est = _estimate(att_promos=(BATTLECRY, TORTOISE, URBAN), district=5)
    mods = _names(est)
    assert "URBAN_WARFARE_BONUS +10" in mods
    assert "TORTOISE" not in mods
    assert est.attacker_cs == 45 + 7 + 10


def test_tortoise_defender_applies_only_against_ranged() -> None:
    # Archer shooting from 2 tiles away: defender's Tortoise counts.
    ranged = _estimate(att_type=2, def_promos=(TORTOISE,), target_x=12)
    assert "def TORTOISE_DEFENSE_BONUS_VS_RANGED_COMBAT +10" in _names(ranged)
    assert ranged.defender_cs == 20 + 10
    # Melee attacker: it does not.
    melee = _estimate(def_promos=(TORTOISE,))
    assert "TORTOISE" not in _names(melee)
    assert melee.defender_cs == 20


def test_battlecry_needs_the_attacker_role() -> None:
    est = _estimate(def_promos=(BATTLECRY,))
    assert "BATTLECRY" not in _names(est)


def test_missing_requirement_tables_fall_back_to_unverified() -> None:
    est = _estimate(att_promos=(BATTLECRY,), req_tables=False)
    assert "BATTLECRY_BONUS_VS_MELEE_RANGED +7 (unverified)" in _names(est)
