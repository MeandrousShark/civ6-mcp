"""Notifications domain — Lua builders and parsers."""

from __future__ import annotations

from civ_mcp.lua._helpers import SENTINEL
from civ_mcp.lua.models import GameNotification


# Lua helper: name of NotificationManager.GetFirstEndTurnBlocking via EndTurnBlockingTypes.
_FIRST_BLOCKER_FN = """
local function firstBlockerName(me)
    local bname = nil
    pcall(function()
        local bt = NotificationManager.GetFirstEndTurnBlocking(me)
        if bt and bt ~= 0 then
            for k, v in pairs(EndTurnBlockingTypes) do
                if v == bt then bname = k break end
            end
        end
    end)
    return bname
end
"""


def build_end_turn_blocking_query() -> str:
    """Check for ALL EndTurnBlocking notifications (InGame context).

    Iterates every notification and emits a BLOCKING| line for each unique
    blocking type found.  This lets the caller see everything that needs
    resolving in a single round-trip instead of peeling one blocker at a time.
    """
    return """
local me = Game.GetLocalPlayer()
local list = NotificationManager.GetList(me)
local seen = {}
local found = 0
if list then
    for _, nid in ipairs(list) do
        local entry = NotificationManager.Find(me, nid)
        if entry and not entry:IsDismissed() then
            local bt = entry:GetEndTurnBlocking()
            if bt and bt ~= 0 then
                local typeName = "UNKNOWN"
                for k, v in pairs(EndTurnBlockingTypes) do
                    if v == bt then typeName = k; break end
                end
                if not seen[typeName] then
                    seen[typeName] = true
                    local msg = (entry:GetMessage() or ""):gsub("|", "/")
                    print("BLOCKING|" .. typeName .. "|" .. msg)
                    found = found + 1
                end
            end
        end
    end
end
if found == 0 then print("NONE") end
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_end_turn() -> str:
    return """
UI.RequestAction(ActionTypes.ACTION_ENDTURN)
print("OK:TURN_ENDED")
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def build_end_turn_preflight() -> str:
    """Check the game will accept ACTION_ENDTURN right now (InGame context).

    Mirrors ActionPanel.lua DoEndTurn (UI.IsProcessingMessages,
    UI.CanEndTurn) and adds what silently drops the request for us: an open
    diplomacy session with the local player, or a visible leader/deal screen
    (DiplomacyActionView holds an engine event lock while open). Prints
    ``ENDTURN_OK`` or ``ENDTURN_BLOCKED|reason; reason``.
    """
    return """
FIRST_BLOCKER_FN
local me = Game.GetLocalPlayer()
local reasons = {}
local okBusy, busy = pcall(function() return UI.IsProcessingMessages() end)
if okBusy and busy then table.insert(reasons, "the game is busy processing messages") end
local okCan, can = pcall(function() return UI.CanEndTurn() end)
if okCan and can == false then
    local bname = firstBlockerName(me)
    table.insert(reasons, "UI.CanEndTurn() is false (blocked by " .. (bname or "an unknown end-turn blocker") .. ")")
end
for i = 0, 62 do
    local okA, alive = pcall(function() return i ~= me and Players[i] ~= nil and Players[i]:IsAlive() end)
    if okA and alive then
        local okS, sid = pcall(DiplomacyManager.FindOpenSessionID, me, i)
        if okS and sid and sid >= 0 then
            local name = tostring(i)
            pcall(function() name = Locale.Lookup(PlayerConfigurations[i]:GetCivilizationShortDescription()) end)
            table.insert(reasons, "a diplomacy session with " .. name .. " is open (leader or deal screen)")
        end
    end
end
local dv = ContextPtr:LookUpControl("/InGame/DiplomacyActionView")
if dv and not dv:IsHidden() then table.insert(reasons, "a leader screen is open") end
local ddv = ContextPtr:LookUpControl("/InGame/DiplomacyDealView")
if ddv and not ddv:IsHidden() then table.insert(reasons, "a trade deal screen is open") end
if #reasons == 0 then print("ENDTURN_OK") else print("ENDTURN_BLOCKED|" .. table.concat(reasons, "; ")) end
print("{SENTINEL}")
""".replace("FIRST_BLOCKER_FN", _FIRST_BLOCKER_FN).replace("{SENTINEL}", SENTINEL)


def build_first_end_turn_blocker() -> str:
    """Name the first end-turn blocker (InGame context).

    Prints ``FIRST_BLOCKER|ENDTURN_BLOCKING_X`` (empty name when none).
    """
    return """
FIRST_BLOCKER_FN
print("FIRST_BLOCKER|" .. (firstBlockerName(Game.GetLocalPlayer()) or ""))
print("{SENTINEL}")
""".replace("FIRST_BLOCKER_FN", _FIRST_BLOCKER_FN).replace("{SENTINEL}", SENTINEL)


def parse_first_end_turn_blocker(lines: list[str]) -> str | None:
    """Parse ``FIRST_BLOCKER|`` into the blocker type name, or None."""
    for line in lines:
        if line.startswith("FIRST_BLOCKER|"):
            return line.split("|", 1)[1].strip() or None
    return None


