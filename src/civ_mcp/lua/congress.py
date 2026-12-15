"""World Congress domain: Lua builders and parsers."""

from __future__ import annotations

import re

from civ_mcp.lua._helpers import (
    SENTINEL,
    _bail,
    _bail_lua,
    _require_feature,
    lua_int,
    lua_str,
    raise_if_unsupported,
)
from civ_mcp.lua.models import CongressProposal, CongressResolution, WorldCongressStatus


_TARGET_NAME_RE = re.compile(r"[A-Za-z0-9_]+")


def _wc_target_literal(value: object) -> str:
    """Lua literal for a vote target: an integer, or a plain identifier string.

    Non-player resolutions (e.g. a MinorCivBonusType) are matched by their
    string value in the handler, so names like LOC_MINOR_CIV_RELIGIOUS_TRAIT_NAME
    must get through. Anything that is not a number or a plain identifier is
    rejected.
    """
    if isinstance(value, str) and _TARGET_NAME_RE.fullmatch(value):
        try:
            return str(lua_int(value, "target"))
        except ValueError:
            return lua_str(value)
    return str(lua_int(value, "target"))

# Shared Lua for special-session proposals. No braces to escape (plain string).
# Proposals come keyed by category; each category lists ProposalsOfType.
_LUA_PROPOSAL_HELPERS = """
-- The proposals table (category hash -> {ProposalsOfType, FavorCost?}), or nil
-- when the game gives none (nil result or an error).
local function getRawProposals(wc, me)
    local ok, props = pcall(function() return wc:GetProposals(me) end)
    if ok then return props end
    return nil
end
local function getAgenda(wc, me)
    local props = getRawProposals(wc, me)
    if props and props.Proposals then return props.Proposals end
    return nil
end
-- Walk an agenda snapshot; callers fetch it once and reuse it.
local function forEachIn(cats, fn)
    if not cats then return end
    for _, cat in pairs(cats) do
        for _, prop in pairs(cat.ProposalsOfType or {}) do fn(prop, cat) end
    end
end
-- Same key for display and lookup (nil sender/target -> -1)
local function propSender(prop) return prop.Sender or -1 end
local function propTarget(prop) return prop.Target or -1 end
local function propKey(prop) return propSender(prop) .. ":" .. propTarget(prop) end
-- Up/down allowed, and whether the restriction could not be read (fail closed).
-- 0 and -1 mean no restriction, as the popup's blocker lookup treats them.
local function voteRights(prop)
    local canUp, canDown, unknown = true, true, false
    local vr = prop.VotingRestriction
    if vr ~= nil and vr ~= 0 and vr ~= -1 then
        local ok, blk = pcall(function() return GameInfo.VotingBlockers[vr] end)
        if ok and blk then
            if blk.NoUpvote then canUp = false end
            if blk.NoDownvote then canDown = false end
        else
            canUp, canDown, unknown = false, false, true
        end
    end
    if prop.Disabled then canUp, canDown, unknown = false, false, false end
    return canUp, canDown, unknown
end
local function isEmergency(prop)
    return prop.EmergencyType ~= nil or tostring(prop.TypeName or ""):find("^WC_EMERGENCY") ~= nil
end
-- "yes": hostile emergency (a yes vote joins the war on the target).
-- "no": only when the game data says Hostile=false, or (when not strict) the
-- proposal is not an emergency. Strict is for special sessions, where every
-- proposal is an emergency even if its type fields are missing.
-- "unknown": terms could not be read; treated as war.
local function warRisk(prop, strict)
    local risk = "unknown"
    pcall(function()
        local def = GameInfo.EmergencyAlliances[prop.EmergencyType]
        local meta = def and GameInfo.Emergencies_XP2[def.EmergencyType]
        if meta and meta.Hostile == true then risk = "yes"
        elseif meta and meta.Hostile == false then risk = "no" end
    end)
    if risk == "unknown" and not strict and not isEmergency(prop) then risk = "no" end
    return risk
end
"""


