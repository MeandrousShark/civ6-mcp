"""get_great_people: the game's own ability text and the id on the person's line."""

from __future__ import annotations

import pytest

import civ_mcp.lua as lq
from civ_mcp.narrate import narrate_great_people

lupa = pytest.importorskip("lupa.lua51")

FAKE = r"""
Locale = {Lookup = function(s)
    if s == "LOC_ACTIVE_HYPATIA" then return "Triggers the [ICON_TechBoosted] Eureka for Astronomy." end
    return s
end}
Game = {GetLocalPlayer = function() return 0 end}
local timeline = {
    {Class = 1, Individual = 10, Era = 0, Cost = 60, Claimant = -1,
     ActionEffectText = "+4 [ICON_Science] Science in the Campus.[NEWLINE]Library | free",
     PassiveEffectText = ""},
    {Class = 2, Individual = 11, Era = 0, Cost = 90, Claimant = -1,
     ActionEffectText = "", PassiveEffectText = "+5 [ICON_Strength] Combat Strength nearby"},
    {Class = 1, Individual = 12, Era = 0, Cost = 60, Claimant = -1,
     ActionEffectText = "LOC_ACTIVE_HYPATIA", PassiveEffectText = nil},
}
local gp = {
    GetTimeline = function() return timeline end,
    GetPatronizeCost = function(_, me, ind, y) return y == 2 and 300 or 500 end,
    CanRecruitPerson = function() return false end,
}
Game.GetGreatPeople = function() return gp end
local pts = {GetPointsTotal = function() return 12 end}
Players = {[0] = {GetGreatPeoplePoints = function() return pts end}}
PlayerConfigurations = {}
GameInfo = {
    GreatPersonClasses = {[1] = {Name = "Great Scientist"}, [2] = {Name = "Great General"}},
    GreatPersonIndividuals = {
        [10] = {Name = "Euclid", GreatPersonIndividualType = "GREAT_PERSON_INDIVIDUAL_EUCLID", ActionCharges = 2},
        [11] = {Name = "Sun Tzu", GreatPersonIndividualType = "GREAT_PERSON_INDIVIDUAL_SUN_TZU", ActionCharges = 1},
        [12] = {Name = "Hypatia", GreatPersonIndividualType = "GREAT_PERSON_INDIVIDUAL_HYPATIA", ActionCharges = 1},
    },
    Eras = {[0] = {Name = "Classical"}},
    GreatPersonIndividualActionModifiers = function() return function() return nil end end,
    GreatPersonIndividualBirthModifiers = function() return function() return nil end end,
    Modifiers = {},
    ModifierArguments = function() return function() return nil end end,
}
"""


def _run() -> list[str]:
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    lua.execute(lq.build_great_people_query())
    return lines


def test_ability_is_the_games_text_without_markup():
    gp = {g.individual_name: g for g in lq.parse_great_people_response(_run())}
    assert gp["Euclid"].ability == "+4 Science in the Campus. Library / free (2 charges)"
    assert gp["Sun Tzu"].ability == "Passive: +5 Combat Strength nearby"
    assert gp["Hypatia"].ability == "Triggers the Eureka for Astronomy."
    assert gp["Euclid"].individual_id == 10 and gp["Euclid"].gold_cost == 300


def test_id_sits_on_its_own_persons_line():
    out = narrate_great_people(lq.parse_great_people_response(_run()))
    # A person's block is its 2-space header plus the 4-space lines under it.
    blocks: list[list[str]] = []
    for line in out.splitlines()[1:]:
        if line.startswith("    "):
            blocks[-1].append(line)
        else:
            blocks.append([line])
    assert len(blocks) == 3
    for name, gid in (("Euclid", 10), ("Sun Tzu", 11), ("Hypatia", 12)):
        block = next(b for b in blocks if f": {name} " in b[0])
        assert f"(individual_id: {gid})" in block[0]
        assert "\n".join(block).count("individual_id") == 1
    assert "\u2014" not in out.splitlines()[1]
