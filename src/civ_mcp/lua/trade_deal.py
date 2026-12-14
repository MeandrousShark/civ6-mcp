"""Trade deal sessions: Lua builders and parsers, one small step per call.

The game UI never opens a session, sends a deal and closes it in one go: it
requests the session, waits for the session's opening statements to be
processed, sends the deal, waits for the AI's answer and only then closes.
The engine handles a session's statements after a Lua chunk returns, so a
single-chunk flow can drop its CloseSession and leave an AI-requested session
queued that never starts (that AI's next turn then hangs).

These builders are the individual steps; ``civ_mcp.trade_flow`` drives them
and waits on the ``Events.DiplomacyStatement`` events recorded by
``_LUA_RECORDER``. All run in the InGame context.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from civ_mcp.lua._helpers import (
    SENTINEL,
    _bail,
    _require_feature,
    lua_ident,
    lua_int,
    raise_if_unsupported,
)

# Records every DiplomacyStatement event involving the local player into a
# bounded global log, once per Lua state. Handlers added later run after the
# UI views' own, so an event here means the views already processed it.
# DiplomacyIncomingDeal (the AI's deal action, which the deal view reads) is
# recorded as a pseudo statement INCOMING_DEAL with the session open at that
# moment; it only corroborates a statement and is never used alone.
_LUA_RECORDER = """
if __civmcp_dipl_ver ~= 2 then
    pcall(function()
        if __civmcp_dipl_handler then Events.DiplomacyStatement.Remove(__civmcp_dipl_handler) end
    end)
    pcall(function()
        if __civmcp_deal_handler then Events.DiplomacyIncomingDeal.Remove(__civmcp_deal_handler) end
    end)
    __civmcp_dipl_log = {}
    __civmcp_dipl_seq = 0
    -- Identifies this Lua state; a game load rebuilds the state and drops it.
    __civmcp_gen = (tostring({}):gsub("[^%w]", ""))
    __civmcp_dipl_handler = function(fromPlayer, toPlayer, v)
        pcall(function()
            local me = Game.GetLocalPlayer()
            if v == nil or (fromPlayer ~= me and toPlayer ~= me) then return end
            local tname, sname = "?", "?"
            pcall(function() tname = tostring(DiplomacyManager.GetKeyName(v.StatementType)) end)
            pcall(function() sname = tostring(DiplomacyManager.GetKeyName(v.StatementSubType)) end)
            __civmcp_dipl_seq = __civmcp_dipl_seq + 1
            local log = __civmcp_dipl_log
            log[#log + 1] = {
                seq = __civmcp_dipl_seq, from = fromPlayer, to = toPlayer,
                sid = v.SessionID, stype = tname, sub = sname,
                act = v.DealAction, resp = v.RespondingToDealAction, rtype = v.ResponseType,
            }
            if #log > 64 then table.remove(log, 1) end
        end)
    end
    __civmcp_deal_handler = function(fromPlayer, toPlayer, eAction)
        pcall(function()
            local me = Game.GetLocalPlayer()
            if fromPlayer ~= me and toPlayer ~= me then return end
            local other = (fromPlayer == me) and toPlayer or fromPlayer
            local sid = -1
            pcall(function()
                local s = DiplomacyManager.FindOpenSessionID(me, other)
                if s then sid = s end
            end)
            __civmcp_dipl_seq = __civmcp_dipl_seq + 1
            local log = __civmcp_dipl_log
            log[#log + 1] = {
                seq = __civmcp_dipl_seq, from = fromPlayer, to = toPlayer,
                sid = sid, stype = "INCOMING_DEAL", sub = "NONE",
                act = eAction, resp = -1, rtype = nil,
            }
            if #log > 64 then table.remove(log, 1) end
        end)
    end
    local okAdd = pcall(function() Events.DiplomacyStatement.Add(__civmcp_dipl_handler) end)
    pcall(function() Events.DiplomacyIncomingDeal.Add(__civmcp_deal_handler) end)
    if okAdd then __civmcp_dipl_ver = 2 end
end
"""

# Defines actNames[value] and rtNames[value] (readable enum names).
_LUA_ENUM_NAMES = """
local actNames = {}
for _, n in ipairs({"PENDING","PROPOSED","ACCEPTED","REJECTED","ADJUSTED","EQUALIZE","INSPECT","EQUALIZE_FAILED","REJECTED_PERMANENT","CLOSED","DEMANDED"}) do
    local okN, val = pcall(function() return DealProposalAction[n] end)
    if okN and val ~= nil and actNames[val] == nil then actNames[val] = n end
end
local rtNames = {}
for _, n in ipairs({"INITIAL","ACKNOWLEDGE","POSITIVE","NEGATIVE"}) do
    local okN, val = pcall(function() return DiplomacyResponseTypes[n] end)
    if okN and val ~= nil and rtNames[val] == nil then rtNames[val] = n end