def build_world_congress_query() -> str:
    """Get World Congress status, resolutions, and proposals (InGame context)."""
    return f"""
{_require_feature("world_congress")}
local me = Game.GetLocalPlayer()
local pDiplo = Players[me]:GetDiplomacy()
local wc = Game.GetWorldCongress()
if not wc then {_bail("ERR:NO_WORLD_CONGRESS|World Congress not available yet")} end
local inSession = wc:IsInSession()
local special = false
-- The popup opens on these turn segments (WorldCongressPopup.lua CheckShouldOpen).
-- Stage 2 is a special session (emergency proposals).
pcall(function()
    local seg = Game.GetCurrentTurnSegment()
    if seg == DB.MakeHash("TURNSEG_WORLDCONGRESS_1") or seg == DB.MakeHash("TURNSEG_WORLDCONGRESS_2") then
        inSession = true
    end
    if seg == DB.MakeHash("TURNSEG_WORLDCONGRESS_2") then special = true end
end)
-- Any live notification, not just the first blocker (UNITS can outrank it)
local sessionBlocked = false
pcall(function()
    local want = EndTurnBlockingTypes.ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION
    for _, nid in ipairs(NotificationManager.GetList(me) or {{}}) do
        local e = NotificationManager.Find(me, nid)
        if e and not e:IsDismissed() and e:GetEndTurnBlocking() == want then sessionBlocked = true end
    end
end)
{_LUA_PROPOSAL_HELPERS}
local function clean(s)
    s = tostring(s or "")
    s = s:gsub("[|~\\r\\n]", " ")
    return s
end
-- The Congress convenes from WORLD_CONGRESS_INITIAL_ERA (Medieval); the game's
-- own UI gates on the same value, so an earlier countdown is not a session.
local convened = true
pcall(function()
    convened = Game.GetEras():GetCurrentEra() >= GlobalParameters.WORLD_CONGRESS_INITIAL_ERA
end)
local meeting = wc:GetMeetingStatus()
local turnsLeft = meeting and meeting.TurnsLeft or -1
if not convened and not inSession then turnsLeft = -1 end
local favor = Players[me]:GetFavor()
local costs = wc:GetVotesandFavorCost(me)
local maxVotes = costs.MaxVotes or 5
local costStr = ""
for i = 0, maxVotes do
    if i > 0 then costStr = costStr .. "," end
    costStr = costStr .. tostring(costs[i] or 0)
end
print("WC_STATUS|" .. tostring(inSession) .. "|" .. turnsLeft .. "|" .. favor .. "|" .. maxVotes .. "|" .. costStr)
if special or sessionBlocked then
    print("WC_SESSION|" .. (special and "1" or "0") .. "|" .. (sessionBlocked and "1" or "0"))
end
-- Same call as WorldCongressPopup: with the local player it returns this
-- session's resolutions while in session.
local ress = wc:GetResolutions(me)
if ress then
    for _, res in ipairs(ress) do
        local rType = res.Type
        local gRes = nil
        for row in GameInfo.Resolutions() do
            if row.Hash == rType then gRes = row end
        end
        local typeName = gRes and gRes.ResolutionType or ("HASH_" .. tostring(rType))
        local name = gRes and Locale.Lookup(gRes.Name) or "Unknown"
        local targetKind = gRes and (gRes.TargetKind or "") or ""
        local effectA = gRes and gRes.Effect1Description and Locale.Lookup(gRes.Effect1Description) or ""
        local effectB = gRes and gRes.Effect2Description and Locale.Lookup(gRes.Effect2Description) or ""
        local isPassed = "0"
        local winner = -1
        local chosen = ""
        -- IsNew=false rows are last session's results, not up for a vote
        if not inSession or res.IsNew == false or res.IsNew == 0 then
            isPassed = "1"
            winner = res.Winner or -1
            -- Winner isn't the option index; ChosenOption is the winning effect's text key
            if gRes and res.ChosenOption then
                if res.ChosenOption == gRes.Effect1Description then winner = 0
                elseif res.ChosenOption == gRes.Effect2Description then winner = 1 end
            end
            if res.ChosenThing then
                if res.TargetType == "PlayerType" then
                    local pid = tonumber(res.ChosenThing)
                    if pid and PlayerConfigurations[pid] and (pid == me or pDiplo:HasMet(pid)) then
                        chosen = Locale.Lookup(PlayerConfigurations[pid]:GetCivilizationShortDescription())
                        if pid == me then chosen = chosen .. " (you)" end
                    else
                        chosen = "Unmet Player"
                    end
                else
                    chosen = Locale.Lookup(res.ChosenThing)
                end
            end
        end
        local targets = ""
        if res.PossibleTargets then
            local isPlayerType = (res.TargetType == "PlayerType")
            for ti, tgt in ipairs(res.PossibleTargets) do
                if ti > 1 then targets = targets .. "~" end
                local tName = ""
                local tId = tostring(ti - 1)  -- 0-based index as fallback ID
                if isPlayerType then
                    -- PlayerType: targets are player IDs (numbers)
                    local pid = tonumber(tgt)
                    tId = tostring(pid or (ti - 1))
                    if pid and PlayerConfigurations[pid] and (pid == me or pDiplo:HasMet(pid)) then
                        tName = Locale.Lookup(PlayerConfigurations[pid]:GetCivilizationShortDescription())
                        if pid == me then tName = tName .. " (you)" end
                    else
                        tName = "Unmet Player"
                    end
                else
                    -- Other types (District, Yield, etc.): targets are LOC key strings
                    local ok, resolved = pcall(Locale.Lookup, tostring(tgt))
                    if ok and resolved then tName = resolved
                    else tName = tostring(tgt) end
                end
                targets = targets .. tId .. ":" .. tName
            end
        end
        effectA = effectA:gsub("|", "/"):gsub("~", "-")
        effectB = effectB:gsub("|", "/"):gsub("~", "-")
        name = name:gsub("|", "/"):gsub("~", "-")
        chosen = chosen:gsub("|", "/"):gsub("~", "-")
        print("WC_RES|" .. rType .. "|" .. typeName .. "|" .. name .. "|" .. targetKind .. "|" .. effectA .. "|" .. effectB .. "|" .. isPassed .. "|" .. winner .. "|" .. chosen .. "|" .. targets)
    end
end
if inSession then
    local function pName(pid)
        if pid == nil or pid < 0 or not PlayerConfigurations[pid] then return "Unknown" end
        if pid ~= me and not pDiplo:HasMet(pid) then return "Unmet Player" end
        return Locale.Lookup(PlayerConfigurations[pid]:GetCivilizationShortDescription())
    end
    -- Older list shape (SenderID/TargetID rows), kept for rulesets that return it
    local flat = getRawProposals(wc, me)
    if flat and flat.Proposals == nil then
        for _, prop in ipairs(flat) do
            local sid = prop.SenderID or -1
            local tid = prop.TargetID or -1
            local sName = sid >= 0 and Locale.Lookup(PlayerConfigurations[sid]:GetCivilizationShortDescription()) or "Unknown"
            local tName = tid >= 0 and Locale.Lookup(PlayerConfigurations[tid]:GetCivilizationShortDescription()) or "Unknown"
            local desc = prop.Description and Locale.Lookup(prop.Description) or ""
            print("WC_PROP|" .. sid .. "|" .. clean(sName) .. "|" .. tid .. "|" .. clean(tName) .. "|" .. tostring(prop.Type or 0) .. "|" .. clean(desc))
        end
    end
    forEachIn(flat and flat.Proposals, function(prop)
        local sid = propSender(prop)
        local tid = propTarget(prop)
        local tName = pName(tid)
        local canUp, canDown = voteRights(prop)
        local name, desc = "", ""
        pcall(function() name = Locale.Lookup(prop.Name, tName) end)
        pcall(function() desc = Locale.Lookup(prop.Description, tName) end)
        local risk = warRisk(prop, special)
        local eName, eGoal, eBuffs, eTurns = "", "", "", -1
        pcall(function()
            local em = Game.GetEmergencyManager():GetSingleEmergency(tid, prop.EmergencyType)
            if em then
                eName = Locale.Lookup(em.NameText)
                eGoal = em.GoalDescription or em.ShortGoalDescription or ""
                eBuffs = em.ExtraBuffs or ""
                eTurns = em.TurnsLeft or -1
            end
        end)
        print("WC_PROP|" .. sid .. "|" .. clean(pName(sid)) .. "|" .. tid .. "|" .. clean(tName)
            .. "|" .. tostring(prop.Type or 0) .. "|" .. clean(desc)
            .. "|" .. clean(prop.TypeName) .. "|" .. clean(name)
            .. "|" .. (canUp and "1" or "0") .. "|" .. (canDown and "1" or "0")
            .. "|" .. (risk == "yes" and "1" or risk == "no" and "0" or "?") .. "|" .. clean(eName) .. "|" .. clean(eGoal)
            .. "|" .. clean(eBuffs) .. "|" .. eTurns)
    end)
end
print("{SENTINEL}")
"""


