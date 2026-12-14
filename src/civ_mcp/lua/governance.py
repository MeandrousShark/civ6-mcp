"""Governance domain — Lua builders and parsers."""

from __future__ import annotations

from civ_mcp.lua._helpers import (
    _LUA_XP_THRESHOLD,
    SENTINEL,
    _bail,
    _bail_lua,
    _int,
    _lua_get_city,
    _lua_get_unit,
    _require_feature,
    lua_ident,
    lua_int,
    raise_if_unsupported,
)
from civ_mcp.lua.models import (
    AppointedGovernor,
    CityStateInfo,
    DedicationChoice,
    DedicationStatus,
    EnvoyStatus,
    GovernmentStatus,
    GovernorInfo,
    GovernorPromotion,
    GovernorStatus,
    PolicyInfo,
    PolicySlot,
    PromotionOption,
    SecretSociety,
    UnitPromotionStatus,
)


# Needs pCulture. civmcpObsoleteBy(pe): "" when the card is current, else the
# newer unlocked card(s) (or "?"). Engine check is IsPolicyObsolete(hash) as in
# GovernmentScreen_Expansion2.lua; GameInfo.ObsoletePolicies (ToolTipHelper.lua)
# names the replacement and is the fallback. civmcpExclusive[type] lists the
# governments from GameInfo.Policy_GovernmentExclusives_XP2 (ToolTipHelper.lua).
_LUA_POLICY_FLAGS = """
local civmcpObsRaw = {}
pcall(function()
    for row in GameInfo.ObsoletePolicies() do
        local newer = row.ObsoletePolicy and GameInfo.Policies[row.ObsoletePolicy]
        if newer and pCulture:IsPolicyUnlocked(newer.Index) then
            local l = civmcpObsRaw[row.PolicyType] or {}
            l[#l + 1] = newer.PolicyType
            civmcpObsRaw[row.PolicyType] = l
        end
    end
end)
-- Follow the chain to the newest unlocked cards that are not obsolete themselves.
local civmcpObsBy = {}
local function civmcpResolve(t, seen, out)
    if seen[t] then return end
    seen[t] = true
    local l = civmcpObsRaw[t]
    if not l then out[#out + 1] = t return end
    for _, n in ipairs(l) do civmcpResolve(n, seen, out) end
end
for t, l in pairs(civmcpObsRaw) do
    local out = {}
    local seen = {[t] = true}
    for _, n in ipairs(l) do civmcpResolve(n, seen, out) end
    if #out == 0 then out = l end
    civmcpObsBy[t] = table.concat(out, ",")
end
local function civmcpObsoleteBy(pe)
    local ok, v = pcall(function() return pCulture:IsPolicyObsolete(pe.Hash) end)
    if ok and v ~= nil then
        if v then return civmcpObsBy[pe.PolicyType] or "?" end
        return ""
    end
    return civmcpObsBy[pe.PolicyType] or ""
end
local civmcpExclusive = {}
pcall(function()
    if GameInfo.Policy_GovernmentExclusives_XP2 ~= nil then
        for row in GameInfo.Policy_GovernmentExclusives_XP2() do
            local prev = civmcpExclusive[row.PolicyType]
            civmcpExclusive[row.PolicyType] = (prev and (prev .. ",") or "") .. row.GovernmentType
        end
    end
end)
"""


def build_policies_query() -> str:
    """Read current government, policy slots, and available policies (InGame context).

    Also POLCHANGE|civic_done|gov_changed|change_made|unlock_cost|slots_open
    (GovernmentScreen.lua: CivicCompletedThisTurn, GovernmentChangeMade,
    PolicyChangeMade, GetCostToUnlockPolicies, GetNumPolicySlotsOpen; "?" when
    unreadable), and obsolete/exclusive fields on SLOT and AVAIL lines.
    AVAIL covers every unlocked card; its last field is 1 when CanSlotPolicy
    allows some slot now, else 0 (e.g. another government's exclusive card).
    """
    return """
local me = Game.GetLocalPlayer()
local pCulture = Players[me]:GetCulture()
""" + _LUA_POLICY_FLAGS + """
local govIdx = pCulture:GetCurrentGovernment()
local govName = "None"
local govType = "NONE"
if govIdx and govIdx >= 0 then
    local govEntry = GameInfo.Governments[govIdx]
    if govEntry then
        govName = Locale.Lookup(govEntry.Name)
        govType = govEntry.GovernmentType
    end
end
local numSlots = pCulture:GetNumPolicySlots()
print("GOV|" .. govType .. "|" .. govName:gsub("|","/") .. "|" .. numSlots)
local function flag(f)
    local ok, v = pcall(f)
    if not ok or v == nil then return "?" end
    if type(v) == "boolean" then return v and "1" or "0" end
    return tostring(v)
end
print("POLCHANGE|" .. flag(function() return pCulture:CivicCompletedThisTurn() end)
    .. "|" .. flag(function() return pCulture:GovernmentChangeMade() end)
    .. "|" .. flag(function() return pCulture:PolicyChangeMade() end)
    .. "|" .. flag(function() return pCulture:GetCostToUnlockPolicies() end)
    .. "|" .. flag(function() return pCulture:GetNumPolicySlotsOpen() end))
local slotNames = {[0]="SLOT_ECONOMIC", [1]="SLOT_MILITARY", [2]="SLOT_DIPLOMATIC", [3]="SLOT_WILDCARD", [4]="SLOT_WILDCARD"}
for s = 0, numSlots - 1 do
    local slotType = slotNames[pCulture:GetSlotType(s)] or ("SLOT_" .. pCulture:GetSlotType(s))
    local policyIdx = pCulture:GetSlotPolicy(s)
    local policyType = "NONE"
    local policyName = "Empty"
    local obs = ""
    if policyIdx >= 0 then
        local pe = GameInfo.Policies[policyIdx]
        if pe then
            policyType = pe.PolicyType
            policyName = Locale.Lookup(pe.Name)
            obs = civmcpObsoleteBy(pe)
        end
    end
    print("SLOT|" .. s .. "|" .. slotType .. "|" .. policyType .. "|" .. policyName:gsub("|","/") .. "|" .. obs
        .. "|" .. (civmcpExclusive[policyType] or ""))
end
for policy in GameInfo.Policies() do
    if pCulture:IsPolicyUnlocked(policy.Index) then
        local canSlot = false
        for s = 0, numSlots - 1 do
            if pCulture:CanSlotPolicy(policy.Index, s) then
                canSlot = true
                break
            end
        end
        local slotType = "SLOT_WILDCARD"
        if policy.GovernmentSlotType then slotType = policy.GovernmentSlotType end
        local name = Locale.Lookup(policy.Name)
        local desc = Locale.Lookup(policy.Description):gsub("|", "/"):gsub("\\n", " ")
        print("AVAIL|" .. policy.PolicyType .. "|" .. name:gsub("|","/") .. "|" .. desc .. "|" .. slotType
            .. "|" .. civmcpObsoleteBy(policy) .. "|" .. (civmcpExclusive[policy.PolicyType] or "")
            .. "|" .. (canSlot and "1" or "0"))
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_set_policies(assignments: dict[int, str]) -> str:
    """Set policy cards in government slots (InGame context).

    assignments maps slot_index -> policy_type string.
    Slots not listed keep their current policy. Use "NONE" to explicitly clear a slot.
    Three-step: pre-checks (before UNLOCK), UNLOCK_POLICIES, then RequestPolicyChanges.

    Pre-checks run before UNLOCK_POLICIES because CanSlotPolicy is reliable there.
    It becomes stale same-frame after UNLOCK_POLICIES in the same Lua string.
    """
    pre_checks = []  # policy lookup + CanSlotPolicy + type check — BEFORE UNLOCK_POLICIES
    add_entries = []  # addList[slot] = hash — AFTER UNLOCK_POLICIES
    clear_entries = []  # clearList entries — only slots we're touching

    for slot_idx, policy_type in assignments.items():
        slot_idx = lua_int(slot_idx, "slot index")
        # Always clear the slot we're about to reassign (or explicitly clearing)
        clear_entries.append(f"table.insert(clearList, {slot_idx})")

        if policy_type.upper() == "NONE":
            # Explicit clear — add to clearList but skip addList/pre-checks
            continue
        lua_ident(policy_type, "policy")

        pre_checks.append(
            f'local pe_{slot_idx} = GameInfo.Policies["{policy_type}"]; '
            f"if pe_{slot_idx} == nil then {_bail(f'ERR:POLICY_NOT_FOUND|{policy_type}')} end; "
            # The game strips obsolete cards at turn processing, so refuse them here.
            f"local obs_{slot_idx} = civmcpObsoleteBy(pe_{slot_idx}); "
            f'if obs_{slot_idx} ~= "" then '
            + _bail_lua(
                f'"ERR:POLICY_OBSOLETE|{policy_type} is obsolete (replaced by " .. obs_{slot_idx}'
                ' .. "); the game removes obsolete cards at turn processing. '
                'Slot the newer card instead."'
            )
            + " end; "
            # CanSlotPolicy pre-check (reliable before UNLOCK_POLICIES).
            # CanSlotPolicy returns false when the policy is already in that exact slot,
            # so we also check alreadyThere to avoid false positives on replace-in-place.
            f"local canSlot_{slot_idx} = pCulture:CanSlotPolicy(pe_{slot_idx}.Index, {slot_idx}); "
            f"local alreadyThere_{slot_idx} = (pCulture:GetSlotPolicy({slot_idx}) == pe_{slot_idx}.Index); "
            f"if not canSlot_{slot_idx} and not alreadyThere_{slot_idx} then "
            f'local pType_{slot_idx} = pe_{slot_idx}.GovernmentSlotType or "unknown"; '
            f"local st_{slot_idx} = pCulture:GetSlotType({slot_idx}); "
            f'local sName_{slot_idx} = slotNames[st_{slot_idx}] or ("type_" .. st_{slot_idx}); '
            f"{_bail_lua(f''' "ERR:CANNOT_SLOT|{policy_type} (" .. pType_{slot_idx} .. ") rejected for slot {slot_idx} (" .. sName_{slot_idx} .. ")" ''')} end; "
            # Belt-and-suspenders type string check, now covers Economic/Military/Diplomatic (sType < 3)
            f"local sType_{slot_idx} = pCulture:GetSlotType({slot_idx}); "
            f"local pSlot_{slot_idx} = slotTypeMap[pe_{slot_idx}.GovernmentSlotType] or -1; "
            f"if sType_{slot_idx} < 3 and pSlot_{slot_idx} ~= sType_{slot_idx} "
            f"  and pe_{slot_idx}.GovernmentSlotType ~= 'SLOT_WILDCARD' then "
            f'local sName = slotNames[sType_{slot_idx}] or "unknown"; '
            f'local pType = pe_{slot_idx}.GovernmentSlotType or "unknown"; '
            f"{_bail_lua(f''' "ERR:SLOT_MISMATCH|{policy_type} (" .. pType .. ") cannot go in slot {slot_idx} (" .. sName .. ")" ''')} end"
        )
        add_entries.append(f"addList[{slot_idx}] = pe_{slot_idx}.Hash")

    pre_lua = "; ".join(pre_checks)
    add_lua = "; ".join(add_entries)
    clear_lua = "; ".join(clear_entries)

    return f"""