end
"""

# Prints the items of a working deal as ITEM|US/THEM|type|amount|duration|value|subtype.
_LUA_DUMP_ITEMS = """
local function dumpItems(d)
    for item in d:Items() do
        local fromTag = item:GetFromPlayerID() == me and "US" or "THEM"
        local itype = item:GetType()
        local typeName = "UNKNOWN"
        local ok3, vid = pcall(function() return item:GetValueTypeID() end); vid = (ok3 and vid) and tostring(vid) or ""
        local ok4, sid2 = pcall(function() return item:GetSubTypeID() end); sid2 = (ok4 and sid2) and tostring(sid2) or ""
        local amount = item:GetAmount() or 0
        local duration = item:GetDuration() or 0
        if itype == DealItemTypes.GOLD then typeName = "GOLD"
        elseif itype == DealItemTypes.RESOURCES then typeName = "RESOURCE"
        elseif itype == DealItemTypes.AGREEMENTS then typeName = "AGREEMENT"
        elseif itype == DealItemTypes.FAVOR then typeName = "FAVOR"
        elseif itype == DealItemTypes.CITIES then typeName = "CITY"
        elseif itype == DealItemTypes.GREATWORK then typeName = "GREAT_WORK"
        end
        print("ITEM|" .. fromTag .. "|" .. typeName .. "|" .. amount .. "|" .. duration .. "|" .. vid .. "|" .. sid2)
    end
end
"""

# Agreement duration the way the deal screen gets it: the possible-item
# entry's Duration (OPEN_BORDERS is 30 turns), then the diplomatic action row.
# Without it the item has duration 0 and the agreement expires the same turn.
_LUA_AGREEMENT_TURNS = """
local function agreementTurns(sub, subName, fromId, toId, explicit)
    if explicit and explicit > 0 then return explicit end
    local turns = nil
    pcall(function()
        local list = DealManager.GetPossibleDealItems(fromId, toId, DealItemTypes.AGREEMENTS, deal)
        for _, e in ipairs(list or {}) do
            if e.SubType == sub and (e.Duration or 0) > 0 then turns = e.Duration break end
        end
    end)
    if not turns then
        pcall(function()
            local row = GameInfo.DiplomaticActions["DIPLOACTION_" .. subName]
            if row and (row.Duration or 0) > 0 then turns = row.Duration end
        end)
    end
    return turns or 30
end
"""

# Sets ownSession: true only when the open session `sid` was started by us.
# An unreadable initiator counts as not ours.
_LUA_OWN_SESSION = """local ownSession = false
pcall(function() ownSession = DiplomacyManager.GetSessionInfo(sid).FromPlayer == me end)
"""

# One comparable key per deal item: SIDE|KIND|amount|name|duration. SIDE is US
# (we give) or THEM; name is the resource type or OPEN_BORDERS. Needs ``me``.
_LUA_TERM_KEY = """
local function termKey(item)
    local fromID = item:GetFromPlayerID()
    local iType = item:GetType()
    local amount = item:GetAmount() or 0
    local duration = item:GetDuration() or 0
    local kind, name = "OTHER", ""
    if iType == DealItemTypes.GOLD then kind = "GOLD"
    elseif iType == DealItemTypes.FAVOR then kind = "FAVOR" duration = 0
    elseif iType == DealItemTypes.RESOURCES then
        kind = "RESOURCE"
        local r = GameInfo.Resources[item:GetValueType() or -1]
        name = r and r.ResourceType or "?"
    elseif iType == DealItemTypes.AGREEMENTS then
        kind = "AGREEMENT" amount = 0 name = "?"
        if item:GetSubType() == DealAgreementTypes.OPEN_BORDERS then name = "OPEN_BORDERS" end
    end
    return (fromID == me and "US" or "THEM") .. "|" .. kind .. "|" .. amount .. "|" .. name .. "|" .. duration