def parse_world_congress_response(lines: list[str]) -> WorldCongressStatus:
    """Parse WC_STATUS / WC_RES / WC_PROP lines into WorldCongressStatus."""
    raise_if_unsupported(lines)
    status = WorldCongressStatus(
        is_in_session=False,
        turns_until_next=-1,
        favor=0,
        max_votes=5,
        favor_costs=[],
        resolutions=[],
        proposals=[],
    )
    for line in lines:
        if line.startswith("WC_STATUS|"):
            parts = line.split("|")
            status.is_in_session = parts[1] == "true"
            status.turns_until_next = int(parts[2])
            status.favor = int(parts[3])
            status.max_votes = int(parts[4])
            if len(parts) > 5 and parts[5]:
                status.favor_costs = [int(x) for x in parts[5].split(",")]

        elif line.startswith("WC_SESSION|"):
            parts = line.split("|")
            status.special_session = parts[1] == "1"
            status.session_blocked = len(parts) > 2 and parts[2] == "1"
        elif line.startswith("WC_RES|"):
            parts = line.split("|")
            targets = parts[10].split("~") if len(parts) > 10 and parts[10] else []
            status.resolutions.append(
                CongressResolution(
                    resolution_type=parts[2],
                    resolution_hash=int(parts[1]),
                    name=parts[3],
                    target_kind=parts[4],
                    effect_a=parts[5],
                    effect_b=parts[6],
                    possible_targets=targets,
                    is_passed=parts[7] == "1",
                    winner=int(parts[8]),
                    chosen_thing=parts[9],
                )
            )
        elif line.startswith("WC_PROP|"):
            parts = line.split("|")

            def field(i: int, default: str = "") -> str:
                return parts[i] if len(parts) > i else default

            status.proposals.append(
                CongressProposal(
                    sender_id=int(parts[1]),
                    sender_name=parts[2],
                    target_id=int(parts[3]),
                    target_name=parts[4],
                    proposal_type=int(parts[5]),
                    description=field(6),
                    type_name=field(7),
                    name=field(8),
                    can_upvote=field(9, "1") == "1",
                    can_downvote=field(10, "1") == "1",
                    hostile=field(11) == "1",
                    hostile_unknown=field(11) == "?",
                    emergency_name=field(12),
                    emergency_goal=field(13),
                    emergency_buffs=field(14),
                    emergency_turns_left=int(field(15, "-1") or -1),
                )
            )
    return status


def build_wc_rival_favor_query() -> str:
    """Favor of each met, living major rival, for vote sizing (InGame context).

    Its own query so build_world_congress_query's output stays as it was.
    Prints ``WC_RIVAL|pid|name|favor`` per rival (not us, city-states or barbarians).
    """
    return f"""
{_require_feature("world_congress")}
local me = Game.GetLocalPlayer()
local pDiplo = Players[me]:GetDiplomacy()
for pid = 0, 62 do
    pcall(function()
        local p = Players[pid]
        if pid ~= me and p and p:IsMajor() and p:IsAlive() and pDiplo:HasMet(pid) then
            local rName = Locale.Lookup(PlayerConfigurations[pid]:GetCivilizationShortDescription())
            print("WC_RIVAL|" .. pid .. "|" .. (tostring(rName):gsub("[|~\\r\\n]", " ")) .. "|" .. tostring(p:GetFavor()))
        end
    end)
end
print("{SENTINEL}")
"""


def parse_wc_rival_favor(lines: list[str]) -> list[tuple[str, int]]:
    """Parse WC_RIVAL lines into (civ name, favor) pairs. Malformed rows are skipped."""
    rivals: list[tuple[str, int]] = []
    for line in lines:
        parts = line.split("|")
        if not line.startswith("WC_RIVAL|") or len(parts) != 4 or not parts[2]:
            continue
        try:
            int(parts[1])
            favor = int(parts[3])
        except ValueError:
            continue
        rivals.append((parts[2], favor))
    return rivals


