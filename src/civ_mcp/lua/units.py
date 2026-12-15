"""Units domain — Lua builders and parsers."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import NamedTuple

from civ_mcp.lua._helpers import (
    _LUA_RES_VISIBLE,
    _LUA_ROYAL_SOCIETY,
    SENTINEL,
    UNSUPPORTED_PREFIX,
    _bail,
    _bail_lua,
    _lua_get_unit,
    _lua_get_unit_gamecore,
    lua_ident,
    lua_int,
)
from civ_mcp.lua.models import (
    BuilderInfo,
    BuilderTask,
    CombatEstimate,
    PathingEstimate,
    UNWORKABLE_PRIORITIES,
    ThreatInfo,
    UnitInfo,
)


def build_units_query() -> str:
    """InGame context: lists all units with upgrade and builder improvement info."""
    return """
local id = Game.GetLocalPlayer()
for i, u in Players[id]:GetUnits():Members() do
    local x, y = u:GetX(), u:GetY()
    if x ~= -9999 then
        local uid = u:GetID()
        local entry = GameInfo.Units[u:GetType()]
        local ut = entry and entry.UnitType or "UNKNOWN"
        local nm = Locale.Lookup(u:GetName())
        local cs = entry and entry.Combat or 0
        local rs = entry and entry.RangedCombat or 0
        local charges = u:GetBuildCharges() or 0
        local gp = u:GetGreatPerson()
        if gp then
            local ok_gp, gp_charges = pcall(function() return gp:GetActionCharges() end)
            if ok_gp and gp_charges and gp_charges > 0 then charges = gp_charges end
            if charges == 0 then
                -- Cultural GPs (Writers/Artists/Musicians) return 0 from
                -- GetActionCharges(). Fall back to the individual definition.
                pcall(function()
                    local indIdx = gp:GetIndividual()
                    for ind in GameInfo.GreatPersonIndividuals() do
                        if ind.Index == indIdx then
                            charges = ind.ActionCharges or 0
                            break
                        end
                    end
                end)
            end
        end
        if charges == 0 then
            local ok_sp, sp = pcall(function() return u:GetSpreadCharges() end)
            if ok_sp and sp and sp > 0 then charges = sp end
        end
        local relName = ""
        local ok_r, rIdx = pcall(function() return u:GetReligionType() end)
        if ok_r and rIdx and rIdx >= 0 then
            for row in GameInfo.Religions() do
                if row.Index == rIdx then relName = row.ReligionType; break end
            end
        end
        -- Scan for attackable enemies if unit has moves
        local targets = ""
        if u:GetMovesRemaining() > 0 and (cs > 0 or rs > 0) then
            local rng = (rs > 0) and (entry and entry.Range or 1) or 1
            local tgtList = {}
            local vis = PlayersVisibility[id]
            for dy = -rng, rng do
                for dx = -rng, rng do
                    local tx, ty = x + dx, y + dy
                    local d = Map.GetPlotDistance(x, y, tx, ty)
                    if d >= 1 and d <= rng then
                        local plotUnits = Map.GetUnitsAt(tx, ty)
                        if plotUnits then
                            for other in plotUnits:Units() do
                                local otherOwner = other:GetOwner()
                                if otherOwner ~= id and (otherOwner == 63 or Players[id]:GetDiplomacy():IsAtWarWith(otherOwner)) then
                                    -- LOS check for ranged units (d>1): verify the
                                    -- game engine agrees we can actually fire there.
                                    -- Melee (d==1) doesn't need LOS.
                                    local losOK = true
                                    if rs > 0 and d > 1 then
                                        local lp = {{}}
                                        lp[UnitOperationTypes.PARAM_X] = tx
                                        lp[UnitOperationTypes.PARAM_Y] = ty
                                        losOK = UnitManager.CanStartOperation(u, UnitOperationTypes.RANGE_ATTACK, nil, lp)
                                    end
                                    -- Only tiles we can see now (fog can list units that moved on)
                                    if losOK and vis:IsVisible(tx, ty) then
                                        local eInfo = GameInfo.Units[other:GetType()]
                                        local eName = eInfo and eInfo.UnitType or "UNKNOWN"
                                        local eHP = other:GetMaxDamage() - other:GetDamage()
                                        table.insert(tgtList, eName .. "@" .. tx .. "," .. ty .. "(" .. eHP .. "hp)")
                                    end
                                end
                            end
                        end
                    end
                end
            end
            if #tgtList > 0 then targets = table.concat(tgtList, ";") end
        end
        -- NOTE: promotion detection is intentionally omitted here.
        -- GetExperiencePoints() >= GetExperienceForNextLevel() stays true after
        -- SetPromotion() (level and XP are not consumed), so any mid-turn check
        -- fires one turn early AND causes double-promotions when end_turn's
        -- authoritative GameCore CanPromote check also fires.
        -- All promotion handling is routed through the end_turn blocker (which
        -- uses CanPromote in GameCore — the only correct check).
        local promo = "0"
        -- Upgrade info (InGame only: CanStartCommand)
        local canUp, upName, upCost = "0", "", "0"
        local ok1, _ = pcall(function()
            if UnitManager.CanStartCommand(u, UnitCommandTypes.UPGRADE, nil, true) then
                canUp = "1"
                local c2 = u:GetUpgradeCost()
                if c2 then upCost = tostring(c2) end
                if entry and entry.UpgradeUnitCollection then
                    for _, row in ipairs(entry.UpgradeUnitCollection) do
                        if row.UpgradeUnit then upName = row.UpgradeUnit end
                        break
                    end
                end
            end
        end)
        -- Builder improvement advisor (InGame only: CanStartOperation)
        local validImps = ""
        if ut == "UNIT_BUILDER" and u:GetMovesRemaining() > 0 then
            local plot = Map.GetPlot(x, y)
            if plot and plot:GetOwner() == id then
                local impList = {}
                for imp in GameInfo.Improvements() do
                    if imp.Buildable and not imp.TraitType then
                        local bParams = {}
                        bParams[UnitOperationTypes.PARAM_X] = x
                        bParams[UnitOperationTypes.PARAM_Y] = y
                        bParams[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = imp.Hash
                        local ok2, _ = pcall(function()
                            if UnitManager.CanStartOperation(u, UnitOperationTypes.BUILD_IMPROVEMENT, nil, bParams) then
                                table.insert(impList, imp.ImprovementType)
                            end
                        end)
                    end
                end
                if #impList > 0 then validImps = table.concat(impList, ";") end
            end
        end
        -- Military Engineer advisor (BUILD_ROUTE + fort/airstrip)
        if ut == "UNIT_MILITARY_ENGINEER" and u:GetMovesRemaining() > 0 then
            local meList = {}
            pcall(function()
                local opRow = GameInfo.UnitOperations["UNITOPERATION_BUILD_ROUTE"]
                if opRow then
                    local rp = {}
                    rp[UnitOperationTypes.PARAM_X] = x
                    rp[UnitOperationTypes.PARAM_Y] = y
                    if UnitManager.CanStartOperation(u, opRow.Hash, nil, rp) then
                        table.insert(meList, "BUILD_ROUTE")
                    end
                end
            end)
            local plot = Map.GetPlot(x, y)
            if plot and plot:GetOwner() == id then
                for imp in GameInfo.Improvements() do
                    if imp.Buildable and not imp.TraitType then
                        pcall(function()
                            local bp = {}
                            bp[UnitOperationTypes.PARAM_X] = x
                            bp[UnitOperationTypes.PARAM_Y] = y
                            bp[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = imp.Hash
                            if UnitManager.CanStartOperation(u, UnitOperationTypes.BUILD_IMPROVEMENT, nil, bp) then
                                table.insert(meList, imp.ImprovementType)
                            end
                        end)
                    end
                end
            end
            if #meList > 0 then validImps = table.concat(meList, ";") end
        end
        -- Corps/army formation (as in the form_corps readback); "" for a single unit
        local formation = ""
        pcall(function()
            local f = u:GetMilitaryFormation()
            if MilitaryFormationTypes and f == MilitaryFormationTypes.CORPS_FORMATION then formation = "Corps"
            elseif MilitaryFormationTypes and f == MilitaryFormationTypes.ARMY_FORMATION then formation = "Army" end
        end)
        print(uid .. "|" .. (uid % 65536) .. "|" .. nm .. "|" .. ut .. "|" .. x .. "," .. y .. "|" .. u:GetMovesRemaining() .. "/" .. u:GetMaxMoves() .. "|" .. (u:GetMaxDamage() - u:GetDamage()) .. "/" .. u:GetMaxDamage() .. "|" .. cs .. "|" .. rs .. "|" .. charges .. "|" .. targets .. "|" .. promo .. "|" .. canUp .. "|" .. upName .. "|" .. upCost .. "|" .. validImps .. "|" .. relName .. "|" .. formation)
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_move_unit(unit_index: int, target_x: int, target_y: int) -> str:
    return f"""
{_lua_get_unit(unit_index)}
if unit:GetMovesRemaining() <= 0 then
    {_bail("ERR:NO_MOVES|Unit has no movement points remaining this turn. Use skip or wait until next turn.")}
end
if not UnitManager.CanStartOperation(unit, UnitOperationTypes.MOVE_TO, nil, true) then
    {_bail("ERR:CANNOT_MOVE|Unit cannot move (invalid state)")}
end
-- Pre-check: stacking conflict at target tile
-- One unit per formation class per tile (land combat, support, civilian...)
local unitInfo = GameInfo.Units[unit:GetType()]
local myClass = unitInfo and unitInfo.FormationClass
local tgtUnits = Map.GetUnitsAt({target_x}, {target_y})
if tgtUnits and myClass then
    for other in tgtUnits:Units() do
        if other:GetOwner() == me then
            local otherInfo = GameInfo.Units[other:GetType()]
            if otherInfo and otherInfo.FormationClass == myClass then
                local otherName = otherInfo and otherInfo.UnitType or "unit"
                {_bail_lua(f'"ERR:STACKING_CONFLICT|Friendly " .. otherName .. " already on ({target_x},{target_y}). Cannot stack same formation class."')}
            end
        end
    end
end
local fromX, fromY = unit:GetX(), unit:GetY()
local params = {{}}
params[UnitOperationTypes.PARAM_X] = {target_x}
params[UnitOperationTypes.PARAM_Y] = {target_y}
-- Add ATTACK modifier if hostile unit on target tile (needed for civilian capture)
local hasHostile = false
if tgtUnits then
    for other in tgtUnits:Units() do
        if other:GetOwner() ~= me then hasHostile = true end
    end
end
if hasHostile then
    params[UnitOperationTypes.PARAM_MODIFIERS] = UnitOperationMoveModifiers.ATTACK
else
    -- Unreachable tiles (mountains, closed borders) still zero the unit's moves when MOVE_TO is sent
    local tgtPlot = Map.GetPlot({target_x}, {target_y})
    local mvPath = tgtPlot and UnitManager.GetMoveToPath(unit, tgtPlot:GetIndex()) or nil
    local lastPlot = (mvPath and #mvPath > 0) and Map.GetPlotByIndex(mvPath[#mvPath]) or nil
    if lastPlot == nil or lastPlot:GetX() ~= {target_x} or lastPlot:GetY() ~= {target_y} then
        {_bail(f"ERR:BLOCKED|No path to ({target_x},{target_y}) this turn. No order was given.")}
    end
end
UnitManager.RequestOperation(unit, UnitOperationTypes.MOVE_TO, params)
local tag = hasHostile and "OK:CAPTURE_MOVE|" or "OK:MOVING_TO|"
print(tag .. {target_x} .. "," .. {target_y} .. "|from:" .. fromX .. "," .. fromY)
print("{SENTINEL}")
"""


def build_unit_position_query(
    unit_index: int,
    move_target_x: int | None = None,
    move_target_y: int | None = None,
) -> str:
    """GameCore: read a unit's current position.

    When *move_target_x/y* are provided, also diagnoses why a blocked move
    failed (water, mountain, foreign border) so the caller doesn't need a
    second round-trip.
    """
    diag_block = ""
    if move_target_x is not None and move_target_y is not None:
        diag_block = f"""
-- Diagnose blocked move target
pcall(function()
    local plot = Map.GetPlot({move_target_x}, {move_target_y})
    if not plot then print("DIAG|UNKNOWN|tile does not exist"); return end
    -- Religious units (ReligiousStrength > 0) get no Open Borders hint
    local uInfo = u and GameInfo.Units[u:GetType()]
    local religious = uInfo ~= nil and (uInfo.ReligiousStrength or 0) > 0
    if plot:IsWater() then
        local hasShip = false
        pcall(function()
            local tech = GameInfo.Technologies["TECH_SHIPBUILDING"]
            if tech then hasShip = Players[me]:GetTechs():HasTech(tech.Index) end
        end)
        if hasShip then print("DIAG|WATER_OK|water tile (can embark)")
        else print("DIAG|WATER|water tile - land units need Shipbuilding tech to embark") end
    elseif plot:IsMountain() then
        print("DIAG|MOUNTAIN|impassable mountain")
    elseif plot:IsImpassable() then
        print("DIAG|IMPASSABLE|impassable terrain (ice or natural wonder)")
    else
        local owner = plot:GetOwner()
        if owner >= 0 and owner ~= me then
            local civName = "player " .. owner
            pcall(function()
                local cfg = PlayerConfigurations[owner]
                civName = cfg and Locale.Lookup(cfg:GetCivilizationShortDescription()) or civName
            end)
            local atWar = false
            pcall(function() atWar = Players[me]:GetDiplomacy():IsAtWarWith(owner) end)
            local isMajor = true
            pcall(function() isMajor = Players[owner]:IsMajor() end)
            if plot:IsCity() then
                print("DIAG|CITY_CENTER|target is " .. civName .. "'s city center; move to an adjacent tile instead")
            elseif atWar then
                print("DIAG|UNKNOWN|tile is enemy territory but movement still blocked - check path")
            elseif religious then
                print("DIAG|UNKNOWN|foreign territory (" .. civName .. ") - religious units need no Open Borders; check the path")
            elseif isMajor then
                print("DIAG|BORDER|foreign territory (" .. civName .. ") - need Open Borders via propose_trade")
            else
                print("DIAG|BORDER_CS|city-state territory (" .. civName .. ") - need suzerainty or Open Borders")
            end
        else
            print("DIAG|UNKNOWN|tile appears passable - path may be blocked by intermediate tiles")
        end
    end
end)
"""
    return f"""
local me = Game.GetLocalPlayer()
local u = Players[me]:GetUnits():FindID({unit_index})
if u then print("POS|" .. u:GetX() .. "|" .. u:GetY()) else print("POS|GONE") end
{diag_block}print("{SENTINEL}")
"""


def _melee_approach_check(target_x: int, target_y: int) -> str:
    """InGame Lua: a melee unit that isn't next to its target may only go in if a tile
    beside the target is reached this turn with a move to spare.

    Entering an enemy zone of control or crossing a river ends movement, so those
    paths fail. Step costs follow the [mv:N] estimate in lua/map.py (approximate;
    the engine doesn't expose step costs). Skipped when the build has no
    UnitManager.GetMoveToPath.
    """
    tx = lua_int(target_x, "target_x")
    ty = lua_int(target_y, "target_y")
    return f"""
if UnitManager.GetMoveToPath then
    local function civmcpZocAt(p)
        for d = 0, 5 do
            local n = Map.GetAdjacentPlot(p:GetX(), p:GetY(), d)
            local us = n and Map.GetUnitsAt(n:GetX(), n:GetY())
            if us then
                for other in us:Units() do
                    local oi = GameInfo.Units[other:GetType()]
                    if other:GetOwner() ~= me and oi and oi.ZoneOfControl then return true end
                end
            end
        end
        return false
    end
    local function civmcpStepCost(p)
        local routeType = -1
        pcall(function() routeType = p:GetRouteType() end)
        if routeType >= 0 then return 1 end
        local c = p:IsHills() and 2 or 1
        local f = p:GetFeatureType()
        if f >= 0 and GameInfo.Features[f] and GameInfo.Features[f].MovementChange then
            c = c + math.max(0, GameInfo.Features[f].MovementChange)
        end
        return c
    end
    local adjacentNow = false
    for d = 0, 5 do
        local ap = Map.GetAdjacentPlot(ux, uy, d)
        if ap and ap:GetX() == {tx} and ap:GetY() == {ty} then adjacentNow = true end
    end
    if not adjacentNow then
        local movesLeft = unit:GetMovesRemaining()
        local found = false
        local nGoals, nZoc = 0, 0
        for d = 0, 5 do
            local goal = Map.GetAdjacentPlot({tx}, {ty}, d)
            if goal and not goal:IsWater() and not goal:IsMountain() then
                nGoals = nGoals + 1
                if civmcpZocAt(goal) then nZoc = nZoc + 1 end
                local path = UnitManager.GetMoveToPath(unit, goal:GetIndex())
                if path and #path > 0 then
                    local ok, cost, prev = true, 0, Map.GetPlot(ux, uy)
                    for _, pIdx in ipairs(path) do
                        local step = Map.GetPlotByIndex(pIdx)
                        if step == nil or prev:IsRiverCrossingToPlot(step) or civmcpZocAt(step) then
                            ok = false
                            break
                        end
                        cost = cost + civmcpStepCost(step)
                        prev = step
                    end
                    if ok and prev:GetX() == goal:GetX() and prev:GetY() == goal:GetY() and cost <= movesLeft - 1 then
                        found = true
                    end
                end
            end
        end
        if not found and nGoals > 0 and nZoc == nGoals then
            {_bail_lua(f'"ERR:NOT_REACHABLE|Target at ({tx},{ty}) is " .. dist .. " tiles away; every tile next to the target is in enemy zone of control; start the turn adjacent. Unit keeps its moves."')}
        end
        if not found then
            {_bail_lua(f'"ERR:NOT_REACHABLE|Target at ({tx},{ty}) is " .. dist .. " tiles away; no tile next to it is reachable this turn with a move to spare (enemy zone of control, river crossings and terrain cost count). Unit keeps its moves."')}
        end
    end
end"""


def build_attack_unit(unit_index: int, target_x: int, target_y: int) -> str:
    return f"""
{_lua_get_unit(unit_index)}
local ux, uy = unit:GetX(), unit:GetY()
local dist = Map.GetPlotDistance(ux, uy, {target_x}, {target_y})
-- Find hostile unit on target tile (prefer military over civilian)
local enemy = nil
local enemyName = "unknown"
local tgtUnits = Map.GetUnitsAt({target_x}, {target_y})
if tgtUnits then
    local fallback = nil
    local fallbackName = "unknown"
    for other in tgtUnits:Units() do
        if other:GetOwner() ~= me then
            local eInfo = GameInfo.Units[other:GetType()]
            local eName = eInfo and eInfo.UnitType or "UNKNOWN"
            local eCombat = eInfo and eInfo.Combat or 0
            if eCombat > 0 then
                enemy = other
                enemyName = eName
                break
            elseif fallback == nil then
                fallback = other
                fallbackName = eName
            end
        end
    end
    if enemy == nil and fallback then enemy = fallback; enemyName = fallbackName end
end
-- Empty enemy city center: its garrison is the target (ranged, or melee from an adjacent tile)
local cityTarget = false
local cityOwner = -1
local cityObj = nil
local garDistrict = nil
if enemy == nil then
    local tplot = Map.GetPlot({target_x}, {target_y})
    if tplot and tplot:IsCity() and tplot:GetOwner() >= 0 and tplot:GetOwner() ~= me then
        cityOwner = tplot:GetOwner()
        pcall(function()
            for _, c in Players[cityOwner]:GetCities():Members() do
                if c:GetX() == {target_x} and c:GetY() == {target_y} then cityObj = c end
            end
        end)
        if cityObj then
            local ccIdx = GameInfo.Districts["DISTRICT_CITY_CENTER"].Index
            for _, d in cityObj:GetDistricts():Members() do
                if d:GetType() == ccIdx then garDistrict = d; break end
            end
        end
    end
    if garDistrict == nil then
        {_bail(f"ERR:NO_ENEMY|No hostile unit at ({target_x},{target_y})")}
    end
    cityTarget = true
    enemyName = "CITY_CENTER (" .. Locale.Lookup(cityObj:GetName()) .. ")"
end
-- Check diplomatic status — can only attack units you're at war with (barbarians always attackable)
local enemyOwner = cityTarget and cityOwner or enemy:GetOwner()
if enemyOwner ~= 63 then
    local pDiplo = Players[me]:GetDiplomacy()
    if not pDiplo:IsAtWarWith(enemyOwner) then
        local ownerCfg = PlayerConfigurations[enemyOwner]
        local ownerName = ownerCfg and Locale.Lookup(ownerCfg:GetCivilizationDescription()) or ("player " .. enemyOwner)
        {_bail_lua('"ERR:NOT_AT_WAR|Cannot attack " .. enemyName .. " — you are at peace with " .. ownerName .. ". Declare war first or target a different unit."')}
    end
end
local enemyHP, enemyMaxHP
if cityTarget then
    enemyMaxHP = garDistrict:GetMaxDamage(DefenseTypes.DISTRICT_GARRISON)
    enemyHP = enemyMaxHP - garDistrict:GetDamage(DefenseTypes.DISTRICT_GARRISON)
else
    enemyHP = enemy:GetMaxDamage() - enemy:GetDamage()
    enemyMaxHP = enemy:GetMaxDamage()
end
local cityTag = cityTarget and ("|city_owner:" .. cityOwner) or ""
local myHP = unit:GetMaxDamage() - unit:GetDamage()
local params = {{}}
params[UnitOperationTypes.PARAM_X] = {target_x}
params[UnitOperationTypes.PARAM_Y] = {target_y}
-- Determine attack type
local unitInfo = GameInfo.Units[unit:GetType()]
local isRanged = UnitManager.CanStartOperation(unit, UnitOperationTypes.RANGE_ATTACK, nil, true)
local isAir = (not isRanged) and UnitManager.CanStartOperation(unit, UnitOperationTypes.AIR_ATTACK, nil, params)
if isRanged then
    if unit:GetMovesRemaining() <= 0 then
        {_bail("ERR:NO_MOVES|Unit has no movement points for ranged attack. Ranged attacks require movement. Move and attack on separate turns, or attack before moving.")}
    end
    local rng = unitInfo and unitInfo.Range or 1
    if dist > rng then
        {_bail_lua('"ERR:OUT_OF_RANGE|Target at distance " .. dist .. " but range is " .. rng .. ". Move closer first."')}
    end
    -- LOS check: CanStartOperation with target params is authoritative;
    -- GetOperationTargets returns empty for some valid targets (naval units, etc.)
    local losParams = {{}}
    losParams[UnitOperationTypes.PARAM_X] = {target_x}
    losParams[UnitOperationTypes.PARAM_Y] = {target_y}
    local canRanged = UnitManager.CanStartOperation(unit, UnitOperationTypes.RANGE_ATTACK, nil, losParams)
    if canRanged then
        UnitManager.RequestOperation(unit, UnitOperationTypes.RANGE_ATTACK, params)
        print("OK:RANGE_ATTACK|target:" .. enemyName .. " at ({target_x},{target_y})|pre_hp:" .. enemyHP .. "/" .. enemyMaxHP .. "|your HP:" .. myHP .. "|range:" .. rng .. " dist:" .. dist .. "|from:" .. ux .. "," .. uy .. cityTag)
        print("{SENTINEL}"); return
    elseif dist <= 1 then
        -- Ranged failed at melee range: fall through to melee attack below
        isRanged = false
    else
        {_bail_lua(f'"ERR:NO_LOS|Cannot ranged-attack target at ({target_x},{target_y}) from (" .. ux .. "," .. uy .. "). LOS blocked or unit already attacked this turn."')}
    end
end
if isAir then
    -- Air units (jet bombers, jet fighters, bombers, fighters): use AIR_ATTACK operation.
    -- Combat resolves asynchronously in the UI so post-combat HP reads may be stale.
    local rng = unitInfo and unitInfo.Range or 1
    if dist > rng then
        {_bail_lua('"ERR:OUT_OF_RANGE|Target at distance " .. dist .. " but air range is " .. rng .. ". Rebase closer first."')}
    end
    UnitManager.RequestOperation(unit, UnitOperationTypes.AIR_ATTACK, params)
    print("OK:AIR_ATTACK|target:" .. enemyName .. " at ({target_x},{target_y})|pre_hp:" .. enemyHP .. "/" .. enemyMaxHP .. "|bomber HP:" .. myHP .. "|range:" .. rng .. " dist:" .. dist .. "|from:" .. ux .. "," .. uy .. cityTag)
else
    -- Melee: let CanStartOperation be the authority on adjacency/validity.
    -- Map.GetPlotDistance can misreport distance on offset hex grids, so we
    -- do not use it as a gate here — only as a diagnostic in the error message.
    local myCS = unitInfo and unitInfo.Combat or 0
    -- Movement check: melee attack requires movement points (ranged does not)
    if unit:GetMovesRemaining() <= 0 then
        {_bail("ERR:NO_MOVES|Unit has no movement points for melee attack. Melee requires movement to close distance. Wait until next turn.")}
    end
    -- ZOC check: if unit entered enemy ZOC this turn, it cannot attack until next turn.
    -- CanStartOperation returns true but RequestOperation silently queues for next turn.
    if unit:HasMovedIntoZOC() then
        {_bail_lua('"ERR:ZOC|Unit entered Zone of Control this turn — cannot attack until next turn. End turn and attack from current position next turn."')}
    end
    {_melee_approach_check(target_x, target_y)}
    params[UnitOperationTypes.PARAM_MODIFIERS] = UnitOperationMoveModifiers.ATTACK
    if not UnitManager.CanStartOperation(unit, UnitOperationTypes.MOVE_TO, nil, params) then
        {_bail_lua('"ERR:ATTACK_BLOCKED|Cannot attack " .. enemyName .. " at ({target_x},{target_y}) (map dist=" .. dist .. "). Unit not adjacent or blocked by popup/diplomacy."')}
    end
    UnitManager.RequestOperation(unit, UnitOperationTypes.MOVE_TO, params)
    -- Verify unit reached adjacency (MOVE_TO resolves synchronously for movement).
    -- "from" below is this post-move tile, so a later position change means the
    -- combat itself moved the unit.
    local newX, newY = unit:GetX(), unit:GetY()
    local newDist = Map.GetPlotDistance(newX, newY, {target_x}, {target_y})
    if newDist > 1 then
        print("ERR:STOPPED_SHORT|Unit moved to (" .. newX .. "," .. newY .. ") but could not reach target at ({target_x},{target_y}) — " .. newDist .. " tiles away. Movement exhausted by terrain. Try again next turn from closer position.")
        print("{SENTINEL}"); return
    end
    -- Combat resolves asynchronously: same-frame HP reads are pre-combat, so
    -- the post-combat values stay "?" here and are filled in by the caller.
    local report = "OK:MELEE_ATTACK|target:" .. enemyName .. " at ({target_x},{target_y})"
    report = report .. "|enemy HP:" .. enemyHP .. " -> ?/" .. enemyMaxHP
    report = report .. "|your HP:" .. myHP .. " -> ? CS:" .. myCS .. "|from:" .. newX .. "," .. newY .. cityTag
    print(report)
end
print("{SENTINEL}")
"""


def build_attack_followup_query(
    target_x: int, target_y: int, attacker_index: int | None = None
) -> str:
    """InGame context: get actual HP of units at target tile after combat.

    Also checks for city defenses (walls/garrison) at the target — when
    attacking a walled city, damage goes to walls first so the garrison
    unit's HP stays unchanged even though the attack succeeded.

    Runs in InGame context because enemy city district APIs
    (GetDistricts, GetMaxDamage) are not available in GameCore.

    With ``attacker_index`` it also prints ``ATTACKER|hp/max|x,y`` (or
    ``ATTACKER|GONE``) so callers can see the attacker's real outcome.
    """
    attacker_block = ""
    if attacker_index is not None:
        attacker_block = f"""
local au = UnitManager.GetUnit(Game.GetLocalPlayer(), {int(attacker_index)})
if au then
    print("ATTACKER|" .. (au:GetMaxDamage() - au:GetDamage()) .. "/" .. au:GetMaxDamage() .. "|" .. au:GetX() .. "," .. au:GetY())
else
    print("ATTACKER|GONE")
end
"""
    return f"""{attacker_block}
local found = false
for i = 0, 63 do
    if Players[i] and Players[i]:IsAlive() then
        for _, u in Players[i]:GetUnits():Members() do
            if u:GetX() == {target_x} and u:GetY() == {target_y} then
                local hp = u:GetMaxDamage() - u:GetDamage()
                local entry = GameInfo.Units[u:GetType()]
                local name = entry and entry.UnitType or "UNKNOWN"
                print("UNIT|" .. name .. "|" .. hp .. "/" .. u:GetMaxDamage() .. "|owner:" .. i)
                found = true
            end
        end
        pcall(function()
            for _, c in Players[i]:GetCities():Members() do
                if c:GetX() == {target_x} and c:GetY() == {target_y} then
                    print("CITY_OWNER|" .. i)
                    local ccIdx = GameInfo.Districts["DISTRICT_CITY_CENTER"].Index
                    for _, d in c:GetDistricts():Members() do
                        if d:GetType() == ccIdx then
                            pcall(function()
                                local wMax = d:GetMaxDamage(DefenseTypes.DISTRICT_OUTER) or 0
                                local wHP = wMax - (d:GetDamage(DefenseTypes.DISTRICT_OUTER) or 0)
                                local gMax = d:GetMaxDamage(DefenseTypes.DISTRICT_GARRISON) or 0
                                local gHP = gMax - (d:GetDamage(DefenseTypes.DISTRICT_GARRISON) or 0)
                                if wMax > 0 or gMax > 0 then
                                    print("CITY_DEF|wall:" .. wHP .. "/" .. wMax .. "|garrison:" .. gHP .. "/" .. gMax)
                                end
                            end)
                            break
                        end
                    end
                end
            end
        end)
    end
end
if not found then print("EMPTY") end
print("{SENTINEL}")
"""


def parse_blocked_diagnostic(lines: list[str]) -> str:
    """Extract human-readable block reason from diagnostic Lua output."""
    for line in lines:
        if line.startswith("DIAG|"):
            parts = line.split("|", 2)
            if len(parts) >= 3:
                return parts[2]
    return "unit did not move — impassable terrain, border, or no path"


def build_combat_estimate_query(unit_index: int, target_x: int, target_y: int) -> str:
    """InGame context: gather combat stats for damage estimation (no attack executed).

    Includes: base CS, promotions, fortification, terrain (hills, forest/jungle),
    river defense, marsh/floodplains, flanking and support (Military Tradition).
    """
    return f"""
{_lua_get_unit(unit_index)}
local ux, uy = unit:GetX(), unit:GetY()
local dist = Map.GetPlotDistance(ux, uy, {target_x}, {target_y})
local unitInfo = GameInfo.Units[unit:GetType()]
local attType = unitInfo and unitInfo.UnitType or "UNKNOWN"
local attCS = unitInfo and unitInfo.Combat or 0
local attRS = unitInfo and unitInfo.RangedCombat or 0
local isRanged = attRS > 0 and dist > 1
local effAttCS = isRanged and attRS or attCS
-- Find defender
local enemy = nil
local tgtUnits = Map.GetUnitsAt({target_x}, {target_y})
if tgtUnits then
    for other in tgtUnits:Units() do
        if other:GetOwner() ~= me then
            local eInfo = GameInfo.Units[other:GetType()]
            local eCombat = eInfo and eInfo.Combat or 0
            if eCombat > 0 or enemy == nil then enemy = other end
            if eCombat > 0 then break end
        end
    end
end
if enemy == nil then {_bail(f"ERR:NO_ENEMY|No hostile unit at ({target_x},{target_y})")} end
-- Check diplomatic status — estimates for units at peace are misleading
local enemyOwner = enemy:GetOwner()
if enemyOwner ~= 63 then
    local pDiplo = Players[me]:GetDiplomacy()
    if not pDiplo:IsAtWarWith(enemyOwner) then
        local ownerCfg = PlayerConfigurations[enemyOwner]
        local ownerName = ownerCfg and Locale.Lookup(ownerCfg:GetCivilizationDescription()) or ("player " .. enemyOwner)
        local eInfo2 = GameInfo.Units[enemy:GetType()]
        local eName = eInfo2 and eInfo2.UnitType or "UNKNOWN"
        {_bail_lua('"ERR:NOT_AT_WAR|Cannot attack " .. eName .. " — you are at peace with " .. ownerName .. ". Declare war first."')}
    end
end
local eInfo = GameInfo.Units[enemy:GetType()]
local defType = eInfo and eInfo.UnitType or "UNKNOWN"
local defCS = eInfo and eInfo.Combat or 0
local enemyHP = enemy:GetMaxDamage() - enemy:GetDamage()
local myHP = unit:GetMaxDamage() - unit:GetDamage()
-- Requirement data from the ruleset, indexed once, so promotion modifiers
-- apply only when their SubjectRequirementSet holds for this fight.
local tgtPlot = Map.GetPlot({target_x}, {target_y})
local setTypes, setReqs, reqRows, reqArgs = {{}}, {{}}, {{}}, {{}}
local reqDataOk = pcall(function()
    for r in GameInfo.RequirementSets() do setTypes[r.RequirementSetId] = r.RequirementSetType end
    for r in GameInfo.RequirementSetRequirements() do
        local t = setReqs[r.RequirementSetId]
        if not t then t = {{}}; setReqs[r.RequirementSetId] = t end
        table.insert(t, r.RequirementId)
    end
    for r in GameInfo.Requirements() do reqRows[r.RequirementId] = r end
    for a in GameInfo.RequirementArguments() do
        local t = reqArgs[a.RequirementId]
        if not t then t = {{}}; reqArgs[a.RequirementId] = t end
        t[a.Name] = a.Value
    end
end)
local function unitRow(u)
    return GameInfo.Units[u:GetType()]
end
-- Three-valued: true, false, or nil when the requirement type is not modelled
local setMet
local function reqMet(reqId, ctx, depth)
    local r = reqRows[reqId]
    if not r or depth > 6 then return nil end
    local a = reqArgs[reqId] or {{}}
    local rt = r.RequirementType
    local v = nil
    if rt == "REQUIREMENT_PLAYER_IS_ATTACKING" then
        v = ctx.attacking
    elseif rt == "REQUIREMENT_COMBAT_TYPE_MATCHES" then
        if a.CombatType == "COMBAT_RANGED" then v = ctx.ranged
        elseif a.CombatType == "COMBAT_MELEE" then v = not ctx.ranged end
    elseif rt == "REQUIREMENT_REQUIREMENTSET_IS_MET" then
        v = setMet(a.RequirementSetId, ctx, depth + 1)
    elseif rt == "REQUIREMENT_PLOT_HAS_ANY_DISTRICT" then
        -- Combat plot is the defender's tile; a unit in the open has none
        if tgtPlot then
            local ok, d = pcall(function() return tgtPlot:GetDistrictType() end)
            if ok and d ~= nil then v = (d >= 0) end
        end
    elseif rt == "REQUIREMENT_OPPONENT_UNIT_PROMOTION_CLASS_MATCHES" then
        local row = unitRow(ctx.opponent)
        if row then v = (row.PromotionClass == a.UnitPromotionClass) end
    elseif rt == "REQUIREMENT_UNIT_PROMOTION_CLASS_MATCHES" then
        local row = unitRow(ctx.subject)
        if row then v = (row.PromotionClass == a.UnitPromotionClass) end
    elseif rt == "REQUIREMENT_OPPONENT_UNIT_DOMAIN_MATCHES" then
        local row = unitRow(ctx.opponent)
        if row then v = (row.Domain == a.UnitDomain) end
    elseif rt == "REQUIREMENT_PLOT_IS_HILLS" then
        local sp = Map.GetPlot(ctx.subject:GetX(), ctx.subject:GetY())
        if sp then v = sp:IsHills() end
    end
    if v ~= nil and (r.Inverse == true or r.Inverse == 1) then v = not v end
    return v
end
setMet = function(setId, ctx, depth)
    local reqs = setReqs[setId]
    if not reqs then return nil end
    local isAny = (setTypes[setId] == "REQUIREMENTSET_TEST_ANY")
    local sawNil = false
    for _, rid in ipairs(reqs) do
        local v = reqMet(rid, ctx, depth)
        if v == nil then sawNil = true
        elseif isAny and v then return true
        elseif (not isAny) and (not v) then return false end
    end
    if sawNil then return nil end
    return not isAny
end
-- Build promotion -> CS bonus lookup table
local promoBonuses = {{}}
pcall(function()
    local modArgs = {{}}
    for arg in GameInfo.ModifierArguments() do
        if arg.Name == "Amount" then modArgs[arg.ModifierId] = tonumber(arg.Value) or 0 end
    end
    for pm in GameInfo.UnitPromotionModifiers() do
        local mod = GameInfo.Modifiers[pm.ModifierId]
        if mod and mod.ModifierType == "MODIFIER_UNIT_ADJUST_COMBAT_STRENGTH" then
            local val = modArgs[pm.ModifierId] or 0
            if val ~= 0 then
                if not promoBonuses[pm.UnitPromotionType] then
                    promoBonuses[pm.UnitPromotionType] = {{}}
                end
                table.insert(promoBonuses[pm.UnitPromotionType], {{
                    amount = val,
                    name = pm.ModifierId,
                    reqSet = mod.SubjectRequirementSetId
                }})
            end
        end
    end
end)
-- Sum promotion bonuses for a unit in this fight. Modifiers whose conditions
-- fail (wrong role, combat type, or target) are dropped; unmodelled
-- requirement types still apply and are tagged "unverified".
local function getPromoBonuses(u, ctx)
    local total = 0
    local parts = {{}}
    local exp = u:GetExperience()
    for promoType, infos in pairs(promoBonuses) do
        local promoRow = GameInfo.UnitPromotions[promoType]
        if promoRow then
            local ok, has = pcall(function() return exp:HasPromotion(promoRow.Index) end)
            if ok and has then
                for _, info in ipairs(infos) do
                    local met = true
                    if info.reqSet then
                        if reqDataOk then met = setMet(info.reqSet, ctx, 0) else met = nil end
                    end
                    if met ~= false then
                        total = total + info.amount
                        local short = info.name:gsub("MODIFIER_", "")
                        local tag = (met == nil) and " (unverified)" or ""
                        table.insert(parts, short .. " " .. (info.amount > 0 and "+" or "") .. info.amount .. tag)
                    end
                end
            end
        end
    end
    return total, parts
end
-- Gather modifiers
local mods = {{}}
local defModTotal = 0
local attModTotal = 0
-- Attacker promotion bonuses
local attPromoBonus, attPromoMods = getPromoBonuses(unit, {{ subject = unit, opponent = enemy, attacking = true, ranged = isRanged }})
if attPromoBonus ~= 0 then
    attModTotal = attModTotal + attPromoBonus
    for _, m in ipairs(attPromoMods) do table.insert(mods, "att " .. m) end
end
-- Defender promotion bonuses
local defPromoBonus, defPromoMods = getPromoBonuses(enemy, {{ subject = enemy, opponent = unit, attacking = false, ranged = isRanged }})
if defPromoBonus ~= 0 then
    defModTotal = defModTotal + defPromoBonus
    for _, m in ipairs(defPromoMods) do table.insert(mods, "def " .. m) end
end
-- Defender fortified?
local ok1, ft = pcall(function() return enemy:GetFortifyTurns() end)
if ok1 and ft and ft > 0 then
    local bonus = math.min(ft * 3, 6)
    table.insert(mods, "fortified +" .. bonus)
    defModTotal = defModTotal + bonus
end
-- Defender on hills?
if tgtPlot and tgtPlot:IsHills() then
    table.insert(mods, "hills +3")
    defModTotal = defModTotal + 3
end
-- Feature defense from GameInfo (forest/jungle +3, marsh/floodplains -2), with fallbacks
if tgtPlot then
    local feat = tgtPlot:GetFeatureType()
    if feat >= 0 then
        local fInfo = GameInfo.Features[feat]
        local fallbacks = {{
            FEATURE_FOREST = 3, FEATURE_JUNGLE = 3, FEATURE_MARSH = -2,
            FEATURE_FLOODPLAINS = -2, FEATURE_FLOODPLAINS_GRASSLAND = -2,
            FEATURE_FLOODPLAINS_PLAINS = -2,
        }}
        if fInfo then
            local fv = fInfo.DefenseModifier
            if fv == nil then fv = fallbacks[fInfo.FeatureType] end
            if fv and fv ~= 0 then
                table.insert(mods, fInfo.FeatureType:gsub("FEATURE_",""):lower() .. " " .. (fv > 0 and "+" or "") .. fv)
                defModTotal = defModTotal + fv
            end
        end
    end
end
-- River defense: defender gets +5 against melee attacking across a river
if not isRanged and tgtPlot then
    local attPlot = Map.GetPlot(ux, uy)
    if attPlot and tgtPlot:IsRiverCrossingToPlot(attPlot) then
        table.insert(mods, "river +5")
        defModTotal = defModTotal + 5
    end
end
-- Flanking and support need the Military Tradition civic (barbs/city-states may lack a civics tree)
local milTrad = GameInfo.Civics["CIVIC_MILITARY_TRADITION"]
local function hasMilTrad(pid)
    if not milTrad then return false end
    local ok, has = pcall(function() return Players[pid]:GetCulture():HasCivic(milTrad.Index) end)
    return ok and has == true
end
-- Flanking: adjacent friendly land melee units (not ranged/recon/support/civilian), excluding attacker
local flankBonus = 0
if not isRanged and hasMilTrad(me) then
    for dir = 0, DirectionTypes.NUM_DIRECTION_TYPES - 1 do
        local adjPlot = Map.GetAdjacentPlot({target_x}, {target_y}, dir)
        if adjPlot and not (adjPlot:GetX() == ux and adjPlot:GetY() == uy) then
            local adjUnits = Map.GetUnitsAt(adjPlot:GetX(), adjPlot:GetY())
            if adjUnits then
                for adjU in adjUnits:Units() do
                    if adjU:GetOwner() == me then
                        local adjInfo = GameInfo.Units[adjU:GetType()]
                        if adjInfo and (adjInfo.Combat or 0) > 0
                            and (adjInfo.RangedCombat or 0) == 0
                            and adjInfo.FormationClass == "FORMATION_CLASS_LAND_COMBAT"
                            and adjInfo.PromotionClass ~= "PROMOTION_CLASS_RECON" then
                            flankBonus = flankBonus + 2
                        end
                    end
                end
            end
        end
    end
    if flankBonus > 0 then
        table.insert(mods, "flank +" .. flankBonus)
        attModTotal = attModTotal + flankBonus
    end
end
-- Support: defender's adjacent friendlies (defender's owner needs Military Tradition)
local supportBonus = 0
if not isRanged and hasMilTrad(enemy:GetOwner()) then
    local enemyOwner = enemy:GetOwner()
    for dir = 0, DirectionTypes.NUM_DIRECTION_TYPES - 1 do
        local adjPlot = Map.GetAdjacentPlot({target_x}, {target_y}, dir)
        if adjPlot then
            local adjUnits = Map.GetUnitsAt(adjPlot:GetX(), adjPlot:GetY())
            if adjUnits then
                for adjU in adjUnits:Units() do
                    if adjU:GetOwner() == enemyOwner and adjU ~= enemy then
                        local adjInfo = GameInfo.Units[adjU:GetType()]
                        if adjInfo and (adjInfo.Combat or 0) > 0 then
                            supportBonus = supportBonus + 2
                        end
                    end
                end
            end
        end
    end
    if supportBonus > 0 then
        table.insert(mods, "support +" .. supportBonus)
        defModTotal = defModTotal + supportBonus
    end
end
local effDefCS = defCS + defModTotal
effAttCS = effAttCS + attModTotal
print("ESTIMATE|" .. attType .. "|" .. defType .. "|" .. effAttCS .. "|" .. effDefCS .. "|" .. (isRanged and "1" or "0") .. "|" .. table.concat(mods, ";") .. "|" .. myHP .. "|" .. enemyHP)
print("{SENTINEL}")
"""


def _damage_range(diff: float) -> tuple[int, int, int]:
    """Return (min, avg, max) combat damage for a CS difference."""
    scale = math.exp(0.04 * diff)
    lo, avg, hi = (max(1, round(b * scale)) for b in (24, 30, 36))
    return lo, avg, hi


def parse_combat_estimate(
    lines: list[str], att_cs: int, def_cs: int
) -> CombatEstimate | None:
    """Parse ESTIMATE line and compute damage using Civ 6 formula."""
    for line in lines:
        if line.startswith("ESTIMATE|"):
            p = line.split("|")
            if len(p) < 9:
                return None
            eff_att = int(p[3])
            eff_def = int(p[4])
            is_ranged = p[5] == "1"
            mods = [m for m in p[6].split(";") if m]
            my_hp = int(p[7])
            enemy_hp = int(p[8])
            # Civ 6: (24 + rand 0..12) * e^(0.04 * CS diff), min 1
            if eff_att > 0 and eff_def > 0:
                dmg_to_def = _damage_range(eff_att - eff_def)
                dmg_to_att = (
                    (0, 0, 0) if is_ranged else _damage_range(eff_def - eff_att)
                )
            else:
                dmg_to_def = dmg_to_att = (0, 0, 0)
            return CombatEstimate(
                attacker_type=p[1],
                defender_type=p[2],
                attacker_cs=eff_att,
                defender_cs=eff_def,
                is_ranged=is_ranged,
                modifiers=mods,
                est_damage_to_defender=dmg_to_def[1],
                est_damage_to_attacker=dmg_to_att[1],
                damage_to_defender_range=(dmg_to_def[0], dmg_to_def[2]),
                damage_to_attacker_range=(dmg_to_att[0], dmg_to_att[2]),
                defender_hp=enemy_hp,
                attacker_hp=my_hp,
            )
    return None


def build_threat_scan_query() -> str:
    """GameCore: scan for foreign military units visible to the player.

    Scans all players (not just barbarians) but only reports units on tiles
    the player can currently see (PlayersVisibility:IsVisible). No arbitrary
    distance limits — fog of war is the natural filter.

    Uses GameCore context but filters by fog of war — only reports units
    on tiles the player can currently see (PlayersVisibility:IsVisible).
    Reports owner, HP, combat strength, and distance from nearest friendly position.
    """
    return """
local me = Game.GetLocalPlayer()
local pDiplo = Players[me]:GetDiplomacy()
local pVis = PlayersVisibility[me]
local myPos = {}
for _, c in Players[me]:GetCities():Members() do
    table.insert(myPos, {c:GetX(), c:GetY()})
end
for _, u in Players[me]:GetUnits():Members() do
    local ux, uy = u:GetX(), u:GetY()
    if ux ~= -9999 then table.insert(myPos, {ux, uy}) end
end
local found = false
for pid = 0, 63 do
    if pid ~= me and Players[pid] and Players[pid]:IsAlive() then
        local isMajor = Players[pid]:IsMajor()
        local isBarbarian = (pid == 63)
        -- Skip city-state units unless we're at war with them
        if not isMajor and not isBarbarian and not pDiplo:IsAtWarWith(pid) then
            -- City-state, not at war: not a threat
        else
        local ownerName = "Barbarian"
        if pid ~= 63 then
            local cfg = PlayerConfigurations[pid]
            if cfg then ownerName = Locale.Lookup(cfg:GetCivilizationShortDescription()) end
        end
        for _, bu in Players[pid]:GetUnits():Members() do
            local bx, by = bu:GetX(), bu:GetY()
            if bx ~= -9999 and pVis:IsVisible(bx, by) then
                local uType = bu:GetType()
                if uType then
                    local entry = GameInfo.Units[uType]
                    local bcs = entry and entry.Combat or 0
                    if bcs > 0 or (entry and entry.RangedCombat and entry.RangedCombat > 0) then
                        local minDist = 999
                        for _, pos in ipairs(myPos) do
                            local d = Map.GetPlotDistance(pos[1], pos[2], bx, by)
                            if d < minDist then minDist = d end
                        end
                        local name = entry and entry.UnitType or "UNKNOWN"
                        local hp = bu:GetMaxDamage() - bu:GetDamage()
                        local brs = entry and entry.RangedCombat or 0
                        local isCS = Players[pid]:IsMajor() and "0" or "1"
                        print("THREAT|" .. pid .. "|" .. ownerName:gsub("|","/") .. "|" .. name .. "|" .. bx .. "," .. by .. "|" .. hp .. "/" .. bu:GetMaxDamage() .. "|CS:" .. bcs .. "|RS:" .. brs .. "|dist:" .. minDist .. "|cs:" .. isCS .. "|uid:" .. bu:GetID())
                        found = true
                    end
                end
            end
        end
        end -- close city-state skip if/else
    end -- close if pid alive
end -- close for pid
if not found then print("NO_THREATS") end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_friendly_players_query() -> str:
    """InGame: ids of allies and declared friends (not at war with us).

    GetDiplomaticAI is nil in GameCore, so this cannot live in the threat scan.
    """
    return """
local me = Game.GetLocalPlayer()
local pDiplo = Players[me]:GetDiplomacy()
for pid = 0, 62 do
    if pid ~= me and Players[pid] and Players[pid]:IsAlive() and Players[pid]:IsMajor()
        and not pDiplo:IsAtWarWith(pid) then
        local ok, idx = pcall(function() return Players[pid]:GetDiplomaticAI():GetDiplomaticStateIndex(me) end)
        if ok and (idx == 0 or idx == 1) then print("FRIEND|" .. pid) end
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def parse_friendly_players(lines: list[str]) -> set[int]:
    out: set[int] = set()
    for line in lines:
        if line.startswith("FRIEND|"):
            try:
                out.add(int(line.split("|")[1]))
            except (IndexError, ValueError):
                pass
    return out


def build_fortify_unit(unit_index: int) -> str:
    return f"""
{_lua_get_unit(unit_index)}
if unit:GetFortifyTurns() > 0 then
    print("OK:ALREADY_FORTIFIED|Fortify turns: " .. unit:GetFortifyTurns())
    print("{SENTINEL}"); return
end
if UnitManager.CanStartOperation(unit, UnitOperationTypes.FORTIFY, nil, true) then
    UnitManager.RequestOperation(unit, UnitOperationTypes.FORTIFY)
    print("OK:FORTIFIED")
else
    local sleepOp = GameInfo.UnitOperations["UNITOPERATION_SLEEP"]
    if sleepOp and UnitManager.CanStartOperation(unit, sleepOp.Hash, nil, true) then
        UnitManager.RequestOperation(unit, sleepOp.Hash)
        print("OK:SLEEPING")
    else
        {_bail("ERR:CANNOT_FORTIFY|Unit cannot fortify or sleep")}
    end
end
print("{SENTINEL}")
"""


def build_skip_unit(unit_index: int) -> str:
    """Skip a unit's turn (GameCore context — uses FinishMoves)."""
    return f"""
{_lua_get_unit_gamecore(unit_index)}
UnitManager.FinishMoves(unit)
print("OK:SKIPPED")
print("{SENTINEL}")
"""


def _exclude_lua(exclude_ids: Iterable[int]) -> str:
    """Lua table literal of unit ids to leave alone, e.g. ``{[12]=true,[40]=true}``."""
    ids = sorted({lua_int(i, "unit id") for i in exclude_ids})
    return "{" + ",".join(f"[{i}]=true" for i in ids) + "}"


def build_fortify_remaining_units(exclude_ids: Iterable[int] = ()) -> str:
    """Fortify/heal combat units with remaining moves (InGame context).

    Tries to fortify (or heal if damaged) combat units. Non-combat units
    and units that can't fortify are left for skip_remaining_units to handle.
    Units in exclude_ids are left untouched.
    """
    return """
local me = Game.GetLocalPlayer()
local excluded = EXCLUDE_TABLE
local fortified = 0
local healed = 0
local healHash = GameInfo.UnitOperations["UNITOPERATION_HEAL"] and GameInfo.UnitOperations["UNITOPERATION_HEAL"].Hash
for _, unit in Players[me]:GetUnits():Members() do
    local x = unit:GetX()
    if x ~= -9999 and unit:GetMovesRemaining() > 0 and not excluded[unit:GetID()] then
        local info = GameInfo.Units[unit:GetType()]
        local isCombat = info and info.Combat > 0
        if isCombat then
            if unit:GetDamage() > 0 and healHash then
                local ok = pcall(function()
                    if UnitManager.CanStartOperation(unit, healHash, nil, true) then
                        UnitManager.RequestOperation(unit, healHash)
                        healed = healed + 1
                    end
                end)
            else
                local ok = pcall(function()
                    if UnitManager.CanStartOperation(unit, UnitOperationTypes.FORTIFY, nil, true) then
                        UnitManager.RequestOperation(unit, UnitOperationTypes.FORTIFY)
                        fortified = fortified + 1
                    end
                end)
            end
        end
    end
end
print("OK:FORTIFIED|" .. fortified .. " fortified, " .. healed .. " healing")
print("{SENTINEL}")
""".replace("EXCLUDE_TABLE", _exclude_lua(exclude_ids)).replace("{SENTINEL}", SENTINEL)


def build_skip_remaining_units(exclude_ids: Iterable[int] = ()) -> str:
    """Skip all units with moves remaining (GameCore context, FinishMoves for each).

    Units in exclude_ids are left alone (still counted in ``left``).
    """
    return """
local me = Game.GetLocalPlayer()
local excluded = EXCLUDE_TABLE
local count = 0
local left = 0
for _, unit in Players[me]:GetUnits():Members() do
    local x = unit:GetX()
    if x ~= -9999 and unit:GetMovesRemaining() > 0 then
        if excluded[unit:GetID()] then
            left = left + 1
        else
            UnitManager.FinishMoves(unit)
            count = count + 1
        end
    end
end
if left > 0 then
    print("OK:SKIPPED|" .. count .. " units, " .. left .. " left alone (excluded)")
else
    print("OK:SKIPPED|" .. count .. " units")
end
print("{SENTINEL}")
""".replace("EXCLUDE_TABLE", _exclude_lua(exclude_ids)).replace("{SENTINEL}", SENTINEL)


def build_our_units_list() -> str:
    """InGame: our units as ``UNIT|id|type|x|y|moves|military|awake|full_moves`` rows, then ``UNITEND|count``.

    military is 1 when Combat or RangedCombat is above 0 (as snapshot's _is_mil).
    awake is 0 when the unit has an order (fortify, sleep, sentry, hold, heal).
    It defaults to 1 when the activity can't be read.
    full_moves is 1 when the unit has all its moves, so it hasn't been moved yet.
    """
    return """
local me = Game.GetLocalPlayer()
local n = 0
for _, u in Players[me]:GetUnits():Members() do
    local info = GameInfo.Units[u:GetType()]
    local ut = info and info.UnitType or "UNKNOWN"
    local cs = info and info.Combat or 0
    local rs = info and info.RangedCombat or 0
    local mil = (cs > 0 or rs > 0) and 1 or 0
    local full = 0
    if u:GetMovesRemaining() >= u:GetMaxMoves() then full = 1 end
    local awake = 1
    if ActivityTypes ~= nil and ActivityTypes.ACTIVITY_AWAKE ~= nil then
        local ok, act = pcall(function() return UnitManager.GetActivityType(u) end)
        if ok and act ~= nil then awake = (act == ActivityTypes.ACTIVITY_AWAKE) and 1 or 0 end
    end
    print("UNIT|" .. u:GetID() .. "|" .. ut .. "|" .. u:GetX() .. "|" .. u:GetY() .. "|" .. u:GetMovesRemaining() .. "|" .. mil .. "|" .. awake .. "|" .. full)
    n = n + 1
end
print("UNITEND|" .. n)
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


class OwnedUnit(NamedTuple):
    unit_id: int
    unit_type: str
    x: int
    y: int
    moves: float
    military: bool
    awake: bool
    full_moves: bool


def parse_our_units(lines: list[str]) -> list[OwnedUnit]:
    """Our units from build_our_units_list; ValueError unless UNITEND confirms the count."""
    units: list[OwnedUnit] = []
    end: int | None = None
    for line in lines:
        p = line.split("|")
        if p[0] == "UNIT" and len(p) == 9:
            units.append(
                OwnedUnit(
                    int(p[1]),
                    p[2],
                    int(p[3]),
                    int(p[4]),
                    float(p[5]),
                    p[6] == "1",
                    p[7] == "1",
                    p[8] == "1",
                )
            )
        elif p[0] == "UNITEND" and len(p) == 2:
            end = int(p[1])
    if end is None or end != len(units):
        raise ValueError(f"unit list incomplete ({len(units)} units, end {end})")
    return units


def build_automate_explore(unit_index: int) -> str:
    """Automate a unit's exploration (InGame context)."""
    return f"""
{_lua_get_unit(unit_index)}
local hash = GameInfo.UnitOperations["UNITOPERATION_AUTOMATE_EXPLORE"].Hash
if not UnitManager.CanStartOperation(unit, hash, nil, nil) then
    {_bail("ERR:CANNOT_AUTOMATE|Unit cannot auto-explore")}
end
UnitManager.RequestOperation(unit, hash, {{}})
print("OK:AUTOMATED|" .. unit:GetX() .. "," .. unit:GetY())
print("{SENTINEL}")
"""


def build_heal_unit(unit_index: int) -> str:
    """Fortify until healed (InGame context). Distinct from plain fortify."""
    return f"""
{_lua_get_unit(unit_index)}
local hp = unit:GetMaxDamage() - unit:GetDamage()
local maxHP = unit:GetMaxDamage()
if hp >= maxHP then {_bail_lua('"ERR:FULL_HP|Unit already at full health (" .. hp .. "/" .. maxHP .. ")"')} end
local healHash = GameInfo.UnitOperations["UNITOPERATION_HEAL"].Hash
if UnitManager.CanStartOperation(unit, healHash, nil, nil) then
    UnitManager.RequestOperation(unit, healHash, {{}})
    print("OK:HEALING|HP:" .. hp .. "/" .. maxHP)
else
    {_bail("ERR:CANNOT_HEAL|Unit cannot fortify-until-healed")}
end
print("{SENTINEL}")
"""


def build_alert_unit(unit_index: int) -> str:
    """Put unit on alert — sleeps but auto-wakes when enemy enters sight (InGame context)."""
    return f"""
{_lua_get_unit(unit_index)}
if UnitManager.CanStartOperation(unit, UnitOperationTypes.ALERT, nil, nil) then
    UnitManager.RequestOperation(unit, UnitOperationTypes.ALERT, {{}})
    print("OK:ALERT|" .. unit:GetX() .. "," .. unit:GetY())
else
    {_bail("ERR:CANNOT_ALERT|Unit cannot be put on alert")}
end
print("{SENTINEL}")
"""


def build_sleep_unit(unit_index: int) -> str:
    """Put unit to sleep — stays until manually woken (InGame context)."""
    return f"""
{_lua_get_unit(unit_index)}
local sleepHash = GameInfo.UnitOperations["UNITOPERATION_SLEEP"].Hash
if UnitManager.CanStartOperation(unit, sleepHash, nil, nil) then
    UnitManager.RequestOperation(unit, sleepHash, {{}})
    print("OK:SLEEPING|" .. unit:GetX() .. "," .. unit:GetY())
else
    {_bail("ERR:CANNOT_SLEEP|Unit cannot sleep")}
end
print("{SENTINEL}")
"""


def build_delete_unit(unit_index: int) -> str:
    """Delete (disband) a unit (InGame context)."""
    return f"""
{_lua_get_unit(unit_index)}
local unitInfo = GameInfo.Units[unit:GetType()]
local uName = unitInfo and unitInfo.UnitType or "UNKNOWN"
if UnitManager.CanStartCommand(unit, UnitCommandTypes.DELETE, true) then
    UnitManager.RequestCommand(unit, UnitCommandTypes.DELETE)
    print("OK:DELETED|" .. uName .. " at " .. unit:GetX() .. "," .. unit:GetY())
else
    {_bail("ERR:CANNOT_DELETE|Unit cannot be deleted")}
end
print("{SENTINEL}")
"""


def build_improve_tile(
    unit_index: int,
    improvement_name: str,
    target_x: int | None = None,
    target_y: int | None = None,
) -> str:
    """Build an improvement with a builder unit (InGame context).

    improvement_name is e.g. IMPROVEMENT_FARM, IMPROVEMENT_MINE, etc.
    With target_x/target_y the builder must already stand on that tile,
    otherwise nothing is built (NOT_AT_TARGET).
    """
    lua_ident(improvement_name, "improvement")
    target_check = ""
    if target_x is not None and target_y is not None:
        tx = lua_int(target_x, "target_x")
        ty = lua_int(target_y, "target_y")
        target_check = f"""
if unit:GetX() ~= {tx} or unit:GetY() ~= {ty} then
    {_bail_lua(f'"ERR:NOT_AT_TARGET|Builder is at (" .. unit:GetX() .. "," .. unit:GetY() .. "), not ({tx},{ty}); improve skipped"')}
end"""
    return f"""
{_lua_get_unit(unit_index)}{target_check}
local imp = GameInfo.Improvements["{improvement_name}"]
if imp == nil then
    -- Feature removals (IMPROVEMENT_REMOVE_*) may not be in Improvements table.
    -- Try scanning by ImprovementType name in case indexed lookup fails.
    for row in GameInfo.Improvements() do
        if row.ImprovementType == "{improvement_name}" then imp = row; break end
    end
    if imp == nil then
        -- List all available improvements so the agent can find the correct name
        local available = {{}}
        local params0 = {{}}
        params0[UnitOperationTypes.PARAM_X] = unit:GetX()
        params0[UnitOperationTypes.PARAM_Y] = unit:GetY()
        for row in GameInfo.Improvements() do
            if row.Buildable then
                params0[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = row.Hash
                local ok2, canBuild2 = pcall(function()
                    return UnitManager.CanStartOperation(unit, UnitOperationTypes.BUILD_IMPROVEMENT, nil, params0)
                end)
                if ok2 and canBuild2 then table.insert(available, row.ImprovementType) end
            end
        end
        local hint = #available > 0 and ". Available here: " .. table.concat(available, ", ") or ""
        {_bail_lua(f'"ERR:IMPROVEMENT_NOT_FOUND|{improvement_name} not in game database" .. hint')}
    end
end
local plot = Map.GetPlot(unit:GetX(), unit:GetY())
if plot:GetOwner() ~= me then {_bail_lua('"ERR:NOT_YOUR_TERRITORY|Tile at " .. unit:GetX() .. "," .. unit:GetY() .. " is not in your territory"')} end
local params = {{}}
params[UnitOperationTypes.PARAM_X] = unit:GetX()
params[UnitOperationTypes.PARAM_Y] = unit:GetY()
params[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = imp.Hash
if plot:IsImprovementPillaged() then
    local repairHash = GameInfo.UnitOperations["UNITOPERATION_REPAIR"] and GameInfo.UnitOperations["UNITOPERATION_REPAIR"].Hash
    if repairHash then
        local rParams = {{}}
        rParams[UnitOperationTypes.PARAM_X] = unit:GetX()
        rParams[UnitOperationTypes.PARAM_Y] = unit:GetY()
        -- Include improvement type — REPAIR may need to know WHICH improvement to restore
        local impType = plot:GetImprovementType()
        if impType >= 0 then
            local impRow = GameInfo.Improvements[impType]
            if impRow then rParams[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = impRow.Hash end
        end
        local canRepair = UnitManager.CanStartOperation(unit, repairHash, nil, rParams)
        if canRepair then
            UnitManager.RequestOperation(unit, repairHash, rParams)
            print("OK:REPAIRING|{improvement_name}|" .. unit:GetX() .. "," .. unit:GetY())
            print("{SENTINEL}"); return
        else
            -- CanStartOperation is unreliable (stale InGame state) — attempt anyway
            pcall(function() UnitManager.RequestOperation(unit, repairHash, rParams) end)
            -- Check if it worked by re-reading pillage state next frame
            print("WARN:REPAIR_ATTEMPTED|CanStartOperation=false but RequestOperation sent. Verify next turn.")
            print("{SENTINEL}"); return
        end
    end
end
if unit:GetMovesRemaining() <= 0 then
    print("ERR:CANNOT_IMPROVE|Builder has no moves remaining this turn")
    print("{SENTINEL}"); return
end
local canBuild, opResult = UnitManager.CanStartOperation(unit, UnitOperationTypes.BUILD_IMPROVEMENT, nil, params, true)
if not canBuild then
    local reasons = {{}}
    if opResult and opResult.FailureReasons then
        for _, r in ipairs(opResult.FailureReasons) do
            table.insert(reasons, tostring(r))
        end
    end
    local reasonStr = #reasons > 0 and table.concat(reasons, "; ") or "unknown reason"
    -- Add diagnostic context
    local diag = {{}}
    local charges = unit:GetBuildCharges()
    if charges <= 0 then
        table.insert(diag, "builder has 0 charges (will be consumed)")
    end
    local existImp = plot:GetImprovementType()
    if existImp >= 0 then
        local eiRow = GameInfo.Improvements[existImp]
        table.insert(diag, "tile already has " .. (eiRow and eiRow.ImprovementType or "improvement"))
    end
    local fType = plot:GetFeatureType()
    if fType >= 0 then
        local fInfo = GameInfo.Features[fType]
        local fName = fInfo and fInfo.FeatureType or "UNKNOWN"
        table.insert(diag, "tile has " .. fName .. " (use remove_feature first)")
    end
    -- List what CAN be built here
    local alts = {{}}
    for altImp in GameInfo.Improvements() do
        if altImp.Buildable and not altImp.TraitType then
            local aParams = {{}}
            aParams[UnitOperationTypes.PARAM_X] = unit:GetX()
            aParams[UnitOperationTypes.PARAM_Y] = unit:GetY()
            aParams[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = altImp.Hash
            local ok3, canAlt = pcall(function()
                return UnitManager.CanStartOperation(unit, UnitOperationTypes.BUILD_IMPROVEMENT, nil, aParams)
            end)
            if ok3 and canAlt then table.insert(alts, altImp.ImprovementType) end
        end
    end
    if #alts > 0 then
        table.insert(diag, "can build here: " .. table.concat(alts, ", "))
    else
        table.insert(diag, "no improvements can be built on this tile")
    end
    local diagStr = #diag > 0 and ". " .. table.concat(diag, ". ") or ""
    print("ERR:CANNOT_IMPROVE|" .. reasonStr .. diagStr .. ". Builder at " .. unit:GetX() .. "," .. unit:GetY())
    print("{SENTINEL}"); return
end
UnitManager.RequestOperation(unit, UnitOperationTypes.BUILD_IMPROVEMENT, params)
print("OK:IMPROVING|{improvement_name}|" .. unit:GetX() .. "," .. unit:GetY())
print("{SENTINEL}")
"""


def build_remove_feature(unit_index: int) -> str:
    """Remove (chop/harvest) a feature from the tile the builder is standing on.

    Uses UNITOPERATION_REMOVE_FEATURE — works on forest, jungle, marsh.
    The game auto-detects which feature is present; no feature param needed.
    """
    return f"""
{_lua_get_unit(unit_index)}
if unit:GetMovesRemaining() <= 0 then
    {_bail("ERR:NO_MOVES|Builder has no moves remaining this turn")}
end
local plot = Map.GetPlot(unit:GetX(), unit:GetY())
local fType = plot:GetFeatureType()
if fType < 0 then
    {_bail_lua('"ERR:NO_FEATURE|No feature on tile (" .. unit:GetX() .. "," .. unit:GetY() .. ") to remove"')}
end
local fInfo = GameInfo.Features[fType]
local fName = fInfo and fInfo.FeatureType or "UNKNOWN"
local opRow = GameInfo.UnitOperations["UNITOPERATION_REMOVE_FEATURE"]
if not opRow then
    {_bail("ERR:OP_NOT_FOUND|UNITOPERATION_REMOVE_FEATURE not available")}
end
local params = {{}}
params[UnitOperationTypes.PARAM_X] = unit:GetX()
params[UnitOperationTypes.PARAM_Y] = unit:GetY()
local canStart = UnitManager.CanStartOperation(unit, opRow.Hash, nil, params, true)
if not canStart then
    {_bail_lua('"ERR:CANNOT_REMOVE|Cannot remove " .. fName .. " at (" .. unit:GetX() .. "," .. unit:GetY() .. ")"')}
end
UnitManager.RequestOperation(unit, opRow.Hash, params)
print("OK:REMOVING_FEATURE|" .. fName .. " at " .. unit:GetX() .. "," .. unit:GetY())
print("{SENTINEL}")
"""


def build_repair_improvement(unit_index: int) -> str:
    """Repair a pillaged improvement at the builder's current tile (InGame context).

    Auto-detects the pillaged improvement — no improvement name needed.
    """
    return f"""
{_lua_get_unit(unit_index)}
local ux, uy = unit:GetX(), unit:GetY()
if unit:GetMovesRemaining() <= 0 then
    {_bail("ERR:NO_MOVES|Builder has no moves remaining this turn")}
end
local plot = Map.GetPlot(ux, uy)
if not plot then {_bail("ERR:NO_PLOT|Invalid plot")} end
local impType = plot:GetImprovementType()
if impType < 0 then
    {_bail_lua('"ERR:NO_IMPROVEMENT|No improvement on tile (" .. ux .. "," .. uy .. ") to repair"')}
end
local okPil, isPillaged = pcall(function() return plot:IsImprovementPillaged() end)
if not okPil or not isPillaged then
    local impInfo = GameInfo.Improvements[impType]
    local impName = impInfo and impInfo.ImprovementType or "UNKNOWN"
    {_bail_lua('"ERR:NOT_PILLAGED|" .. impName .. " at (" .. ux .. "," .. uy .. ") is not pillaged"')}
end
local impInfo = GameInfo.Improvements[impType]
local impName = impInfo and impInfo.ImprovementType or "UNKNOWN"
local repairOp = GameInfo.UnitOperations["UNITOPERATION_REPAIR"]
if not repairOp then {_bail("ERR:OP_NOT_FOUND|UNITOPERATION_REPAIR not available")} end
local rParams = {{}}
rParams[UnitOperationTypes.PARAM_X] = ux
rParams[UnitOperationTypes.PARAM_Y] = uy
if impInfo then rParams[UnitOperationTypes.PARAM_IMPROVEMENT_TYPE] = impInfo.Hash end
local canRepair = UnitManager.CanStartOperation(unit, repairOp.Hash, nil, rParams)
if canRepair then
    UnitManager.RequestOperation(unit, repairOp.Hash, rParams)
    print("OK:REPAIRING|" .. impName .. " at (" .. ux .. "," .. uy .. ")")
else
    pcall(function() UnitManager.RequestOperation(unit, repairOp.Hash, rParams) end)
    print("WARN:REPAIR_ATTEMPTED|CanStartOperation=false but RequestOperation sent for " .. impName .. " at (" .. ux .. "," .. uy .. "). Verify next turn.")
end
print("{SENTINEL}")
"""


def build_remove_improvement(unit_index: int) -> str:
    """Remove (demolish) an intact improvement from the builder's current tile.

    Uses UNITOPERATION_REMOVE_IMPROVEMENT. The game auto-detects which
    improvement is present; no improvement param needed. Costs one builder charge.
    """
    return f"""
{_lua_get_unit(unit_index)}
local ux, uy = unit:GetX(), unit:GetY()
if unit:GetMovesRemaining() <= 0 then
    {_bail("ERR:NO_MOVES|Builder has no moves remaining this turn")}
end
local plot = Map.GetPlot(ux, uy)
if not plot then {_bail("ERR:NO_PLOT|Invalid plot")} end
local impType = plot:GetImprovementType()
if impType < 0 then
    {_bail_lua('"ERR:NO_IMPROVEMENT|No improvement on tile (" .. ux .. "," .. uy .. ") to remove"')}
end
local impInfo = GameInfo.Improvements[impType]
local impName = impInfo and impInfo.ImprovementType or "UNKNOWN"
local opRow = GameInfo.UnitOperations["UNITOPERATION_REMOVE_IMPROVEMENT"]
if not opRow then
    {_bail("ERR:OP_NOT_FOUND|UNITOPERATION_REMOVE_IMPROVEMENT not available in this game version")}
end
local params = {{}}
params[UnitOperationTypes.PARAM_X] = ux
params[UnitOperationTypes.PARAM_Y] = uy
local canStart = UnitManager.CanStartOperation(unit, opRow.Hash, nil, params, true)
if not canStart then
    {_bail_lua('"ERR:CANNOT_REMOVE|Cannot remove " .. impName .. " at (" .. ux .. "," .. uy .. "). Builder must be on the tile with moves and charges."')}
end
UnitManager.RequestOperation(unit, opRow.Hash, params)
print("OK:REMOVING_IMPROVEMENT|" .. impName .. " at (" .. ux .. "," .. uy .. ")")
print("{SENTINEL}")
"""


# UNITCOMMAND_PROJECT_PRODUCTION hash; UnitPanel.lua uses the command row hash
# as the UnitCommandTypes value.
_LUA_PROJECT_CMD = (
    "local cmdHash = UnitCommandTypes.PROJECT_PRODUCTION or "
    '(GameInfo.UnitCommands["UNITCOMMAND_PROJECT_PRODUCTION"] or {}).Hash'
)


def build_project_production(unit_index: int) -> str:
    """InGame: spend the builder's charges on the project of the district's city.

    Royal Society dump (LOC_BUILDING_GOV_SCIENCE_DESCRIPTION: all charges,
    once per turn per city): the builder stands on a district whose city is
    building a project. CanStartCommand(u, cmd, nil, true) / RequestCommand(u,
    cmd) as in UnitPanel.lua. Prints OK:SENT|city_id|city|project|progress|
    cost|charges; the caller reads the result back.
    """
    return f"""
{_lua_get_unit(unit_index)}
{_LUA_PROJECT_CMD}
if cmdHash == nil then {_bail(UNSUPPORTED_PREFIX + "Builder project production (Royal Society) is not in this ruleset")} end
{_LUA_ROYAL_SOCIETY}
local civmcpRS = civmcpRoyalSociety(me)
if civmcpRS == false then {_bail("ERR:NO_ROYAL_SOCIETY|Builder project production needs the Royal Society (BUILDING_GOV_SCIENCE) in the Government Plaza")} end
if civmcpRS == nil then {_bail("ERR:ROYAL_SOCIETY_UNKNOWN|Could not confirm we have the Royal Society (BUILDING_GOV_SCIENCE); not dumping")} end
local ux, uy = unit:GetX(), unit:GetY()
local charges = unit:GetBuildCharges()
if charges <= 0 then {_bail("ERR:NO_CHARGES|Unit has no build charges")} end
if unit:GetMovesRemaining() <= 0 then {_bail("ERR:NO_MOVES|Builder has no moves remaining this turn")} end
local plot = Map.GetPlot(ux, uy)
local distType = plot and plot:GetDistrictType() or -1
if distType < 0 then
    {_bail_lua('"ERR:NOT_ON_DISTRICT|Builder at (" .. ux .. "," .. uy .. ") is not on a district tile; move it onto a district of the city building the project"')}
end
local city = nil
for _, c in Players[me]:GetCities():Members() do
    for _, d in c:GetDistricts():Members() do
        if d:GetX() == ux and d:GetY() == uy then city = c; break end
    end
    if city then break end
end
if city == nil then {_bail_lua('"ERR:NOT_OUR_DISTRICT|The district at (" .. ux .. "," .. uy .. ") is not one of our cities"')} end
local cname = Locale.Lookup(city:GetName()):gsub("|", "/")
local bq = city:GetBuildQueue()
local row, hash = nil, 0
pcall(function()
    hash = bq:GetCurrentProductionTypeHash()
    if hash and hash ~= 0 then row = GameInfo.Projects[hash] end
end)
if row == nil then
    {_bail_lua('"ERR:NO_PROJECT|" .. cname .. " is not building a project; queue one first"')}
end
local prog = math.floor(bq:GetProjectProgress(row.Index) or 0)
local cost = math.floor(bq:GetProjectCost(row.Index) or 0)
local can, res = UnitManager.CanStartCommand(unit, cmdHash, nil, true)
if not can then
    local reasons = {{}}
    if type(res) == "table" then
        for _, v in pairs(res) do
            if type(v) == "table" then
                for _, m in pairs(v) do
                    if type(m) == "string" and m ~= "" then reasons[#reasons + 1] = Locale.Lookup(m) end
                end
            elseif type(v) == "string" and v ~= "" then
                reasons[#reasons + 1] = Locale.Lookup(v)
            end
        end
    end
    local why = #reasons > 0 and table.concat(reasons, "; ") or "the game refused it"
    {_bail_lua('"ERR:CANNOT_DUMP|" .. why .. ". " .. cname .. " is building " .. row.ProjectType .. " (" .. prog .. "/" .. cost .. "). Most likely a builder already dumped its charges in " .. cname .. " this turn (once per city per turn)"')}
end
UnitManager.RequestCommand(unit, cmdHash)
print("OK:SENT|" .. city:GetID() .. "|" .. cname .. "|" .. row.ProjectType .. "|" .. prog .. "|" .. cost .. "|" .. charges .. "|" .. row.Index .. "|" .. hash)
print("{SENTINEL}")
"""


def build_project_production_readback(
    unit_index: int, city_id: int, project_index: int, project_hash: int
) -> str:
    """InGame: NOW|progress|cost|still_current|charges for the pinned project.

    Progress is read by project index even if it left the head of the queue;
    still_current is 1 when the city still builds that hash. progress is -1
    when the queue is unreadable; charges is -1 when the unit is gone (all
    charges spent).
    """
    return f"""
local me = Game.GetLocalPlayer()
local city = CityManager.GetCity(me, {int(city_id)} % 65536)
local prog, cost, cur = -1, -1, 0
if city then
    local ok = pcall(function()
        local bq = city:GetBuildQueue()
        prog = math.floor(bq:GetProjectProgress({int(project_index)}) or 0)
        cost = math.floor(bq:GetProjectCost({int(project_index)}) or 0)
        if bq:GetCurrentProductionTypeHash() == {int(project_hash)} then cur = 1 end
    end)
    if not ok then prog, cost, cur = -1, -1, 0 end
end
local unit = UnitManager.GetUnit(me, {int(unit_index)})
local charges = unit and unit:GetBuildCharges() or -1
print("NOW|" .. prog .. "|" .. cost .. "|" .. cur .. "|" .. charges)
print("{SENTINEL}")
"""


def parse_project_production_sent(text: str) -> dict | None:
    """'SENT|cid|city|project|prog|cost|charges|index|hash' -> dict, None if malformed."""
    p = text.split("|")
    if len(p) < 9 or p[0] != "SENT":
        return None
    try:
        return {
            "city_id": int(p[1]),
            "city": p[2],
            "project": p[3],
            "progress": int(p[4]),
            "cost": int(p[5]),
            "charges": int(p[6]),
            "index": int(p[7]),
            "hash": int(p[8]),
        }
    except ValueError:
        return None


def parse_project_production_now(lines: list[str]) -> dict | None:
    for line in lines:
        p = line.split("|")
        if p[0] == "NOW" and len(p) >= 5:
            try:
                return {
                    "progress": int(p[1]),
                    "cost": int(p[2]),
                    "current": p[3] == "1",
                    "charges": int(p[4]),
                }
            except ValueError:
                return None
    return None


# Collects localized failure reasons from a CanStartCommand/Operation result table.
_LUA_REASONS = """
local function civmcpReasons(res)
    local out = {}
    if type(res) == "table" then
        for _, v in pairs(res) do
            if type(v) == "table" then
                for _, m in pairs(v) do
                    if type(m) == "string" and m ~= "" then out[#out + 1] = Locale.Lookup(m) end
                end
            elseif type(v) == "string" and v ~= "" then
                out[#out + 1] = Locale.Lookup(v)
            end
        end
    end
    return (table.concat(out, "; "):gsub("|", "/"))
end
"""

# unit_action action -> army (True) or corps (False)
FORMATIONS = {"form_corps": False, "form_army": True}


def build_form_formation(
    unit_index: int,
    army: bool,
    target_x: int | None = None,
    target_y: int | None = None,
    target_unit_id: int | None = None,
) -> str:
    """InGame: merge a unit into this one as a corps or army.

    Same calls as WorldInput.lua FormCorps/FormArmy: params PARAM_UNIT_PLAYER
    and PARAM_UNIT_ID, UnitManager.CanStartCommand(unit, FORM_CORPS|FORM_ARMY,
    params, true), then RequestCommand. Candidates are our other units on
    (target_x, target_y) (Units.GetUnitsInPlotLayerID) or the one unit given.
    On refusal prints the game's reasons and the legal partners from
    UnitManager.GetCommandTargets(unit, cmd)[UnitCommandResults.UNITS].
    Prints OK:SENT|partner_id|partner_name|formation before.
    """
    kind = "ARMY" if army else "CORPS"
    if target_unit_id is not None:
        pick = f"""
local t = UnitManager.GetUnit(me, {lua_int(target_unit_id, "target_unit_id")} % 65536)
if t == nil then {_bail("ERR:TARGET_NOT_FOUND|No unit of ours with that id")} end
cands[1] = t
"""
    elif target_x is not None and target_y is not None:
        tx, ty = lua_int(target_x, "target_x"), lua_int(target_y, "target_y")
        pick = f"""
for _, t in ipairs(Units.GetUnitsInPlotLayerID({tx}, {ty}, MapLayers.ANY)) do
    if t:GetOwner() == me and t:GetID() ~= unit:GetID() then cands[#cands + 1] = t end
end
if #cands == 0 then {_bail(f"ERR:NO_TARGET|No other unit of ours at ({tx},{ty})")} end
"""
    else:
        raise ValueError("form_corps/form_army need target_x/target_y or target_unit_id")
    return f"""
{_lua_get_unit(unit_index)}
{_LUA_REASONS}
local cmd = UnitCommandTypes.FORM_{kind}
if cmd == nil then {_bail(UNSUPPORTED_PREFIX + f"Forming a {kind.lower()} is not in this ruleset")} end
local cands = {{}}
{pick}
local why = {{}}
for _, t in ipairs(cands) do
    local p = {{}}
    p[UnitCommandTypes.PARAM_UNIT_PLAYER] = t:GetOwner()
    p[UnitCommandTypes.PARAM_UNIT_ID] = t:GetID()
    local ok, res = UnitManager.CanStartCommand(unit, cmd, p, true)
    if ok then
        local nm = Locale.Lookup(t:GetName()):gsub("|", "/")
        local before = unit:GetMilitaryFormation()
        UnitManager.RequestCommand(unit, cmd, p)
        print("OK:SENT|" .. t:GetID() .. "|" .. nm .. "|" .. before)
        print("{SENTINEL}")
        return
    end
    local r = civmcpReasons(res)
    why[#why + 1] = Locale.Lookup(t:GetName()) .. ": " .. (r ~= "" and r or "the game refused it")
end
local legal = {{}}
pcall(function()
    local tr = UnitManager.GetCommandTargets(unit, cmd)
    for _, c in ipairs((tr and tr[UnitCommandResults.UNITS]) or {{}}) do
        local u2 = Players[me]:GetUnits():FindID(c.id)
        if u2 then legal[#legal + 1] = Locale.Lookup(u2:GetName()) .. " #" .. u2:GetID() .. " (" .. u2:GetX() .. "," .. u2:GetY() .. ")" end
    end
end)
local tail = #legal > 0 and (" Legal partners: " .. table.concat(legal, ", ")) or " No legal partners right now (same unit type, same formation level, adjacent, needs the civic)."
local body = (table.concat(why, "; ") .. "." .. tail):gsub("[|\\n]", " ")
print("ERR:CANNOT_FORM|" .. body)
print("{SENTINEL}")
"""


def build_formation_readback(unit_index: int) -> str:
    """InGame: FORMATION|now|corps|army (GetMilitaryFormation, as in WorldTracker.lua)."""
    return f"""
local me = Game.GetLocalPlayer()
local unit = UnitManager.GetUnit(me, {int(unit_index)})
local now = unit and unit:GetMilitaryFormation() or -1
print("FORMATION|" .. now .. "|" .. tostring(MilitaryFormationTypes.CORPS_FORMATION) .. "|" .. tostring(MilitaryFormationTypes.ARMY_FORMATION))
print("{SENTINEL}")
"""


def parse_formation_readback(lines: list[str]) -> dict | None:
    for line in lines:
        p = line.split("|")
        if p[0] == "FORMATION" and len(p) >= 4:
            try:
                return {"now": int(p[1]), "corps": int(p[2]), "army": int(p[3])}
            except ValueError:
                return None
    return None


def build_build_route(unit_index: int) -> str:
    """Build a route (road/railroad) on the Military Engineer's current tile.

    Uses UNITOPERATION_BUILD_ROUTE — after Steam Power tech this builds
    railroads (route type 4).  Does NOT consume charges.  Costs 1 Iron +
    1 Coal per railroad tile from the player's stockpile.
    """
    return f"""
{_lua_get_unit(unit_index)}
if unit:GetMovesRemaining() <= 0 then
    {_bail("ERR:NO_MOVES|Military Engineer has no moves remaining this turn")}
end
local x, y = unit:GetX(), unit:GetY()
local plot = Map.GetPlot(x, y)
if not plot or plot:GetOwner() ~= me then
    {_bail_lua('"ERR:NOT_YOUR_TERRITORY|Tile (" .. x .. "," .. y .. ") is not in your territory"')}
end
local opRow = GameInfo.UnitOperations["UNITOPERATION_BUILD_ROUTE"]
if not opRow then
    {_bail("ERR:OP_NOT_FOUND|UNITOPERATION_BUILD_ROUTE not in game database")}
end
local params = {{}}
params[UnitOperationTypes.PARAM_X] = x
params[UnitOperationTypes.PARAM_Y] = y
local canStart = UnitManager.CanStartOperation(unit, opRow.Hash, nil, params, true)
if not canStart then
    local rt = plot:GetRouteType()
    local reason = "unknown reason"
    if rt == 4 then reason = "tile already has a railroad"
    elseif plot:IsCity() then reason = "cannot build on city center"
    end
    {_bail_lua('"ERR:CANNOT_BUILD_ROUTE|" .. reason .. " at (" .. x .. "," .. y .. ")"')}
end
UnitManager.RequestOperation(unit, opRow.Hash, params)
-- Read back route type (may be stale same-frame, but try)
local newRoute = plot:GetRouteType()
local routeName = "ROUTE"
if newRoute == 4 then routeName = "RAILROAD"
elseif newRoute >= 0 then routeName = "ROAD"
end
print("OK:BUILT_" .. routeName .. "|" .. x .. "," .. y)
print("{SENTINEL}")
"""


def parse_units_response(lines: list[str]) -> list[UnitInfo]:
    units = []
    for line in lines:
        parts = line.split("|")
        if len(parts) < 7:
            continue
        x_str, y_str = parts[4].split(",")
        moves_cur, moves_max = parts[5].split("/")
        hp_cur, hp_max = parts[6].split("/")
        cs = int(parts[7]) if len(parts) > 7 else 0
        rs = int(parts[8]) if len(parts) > 8 else 0
        charges = int(parts[9]) if len(parts) > 9 else 0
        targets_raw = parts[10] if len(parts) > 10 else ""
        targets = [t for t in targets_raw.split(";") if t] if targets_raw else []
        needs_promo = parts[11] == "1" if len(parts) > 11 else False
        can_upgrade = parts[12] == "1" if len(parts) > 12 else False
        upgrade_target = parts[13] if len(parts) > 13 else ""
        upgrade_cost = int(parts[14]) if len(parts) > 14 and parts[14].isdigit() else 0
        valid_imps_raw = parts[15] if len(parts) > 15 else ""
        valid_imps = (
            [v for v in valid_imps_raw.split(";") if v] if valid_imps_raw else []
        )
        religion = parts[16] if len(parts) > 16 else ""
        formation = parts[17] if len(parts) > 17 else ""
        units.append(
            UnitInfo(
                unit_id=int(parts[0]),
                unit_index=int(parts[1]),
                name=parts[2],
                unit_type=parts[3],
                x=int(x_str),
                y=int(y_str),
                moves_remaining=float(moves_cur),
                max_moves=float(moves_max),
                health=int(hp_cur),
                max_health=int(hp_max),
                combat_strength=cs,
                ranged_strength=rs,
                build_charges=charges,
                targets=targets,
                needs_promotion=needs_promo,
                can_upgrade=can_upgrade,
                upgrade_target=upgrade_target,
                upgrade_cost=upgrade_cost,
                valid_improvements=valid_imps,
                religion=religion,
                formation=formation,
            )
        )
    return units


def parse_threat_scan_response(lines: list[str]) -> list[ThreatInfo]:
    threats: list[ThreatInfo] = []
    for line in lines:
        if not line.startswith("THREAT|"):
            continue
        parts = line.split("|")
        # Format: THREAT|owner_id|owner_name|unit_type|x,y|hp/max|CS:n|RS:n|dist:n|cs:0/1|uid:N
        if len(parts) >= 9:
            x_str, y_str = parts[4].split(",")
            hp_str, max_str = parts[5].split("/")
            cs = int(parts[6].replace("CS:", "")) if parts[6].startswith("CS:") else 0
            rs = int(parts[7].replace("RS:", "")) if parts[7].startswith("RS:") else 0
            dist = (
                int(parts[8].replace("dist:", ""))
                if parts[8].startswith("dist:")
                else 0
            )
            uid = 0
            if len(parts) > 10 and parts[10].startswith("uid:"):
                uid = int(parts[10][4:])
            threats.append(
                ThreatInfo(
                    unit_type=parts[3],
                    x=int(x_str),
                    y=int(y_str),
                    hp=int(hp_str),
                    max_hp=int(max_str),
                    combat_strength=cs,
                    ranged_strength=rs,
                    distance=dist,
                    owner_id=int(parts[1]),
                    owner_name=parts[2],
                    is_city_state=len(parts) > 9
                    and parts[9].startswith("cs:")
                    and parts[9][3:] == "1",
                    unit_id=uid,
                )
            )
        elif len(parts) >= 7:
            # Legacy format fallback: THREAT|unit_type|x,y|hp/max|CS:n|RS:n|dist:n
            x_str, y_str = parts[2].split(",")
            hp_str, max_str = parts[3].split("/")
            cs = int(parts[4].replace("CS:", "")) if parts[4].startswith("CS:") else 0
            rs = int(parts[5].replace("RS:", "")) if parts[5].startswith("RS:") else 0
            dist = (
                int(parts[6].replace("dist:", ""))
                if parts[6].startswith("dist:")
                else 0
            )
            threats.append(
                ThreatInfo(
                    unit_type=parts[1],
                    x=int(x_str),
                    y=int(y_str),
                    hp=int(hp_str),
                    max_hp=int(max_str),
                    combat_strength=cs,
                    ranged_strength=rs,
                    distance=dist,
                )
            )
    return threats


def build_fog_neighbor_query(positions: list[tuple[int, int]]) -> str:
    """GameCore: for each position, report which adjacent tiles are in fog."""
    checks = "\n".join(f"check({x},{y})" for x, y in positions)
    return f"""
local me = Game.GetLocalPlayer()
local pVis = PlayersVisibility[me]
local dirNames = {{"NE","E","SE","SW","W","NW"}}
function check(cx, cy)
    local plot = Map.GetPlot(cx, cy)
    if not plot then return end
    local fog = {{}}
    for i = 0, 5 do
        local adj = Map.GetAdjacentPlot(cx, cy, i)
        if adj and not pVis:IsVisible(adj:GetX(), adj:GetY()) then
            table.insert(fog, dirNames[i+1])
        end
    end
    if #fog > 0 then
        print("FOG|" .. cx .. "," .. cy .. "|" .. table.concat(fog, ","))
    end
end
{checks}
print("{SENTINEL}")
"""


def parse_fog_neighbor_response(
    lines: list[str],
) -> dict[tuple[int, int], list[str]]:
    """Parse FOG|x,y|dir1,dir2,... lines into {(x,y): [directions]}."""
    result: dict[tuple[int, int], list[str]] = {}
    for line in lines:
        if not line.startswith("FOG|"):
            continue
        parts = line.split("|")
        x_str, y_str = parts[1].split(",")
        result[(int(x_str), int(y_str))] = parts[2].split(",")
    return result


def diff_threats(
    before: list[ThreatInfo], after: list[ThreatInfo]
) -> tuple[list[ThreatInfo], list[ThreatInfo], list[ThreatInfo]]:
    """Compare threat snapshots: (disappeared, new, moved).

    Match by unit_id when available, otherwise by (owner_id, unit_type, x, y).
    """
    after_by_uid: dict[int, ThreatInfo] = {}
    after_by_key: dict[tuple, ThreatInfo] = {}
    after_matched: set[int] = set()

    for i, t in enumerate(after):
        if t.unit_id:
            after_by_uid[t.unit_id] = t
        after_by_key[(t.owner_id, t.unit_type, t.x, t.y)] = t

    disappeared: list[ThreatInfo] = []
    moved: list[ThreatInfo] = []

    for bt in before:
        at = None
        if bt.unit_id and bt.unit_id in after_by_uid:
            at = after_by_uid[bt.unit_id]
        elif (bt.owner_id, bt.unit_type, bt.x, bt.y) in after_by_key:
            at = after_by_key[(bt.owner_id, bt.unit_type, bt.x, bt.y)]

        if at is None:
            disappeared.append(bt)
        else:
            idx = after.index(at)
            after_matched.add(idx)
            if at.x != bt.x or at.y != bt.y:
                moved.append(at)

    new_threats = [t for i, t in enumerate(after) if i not in after_matched]
    return disappeared, new_threats, moved


UNIT_CLASS_TAGS = {
    "PROMOTION_CLASS_LIGHT_CAVALRY": "cavalry",
    "PROMOTION_CLASS_HEAVY_CAVALRY": "cavalry",
    "PROMOTION_CLASS_ANTI_CAVALRY": "anti_cavalry",
}


def build_unit_class_query() -> str:
    """InGame: UCLASS|unit_type|tag for cavalry, anti-cavalry and build-charge unit types.

    Tag is the PromotionClass for cavalry/anti-cavalry, or BUILDER for any unit
    type whose Units row has BuildCharges > 0.
    """
    return """
for row in GameInfo.Units() do
    local pc = row.PromotionClass
    if pc == "PROMOTION_CLASS_LIGHT_CAVALRY" or pc == "PROMOTION_CLASS_HEAVY_CAVALRY"
        or pc == "PROMOTION_CLASS_ANTI_CAVALRY" then
        print("UCLASS|" .. row.UnitType .. "|" .. pc)
    end
    if (row.BuildCharges or 0) > 0 then print("UCLASS|" .. row.UnitType .. "|BUILDER") end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def parse_unit_classes(lines: list[str]) -> dict[str, list[str]]:
    """UCLASS lines -> {"cavalry": [...], "anti_cavalry": [...], "builder": [...]}."""
    out: dict[str, set[str]] = {"cavalry": set(), "anti_cavalry": set(), "builder": set()}
    for line in lines:
        p = line.strip().split("|")
        if len(p) != 3 or p[0] != "UCLASS":
            continue
        tag = "builder" if p[2] == "BUILDER" else UNIT_CLASS_TAGS.get(p[2])
        if tag:
            out[tag].add(p[1])
    return {k: sorted(v) for k, v in out.items()}


def build_pathing_estimate_query(unit_index: int, target_x: int, target_y: int) -> str:
    """InGame context: estimate turns for a unit to reach a destination.

    Uses UnitManager.GetMoveToPath for the full path and
    UnitManager.GetReachableMovement for this-turn reachable tiles.
    """
    return f"""
{_lua_get_unit(unit_index)}
-- Guard: GetMoveToPath returns degenerate paths for units with 0 moves
if unit:GetMovesRemaining() <= 0 then
    print("PATH|-2|0|0")
    print("WAYPOINTS|")
    print("{SENTINEL}")
    return
end
local targetPlot = Map.GetPlot({target_x}, {target_y})
if not targetPlot then {_bail(f"ERR:INVALID_TARGET|Target ({target_x},{target_y}) is out of bounds")} end
local path = UnitManager.GetMoveToPath(unit, targetPlot:GetIndex())
if not path or #path == 0 then
    print("PATH|-1|0|0")
    print("WAYPOINTS|")
    print("{SENTINEL}")
    return
end
-- Validate path reaches destination (GetMoveToPath returns garbage for unreachable targets)
local lastPlot = Map.GetPlotByIndex(path[#path])
if lastPlot:GetX() ~= {target_x} or lastPlot:GetY() ~= {target_y} then
    print("PATH|-1|" .. #path .. "|0")
    print("WAYPOINTS|")
    print("{SENTINEL}")
    return
end
local reach = UnitManager.GetReachableMovement(unit)
local reachSet = {{}}
if reach then
    for _, pIdx in ipairs(reach) do reachSet[pIdx] = true end
end
-- Count how many path tiles are reachable this turn
local reachCount = 0
for _, pIdx in ipairs(path) do
    if reachSet[pIdx] then reachCount = reachCount + 1 end
end
local totalTiles = #path
local tilesPerTurn = math.max(reachCount, 1)
local turnsNeeded
if reachCount >= totalTiles then
    turnsNeeded = 0
else
    turnsNeeded = math.ceil((totalTiles - reachCount) / tilesPerTurn)
end
print("PATH|" .. turnsNeeded .. "|" .. totalTiles .. "|" .. reachCount)
-- Emit waypoints for context (first tile, last reachable, destination)
local waypoints = {{}}
for i, pIdx in ipairs(path) do
    local plot = Map.GetPlotByIndex(pIdx)
    waypoints[#waypoints + 1] = "(" .. plot:GetX() .. "," .. plot:GetY() .. ")"
end
print("WAYPOINTS|" .. table.concat(waypoints, ";"))
print("{SENTINEL}")
"""


def build_pathing_estimates_query(pairs: list[tuple[int, int, int]]) -> str:
    """InGame: turn estimates for many (unit_index, x, y) pairs in one call.

    Same method as build_pathing_estimate_query (get_pathing_estimate):
    UnitManager.GetMoveToPath (PiratesScenario_StartScript.lua:1149) and
    GetReachableMovement (WorldView/SelectedUnit.lua:53), with reachable tiles
    read once per unit. PEST|unit_index|x|y|turns per pair (-2 no moves, -1 unreachable
    or unknown unit), then PESTEND|count.
    """
    rows = ", ".join(
        f"{{{lua_int(u, 'unit_index')}, {lua_int(x, 'x')}, {lua_int(y, 'y')}}}" for u, x, y in pairs
    )
    return f"""
local me = Game.GetLocalPlayer()
local pairs_ = {{{rows}}}
local reachBy = {{}}
local n = 0
for _, pr in ipairs(pairs_) do
    local idx, tx, ty = pr[1], pr[2], pr[3]
    local turns = -1
    local unit = UnitManager.GetUnit(me, idx)
    local plot = Map.GetPlot(tx, ty)
    if unit ~= nil and plot ~= nil then
        if unit:GetMovesRemaining() <= 0 then
            turns = -2
        else
            local path = UnitManager.GetMoveToPath(unit, plot:GetIndex())
            if path and #path > 0 then
                local last = Map.GetPlotByIndex(path[#path])
                if last:GetX() == tx and last:GetY() == ty then
                    local rs = reachBy[idx]
                    if rs == nil then
                        rs = {{}}
                        for _, p in ipairs(UnitManager.GetReachableMovement(unit) or {{}}) do rs[p] = true end
                        reachBy[idx] = rs
                    end
                    local rc = 0
                    for _, p in ipairs(path) do if rs[p] then rc = rc + 1 end end
                    if rc >= #path then turns = 0 else turns = math.ceil((#path - rc) / math.max(rc, 1)) end
                end
            end
        end
    end
    print("PEST|" .. idx .. "|" .. tx .. "|" .. ty .. "|" .. turns)
    n = n + 1
end
print("PESTEND|" .. n)
print("{SENTINEL}")
"""


def parse_pathing_estimates(lines: list[str]) -> list[dict]:
    """[{unit_index, x, y, turns}]; ValueError unless PESTEND confirms every row."""
    rows: list[dict] = []
    end: int | None = None
    for line in lines:
        p = line.split("|")
        if p[0] == "PEST" and len(p) >= 5:
            rows.append(
                {"unit_index": int(p[1]), "x": int(p[2]), "y": int(p[3]), "turns": int(p[4])}
            )
        elif p[0] == "PESTEND" and len(p) >= 2:
            end = int(p[1])
    if end is None or end != len(rows):
        raise ValueError(f"pathing batch incomplete ({len(rows)} rows, end {end})")
    return rows


def build_unit_ids_query() -> str:
    """InGame: UID|unit_id for our units on the map (same filter as
    build_units_query), then UIDEND|count so a cut-off reply is detectable."""
    return f"""
local me = Game.GetLocalPlayer()
local n = 0
for _, u in Players[me]:GetUnits():Members() do
    if u:GetX() ~= -9999 then
        print("UID|" .. u:GetID())
        n = n + 1
    end
end
print("UIDEND|" .. n)
print("{SENTINEL}")
"""


def parse_unit_ids(lines: list[str]) -> list[int]:
    """Our unit ids; ValueError unless UIDEND confirms the full list."""
    ids: list[int] = []
    end: int | None = None
    for line in lines:
        p = line.split("|")
        if p[0] == "UID" and len(p) >= 2:
            ids.append(int(p[1]))
        elif p[0] == "UIDEND" and len(p) >= 2:
            end = int(p[1])
    if end is None or end != len(ids):
        raise ValueError(f"unit id list incomplete ({len(ids)} ids, end {end})")
    return ids


def parse_pathing_estimate(lines: list[str]) -> PathingEstimate:
    """Parse PATH| and WAYPOINTS| output."""
    est = PathingEstimate(turns=0, total_tiles=0, reachable_this_turn=0, waypoints=[])
    for line in lines:
        if line.startswith("PATH|"):
            parts = line.split("|")
            if len(parts) >= 4:
                est.turns = int(parts[1])
                est.total_tiles = int(parts[2])
                est.reachable_this_turn = int(parts[3])
        elif line.startswith("WAYPOINTS|"):
            est.waypoints = line.split("|", 1)[1].split(";")
    return est


# ── Post-move visibility ────────────────────────────────────────────────


def build_post_move_visibility_query(now_x: int, now_y: int, radius: int = 4) -> str:
    """GameCore: scan tiles around a position and return revealed tile data.

    Used after a unit move to compute newly-revealed tiles via Python-side diff.
    Radius 4 covers all standard sight ranges (2 for most units, 3 for scouts).
    Output: ``TILE|x,y|terrain|feature|resource:class|hills|camp|units|city``
    """
    return f"""
local cx, cy, r = {now_x}, {now_y}, {radius}
local me = Game.GetLocalPlayer()
local vis = PlayersVisibility[me]
local pTech = Players[me]:GetTechs()
{_LUA_RES_VISIBLE}
for dy = -r, r do
    for dx = -r, r do
        local x, y = cx + dx, cy + dy
        local plot = Map.GetPlot(x, y)
        if plot and vis:IsRevealed(plot:GetX(), plot:GetY()) then
            local terrain = GameInfo.Terrains[plot:GetTerrainType()].TerrainType
            local feature = "none"
            local fi = plot:GetFeatureType()
            if fi >= 0 then feature = GameInfo.Features[fi].FeatureType end
            local resource = "none"
            local ri = plot:GetResourceType()
            if ri >= 0 then
                local re = GameInfo.Resources[ri]
                if resVisible(re) then
                    resource = re.ResourceType .. ":" .. (re.ResourceClassType or "")
                end
            end
            local hills = plot:IsHills() and "1" or "0"
            local camp = "0"
            local ii = plot:GetImprovementType()
            if ii >= 0 then
                local iInfo = GameInfo.Improvements[ii]
                if iInfo and iInfo.ImprovementType == "IMPROVEMENT_BARBARIAN_CAMP" then
                    camp = "1"
                end
            end
            local units = "none"
            if vis:IsVisible(plot:GetX(), plot:GetY()) then
                local uParts = {{}}
                for pid = 0, 63 do
                    if pid ~= me and Players[pid] and Players[pid]:IsAlive() then
                        for _, u in Players[pid]:GetUnits():Members() do
                            if u:GetX() == x and u:GetY() == y then
                                local entry = GameInfo.Units[u:GetType()]
                                local nm = entry and entry.UnitType or "UNKNOWN"
                                local ownerLabel = "Barbarian"
                                if pid ~= 63 then
                                    local cfg = PlayerConfigurations[pid]
                                    if cfg then ownerLabel = Locale.Lookup(cfg:GetCivilizationShortDescription()) end
                                end
                                table.insert(uParts, ownerLabel .. " " .. nm:gsub("UNIT_", ""))
                            end
                        end
                    end
                end
                if #uParts > 0 then units = table.concat(uParts, ";") end
            end
            local cityName = "none"
            if plot:IsCity() then
                local cOwner = plot:GetOwner()
                if cOwner >= 0 and cOwner ~= me then
                    pcall(function()
                        for _, c in Players[cOwner]:GetCities():Members() do
                            if c:GetX() == x and c:GetY() == y then
                                cityName = Locale.Lookup(c:GetName())
                                break
                            end
                        end
                    end)
                end
            end
            print("TILE|" .. x .. "," .. y .. "|" .. terrain .. "|" .. feature .. "|" .. resource .. "|" .. hills .. "|" .. camp .. "|" .. units .. "|" .. cityName)
        end
    end
end
print("{SENTINEL}")
"""


def parse_post_move_visibility(
    lines: list[str],
) -> list[tuple[int, int, dict]]:
    """Parse TILE| lines from post-move visibility query.

    Returns (x, y, metadata) tuples where metadata contains terrain, feature,
    resource, resource_class, hills, camp, units, and city fields.
    """
    results: list[tuple[int, int, dict]] = []
    for line in lines:
        if not line.startswith("TILE|"):
            continue
        parts = line.split("|")
        if len(parts) < 9:
            continue
        xy = parts[1].split(",")
        x, y = int(xy[0]), int(xy[1])
        # Parse resource into name + class
        resource = None
        resource_class = None
        if parts[4] != "none":
            rp = parts[4].split(":", 1)
            resource = rp[0]
            if len(rp) > 1 and rp[1]:
                resource_class = rp[1].replace("RESOURCECLASS_", "").lower()
        meta = {
            "terrain": parts[2],
            "feature": None if parts[3] == "none" else parts[3],
            "resource": resource,
            "resource_class": resource_class,
            "hills": parts[5] == "1",
            "camp": parts[6] == "1",
            "units": None if parts[7] == "none" else parts[7].split(";"),
            "city": None if parts[8] == "none" else parts[8],
        }
        results.append((x, y, meta))
    return results


def build_builder_tasks_query() -> str:
    """InGame context: scans all owned tiles for improvement tasks and all idle builders.

    Outputs TASK| lines for tiles needing work and BUILDER| lines for builder units.
    Uses hardcoded resource mapping and terrain heuristics for improvement recommendations.
    Strategic tiles at their stockpile cap get no task. Also prints ALT| lines for the
    alternative improvements per resource; GameState runs the GameCore placement check
    (build_placement_check_query) over these tasks. Does NOT use CanStartOperation with
    remote tiles (corrupts engine state → crash). ImprovementBuilder is nil in InGame.
    National Park tiles are skipped. Tasks are labeled with the tile's owning
    city (GetPlotPurchaseCity). Flooded tiles (needs a Flood Barrier,
    improvements can't be built or repaired) get priority "flooded" and
    submerged ones (lost to the sea) "submerged"; neither gets a builder match.
    """
    return """
local me = Game.GetLocalPlayer()
local pCities = Players[me]:GetCities()
local pRes = Players[me]:GetResources()

-- Gather all builders with charges
local builders = {}
for _, u in Players[me]:GetUnits():Members() do
    local entry = GameInfo.Units[u:GetType()]
    if entry and entry.UnitType == "UNIT_BUILDER" and u:GetBuildCharges() > 0 then
        local bx, by = u:GetX(), u:GetY()
        if bx ~= -9999 then
            table.insert(builders, {id=u:GetID(), idx=u:GetID() % 65536, x=bx, y=by, charges=u:GetBuildCharges(), moves=u:GetMovesRemaining()})
        end
    end
end

-- Hardcoded resource -> improvement mapping (avoids GameInfo.Improvement_ValidResources()
-- iterator which can crash the game engine with EXCEPTION_ACCESS_VIOLATION)
local resImpMap = {
    -- Strategic
    RESOURCE_HORSES="IMPROVEMENT_PASTURE", RESOURCE_IRON="IMPROVEMENT_MINE",
    RESOURCE_NITER="IMPROVEMENT_MINE", RESOURCE_COAL="IMPROVEMENT_MINE",
    RESOURCE_ALUMINUM="IMPROVEMENT_MINE", RESOURCE_URANIUM="IMPROVEMENT_MINE",
    RESOURCE_OIL="IMPROVEMENT_OIL_WELL",
    -- Luxury (mined/quarried)
    RESOURCE_DIAMONDS="IMPROVEMENT_MINE", RESOURCE_JADE="IMPROVEMENT_MINE",
    RESOURCE_MERCURY="IMPROVEMENT_MINE", RESOURCE_SALT="IMPROVEMENT_MINE",
    RESOURCE_SILVER="IMPROVEMENT_MINE", RESOURCE_AMBER="IMPROVEMENT_MINE",
    RESOURCE_GYPSUM="IMPROVEMENT_QUARRY", RESOURCE_MARBLE="IMPROVEMENT_QUARRY",
    -- Luxury (plantation)
    RESOURCE_CITRUS="IMPROVEMENT_PLANTATION", RESOURCE_COCOA="IMPROVEMENT_PLANTATION",
    RESOURCE_COFFEE="IMPROVEMENT_PLANTATION", RESOURCE_COTTON="IMPROVEMENT_PLANTATION",
    RESOURCE_DYES="IMPROVEMENT_PLANTATION", RESOURCE_INCENSE="IMPROVEMENT_PLANTATION",
    RESOURCE_OLIVES="IMPROVEMENT_PLANTATION", RESOURCE_SILK="IMPROVEMENT_PLANTATION",
    RESOURCE_SPICES="IMPROVEMENT_PLANTATION", RESOURCE_SUGAR="IMPROVEMENT_PLANTATION",
    RESOURCE_TEA="IMPROVEMENT_PLANTATION", RESOURCE_TOBACCO="IMPROVEMENT_PLANTATION",
    RESOURCE_WINE="IMPROVEMENT_PLANTATION",
    -- Luxury (camp)
    RESOURCE_FURS="IMPROVEMENT_CAMP", RESOURCE_IVORY="IMPROVEMENT_CAMP",
    RESOURCE_TRUFFLES="IMPROVEMENT_CAMP", RESOURCE_HONEY="IMPROVEMENT_CAMP",
    -- Bonus
    RESOURCE_BANANAS="IMPROVEMENT_PLANTATION", RESOURCE_CATTLE="IMPROVEMENT_PASTURE",
    RESOURCE_SHEEP="IMPROVEMENT_PASTURE", RESOURCE_DEER="IMPROVEMENT_CAMP",
    RESOURCE_COPPER="IMPROVEMENT_MINE", RESOURCE_STONE="IMPROVEMENT_QUARRY",
    RESOURCE_MAIZE="IMPROVEMENT_FARM", RESOURCE_RICE="IMPROVEMENT_FARM",
    RESOURCE_WHEAT="IMPROVEMENT_FARM",
    -- Water (builders can't reach, but listed for completeness)
    RESOURCE_FISH="IMPROVEMENT_FISHING_BOATS", RESOURCE_CRABS="IMPROVEMENT_FISHING_BOATS",
    RESOURCE_PEARLS="IMPROVEMENT_FISHING_BOATS", RESOURCE_TURTLES="IMPROVEMENT_FISHING_BOATS",
    RESOURCE_WHALES="IMPROVEMENT_FISHING_BOATS",
}
-- Other improvements that take the resource (Improvement_ValidResources in the base
-- data), tried after resImpMap's pick. Static: the iterator is the crash above.
local resImpAlt = {
    RESOURCE_OIL={"IMPROVEMENT_OFFSHORE_OIL_RIG"},
}

local function plotIsPark(plot)
    local ok, v = pcall(function() return plot:IsNationalPark() end)
    return ok and v == true
end
-- "submerged" (lost to the sea), "flooded" (needs a Flood Barrier) or nil
local function plotBlockedState(plot)
    local ok2, v2 = pcall(function() return TerrainManager.IsSubmerged(plot) end)
    if ok2 and v2 == true then return "submerged" end
    local ok, v = pcall(function() return TerrainManager.IsFlooded(plot) end)
    if ok and v == true then return "flooded" end
    return nil
end
local function clean(s) local r = tostring(s):gsub("|", "/") return r end
-- Antiquity sites and shipwrecks (RESOURCECLASS_ARTIFACT) are Archaeologist work
local function artifactAt(plot)
    local r = plot:GetResourceType()
    if r < 0 or not pRes:IsResourceVisible(r) then return nil end
    local info = GameInfo.Resources[r]
    if info and info.ResourceClassType == "RESOURCECLASS_ARTIFACT" then return info.ResourceType end
    return nil
end
local function techReady(impName)
    local info = GameInfo.Improvements[impName]
    local tech = info and info.PrereqTech and GameInfo.Technologies[info.PrereqTech]
    return not tech or Players[me]:GetTechs():HasTech(tech.Index)
end
local function atStockCap(resIdx)
    local okA, amt = pcall(function() return pRes:GetResourceAmount(resIdx) end)
    local okC, cap = pcall(function() return pRes:GetResourceStockpileCap(resIdx) end)
    return okA and okC and cap ~= nil and cap > 0 and amt >= cap
end

-- Scan city territory for tasks
local seen = {}
local normalCount = 0
local maxNormal = 20
for _, city in pCities:Members() do
    local cx, cy = city:GetX(), city:GetY()
    local cityName = clean(Locale.Lookup(city:GetName()))
    for dy = -3, 3 do for dx = -3, 3 do
        local px, py = cx + dx, cy + dy
        local key = px .. "," .. py
        if not seen[key] then
            seen[key] = true
            local plot = Map.GetPlot(px, py)
            local state = plot and plotBlockedState(plot) or nil
            local artifact = plot and plot:GetOwner() == me and artifactAt(plot) or nil
            if artifact then
                local okA, oa = pcall(function() return Cities.GetPlotPurchaseCity(plot) end)
                local aName = cityName
                if okA and oa ~= nil and oa:GetOwner() == me then aName = clean(Locale.Lookup(oa:GetName())) end
                print("TASK|archaeology|" .. px .. "," .. py .. "|ARCHAEOLOGIST|" .. artifact:gsub("RESOURCE_", "") .. "|artifact|" .. aName .. "|-1|999")
            elseif plot and plot:GetOwner() == me and (not plot:IsWater() or state == "submerged") and not plot:IsMountain() and not plotIsPark(plot) then
                local blocked = state ~= nil
                local ownerName = cityName
                local okC, oc = pcall(function() return Cities.GetPlotPurchaseCity(plot) end)
                if okC and oc ~= nil and oc:GetOwner() == me then
                    ownerName = clean(Locale.Lookup(oc:GetName()))
                end
                local distIdx = plot:GetDistrictType()
                local impIdx = plot:GetImprovementType()
                local resIdx = plot:GetResourceType()
                -- Unrevealed resources (e.g. aluminum before Radio) are hidden info:
                -- no resource task and no generic suggestion on that tile
                local hiddenRes = resIdx >= 0 and not pRes:IsResourceVisible(resIdx)
                if hiddenRes then resIdx = -1 end

                -- Skip tiles with districts
                if distIdx < 0 then
                    -- Check for pillaged improvements
                    if impIdx >= 0 then
                        local okP, pil = pcall(function() return plot:IsImprovementPillaged() end)
                        if okP and pil then
                            local impInfo = GameInfo.Improvements[impIdx]
                            local impName = impInfo and impInfo.ImprovementType or "UNKNOWN"
                            -- Find nearest builder
                            local nearId, nearDist = -1, 999
                            if not blocked then
                                for _, b in ipairs(builders) do
                                    local d = Map.GetPlotDistance(b.x, b.y, px, py)
                                    if d < nearDist then nearDist = d; nearId = b.id end
                                end
                            end
                            local pri = state or "urgent"
                            print("TASK|" .. pri .. "|" .. px .. "," .. py .. "|REPAIR|" .. impName:gsub("IMPROVEMENT_", "") .. "|pillaged|" .. ownerName .. "|" .. nearId .. "|" .. nearDist)
                        end
                    -- Check for unimproved resource tiles
                    elseif resIdx >= 0 and impIdx < 0 then
                        local resInfo = GameInfo.Resources[resIdx]
                        -- Candidates: resImpMap's pick, then resImpAlt; the first with its tech known
                        local names = {}
                        if resInfo and resImpMap[resInfo.ResourceType] then
                            names[1] = resImpMap[resInfo.ResourceType]
                            for _, alt in ipairs(resImpAlt[resInfo.ResourceType] or {}) do names[#names + 1] = alt end
                        end
                        local validImp = names[1] or "UNKNOWN"
                        for _, n in ipairs(names) do
                            if techReady(n) then validImp = n; break end
                        end
                        -- No task for a strategic resource at its cap
                        local skip = resInfo and resInfo.ResourceClassType == "RESOURCECLASS_STRATEGIC" and not blocked and atStockCap(resIdx)
                        if resInfo and not skip then
                            local resClass = resInfo.ResourceClassType or ""
                            local resName = resInfo.ResourceType:gsub("RESOURCE_", "")
                            local priority = "normal"
                            if resClass == "RESOURCECLASS_STRATEGIC" then priority = "urgent"
                            elseif resClass == "RESOURCECLASS_LUXURY" then priority = "high"
                            elseif resClass == "RESOURCECLASS_BONUS" then priority = "high"
                            end
                            if blocked then priority = state end
                            -- Check tech prerequisite
                            if validImp ~= "UNKNOWN" then
                                local impInfo = GameInfo.Improvements[validImp]
                                if impInfo and impInfo.PrereqTech then
                                    local techInfo = GameInfo.Technologies[impInfo.PrereqTech]
                                    if techInfo and not Players[me]:GetTechs():HasTech(techInfo.Index) then
                                        validImp = validImp .. "_LOCKED"
                                    end
                                end
                            end
                            -- Find nearest builder
                            local nearId, nearDist = -1, 999
                            if not blocked then
                                for _, b in ipairs(builders) do
                                    local d = Map.GetPlotDistance(b.x, b.y, px, py)
                                    if d < nearDist then nearDist = d; nearId = b.id end
                                end
                            end
                            local classShort = "bonus"
                            if resClass == "RESOURCECLASS_STRATEGIC" then classShort = "strategic"
                            elseif resClass == "RESOURCECLASS_LUXURY" then classShort = "luxury"
                            end
                            print("TASK|" .. priority .. "|" .. px .. "," .. py .. "|" .. validImp .. "|" .. resName .. "|" .. classShort .. "|" .. ownerName .. "|" .. nearId .. "|" .. nearDist)
                        end
                    -- Check for empty tiles that could use standard improvements (capped)
                    -- Uses terrain heuristics instead of CanStartOperation (which corrupts
                    -- engine state when called with remote tile coordinates, causing
                    -- EXCEPTION_ACCESS_VIOLATION during end_turn)
                    elseif impIdx < 0 and resIdx < 0 and not hiddenRes and normalCount < maxNormal and not blocked then
                        local featureIdx = plot:GetFeatureType()
                        local terrIdx = plot:GetTerrainType()
                        local terrInfo = terrIdx >= 0 and GameInfo.Terrains[terrIdx] or nil
                        local terrName = terrInfo and terrInfo.TerrainType or ""
                        local bestImp = nil
                        -- Mines go on bare hills only (a forest or jungle must go first)
                        if featureIdx < 0 and plot:IsHills() then
                            bestImp = "IMPROVEMENT_MINE"
                        elseif featureIdx >= 0 then
                            local fInfo = GameInfo.Features[featureIdx]
                            local fName = fInfo and fInfo.FeatureType or ""
                            if fName == "FEATURE_FOREST" then
                                bestImp = "IMPROVEMENT_LUMBER_MILL"
                            end
                            -- Jungle/marsh need removal first, skip
                        elseif terrName == "TERRAIN_DESERT" or terrName == "TERRAIN_SNOW" or terrName == "TERRAIN_TUNDRA" then
                            -- Low-yield terrain, skip
                        else
                            bestImp = "IMPROVEMENT_FARM"
                        end
                        if bestImp then
                            local nearId, nearDist = -1, 999
                            for _, b in ipairs(builders) do
                                local d = Map.GetPlotDistance(b.x, b.y, px, py)
                                if d < nearDist then nearDist = d; nearId = b.id end
                            end
                            print("TASK|normal|" .. px .. "," .. py .. "|" .. bestImp .. "||none|" .. ownerName .. "|" .. nearId .. "|" .. nearDist)
                            normalCount = normalCount + 1
                        end
                    end
                end
            end
        end
    end end
end

-- Tech-ready alternatives per resource, for the GameCore placement check
for res, alts in pairs(resImpAlt) do
    for _, imp in ipairs(alts) do
        if techReady(imp) then print("ALT|" .. res:gsub("RESOURCE_", "") .. "|" .. imp) end
    end
end
-- Print builder info
for _, b in ipairs(builders) do
    print("BUILDER|" .. b.id .. "|" .. b.idx .. "|" .. b.x .. "," .. b.y .. "|" .. b.charges .. "|" .. string.format("%.1f", b.moves))
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def parse_builder_tasks(
    lines: list[str],
) -> tuple[list[BuilderTask], list[BuilderInfo]]:
    """Parse TASK| and BUILDER| lines from build_builder_tasks_query."""
    tasks: list[BuilderTask] = []
    builders: list[BuilderInfo] = []

    for line in lines:
        try:
            if line.startswith("TASK|"):
                parts = line.split("|")
                if len(parts) < 9:
                    continue
                xy = parts[2].split(",")
                if len(xy) != 2:
                    continue
                imp = parts[3]
                # Skip tasks where tech prerequisite isn't met
                if imp.endswith("_LOCKED"):
                    if parts[1] not in UNWORKABLE_PRIORITIES:
                        continue
                    imp = imp[: -len("_LOCKED")]
                tasks.append(
                    BuilderTask(
                        priority=parts[1],
                        x=int(xy[0]),
                        y=int(xy[1]),
                        improvement=imp,
                        resource=parts[4],
                        resource_class=parts[5],
                        city_name=parts[6],
                        nearest_builder_id=int(parts[7]),
                        distance=int(parts[8]),
                    )
                )
            elif line.startswith("BUILDER|"):
                parts = line.split("|")
                if len(parts) < 6:
                    continue
                xy = parts[3].split(",")
                if len(xy) != 2:
                    continue
                builders.append(
                    BuilderInfo(
                        unit_id=int(parts[1]),
                        unit_index=int(parts[2]),
                        x=int(xy[0]),
                        y=int(xy[1]),
                        charges=int(parts[4]),
                        moves=float(parts[5]),
                    )
                )
        except (ValueError, IndexError):
            continue

    return tasks, builders


def parse_resource_alternatives(lines: list[str]) -> dict[str, list[str]]:
    """Tech-ready alternative improvements per resource name, from ALT| lines."""
    alts: dict[str, list[str]] = {}
    for line in lines:
        parts = line.split("|")
        if line.startswith("ALT|") and len(parts) == 3:
            alts.setdefault(parts[1], []).append(parts[2])
    return alts


def build_placement_check_query(cands: list[tuple[int, int, list[str]]]) -> str:
    """GameCore: the first candidate improvement CanHaveImprovement accepts, per tile.

    ``cands`` is [(x, y, [improvement types in preference order])]. Prints
    PLACE|x|y|<type>, PLACE|x|y|NONE when the game accepts none, or PLACE|x|y|?
    when a call fails (the caller keeps the task). ImprovementBuilder is nil in
    InGame, so this runs in GameCore only.
    """
    rows = []
    for x, y, imps in cands:
        names = ",".join(
            f'"{n}"' for n in imps if n.startswith("IMPROVEMENT_") and n.replace("_", "").isalnum()
        )
        rows.append(f"{{x={int(x)},y={int(y)},imps={{{names}}}}}")
    return f"""
local me = Game.GetLocalPlayer()
local team = Players[me]:GetTeam()
local cands = {{{",".join(rows)}}}
for _, c in ipairs(cands) do
    local plot = Map.GetPlot(c.x, c.y)
    local verdict = "NONE"
    for _, imp in ipairs(c.imps) do
        local ok, v = pcall(function()
            return ImprovementBuilder.CanHaveImprovement(plot, GameInfo.Improvements[imp].Index, team)
        end)
        if not ok then verdict = "?"; break end
        if v then verdict = imp; break end
    end
    print("PLACE|" .. c.x .. "|" .. c.y .. "|" .. verdict)
end
print("{SENTINEL}")
"""


def parse_placement_check(lines: list[str]) -> dict[tuple[int, int], str]:
    """Verdict per tile from PLACE| lines: an improvement type, NONE or ?."""
    out: dict[tuple[int, int], str] = {}
    for line in lines:
        parts = line.split("|")
        if not line.startswith("PLACE|") or len(parts) != 4:
            continue
        try:
            out[(int(parts[1]), int(parts[2]))] = parts[3]
        except ValueError:
            continue
    return out