end
"""


def _lua_deal_item(from_var: str, item: dict) -> str:
    """Generate Lua snippet to add one item to the working deal.

    from_var: Lua variable name for the player ID (e.g. "me" or "target").
    item: dict with keys type, amount, and optionally name, duration.
    """
    t = lua_ident(str(item["type"]).upper(), "trade item type")
    amount = lua_int(item.get("amount", 0), "amount")
    duration = lua_int(item.get("duration", 0), "duration")
    other_var = "target" if from_var == "me" else "me"

    if t == "GOLD":
        return (
            f"do local gi = deal:AddItemOfType(DealItemTypes.GOLD, {from_var}) "
            f"if gi then gi:SetAmount({amount}) gi:SetDuration({duration}) end end"
        )
    elif t == "RESOURCE":
        res_name = lua_ident(item["name"], "resource name")
        res_amount = lua_int(item.get("amount", 1), "amount")
        res_duration = lua_int(item.get("duration", 30), "duration")
        return (
            f'do local res = GameInfo.Resources["{res_name}"] '
            f"if res then local ri = deal:AddItemOfType(DealItemTypes.RESOURCES, {from_var}) "
            f"if ri then ri:SetValueType(res.Index) ri:SetAmount({res_amount}) "
            f"ri:SetDuration({res_duration}) end end end"
        )
    elif t == "FAVOR":
        return (
            f"do local fi = deal:AddItemOfType(DealItemTypes.FAVOR, {from_var}) "
            f"if fi then fi:SetAmount({amount}) end end"
        )
    elif t == "AGREEMENT":
        # "OPEN_BORDERS", "JOINT_WAR", "ALLIANCE"
        subtype = lua_ident(item["subtype"], "agreement subtype")
        explicit = lua_int(item["duration"], "duration") if item.get("duration") else "nil"
        return (
            f"do local ai = deal:AddItemOfType(DealItemTypes.AGREEMENTS, {from_var}) "
            f"if ai then ai:SetSubType(DealAgreementTypes.{subtype}) "
            f"ai:SetDuration(agreementTurns(DealAgreementTypes.{subtype}, "
            f'"{subtype}", {from_var}, {other_var}, {explicit})) end end'
        )
    elif t == "CITY":
        city_id = lua_int(item["city_id"], "city_id")
        return (
            f"do local ci = deal:AddItemOfType(DealItemTypes.CITIES, {from_var}) "
            f"if ci then ci:SetValueType({city_id}) end end"
        )
    else:
        return f"-- unsupported deal item type: {t}"


def _lua_require_deal_items(*item_lists: list[dict]) -> str:
    """Lua guard for deal item types that do not exist in every ruleset.

    Diplomatic Favor is Gathering Storm only: DealItemTypes.FAVOR is nil
    elsewhere, and a nil type must not reach deal:AddItemOfType. Emitted
    before the deal is touched; empty when no such item is in the deal.
    """
    for items in item_lists:
        if any(item["type"].upper() == "FAVOR" for item in items):
            return _require_feature("favor_trading")
    return ""


def deal_resource_names(*item_lists: list[dict]) -> list[str]:
    """Resource type names in the deal items (validated identifiers)."""
    names: list[str] = []
    for items in item_lists:
        for item in items:
            if str(item["type"]).upper() == "RESOURCE":
                name = lua_ident(item["name"], "resource name")
                if name not in names:
                    names.append(name)
    return names


def _lua_snapshot(resource_names: list[str], deal_var: str = "") -> str:
    """Lua snippet: print SNAP / SNAPRES lines used as enactment evidence.

    Expects ``me`` and ``target`` in scope. With ``deal_var`` it also prints
    SNAPRES for every resource in that deal object.
    """
    deal_res = (
        f"""
    for it in {deal_var}:Items() do
        if it:GetType() == DealItemTypes.RESOURCES then
            local r = GameInfo.Resources[it:GetValueType() or -1]
            if r then
                local amt = 0
                pcall(function() amt = Players[me]:GetResources():GetResourceAmount(r.Index) end)
                print("SNAPRES|" .. r.ResourceType .. "|" .. amt)
            end
        end
    end"""
        if deal_var
        else ""
    )
    res_lua = "".join(
        f'do local r = GameInfo.Resources["{lua_ident(n, "resource name")}"] '
        f"if r then local amt = 0 "
        f"pcall(function() amt = Players[me]:GetResources():GetResourceAmount(r.Index) end) "
        f'print("SNAPRES|{n}|" .. amt) end end\n'
        for n in resource_names
    )
    return f"""
do
    local tre = Players[me]:GetTreasury()
    local gold = math.floor(tre:GetGoldBalance())
    local gpt = tre:GetGoldYield() - tre:GetTotalMaintenance()
    local favor = 0
    pcall(function() favor = math.floor(Players[me]:GetFavor() or 0) end)
    local ob = 0
    pcall(function() if Players[me]:GetDiplomacy():HasOpenBordersFrom(target) then ob = 1 end end)
    print("SNAP|" .. gold .. "|" .. string.format("%.1f", gpt) .. "|" .. favor .. "|" .. ob)
    {res_lua}{deal_res}
end
"""


_LUA_SESSION_GUARD = """
local me = Game.GetLocalPlayer()
local target = {player}
local pDiplo = Players[me]:GetDiplomacy()
if not pDiplo:HasMet(target) then {not_met} end
if pDiplo:IsAtWarWith(target) then {at_war} end
"""


def _guard(other_player_id: int) -> str:
    return _LUA_SESSION_GUARD.format(
        player=lua_int(other_player_id, "player id"),
        not_met=_bail(f"ERR:NOT_MET|Have not met player {other_player_id}"),
        at_war=_bail("ERR:AT_WAR|Cannot trade while at war"),
    )


def build_trade_prepare(other_player_id: int) -> str:
    """Step 1: install the event recorder and close a stale session.

    Prints CIV, REC (recorder installed), GEN (id of this Lua state),
    STALE|sid when a session of ours was open, and SEQ (recorder position to
    wait past). A session the other player started is never closed here
    (ERR:AI_SESSION). The caller waits for the session to be gone before
    step 2.
    """
    return f"""
{_guard(other_player_id)}
local name = Locale.Lookup(PlayerConfigurations[target]:GetCivilizationShortDescription())
print("CIV|" .. target .. "|" .. name:gsub("|","/"))
{_LUA_RECORDER}
print("REC|" .. (__civmcp_dipl_ver == 2 and "1" or "0"))
print("GEN|" .. tostring(__civmcp_gen))
local sid = DiplomacyManager.FindOpenSessionID(me, target)
if sid and sid >= 0 then
    local own = false
    pcall(function() own = DiplomacyManager.GetSessionInfo(sid).FromPlayer == me end)
    if not own then {_bail("ERR:AI_SESSION|An open session with this player was not started by us (a pending AI proposal or greeting); answer it first")} end
    print("STALE|" .. sid)
    DiplomacyManager.CloseSession(sid)