def build_congress_vote(
    resolution_hash: int, option: int, target_index: int, num_votes: int
) -> str:
    """Vote on a World Congress resolution (InGame context).

    option: 1=A, 2=B
    target_index: 0-based index into PossibleTargets
    num_votes: total votes to commit (A.votes + B.votes = this value, allocated to chosen option)
    """
    return f"""
{_require_feature("world_congress")}
local me = Game.GetLocalPlayer()
local kParams = {{}}
kParams[PlayerOperations.PARAM_RESOLUTION_TYPE] = {resolution_hash}
kParams[PlayerOperations.PARAM_WORLD_CONGRESS_VOTES] = {num_votes}
kParams[PlayerOperations.PARAM_RESOLUTION_OPTION] = {option}
kParams[PlayerOperations.PARAM_RESOLUTION_SELECTION] = {target_index}
UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_RESOLUTION_VOTE, kParams)
print("OK:VOTED|res:{resolution_hash}|option:{option}|target:{target_index}|votes:{num_votes}")
print("{SENTINEL}")
"""


def build_congress_submit() -> str:
    """Submit all World Congress votes and resume turn processing (InGame context).

    Mirrors WorldCongressPopup.lua OnAccept(): submit votes then ACTION_ENDTURN
    to resume turn-segment processing after the WC stage.
    """
    return f"""
{_require_feature("world_congress")}
local me = Game.GetLocalPlayer()
local intro = ContextPtr:LookUpControl("/InGame/WorldCongressIntro")
if intro then intro:SetHide(true) end
local popup = ContextPtr:LookUpControl("/InGame/WorldCongressPopup")
if popup then popup:SetHide(true) end
UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_SUBMIT_TURN, {{}})
UI.RequestAction(ActionTypes.ACTION_ENDTURN)
print("OK:CONGRESS_SUBMITTED")
print("{SENTINEL}")
"""

def normalize_special_votes(votes: object) -> list[tuple[int, int, int]]:
    """Validate special-session votes into (sender, target, signed_votes).

    Raises ValueError for a malformed list, a zero vote or a repeated
    sender/target pair (the engine keys votes on that pair).
    """
    if not isinstance(votes, list):
        raise ValueError(
            'votes must be a JSON list of {"sender", "target", "votes"} '
            "(an empty list is fine when no proposal is eligible)"
        )
    out: list[tuple[int, int, int]] = []
    seen: set[tuple[int, int]] = set()
    for v in votes:
        if not isinstance(v, dict):
            raise ValueError(f"Invalid vote entry {v!r}: expected an object")
        sender = lua_int(v.get("sender"), "sender")
        target = lua_int(v.get("target"), "target")
        n = lua_int(v.get("votes"), "votes")
        if n == 0:
            raise ValueError(f"Vote on {sender}->{target} is 0; omit it to abstain")
        if (sender, target) in seen:
            raise ValueError(f"Duplicate vote for sender {sender}, target {target}")
        seen.add((sender, target))
        out.append((sender, target, n))
    return out


# Same ending as WorldCongressPopup OnAccept: submit, then resume the congress.
_SPECIAL_SUBMIT_LUA = """
local intro = ContextPtr:LookUpControl("/InGame/WorldCongressIntro")
if intro then intro:SetHide(true) end
local popup = ContextPtr:LookUpControl("/InGame/WorldCongressPopup")
if popup then popup:SetHide(true) end
UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_SUBMIT_TURN, {})
UI.RequestAction(ActionTypes.ACTION_ENDTURN)
"""


