"""Per-turn state snapshot and the "what happened since I last looked" report.

``capture`` runs inside the daemon before ``end_turn``; ``build_report`` diffs
that stored snapshot against a fresh one so the model gets one compact digest
instead of re-querying units, cities and threats every turn.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from civ_mcp.lua._helpers import SENTINEL
from civ_mcp.lua.cities import (
    POWERED_PROJECTS,
    amenity_shortfall,
    build_reactor_query,
    format_fuel,
    fuel_stock,
    parse_reactors,
    power_shortfall,
    project_progress_text,
    reactor_at_risk,
    reactor_risk_message,
)
from civ_mcp.lua.diplomacy import build_nuke_watch_query, parse_nuke_watch
from civ_mcp.lua.espionage import build_spy_capacity_query, parse_spy_capacity
from civ_mcp.lua.governance import build_society_query, parse_society_lines
from civ_mcp.lua.map import (
    build_huts_query,
    build_pins_query,
    build_stockpile_query,
    parse_huts,
    parse_pins,
    parse_stockpile_response,
)
from civ_mcp.lua.units import build_unit_class_query, parse_unit_classes
from civ_mcp.lua.victory import SPACE_PROJECT_LABELS
from civ_mcp.nukes import banner_lines, classify, event_line, valid, wmd_war_line
from civ_mcp.scripting.helpers import BUILDER_TYPES
from civ_mcp.space_race import fetch_space_race

log = logging.getLogger(__name__)

# Warn about a Dark Age when the era can end within this many turns.
ERA_DARK_WARN_TURNS = 10

# Cheap era score moments, appended to the ERA_DARK_RISK wire.
ERA_MOMENTS = (
    "clear a barb camp +2/+3, first suzerain +2, high-adjacency district +3, "
    "unique district +4, wonder +4, meet a civ +1"
)

# Our cavalry this close (hex distance) to a hostile anti-cavalry unit is exposed.
CAVALRY_DIST = 2
# A goody hut this close to one of our land units is a tripwire.
HUT_WIRE_DIST = 4

# A hostile unit this close (hex distance) to one of our cities is a tripwire.
ENEMY_NEAR_CITY_DIST = 4
# Own unit below this HP fraction with a hostile within WOUNDED_DIST is exposed.
WOUNDED_HP_FRAC = 0.6
WOUNDED_DIST = 2
# Loyalty drop (points since last turn) worth reporting.
LOYALTY_DROP = 5
# Loyalty flips within this many turns trip the wire.
LOYALTY_FLIP_TURNS = 10
# Rival military strength growth worth reporting.
RIVAL_MILITARY_GROWTH = 0.20
# Hot zone radii.
THREAT_ZONE_R = 2
CITY_ZONE_R = 3
# Only distance pairs at or under this are kept.
MAX_PAIR_DIST = 6

# AMENITY_SHORT fires when at least this many cities are below need.
AMENITY_SHORT_CITIES = 3
# A rise of this many short cities since last turn is a diff note.
AMENITY_JUMP = 3

BARBARIAN_ID = 63
# A stored snapshot or end_turn text up to this many turns old still counts.
MAX_PREV_GAP = 2


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def threat_key(t: Any) -> str:
    """Stable id for a threat: owner plus per-owner unit index."""
    return f"{_get(t, 'owner_id', BARBARIAN_ID)}:{_get(t, 'unit_id', 0)}"


def _jsonable(v: Any) -> Any:
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return _jsonable(dataclasses.asdict(v))
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (set, frozenset)):
        return sorted(_jsonable(x) for x in v)
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def _is_mil(u: Any) -> bool:
    return (_get(u, "combat_strength", 0) or 0) > 0 or (
        _get(u, "ranged_strength", 0) or 0
    ) > 0


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


def build_distance_query(
    cities: list[tuple[int, int, int]],
    units: list[tuple[int, int, int]],
    threats: list[tuple[str, int, int]],
) -> str:
    """GameCore Lua: hex distances for city x threat and unit x threat pairs.

    Takes plain coordinates, so no unit lookup is needed in Lua. Prints
    ``CT|city_id|threat_key|d`` and ``UT|unit_id|threat_key|d`` for d <= 6.
    Also prints ``MAP|w|h|wrap_x`` (pcall-guarded) so one call covers map size.
    """

    def lst(rows: list[tuple[Any, int, int]], quote_first: bool) -> str:
        out = []
        for a, x, y in rows:
            first = f'"{a}"' if quote_first else str(int(a))
            out.append(f"{{{first},{int(x)},{int(y)}}}")
        return "{" + ",".join(out) + "}"

    return f"""
local cities = {lst(cities, False)}
local units = {lst(units, False)}
local threats = {lst(threats, True)}
local okg, gw, gh = pcall(function() return Map.GetGridSize() end)
if okg and gw and gh then
    local okw, wrap = pcall(function() return Map.IsWrapX() end)
    if not okw or wrap == nil then wrap = true end
    print("MAP|" .. gw .. "|" .. gh .. "|" .. (wrap and 1 or 0))
end
for _, t in ipairs(threats) do
    for _, c in ipairs(cities) do
        local d = Map.GetPlotDistance(c[2], c[3], t[2], t[3])
        if d <= {MAX_PAIR_DIST} then print("CT|" .. c[1] .. "|" .. t[1] .. "|" .. d) end
    end
    for _, u in ipairs(units) do
        local d = Map.GetPlotDistance(u[2], u[3], t[2], t[3])
        if d <= {MAX_PAIR_DIST} then print("UT|" .. u[1] .. "|" .. t[1] .. "|" .. d) end
    end