end
print("SEQ|" .. (__civmcp_dipl_seq or 0))
print("{SENTINEL}")
"""


def build_trade_request_session(other_player_id: int) -> str:
    """Step 2: request the MAKE_DEAL session, and nothing else in this call."""
    return f"""
{_guard(other_player_id)}
local sid = DiplomacyManager.FindOpenSessionID(me, target)
if sid and sid >= 0 then {_bail("ERR:SESSION_EXISTS|A diplomacy session with this player is still open")} end
DiplomacyManager.RequestSession(me, target, "MAKE_DEAL")
print("REQUESTED")
print("{SENTINEL}")
"""


def build_trade_events(other_player_id: int, since_seq: int) -> str:
    """Poll: statement events with this player after ``since_seq``.

    Prints REC, SES|sid (-1 when no session is open), EVT lines and SEQ:
    EVT|seq|from|to|sid|type|subtype|act|actName|resp|respName|rtypeName
    """
    return f"""
local me = Game.GetLocalPlayer()
local target = {lua_int(other_player_id, "player id")}
local since = {lua_int(since_seq, "sequence")}
{_LUA_ENUM_NAMES}
print("REC|" .. (__civmcp_dipl_ver == 2 and "1" or "0"))
local sid = DiplomacyManager.FindOpenSessionID(me, target)
print("SES|" .. ((sid and sid >= 0) and sid or -1))
for _, e in ipairs(__civmcp_dipl_log or {{}}) do
    if e.seq > since and ((e.from == target and e.to == me) or (e.from == me and e.to == target)) then
        print("EVT|" .. e.seq .. "|" .. e.from .. "|" .. e.to .. "|" .. tostring(e.sid) .. "|" .. e.stype .. "|" .. e.sub
            .. "|" .. tostring(e.act or -1) .. "|" .. (actNames[e.act] or "?")
            .. "|" .. tostring(e.resp or -1) .. "|" .. (actNames[e.resp] or "?")
            .. "|" .. (rtNames[e.rtype] or "?"))
    end
end
print("SEQ|" .. (__civmcp_dipl_seq or 0))
print("{SENTINEL}")
"""


def _build_deal_chunk(
    other_player_id: int,
    offer_items: list[dict],
    request_items: list[dict],
    action: str,
    list_items: bool,
    snapshot: bool,
    session_id: int | None,
    check_pending: bool = False,
    expected: list[str] | None = None,
) -> str:
    offer_lua = " ".join(_lua_deal_item("me", item) for item in offer_items)
    request_lua = " ".join(_lua_deal_item("target", item) for item in request_items)
    snap_lua = _lua_snapshot(deal_resource_names(offer_items, request_items)) if snapshot else ""
    items_lua = (
        'print("PROPOSED_ITEMS") dumpItems(deal)' if list_items else ""
    )
    expect = "nil" if session_id is None else str(lua_int(session_id, "session id"))
    owner = _LUA_OWN_SESSION
    # The deal screen never sends while a deal is still pending (it is not
    # resolved by the AI's answer yet), so neither do we: report and wait.
    pending_guard = (
        f"""local pendingDeal = false
pcall(function() pendingDeal = DealManager.HasPendingDeal(me, target) end)
if pendingDeal then print("PENDING_DEAL") print("{SENTINEL}") return end"""
        if check_pending
        else ""
    )
    built_check = ""
    if expected is not None:
        built_check = f"""{_LUA_TERM_KEY}
