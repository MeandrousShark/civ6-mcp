"""Espionage domain — Lua builders and parsers for spy operations."""

from __future__ import annotations

from civ_mcp.lua._helpers import (
    SENTINEL,
    _bail,
    _bail_lua,
    _int,
    _lua_get_unit,
    lua_ident,
    lua_str,
)
from civ_mcp.lua.models import SpyInfo

# Spy operation hashes — GameInfo.UnitOperations() returns 0 rows so we hardcode these.
# Verified live via UnitOperationTypes enum in InGame Lua context.
_SPY_OP_HASHES: dict[str, int] = {
    "TRAVEL": -1295211657,
    "COUNTERSPY": -2005926703,
    "GAIN_SOURCES": -311249027,
    "SIPHON_FUNDS": 574548564,
    "STEAL_TECH_BOOST": -664243095,
    "SABOTAGE_PRODUCTION": 163704001,
    "GREAT_WORK_HEIST": 485545794,
    "RECRUIT_PARTISANS": -713713573,
    "NEUTRALIZE_GOVERNOR": -1064658215,
    "FABRICATE_SCANDAL": -1766334630,
    # Targets the Spaceport district tile, not the city center.
    "DISRUPT_ROCKETRY": -1021949976,
}

# Ops whose target is a district tile of the city (op name -> district type).
_DISTRICT_OPS: dict[str, str] = {
    "DISRUPT_ROCKETRY": "DISTRICT_SPACEPORT",
}

# Lua: set spX, spY to the city's district tile of the given type (nil if none).
_LUA_FIND_DISTRICT_TILE = (
    "local spX, spY = nil, nil "
    "local spIdx = GameInfo.Districts[{dist}] and GameInfo.Districts[{dist}].Index "
    "if spIdx then "
    "for _, d in {city}:GetDistricts():Members() do "
    "if d:GetType() == spIdx then spX, spY = d:GetX(), d:GetY() break end "
    "end end"
)

_RANK_NAMES = {1: "Recruit", 2: "Agent", 3: "Special Agent", 4: "Senior Agent"}


# Spy count and capacity the way EspionageOverview.lua counts them: spy units,
# spies travelling off map and our spies held captive.
# Prints SPYCAP|count|cap|complete.
_LUA_SPY_COUNT = """
pcall(function()
    local pMe = Players[me]
    local dip = pMe:GetDiplomacy()
    local cap = dip:GetSpyCapacity()
    local n = 0
    for _, u in pMe:GetUnits():Members() do
        local row = GameInfo.Units[u:GetType()]
        if row and (row.Spy or row.UnitType == "UNIT_SPY") then n = n + 1 end
    end
    local okOff = pcall(function()
        for i = 0, dip:GetNumSpiesOffMap() - 1 do
            local info = dip:GetNthOffMapSpy(me, i)
            if info and info.ReturnTurn ~= -1 then n = n + 1 end
        end
    end)
    local okCap = pcall(function()
        for _, p in ipairs(Game.GetPlayers()) do
            local d = p:GetDiplomacy()
            for i = 0, d:GetNumSpiesCaptured() - 1 do
                local info = d:GetNthCapturedSpy(p:GetID(), i)
                if info and info.OwningPlayer == me then n = n + 1 end
            end
        end
    end)
    -- Last field 0: the count may be missing travelling or captured spies.
    print("SPYCAP|" .. n .. "|" .. cap .. "|" .. ((okOff and okCap) and 1 or 0))
end)
"""


def build_spy_capacity_query() -> str:
    """InGame: SPYCAP|count|capacity only (cheap, for the snapshot)."""
    return f"""
local me = Game.GetLocalPlayer()
{_LUA_SPY_COUNT}
print("{SENTINEL}")
"""


def parse_spy_capacity(lines: list[str]) -> tuple[int, int] | None:
    """SPYCAP line -> (spies, capacity); None when missing or incomplete."""
    for line in lines:
        p = line.split("|")
        if p[0] == "SPYCAP" and len(p) >= 4:
            if p[3] != "1":
                return None  # a lookup failed: the count is unknown
            try:
                return int(p[1]), int(p[2])
            except ValueError:
                return None
    return None