def build_turn_activity_query() -> str:
    """Whose turn is active (GameCore context).

    Prints ``TURNSTATE|local_active|other_active_count|turn``.
    """
    return """
local me = Game.GetLocalPlayer()
local mine = Players[me]:IsTurnActive()
local others = 0
for i = 0, 62 do
    if i ~= me and Players[i] and Players[i]:IsAlive() and Players[i]:IsTurnActive() then
        others = others + 1
    end
end
print("TURNSTATE|" .. tostring(mine) .. "|" .. others .. "|" .. Game.GetCurrentGameTurn())
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def parse_turn_activity(lines: list[str]) -> tuple[bool, int, int] | None:
    """Parse ``TURNSTATE|local_active|others|turn``; None if missing or malformed."""
    for line in lines:
        if line.startswith("TURNSTATE|"):
            parts = line.split("|")
            try:
                return parts[1] == "true", int(parts[2]), int(parts[3])
            except (IndexError, ValueError):
                return None
    return None


def build_notifications_query() -> str:
    """Query NotificationManager for active notifications (InGame context)."""
    return """
local me = Game.GetLocalPlayer()
local nm = NotificationManager
local list = nm.GetList(me)
local total = 0
local emitted = 0
if list then
    total = #list
    for _, nID in ipairs(list) do
        pcall(function()
            local entry = nm.Find(me, nID)
            if entry and not entry:IsDismissed() then
                local typeName = entry:GetTypeName() or "UNKNOWN"
                local msg = (entry:GetMessage() or ""):gsub("|", "/")
                if typeName:find("WONDER") then
                    pcall(function()
                        local wx, wy = entry:GetLocation()
                        if wx and wx >= 0 then
                            local wPlot = Map.GetPlot(wx, wy)
                            if wPlot then
                                local wOwner = wPlot:GetOwner()
                                if wOwner and wOwner >= 0 and PlayerConfigurations[wOwner] then
                                    local civShort = Locale.Lookup(PlayerConfigurations[wOwner]:GetCivilizationShortDescription())
                                    if civShort then msg = msg .. " [" .. civShort .. "]" end
                                end
                                local dt = wPlot:GetDistrictType()
                                if dt and dt >= 0 and GameInfo.Districts[dt] then
                                    local dName = Locale.Lookup(GameInfo.Districts[dt].Name)
                                    if dName then msg = msg .. " (" .. dName .. ")" end
                                end
                            end
                        end
                    end)
                end
                local turn = entry:GetAddedTurn() or -1
                local x, y = -1, -1
                pcall(function() x, y = entry:GetLocation() end)
                if x == nil then x = -1 end
                if y == nil then y = -1 end
                print("NOTIF|" .. typeName .. "|" .. msg .. "|" .. turn .. "|" .. x .. "," .. y)
                emitted = emitted + 1
            end
        end)
    end