local me = Game.GetLocalPlayer()
local pCulture = Players[me]:GetCulture()
local numSlots = pCulture:GetNumPolicySlots()
if numSlots <= 0 then {_bail("ERR:NO_GOVERNMENT|No government selected")} end
local slotNames = {{[0]="Economic", [1]="Military", [2]="Diplomatic", [3]="Wildcard", [4]="Wildcard"}}
local slotTypeMap = {{SLOT_ECONOMIC=0, SLOT_MILITARY=1, SLOT_DIPLOMATIC=2, SLOT_WILDCARD=3, SLOT_GREAT_PERSON=4}}
{_LUA_POLICY_FLAGS}
{pre_lua}
UI.RequestPlayerOperation(me, PlayerOperations.UNLOCK_POLICIES, {{}})
local clearList = {{}}
{clear_lua}
local addList = {{}}
{add_lua}
pCulture:RequestPolicyChanges(clearList, addList)
print("OK:POLICIES_SET|Policies updated. Use get_policies to verify.")
print("{SENTINEL}")
"""

# Secret Societies mode keeps each society as a governor. Needs pGovs. Prints
# SOCIETY|type|governor|name|aware|member|description and fills civmcpSocGov
# (governor type -> true when we could join it now: aware, and in no society).
# GameInfo.SecretSocieties is nil when the mode is off, so nothing is printed.
# IsAwareOfSecretSociety gets the row index, then the hash (the UI passes the
# GetSecretSociety value; unverified which one it wants).
_LUA_SOCIETIES = """
local civmcpSocGov = {}
if GameInfo.SecretSocieties ~= nil then
    local memberVal = nil
    pcall(function() memberVal = pGovs:GetSecretSociety() end)
    local inAny = memberVal ~= nil and memberVal ~= -1
    local memberType = nil
    if inAny then
        local mrow = GameInfo.SecretSocieties[memberVal]
        memberType = mrow and mrow.SecretSocietyType or nil
    end
    local function civmcpAware(row)
        for _, key in ipairs({row.Index, row.Hash}) do
            local ok, v = pcall(function() return pGovs:IsAwareOfSecretSociety(key) end)
            if ok and v then return true end
        end
        return false
    end
    for row in GameInfo.SecretSocieties() do
        local isMember = memberType ~= nil and memberType == row.SecretSocietyType
        local aware = isMember or civmcpAware(row)
        local name = Locale.Lookup(row.Name):gsub("|", "/")
        local desc = row.Description and Locale.Lookup(row.Description):gsub("|", "/"):gsub("\\n", " ") or ""
        local govType = row.GovernorType or ""
        if govType ~= "" then civmcpSocGov[govType] = (aware and not inAny) and true or false end
        print("SOCIETY|" .. row.SecretSocietyType .. "|" .. govType .. "|" .. name
            .. "|" .. (aware and "1" or "0") .. "|" .. (isMember and "1" or "0") .. "|" .. desc)
    end
end
"""


def build_governors_query() -> str:
    """Read governor status, appointed governors, and available types (InGame context)."""
    return (
        _require_feature("governors")
        + """
local me = Game.GetLocalPlayer()
local pGovs = Players[me]:GetGovernors()
local pts = pGovs:GetGovernorPoints()
local spent = pGovs:GetGovernorPointsSpent()
local canAppoint = pGovs:CanAppoint() and "1" or "0"
print("STATUS|" .. pts .. "|" .. spent .. "|" .. canAppoint)
"""
        + _LUA_SOCIETIES
        + """