def build_get_spies_query() -> str:
    """InGame context: list all spy units with rank, position, city, and available ops."""
    # Build the op table literal for Lua (key=name, value=hash)
    op_entries = ", ".join(
        f"{name}={hash_val}"
        for name, hash_val in _SPY_OP_HASHES.items()
        if name not in _DISTRICT_OPS
    )
    district_lua = "\n".join(
        f"""                if pCity then
                    {_LUA_FIND_DISTRICT_TILE.format(dist=f'"{dist}"', city="pCity")}
                    if spX then
                        local dparams = {{[UnitOperationTypes.PARAM_X0]=spX, [UnitOperationTypes.PARAM_Y0]=spY}}
                        local okd, cand = pcall(function() return UnitManager.CanStartOperation(u, {_SPY_OP_HASHES[name]}, nil, dparams) end)
                        if okd and cand then table.insert(availOps, "{name}") end
                    end
                end"""
        for name, dist in _DISTRICT_OPS.items()
    )
    sentinel = SENTINEL
    return f"""
local me = Game.GetLocalPlayer()
local SPY_OPS = {{{op_entries}}}
for i, u in Players[me]:GetUnits():Members() do
    local entry = GameInfo.Units[u:GetType()]
    if entry and entry.UnitType == "UNIT_SPY" then
        local ok_spy, err_spy = pcall(function()
            local x, y = u:GetX(), u:GetY()
            local name = Locale.Lookup(u:GetName())
            local uid = u:GetID() + me * 65536
            local rank = 1
            local xp = 0
            local exp = u:GetExperience()
            if exp then
                local ok_r, lv = pcall(function() return exp:GetLevel() end)
                if ok_r and lv then rank = lv end
                local ok_x, ep = pcall(function() return exp:GetExperiencePoints() end)
                if ok_x and ep then xp = ep end
            end
            local moves = u:GetMovesRemaining()
            local cityName = "none"
            local cityOwner = -1
            local opStr = ""
            local currentOp = "none"
            local status = "idle"
            if x == -9999 then
                status = "in_transit"
            else
                local pCity = CityManager.GetCityAt(x, y)
                if pCity then
                    cityName = Locale.Lookup(pCity:GetName())
                    cityOwner = pCity:GetOwner()
                end
                local params = {{[UnitOperationTypes.PARAM_X0]=x, [UnitOperationTypes.PARAM_Y0]=y}}
                local availOps = {{}}
                for opName, opHash in pairs(SPY_OPS) do
                    local ok, can = pcall(function() return UnitManager.CanStartOperation(u, opHash, nil, params) end)
                    if ok and can then
                        table.insert(availOps, opName)
                    end
                end
{district_lua}
                opStr = table.concat(availOps, ",")
                local ok_op, opIdx = pcall(function() return u:GetSpyOperation() end)
                if ok_op and opIdx and opIdx >= 0 then
                    for row in GameInfo.UnitOperations() do
                        if row.Index == opIdx then
                            currentOp = row.OperationType:gsub("UNITOPERATION_SPY_", ""):gsub("UNITOPERATION_", "")
                            break
                        end
                    end
                    status = "on_mission"
                end
            end
            print(uid.."|"..name.."|"..x.."|"..y.."|"..rank.."|"..xp.."|"..moves.."|"..cityName.."|"..cityOwner.."|"..opStr.."|"..currentOp.."|"..status)
        end)
        if not ok_spy then
            print("0|ERROR_SPY|0|0|1|0|0|none|-1||none|idle")
        end
    end
end
{_LUA_SPY_COUNT}
print("{sentinel}")
"""


def parse_spies_response(lines: list[str]) -> list[SpyInfo]:
    """Parse pipe-delimited spy rows into SpyInfo list."""
    spies = []
    for line in lines:
        if not line or line == SENTINEL:
            continue
        parts = line.split("|")
        if len(parts) < 10:
            continue
        try:
            uid = int(parts[0])
            name = parts[1]
            x = int(parts[2])
            y = int(parts[3])
            rank = int(parts[4])
            xp = int(parts[5])
            moves = _int(parts[6])
            city_name = parts[7]
            city_owner = int(parts[8])
            ops_str = parts[9].strip()
            available_ops = [op for op in ops_str.split(",") if op]
            current_mission = parts[10].strip() if len(parts) > 10 else "none"
            status_str = parts[11].strip() if len(parts) > 11 else "idle"
            is_escaping = status_str == "escaping"
            spies.append(
                SpyInfo(
                    unit_id=uid,
                    unit_index=uid % 65536,
                    name=name,
                    x=x,
                    y=y,
                    rank=rank,
                    xp=xp,
                    moves=moves,
                    city_name=city_name,
                    city_owner=city_owner,
                    available_ops=available_ops,
                    current_mission=current_mission,
                    is_escaping=is_escaping,
                    status=status_str,
                )
            )
        except (ValueError, IndexError):
            continue
    return spies