end
print("{SENTINEL}")
"""


def parse_map(lines: list[str]) -> dict[str, Any]:
    """Map size and x-wrap from the ``MAP|`` line; w/h are None when unknown."""
    for line in lines:
        parts = line.strip().split("|")
        if len(parts) == 4 and parts[0] == "MAP":
            try:
                return {"w": int(parts[1]), "h": int(parts[2]), "wrap_x": parts[3] != "0"}
            except ValueError:
                break
    return {"w": None, "h": None, "wrap_x": True}


def parse_distances(lines: list[str]) -> dict[str, list[list[Any]]]:
    out: dict[str, list[list[Any]]] = {"city_threat": [], "unit_threat": []}
    for line in lines:
        parts = line.strip().split("|")
        if len(parts) != 4 or parts[0] not in ("CT", "UT"):
            continue
        try:
            row = [int(parts[1]), parts[2], int(parts[3])]
        except ValueError:
            continue
        out["city_threat" if parts[0] == "CT" else "unit_threat"].append(row)
    return out


async def capture(gs: Any) -> dict:
    """Snapshot the empire and nearby threats from a live GameState."""
    errors: list[str] = []
    civ_type, seed = await gs.get_game_identity()
    game_id = f"{civ_type}_{seed}"
    ov = await gs.get_game_overview()
    units = await gs.get_units()
    cities_res = await gs.get_cities()
    cities = cities_res[0] if isinstance(cities_res, tuple) else cities_res
    threats = await gs.get_threat_scan()

    civs: list[dict] = []
    try:
        for c in await gs.get_diplomacy():
            if not _get(c, "has_met", False):
                continue
            civs.append(
                {
                    "player_id": _get(c, "player_id"),
                    "civ_name": _get(c, "civ_name"),
                    "is_at_war": bool(_get(c, "is_at_war", False)),
                    "diplomatic_state": _get(c, "diplomatic_state", "UNKNOWN"),
                    "military_strength": _get(c, "military_strength", 0),
                    "num_cities": _get(c, "num_cities", 0),
                }
            )
    except Exception as e:
        errors.append(f"diplomacy: {e}")

    notes: list[dict] = []
    try:
        for n in await gs.get_notifications():
            notes.append(
                {
                    "type_name": _get(n, "type_name", ""),
                    "message": _get(n, "message", ""),
                }
            )
    except Exception as e:
        errors.append(f"notifications: {e}")

    snap_threats = []
    for t in threats:
        d = _jsonable(t)
        d["key"] = threat_key(t)
        snap_threats.append(d)

    distances: dict[str, list[list[Any]]] = {"city_threat": [], "unit_threat": []}
    map_info = parse_map([])
    mil_units = [(u.unit_id, u.x, u.y) for u in units if _is_mil(u)]
    city_pts = [(c.city_id, c.x, c.y) for c in cities]
    threat_pts = [(t["key"], t["x"], t["y"]) for t in snap_threats]
    try:
        lines = await gs.conn.execute_read(
            build_distance_query(city_pts, mil_units, threat_pts)
        )
        distances = parse_distances(lines)
        map_info = parse_map(lines)
    except Exception as e:
        errors.append(f"distances: {e}")

    space: list[dict] = []
    try:
        space = await fetch_space_race(gs.conn)
    except Exception as e:
        errors.append(f"space: {e}")

    reactors: list[dict] = []
    try:
        reactors = parse_reactors(await gs.conn.execute_write(build_reactor_query()))
    except Exception as e:
        errors.append(f"reactors: {e}")

    wc: dict | None = None
    try:
        st = await gs.get_world_congress()
        if st.turns_until_next >= 0 or st.is_in_session:
            wc = {
                "turns": st.turns_until_next,
                "in_session": bool(st.is_in_session),
                "favor": st.favor,
                "resolutions": len(st.resolutions or []),
            }
    except ValueError:
        pass  # ruleset without a World Congress
    except Exception as e:
        errors.append(f"world_congress: {e}")

    city_rows = [_jsonable(c) for c in cities]
    fuel: dict[str, int] = {}
    if any(power_shortfall(c) > 0 for c in city_rows):
        try:
            fuel = fuel_stock(
                parse_stockpile_response(await gs.conn.execute_write(build_stockpile_query()))
            )
        except Exception as e:
            errors.append(f"fuel: {e}")

    nukes: dict | None = None
    try:
        nukes = parse_nuke_watch(await gs.conn.execute_write(build_nuke_watch_query()))
        if not valid(nukes):
            errors.append(f"nukes: fallout scan failed ({nukes.get('error') or 'no reply'})")
            nukes = None  # never a baseline; the daemon keeps the old one
    except Exception as e:
        errors.append(f"nukes: {e}")

    spies: dict | None = None
    try:
        sc = parse_spy_capacity(await gs.conn.execute_write(build_spy_capacity_query()))
        if sc is not None:
            spies = {"count": sc[0], "capacity": sc[1]}
    except Exception as e:
        errors.append(f"spies: {e}")

    societies: list[dict] | None = None
    try:
        rows = parse_society_lines(await gs.conn.execute_write(build_society_query()))
        if rows:
            societies = [
                {
                    "type": r.society_type,
                    "governor": r.governor_type,
                    "name": r.name,
                    "aware": r.aware,
                    "member": r.member,
                }
                for r in rows
            ]
    except Exception as e:
        errors.append(f"societies: {e}")

    unit_classes: dict[str, list[str]] = {"cavalry": [], "anti_cavalry": [], "builder": []}
    try:
        unit_classes = parse_unit_classes(await gs.conn.execute_write(build_unit_class_query()))
        if not any(unit_classes.values()):
            errors.append("unit_classes: no rows (cavalry and builder checks use fallbacks)")
    except Exception as e:
        errors.append(f"unit_classes: {e}")

    huts: list[dict] = []
    try:
        huts = parse_huts(await gs.conn.execute_write(build_huts_query()))
    except Exception as e:
        errors.append(f"huts: {e}")

    pins: list[dict] = []
    try:
        pins = parse_pins(await gs.conn.execute_write(build_pins_query()))
    except Exception as e:
        errors.append(f"pins: {e}")

    ov_d = _jsonable(ov)
    ov_d.pop("rankings", None)
    unit_rows = []
    for u in units:
        d = _jsonable(u)
        d.pop("targets", None)
        d.pop("valid_improvements", None)
        unit_rows.append(d)

    builder_types = set(BUILDER_TYPES) | set(unit_classes["builder"])
    builders = [
        {k: d.get(k) for k in ("unit_id", "unit_type", "x", "y", "build_charges")}
        for d in unit_rows
        if d.get("unit_type") in builder_types and (d.get("build_charges") or 0) > 0
    ]

    return {
        "game_id": game_id,
        "turn": ov.turn,
        "captured_at": time.time(),
        "overview": ov_d,
        "units": unit_rows,
        "cities": city_rows,
        "threats": snap_threats,
        "civs": civs,
        "notifications": notes,
        "distances": distances,
        "map": map_info,
        "space": space,
        "reactors": reactors,
        "wc": wc,
        "fuel": fuel,
        "nukes": nukes,
        "spies": spies,
        "societies": societies,
        "unit_classes": unit_classes,
        "huts": huts,
        "pins": pins,
        "turn_start": _turn_start(gs, ov.turn, builders),
        "errors": errors,
    }


def _turn_start(gs: Any, turn: int, builders: list[dict]) -> dict | None:
    """Builders as of the first capture of this turn (held on gs).

    Returns None when this capture is itself the first of the turn (for
    example after a daemon restart), so no baseline is ever faked.
    """
    held = getattr(gs, "_snapshot_turn_start", None)
    if isinstance(held, dict) and held.get("turn") == turn:
        return held
    try:
        gs._snapshot_turn_start = {"turn": turn, "builders": builders}
    except AttributeError:
        pass
    return None


def keep_nuke_baseline(snap: dict, old: dict | None) -> dict:
    """Carry the last good fallout baseline over a failed scan (in place)."""
    if isinstance(snap, dict) and "nukes" in snap and not valid(snap["nukes"]):
        if isinstance(old, dict) and valid(old.get("nukes")):
            snap["nukes"] = old["nukes"]
    return snap


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class SnapshotStore:
    def __init__(self, base_dir: Path | None = None) -> None:
        if base_dir is None:
            from civ_mcp.scripting.paths import state_dir

            base_dir = Path(state_dir()) / "snapshots"
        self.base_dir = Path(base_dir)

    def _pre(self, game_id: str) -> Path:
        return self.base_dir / f"pre_end_turn_{_safe(game_id)}.json"

    def _res(self, game_id: str) -> Path:
        return self.base_dir / f"end_turn_result_{_safe(game_id)}.json"

    def _soc(self, game_id: str) -> Path:
        return self.base_dir / f"reported_societies_{_safe(game_id)}.json"

    def save_pre_end_turn(self, game_id: str, snap: dict) -> None:
        _atomic_write(self._pre(game_id), json.dumps(snap))

    def load_pre_end_turn(self, game_id: str) -> dict | None:
        try:
            data = json.loads(self._pre(game_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def save_end_turn_result(self, game_id: str, turn: int, text: str) -> None:
        _atomic_write(self._res(game_id), json.dumps({"turn": turn, "text": text}))

    def load_end_turn_result(self, game_id: str) -> tuple[int, str] | None:
        try:
            data = json.loads(self._res(game_id).read_text(encoding="utf-8"))
            return int(data["turn"]), str(data["text"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save_reported_societies(self, game_id: str, types: set[str]) -> None:
        _atomic_write(self._soc(game_id), json.dumps({"types": sorted(types)}))

    def load_reported_societies(self, game_id: str) -> set[str] | None:
        try:
            data = json.loads(self._soc(game_id).read_text(encoding="utf-8"))
            return {str(t) for t in data["types"]}
        except (OSError, ValueError, KeyError, TypeError):
            return None


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _civ_map(snap: dict) -> dict[Any, dict]:
    return {c.get("player_id"): c for c in snap.get("civs") or []}


def _is_hostile(t: dict, civs: dict[Any, dict]) -> bool:
    if t.get("owner_id") == BARBARIAN_ID:
        return True
    if t.get("is_city_state"):
        return True  # the scan only lists city-state units when at war
    return bool((civs.get(t.get("owner_id")) or {}).get("is_at_war"))


def _compact_overview(ov: dict) -> dict:
    return {
        "gold": ov.get("gold"),
        "gpt": ov.get("gold_per_turn"),
        "science": ov.get("science_yield"),
        "culture": ov.get("culture_yield"),
        "faith": ov.get("faith"),
        "favor": ov.get("diplomatic_favor"),
        "research": ov.get("current_research"),
        "civic": ov.get("current_civic"),
        "era": ov.get("era_name"),
        "era_score": ov.get("era_score"),
        "era_dark": ov.get("era_dark_threshold"),
        "era_golden": ov.get("era_golden_threshold"),
        "era_turns_left": ov.get("era_turns_left"),
        "era_min_turns_left": ov.get("era_min_turns_left"),
        "era_max_turns_left": ov.get("era_max_turns_left"),
        "score": ov.get("score"),
        "num_cities": ov.get("num_cities"),
        "num_units": ov.get("num_units"),
    }


def _compact_city(c: dict) -> dict:
    return {
        "city_id": c.get("city_id"),
        "name": c.get("name"),
        "x": c.get("x"),
        "y": c.get("y"),
        "pop": c.get("population"),
        "building": c.get("currently_building"),
        "turns_left": c.get("production_turns_left"),
        "food_surplus": c.get("food_surplus"),
        "turns_to_grow": c.get("turns_to_grow"),
        "garrison_hp": c.get("garrison_hp"),
        "garrison_max_hp": c.get("garrison_max_hp"),
        "wall_hp": c.get("wall_hp"),
        "wall_max_hp": c.get("wall_max_hp"),
        "loyalty": c.get("loyalty"),
        "loyalty_per_turn": c.get("loyalty_per_turn"),
        "turns_to_loyalty_flip": c.get("turns_to_loyalty_flip"),
        "pillaged": len(c.get("pillaged_districts") or [])
        + len(c.get("pillaged_buildings") or [])
        + len(c.get("pillaged_improvements") or []),
        "amenities_have": c.get("amenities_have"),
        "amenities_need": c.get("amenities_need"),
        "project_progress": c.get("project_progress"),
        "project_cost": c.get("project_cost"),
        "power_required": c.get("power_required") or 0,
        "power_have": c.get("power_have") or 0,
        "power_full": c.get("power_full", True),
    }


def _compact_unit(u: dict) -> dict:
    return {
        "unit_id": u.get("unit_id"),
        "name": u.get("name"),
        "unit_type": u.get("unit_type"),
        "x": u.get("x"),
        "y": u.get("y"),
        "hp": u.get("health"),
        "max_hp": u.get("max_health"),
        "moves": u.get("moves_remaining"),
        "max_moves": u.get("max_moves"),
        "military": _is_mil(u),
        "charges": u.get("build_charges"),
        "formation": u.get("formation") or "",
    }


def _pillaged_set(c: dict) -> set[str]:
    out: set[str] = set()
    for field in ("pillaged_districts", "pillaged_buildings", "pillaged_improvements"):
        for item in c.get(field) or []:
            out.add(f"{field.split('_', 1)[1][:-1]}:{item}")
    return out


def _diff(cur: dict, prev: dict) -> list[dict]:
    out: list[dict] = []
    cur_units = {u["unit_id"]: u for u in cur.get("units") or []}
    for u in prev.get("units") or []:
        now = cur_units.get(u["unit_id"])
        label = f"{u.get('name') or u.get('unit_type')}"
        if now is None:
            out.append(
                {
                    "kind": "UNIT_LOST",
                    "msg": f"{label} at ({u['x']},{u['y']}) is gone "
                    "(killed, disbanded or consumed)",
                    "unit_id": u["unit_id"],
                    "x": u["x"],
                    "y": u["y"],
                }
            )
        elif (now.get("health") or 0) < (u.get("health") or 0):
            out.append(
                {
                    "kind": "UNIT_DAMAGED",
                    "msg": f"{label} HP {u.get('health')} -> {now.get('health')}"
                    f" at ({now['x']},{now['y']})",
                    "unit_id": u["unit_id"],
                    "x": now["x"],
                    "y": now["y"],
                }
            )

    cur_cities = {c["city_id"]: c for c in cur.get("cities") or []}
    for c in prev.get("cities") or []:
        now = cur_cities.get(c["city_id"])
        if now is None:
            out.append(
                {
                    "kind": "CITY_LOST",
                    "msg": f"City {c['name']} at ({c['x']},{c['y']}) is no longer ours",
                    "city_id": c["city_id"],
                    "x": c["x"],
                    "y": c["y"],
                }
            )
            continue
        for field, label in (("garrison_hp", "garrison"), ("wall_hp", "walls")):
            if (now.get(field) or 0) < (c.get(field) or 0):
                out.append(
                    {
                        "kind": "CITY_DAMAGED",
                        "msg": f"{c['name']} {label} HP {c.get(field)} -> "
                        f"{now.get(field)}",
                        "city_id": c["city_id"],
                        "x": c["x"],
                        "y": c["y"],
                    }
                )
        for item in sorted(_pillaged_set(now) - _pillaged_set(c)):
            out.append(
                {
                    "kind": "PILLAGED",
                    "msg": f"{c['name']}: newly pillaged {item}",
                    "city_id": c["city_id"],
                    "x": c["x"],
                    "y": c["y"],
                }
            )
        pl, nl = c.get("loyalty"), now.get("loyalty")
        if pl is not None and nl is not None:
            went_neg = (c.get("loyalty_per_turn") or 0) >= 0 and (
                now.get("loyalty_per_turn") or 0
            ) < 0
            if pl - nl > LOYALTY_DROP or went_neg:
                out.append(
                    {
                        "kind": "LOYALTY",
                        "msg": f"{c['name']} loyalty {pl:.0f} -> {nl:.0f} "
                        f"({now.get('loyalty_per_turn', 0):+.1f}/turn)",
                        "city_id": c["city_id"],
                        "x": c["x"],
                        "y": c["y"],
                    }
                )

    # Only cities with a readable count last time take part.
    readable = {
        c["city_id"]: c
        for c in prev.get("cities") or []
        if c.get("amenities_need") is not None and c.get("amenities_have") is not None
    }
    if readable:
        was = sum(1 for c in readable.values() if amenity_shortfall(c) > 0)
        short = [
            c
            for c in cur.get("cities") or []
            if c.get("city_id") in readable and amenity_shortfall(c) > 0
        ]
        if len(short) - was >= AMENITY_JUMP:
            out.append(
                {
                    "kind": "AMENITY_JUMP",
                    "msg": f"Cities below amenity need {was} -> {len(short)} "
                    "(lost luxuries? a war cancels luxury trades); expect a yield drop",
                    "count": len(short),
                }
            )

    prev_civs = _civ_map(prev)
    for pid, now in _civ_map(cur).items():
        old = prev_civs.get(pid)
        if old is None:
            continue
        name = now.get("civ_name")
        if now.get("is_at_war") and not old.get("is_at_war"):
            out.append({"kind": "NEW_WAR", "msg": f"War with {name}", "player_id": pid})
        if now.get("diplomatic_state") != old.get("diplomatic_state"):
            out.append(
                {
                    "kind": "DIPLO_STATE",
                    "msg": f"{name}: {old.get('diplomatic_state')} -> "
                    f"{now.get('diplomatic_state')}",
                    "player_id": pid,
                }
            )
        om, nm = old.get("military_strength") or 0, now.get("military_strength") or 0
        if om > 0 and nm > om * (1 + RIVAL_MILITARY_GROWTH):
            out.append(
                {
                    "kind": "RIVAL_MILITARY",
                    "msg": f"{name} military {om} -> {nm} "
                    f"(+{(nm - om) * 100 // om}%)",
                    "player_id": pid,
                }
            )

    prev_space = {r["player_id"]: r for r in prev.get("space") or []}
    me = (cur.get("overview") or {}).get("player_id")
    for r in cur.get("space") or []:
        old = prev_space.get(r["player_id"])
        if old is None or r["player_id"] == me:
            continue
        new = [
            SPACE_PROJECT_LABELS[i]
            for i, d in enumerate(r["done"])
            if d and not old["done"][i]
        ]
        if new:
            out.append(
                {
                    "kind": "SPACE_RACE",
                    "msg": f"{r['name']} completed {', '.join(new)} "
                    f"({r['count']}/4 space projects)",
                    "player_id": r["player_id"],
                }
            )

    prev_keys = {t.get("key") for t in prev.get("threats") or []}
    for t in cur.get("threats") or []:
        if t.get("key") not in prev_keys:
            out.append(
                {
                    "kind": "NEW_THREAT",
                    "msg": f"New {t.get('owner_name')} {t.get('unit_type')} at "
                    f"({t['x']},{t['y']})",
                    "key": t.get("key"),
                    "x": t["x"],
                    "y": t["y"],
                }
            )
    return out


def _min_by(rows: list[list[Any]], idx: int) -> dict[Any, dict[Any, int]]:
    out: dict[Any, dict[Any, int]] = {}
    for a, b, d in rows:
        key = (a, b)[idx]
        other = (a, b)[1 - idx]
        out.setdefault(key, {})[other] = d
    return out


def _tripwires(cur: dict, diff: list[dict], civs: dict[Any, dict]) -> list[dict]:
    wires: list[dict] = []
    threats = {t["key"]: t for t in cur.get("threats") or []}
    dist = cur.get("distances") or {}

    # Hostile non-civilian threats near each city (one wire per city).
    by_city = _min_by(dist.get("city_threat") or [], 0)
    for c in cur.get("cities") or []:
        near = []
        for key, d in (by_city.get(c["city_id"]) or {}).items():
            t = threats.get(key)
            if t and _is_mil(t) and _is_hostile(t, civs) and d <= ENEMY_NEAR_CITY_DIST:
                near.append((d, t))
        if not near:
            continue
        near.sort(key=lambda p: p[0])
        d, t = near[0]
        more = f" (+{len(near) - 1} more)" if len(near) > 1 else ""
        wires.append(
            {
                "kind": "ENEMY_NEAR_CITY",
                "msg": f"{t.get('owner_name')} {t.get('unit_type')} "
                f"{t.get('hp')}/{t.get('max_hp')}HP at ({t['x']},{t['y']}), "
                f"{d} from {c['name']}{more}",
                "x": t["x"],
                "y": t["y"],
                "city_id": c["city_id"],
                "distance": d,
                "count": len(near),
            }
        )

    # A rival at Mars or with the Exoplanet launched stays flagged every turn.
    flagged = {d.get("player_id") for d in diff if d["kind"] == "SPACE_RACE"}
    me = (cur.get("overview") or {}).get("player_id")
    for r in cur.get("space") or []:
        if r["player_id"] == me or r["player_id"] in flagged:
            continue
        done = r["done"]
        if r["count"] >= 3 or done[3]:
            have = ", ".join(l for l, d in zip(SPACE_PROJECT_LABELS, done) if d)
            wires.append(
                {
                    "kind": "SPACE_RACE",
                    "msg": f"{r['name']} has {r['count']}/4 space projects ({have})"
                    + (
                        f", Exoplanet ship {r['lightyears']}/{r['needed']} light years"
                        if done[3]
                        else ""
                    ),
                    "x": None,
                    "y": None,
                    "player_id": r["player_id"],
                }
            )

    for d in diff:
        if d["kind"] in ("NEW_WAR", "CITY_LOST", "SPACE_RACE"):
            w = dict(d)
            w.setdefault("x", None)
            w.setdefault("y", None)
            wires.append(w)

    for c in cur.get("cities") or []:
        g, gm = c.get("garrison_hp") or 0, c.get("garrison_max_hp") or 0
        w, wm = c.get("wall_hp") or 0, c.get("wall_max_hp") or 0
        bits = []
        if gm and g < gm:
            bits.append(f"garrison {g}/{gm}")
        if wm and w < wm:
            bits.append(f"walls {w}/{wm}")
        if bits:
            wires.append(
                {
                    "kind": "CITY_DAMAGED",
                    "msg": f"{c['name']}: " + ", ".join(bits),
                    "x": c["x"],
                    "y": c["y"],
                    "city_id": c["city_id"],
                }
            )
        lpt, flip = c.get("loyalty_per_turn") or 0, c.get("turns_to_loyalty_flip") or 0
        if lpt < 0 and 0 < flip <= LOYALTY_FLIP_TURNS:
            wires.append(
                {
                    "kind": "LOYALTY_RISK",
                    "msg": f"{c['name']} loyalty {c.get('loyalty', 0):.0f} "
                    f"({lpt:+.1f}/turn), flips in {flip} turns",
                    "x": c["x"],
                    "y": c["y"],
                    "city_id": c["city_id"],
                }
            )

    # The overview reports "None" when nothing is being researched/progressed.
    ov = cur.get("overview") or {}
    score, dark = ov.get("era_score"), ov.get("era_dark_threshold")
    left = ov.get("era_turns_left")
    lo, hi = ov.get("era_min_turns_left"), ov.get("era_max_turns_left")
    countdown = left if isinstance(left, int) and left > 0 else None
    lo = lo if isinstance(lo, int) else None
    hi = hi if isinstance(hi, int) else None
    soon = (countdown is not None and countdown <= ERA_DARK_WARN_TURNS) or (
        lo is not None and lo <= ERA_DARK_WARN_TURNS
    )
    if (
        isinstance(score, (int, float))
        and isinstance(dark, (int, float))
        and dark > 0
        and score < dark
        and soon
    ):
        if countdown is not None:
            ends = f", era ends in {countdown} turn{'s' if countdown != 1 else ''}"
        elif hi is None:
            ends = f", era ends in {lo}+ turns"
        elif lo == hi:
            ends = f", era ends in {lo} turn{'s' if lo != 1 else ''}"
        else:
            ends = f", era ends in {lo}-{hi} turns"
        wires.append(
            {
                "kind": "ERA_DARK_RISK",
                "msg": f"{score} era score, {dark - score} short of {dark} "
                f"(avoid Dark Age){ends}. Cheap moments: {ERA_MOMENTS}",
                "x": None,
                "y": None,
            }
        )
    for key, kind, what in (
        ("current_research", "NO_RESEARCH", "tech"),
        ("current_civic", "NO_CIVIC", "civic"),
    ):
        v = ov.get(key)
        if isinstance(v, str) and v.strip().upper() in ("", "NONE"):
            wires.append(
                {"kind": kind, "msg": f"no {what} is being researched", "x": None, "y": None}
            )

    # A session fires inside end_turn, so votes must be queued before it.
    wc = cur.get("wc") or {}
    wc_turns = wc.get("turns")
    if isinstance(wc_turns, int) and (wc.get("in_session") or 0 <= wc_turns <= 1):
        when = "in 1 turn" if wc_turns == 1 and not wc.get("in_session") else "fires this turn"
        wires.append(
            {
                "kind": "WC_SOON",
                "msg": f"World Congress {when}: queue votes with queue_wc_votes "
                f"BEFORE end_turn (favor {wc.get('favor')})",
                "x": None,
                "y": None,
            }
        )

    # Unpowered cities lose building yields; a powered-only project stalls.
    fuel_s = format_fuel(cur.get("fuel"))
    for c in cur.get("cities") or []:
        short = power_shortfall(c)
        if short <= 0:
            continue
        msg = (
            f"{c['name']} power {c.get('power_have', 0):g}/{c.get('power_required', 0):g} "
            f"(short {short:g})"
        )
        if fuel_s:
            msg += f"; fuel: {fuel_s}"
        build = str(c.get("currently_building") or "")
        if build in POWERED_PROJECTS:
            msg += f" | !! building {build}: adds no light years while unpowered"
        wires.append(
            {
                "kind": "UNPOWERED",
                "msg": msg,
                "x": c.get("x"),
                "y": c.get("y"),
                "city_id": c.get("city_id"),
                "powered_project": build in POWERED_PROJECTS,
            }
        )

    short_cities = [
        (amenity_shortfall(c), c) for c in cur.get("cities") or [] if amenity_shortfall(c) > 0
    ]
    if len(short_cities) >= AMENITY_SHORT_CITIES:
        short_cities.sort(key=lambda p: -p[0])
        total = sum(n for n, _ in short_cities)
        names = ", ".join(f"{c['name']} -{n}" for n, c in short_cities[:5])
        more = f" (+{len(short_cities) - 5} more)" if len(short_cities) > 5 else ""
        wires.append(
            {
                "kind": "AMENITY_SHORT",
                "msg": f"{len(short_cities)} cities below amenity need, total short "
                f"{total}: {names}{more}",
                "x": None,
                "y": None,
                "count": len(short_cities),
                "total": total,
            }
        )

    sp = cur.get("spies") or {}
    if isinstance(sp.get("count"), int) and isinstance(sp.get("capacity"), int):
        if sp["count"] < sp["capacity"]:
            open_n = sp["capacity"] - sp["count"]
            wires.append(
                {
                    "kind": "SPY_SLOT_OPEN",
                    "msg": f"{sp['count']}/{sp['capacity']} spies: {open_n} slot"
                    f"{'s' if open_n != 1 else ''} open, build or buy a spy",
                    "x": None,
                    "y": None,
                }
            )

    # Nuclear plants age toward accidents; recommissioning resets the age.
    recommissioning = {
        c.get("city_id") % 65536
        for c in cur.get("cities") or []
        if "RECOMMISSION" in str(c.get("currently_building") or "").upper()
        and isinstance(c.get("city_id"), int)
    }
    for r in cur.get("reactors") or []:
        if reactor_at_risk(r["age"], r["threshold"]) and r["city_id"] % 65536 not in recommissioning:
            wires.append(
                {
                    "kind": "REACTOR_RISK",
                    "msg": reactor_risk_message(r["name"], r["age"], r["threshold"]),
                    "x": None,
                    "y": None,
                    "city_id": r["city_id"],
                }
            )

    by_unit = _min_by(dist.get("unit_threat") or [], 0)
    for u in cur.get("units") or []:
        mh = u.get("max_health") or 0
        if not mh or not _is_mil(u) or (u.get("health") or 0) >= WOUNDED_HP_FRAC * mh:
            continue
        near = [
            (d, threats[k])
            for k, d in (by_unit.get(u["unit_id"]) or {}).items()
            if k in threats and d <= WOUNDED_DIST and _is_hostile(threats[k], civs)
        ]
        if near:
            near.sort(key=lambda p: p[0])
            d, t = near[0]
            wires.append(
                {
                    "kind": "WOUNDED_EXPOSED",
                    "msg": f"{u.get('name')} {u.get('health')}/{mh}HP at "
                    f"({u['x']},{u['y']}), {t.get('unit_type')} {d} away",
                    "x": u["x"],
                    "y": u["y"],
                    "unit_id": u["unit_id"],
                    "distance": d,
                }
            )

    classes = cur.get("unit_classes") or {}
    cavalry, anti = set(classes.get("cavalry") or []), set(classes.get("anti_cavalry") or [])
    for u in cur.get("units") or []:
        if not (cavalry and anti) or u.get("unit_type") not in cavalry:
            continue
        near = [
            (d, threats[k])
            for k, d in (by_unit.get(u["unit_id"]) or {}).items()
            if k in threats
            and d <= CAVALRY_DIST
            and threats[k].get("unit_type") in anti
            and _is_hostile(threats[k], civs)
        ]
        if near:
            near.sort(key=lambda p: p[0])
            d, t = near[0]
            wires.append(
                {
                    "kind": "CAVALRY_EXPOSED",
                    "msg": f"{u.get('name')} {u.get('health')}/{u.get('max_health')}HP at "
                    f"({u['x']},{u['y']}), {t.get('unit_type')} {d} away (anti-cavalry)",
                    "x": u["x"],
                    "y": u["y"],
                    "unit_id": u["unit_id"],
                    "distance": d,
                    "threat_key": t.get("key"),
                }
            )

    for h in cur.get("huts") or []:
        if h["distance"] <= HUT_WIRE_DIST:
            scout = (
                f", scout {h['scout_type']} #{h['scout_id']} {h['scout_distance']} away"
                if h.get("scout_id") is not None
                else ""
            )
            wires.append(
                {
                    "kind": "GOODY_HUT",
                    "msg": f"goody hut at ({h['x']},{h['y']}), {h['unit_type']} "
                    f"#{h['unit_id']} {h['distance']} away{scout}",
                    "x": h["x"],
                    "y": h["y"],
                    "unit_id": h["unit_id"],
                    "distance": h["distance"],
                }
            )
    return wires


def _unit_ref(u: dict) -> dict:
    return {k: u.get(k) for k in ("unit_id", "unit_type", "x", "y")}


def _prev_wires(cur: dict, prev: dict) -> list[dict]:
    """Tripwires that compare against the previous (pre end_turn) snapshot."""
    wires: list[dict] = []
    prev_units = {u["unit_id"]: u for u in prev.get("units") or []}

    new = [u for u in cur.get("units") or [] if u["unit_id"] not in prev_units and _is_mil(u)]
    if new:
        shown = ", ".join(
            f"{u.get('name')} #{u['unit_id']} ({u['x']},{u['y']})" for u in new[:8]
        )
        more = f" (+{len(new) - 8} more)" if len(new) > 8 else ""
        wires.append(
            {
                "kind": "NEW_UNIT",
                "msg": f"{len(new)} new military unit{'s' if len(new) != 1 else ''}: "
                f"{shown}{more}; give marching orders before skipping units",
                "x": new[0]["x"],
                "y": new[0]["y"],
                "units": [_unit_ref(u) for u in new],
            }
        )

    # Start-of-turn builders vs end-of-turn: same tile and charges means no work done.
    start = prev.get("turn_start")
    if isinstance(start, dict) and start.get("turn") == prev.get("turn"):
        idle = []
        for b in start.get("builders") or []:
            if b.get("unit_type") != "UNIT_BUILDER":
                continue  # engineers spend moves on railroads without charges or tile changes
            u = prev_units.get(b["unit_id"])
            if (
                u is not None
                and (u["x"], u["y"]) == (b["x"], b["y"])
                and (u.get("build_charges") or 0) == b["build_charges"]
            ):
                idle.append({**_unit_ref(u), "charges": b["build_charges"]})
        if idle:
            shown = ", ".join(
                f"{b['unit_type']} #{b['unit_id']} ({b['x']},{b['y']}) ch{b['charges']}"
                for b in idle[:8]
            )
            wires.append(
                {
                    "kind": "IDLE_BUILDER",
                    "msg": f"{len(idle)} builder{'s' if len(idle) != 1 else ''} did nothing "
                    f"last turn (same tile, same charges): {shown}",
                    "x": idle[0]["x"],
                    "y": idle[0]["y"],
                    "units": idle,
                }
            )
    return wires


def _hot_zones(cur: dict, civs: dict[Any, dict]) -> list[dict]:
    zones: list[dict] = []
    for t in cur.get("threats") or []:
        if _is_hostile(t, civs):
            zones.append(
                {
                    "x": t["x"],
                    "y": t["y"],
                    "r": THREAT_ZONE_R,
                    "why": f"{t.get('owner_name')} {t.get('unit_type')}",
                }
            )
    for c in cur.get("cities") or []:
        gm, wm = c.get("garrison_max_hp") or 0, c.get("wall_max_hp") or 0
        if (gm and (c.get("garrison_hp") or 0) < gm) or (
            wm and (c.get("wall_hp") or 0) < wm
        ):
            zones.append(
                {
                    "x": c["x"],
                    "y": c["y"],
                    "r": CITY_ZONE_R,
                    "why": f"{c['name']} damaged",
                }
            )
    return zones


def _aware_types(snap: dict | None) -> set[str]:
    return {
        r.get("type")
        for r in (snap or {}).get("societies") or []
        if r.get("aware") and r.get("type")
    }


def reported_after(cur: dict, reported: set[str] | None) -> set[str] | None:
    """Society types reported once this report's wires fire; None when there is nothing to save."""
    if cur.get("societies") is None:
        return None
    return (reported or set()) | _aware_types(cur)