end
print("TOTAL|" .. total .. "|" .. emitted)
print("{SENTINEL}")
""".replace("{SENTINEL}", SENTINEL)


def parse_notifications_response(lines: list[str]) -> list[GameNotification]:
    """Parse NOTIF| lines from build_notifications_query."""
    notifs = []
    for line in lines:
        if not line.startswith("NOTIF|"):
            continue
        parts = line.split("|")
        if len(parts) < 5:
            continue
        x_str, y_str = parts[4].split(",")
        type_name = parts[1]
        is_action = any(kw in type_name.upper() for kw in _ACTION_KEYWORDS)
        hint = NOTIFICATION_TOOL_MAP.get(type_name)
        notifs.append(
            GameNotification(
                type_name=type_name,
                message=parts[2],
                turn=int(parts[3]),
                x=int(x_str),
                y=int(y_str),
                is_action_required=is_action,
                resolution_hint=hint,
            )
        )
    return notifs


def parse_end_turn_blocking(lines: list[str]) -> list[tuple[str, str]]:
    """Parse blocking query response.

    Returns a list of (blocking_type, message) tuples — one per unique blocker.
    Empty list means no blockers.
    """
    blockers: list[tuple[str, str]] = []
    for line in lines:
        if line == "NONE":
            return []
        if line.startswith("BLOCKING|"):
            parts = line.split("|")
            blocking_type = parts[1] if len(parts) > 1 else "UNKNOWN"
            msg = parts[2] if len(parts) > 2 else ""
            blockers.append((blocking_type, msg))
    return blockers


NOTIFICATION_TOOL_MAP: dict[str, str] = {
    "NOTIFICATION_CHOOSE_TECH": "set_research(tech_or_civic=..., category='tech')",
    "NOTIFICATION_CHOOSE_CIVIC": "set_research(tech_or_civic=..., category='civic')",
    "NOTIFICATION_CHOOSE_CITY_PRODUCTION": "set_city_production(city_id=..., item_type=..., item_name=...)",
    "NOTIFICATION_FILL_CIVIC_SLOT": "get_policies() then set_policies(assignments='...')",
    "NOTIFICATION_CONSIDER_GOVERNMENT_CHANGE": "get_policies() then set_policies()",
    "NOTIFICATION_CHOOSE_PANTHEON": "get_pantheon_beliefs() then choose_pantheon(belief_type=...)",
    "NOTIFICATION_CHOOSE_RELIGION": "get_religion_beliefs() then found_religion(religion_type=..., follower_belief=..., founder_belief=...)",
    "NOTIFICATION_CHOOSE_BELIEF": "get_religion_beliefs() then found_religion(religion_type=..., follower_belief=..., founder_belief=...)",
    "NOTIFICATION_DIPLOMACY_SESSION": "get_pending_diplomacy() then respond_to_diplomacy()",
    "NOTIFICATION_UNIT_PROMOTION_AVAILABLE": "get_unit_promotions(unit_id=...) then promote_unit()",
    "NOTIFICATION_CLAIM_GREAT_PERSON": "get_great_people() then recruit_great_person(individual_id=...) or patronize_great_person(individual_id=...) or reject_great_person(individual_id=...)",
    "NOTIFICATION_GIVE_INFLUENCE_TOKEN": "get_city_states() then send_envoy(player_id=...)",
    "NOTIFICATION_GOVERNOR_APPOINTMENT_AVAILABLE": "get_governors() then appoint_governor()",
    "NOTIFICATION_GOVERNOR_PROMOTION_AVAILABLE": "get_governors() then appoint_governor()",
    "NOTIFICATION_COMMEMORATION_AVAILABLE": "get_dedications() then choose_dedication(dedication_index=...)",
    "NOTIFICATION_WORLD_CONGRESS_BLOCKING": "get_world_congress() then queue_wc_votes()",
    "NOTIFICATION_WORLD_CONGRESS_RESULTS": "get_world_congress() (review results)",
    "NOTIFICATION_WORLD_CONGRESS_SPECIAL_SESSION_BLOCKING": "get_world_congress() then queue_wc_votes()",
    "NOTIFICATION_COMMAND_UNITS": "Units have moves remaining — move them or use skip_remaining_units()",
}


_ACTION_KEYWORDS = (
    "CHOOSE",
    "FILL",
    "CONSIDER",
    "GOVERNOR",
    "PANTHEON",
    "PROMOTION",
    "CLAIM",
    "INFLUENCE_TOKEN",
    "COMMEMORATION",
    "WORLD_CONGRESS",
    "ESCAPE",
)


BLOCKING_TOOL_MAP: dict[str, str] = {
    "ENDTURN_BLOCKING_GOVERNOR_APPOINTMENT": "Use get_governors() then appoint_governor()",
    "ENDTURN_BLOCKING_UNIT_PROMOTION": "Use get_unit_promotions(unit_id=...) then promote_unit()",
    "ENDTURN_BLOCKING_FILL_CIVIC_SLOT": "Use get_policies() then set_policies()",
    "ENDTURN_BLOCKING_PRODUCTION": "Use set_city_production()",
    "ENDTURN_BLOCKING_RESEARCH": "Use set_research()",
    "ENDTURN_BLOCKING_CIVIC": "Use set_research(category='civic')",
    "ENDTURN_BLOCKING_UNITS": "Move or skip remaining units",
    "ENDTURN_BLOCKING_PANTHEON": "Use get_pantheon_beliefs() then choose_pantheon(belief_type=...)",
    "ENDTURN_BLOCKING_STACKED_UNITS": "Move units — cannot stack military units",
    "ENDTURN_BLOCKING_CONSIDER_GOVERNMENT_CHANGE": "Consider Changing Governments",
    "ENDTURN_BLOCKING_COMMEMORATION_AVAILABLE": "Use get_dedications() then choose_dedication(dedication_index=...)",
    "ENDTURN_BLOCKING_WORLD_CONGRESS_SESSION": "MUST VOTE: Use get_world_congress() to see resolutions, then queue_wc_votes() to register all votes, then end_turn(). Deploy ALL diplomatic favor!",
    "ENDTURN_BLOCKING_WORLD_CONGRESS_LOOK": "Use get_world_congress() to review results (auto-resolved)",
    "ENDTURN_BLOCKING_WORLD_CONGRESS_SPECIAL_SESSION": "World Congress special session (auto-resolved)",
    "ENDTURN_BLOCKING_CONSIDER_RAZE_CITY": "Use city_action(city_id=..., action='keep') or 'raze'/'liberate'",
    "ENDTURN_BLOCKING_CONSIDER_DISLOYAL_CITY": "Use city_action(city_id=..., action='keep') or 'reject'",
    "ENDTURN_BLOCKING_GIVE_INFLUENCE_TOKEN": "Use get_city_states() then send_envoy(player_id=...)",
    "ENDTURN_BLOCKING_SPY_CHOOSE_ESCAPE_ROUTE": "Auto-resolved: spy chooses fastest escape route",
}