def build_spy_travel(unit_index: int, target_x: int, target_y: int) -> str:
    """InGame context: send spy to a target city tile.

    Valid targets: own cities and city-states. Allied civ cities return ERR:CANNOT_TRAVEL.
    Travel is queued end-of-turn — spy does not immediately appear at destination.
    """
    travel_hash = _SPY_OP_HASHES["TRAVEL"]
    sentinel = SENTINEL
    # Build the Lua error message expression without backslash escapes in f-strings
    err_lua = (
        '"ERR:CANNOT_TRAVEL|Cannot send spy to (" .. '
        f"{target_x} .. ',' .. {target_y} .. "
        '"). Allied civ cities are not valid; only own cities and city-states."'
    )
    return " ".join(
        [
            _lua_get_unit(unit_index),
            "local entry = GameInfo.Units[unit:GetType()]",
            f'if not entry or entry.UnitType ~= "UNIT_SPY" then {_bail("ERR:NOT_A_SPY")} end',
            f"local params = {{[UnitOperationTypes.PARAM_X0]={target_x}, [UnitOperationTypes.PARAM_Y0]={target_y}}}",
            f"local ok, can = pcall(function() return UnitManager.CanStartOperation(unit, {travel_hash}, nil, params) end)",
            f"if not ok or not can then",
            f"  {_bail_lua(err_lua)}",
            "end",
            f"UnitManager.RequestOperation(unit, {travel_hash}, params)",
            f'print("OK:SPY_TRAVEL|Spy en route to ({target_x},{target_y}). Travel completes at end of turn.")',
            f'print("{sentinel}")',
        ]
    )


def build_spy_mission(
    unit_index: int, mission_type: str, target_x: int, target_y: int
) -> str:
    """InGame context: launch a spy mission at a target city tile.

    Offensive missions (anything except COUNTERSPY) require the spy to be physically
    IN the target city. CanStartOperation will return false until arrival.
    """
    op_hash = _SPY_OP_HASHES.get(mission_type.upper())
    sentinel = SENTINEL
    if op_hash is None:
        valid = ", ".join(k for k in _SPY_OP_HASHES if k != "TRAVEL")
        # Echo the unrecognised mission back as a properly serialised literal
        msg = (
            f"ERR:UNKNOWN_MISSION|Unknown mission type {mission_type}. "
            f"Valid missions: {valid}"
        )
        return " ".join([f"print({lua_str(msg)})", f'print("{sentinel}")'])
    # Known mission (case-insensitive match above) — still require a plain
    # identifier before it is interpolated into the literals below.
    lua_ident(mission_type, "mission")
    err_lua = (
        f'"ERR:CANNOT_MISSION|{mission_type} not available at (" .. '
        f"{target_x} .. ',' .. {target_y} .. "
        '"). Spy must be in the target city first (use spy_action travel)."'
    )
    district_lua: list[str] = []
    dist = _DISTRICT_OPS.get(mission_type.upper())
    if dist:
        # Aim at the city's district tile; if (x,y) is not a city, use it as given.
        district_lua = [
            f"local tx, ty = {target_x}, {target_y}",
            f"local tcity = CityManager.GetCityAt({target_x}, {target_y})",
            "if tcity then",
            _LUA_FIND_DISTRICT_TILE.format(dist=f'"{dist}"', city="tcity"),
            "if spX then tx, ty = spX, spY end end",
        ]
    px, py = ("tx", "ty") if dist else (str(target_x), str(target_y))
    return " ".join(
        [
            _lua_get_unit(unit_index),
            "local entry = GameInfo.Units[unit:GetType()]",
            f'if not entry or entry.UnitType ~= "UNIT_SPY" then {_bail("ERR:NOT_A_SPY")} end',
            *district_lua,
            f"local params = {{[UnitOperationTypes.PARAM_X0]={px}, [UnitOperationTypes.PARAM_Y0]={py}}}",
            f"local ok, can = pcall(function() return UnitManager.CanStartOperation(unit, {op_hash}, nil, params) end)",
            f"if not ok or not can then",
            f"  {_bail_lua(err_lua)}",
            "end",
            f"UnitManager.RequestOperation(unit, {op_hash}, params)",
            f'print("OK:SPY_MISSION|{mission_type} mission launched at ({target_x},{target_y}).")',
            f'print("{sentinel}")',
        ]
    )


