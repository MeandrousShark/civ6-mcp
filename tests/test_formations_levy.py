"""unit_action form_corps/form_army and the levy_military tool."""

from __future__ import annotations

import asyncio

import pytest

import civ_mcp.lua as lq
from civ_mcp.game_state import GameState

lupa = pytest.importorskip("lupa.lua51")

FAKE = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
UnitCommandTypes = {FORM_CORPS = 501, FORM_ARMY = 502, PARAM_UNIT_PLAYER = "P", PARAM_UNIT_ID = "I"}
UnitCommandResults = {UNITS = "UNITS"}
MapLayers = {ANY = 0}
MilitaryFormationTypes = {STANDARD_FORMATION = 0, CORPS_FORMATION = 1, ARMY_FORMATION = 2}
STATE = {can = true, apply = true}
REQ = {}
local function mk(id, name, x, y)
    local u = {id = id, name = name, x = x, y = y, form = 0}
    function u:GetID() return self.id end
    function u:GetOwner() return 0 end
    function u:GetName() return self.name end
    function u:GetX() return self.x end
    function u:GetY() return self.y end
    function u:GetMilitaryFormation() return self.form end
    return u
end
U = {[5] = mk(5, "Infantry", 3, 3), [6] = mk(6, "Infantry", 3, 4), [7] = mk(7, "Tank", 4, 4)}
Units = {GetUnitsInPlotLayerID = function(x, y)
    local out = {}
    for _, u in pairs(U) do if u.x == x and u.y == y then out[#out + 1] = u end end
    return out
end}
UnitManager = {
    GetUnit = function(_, i) return U[i] end,
    CanStartCommand = function(u, cmd, p, r)
        if STATE.can and p["I"] == 6 then return true end
        return false, {FailureReasons = {"LOC_NEEDS_NATIONALISM"}}
    end,
    RequestCommand = function(u, cmd, p)
        REQ[#REQ + 1] = cmd .. ":" .. p["I"]
        if STATE.apply then u.form = (cmd == 501) and 1 or 2; U[p["I"]] = nil end
    end,
    GetCommandTargets = function() return {UNITS = {{id = 6}}} end,
}
Players = {[0] = {GetUnits = function() return {FindID = function(_, i) return U[i] end} end}}
"""


def _rt(**state):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(FAKE)
    for k, v in state.items():
        lua.execute(f"STATE.{k} = {str(v).lower() if isinstance(v, bool) else v}")
    return lua, lines


class _LuaConn:
    def __init__(self, lua, lines):
        self.lua, self.lines = lua, lines

    async def execute_write(self, code, timeout=5.0):
        self.lines.clear()
        self.lua.execute(code)
        return list(self.lines)


def _gs(lua, lines):
    gs = GameState.__new__(GameState)
    gs.conn = _LuaConn(lua, lines)
    return gs


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)


def test_form_corps_by_tile():
    lua, lines = _rt()
    lua.execute(lq.build_form_formation(5, False, 3, 4))
    assert lines[0] == "OK:SENT|6|Infantry|0"
    assert list(lua.eval("REQ").values()) == ["501:6"]


def test_form_army_by_unit_id_reads_back():
    lua, lines = _rt()
    out = asyncio.run(_gs(lua, lines).form_formation(5, True, target_unit_id=6))
    assert out == "FORMED_ARMY|merged Infantry #6 into this unit, now an army"


def test_refusal_gives_game_reasons_and_partners():
    lua, lines = _rt()
    out = asyncio.run(_gs(lua, lines).form_formation(5, False, 4, 4))
    assert out.startswith("Error: CANNOT_FORM|Tank: LOC_NEEDS_NATIONALISM.")
    assert "Legal partners: Infantry #6 (3,4)" in out
    assert list(lua.eval("REQ").values()) == []


def test_unconfirmed_when_formation_does_not_change():
    lua, lines = _rt(apply=False)
    out = asyncio.run(_gs(lua, lines).form_formation(5, False, 3, 4))
    assert out.startswith("FORM_CORPS_UNCONFIRMED|")


def test_no_target_and_empty_tile():
    with pytest.raises(ValueError):
        lq.build_form_formation(5, False)
    lua, lines = _rt()
    lua.execute(lq.build_form_formation(5, False, 9, 9))
    assert lines[0].startswith("ERR:NO_TARGET")


LEVY = r"""
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
STATE = {can = true, suz = 0, counter = -1, gold = 500, apply = true}
REQ = {}
PlayerOperations = {LEVY_MILITARY = 77, PARAM_PLAYER_ONE = "P1"}
GameInfo = {Units = {[1] = {Combat = 40}, [2] = {Combat = 0}}}
NEXTID = 100
local function unit(t, owner, orig, name, x)
    NEXTID = NEXTID + 1
    local id = NEXTID
    return {GetID = function() return id end, GetType = function() return t end, GetOriginalOwner = function() return orig end,
            GetName = function() return name end, GetX = function() return x end, GetY = function() return 1 end}
end
CSUNITS = {unit(1, 9, 9, "Pikeman", 5), unit(1, 9, 9, "Crossbow", 6), unit(2, 9, 9, "Builder", 7)}
-- An older levied Musketman from the same city-state must not be counted again
OURS = {unit(1, 0, 0, "Tank", 1), unit(1, 0, 9, "Musketman", 8)}
local csInf = {
    CanReceiveInfluence = function() return true end,
    GetLevyTurnLimit = function() return 30 end,
    GetLevyTurnCounter = function() return STATE.counter end,
    GetSuzerain = function() return STATE.suz end,
}
local myInf = {
    CanLevyMilitary = function(_, cs) return STATE.can end,
    GetLevyMilitaryCost = function(_, cs) return STATE.cost or 240 end,
}
Players = {
    [0] = {
        GetInfluence = function() return myInf end,
        GetTreasury = function() return {GetGoldBalance = function() return STATE.gold end} end,
        GetUnits = function() return {Members = function() return ipairs(OURS) end} end,
        GetDiplomacy = function() return {IsAtWarWith = function() return false end} end,
    },
    [9] = {
        IsAlive = function() return true end,
        GetInfluence = function() return csInf end,
        GetUnits = function() return {Members = function() return ipairs(CSUNITS) end} end,
    },
}
PlayerConfigurations = {[9] = {GetCivilizationShortDescription = function() return "Kabul" end}}
UI = {RequestPlayerOperation = function(me, op, p)
    REQ[#REQ + 1] = op .. ":" .. p["P1"]
    if STATE.apply then
        STATE.gold = STATE.gold - 240
        for i = 1, 2 do local u = CSUNITS[i]; OURS[#OURS + 1] = unit(1, 0, 9, u.GetName(), u.GetX()) end
    end
end}
"""


def _levy(**state):
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(LEVY)
    for k, v in state.items():
        lua.execute(f"STATE.{k} = {str(v).lower() if isinstance(v, bool) else v}")
    return lua, lines


def test_levy_reports_cost_and_units():
    lua, lines = _levy()
    out = asyncio.run(_gs(lua, lines).levy_military(9))
    assert out == (
        "LEVIED|Kabul: 2 unit(s) for 30 turns, cost 240 gold, gold 500 -> 260: "
        "Pikeman (5,1), Crossbow (6,1)"
    )
    assert list(lua.eval("REQ").values()) == ["77:9"]


def test_levy_refusal_reasons():
    lua, lines = _levy(can=False, suz=3, counter=2, gold=100)
    out = asyncio.run(_gs(lua, lines).levy_military(9))
    assert out == "Error: CANNOT_LEVY|Kabul: we are not its suzerain; a levy is already active (28 turns left); need 240 gold, have 100"
    assert list(lua.eval("REQ").values()) == []


def test_levy_already_active_drops_cost_and_shows_turns_left():
    lua, lines = _levy(can=False, suz=0, counter=5, cost=0)
    out = asyncio.run(_gs(lua, lines).levy_military(9))
    assert out == "Error: CANNOT_LEVY|Kabul: a levy is already active (25 turns left)"


def test_levy_inactive_refusal_keeps_cost():
    lua, lines = _levy(can=False, suz=3, counter=-1, gold=500)
    out = asyncio.run(_gs(lua, lines).levy_military(9))
    assert out == "Error: CANNOT_LEVY|Kabul: we are not its suzerain. Cost 240 gold, lasts 30 turns"


def test_levy_unconfirmed():
    lua, lines = _levy(apply=False)
    out = asyncio.run(_gs(lua, lines).levy_military(9))
    assert out.startswith("LEVY_UNCONFIRMED|Kabul")


def test_levy_readback_diffs_unit_ids():
    rb = lq.parse_levy_readback(["LEVY|260", "UNIT|5|Tank|1|1", "UNIT|9|Pikeman|5|1"])
    assert rb == {"gold": 260, "units": [(5, "Tank", 1, 1), (9, "Pikeman", 5, 1)]}
    lua, lines = _levy()
    lua.execute(lq.build_levy_military(9))
    assert lines[0].split("|")[5] == "104,105"  # ids of our units before the request


def test_levy_ignores_units_that_were_already_ours():
    lua, lines = _levy(apply=False)
    # a unit from the city-state that was already ours is not a new levy
    out = asyncio.run(_gs(lua, lines).levy_military(9))
    assert out.startswith("LEVY_UNCONFIRMED|") and "Musketman" not in out


# -- corps/army labels in get_units and the snapshot

UNITS_LUA = r"""
MilitaryFormationTypes = {STANDARD_FORMATION = 0, CORPS_FORMATION = 1, ARMY_FORMATION = 2}
GameInfo = {Units = {[1] = {UnitType = "UNIT_WARRIOR", Combat = 20, RangedCombat = 0}}}
Locale = {Lookup = function(s) return s end}
Game = {GetLocalPlayer = function() return 0 end}
local function mk(id, form)
    return {GetX = function() return 3 end, GetY = function() return 4 end, GetID = function() return id end,
        GetType = function() return 1 end, GetName = function() return "Warrior" end,
        GetBuildCharges = function() return 0 end, GetGreatPerson = function() return nil end,
        GetSpreadCharges = function() return 0 end, GetReligionType = function() return -1 end,
        GetMovesRemaining = function() return 0 end, GetMaxMoves = function() return 2 end,
        GetMaxDamage = function() return 100 end, GetDamage = function() return 0 end,
        GetMilitaryFormation = function() return form end}
end
local list = {mk(1, 0), mk(2, 1), mk(3, 2)}
UnitManager = {CanStartCommand = function() return false end}
UnitCommandTypes = {UPGRADE = 1}
Players = {[0] = {GetUnits = function() return {Members = function() return ipairs(list) end} end}}
"""


def test_units_query_reports_formation_and_labels_it():
    from civ_mcp.narrate import narrate_units

    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lines: list[str] = []
    lua.globals().print = lambda *v: lines.append("\t".join(str(x) for x in v))
    lua.execute(UNITS_LUA)
    lua.execute(lq.build_units_query())
    units = lq.parse_units_response(lines)
    assert [u.formation for u in units] == ["", "Corps", "Army"]
    out = narrate_units(units)
    assert "  Warrior (UNIT_WARRIOR)" in out
    assert "  Warrior Corps (UNIT_WARRIOR)" in out
    assert "  Warrior Army (UNIT_WARRIOR)" in out


def test_snapshot_unit_line_shows_formation():
    from civ_mcp.scripting import snapshot as sn

    rep = {"units": [
        {"unit_id": 1, "name": "Warrior", "x": 1, "y": 2, "hp": 100, "max_hp": 100, "moves": 2, "military": True, "formation": "Corps"},
        {"unit_id": 2, "name": "Warrior", "x": 1, "y": 3, "hp": 100, "max_hp": 100, "moves": 2, "military": True},
    ]}
    text = sn.render(rep)
    assert "Warrior Corps #1 (1,2)" in text and "Warrior #2 (1,3)" in text
    assert sn._compact_unit({"unit_id": 1, "formation": "Army"})["formation"] == "Army"