do
    local ks, want, wild = {{}}, {{}}, {{}}
    for k in string.gmatch("{_safe_keys(expected)}", "[^;]+") do
        if k:sub(-2) == "|*" then local pfx = k:sub(1, -2) wild[pfx] = (wild[pfx] or 0) + 1
        else want[k] = (want[k] or 0) + 1 end
    end
    local ok = true
    for item in deal:Items() do
        local k = termKey(item)
        ks[#ks + 1] = k
        if (want[k] or 0) > 0 then want[k] = want[k] - 1
        else
            local pfx = k:match("^(.*|)[^|]*$")
            if pfx and (wild[pfx] or 0) > 0 then wild[pfx] = wild[pfx] - 1 else ok = false end
        end
    end
    for _, n in pairs(want) do if n ~= 0 then ok = false end end
    for _, n in pairs(wild) do if n ~= 0 then ok = false end end
    print("TERMS|" .. table.concat(ks, ";"))
    if not ok then print("BUILT_MISMATCH") print("{SENTINEL}") return end
end"""
    return f"""
{_lua_require_deal_items(offer_items, request_items)}
{_guard(other_player_id)}
local name = Locale.Lookup(PlayerConfigurations[target]:GetCivilizationShortDescription())
print("CIV|" .. target .. "|" .. name:gsub("|","/"))
local sid = DiplomacyManager.FindOpenSessionID(me, target)
if not sid or sid < 0 then {_bail("ERR:NO_SESSION|No open trade session with that player")} end
{owner}if not ownSession or ({expect} and sid ~= {expect}) then {_bail("ERR:SESSION_CHANGED|The open session is not the one we opened (replaced, or not started by us); nothing was sent and it was left alone")} end
{pending_guard}
if not DealManager.HasPendingDeal(me, target) then
    DealManager.ClearWorkingDeal(DealDirection.OUTGOING, me, target)
end
local deal = DealManager.GetWorkingDeal(DealDirection.OUTGOING, me, target)
if not deal then print("NO_DEAL_OBJECT_SESSION_OPEN|" .. sid) {_bail("ERR:NO_DEAL_OBJECT|Failed to get working deal")} end
{_LUA_AGREEMENT_TURNS}
{_LUA_DUMP_ITEMS}
{offer_lua}
{request_lua}
{items_lua}
{built_check}
{snap_lua}
local sentSeq = __civmcp_dipl_seq or 0
DealManager.SendWorkingDeal(DealProposalAction.{action}, me, target)
print("SENT|" .. tostring(DealProposalAction.{action}) .. "|" .. sentSeq)
print("{SENTINEL}")
"""


def build_test_trade(
    other_player_id: int,
    offer_items: list[dict],
    request_items: list[dict],
    session_id: int | None = None,
) -> str:
    """Step 3 (test): build the deal and send it as EQUALIZE (InGame).

    Needs the session from steps 1 and 2 to be acknowledged. Prints CIV,
    PROPOSED_ITEMS, ITEM lines and ``SENT|action|seq``. Does NOT commit.
    """
    return _build_deal_chunk(
        other_player_id, offer_items, request_items, "EQUALIZE", True, False, session_id
    )


def build_inspect_trade(
    other_player_id: int,
    offer_items: list[dict],
    request_items: list[dict],
    session_id: int | None = None,
    check_pending: bool = True,
    expected: list[str] | None = None,
) -> str:
    """Step 3a (send): build the deal and send it as INSPECT (InGame).

    This is the deal screen's first statement to an AI (its auto-propose,
    DiplomacyDealView ProposeWorkingDeal(true)): the AI answers whether it
    would accept the deal as it stands. Prints CIV, SNAP lines and
    ``SENT|action|seq``, or PENDING_DEAL (nothing touched) while a deal is
    still pending in the game.
    """
    return _build_deal_chunk(
        other_player_id, offer_items, request_items, "INSPECT", False, True,
        session_id, check_pending, expected,
    )


def build_propose_trade(
    other_player_id: int,
    offer_items: list[dict],
    request_items: list[dict],
    session_id: int | None = None,
    check_pending: bool = False,
    expected: list[str] | None = None,
) -> str:
    """Step 3 (send): build the deal and send it as PROPOSED (InGame).

    offer_items: items we give to them (from us).
    request_items: items we want from them.
    Each item dict: {type: GOLD|RESOURCE|FAVOR|AGREEMENT|CITY, amount: int, name: str, duration: int, subtype: str, city_id: int}
    Prints CIV, SNAP lines (state before the deal) and ``SENT|action|seq``.
    """
    return _build_deal_chunk(
        other_player_id, offer_items, request_items, "PROPOSED", False, True,
        session_id, check_pending, expected,
    )


def build_trade_counter(other_player_id: int) -> str:
    """Step 4 (test): read the AI's answer to an EQUALIZE as AI_COUNTER items."""
    return f"""
local me = Game.GetLocalPlayer()
local target = {lua_int(other_player_id, "player id")}
{_LUA_DUMP_ITEMS}
local inDeal = DealManager.GetWorkingDeal(DealDirection.INCOMING, me, target)
print("AI_COUNTER")
if inDeal and inDeal:GetItemCount() and inDeal:GetItemCount() > 0 then
    dumpItems(inDeal)
else
    print("REJECTED")
end
print("{SENTINEL}")
"""


_KEY_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_|*?-")


def _safe_keys(keys: list[str]) -> str:
    """The keys as one ';'-joined Lua string body; refuses anything unexpected."""
    for key in keys:
        if not key or not set(key) <= _KEY_CHARS:
            raise ValueError(f"unsafe deal term key: {key!r}")
    return ";".join(keys)