def build_special_session_vote(
    votes: list[tuple[int, int, int]], confirm_war: bool = False, submit: bool = True
) -> str:
    """Vote on special-session (emergency) proposals (InGame context).

    Mirrors WorldCongressPopup OnAccept stage 2: one DISCUSSION_VOTE per
    proposal (signed votes: + up, - down), then SUBMIT_TURN and
    ACTION_ENDTURN. Everything is checked before anything is sent: session
    open, proposal exists, voting direction allowed, hostile (or unconfirmed)
    emergencies need confirm_war for an up vote, every vote has a known
    favor cost, the favor covers the total, and every eligible proposal has
    a vote (an empty ballot is fine when none are eligible).
    Prints ``OK:SPECIAL_VOTES|count|cost|favor_before|submitted``.
    """
    entries = ", ".join(f"{{s={s}, t={t}, v={n}}}" for s, t, n in votes)
    war_ok = "true" if confirm_war else "false"
    submit_lua = _SPECIAL_SUBMIT_LUA if submit else ""
    return f"""
{_require_feature("world_congress")}
local me = Game.GetLocalPlayer()
local wc = Game.GetWorldCongress()
if not wc then {_bail("ERR:NO_WORLD_CONGRESS|World Congress not available yet")} end
local special = false
pcall(function() special = Game.GetCurrentTurnSegment() == DB.MakeHash("TURNSEG_WORLDCONGRESS_2") end)
if not special then {_bail("ERR:NOT_SPECIAL_SESSION|No special session is open (use queue_wc_votes for a regular session)")} end
{_LUA_PROPOSAL_HELPERS}
-- One snapshot for validation, the missing-votes check and dispatch
local agenda = getAgenda(wc, me)
if agenda == nil then {_bail("ERR:NO_AGENDA|The game gave no proposals for this special session; refusing to vote blind. Check get_world_congress.")} end
local byKey, catOf, eligibleCount, eligibleLabel, ineligible = {{}}, {{}}, {{}}, {{}}, {{}}
forEachIn(agenda, function(prop, cat)
    local k = propKey(prop)
    local canUp, canDown, unk = voteRights(prop)
    if not prop.Disabled and (canUp or canDown or unk) then
        -- Only eligible rows are looked up, so a disabled duplicate can't shadow one
        byKey[k] = prop
        catOf[k] = cat
        eligibleCount[k] = (eligibleCount[k] or 0) + 1
        local label = "sender=" .. propSender(prop) .. " target=" .. propTarget(prop)
        pcall(function() label = label .. " (" .. tostring(Locale.Lookup(prop.Name)):gsub("[|~\\r\\n]", " ") .. ")" end)
        eligibleLabel[k] = (eligibleLabel[k] and (eligibleLabel[k] .. " + ") or "") .. label
    else
        ineligible[k] = true
    end
end)
local ambiguous = {{}}
for k, n in pairs(eligibleCount) do
    if n > 1 then ambiguous[#ambiguous + 1] = eligibleLabel[k] end
end
-- The vote operation carries only sender and target, so these can't be told apart
if #ambiguous > 0 then {_bail_lua('"ERR:AMBIGUOUS_PROPOSALS|Several eligible proposals share a sender and target, so a vote cannot tell them apart: " .. table.concat(ambiguous, "; ")')} end
-- Per-category cost table when the game gives one, else the session table (as the popup does)
local function costTableFor(cat)
    local fc = cat and cat.FavorCost
    if fc == nil then return wc:GetVotesandFavorCost(me) end
    if type(fc) == "table" then return fc end
    return nil
end
local favor = Players[me]:GetFavor()
local reqs = {{{entries}}}
local total = 0
local requested = {{}}
for _, r in ipairs(reqs) do
    requested[r.s .. ":" .. r.t] = true
    local prop = byKey[r.s .. ":" .. r.t]
    if not prop and ineligible[r.s .. ":" .. r.t] then {_bail_lua('"ERR:VOTE_BLOCKED|The proposal " .. r.s .. "->" .. r.t .. " is disabled or allows no vote"')} end
    if not prop then {_bail_lua('"ERR:NO_PROPOSAL|No proposal from sender " .. r.s .. " targeting player " .. r.t')} end
    local canUp, canDown, unknownRestriction = voteRights(prop)
    if unknownRestriction then {_bail_lua('"ERR:VOTE_BLOCKED|Unknown voting restriction on the proposal " .. r.s .. "->" .. r.t .. "; cannot confirm which directions are allowed"')} end
    if r.v > 0 and not canUp then {_bail_lua('"ERR:VOTE_BLOCKED|Up votes are not allowed on the proposal " .. r.s .. "->" .. r.t')} end
    if r.v < 0 and not canDown then {_bail_lua('"ERR:VOTE_BLOCKED|Down votes are not allowed on the proposal " .. r.s .. "->" .. r.t')} end
    if r.v > 0 and not {war_ok} then
        local risk = warRisk(prop, true)
        if risk == "yes" then
            {_bail_lua('"ERR:WAR_NOT_CONFIRMED|Up vote on proposal " .. r.s .. "->" .. r.t .. " is a hostile emergency: YES means you join and go to WAR with player " .. r.t .. ". Resend with confirm_war=true to proceed."')}
        elseif risk ~= "no" then
            {_bail_lua('"ERR:WAR_NOT_CONFIRMED|Could not confirm emergency terms; treat as war. Up vote on proposal " .. r.s .. "->" .. r.t .. " may make you join and go to WAR with player " .. r.t .. ". Resend with confirm_war=true to proceed."')}
        end
    end
    local costs = costTableFor(catOf[r.s .. ":" .. r.t])
    if not costs then {_bail_lua('"ERR:NO_COST|The game gave no usable favor cost table for the proposal " .. r.s .. "->" .. r.t')} end
    local n = math.abs(r.v)
    if n > (costs.MaxVotes or 5) then {_bail_lua('"ERR:TOO_MANY_VOTES|Max " .. (costs.MaxVotes or 5) .. " votes per proposal"')} end
    local cost = costs[n - 1]
    -- The first vote is free; tolerate a table without index 0
    if cost == nil and n == 1 then cost = 0 end
    if cost == nil then {_bail_lua('"ERR:NO_COST|The game gave no favor cost for " .. n .. " votes"')} end
    total = total + cost
end
-- The popup (WorldCongressPopup CanMoveToNextPhase) only reaches Submit once
-- every eligible proposal has a non-zero vote, so require the full ballot.
local missing, unknownList = {{}}, {{}}
forEachIn(agenda, function(prop)
    if prop.Disabled then return end
    local canUp, canDown, unknownRestriction = voteRights(prop)
    local label = "sender=" .. propSender(prop) .. " target=" .. propTarget(prop)
    pcall(function() label = label .. " (" .. tostring(Locale.Lookup(prop.Name)):gsub("[|~\\r\\n]", " ") .. ")" end)
    if unknownRestriction then unknownList[#unknownList + 1] = label
    elseif (canUp or canDown) and not requested[propKey(prop)] then missing[#missing + 1] = label end
end)
if #unknownList > 0 then {_bail_lua('"ERR:VOTE_BLOCKED|Unknown voting restriction on: " .. table.concat(unknownList, "; ")')} end
if #missing > 0 then {_bail_lua('"ERR:MISSING_VOTES|The game requires a vote on every eligible proposal; missing: " .. table.concat(missing, "; ")')} end
if total > favor then {_bail_lua('"ERR:NOT_ENOUGH_FAVOR|Votes cost " .. total .. " favor, you have " .. favor')} end
for _, r in ipairs(reqs) do
    local kParams = {{}}
    -- Like OnAccept, forward a missing sender/target as nil (-1 is our key for it)
    kParams[PlayerOperations.PARAM_PLAYER_ONE] = (r.s ~= -1) and r.s or nil
    kParams[PlayerOperations.PARAM_PLAYER_TWO] = (r.t ~= -1) and r.t or nil
    kParams[PlayerOperations.PARAM_WORLD_CONGRESS_VOTES] = r.v
    UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_DISCUSSION_VOTE, kParams)
end
{submit_lua}
print("OK:SPECIAL_VOTES|" .. #reqs .. "|" .. total .. "|" .. favor .. "|{1 if submit else 0}")
print("{SENTINEL}")
"""