local appointedTypes = {}
for row in GameInfo.Governors() do
    if row.TransitionStrength and row.TransitionStrength > 0 and pGovs:HasGovernor(row.Hash) then
        appointedTypes[row.GovernorType] = true
        local g = pGovs:GetGovernor(row.Hash)
        local gName = Locale.Lookup(row.Name)
        local gTitle = Locale.Lookup(row.Title)
        local cityID = -1
        local cityName = "Unassigned"
        local established = "0"
        local turnsLeft = 0
        local assignedCity = g:GetAssignedCity()
        if assignedCity then
            cityID = assignedCity:GetID()
            cityName = Locale.Lookup(assignedCity:GetName())
            established = g:IsEstablished() and "1" or "0"
            if not g:IsEstablished() then turnsLeft = g:GetTurnsToEstablish() end
        end
        print("APPOINTED|" .. row.GovernorType .. "|" .. gName:gsub("|","/") .. "|" .. gTitle:gsub("|","/") .. "|" .. cityID .. "|" .. cityName:gsub("|","/") .. "|" .. established .. "|" .. turnsLeft)
        for promo in GameInfo.GovernorPromotionSets() do
            if promo.GovernorType == row.GovernorType then
                local promoRow = GameInfo.GovernorPromotions[promo.GovernorPromotion]
                if promoRow and not g:HasPromotion(promoRow.Index) then
                    local pName = Locale.Lookup(promoRow.Name)
                    local pDesc = Locale.Lookup(promoRow.Description):gsub("|", "/"):gsub("\\n", " ")
                    local lvl = promoRow.Level or 0
                    local col = promoRow.Column or 0
                    print("GOV_PROMO|" .. row.GovernorType .. "|" .. promoRow.GovernorPromotionType .. "|" .. pName:gsub("|","/") .. "|" .. pDesc .. "|" .. lvl .. "|" .. col)
                end
            end
        end
    end
end
for gov in GameInfo.Governors() do
    if gov.TransitionStrength and gov.TransitionStrength > 0 and not appointedTypes[gov.GovernorType]
        and civmcpSocGov[gov.GovernorType] ~= false then
        local gName = Locale.Lookup(gov.Name)
        local gTitle = Locale.Lookup(gov.Title)
        local gDesc = gov.Description and Locale.Lookup(gov.Description):gsub("|", "/"):gsub("\\n", " ") or ""
        print("AVAILABLE|" .. gov.GovernorType .. "|" .. gName:gsub("|","/") .. "|" .. gTitle:gsub("|","/") .. "|" .. gDesc)
        for promo in GameInfo.GovernorPromotionSets() do
            if promo.GovernorType == gov.GovernorType then
                local promoRow = GameInfo.GovernorPromotions[promo.GovernorPromotion]
                if promoRow then
                    local pName = Locale.Lookup(promoRow.Name)
                    local pDesc = Locale.Lookup(promoRow.Description):gsub("|", "/"):gsub("\\n", " ")
                    local lvl = promoRow.Level or 0
                    local col = promoRow.Column or 0
                    print("GOV_PROMO|" .. gov.GovernorType .. "|" .. promoRow.GovernorPromotionType .. "|" .. pName:gsub("|","/") .. "|" .. pDesc .. "|" .. lvl .. "|" .. col)
                end
            end
        end
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)
    )


def build_society_query() -> str:
    """InGame: SOCIETY lines for every secret society (none when the mode is off)."""
    return (
        """
local pGovs = nil
if GameInfo.SecretSocieties ~= nil then pGovs = Players[Game.GetLocalPlayer()]:GetGovernors() end
"""
        + _LUA_SOCIETIES
        + 'print("{SENTINEL}")'.replace("{SENTINEL}", SENTINEL)
        + "\n"
    )


def parse_society_lines(lines: list[str]) -> list[SecretSociety]:
    """Parse SOCIETY|type|governor|name|aware|member|description lines."""
    out: list[SecretSociety] = []
    for line in lines:
        if not line.startswith("SOCIETY|"):
            continue
        parts = line.split("|", 6)
        if len(parts) < 6:
            continue
        out.append(
            SecretSociety(
                society_type=parts[1],
                governor_type=parts[2],
                name=parts[3],
                aware=parts[4] == "1",
                member=parts[5] == "1",
                description=parts[6] if len(parts) > 6 else "",
            )
        )
    return out


def build_appoint_governor(governor_type: str) -> str:
    """Appoint a new governor (InGame context)."""
    lua_ident(governor_type, "governor_type")
    return f"""
{_require_feature("governors")}
local me = Game.GetLocalPlayer()
local pGovs = Players[me]:GetGovernors()
if not pGovs:CanAppoint() then {_bail("ERR:CANNOT_APPOINT|No governor points available")} end
local gov = GameInfo.Governors["{governor_type}"]
if gov == nil then {_bail(f"ERR:GOVERNOR_NOT_FOUND|{governor_type}")} end
if PlayerOperations.APPOINT_GOVERNOR == nil then {_bail("ERR:API_MISSING|PlayerOperations.APPOINT_GOVERNOR is nil")} end
if PlayerOperations.PARAM_GOVERNOR_TYPE == nil then {_bail("ERR:API_MISSING|PlayerOperations.PARAM_GOVERNOR_TYPE is nil")} end
local prePts = pGovs:GetGovernorPointsSpent()
local params = {{}}
params[PlayerOperations.PARAM_GOVERNOR_TYPE] = gov.Index
UI.RequestPlayerOperation(me, PlayerOperations.APPOINT_GOVERNOR, params)
local postPts = pGovs:GetGovernorPointsSpent()
if postPts > prePts then
    print("OK:APPOINTED|" .. Locale.Lookup(gov.Name) .. " (" .. Locale.Lookup(gov.Title) .. ")")
else
    print("OK:APPOINT_REQUESTED|" .. Locale.Lookup(gov.Name) .. " — verify with get_governors()")
end
print("{SENTINEL}")
"""


def build_assign_governor(governor_type: str, city_id: int) -> str:
    """Assign an appointed governor to a city (InGame context).

    The game UI only offers assignment when HasGovernor(hash) is true
    (GovernorDetailsPanel.lua). Without that check the request is silently
    dropped for a governor the player never appointed. The request is queued,
    so the OK line only means it was sent: read it back with
    build_assign_governor_check.
    """
    lua_ident(governor_type, "governor_type")
    return f"""
{_require_feature("governors")}
{_lua_get_city(city_id)}
local pGovs = Players[me]:GetGovernors()
local gov = GameInfo.Governors["{governor_type}"]
if gov == nil then {_bail(f"ERR:GOVERNOR_NOT_FOUND|{governor_type}")} end
if not pGovs:HasGovernor(gov.Hash) then
    {_bail_lua('"ERR:NOT_APPOINTED|" .. Locale.Lookup(gov.Name):gsub("|", "/") .. " is not appointed; appoint it with appoint_governor first"')}
end
if PlayerOperations.ASSIGN_GOVERNOR == nil then {_bail("ERR:API_MISSING|PlayerOperations.ASSIGN_GOVERNOR is nil")} end
local params = {{}}
params[PlayerOperations.PARAM_GOVERNOR_TYPE] = gov.Index
params[PlayerOperations.PARAM_CITY_DEST] = pCity:GetID()
params[PlayerOperations.PARAM_PLAYER_ONE] = me
UI.RequestPlayerOperation(me, PlayerOperations.ASSIGN_GOVERNOR, params)
print("OK:ASSIGNED|" .. Locale.Lookup(gov.Name) .. " to " .. Locale.Lookup(pCity:GetName()))
print("{SENTINEL}")
"""