def term_keys(offer_items: list[dict], request_items: list[dict]) -> list[str] | None:
    """What the deal built from these items must look like, or None if unverifiable.

    Keys are ``SIDE|KIND|amount|name|duration`` (SIDE US = we give), the same
    format the Lua ``termKey`` computes from the deal items. A duration of
    ``*`` means any (an Open Borders item with no explicit duration, whose
    length comes from the game). Only gold, gold per turn, resources, favor
    and Open Borders can be verified; anything else returns None.
    """
    keys: list[str] = []
    for items, side in ((offer_items, "US"), (request_items, "THEM")):
        for item in items:
            kind = str(item["type"]).upper()
            amount = int(item.get("amount", 0) or 0)
            duration = int(item.get("duration", 0) or 0)
            if kind == "GOLD":
                keys.append(f"{side}|GOLD|{amount}||{duration}")
            elif kind == "RESOURCE":
                name = lua_ident(item["name"], "resource name")
                res_amount = int(item.get("amount", 1) or 1)
                res_duration = int(item.get("duration", 30) or 30)
                keys.append(f"{side}|RESOURCE|{res_amount}|{name}|{res_duration}")
            elif kind == "FAVOR":
                keys.append(f"{side}|FAVOR|{amount}||0")
            elif kind == "AGREEMENT" and str(item["subtype"]).upper() == "OPEN_BORDERS":
                keys.append(f"{side}|AGREEMENT|0|OPEN_BORDERS|{duration or '*'}")
            else:
                return None
    return sorted(keys)


def keys_match(expected: list[str], actual: list[str]) -> bool:
    """Multiset match of ``actual`` keys against ``expected`` (``*`` = any duration)."""
    exact = list(expected)
    wild = [k[:-1] for k in exact if k.endswith("|*")]
    exact = [k for k in exact if not k.endswith("|*")]
    for key in actual:
        if key in exact:
            exact.remove(key)
            continue
        prefix = key.rsplit("|", 1)[0] + "|"
        if prefix in wild:
            wild.remove(prefix)
            continue
        return False
    return not exact and not wild


def parse_terms(lines: list[str]) -> list[str] | None:
    """The ``TERMS|k;k`` line of a deal chunk: the keys of the deal as built."""
    for line in lines:
        if line.startswith("TERMS|"):
            body = line.split("|", 1)[1]
            return [k for k in body.split(";") if k]
    return None


