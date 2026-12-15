"""Small guards and geometry helpers for turn scripts.

All of them take the ``civ`` client and/or a snapshot report and are safe to
call from inside ``civ.chain(...)``.
"""

from __future__ import annotations

from typing import Any, Iterable

from civ_mcp.lua._helpers import SENTINEL
from civ_mcp.scripting.errors import Abort


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def require(cond: Any, msg: str) -> None:
    if not cond:
        raise Abort(msg)


def _pairs(lines: list[str], tag: str) -> list[tuple[int, int]]:
    out = []
    for line in lines:
        parts = line.strip().split("|")
        if len(parts) == 3 and parts[0] == tag:
            try:
                out.append((int(parts[1]), int(parts[2])))
            except ValueError:
                continue
    return out


def distance(civ: Any, x1: int, y1: int, x2: int, y2: int) -> int:
    """Hex distance via the game's own Map.GetPlotDistance."""
    code = (
        f"print(Map.GetPlotDistance({int(x1)}, {int(y1)}, {int(x2)}, {int(y2)}))\n"
        f'print("{SENTINEL}")'
    )
    for line in civ.lua(code, context="gamecore", readonly=True):
        s = line.strip()
        if s.lstrip("-").isdigit():
            return int(s)
    raise Abort("distance query returned no value")


def hot_zone_hits(
    civ: Any, report: Any, points: Iterable[tuple[int, int]]
) -> set[tuple[int, int]]:
    """Subset of ``points`` inside any hot zone, using one Lua call for all."""
    pts = sorted({(int(x), int(y)) for x, y in points})
    zones = _get(report, "hot_zones") or []
    if not pts or not zones:
        return set()
    zs = ",".join(f"{{{int(_get(z, 'x'))},{int(_get(z, 'y'))},{int(_get(z, 'r'))}}}" for z in zones)
    ps = ",".join(f"{{{x},{y}}}" for x, y in pts)
    code = f"""
local zones = {{{zs}}}
local pts = {{{ps}}}
for _, p in ipairs(pts) do
    for _, z in ipairs(zones) do
        if Map.GetPlotDistance(p[1], p[2], z[1], z[2]) <= z[3] then
            print("HIT|" .. p[1] .. "|" .. p[2])
            break
        end
    end
end
print("HOTZONE_OK")
print("{SENTINEL}")
"""
    try:
        lines = civ.lua(code, context="gamecore", readonly=True)
    except Exception:
        lines = []
    if not any(str(line).strip() == "HOTZONE_OK" for line in lines):
        # Fail closed: without an exact answer, use the box test, which only over-reports.
        return {p for p in pts if _chebyshev_in_zone(report, *p)}
    return set(_pairs(lines, "HIT"))


def cheb(ax: int, ay: int, bx: int, by: int, map_info: Any = None) -> int:
    """max(|dx|, |dy|), a lower bound on hex distance; wraps x when the map does."""
    dx, dy = abs(ax - bx), abs(ay - by)
    w = _get(map_info, "w") if map_info else None
    if w and _get(map_info, "wrap_x"):
        dx = min(dx, int(w) - dx)
    return max(dx, dy)


def _chebyshev_in_zone(report: Any, x: int, y: int) -> bool:
    # Hex distance is never smaller than max(|dx|, |dy|), so this over-reports.
    m = _get(report, "map")
    for z in _get(report, "hot_zones") or []:
        if cheb(x, y, _get(z, "x"), _get(z, "y"), m) <= _get(z, "r"):
            return True
    return False


def in_hot_zone(report: Any, x: int, y: int, civ: Any = None) -> bool:
    """True if (x, y) is inside a hot zone of the report.

    With ``civ`` the check is exact (one Lua call). Without it, a conservative
    box test is used that can only over-report, never miss a real hit.
    """
    zones = _get(report, "hot_zones") or []
    if not zones:
        return False
    if civ is None:
        return _chebyshev_in_zone(report, int(x), int(y))
    return (int(x), int(y)) in hot_zone_hits(civ, report, [(x, y)])


def wounded_exposed(report: Any) -> list:
    return [w for w in (_get(report, "tripwires") or []) if _get(w, "kind") == "WOUNDED_EXPOSED"]


# Fallback when a snapshot has no unit class data; the snapshot adds every
# unit type whose Units row has BuildCharges > 0.
BUILDER_TYPES = frozenset({"UNIT_BUILDER", "UNIT_MILITARY_ENGINEER"})


def cavalry_exposed(report: Any) -> list:
    """CAVALRY_EXPOSED tripwires: our cavalry within 2 tiles of a hostile anti-cavalry unit."""
    return [w for w in (_get(report, "tripwires") or []) if _get(w, "kind") == "CAVALRY_EXPOSED"]