def build_special_session_segment_probe() -> str:
    """Is the turn segment a special session? (GameCore-safe, best effort).

    Prints ``WC_SEGMENT|special``, ``WC_SEGMENT|other`` or
    ``WC_SEGMENT|unknown`` (the context lacks Game.GetCurrentTurnSegment).
    """
    return f"""
local ok, special = pcall(function()
    return Game.GetCurrentTurnSegment() == DB.MakeHash("TURNSEG_WORLDCONGRESS_2")
end)
print("WC_SEGMENT|" .. (not ok and "unknown" or special and "special" or "other"))
print("{SENTINEL}")
"""


def build_special_session_state() -> str:
    """Read favor, special-session flag, blockers and turn (InGame).

    Scans every live notification for the World Congress session blocker.
    Prints ``WC_SS|favor|special|first_blocker|turn|session_blocked|scan_failed``.
    If the notification scan throws, falls back to the first-blocker API.
    """
    return f"""
local me = Game.GetLocalPlayer()
local special = false
pcall(function() special = Game.GetCurrentTurnSegment() == DB.MakeHash("TURNSEG_WORLDCONGRESS_2") end)
local bname = ""
pcall(function()
    local bt = NotificationManager.GetFirstEndTurnBlocking(me)
    if bt and bt ~= 0 then
        for k, v in pairs(EndTurnBlockingTypes) do
            if v == bt then bname = k break end
        end
    end
end)
local sessionBlocked = false
local scanFailed = false
local want = nil
pcall(function() want = EndTurnBlockingTypes.ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION end)
local okScan = pcall(function()
    for _, nid in ipairs(NotificationManager.GetList(me) or {{}}) do
        local e = NotificationManager.Find(me, nid)
        if e and not e:IsDismissed() and e:GetEndTurnBlocking() == want then sessionBlocked = true end
    end
end)
if not okScan or want == nil then
    -- Scan failed: fall back to the first-blocker API and say so
    scanFailed = true
    sessionBlocked = false
    pcall(function()
        if want ~= nil and NotificationManager.GetFirstEndTurnBlocking(me) == want then sessionBlocked = true end
    end)
end
print("WC_SS|" .. Players[me]:GetFavor() .. "|" .. (special and "1" or "0") .. "|" .. bname .. "|" .. Game.GetCurrentGameTurn() .. "|" .. (sessionBlocked and "1" or "0") .. "|" .. (scanFailed and "1" or "0"))
print("{SENTINEL}")
"""


def parse_special_session_state(lines: list[str]) -> dict | None:
    """Parse ``WC_SS|`` into {favor, special, blocker, turn, session_blocked, scan_failed}, or None."""
    for line in lines:
        if line.startswith("WC_SS|"):
            parts = line.split("|")
            try:
                return {
                    "favor": int(parts[1]),
                    "special": parts[2] == "1",
                    "blocker": parts[3],
                    "turn": int(parts[4]),
                    "session_blocked": len(parts) > 5 and parts[5] == "1",
                    "scan_failed": len(parts) > 6 and parts[6] == "1",
                }
            except (IndexError, ValueError):
                return None
    return None


# Defines global __civmcp_wc_cast(prefs, resume): votes on every resolution
# from prefs (or the default spread), submits like WorldCongressPopup OnAccept,
# and records the vote turn. resume=true also sends ACTION_ENDTURN, which
# OnAccept uses to move the congress turn segment on.
# Returns cast, spent, held, info. When prefs were given but match no resolution
# (held "nomatch"), or a matched pref names a target that is not on its
# resolution (held "badtarget", info = list of "hash|value"), nothing is voted or
# submitted and the handler stays registered, so the session stays open for the
# agent to vote on the real agenda.
# pref.t: a player id for PlayerType resolutions; otherwise the 0-based index
# shown by get_world_congress, or the raw target value (e.g. LOC_YIELD_GOLD_NAME).
_WC_CAST_LUA = """
function __civmcp_wc_cast(prefs, resume)
    local me = Game.GetLocalPlayer()
    local wc = Game.GetWorldCongress()
    local favor = Players[me]:GetFavor()
    local costs = wc:GetVotesandFavorCost(me)
    local maxV = costs.MaxVotes or 5
    local ress = wc:GetResolutions(me)
    local cast, spent = 0, 0
    local nRes = ress and #ress or 0

    -- Pass 1: resolve every pref's target before anything is sent
    local targetIdx = {}
    local matched, bad = 0, {}
    for ri = 1, nRes do
        local res = ress[ri]
        local pref = prefs and prefs[tostring(res.Type)]
        local idx = 0
        if pref then
            matched = matched + 1
            local pt = res.PossibleTargets
            if pref.t ~= nil and pt and #pt > 0 then
                idx = nil
                local want = pref.t
                if res.TargetType == "PlayerType" then
                    for ti, tgt in ipairs(pt) do
                        if tonumber(tgt) == tonumber(want) then idx = ti - 1 end
                    end
                else
                    if type(want) == "number" and want >= 0 and want < #pt and want == math.floor(want) then
                        idx = want
                    else
                        for ti, tgt in ipairs(pt) do
                            if tostring(tgt) == tostring(want) then idx = ti - 1 end
                        end
                    end
                end
                if idx == nil then
                    bad[#bad + 1] = tostring(res.Type) .. "|" .. tostring(want):gsub("[|~\\r\\n]", " ")
                end
            end
        end
        targetIdx[ri] = idx
    end
    if prefs and matched == 0 then return 0, 0, "nomatch", {} end
    if #bad > 0 then return 0, 0, "badtarget", bad end

    for ri = 1, nRes do
        local res = ress[ri]
        local rHash = res.Type
        local pref = prefs and prefs[tostring(rHash)]
        local option = pref and pref.o or 1
        -- Resolutions the agent gave no preference for get the free vote only
        local maxWanted = pref and pref.v or 1

        local votesForThis = 1
        local costForThis = 0

        -- costs[i] is CUMULATIVE cost for (i+1) total votes
        -- So for v total votes, total cost = costs[v-1]
        if prefs then
            for v = 2, math.min(maxWanted, maxV) do
                local totalCost = costs[v - 1] or 99999
                if totalCost <= favor then
                    costForThis = totalCost
                    votesForThis = v
                else break end
            end
        else
            local resLeft = nRes - ri
            local budgetPerRes = math.floor(favor / (resLeft + 1))
            for v = 2, maxV do
                local totalCost = costs[v - 1] or 99999
                if totalCost <= budgetPerRes then
                    costForThis = totalCost
                    votesForThis = v
                else break end
            end
        end

        favor = favor - costForThis
        spent = spent + costForThis

        local kParams = {}
        kParams[PlayerOperations.PARAM_RESOLUTION_TYPE] = rHash
        kParams[PlayerOperations.PARAM_WORLD_CONGRESS_VOTES] = votesForThis
        kParams[PlayerOperations.PARAM_RESOLUTION_OPTION] = option
        kParams[PlayerOperations.PARAM_RESOLUTION_SELECTION] = targetIdx[ri]
        UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_RESOLUTION_VOTE, kParams)
        cast = cast + 1
    end

    UI.RequestPlayerOperation(me, PlayerOperations.WORLD_CONGRESS_SUBMIT_TURN, {})
    if resume then UI.RequestAction(ActionTypes.ACTION_ENDTURN) end

    -- The handler removes itself below; the end_turn gate checks this instead
    __civmcp_wc_voted_turn = Game.GetCurrentGameTurn()
    __civmcp_wc_votes = nil
    pcall(function() Events.WorldCongressStage1.Remove(__civmcp_wc_handler) end)
    __civmcp_wc_handler = nil
    return cast, spent, nil, {}
end
"""