def _society_wires(cur: dict, reported: set[str]) -> list[dict]:
    """SOCIETY_DISCOVERED for each aware society not yet reported."""
    rows = cur.get("societies") or []
    member = next((r for r in rows if r.get("member")), None)
    wires = []
    for r in rows:
        if not r.get("aware") or r.get("member") or r.get("type") in reported:
            continue
        if member is not None:
            msg = f"Discovered {r['name']} (already in {member['name']}, can't join)"
        else:
            msg = (
                f"Discovered secret society {r['name']}: join with "
                f"appoint_governor(\"{r.get('governor')}\") if it fits the plan "
                "(permanent, one only)"
            )
        wires.append({"kind": "SOCIETY_DISCOVERED", "msg": msg, "x": None, "y": None})
    return wires


def build_report(
    cur: dict,
    prev: dict | None,
    end_turn: tuple[int, str] | None,
    reported_societies: set[str] | None = None,
) -> dict:
    turn = cur.get("turn")
    civs = _civ_map(cur)
    prev_turn = prev.get("turn") if prev is not None else None
    gap = turn - prev_turn if isinstance(turn, int) and isinstance(prev_turn, int) else None
    # A blocked end_turn can advance the turn before the retry, so allow a gap of 2.
    have_prev = gap is not None and 1 <= gap <= MAX_PREV_GAP
    diff = _diff(cur, prev) if have_prev and prev is not None else []

    dist = cur.get("distances") or {}
    near_city = _min_by(dist.get("city_threat") or [], 1)
    names = {c["city_id"]: c["name"] for c in cur.get("cities") or []}
    threats = []
    for t in cur.get("threats") or []:
        row = {
            "key": t.get("key"),
            "unit_type": t.get("unit_type"),
            "owner_id": t.get("owner_id"),
            "owner_name": t.get("owner_name"),
            "x": t["x"],
            "y": t["y"],
            "hp": t.get("hp"),
            "max_hp": t.get("max_hp"),
            "cs": t.get("combat_strength"),
            "rs": t.get("ranged_strength"),
            "military": _is_mil(t),
            "hostile": _is_hostile(t, civs),
        }
        nc = near_city.get(t.get("key")) or {}
        if nc:
            cid, d = min(nc.items(), key=lambda p: p[1])
            row["nearest_city"] = names.get(cid, str(cid))
            row["city_distance"] = d
        threats.append(row)

    events = None
    if end_turn is not None and turn is not None and 1 <= turn - end_turn[0] <= MAX_PREV_GAP:
        events = end_turn[1]

    wires = _tripwires(cur, diff, civs)
    if have_prev and prev is not None:
        wires.extend(_prev_wires(cur, prev))
    if reported_societies is None:
        reported_societies = _aware_types(prev)
    wires.extend(_society_wires(cur, reported_societies))
    blasts: list[dict] = []
    if have_prev and prev is not None:
        notes = [n.get("type_name", "") for n in cur.get("notifications") or []]
        # cur is always this capture's own scan; None when it failed.
        blasts = classify(prev.get("nukes"), cur.get("nukes"), notes)
        if not valid(cur.get("nukes")) and valid(prev.get("nukes")):
            diff.append(
                {"kind": "NUKE_WATCH", "msg": "nuke watch unavailable (fallout scan failed)"}
            )
    strikes = [b for b in blasts if b["class"] == "nuke"]
    for b in blasts:
        if b["class"] == "accident":
            wires.append(
                {"kind": "REACTOR_ACCIDENT", "msg": event_line(b), "x": b["x"], "y": b["y"]}
            )
        elif b["class"] == "unexplained":
            diff.append(
                {"kind": "FALLOUT_UNEXPLAINED", "msg": event_line(b), "x": b["x"], "y": b["y"]}
            )
    if strikes:
        banner = banner_lines(strikes, cur.get("nukes"))
        ours = any(s_["ours"] for s_ in strikes)
        wires.insert(
            0,
            {
                "kind": "NUKE_USED",
                "msg": "; ".join(banner[1:-1]),
                "banner": banner,
                "ours": ours,
                "strikes": strikes,
                "x": strikes[0]["x"],
                "y": strikes[0]["y"],
            },
        )

    return {
        "turn": turn,
        "game_id": cur.get("game_id"),
        "overview": _compact_overview(cur.get("overview") or {}),
        "cities": [_compact_city(c) for c in cur.get("cities") or []],
        "units": [_compact_unit(u) for u in cur.get("units") or []],
        "threats": threats,
        "civs": cur.get("civs") or [],
        "ai_turn_diff": diff,
        "diff_since_turn": prev.get("turn") if have_prev and prev is not None else None,
        "end_turn_events": events,
        "map": cur.get("map") or parse_map([]),
        "reactors": cur.get("reactors") or [],
        "wc": cur.get("wc"),
        "tripwires": wires,
        "wmd_wars": wmd_war_line(cur.get("nukes")),
        "fuel": cur.get("fuel") or {},
        "spies": cur.get("spies"),
        "societies": cur.get("societies"),
        "unit_classes": cur.get("unit_classes") or {},
        "huts": cur.get("huts") or [],
        "pins": cur.get("pins") or [],
        "hot_zones": _hot_zones(cur, civs),
        "notifications": cur.get("notifications") or [],
        "errors": cur.get("errors") or [],
    }


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------