def build_assign_governor_check(governor_type: str, city_id: int) -> str:
    """Read the city a governor is assigned to (InGame context).

    Prints ``ASSIGNED_TO|1|city`` when the governor's assigned city is the
    requested one, else ``ASSIGNED_TO|0|city`` where city is the name it is
    assigned to now, or Unassigned. Same GetAssignedCity read as the governor
    list (build_governors_query).
    """
    lua_ident(governor_type, "governor_type")
    return f"""
{_require_feature("governors")}
{_lua_get_city(city_id)}
local gov = GameInfo.Governors["{governor_type}"]
if gov == nil then {_bail(f"ERR:GOVERNOR_NOT_FOUND|{governor_type}")} end
local g = Players[me]:GetGovernors():GetGovernor(gov.Hash)
local assigned = g and g:GetAssignedCity() or nil
local same = assigned ~= nil and assigned:GetID() == pCity:GetID()
local where = assigned and (Locale.Lookup(assigned:GetName()):gsub("|", "/")) or "Unassigned"
print("ASSIGNED_TO|" .. (same and "1" or "0") .. "|" .. where)
print("{SENTINEL}")
"""


def parse_assigned_to(lines: list[str]) -> tuple[bool, str] | None:
    """Parse ``ASSIGNED_TO|flag|city`` from build_assign_governor_check."""
    for line in lines:
        parts = line.split("|", 2)
        if parts[0] == "ASSIGNED_TO" and len(parts) == 3:
            return parts[1] == "1", parts[2]
    return None


def build_promote_governor(governor_type: str, promotion_type: str) -> str:
    """Promote a governor with a new ability (InGame context).

    Uses PROMOTE_GOVERNOR operation (NOT APPOINT_GOVERNOR).
    Both governor and promotion use .Index (NOT .Hash).
    Source: GovernorDetailsPanel.lua — SetVoid1(m_GovernorIndex), SetVoid2(kPromotion.Index)
    """
    lua_ident(governor_type, "governor_type")
    lua_ident(promotion_type, "promotion_type")
    return f"""
{_require_feature("governors")}
local me = Game.GetLocalPlayer()
local pGovs = Players[me]:GetGovernors()
local gov = GameInfo.Governors["{governor_type}"]
if gov == nil then {_bail(f"ERR:GOVERNOR_NOT_FOUND|{governor_type}")} end
if not pGovs:HasGovernor(gov.Hash) then {_bail(f"ERR:NOT_APPOINTED|{governor_type} not appointed")} end
local promo = GameInfo.GovernorPromotions["{promotion_type}"]
if promo == nil then {_bail(f"ERR:PROMOTION_NOT_FOUND|{promotion_type}")} end
local g = pGovs:GetGovernor(gov.Hash)
-- Check HasPromotion BEFORE CanPromoteGovernor so the agent gets
-- a specific "already earned" error instead of a generic "can't promote"
if g:HasPromotion(promo.Index) then {_bail(f"ERR:ALREADY_PROMOTED|{promotion_type} already earned")} end
local pts = pGovs:GetGovernorPoints() - pGovs:GetGovernorPointsSpent()
if pts <= 0 then {_bail("ERR:CANNOT_PROMOTE|No governor points available (0 remaining)")} end
if not pGovs:CanPromoteGovernor(gov.Hash) then {_bail("ERR:CANNOT_PROMOTE|Governor has no available promotions")} end
-- Check prerequisites (OR-based: need at least one satisfied)
local prereqs = {{}}
for row in GameInfo.GovernorPromotionPrereqs() do
    if row.GovernorPromotionType == "{promotion_type}" then
        table.insert(prereqs, row.PrereqGovernorPromotion)
    end
end
if #prereqs > 0 then
    local anyMet = false
    local names = {{}}
    for _, reqType in ipairs(prereqs) do
        local reqRow = GameInfo.GovernorPromotions[reqType]
        if reqRow and g:HasPromotion(reqRow.Index) then anyMet = true; break end
        if reqRow then table.insert(names, Locale.Lookup(reqRow.Name)) end
    end
    if not anyMet then print("ERR:PREREQ_NOT_MET|{promotion_type} requires one of: " .. table.concat(names, ", ")); print("{SENTINEL}"); return end
end
local params = {{}}
params[PlayerOperations.PARAM_GOVERNOR_TYPE] = gov.Index
params[PlayerOperations.PARAM_GOVERNOR_PROMOTION_TYPE] = promo.Index
UI.RequestPlayerOperation(me, PlayerOperations.PROMOTE_GOVERNOR, params)
print("OK:PROMOTED|" .. Locale.Lookup(gov.Name) .. " with " .. Locale.Lookup(promo.Name))
print("{SENTINEL}")
"""


# Promotions the game offers a unit right now (InGame). This is the list the
# unit panel shows: CanStartCommand(unit, PROMOTE, true, true) returns the
# offered rows under PROMOTIONS. GetCommandTargets is a fallback for when that
# list is empty. Expects ``unit`` in scope and fills ``offered``.
_LUA_PROMOTE_OFFERED = """\
local offered = {}
local okC, canStart, tResults = pcall(UnitManager.CanStartCommand, unit, UnitCommandTypes.PROMOTE, true, true)
if okC and canStart and tResults and tResults[UnitCommandResults.PROMOTIONS] then
    for _, item in pairs(tResults[UnitCommandResults.PROMOTIONS]) do offered[#offered + 1] = item end
end
if #offered == 0 then
    local okT, targets = pcall(UnitManager.GetCommandTargets, unit, UnitCommandTypes.PROMOTE)
    if okT and targets and targets[UnitCommandResults.PROMOTIONS] then
        for _, item in pairs(targets[UnitCommandResults.PROMOTIONS]) do offered[#offered + 1] = item end
    end
end"""


def build_unit_promotions_query(unit_index: int) -> str:
    """List the promotions the game offers a unit now (InGame context).

    Prints ``XP|xp|next_xp|promotion_count``. Below the XP threshold the game
    is not asked, so no PROMO lines are printed.
    """
    return f"""
local me = Game.GetLocalPlayer()
local unit = UnitManager.GetUnit(me, {unit_index})
if unit == nil then {_bail("ERR:UNIT_NOT_FOUND")} end
if unit:GetX() == -9999 then {_bail("ERR:UNIT_CONSUMED")} end
local typeIdx = unit:GetType()
if typeIdx == nil then {_bail("ERR:UNIT_NO_TYPE")} end
local info = GameInfo.Units[typeIdx]
local ut = info and info.UnitType or "UNKNOWN"
local promClass = info and info.PromotionClass or ""
print("UNIT|" .. {unit_index} .. "|" .. (unit:GetID() % 65536) .. "|" .. ut)
local exp = unit:GetExperience()
if exp == nil then {_bail("ERR:NO_EXPERIENCE|Unit has no experience object")} end
{_LUA_XP_THRESHOLD}
print("XP|" .. xp .. "|" .. xpNeeded .. "|" .. xpPromoCount)
if xp < xpNeeded then
    print("{SENTINEL}")
    return
end
{_LUA_PROMOTE_OFFERED}
for _, item in ipairs(offered) do
    local row = GameInfo.UnitPromotions[item]
    if row and not exp:HasPromotion(row.Index) then
        local name = Locale.Lookup(row.Name):gsub("|", "/")
        local desc = Locale.Lookup(row.Description):gsub("|", "/"):gsub("\\n", " ")
        print("PROMO|" .. row.UnitPromotionType .. "|" .. name .. "|" .. desc)
    end
end
print("{SENTINEL}")
"""