def build_trade_accept(
    other_player_id: int,
    session_id: int | None = None,
    expected: list[str] | None = None,
    check_pending: bool = False,
    accept: bool = True,
) -> str:
    """Step 4 (send): accept the AI's answer to our proposal, if it left one.

    ``expected`` (the exact ``TERMS`` keys of the deal this call built) is
    required; without it the chunk prints ``ERR:NO_EXPECTED_TERMS`` and sends
    nothing. Unless the incoming deal's items match them exactly,
    durations included, and the game's ``AreWorkingDealsEqual`` agrees (the deal
    screen's own check), nothing is sent and ``TERMS_DIFFER|...`` is printed after
    the WEGIVE/THEYGIVE lines of what came in. ``accept=False`` only reads: the
    incoming terms are printed and ``TERMS_DIFFER`` follows (an ADJUSTED answer is
    a counter and is never accepted). A failed read of the incoming deal prints
    ``INCOMING_READ_ERROR|msg``, not NO_INCOMING.
    ``check_pending`` prints PENDING_DEAL and sends nothing while the game
    still has a pending deal (the deal screen hides Accept then).

    Prints ``SESSION_CHANGED|sid`` (and accepts nothing) when the open session
    is not the one we opened. Prints NO_INCOMING when the AI left no deal to
    accept (it either enacted ours itself or refused); otherwise WEGIVE/THEYGIVE
    term lines, ``AITEM|US/THEM|type|amount|duration|name|subtype`` lines (the
    terms actually accepted, resource and agreement names resolved) and
    ``ACCEPT_SENT|seq``.
    """
    if expected is None:
        # Fails closed: accepting needs the exact terms of the deal we built.
        return (
            f'print("ERR:NO_EXPECTED_TERMS|accepting needs the built terms; nothing sent")\n'
            f'print("{SENTINEL}")'
        )
    expect = "nil" if session_id is None else str(lua_int(session_id, "session id"))
    owner = _LUA_OWN_SESSION
    pending_guard = (
        f"""local pendingDeal = false
pcall(function() pendingDeal = DealManager.HasPendingDeal(me, target) end)
if pendingDeal then print("PENDING_DEAL") print("{SENTINEL}") return end"""
        if check_pending
        else ""
    )
    adjusted_guard = (
        ""
        if accept
        else f"""print("TERMS_DIFFER|adjusted answer is a counter") print("{SENTINEL}") do return end
"""
    )
    terms_guard = adjusted_guard + f"""local want = {{}}
for k in string.gmatch("{_safe_keys(expected)}", "[^;]+") do want[k] = (want[k] or 0) + 1 end
local same = true
for _, k in ipairs(keys) do
    if (want[k] or 0) == 0 then same = false else want[k] = want[k] - 1 end
end
for _, n in pairs(want) do if n ~= 0 then same = false end end
if not same then
    print("TERMS_DIFFER|" .. table.concat(keys, ";")) print("{SENTINEL}") return
end
-- The deal screen's own check before it sends ACCEPTED.
local okEq, equalDeals = pcall(function() return DealManager.AreWorkingDealsEqual(me, target) end)
if not (okEq and equalDeals) then
    print("TERMS_DIFFER|working deals not equal") print("{SENTINEL}") return
end"""
    return f"""
local me = Game.GetLocalPlayer()
local target = {lua_int(other_player_id, "player id")}
local sid = DiplomacyManager.FindOpenSessionID(me, target)
if not sid or sid < 0 then print("NO_SESSION") print("{SENTINEL}") return end
{owner}if not ownSession or ({expect} and sid ~= {expect}) then print("SESSION_CHANGED|" .. sid) print("{SENTINEL}") return end
{pending_guard}
local ok, respDeal = pcall(function()
    return DealManager.GetWorkingDeal(DealDirection.INCOMING, me, target)
end)
if not ok then
    print("INCOMING_READ_ERROR|" .. tostring(respDeal)) print("{SENTINEL}") return
end
local okCount, count = false, 0
if respDeal then okCount, count = pcall(function() return respDeal:GetItemCount() end) end
if respDeal and not okCount then
    print("INCOMING_READ_ERROR|item count unreadable") print("{SENTINEL}") return
end
if not (respDeal and count and count > 0) then
    print("NO_INCOMING") print("{SENTINEL}") return
end
{_LUA_TERM_KEY}
local keys = {{}}
for item in respDeal:Items() do
    local fromID = item:GetFromPlayerID()
    local iType = item:GetType()
    local subType = item:GetSubType() or -1
    local amount = item:GetAmount() or 0
    local duration = item:GetDuration() or 0
    local desc = "Unknown"
    if iType == DealItemTypes.GOLD then
        if duration > 0 then desc = amount .. " gold/turn (" .. duration .. " turns)"
        else desc = amount .. " gold" end
    elseif iType == DealItemTypes.AGREEMENTS then
        if subType == DealAgreementTypes.OPEN_BORDERS then desc = "Open Borders"
        elseif subType == DealAgreementTypes.JOINT_WAR then desc = "Joint War"
        else desc = "Agreement" end
    elseif iType == DealItemTypes.RESOURCES then
        local res = GameInfo.Resources[item:GetValueType() or -1]
        local rName = res and Locale.Lookup(res.Name) or "Resource"
        if duration > 0 then desc = amount .. "x " .. rName .. " (" .. duration .. "t)"
        else desc = amount .. "x " .. rName end
    elseif iType == DealItemTypes.FAVOR then
        desc = amount .. " Diplomatic Favor"
    elseif iType == DealItemTypes.CITIES then
        desc = "City"
    end
    print((fromID == me and "WEGIVE|" or "THEYGIVE|") .. desc)
    local tn, vn = "OTHER", ""
    if iType == DealItemTypes.GOLD then tn = "GOLD"
    elseif iType == DealItemTypes.FAVOR then tn = "FAVOR"
    elseif iType == DealItemTypes.RESOURCES then
        tn = "RESOURCE"
        local r = GameInfo.Resources[item:GetValueType() or -1]
        vn = r and r.ResourceType or ""
    elseif iType == DealItemTypes.AGREEMENTS then
        tn = "AGREEMENT"
        if subType == DealAgreementTypes.OPEN_BORDERS then vn = "OPEN_BORDERS" end
    end
    print("AITEM|" .. (fromID == me and "US" or "THEM") .. "|" .. tn .. "|" .. amount .. "|" .. duration .. "|" .. vn)
    keys[#keys + 1] = termKey(item)
end
{terms_guard}
{_lua_snapshot([], "respDeal")}
local sentSeq = __civmcp_dipl_seq or 0
DealManager.SendWorkingDeal(DealProposalAction.ACCEPTED, me, target)
print("ACCEPT_SENT|" .. sentSeq)
print("{SENTINEL}")
"""


def build_trade_diag(other_player_id: int) -> str:
    """Read-only state of a trade whose AI reply is stuck: ``DIAG|...`` one line."""
    return f"""
local me = Game.GetLocalPlayer()
local target = {lua_int(other_player_id, "player id")}
local pend, inc, sid, queued = "?", "?", "?", "?"
pcall(function() pend = tostring(DealManager.HasPendingDeal(me, target)) end)
pcall(function()
    local d = DealManager.GetWorkingDeal(DealDirection.INCOMING, me, target)
    inc = d and tostring(d:GetItemCount()) or "none"
end)
pcall(function() sid = tostring(DiplomacyManager.FindOpenSessionID(me, target)) end)
pcall(function() queued = tostring(DiplomacyManager.HasQueuedSession(me)) end)
print("DIAG|pending_deal=" .. pend .. " incoming_items=" .. inc .. " session=" .. sid .. " queued=" .. queued)
print("{SENTINEL}")
"""


def build_trade_snapshot(other_player_id: int, resource_names: list[str]) -> str:
    """Our gold, gold per turn, favor, open borders and the deal's resources."""
    return f"""
local me = Game.GetLocalPlayer()
local target = {lua_int(other_player_id, "player id")}
{_lua_snapshot(resource_names)}
print("{SENTINEL}")
"""