def build_cast_wc_votes_now(allow_recast: bool = False) -> str:
    """Cast the queued votes now if a World Congress session is in progress (InGame).

    The registered Events.WorldCongressStage1 handler only fires when the
    stage starts; if the session is already open (popup up, turn segment
    TURNSEG_WORLDCONGRESS_1), it never fires and ACTION_ENDTURN resolves the
    congress without our votes. This casts the votes queued by
    build_register_wc_voter directly and resumes like OnAccept.

    allow_recast: an explicit new queue_wc_votes call may vote again when we
    already voted this turn but the game is still in the first session stage
    (the earlier submit did not resolve it). end_turn never re-casts.

    Prints one of: ``OK:WC_VOTES_CAST|resolutions|favor_spent``,
    ``WC_ALREADY_VOTED``, ``WC_NO_VOTER``, ``WC_NOT_IN_PROGRESS``,
    ``WC_SPECIAL_SESSION`` (stage 2, proposals; not handled here),
    ``WC_NO_MATCH`` (queued hashes match nothing on the agenda; nothing cast), or
    ``WC_BAD_TARGET|hash|value`` lines (a target is not on its resolution; nothing cast).
    """
    recast = "true" if allow_recast else "false"
    return f"""
{_require_feature("world_congress")}
local wc = Game.GetWorldCongress()
if not wc then print("WC_NOT_IN_PROGRESS") print("{SENTINEL}") return end
local stage = nil
local segKnown = pcall(function()
    local seg = Game.GetCurrentTurnSegment()
    if seg == DB.MakeHash("TURNSEG_WORLDCONGRESS_1") then stage = 1
    elseif seg == DB.MakeHash("TURNSEG_WORLDCONGRESS_2") then stage = 2 end
end)
if not segKnown and wc:IsInSession() then stage = 1 end
if __civmcp_wc_voted_turn == Game.GetCurrentGameTurn() and not ({recast} and stage == 1) then
    print("WC_ALREADY_VOTED") print("{SENTINEL}") return
end
if stage == 2 then print("WC_SPECIAL_SESSION") print("{SENTINEL}") return end
if stage ~= 1 then print("WC_NOT_IN_PROGRESS") print("{SENTINEL}") return end
if __civmcp_wc_handler == nil or type(__civmcp_wc_cast) ~= "function" then
    print("WC_NO_VOTER") print("{SENTINEL}") return
end
local cast, spent, held, info = __civmcp_wc_cast(__civmcp_wc_votes, true)
if held == "nomatch" then
    print("WC_NO_MATCH")
elseif held == "badtarget" then
    for _, b in ipairs(info) do print("WC_BAD_TARGET|" .. b) end
else
    print("OK:WC_VOTES_CAST|" .. cast .. "|" .. spent)
end
print("{SENTINEL}")
"""


def build_wc_session_probe() -> str:
    """Our vote state in a regular session (InGame).

    Prints ``WC_SESSION_STATE|in_stage1|voted``, each 1 or 0.
    """
    return f"""
local stage1 = false
pcall(function() stage1 = Game.GetCurrentTurnSegment() == DB.MakeHash("TURNSEG_WORLDCONGRESS_1") end)
local voted = __civmcp_wc_voted_turn == Game.GetCurrentGameTurn()
print("WC_SESSION_STATE|" .. (stage1 and "1" or "0") .. "|" .. (voted and "1" or "0"))
print("{SENTINEL}")
"""