def build_promote_unit(unit_index: int, promotion_type: str) -> str:
    """Request a unit promotion the way the game UI does (InGame context).

    The value passed is one the unit panel lists (see _LUA_PROMOTE_OFFERED),
    sent as PARAM_PROMOTION_TYPE to RequestCommand. GameCore SetPromotion adds
    the promotion but never advances the unit level, so the game keeps
    offering one. The engine applies its own promotion heal.

    RequestCommand is queued: verify with build_unit_promotion_state in a
    later call. Prints ``OK:PROMOTE_REQUESTED|level|next_xp|had|damage|name``.
    """
    lua_ident(promotion_type, "promotion_type")
    return f"""
{_lua_get_unit(unit_index)}
if unit:GetX() == -9999 then {_bail("ERR:UNIT_CONSUMED")} end
local promo = GameInfo.UnitPromotions["{promotion_type}"]
if promo == nil then {_bail(f"ERR:PROMOTION_NOT_FOUND|{promotion_type}")} end
local exp = unit:GetExperience()
if exp == nil then {_bail("ERR:NO_EXPERIENCE|Unit has no experience object")} end
local had = exp:HasPromotion(promo.Index)
{_LUA_PROMOTE_OFFERED}
local value = nil
for _, item in ipairs(offered) do
    -- The game lists row indexes; match the hash too in case that changes.
    if item == promo.Index or item == promo.Hash then value = item end
end
if value == nil then
    if had then {_bail(f"ERR:ALREADY_HAS_PROMOTION|{promotion_type}")} end
    local names = {{}}
    for _, item in ipairs(offered) do
        local row = GameInfo.UnitPromotions[item]
        table.insert(names, row and row.UnitPromotionType or tostring(item))
    end
    local listed = #names > 0 and table.concat(names, ", ") or "none"
    {_bail_lua('"ERR:CANNOT_PROMOTE|{0} is not offered by the game. Offered: " .. listed'.format(promotion_type))}
end
local level = exp:GetLevel()
local nextXp = exp:GetExperienceForNextLevel()
local params = {{}}
params[UnitCommandTypes.PARAM_PROMOTION_TYPE] = value
UnitManager.RequestCommand(unit, UnitCommandTypes.PROMOTE, params)
local promoName = Locale.Lookup(promo.Name):gsub("|", "/")
print("OK:PROMOTE_REQUESTED|" .. level .. "|" .. nextXp .. "|" .. tostring(had) .. "|" .. unit:GetDamage() .. "|" .. promoName)
print("{SENTINEL}")
"""


def build_unit_promotion_state(unit_index: int, promotion_type: str) -> str:
    """Read whether a unit has a promotion, its level, next-level XP and damage (InGame)."""
    lua_ident(promotion_type, "promotion_type")
    return f"""
{_lua_get_unit(unit_index)}
local promo = GameInfo.UnitPromotions["{promotion_type}"]
if promo == nil then {_bail(f"ERR:PROMOTION_NOT_FOUND|{promotion_type}")} end
local exp = unit:GetExperience()
if exp == nil then {_bail("ERR:NO_EXPERIENCE|Unit has no experience object")} end
print("PROMO_STATE|" .. tostring(exp:HasPromotion(promo.Index)) .. "|" .. exp:GetLevel() .. "|" .. exp:GetExperienceForNextLevel() .. "|" .. unit:GetDamage())
print("{SENTINEL}")
"""


def parse_promote_requested(result: str) -> tuple[int, int, bool, int, str] | None:
    """Parse ``PROMOTE_REQUESTED|level|next_xp|had|damage|name`` (after the OK: prefix)."""
    parts = result.split("|")
    if len(parts) < 6 or parts[0] != "PROMOTE_REQUESTED":
        return None
    try:
        return (
            int(parts[1]),
            int(parts[2]),
            parts[3] == "true",
            int(parts[4]),
            "|".join(parts[5:]),
        )
    except ValueError:
        return None


def parse_unit_promotion_state(lines: list[str]) -> tuple[bool, int, int, int] | None:
    """Parse ``PROMO_STATE|has|level|next_xp|damage``."""
    for line in lines:
        if line.startswith("PROMO_STATE|"):
            parts = line.split("|")
            try:
                return parts[1] == "true", int(parts[2]), int(parts[3]), int(parts[4])
            except (IndexError, ValueError):
                return None
    return None


def build_city_states_query() -> str:
    """List known city-states with envoy info (InGame context)."""
    return """
local me = Game.GetLocalPlayer()
local pInfluence = Players[me]:GetInfluence()
local pDiplo = Players[me]:GetDiplomacy()
print("TOKENS|" .. pInfluence:GetTokensToGive())
local csTypeMap = {}
csTypeMap["LEADER_MINOR_CIV_SCIENTIFIC"] = "Scientific"
csTypeMap["LEADER_MINOR_CIV_CULTURAL"] = "Cultural"
csTypeMap["LEADER_MINOR_CIV_MILITARISTIC"] = "Militaristic"
csTypeMap["LEADER_MINOR_CIV_RELIGIOUS"] = "Religious"
csTypeMap["LEADER_MINOR_CIV_TRADE"] = "Trade"
csTypeMap["LEADER_MINOR_CIV_INDUSTRIAL"] = "Industrial"
for i = 0, 62 do
    if Players[i] and Players[i]:IsAlive() and Players[i]:IsMajor() == false and Players[i]:IsBarbarian() == false and pDiplo:HasMet(i) then
        local cfg = PlayerConfigurations[i]
        local name = Locale.Lookup(cfg:GetPlayerName())
        local leaderType = cfg:GetLeaderTypeName() or ""
        local csType = "Unknown"
        local leader = GameInfo.Leaders[leaderType]
        if leader and leader.InheritFrom then
            csType = csTypeMap[leader.InheritFrom] or leader.InheritFrom
        end
        local csInfluence = Players[i]:GetInfluence()
        local envoys = csInfluence:GetTokensReceived(me)
        local suzID = csInfluence:GetSuzerain() or -1
        local suzName = "None"
        if suzID >= 0 and suzID ~= 63 then
            local sCfg = PlayerConfigurations[suzID]
            if sCfg then suzName = Locale.Lookup(sCfg:GetCivilizationShortDescription()) end
        end
        local canSend = pInfluence:CanGiveTokensToPlayer(i) and "1" or "0"
        print("CS|" .. i .. "|" .. name:gsub("|","/") .. "|" .. csType .. "|" .. envoys .. "|" .. suzID .. "|" .. suzName:gsub("|","/") .. "|" .. canSend)
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_send_envoy(city_state_player_id: int) -> str:
    """Send an envoy to a city-state (InGame context)."""
    return f"""
local me = Game.GetLocalPlayer()
local pInfluence = Players[me]:GetInfluence()
if pInfluence:GetTokensToGive() <= 0 then {_bail("ERR:NO_ENVOYS|No envoy tokens available")} end
if not pInfluence:CanGiveTokensToPlayer({city_state_player_id}) then
    {_bail(f"ERR:CANNOT_SEND|Cannot send envoy to player {city_state_player_id}")}
end
local params = {{}}
params[PlayerOperations.PARAM_PLAYER_ONE] = {city_state_player_id}
params[PlayerOperations.PARAM_FLAGS] = 0
UI.RequestPlayerOperation(me, PlayerOperations.GIVE_INFLUENCE_TOKEN, params)
local cfg = PlayerConfigurations[{city_state_player_id}]
local name = cfg and Locale.Lookup(cfg:GetPlayerName()) or "Unknown"
print("OK:ENVOY_SENT|" .. name)
print("{SENTINEL}")
"""


def build_levy_military(city_state_player_id: int) -> str:
    """InGame: levy the military of a city-state we are suzerain of.

    As in CityStates.lua: Influence:CanLevyMilitary(cs), GetLevyMilitaryCost(cs),
    the city-state's GetLevyTurnLimit()/GetLevyTurnCounter(), then
    UI.RequestPlayerOperation(me, LEVY_MILITARY, {PARAM_PLAYER_ONE = cs}).
    Prints OK:SENT|name|cost|turns|cs_military_units|our_unit_ids_before|gold
    (ids comma-separated) so the readback can diff for the new units.
    """
    cs = lua_int(city_state_player_id, "player_id")
    return f"""
