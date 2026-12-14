"""Nuclear strike detection from fallout and WMD stock between two looks.

Both the scripting snapshot and end_turn compare a fresh ``parse_nuke_watch``
result with the last good one. A fallout tile is new when its turns remaining
went up since the baseline (a strike refreshes old fallout too) and we could
see it then, or, if it was just revealed, when its turns remaining equals a
full WMD fallout duration. New tiles are clustered into blasts (nuclear and
thermonuclear lengths apart) and each blast is classed:

- ``accident``: a revealed Nuclear Power Plant within 2 tiles of the center,
  now or in the baseline, or a nuclear accident notification. Beats a stock drop.
- ``nuke``: a met civ's matching WMD stock dropped, or it landed in our
  borders. Gets the siren.
- ``unexplained``: anything else, reported quietly.
"""

from __future__ import annotations

NUKE_BANNER = "☢️☢️☢️ NUCLEAR STRIKE ☢️☢️☢️"

# WMDs.xml defaults, used when the watch didn't read GameInfo.WMDs.
DEFAULT_WMD = {
    "nuclear": {"radius": 1, "duration": 10},
    "thermo": {"radius": 2, "duration": 20},
}
PLANT_RANGE = 2
ACCIDENT_NOTE = "NOTIFICATION_NUCLEAR_ACCIDENT"


def _cube(x: int, y: int) -> tuple[int, int, int]:
    # Odd-r offset grid, as _hex_distance in game_state.
    q = x - (y - (y & 1)) // 2
    return q, y, -q - y


def _plain(a: tuple[int, int], b: tuple[int, int]) -> int:
    ca, cb = _cube(a[0], a[1]), _cube(b[0], b[1])
    return max(abs(ca[0] - cb[0]), abs(ca[1] - cb[1]), abs(ca[2] - cb[2]))


def hex_distance(
    a: tuple[int, int], b: tuple[int, int], map_info: dict | None = None
) -> int:
    """Hex distance between offset tiles; the shorter way round on x-wrapped maps."""
    mi = map_info or {}
    w = mi.get("w")
    d = _plain(a, b)
    if w and mi.get("wrap_x", True):
        d = min(d, _plain(a, (b[0] + w, b[1])), _plain(a, (b[0] - w, b[1])))
    return d


def _clusters(
    tiles: list[tuple[int, int]], map_info: dict | None
) -> list[list[tuple[int, int]]]:
    """Group tiles into adjacent (distance 1) clusters."""
    left = sorted(set(tiles))
    out: list[list[tuple[int, int]]] = []
    while left:
        group = [left.pop(0)]
        i = 0
        while i < len(group):
            near = [t for t in left if hex_distance(group[i], t, map_info) <= 1]
            for t in near:
                left.remove(t)
            group.extend(near)
            i += 1
        out.append(group)
    return out


def _centroid(group: list[tuple[int, int]], map_info: dict | None) -> tuple[int, int]:
    """Cube-coordinate mean rounded to the nearest hex."""
    mi = map_info or {}
    w, wrap = mi.get("w"), bool(mi.get("wrap_x", True))
    x0, y0 = group[0]
    cubes = []
    for x, y in group:
        if wrap and w:
            # Use the copy of the tile nearest the first one.
            x = min((x - w, x, x + w), key=lambda xx: _plain((x0, y0), (xx, y)))
        cubes.append(_cube(x, y))
    n = len(cubes)
    fq, fr = sum(c[0] for c in cubes) / n, sum(c[1] for c in cubes) / n
    fs = -fq - fr
    q, r, s = round(fq), round(fr), round(fs)
    dq, dr, ds = abs(q - fq), abs(r - fr), abs(s - fs)
    if dq > dr and dq > ds:
        q = -r - s
    elif dr > ds:
        r = -q - s
    x = q + (r - (r & 1)) // 2
    if wrap and w:
        x %= w
    return x, r


def valid(watch: dict | None) -> bool:
    """A watch that can serve as a baseline (the fallout scan finished)."""
    return bool(watch) and bool(watch.get("ok"))