# ---------------------------------------------------------------------------
# Escape route resolution
# ---------------------------------------------------------------------------

# District priority for escape: fastest travel time first.
# City Center is always available (every city has one) so it's the fallback.
_ESCAPE_DISTRICTS = [
    "DISTRICT_AERODROME",
    "DISTRICT_HARBOR",
    "DISTRICT_COMMERCIAL_HUB",
    "DISTRICT_CITY_CENTER",
]


def build_spy_escape_route() -> str:
    """InGame context: auto-resolve spy escape by choosing the fastest available district.

    Uses the same API as the game's EspionageEscape.lua popup:
    - GetNextEscapingSpyID() to find the caught spy
    - HasDistrict() to check which escape routes are available
    - SET_ESCAPE_ROUTE PlayerOperation to choose the district
    """
    sentinel = SENTINEL
    # Build Lua table of districts to try in priority order
    district_checks = []
    for dist in _ESCAPE_DISTRICTS:
        if dist == "DISTRICT_CITY_CENTER":
            # City Center is always available — no HasDistrict check needed
            district_checks.append(
                f"if not chosen then "
                f'  chosen = GameInfo.Districts["{dist}"]; '
                f'  chosenName = "{dist}" '
                f"end"
            )
        else:
            district_checks.append(
                f"if not chosen and city:GetDistricts():HasDistrict("
                f'GameInfo.Districts["{dist}"].Index, true, true) then '
                f'  chosen = GameInfo.Districts["{dist}"]; '
                f'  chosenName = "{dist}" '
                f"end"
            )
    checks_lua = " ".join(district_checks)

    # WARNING: GetNextEscapingSpyID() causes native ACCESS_VIOLATION crashes
    # in some game states. Only call it here where it's essential (escape blocker
    # is active, so the game expects this call). Never call it speculatively.
    return (
        f"local me = Game.GetLocalPlayer() "
        f"local pDiplo = Players[me]:GetDiplomacy() "
        f"local ok_esc, spyID = pcall(function() return pDiplo:GetNextEscapingSpyID() end) "
        f"if not ok_esc or spyID == nil or spyID < 0 then "
        f'  print("NO_ESCAPING_SPY") print("{sentinel}") do return end '
        f"end "
        f"local spy = Players[me]:GetUnits():FindID(spyID) "
        f"if not spy then "
        f'  print("ERR:SPY_NOT_FOUND") print("{sentinel}") do return end '
        f"end "
        f"local city = Cities.GetPlotPurchaseCity(spy:GetX(), spy:GetY()) "
        f"if not city then "
        f'  print("ERR:NO_CITY") print("{sentinel}") do return end '
        f"end "
        f"local chosen = nil "
        f"local chosenName = nil "
        f"{checks_lua} "
        f"if not chosen then "
        f'  print("ERR:NO_DISTRICT") print("{sentinel}") do return end '
        f"end "
        f"local params = {{}} "
        f"params[PlayerOperations.PARAM_DISTRICT_TYPE] = chosen.Index "
        f"UI.RequestPlayerOperation(me, PlayerOperations.SET_ESCAPE_ROUTE, params) "
        f'local popup = ContextPtr:LookUpControl("/InGame/EspionageEscape") '
        f"if popup then popup:SetHide(true) end "
        f'print("OK:ESCAPE_ROUTE|" .. Locale.Lookup(spy:GetName()) .. " escaping via " .. chosenName) '
        f'print("{sentinel}")'
    )
