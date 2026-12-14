"""March builders with charges onto project districts and dump them (Royal Society).

Planned over all cities at once: every (city, builder, tile) that the game's
pathing estimate says can be reached within ``max_turns`` is a candidate, and
candidates are taken greedily by fewest turns, each builder and each tile at
most once. A builder already on a project city's district stays with that
city. When another civilian holds a district (builders can't stack with
civilians), the builder goes to a free adjacent staging tile instead. After
the moves, occupancy is read again and each builder on its city's district
with moves left spends its charges through
``unit_action(action="project_production")``, at most once per builder.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# Cheapest route movement cost (ROUTE_RAILROAD MovementCost 0.25,
# DLC/Expansion2/Data/Expansion2_Routes.xml:8): no unit covers more tiles per move.
MIN_ROUTE_COST = 0.25
_AFTER_RE = re.compile(r"->\s*(\d+)/(\d+)")
NO_ROYAL_SOCIETY = "SKIP: no Royal Society (BUILDING_GOV_SCIENCE), builders can't dump into projects"


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _head(res: Any, limit: int | None = 160) -> str:
    return (str(res).strip().splitlines() or [""])[0][:limit]


def _label(site: Any) -> str:
    return f"{_get(site, 'city')} {_get(site, 'project')} {_get(site, 'progress')}/{_get(site, 'cost')}"


def _usable(o: Any, skip: set[int]) -> bool:
    return bool(
        _get(o, "builder")
        and _get(o, "mine")
        and (_get(o, "charges") or 0) > 0
        and int(_get(o, "unit_id")) not in skip
    )


def _ready_builder(site: Any, skip: set[int]) -> Any:
    """Our usable builder on the district tile, if any."""
    return next((o for o in _get(site, "occupants") or [] if _usable(o, skip)), None)


def _blocked(site: Any, skip: set[int]) -> bool:
    """A civilian other than one of our usable builders holds the district."""
    return any(not _usable(o, skip) for o in _get(site, "occupants") or [])


def _arrival_turns(est: Any) -> int | None:
    """Turns to arrive counting this one (pathing turns 0 = this turn), None if unreachable."""
    t = _get(est, "turns")
    if t is None or t < 0:
        return None
    return int(t) + 1


def _eta(turns: int) -> str:
    """Arrival wording; arrival 1 means pathing turns 0, i.e. it gets there this turn."""
    return "this turn" if turns <= 1 else f"~{turns} turn(s)"


def _may_reach(b: Any, dist: int, max_turns: int) -> bool:
    """Hex-distance prefilter: an upper bound on tiles covered in max_turns."""
    moves = float(_get(b, "moves") or 0)
    full = float(_get(b, "max_moves") or 0) or moves
    reach = (moves + (max_turns - 1) * full) / MIN_ROUTE_COST
    return dist <= reach


def _estimates(
    civ: Any, keys: set[tuple[int, tuple[int, int]]]
) -> dict[tuple[int, tuple[int, int]], int | None]:
    """Arrival turns per (builder, tile): one batch call, per-pair calls if it fails."""
    out: dict[tuple[int, tuple[int, int]], int | None] = {}
    if not keys:
        return out
    order = sorted(keys)
    try:
        rows = civ.q(
            "get_pathing_estimates",
            pairs=",".join(f"{uid % 65536}:{t[0]}:{t[1]}" for uid, t in order),
        )
        by_idx = {uid % 65536: uid for uid, _ in order}
        for r in rows or []:
            uid = by_idx.get(int(_get(r, "unit_index")))
            if uid is not None:
                out[(uid, (int(_get(r, "x")), int(_get(r, "y"))))] = _arrival_turns(r)
    except Exception:
        out = {}
    for uid, t in order:
        if (uid, t) not in out:
            out[(uid, t)] = _arrival_turns(
                civ.q("get_pathing_estimate", unit_index=uid % 65536, target_x=t[0], target_y=t[1])
            )
    return out


def _dump(civ: Any, site: Any, uid: int) -> str:
    res = civ.tool("unit_action", unit_id=uid, action="project_production")
    head = _head(res)
    if head.startswith("PROJECT_PRODUCTION|"):
        # Check the full result; the head is cut for display
        if "finished (left the queue)" in str(res):
            return f"FINISHED {_label(site)}: builder {uid} completed the project"
        m = _AFTER_RE.search(head)
        if m:
            return f"DUMPED {_label(site)} -> {m.group(1)}/{m.group(2)}: builder {uid}"
        return f"DUMPED {_label(site)}: builder {uid} ({head})"
    # Full first line: the refusal reason is cut mid-word at 160 chars
    return f"NOT DUMPED {_label(site)}: builder {uid} ({_head(res, None)})"


def dump_projects(
    civ: Any,
    *,
    max_turns: int = 2,
    dry_run: bool = False,
    exclude: Iterable[int] = (),
) -> tuple[list[str], set[int]]:
    """One planning pass over every city building a project.

    Returns (report lines, builders used). ``exclude`` holds unit ids to leave
    alone (user-controlled units, units with their own standing order). With
    ``dry_run`` nothing is sent.
    """
    skip = {int(u) for u in exclude}
    data = civ.q("get_project_sites")
    used: set[int] = set()
    if _get(data, "royal_society") is not True:
        if _get(data, "royal_society") is None:
            return ["SKIP: could not confirm the Royal Society (BUILDING_GOV_SCIENCE)"], used
        return [NO_ROYAL_SOCIETY], used
    sites = list(_get(data, "sites") or [])
    if not sites:
        return ["No city is building a project."], used
    builders = {int(_get(b, "unit_id")): b for b in _get(data, "builders") or []}
    pre = "PLAN " if dry_run else ""

    status: dict[int, str] = {}
    assigned: dict[int, int] = {}  # city_id -> builder
    taken: set[tuple[int, int]] = set()  # district and staging tiles, all cities
    open_sites: list[Any] = []
    for site in sites:
        cid = int(_get(site, "city_id"))
        if _get(site, "x") is None:
            status[cid] = f"{pre}SKIP {_label(site)}: {_get(site, 'note') or 'no district tile'}"
            continue
        tile = (int(_get(site, "x")), int(_get(site, "y")))
        taken.add(tile)
        on = _ready_builder(site, skip)
        if on is not None:
            uid = int(_get(on, "unit_id"))
            used.add(uid)
            assigned[cid] = uid
            if (_get(on, "moves") or 0) <= 0:
                status[cid] = f"{pre}WAITING {_label(site)}: builder {uid} on the district, no moves left"
            elif dry_run:
                status[cid] = f"PLAN DUMP {_label(site)}: builder {uid} is on the district"
            else:
                status[cid] = ""
            continue
        open_sites.append(site)

    # Candidates over all open cities, then greedy by fewest turns.
    pending: list[tuple[int, int, int, tuple[int, int]]] = []  # (d, cid, uid, tile)
    cands: list[tuple[int, int, int, int, tuple[int, int]]] = []
    for site in open_sites:
        cid = int(_get(site, "city_id"))
        tile = (int(_get(site, "x")), int(_get(site, "y")))
        staging = _blocked(site, skip)
        targets = (
            [(int(x), int(y)) for x, y in _get(site, "free_adjacent") or []] if staging else [tile]
        )
        if staging:
            # Our builder already on a staging tile of this city stays there
            for st in _get(site, "staged") or []:
                uid = int(_get(st, "unit_id"))
                if uid not in skip and uid not in used:
                    cands.append((0, 1, cid, uid, (int(_get(st, "x")), int(_get(st, "y")))))
        dist = {int(k): int(v) for k, v in (_get(site, "distances") or {}).items()}
        for uid, b in builders.items():
            if uid in used or uid in skip or (_get(b, "moves") or 0) <= 0:
                continue
            d = dist.get(uid)
            if d is None or not _may_reach(b, d - 1 if staging else d, max_turns):
                continue
            here = (int(_get(b, "x")), int(_get(b, "y")))
            for t in targets:
                if here == t:
                    cands.append((0, d, cid, uid, t))
                else:
                    pending.append((d, cid, uid, t))
        if not targets and not (_get(site, "staged") or []):
            status[cid] = (
                f"{pre}BLOCKED {_label(site)}: a civilian holds {tile} and no free adjacent tile"
            )

    estimates = _estimates(civ, {(uid, t) for _, _, uid, t in pending})
    for d, cid, uid, t in pending:
        turns = estimates.get((uid, t))
        if turns is not None and turns <= max_turns:
            cands.append((turns, d, cid, uid, t))

    by_id = {int(_get(s, "city_id")): s for s in sites}
    moved: list[tuple[int, int]] = []
    for turns, _, cid, uid, t in sorted(cands):
        site = by_id[cid]
        tile = (int(_get(site, "x")), int(_get(site, "y")))
        # Each city's own district is reserved for its own builder.
        if cid in assigned or uid in used or (t in taken and t != tile):
            continue
        assigned[cid] = uid
        used.add(uid)
        taken.add(t)
        where = "the district" if t == tile else f"free tile ({t[0]},{t[1]}) next to it"
        if turns == 0 and t != tile:
            status[cid] = (
                f"{pre}WAITING {_label(site)}: builder {uid} staged on ({t[0]},{t[1]}) "
                "next to the district until it clears"
            )
        elif turns == 0:
            status[cid] = f"{pre}WAITING {_label(site)}: builder {uid} already on {where}"
        elif dry_run:
            status[cid] = f"PLAN MARCH {_label(site)}: builder {uid} -> {where}, {_eta(turns)}"
        else:
            res = civ.tool("unit_action", unit_id=uid, action="move", target_x=t[0], target_y=t[1])
            head = _head(res)
            if head.startswith("Error"):
                status[cid] = f"FAIL {_label(site)}: builder {uid} move to {t} ({head})"
            elif "|BLOCKED" in str(res):
                status[cid] = f"BLOCKED {_label(site)}: builder {uid} could not move to {t} ({head})"
            else:
                moved.append((cid, uid))
                status[cid] = f"MARCHING {_label(site)}: builder {uid} -> {where}, {_eta(turns)}"

    for site in open_sites:
        cid = int(_get(site, "city_id"))
        status.setdefault(
            cid, f"{pre}NONE {_label(site)}: no builder with charges within {max_turns} turn(s)"
        )

    dumps: list[str] = []
    if not dry_run:
        fresh = civ.q("get_project_sites") if moved else data
        dumped: set[int] = set()
        for site in _get(fresh, "sites") or []:
            cid = int(_get(site, "city_id"))
            if _get(site, "x") is None or cid not in assigned:
                continue
            on = _ready_builder(site, skip)
            if on is None or (_get(on, "moves") or 0) <= 0:
                continue
            uid = int(_get(on, "unit_id"))
            if uid != assigned[cid] or uid in dumped:
                continue
            dumped.add(uid)
            dumps.append(_dump(civ, by_id.get(cid, site), uid))

    lines = [status[int(_get(s, "city_id"))] for s in sites if status.get(int(_get(s, "city_id")))]
    return lines + dumps, used