def _revealed(watch: dict, x: int, y: int) -> bool:
    bits, w = watch.get("revealed"), (watch.get("map") or {}).get("w")
    if not bits or not w:
        return False
    idx = y * w + x
    if idx < 0 or idx // 4 >= len(bits):
        return False
    try:
        return bool((int(bits[idx // 4], 16) >> (3 - idx % 4)) & 1)
    except ValueError:
        return False


def _wmd(watch: dict) -> dict:
    out = {k: dict(v) for k, v in DEFAULT_WMD.items()}
    for k, v in (watch.get("wmd") or {}).items():
        if k in out and v.get("duration", -1) > 0:
            out[k]["duration"] = v["duration"]
        if k in out and v.get("radius", -1) > 0:
            out[k]["radius"] = v["radius"]
    return out


def stock_drops(prev: dict, cur: dict) -> dict[str, list[str]]:
    """Met civs (and us) whose readable stock fell, per kind."""
    me = cur.get("me")
    old = {c["player_id"]: c for c in prev.get("civs") or []}
    out: dict[str, list[str]] = {"nuclear": [], "thermo": []}
    for c in cur.get("civs") or []:
        o = old.get(c["player_id"])
        if o is None or not (c.get("met") or c["player_id"] == me):
            continue
        name = "we" if c["player_id"] == me else c["name"]
        for kind in out:
            a, b = o.get(kind, -1), c.get(kind, -1)
            if a >= 0 and b >= 0 and b < a:
                out[kind].append(name)
    return out


def _accident_notes(notifications, map_info) -> list[tuple[int, int] | None]:
    """Accident notification positions; None for one without a location."""
    out: list[tuple[int, int] | None] = []
    for n in notifications or []:
        if isinstance(n, (tuple, list)):
            name, x, y = (list(n) + [None, None])[:3]
        else:
            name, x, y = n, None, None
        if not str(name).startswith(ACCIDENT_NOTE):
            continue
        ok = isinstance(x, int) and isinstance(y, int) and x >= 0 and y >= 0
        out.append((x, y) if ok else None)
    return out


def _split_by_kind(
    group: list[tuple[int, int]], turns: dict, nuke_dur: int, map_info: dict | None
) -> list[tuple[str, list[tuple[int, int]]]]:
    """Touching nuclear and thermonuclear fallout become separate blasts."""
    thermo = [t for t in group if turns[t] > nuke_dur]
    nuclear = [t for t in group if turns[t] <= nuke_dur]
    out = [("thermo", g) for g in _clusters(thermo, map_info)]
    out += [("nuclear", g) for g in _clusters(nuclear, map_info)]
    return out


def classify(
    prev: dict | None, cur: dict | None, notifications: list | None = None
) -> list[dict]:
    """New fallout since ``prev`` as classed blasts; [] without two valid looks.

    ``cur`` must be a fresh scan, never a cached one. ``notifications`` are
    type names or (type, x, y) tuples.
    """
    if not valid(prev) or not valid(cur):
        return []
    assert prev is not None and cur is not None
    map_info = cur.get("map")
    me = cur.get("me")
    wmd = _wmd(cur)
    nuke_dur = wmd["nuclear"]["duration"]
    full = {nuke_dur, wmd["thermo"]["duration"]}
    before = {(f[0], f[1]): f[3] for f in prev.get("fallout") or []}
    turns = {(f[0], f[1]): f[3] for f in cur.get("fallout") or []}
    owners = {(f[0], f[1]): f[2] for f in cur.get("fallout") or []}
    new = [
        t
        for t, n in turns.items()
        if n > before.get(t, 0) and (_revealed(prev, *t) or n in full)
    ]
    if not new:
        return []
    drops = stock_drops(prev, cur)
    notes = _accident_notes(notifications, map_info)
    # Plants now plus plants from the baseline (a meltdown can destroy one).
    plants = [list(p) for p in cur.get("plants") or []]
    for p in prev.get("plants") or []:
        if list(p) not in plants:
            plants.append(list(p))

    blasts = []
    for group in _clusters(new, map_info):
        blasts.extend(_split_by_kind(group, turns, nuke_dur, map_info))

    events = []
    for kind, group in blasts:
        cx, cy = _centroid(group, map_info)
        radius = max(hex_distance((cx, cy), t, map_info) for t in group)
        if kind == "thermo":
            label, cands = "thermonuclear", drops["thermo"]
        elif radius <= wmd["nuclear"]["radius"]:
            label, cands = "nuclear", drops["nuclear"]
        else:
            label, cands = "2 or more nuclear", drops["nuclear"]

        city, owner, owner_id, best = "unknown city", "unknown", None, None
        for row in cur.get("cities") or []:
            d = hex_distance((cx, cy), (row[1], row[2]), map_info)
            if best is None or d < best:
                best, city, owner, owner_id = d, row[3], row[4], row[0]
        near = [
            p for p in plants if hex_distance((cx, cy), (p[1], p[2]), map_info) <= PLANT_RANGE
        ]
        noted = any(
            n is None or hex_distance((cx, cy), n, map_info) <= PLANT_RANGE for n in notes
        )
        our_tiles = sum(1 for t in group if me is not None and owners[t] == me)
        # Accident evidence beats a stock drop.
        if near or noted:
            cls = "accident"
        elif cands or our_tiles:
            cls = "nuke"
        else:
            cls = "unexplained"
        events.append(
            {
                "class": cls,
                "x": cx,
                "y": cy,
                "tiles": len(group),
                "radius": radius,
                "turns": max(turns[t] for t in group),
                "kind": kind,
                "label": label,
                "city": city,
                "owner": owner,
                "owner_id": owner_id,
                "attackers": list(cands) if cls == "nuke" else [],
                "ours": our_tiles > 0,
                "our_tiles": our_tiles,
                "plant": near[0] if near else None,
                "confirmed": noted,
            }
        )
    events.sort(key=lambda e: (e["class"] != "nuke", not e["ours"]))
    return events


def detect_strikes(prev: dict | None, cur: dict | None, notifications=None) -> list[dict]:
    """Only the blasts that get the siren."""
    return [e for e in classify(prev, cur, notifications) if e["class"] == "nuke"]


def stock_text(watch: dict | None) -> str:
    """'Nukes in stock: Japan nuclear 2, thermonuclear 1; Spain nuclear ?, thermonuclear 0'."""
    parts = []
    me = (watch or {}).get("me")
    for c in (watch or {}).get("civs") or []:
        if not (c.get("met") or c["player_id"] == me):
            continue
        n, t = c.get("nuclear", -1), c.get("thermo", -1)
        n_s = str(n) if n >= 0 else "?"
        t_s = str(t) if t >= 0 else "?"
        parts.append(f"{c['name']} nuclear {n_s}, thermonuclear {t_s}")
    return "Nukes in stock: " + ("; ".join(parts) if parts else "none known")


def _who(e: dict) -> str:
    names = ["WE" if a == "we" else a for a in e["attackers"]]
    return " or ".join(names) if names else "Unknown attacker"


def strike_line(e: dict) -> str:
    return (
        f"{_who(e)} nuked {e['city']} ({e['owner']}) at ({e['x']},{e['y']}): "
        f"{e['tiles']} tiles of fallout ({e['label']}, radius {e['radius']})"
    )


def event_line(e: dict) -> str:
    """One-line text for accident / unexplained blasts."""
    where = f"near {e['city']} ({e['owner']}) at ({e['x']},{e['y']}): {e['tiles']} tiles"
    if e["class"] == "accident":
        conf = ", confirmed by notification" if e["confirmed"] else ""
        plant = f", plant at ({e['plant'][1]},{e['plant'][2]})" if e["plant"] else ""
        return f"Reactor accident fallout {where}{plant}{conf}"
    return f"New fallout {where}, no WMD stock drop and no plant nearby"


def banner_lines(strikes: list[dict], watch: dict | None) -> list[str]:
    """The alarm block for ``nuke`` blasts; [] when there were none."""
    strikes = [e for e in strikes if e.get("class", "nuke") == "nuke"]
    if not strikes:
        return []
    out = [NUKE_BANNER]
    ours = sum(e["our_tiles"] for e in strikes)
    if ours:
        out.append(f"!!! WE WERE HIT: {ours} fallout tiles inside our borders !!!")
    out.extend(strike_line(e) for e in strikes)
    out.append(stock_text(watch))
    return out


def war_pairs(watch: dict | None) -> list[str]:
    names = {c["player_id"]: c["name"] for c in (watch or {}).get("civs") or []}
    return [
        f"{names.get(i, i)}-{names.get(j, j)}" for i, j in (watch or {}).get("wars") or []
    ]


def wmd_war_line(watch: dict | None) -> str:
    """Compact 'Nukes in stock ... | Wars: ...' line; '' when nothing to say."""
    if not watch:
        return ""
    me = watch.get("me")
    holds = any(
        (c.get("met") or c["player_id"] == me)
        and (c.get("nuclear", -1) > 0 or c.get("thermo", -1) > 0)
        for c in watch.get("civs") or []
    )
    wars = war_pairs(watch)
    bits = []
    if holds:
        bits.append(stock_text(watch))
    if wars:
        bits.append("Wars: " + ", ".join(wars))
    return " | ".join(bits)


def narrate_watch(watch: dict | None) -> str:
    """Section for get_diplomacy: WMD stock and who is at war with whom."""
    if not watch or not watch.get("civs"):
        return ""
    me = watch.get("me")
    lines = ["WMD stock (met civs):"]
    for c in watch["civs"]:
        if not (c.get("met") or c["player_id"] == me):
            continue
        n, t = c.get("nuclear", -1), c.get("thermo", -1)
        n_s = str(n) if n >= 0 else "unknown"
        t_s = str(t) if t >= 0 else "unknown"
        lines.append(f"  {c['name']}: {n_s} nuclear, {t_s} thermonuclear")
    wars = war_pairs(watch)
    lines.append("Wars: " + (", ".join(wars) if wars else "none between met civs"))
    return "\n".join(lines)