def build_wc_resume() -> str:
    """Send ACTION_ENDTURN to move a voted session on, as the popup's OnAccept does."""
    return f"""
UI.RequestAction(ActionTypes.ACTION_ENDTURN)
print("OK:WC_RESUMED")
print("{SENTINEL}")
"""


def build_wc_stage1_probe() -> str:
    """Is the turn segment the regular World Congress session? (GameCore-safe).

    Prints ``WC_STAGE1|1``, ``WC_STAGE1|0`` or ``WC_STAGE1|unknown``.
    """
    return f"""
local ok, s1 = pcall(function()
    return Game.GetCurrentTurnSegment() == DB.MakeHash("TURNSEG_WORLDCONGRESS_1")
end)
print("WC_STAGE1|" .. (not ok and "unknown" or s1 and "1" or "0"))
print("{SENTINEL}")
"""


def build_register_wc_voter(votes: list[dict] | None = None) -> str:
    """Register a one-shot Events.WorldCongressStage1 handler (InGame context).

    The handler fires during WC turn-segment processing (inside ACTION_ENDTURN),
    casts votes using the player's diplomatic favor, and submits.

    Args:
        votes: Optional list of agent preferences, each dict with keys:
            hash (int): resolution type hash
            option (int): 1 for A, 2 for B
            target (int or str) - player ID for PlayerType resolutions; for
                           other resolutions the 0-based index shown by
                           get_world_congress, or the raw value (identifier
                           string such as LOC_YIELD_GOLD_NAME). Omitted: the
                           first target. A target that matches nothing is
                           refused (nothing is cast).
            votes (int): max votes to allocate
            If None, handler uses default strategy: spread favor evenly,
            option A, target 0.
    """
    # Build the Lua table literal for agent vote preferences
    hashes: list[int] = []
    if votes:
        entries = []
        if not isinstance(votes, list):
            raise ValueError("votes must be a JSON list of objects")
        for v in votes:
            if not isinstance(v, dict):
                raise ValueError(f"Invalid vote entry {v!r}: expected an object")
            # These come from agent-supplied JSON, so the tool schema has not
            # checked their types, so coerce before they reach Lua.
            h = lua_int(v.get("hash", v.get("resolution_hash", 0)), "hash")
            o = lua_int(v.get("option", 1), "option")
            # No target given: keep nil so the first target is the default
            raw_t = v.get("target", v.get("target_index"))
            t = "nil" if raw_t is None else _wc_target_literal(raw_t)
            n = lua_int(v.get("votes", v.get("num_votes", 5)), "votes")
            hashes.append(h)
            entries.append(f'["{h}"] = {{o={o}, t={t}, v={n}}}')
        prefs_lua = "{" + ", ".join(entries) + "}"
    else:
        prefs_lua = "nil"
    wanted_lua = "{" + ", ".join(f'"{h}"' for h in hashes) + "}"

    return f"""
{_require_feature("world_congress")}
-- Last session's rows (IsNew false): refused during a session, warned before one
-- (the gate needs a handler before the session opens, and only those rows exist then)
local me = Game.GetLocalPlayer()
local wc = Game.GetWorldCongress()
local inSession = (wc ~= nil and wc:IsInSession()) or false
pcall(function()
    local seg = Game.GetCurrentTurnSegment()
    if seg == DB.MakeHash("TURNSEG_WORLDCONGRESS_1") or seg == DB.MakeHash("TURNSEG_WORLDCONGRESS_2") then inSession = true end
end)
local resByHash = {{}}
for _, res in ipairs((wc and wc:GetResolutions(me)) or {{}}) do
    resByHash[tostring(res.Type)] = res
end
local refusedAny = false
for _, hk in ipairs({wanted_lua}) do
    local res = resByHash[hk]
    if res == nil then
        print("WC_UNMATCHED|" .. hk)
    elseif res.IsNew == false or res.IsNew == 0 then
        local rName = "Unknown"
        pcall(function()
            for row in GameInfo.Resolutions() do
                if row.Hash == res.Type then rName = Locale.Lookup(row.Name) end
            end
        end)
        local tag = inSession and "WC_REFUSED|" or "WC_STALE|"
        print(tag .. hk .. "|" .. (tostring(rName):gsub("[|~\\r\\n]", " ")))
        if inSession then refusedAny = true end
    end
end
if refusedAny then print("{SENTINEL}") return end

-- Clean up any stale handler
if __civmcp_wc_handler then
    pcall(function() Events.WorldCongressStage1.Remove(__civmcp_wc_handler) end)
    __civmcp_wc_handler = nil
end

__civmcp_wc_votes = {prefs_lua}
{_WC_CAST_LUA}

local function handler()
    local wc = Game.GetWorldCongress()
    if not wc or not wc:IsInSession() then return end
    __civmcp_wc_cast(__civmcp_wc_votes, false)
end

__civmcp_wc_handler = handler
Events.WorldCongressStage1.Add(handler)
print("OK:WC_VOTER_REGISTERED")
print("{SENTINEL}")
"""


def parse_wc_vote_check(
    lines: list[str],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[str]]:
    """Split the register chunk's guard lines into (refused, stale, unmatched).

    refused and stale are (hash, name) pairs of last session's rows (IsNew false).
    refused: during a session, so nothing was registered. stale: before one,
    registered with a warning. unmatched: hashes on no current resolution.
    """
    refused: list[tuple[str, str]] = []
    stale: list[tuple[str, str]] = []
    unmatched: list[str] = []
    for line in lines:
        parts = line.split("|", 2)
        if line.startswith(("WC_REFUSED|", "WC_STALE|")) and len(parts) == 3:
            (refused if parts[0] == "WC_REFUSED" else stale).append((parts[1], parts[2]))
        elif line.startswith("WC_UNMATCHED|") and len(parts) == 2:
            unmatched.append(parts[1])
    return refused, stale, unmatched