local me = Game.GetLocalPlayer()
local cs = {cs}
local pCS = Players[cs]
if pCS == nil or not pCS:IsAlive() then {_bail(f"ERR:NOT_FOUND|No living player {cs}")} end
local csInf = pCS:GetInfluence()
local okCS, isCS = pcall(function() return csInf:CanReceiveInfluence() end)
if not (okCS and isCS) then {_bail(f"ERR:NOT_CITY_STATE|Player {cs} is not a city-state")} end
local inf = Players[me]:GetInfluence()
local name = Locale.Lookup(PlayerConfigurations[cs]:GetCivilizationShortDescription()):gsub("|", "/")
local cost = inf:GetLevyMilitaryCost(cs) or 0
local turns = csInf:GetLevyTurnLimit() or 0
local gold = Players[me]:GetTreasury():GetGoldBalance()
local mil = 0
for _, u in pCS:GetUnits():Members() do
    local e = GameInfo.Units[u:GetType()]
    if e and ((e.Combat or 0) > 0 or (e.RangedCombat or 0) > 0) then mil = mil + 1 end
end
if not inf:CanLevyMilitary(cs) then
    local why = {{}}
    local suz = -1
    pcall(function() suz = csInf:GetSuzerain() end)
    if suz ~= me then why[#why + 1] = "we are not its suzerain" end
    -- Cost reads 0 while a levy is active, so show turns left instead (UnitFlagManager.lua)
    local okA, counter = pcall(function() return csInf:GetLevyTurnCounter() end)
    local active = okA and counter ~= nil and counter >= 0
    if active then
        local left = turns - counter
        why[#why + 1] = "a levy is already active" .. (left > 0 and (" (" .. left .. " turns left)") or "")
    end
    if gold < cost then why[#why + 1] = "need " .. cost .. " gold, have " .. math.floor(gold) end
    local okW, war = pcall(function() return Players[me]:GetDiplomacy():IsAtWarWith(cs) end)
    if okW and war then why[#why + 1] = "we are at war with it" end
    if #why == 0 then why[1] = "the game refused it" end
    local tail = active and "" or (". Cost " .. cost .. " gold, lasts " .. turns .. " turns")
    {_bail_lua('"ERR:CANNOT_LEVY|" .. name .. ": " .. table.concat(why, "; ") .. tail')}
end
local ids = {{}}
for _, u in Players[me]:GetUnits():Members() do ids[#ids + 1] = tostring(u:GetID()) end
local before = table.concat(ids, ",")
local params = {{}}
params[PlayerOperations.PARAM_PLAYER_ONE] = cs
UI.RequestPlayerOperation(me, PlayerOperations.LEVY_MILITARY, params)
print("OK:SENT|" .. name .. "|" .. cost .. "|" .. turns .. "|" .. mil .. "|" .. before .. "|" .. math.floor(gold))
print("{SENTINEL}")
"""


def build_levy_cost_query(city_state_player_id: int) -> str:
    """InGame: LEVYCOST|cost, the same GetLevyMilitaryCost(cs) the levy uses (CityStates.lua)."""
    cs = lua_int(city_state_player_id, "player_id")
    return f"""
local me = Game.GetLocalPlayer()
print("LEVYCOST|" .. Players[me]:GetInfluence():GetLevyMilitaryCost({cs}))
print("{SENTINEL}")
"""


def parse_levy_cost(lines: list[str]) -> int | None:
    for line in lines:
        p = line.split("|")
        if p[0] == "LEVYCOST" and len(p) >= 2:
            try:
                return int(float(p[1]))
            except ValueError:
                return None
    return None


def build_levy_readback(city_state_player_id: int) -> str:
    """InGame: LEVY|gold then UNIT|id|name|x|y for each of our units on the map.

    The caller diffs the ids against the ones listed before the levy.
    """
    lua_int(city_state_player_id, "player_id")
    return f"""
local me = Game.GetLocalPlayer()
print("LEVY|" .. math.floor(Players[me]:GetTreasury():GetGoldBalance()))
for _, u in Players[me]:GetUnits():Members() do
    if u:GetX() >= 0 then
        local n = Locale.Lookup(u:GetName()):gsub("|", "/")
        print("UNIT|" .. u:GetID() .. "|" .. n .. "|" .. u:GetX() .. "|" .. u:GetY())
    end
end
print("{SENTINEL}")
"""


def parse_levy_readback(lines: list[str]) -> dict:
    """{"gold": int | None, "units": [(unit_id, name, x, y)]}."""
    gold: int | None = None
    units: list[tuple[int, str, int, int]] = []
    for line in lines:
        p = line.split("|")
        try:
            if p[0] == "LEVY" and len(p) >= 2:
                gold = int(p[1])
            elif p[0] == "UNIT" and len(p) >= 5:
                units.append((int(p[1]), p[2], int(p[3]), int(p[4])))
        except ValueError:
            continue
    return {"gold": gold, "units": units}


def build_unit_upgrade_query(unit_index: int) -> str:
    """Check if a unit can upgrade and get cost/target info (InGame context)."""
    return f"""
{_lua_get_unit(unit_index)}
local info = GameInfo.Units[unit:GetType()]
local ut = info and info.UnitType or "UNKNOWN"
local params = {{}}
local canUpgrade, upgradeResult = UnitManager.CanStartCommand(unit, UnitCommandTypes.UPGRADE, params, true)
local upgCol = info.UpgradeUnitCollection
local upgradeType = ""
if upgCol and #upgCol > 0 then upgradeType = upgCol[1].UpgradeUnit or "" end
if not canUpgrade then
    local reasons = ""
    if upgradeResult then
        for _, v in pairs(upgradeResult) do
            if type(v) == "table" then
                for _, reason in pairs(v) do
                    if type(reason) == "string" then
                        local clean = reason:gsub("%[ICON_[^%]]*%]", ""):gsub("%s+", " ")
                        reasons = reasons .. (reasons ~= "" and "; " or "") .. clean
                    end
                end
            end
        end
    end
    local suffix = upgradeType ~= "" and (" -> " .. upgradeType) or ""
    local msg = ut .. suffix .. (reasons ~= "" and (" | " .. reasons) or " | cannot upgrade (missing tech, resources, gold, or no path)")
    {_bail_lua('"ERR:CANNOT_UPGRADE|" .. msg')}
end
if upgradeType == "" then {_bail_lua('"ERR:NO_UPGRADE_PATH|" .. ut .. " has no upgrade"')} end
local upInfo = GameInfo.Units[upgradeType]
local upName = upInfo and Locale.Lookup(upInfo.Name) or upgradeType
local gold = Players[me]:GetTreasury():GetGoldBalance()
local cost = 0
pcall(function() cost = unit:GetUpgradeCost() end)
print("UPGRADE|" .. ut .. "|" .. upgradeType .. "|" .. upName:gsub("|","/") .. "|" .. math.floor(cost) .. "|" .. math.floor(gold))
print("{SENTINEL}")
"""


def build_upgrade_unit(unit_index: int) -> str:
    """Execute unit upgrade (InGame context)."""
    return f"""
{_lua_get_unit(unit_index)}
local info = GameInfo.Units[unit:GetType()]
local ut = info and info.UnitType or "UNKNOWN"
local upgCol = info and info.UpgradeUnitCollection
local upType = (upgCol and #upgCol > 0) and upgCol[1].UpgradeUnit or ""
local params = {{}}
local canUpgrade, upgradeResult = UnitManager.CanStartCommand(unit, UnitCommandTypes.UPGRADE, params, true)
if not canUpgrade then
    local cost = 0
    pcall(function() cost = unit:GetUpgradeCost() end)
    local gold = Players[me]:GetTreasury():GetGoldBalance()
    local detail = ut
    if upType ~= "" then detail = detail .. " -> " .. upType end
    detail = detail .. " | cost:" .. math.floor(cost) .. "g have:" .. math.floor(gold) .. "g"
    if upgradeResult then
        for _, v in pairs(upgradeResult) do
            if type(v) == "table" then
                for _, reason in pairs(v) do
                    if type(reason) == "string" then
                        local clean = reason:gsub("%[ICON_[^%]]*%]", ""):gsub("%s+", " ")
                        detail = detail .. " | " .. clean
                    end
                end
            end
        end
    end
    {_bail_lua('"ERR:CANNOT_UPGRADE|" .. detail')}
end
if upType == "" then upType = "UNKNOWN" end
UnitManager.RequestCommand(unit, UnitCommandTypes.UPGRADE, params)
print("OK:UPGRADED|" .. ut .. " -> " .. upType)
print("{SENTINEL}")
"""


def build_dedications_query() -> str:
    """Read current era age, available dedications, and active ones."""
    return (
        _require_feature("dedications")
        + """
local me = Game.GetLocalPlayer()
local pEras = Game.GetEras()
local age = "Normal"
if pEras:HasHeroicGoldenAge(me) then age = "Heroic"
elseif pEras:HasGoldenAge(me) then age = "Golden"
elseif pEras:HasDarkAge(me) then age = "Dark" end
local era = pEras:GetCurrentEra()
local darkT = pEras:GetPlayerDarkAgeThreshold(me) or 0
local goldT = pEras:GetPlayerGoldenAgeThreshold(me) or 0
local allowed = pEras:GetPlayerNumAllowedCommemorations(me)
local score = pEras:GetPlayerCurrentScore(me)
print("STATUS|" .. age .. "|" .. era .. "|" .. score .. "|" .. darkT .. "|" .. goldT .. "|" .. allowed)
-- Active commemorations
local active = pEras:GetPlayerActiveCommemorations(me)
if active then
    for _, a in ipairs(active) do
        local row = GameInfo.CommemorationTypes[a]
        if row then print("ACTIVE|" .. row.CommemorationType) end
    end
end
-- Available choices
local choices = pEras:GetPlayerCommemorateChoices(me)
if choices then
    for _, idx in ipairs(choices) do
        local row = GameInfo.CommemorationTypes[idx]
        if row then
            local norm = row.NormalAgeBonusDescription and Locale.Lookup(row.NormalAgeBonusDescription) or ""
            local gold = row.GoldenAgeBonusDescription and Locale.Lookup(row.GoldenAgeBonusDescription) or ""
            local dark = row.DarkAgeBonusDescription and Locale.Lookup(row.DarkAgeBonusDescription) or ""
            print("CHOICE|" .. idx .. "|" .. row.CommemorationType .. "|" .. norm .. "|" .. gold .. "|" .. dark)
        end
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)
    )


def build_choose_dedication(dedication_index: int) -> str:
    """Select a dedication/commemoration by its index."""
    return f"""
{_require_feature("dedications")}
local me = Game.GetLocalPlayer()
local pEras = Game.GetEras()
local allowed = pEras:GetPlayerNumAllowedCommemorations(me)
if allowed <= 0 then {_bail("ERR:NO_DEDICATION_NEEDED|No dedication selection required (already chosen or not available)")} end
local row = GameInfo.CommemorationTypes[{dedication_index}]
if not row then {_bail(f"ERR:INVALID_INDEX|Dedication index {dedication_index} not found")} end
local params = {{}}
params[PlayerOperations.PARAM_COMMEMORATION_TYPE] = {dedication_index}
UI.RequestPlayerOperation(me, PlayerOperations.COMMEMORATE, params)
print("OK:DEDICATION_CHOSEN|" .. row.CommemorationType)
print("{SENTINEL}")
"""


def build_available_governments_query() -> str:
    """List unlocked governments with slot info (InGame context)."""
    return """
local me = Game.GetLocalPlayer()
local pCulture = Players[me]:GetCulture()
local curGov = pCulture:GetCurrentGovernment()
for row in GameInfo.Governments() do
    local unlocked = pCulture:IsGovernmentUnlocked(row.Index)
    if unlocked then
        local isCurrent = (row.Index == curGov)
        local slots = {}
        for slotRow in GameInfo.Government_SlotCounts() do
            if slotRow.GovernmentType == row.GovernmentType then
                for i = 1, slotRow.NumSlots do
                    table.insert(slots, slotRow.GovernmentSlotType)
                end
            end
        end
        local slotStr = table.concat(slots, ",")
        local name = Locale.Lookup(row.Name)
        local bonus = ""
        if row.BonusType then
            local bRow = GameInfo.GovernmentBonuses and GameInfo.GovernmentBonuses[row.BonusType]
            if bRow then bonus = Locale.Lookup(bRow.Description or "") end
        end
        local tag = isCurrent and "CURRENT" or "AVAILABLE"
        print("GOV|" .. row.GovernmentType .. "|" .. row.Index .. "|" .. tag .. "|" .. name .. "|" .. slotStr .. "|" .. bonus)
    end
end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_change_government(gov_type: str) -> str:
    """Switch government type (InGame context)."""
    lua_ident(gov_type, "government_type")
    return f"""
local me = Game.GetLocalPlayer()
local pCulture = Players[me]:GetCulture()
local row = GameInfo.Governments["{gov_type}"]
if row == nil then {_bail(f"ERR:GOV_NOT_FOUND|{gov_type}")} end
if not pCulture:IsGovernmentUnlocked(row.Index) then {_bail(f"ERR:GOV_LOCKED|{gov_type} is not unlocked")} end
if row.Index == pCulture:GetCurrentGovernment() then {_bail(f"ERR:ALREADY_CURRENT|{gov_type} is already your government")} end
pCulture:SetGovernmentChangeConsidered(true)
pCulture:RequestChangeGovernment(row.Index)
print("OK:GOVERNMENT_CHANGED|{gov_type}|" .. Locale.Lookup(row.Name))
print("{SENTINEL}")
"""


def parse_policies_response(lines: list[str]) -> GovernmentStatus:
    """Parse GOV|, SLOT|, AVAIL| lines from build_policies_query."""
    gov_name = "None"
    gov_type = "NONE"
    slots: list[PolicySlot] = []
    available: list[PolicyInfo] = []
    change: dict | None = None

    for line in lines:
        if line.startswith("GOV|"):
            parts = line.split("|")
            if len(parts) >= 4:
                gov_type = parts[1]
                gov_name = parts[2]
        elif line.startswith("SLOT|"):
            parts = line.split("|")
            if len(parts) >= 5:
                policy_type = None if parts[3] == "NONE" else parts[3]
                policy_name = None if parts[4] == "Empty" else parts[4]
                slots.append(
                    PolicySlot(
                        slot_index=int(parts[1]),
                        slot_type=parts[2],
                        current_policy=policy_type,
                        current_policy_name=policy_name,
                        obsolete_by=parts[5] if len(parts) >= 6 else "",
                        exclusive_to=(
                            [g for g in parts[6].split(",") if g] if len(parts) >= 7 else []
                        ),
                    )
                )
        elif line.startswith("POLCHANGE|"):
            change = _parse_policy_change(line.split("|")[1:])
        elif line.startswith("AVAIL|"):
            parts = line.split("|")
            if len(parts) >= 5:
                available.append(
                    PolicyInfo(
                        policy_type=parts[1],
                        name=parts[2],
                        description=parts[3],
                        slot_type=parts[4],
                        obsolete_by=parts[5] if len(parts) >= 6 else "",
                        exclusive_to=(
                            [g for g in parts[6].split(",") if g] if len(parts) >= 7 else []
                        ),
                        slottable=parts[7] != "0" if len(parts) >= 8 else True,
                    )
                )

    return GovernmentStatus(
        government_name=gov_name,
        government_type=gov_type,
        slots=slots,
        available_policies=available,
        change=change,
    )


def _parse_policy_change(p: list[str]) -> dict:
    """civic_done, gov_changed, change_made (bool or None), cost, slots_open (int or None)."""

    def b(v: str) -> bool | None:
        return {"1": True, "0": False, "true": True, "false": False}.get(v.strip().lower())

    def n(v: str) -> int | None:
        try:
            return int(float(v))
        except ValueError:
            return None

    p = (p + ["?"] * 5)[:5]
    return {
        "civic_done": b(p[0]),
        "gov_changed": b(p[1]),
        "change_made": b(p[2]),
        "cost": n(p[3]),
        "slots_open": n(p[4]),
    }


def policy_change_free(change: dict | None) -> bool | None:
    """True when re-slotting cards costs nothing this turn, None if unknown.

    The unlock cost decides: 0 is free even after a change was made (the game
    UI hides its buttons then, but set_policies still applies; live-tested),
    a positive cost is not free, an unreadable cost is unknown.
    """
    if not change:
        return None
    cost = change.get("cost")
    if cost is None:
        return None
    return cost == 0


def parse_governors_response(lines: list[str]) -> GovernorStatus:
    """Parse STATUS|, APPOINTED|, GOV_PROMO|, AVAILABLE| lines from build_governors_query."""
    raise_if_unsupported(lines)
    pts_avail = 0
    pts_spent = 0
    can_appoint = False
    appointed: list[AppointedGovernor] = []
    available: list[GovernorInfo] = []
    # Collect promotions keyed by governor_type, then attach after
    promos_by_gov: dict[str, list[GovernorPromotion]] = {}

    for line in lines:
        if line.startswith("STATUS|"):
            parts = line.split("|")
            if len(parts) >= 4:
                pts_total = int(parts[1])
                pts_spent = int(parts[2])
                pts_avail = pts_total - pts_spent
                can_appoint = parts[3] == "1"
        elif line.startswith("APPOINTED|"):
            parts = line.split("|")
            if len(parts) >= 7:
                appointed.append(
                    AppointedGovernor(
                        governor_type=parts[1],
                        name=parts[2],
                        assigned_city_id=int(parts[4]),
                        assigned_city_name=parts[5],
                        is_established=parts[6] == "1",
                        turns_to_establish=int(parts[7]) if len(parts) >= 8 else 0,
                    )
                )
        elif line.startswith("GOV_PROMO|"):
            parts = line.split("|")
            if len(parts) >= 5:
                gov_type = parts[1]
                promos_by_gov.setdefault(gov_type, []).append(
                    GovernorPromotion(
                        promotion_type=parts[2],
                        name=parts[3],
                        description=parts[4],
                        level=int(parts[5]) if len(parts) > 5 else 0,
                        column=int(parts[6]) if len(parts) > 6 else 0,
                    )
                )
        elif line.startswith("AVAILABLE|"):
            parts = line.split("|")
            if len(parts) >= 4:
                available.append(
                    GovernorInfo(
                        governor_type=parts[1],
                        name=parts[2],
                        title=parts[3],
                        description=parts[4] if len(parts) > 4 else "",
                    )
                )

    # Attach promotions to their governors
    for gov in appointed:
        gov.available_promotions = promos_by_gov.get(gov.governor_type, [])

    # Attach promotions to available governors, split out base ability
    for gov in available:
        all_promos = promos_by_gov.get(gov.governor_type, [])
        for p in all_promos:
            if p.level == 0:
                gov.base_ability = p.name
                gov.base_ability_desc = p.description
            else:
                gov.promotions.append(p)

    return GovernorStatus(
        points_available=pts_avail,
        points_spent=pts_spent,
        can_appoint=can_appoint,
        appointed=appointed,
        available_to_appoint=available,
        societies=parse_society_lines(lines),
    )


def parse_unit_promotions_response(lines: list[str]) -> UnitPromotionStatus:
    """Parse UNIT|, XP|, and PROMO| lines from build_unit_promotions_query."""
    unit_id = 0
    unit_index = 0
    unit_type = "UNKNOWN"
    promotions: list[PromotionOption] = []
    xp = 0
    xp_needed = 0
    promotion_count = 0

    for line in lines:
        if line.startswith("ERR:"):
            raise ValueError(line[4:])
        if line.startswith("UNIT|"):
            parts = line.split("|")
            if len(parts) >= 4:
                unit_id = int(parts[1])
                unit_index = int(parts[2])
                unit_type = parts[3]
        elif line.startswith("XP|"):
            parts = line.split("|")
            if len(parts) >= 4:
                xp = _int(parts[1])
                xp_needed = _int(parts[2])
                promotion_count = int(parts[3])
        elif line.startswith("PROMO|"):
            parts = line.split("|")
            if len(parts) >= 4:
                promotions.append(
                    PromotionOption(
                        promotion_type=parts[1],
                        name=parts[2],
                        description=parts[3],
                    )
                )

    return UnitPromotionStatus(
        unit_id=unit_id,
        unit_index=unit_index,
        unit_type=unit_type,
        promotions=promotions,
        xp=xp,
        xp_needed=xp_needed,
        promotion_count=promotion_count,
    )


def parse_city_states_response(lines: list[str]) -> EnvoyStatus:
    """Parse TOKENS| and CS| lines from build_city_states_query."""
    tokens = 0
    city_states: list[CityStateInfo] = []

    for line in lines:
        if line.startswith("TOKENS|"):
            tokens = int(line.split("|")[1])
        elif line.startswith("CS|"):
            parts = line.split("|")
            if len(parts) >= 8:
                city_states.append(
                    CityStateInfo(
                        player_id=int(parts[1]),
                        name=parts[2],
                        city_state_type=parts[3],
                        envoys_sent=int(parts[4]),
                        suzerain_id=int(parts[5]),
                        suzerain_name=parts[6],
                        can_send_envoy=parts[7] == "1",
                    )
                )

    return EnvoyStatus(tokens_available=tokens, city_states=city_states)


def parse_dedications_response(lines: list[str]) -> DedicationStatus:
    """Parse STATUS|, ACTIVE|, and CHOICE| lines from build_dedications_query."""
    raise_if_unsupported(lines)
    age_type = "Normal"
    era = 0
    era_score = 0
    dark_threshold = 0
    golden_threshold = 0
    selections_allowed = 0
    active: list[str] = []
    choices: list[DedicationChoice] = []

    for line in lines:
        if line.startswith("STATUS|"):
            parts = line.split("|")
            if len(parts) >= 7:
                age_type = parts[1]
                era = int(parts[2])
                era_score = int(parts[3])
                dark_threshold = int(parts[4])
                golden_threshold = int(parts[5])
                selections_allowed = int(parts[6])
        elif line.startswith("ACTIVE|"):
            active.append(line.split("|", 1)[1])
        elif line.startswith("CHOICE|"):
            parts = line.split("|", 5)
            if len(parts) >= 6:
                choices.append(
                    DedicationChoice(
                        index=int(parts[1]),
                        name=parts[2],
                        normal_desc=parts[3],
                        golden_desc=parts[4],
                        dark_desc=parts[5],
                    )
                )

    return DedicationStatus(
        age_type=age_type,
        era=era,
        era_score=era_score,
        dark_threshold=dark_threshold,
        golden_threshold=golden_threshold,
        selections_allowed=selections_allowed,
        active=active,
        choices=choices,
    )