def build_diplo_queue_check() -> str:
    """Prints ``DQ|me|turn|queued|openSessions|gen`` for the queued-session watch.

    queued is 1/0 only when DiplomacyManager.HasQueuedSession(me) returns a
    boolean, and ? when the call fails or returns anything else. openSessions counts our open sessions with anyone. gen is the
    recorder's Lua-state id, or nil when no trade ran since the last load.
    """
    return f"""
local me = Game.GetLocalPlayer()
local queued = "?"
local okQ, q = pcall(function() return DiplomacyManager.HasQueuedSession(me) end)
if okQ and type(q) == "boolean" then queued = q and "1" or "0" end
local open = 0
for i = 0, 62 do
    if i ~= me and Players[i] and Players[i]:IsAlive() then
        local okS, sid = pcall(DiplomacyManager.FindOpenSessionID, me, i)
        if okS and sid and sid >= 0 then open = open + 1 end
    end
end
print("DQ|" .. me .. "|" .. Game.GetCurrentGameTurn() .. "|" .. queued .. "|" .. open .. "|" .. tostring(__civmcp_gen))
print("{SENTINEL}")
"""


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------


@dataclass
class TradeEvent:
    seq: int
    frm: int
    to: int
    session_id: int
    statement: str
    subtype: str
    act_raw: int
    act: str
    resp_raw: int
    resp: str
    rtype: str


@dataclass
class TradePoll:
    events: list[TradeEvent] = field(default_factory=list)
    session_open: bool = False
    session_id: int = -1
    seq: int = 0
    recorder: bool = False
    error: str = ""


@dataclass
class TradeSnapshot:
    gold: int = 0
    gpt: float = 0.0
    favor: int = 0
    open_borders: int = 0
    resources: dict[str, int] = field(default_factory=dict)


@dataclass
class QueueCheck:
    player: int
    turn: int
    queued: bool | None
    open_sessions: int
    gen: str = ""


def _to_int(text: str, default: int = -1) -> int:
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return default


def _to_float(text: str) -> float:
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def first_error(lines: list[str]) -> str:
    """The message of the first ERR:/unsupported line, or ''."""
    from civ_mcp.lua._helpers import UNSUPPORTED_PREFIX

    for line in lines:
        if line.startswith(UNSUPPORTED_PREFIX):
            return line[len(UNSUPPORTED_PREFIX) :]
        if line.startswith("ERR:"):
            return line[4:].replace("|", ": ", 1)
    return ""


def parse_trade_events(lines: list[str]) -> TradePoll:
    poll = TradePoll()
    raise_if_unsupported(lines)
    poll.error = first_error(lines)
    for line in lines:
        parts = line.split("|")
        tag = parts[0]
        if tag == "REC" and len(parts) > 1:
            poll.recorder = parts[1] == "1"
        elif tag == "SES" and len(parts) > 1:
            poll.session_id = _to_int(parts[1])
            poll.session_open = poll.session_id >= 0
        elif tag == "SEQ" and len(parts) > 1:
            poll.seq = _to_int(parts[1], 0)
        elif tag == "EVT" and len(parts) >= 12:
            poll.events.append(
                TradeEvent(
                    seq=_to_int(parts[1], 0),
                    frm=_to_int(parts[2]),
                    to=_to_int(parts[3]),
                    session_id=_to_int(parts[4]),
                    statement=parts[5],
                    subtype=parts[6],
                    act_raw=_to_int(parts[7]),
                    act=parts[8],
                    resp_raw=_to_int(parts[9]),
                    resp=parts[10],
                    rtype=parts[11],
                )
            )
    return poll


def parse_trade_snapshot(lines: list[str]) -> TradeSnapshot | None:
    snap: TradeSnapshot | None = None
    resources: dict[str, int] = {}
    for line in lines:
        parts = line.split("|")
        if parts[0] == "SNAP" and len(parts) >= 5:
            snap = TradeSnapshot(
                gold=_to_int(parts[1], 0),
                gpt=_to_float(parts[2]),
                favor=_to_int(parts[3], 0),
                open_borders=_to_int(parts[4], 0),
            )
        elif parts[0] == "SNAPRES" and len(parts) >= 3:
            resources[parts[1]] = _to_int(parts[2], 0)
    if snap is not None:
        snap.resources = resources
    return snap


def parse_sent(lines: list[str]) -> tuple[int, int] | None:
    """``SENT|action|seq`` as (action value, recorder seq before the send)."""
    for line in lines:
        parts = line.split("|")
        if parts[0] == "SENT" and len(parts) >= 3:
            return _to_int(parts[1]), _to_int(parts[2], 0)
    return None


def parse_diplo_queue_check(lines: list[str]) -> QueueCheck | None:
    for line in lines:
        parts = line.split("|")
        if parts[0] == "DQ" and len(parts) >= 5:
            queued = {"1": True, "0": False}.get(parts[3])
            return QueueCheck(
                player=_to_int(parts[1], 0),
                turn=_to_int(parts[2], 0),
                queued=queued,
                open_sessions=_to_int(parts[4], 0),
                gen=parts[5] if len(parts) > 5 and parts[5] != "nil" else "",
            )
    return None