def _f(v: Any, nd: int = 0) -> str:
    if v is None:
        return "?"
    try:
        return f"{float(v):.{nd}f}"
    except (TypeError, ValueError):
        return str(v)


def _wc_note(wc: dict | None) -> str:
    n = (wc or {}).get("turns")
    if not isinstance(n, int) or isinstance(n, bool):
        return ""
    if (wc or {}).get("in_session") or n == 0:
        return " | WC this turn"
    if 0 < n <= 5:
        return f" | WC in {n} turn{'s' if n != 1 else ''}"
    return ""


def _era_window(report: dict) -> str:
    ov, turn = report.get("overview") or {}, report.get("turn")
    lo, hi = ov.get("era_min_turns_left"), ov.get("era_max_turns_left")
    if not (isinstance(turn, int) and isinstance(lo, int) and isinstance(hi, int)):
        return ""
    if lo == hi:
        return f", ends T{turn + lo}"
    return f", ends T{turn + lo}-T{turn + hi}"


def render(report: dict) -> str:
    L: list[str] = []
    ov = report.get("overview") or {}
    wires = report.get("tripwires") or []
    for w in wires:
        if w.get("kind") == "NUKE_USED":
            L.extend(w.get("banner") or [f"NUKE_USED: {w['msg']}"])
            L.append("")
    L.append(f"== Turn {report.get('turn')} ({report.get('game_id')}) ==")
    for w in wires:
        if w.get("kind") != "NUKE_USED":
            L.append(f"!! {w['kind']}: {w['msg']}")
    L.append(
        f"Gold {_f(ov.get('gold'))} ({_f(ov.get('gpt'), 1)}/t) | "
        f"Sci {_f(ov.get('science'), 1)} Cul {_f(ov.get('culture'), 1)} "
        f"Faith {_f(ov.get('faith'))} Favor {_f(ov.get('favor'))} | "
        f"Score {ov.get('score')}"
    )
    L.append(
        f"Research {ov.get('research')} | Civic {ov.get('civic')} | "
        f"{ov.get('era')} {ov.get('era_score')} "
        f"(dark<{ov.get('era_dark')}, golden>={ov.get('era_golden')}{_era_window(report)})"
        + (
            f" | ends in {ov['era_turns_left']} turns"
            if (ov.get("era_turns_left") or 0) > 0
            else ""
        )
        + _wc_note(report.get("wc"))
    )

    reactors = report.get("reactors") or []
    if reactors:
        L.append(
            "Reactors: "
            + ", ".join(f"{r['name']} age {r['age']}" for r in reactors)
        )

    if report.get("wmd_wars"):
        L.append(report["wmd_wars"])

    socs = report.get("societies")
    if socs:
        joined = next((x for x in socs if x.get("member")), None)
        found = [x["name"] for x in socs if x.get("aware") and not x.get("member")]
        if joined:
            L.append(f"Societies: member {joined['name']}")
        elif found:
            L.append(f"Societies: discovered {', '.join(found)}; none joined")
        else:
            L.append("Societies: none discovered")

    diff = report.get("ai_turn_diff") or []
    if diff:
        since = report.get("diff_since_turn")
        label = (
            "last turn"
            if since is None or since == (report.get("turn") or 0) - 1
            else f"T{since}"
        )
        L.append(f"-- Since {label} ({len(diff)}) --")
        for d in diff[:15]:
            L.append(f"  {d['kind']}: {d['msg']}")
        if len(diff) > 15:
            L.append(f"  ... {len(diff) - 15} more")
    ev = report.get("end_turn_events")
    if ev:
        lines = [x for x in str(ev).splitlines() if x.strip()]
        L.append("-- End-turn events --")
        for x in lines[:8]:
            L.append(f"  {x[:160]}")
        if len(lines) > 8:
            L.append(f"  ... {len(lines) - 8} more lines")

    L.append("-- Cities --")
    for c in report.get("cities") or []:
        flags = []
        if c.get("garrison_max_hp") and (c.get("garrison_hp") or 0) < c["garrison_max_hp"]:
            flags.append(f"HP {c['garrison_hp']}/{c['garrison_max_hp']}")
        if c.get("wall_max_hp") and (c.get("wall_hp") or 0) < c["wall_max_hp"]:
            flags.append(f"walls {c['wall_hp']}/{c['wall_max_hp']}")
        if c.get("pillaged"):
            flags.append(f"{c['pillaged']} pillaged")
        if (c.get("loyalty_per_turn") or 0) < 0:
            flags.append(f"loyalty {_f(c.get('loyalty'))} {_f(c.get('loyalty_per_turn'), 1)}/t")
        if amenity_shortfall(c) > 0:
            flags.append(f"amenities {c['amenities_have']}/{c['amenities_need']}")
        if power_shortfall(c) > 0:
            flags.append(f"power {c.get('power_have', 0):g}/{c.get('power_required', 0):g}")
        build = c.get("building")
        idle = build in (None, "", "NONE")
        L.append(
            f"  {c['name']} ({c['x']},{c['y']}) pop {c.get('pop')} | "
            + (
                "IDLE"
                if idle
                else project_progress_text(
                    build, c.get("project_progress"), c.get("project_cost"), c.get("turns_left")
                )
            )
            + f" | food {_f(c.get('food_surplus'), 1)}"
            + (" | " + ", ".join(flags) if flags else "")
        )

    units = report.get("units") or []
    mil = [u for u in units if u.get("military")]
    civ_units = [u for u in units if not u.get("military")]
    L.append(f"-- Units ({len(mil)} military, {len(civ_units)} other) --")
    for u in mil:
        hp = f"{u.get('hp')}/{u.get('max_hp')}"
        L.append(
            f"  {u.get('name')}{' ' + u['formation'] if u.get('formation') else ''} "
            f"#{u['unit_id']} ({u['x']},{u['y']}) {hp}HP "
            f"mv {_f(u.get('moves'), 1)}"
        )
    if civ_units:
        L.append(
            "  other: "
            + ", ".join(
                f"{u.get('name')} #{u['unit_id']} ({u['x']},{u['y']})"
                + (f" ch{u['charges']}" if u.get("charges") else "")
                for u in civ_units
            )
        )

    huts = report.get("huts") or []
    if huts:
        parts = []
        for h in huts[:10]:
            scout = (
                f", scout #{h['scout_id']} {h['scout_distance']}"
                if h.get("scout_id") is not None
                else ""
            )
            parts.append(
                f"({h['x']},{h['y']}) {str(h['unit_type']).removeprefix('UNIT_')} "
                f"#{h['unit_id']} {h['distance']}{scout}"
            )
        more = f" (+{len(huts) - 10} more)" if len(huts) > 10 else ""
        L.append("Huts: " + "; ".join(parts) + more)
    pins = report.get("pins") or []
    if pins:
        shown = "; ".join(
            f"({p['x']},{p['y']}) {p.get('name') or p.get('icon')}" for p in pins[:12]
        )
        more = f" (+{len(pins) - 12} more)" if len(pins) > 12 else ""
        L.append("Pins: " + shown + more)

    thr = report.get("threats") or []
    if thr:
        L.append(f"-- Threats ({len(thr)}) --")
        for t in thr[:15]:
            tag = "" if t.get("hostile") else " (not at war)"
            near = (
                f", {t['city_distance']} from {t['nearest_city']}"
                if t.get("nearest_city")
                else ""
            )
            L.append(
                f"  {t.get('owner_name')} {t.get('unit_type')} ({t['x']},{t['y']}) "
                f"{t.get('hp')}/{t.get('max_hp')}HP cs{t.get('cs')} rs{t.get('rs')}"
                f"{near}{tag}"
            )
        if len(thr) > 15:
            L.append(f"  ... {len(thr) - 15} more")

    zones = report.get("hot_zones") or []
    if zones:
        L.append(
            "Hot zones: "
            + "; ".join(f"({z['x']},{z['y']}) r{z['r']} {z['why']}" for z in zones[:10])
        )
    for e in report.get("errors") or []:
        L.append(f"(capture warning: {e})")
    return "\n".join(L)