def idle_builders(src: Any, builder_types: Iterable[str] | None = None) -> list:
    """Our builders with charges and moves left (still able to act this turn).

    ``src`` is a list of unit rows (snapshot, report or UnitInfo) or a
    snapshot/report dict holding ``units``. A snapshot's own ``unit_classes``
    builder types are added to ``BUILDER_TYPES`` unless ``builder_types`` is given.
    """
    if isinstance(src, dict):
        units = src.get("units") or []
        extra = (src.get("unit_classes") or {}).get("builder") or []
    else:
        units, extra = src or [], []
    types = set(builder_types) if builder_types is not None else set(BUILDER_TYPES) | set(extra)
    out = []
    for u in units:
        charges = _get(u, "build_charges", _get(u, "charges", 0)) or 0
        moves = _get(u, "moves_remaining", _get(u, "moves", 0)) or 0
        if _get(u, "unit_type") in types and charges > 0 and moves > 0:
            out.append(u)
    return out


def siege_ring_gaps(civ: Any, cx: int, cy: int) -> list[tuple[int, int]]:
    """Ring tiles neither occupied by our military nor next to one of our ZoC units.

    Any military unit occupies a tile, but only units with ZoneOfControl in
    the game data (melee, anti-cavalry, cavalry, recon; not ranged or siege)
    cover the tiles next to them.
    """
    code = f"""
local me = Game.GetLocalPlayer()
local mil, zoc = {{}}, {{}}
for _, u in Players[me]:GetUnits():Members() do
    local ux, uy = u:GetX(), u:GetY()
    if ux ~= -9999 then
        local e = GameInfo.Units[u:GetType()]
        if e and ((e.Combat or 0) > 0 or (e.RangedCombat or 0) > 0) then
            local key = ux .. "," .. uy
            mil[key] = true
            if e.ZoneOfControl then zoc[key] = true end
        end
    end
end
local function covered(p)
    if mil[p:GetX() .. "," .. p:GetY()] then return true end
    for d = 0, 5 do
        local n = Map.GetAdjacentPlot(p:GetX(), p:GetY(), d)
        if n and zoc[n:GetX() .. "," .. n:GetY()] then return true end
    end
    return false
end
for d = 0, 5 do
    local p = Map.GetAdjacentPlot({int(cx)}, {int(cy)}, d)
    if p then
        local ok, imp = pcall(function() return p:IsImpassable() end)
        if not (ok and imp) and not covered(p) then
            print("GAP|" .. p:GetX() .. "|" .. p:GetY())
        end
    end
end
print("{SENTINEL}")
"""
    return _pairs(civ.lua(code, context="ingame", readonly=True), "GAP")


def river_safe_tiles(civ: Any, tx: int, ty: int) -> list[tuple[int, int]]:
    """Tiles adjacent to (tx, ty) from which a melee attack is not across a river."""
    code = f"""
local t = Map.GetPlot({int(tx)}, {int(ty)})
if t then
    for d = 0, 5 do
        local a = Map.GetAdjacentPlot({int(tx)}, {int(ty)}, d)
        if a and not t:IsRiverCrossingToPlot(a) then
            print("SAFE|" .. a:GetX() .. "|" .. a:GetY())
        end
    end
end
print("{SENTINEL}")
"""
    return _pairs(civ.lua(code, context="ingame", readonly=True), "SAFE")


def move_and_verify(civ: Any, unit_id: int, x: int, y: int) -> str:
    """Issue a move and raise Abort if the game reports an error.

    Refuses (Abort) units listed in the plan's user_units.
    """
    require_not_user_unit(civ, unit_id)
    res = civ.tool("unit_action", unit_id=unit_id, action="move", target_x=x, target_y=y)
    if str(res).lstrip().startswith("Error"):
        raise Abort(f"move {unit_id} to ({x},{y}) failed: {str(res)[:160]}")
    return res


def user_units(civ: Any) -> set[int]:
    """Unit ids the plan marks as user-controlled (cached on the client for the run).

    Raises Abort if the plan can't be read, so the chain stops instead of
    treating every unit as ours.
    """
    cached = getattr(civ, "_user_units", None)
    if cached is not None:
        return cached
    ids: set[int] = set()
    ident = getattr(civ, "identity", None)
    if callable(ident):
        from civ_mcp.scripting.orders import Plan

        try:
            ids = set(Plan.load(_get(ident(), "game_id"), strict=True).user_units)
        except Exception as e:
            raise Abort(f"could not read the plan's user_units: {e}") from e
    try:
        civ._user_units = ids
    except AttributeError:
        pass
    return ids


def confirmed_unit_ids(civ: Any) -> list[int] | None:
    """Our unit ids from a read that confirmed it completed, else None.

    get_unit_ids raises unless its end marker and count arrive, so a timed-out
    or partial reply never looks like "no units".
    """
    try:
        return [int(u) for u in civ.q("get_unit_ids")]
    except Exception:
        return None


def require_not_user_unit(civ: Any, unit_id: int) -> None:
    """Abort the chain if the user drives this unit by hand."""
    if int(unit_id) in user_units(civ):
        raise Abort(f"unit {unit_id} is user-controlled (plan user_units)")


def skip_rest(civ: Any, extra_exclude: Iterable[int] = ()) -> str:
    """skip_remaining_units, leaving user-controlled units (and extra_exclude) alone."""
    ids = sorted(user_units(civ) | {int(u) for u in extra_exclude})
    return civ.tool("skip_remaining_units", exclude_ids=",".join(str(u) for u in ids))
