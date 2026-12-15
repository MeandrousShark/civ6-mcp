"""Strategic plan file and standing orders applied through the client.

The plan lives next to the daemon state (``plan_<game_id>.json``). Standing
orders cover the routine every-turn chores (empty city queues, research,
builders, marching units) so the model only spends turns on decisions.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from civ_mcp.lua.models import UNWORKABLE_PRIORITIES
from civ_mcp.scripting import helpers

PRIORITY_ORDER = {"amenity": -1, "urgent": 0, "high": 1, "normal": 2}
DIGEST_DIPLOMACY_LINES = 40
DEADLINE_WARN_TURNS = 10


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _default_strategy() -> dict:
    return {
        "victory_shortlist": [],
        "closing_doors": [],
        "rival_threats": [],
        "commit_window": {"from_turn": None, "to_turn": None, "committed": None},
        "review_every": 5,
        "last_review_turn": 0,
    }


def _int_list(v: Any) -> list[int]:
    out: list[int] = []
    for x in v if isinstance(v, list) else []:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


class PlanError(Exception):
    """The plan file exists but can't be read or parsed."""


@dataclass
class Plan:
    game_id: str
    strategy: dict = field(default_factory=_default_strategy)
    city_queues: dict[str, list[dict]] = field(default_factory=dict)
    research_queue: list[str] = field(default_factory=list)
    civic_queue: list[str] = field(default_factory=list)
    builders: str = "auto"
    unit_orders: dict[str, dict] = field(default_factory=dict)
    # Units the user drives by hand; orders, `civ skip` and helpers leave them alone.
    user_units: list[int] = field(default_factory=list)
    builders_to_projects: bool = False
    notes: str = ""
    _path: Path | None = field(default=None, repr=False, compare=False)

    @property
    def path(self) -> Path:
        if self._path is not None:
            return Path(self._path)
        from civ_mcp.scripting.paths import plan_path

        return Path(plan_path(self.game_id))

    @classmethod
    def empty(cls, game_id: str, path: Path | None = None) -> Plan:
        return cls(game_id=game_id, _path=Path(path) if path else None)

    @classmethod
    def load(cls, game_id: str, path: Path | None = None, strict: bool = False) -> Plan:
        """Read the plan file; an empty plan (not written) if it doesn't exist.

        With ``strict`` an unreadable or malformed file raises PlanError
        instead of loading as empty (user_units must never fail open).
        """
        plan = cls.empty(game_id, path)
        try:
            data = json.loads(plan.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return plan
        except (OSError, ValueError) as e:
            if strict:
                raise PlanError(f"plan file {plan.path} unreadable: {e}") from e
            return plan
        if not isinstance(data, dict):
            if strict:
                raise PlanError(f"plan file {plan.path} is not a JSON object")
            return plan
        strat = _default_strategy()
        strat.update(data.get("strategy") or {})
        cw = _default_strategy()["commit_window"]
        cw.update(strat.get("commit_window") or {})
        strat["commit_window"] = cw
        plan.strategy = strat
        plan.city_queues = {str(k): list(v) for k, v in (data.get("city_queues") or {}).items()}
        plan.research_queue = list(data.get("research_queue") or [])
        plan.civic_queue = list(data.get("civic_queue") or [])
        plan.builders = data.get("builders") or "auto"
        plan.unit_orders = {str(k): dict(v) for k, v in (data.get("unit_orders") or {}).items()}
        plan.user_units = _int_list(data.get("user_units"))
        plan.builders_to_projects = bool(data.get("builders_to_projects"))
        plan.notes = data.get("notes") or ""
        return plan

    def to_dict(self) -> dict:
        return {
            "game_id": self.game_id,
            "strategy": self.strategy,
            "city_queues": self.city_queues,
            "research_queue": self.research_queue,
            "civic_queue": self.civic_queue,
            "builders": self.builders,
            "unit_orders": self.unit_orders,
            "user_units": self.user_units,
            "builders_to_projects": self.builders_to_projects,
            "notes": self.notes,
        }

    def save(self) -> Path:
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.to_dict(), f, indent=1)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return path


def review_due(plan: Plan, turn: int) -> bool:
    s = plan.strategy
    return turn - (s.get("last_review_turn") or 0) >= (s.get("review_every") or 5)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _render_strategy(plan: Plan) -> list[str]:
    s = plan.strategy
    L: list[str] = []
    vs = s.get("victory_shortlist") or []
    L.append(
        "Victory shortlist: "
        + (
            "; ".join(
                f"{v.get('type')} {v.get('confidence')}% ({v.get('evidence', '')})"
                for v in vs
            )
            or "none set"
        )
    )
    for d in s.get("closing_doors") or []:
        note = f" - {d['note']}" if d.get("note") else ""
        L.append(
            f"Door: {d.get('item')} by T{d.get('deadline_turn')} "
            f"[{d.get('decision', 'undecided')}]{note}"
        )
    for r in s.get("rival_threats") or []:
        note = f" - {r['note']}" if r.get("note") else ""
        L.append(f"Rival: {r.get('civ')} -> {r.get('victory')}{note}")
    cw = s.get("commit_window") or {}
    if cw.get("from_turn") is not None:
        L.append(
            f"Commit window: T{cw.get('from_turn')}-T{cw.get('to_turn')} "
            f"committed={cw.get('committed')}"
        )
    L.append(
        f"Review every {s.get('review_every')} turns, last at T{s.get('last_review_turn')}"
    )
    return L


def render_plan(plan: Plan, strategy_only: bool = False) -> str:
    L = [f"Plan {plan.game_id}"]
    L += _render_strategy(plan)
    if not strategy_only:
        for cid, q in sorted(plan.city_queues.items()):
            if q:
                L.append(
                    f"City {cid} queue: "
                    + ", ".join(
                        e.get("item_name", "?")
                        + (f"@{e['x']},{e['y']}" if e.get("x") is not None else "")
                        for e in q
                    )
                )
        if plan.research_queue:
            L.append("Research queue: " + ", ".join(plan.research_queue))
        if plan.civic_queue:
            L.append("Civic queue: " + ", ".join(plan.civic_queue))
        L.append(f"Builders: {plan.builders}")
        if plan.builders_to_projects:
            L.append("Builders to projects: on (civ orders marches and dumps them)")
        if plan.user_units:
            L.append("User units (left alone): " + ", ".join(str(u) for u in plan.user_units))
        for uid, o in sorted(plan.unit_orders.items()):
            tgt = f" -> ({o.get('x')},{o.get('y')})" if o.get("type") == "march" else ""
            then = f" then {o['then']}" if o.get("then") else ""
            L.append(f"Unit {uid}: {o.get('type')}{tgt}{then}")
        if plan.notes:
            L.append(f"Notes: {plan.notes}")
    return "\n".join(L)


# ---------------------------------------------------------------------------
# Standing orders
# ---------------------------------------------------------------------------


def _empty(v: Any) -> bool:
    return v is None or str(v).strip().upper() in ("", "NONE", "NOTHING")


def _is_error(res: Any) -> bool:
    return str(res).lstrip().startswith("Error")


def _head(res: Any) -> str:
    return (str(res).strip().splitlines() or [""])[0][:120]


def _cheb(ax: int, ay: int, bx: int, by: int, map_info: Any = None) -> int:
    return helpers.cheb(ax, ay, bx, by, map_info)


def prune_user_units(plan: Plan, unit_ids: Any) -> list[str]:
    """Drop user units that no longer exist.

    ``unit_ids`` is the unit list that was read successfully (an empty list
    drops every id); pass None when it couldn't be read and nothing is pruned.
    """
    if unit_ids is None:
        return []
    alive = {int(u) for u in unit_ids if u is not None}
    lines = []
    for uid in list(plan.user_units):
        if uid not in alive:
            plan.user_units.remove(uid)
            lines.append(f"DROP user unit {uid}: no longer exists")
    return lines


def apply_standing_orders(
    civ: Any, plan: Plan, report: Any = None, dry_run: bool = False
) -> list[str]:
    """Run the routine chores. Returns one human-readable line per action/skip.

    With ``dry_run`` the plan is not saved and the caller's plan is untouched.
    """
    if dry_run:
        plan = copy.deepcopy(plan)
    if report is None:
        report = civ.snapshot()
    lines: list[str] = []
    dirty = False

    tasks: list[Any] = []
    builders: list[Any] = []
    if plan.builders == "auto":
        bt = civ.builder_tasks()
        tasks = sorted(
            # Flooded/submerged tiles and archaeology sites aren't builder work
            [
                t
                for t in _get(bt, "tasks") or []
                if _get(t, "priority") not in UNWORKABLE_PRIORITIES
            ],
            key=lambda t: PRIORITY_ORDER.get(str(_get(t, "priority")).lower(), 3),
        )
        builders = list(_get(bt, "builders") or [])

    units = {_get(u, "unit_id"): u for u in _get(report, "units") or []}
    user = set(plan.user_units)
    # Prune only after a unit read that confirmed it completed
    dropped = prune_user_units(
        plan, helpers.confirmed_unit_ids(civ) if plan.user_units else None
    )
    if dropped:
        lines += dropped
        dirty = True
    marches = {
        uid: o for uid, o in plan.unit_orders.items() if o.get("type") == "march"
    }

    pts: set[tuple[int, int]] = {(_get(t, "x"), _get(t, "y")) for t in tasks}
    pts |= {(_get(b, "x"), _get(b, "y")) for b in builders}
    for uid, o in marches.items():
        u = units.get(int(uid))
        if u is not None:
            pts.add((_get(u, "x"), _get(u, "y")))
        if o.get("x") is not None:
            pts.add((o["x"], o["y"]))
    hot = helpers.hot_zone_hits(civ, report, pts) if pts else set()

    # 1. City queues
    for c in _get(report, "cities") or []:
        if not _empty(_get(c, "building")):
            continue
        cid, name = _get(c, "city_id"), _get(c, "name")
        queue = plan.city_queues.get(str(cid)) or []
        if not queue:
            lines.append(f"IDLE {name}: no queued item")
            continue
        with civ.chain(f"queue:{name}"):
            while queue:
                e = queue[0]
                params: dict[str, Any] = {
                    "city_id": cid,
                    "item_type": e["item_type"],
                    "item_name": e["item_name"],
                }
                if e.get("x") is not None and e.get("y") is not None:
                    params["target_x"], params["target_y"] = e["x"], e["y"]
                res = civ.tool("set_city_production", **params)
                queue.pop(0)
                dirty = True
                if _is_error(res):
                    lines.append(f"DROP {name}: {e['item_name']} ({_head(res)})")
                    continue
                lines.append(f"SET {name}: {e['item_name']}")
                break
            else:
                lines.append(f"IDLE {name}: queue exhausted")

    # 2. Research and civic
    ov = _get(report, "overview") or {}
    for key, queue, cat in (
        ("research", plan.research_queue, "tech"),
        ("civic", plan.civic_queue, "civic"),
    ):
        if not _empty(_get(ov, key)):
            continue
        if not queue:
            lines.append(f"IDLE {cat}: nothing queued")
            continue
        with civ.chain(f"{cat}-queue"):
            while queue:
                item = queue[0]
                res = civ.tool("set_research", tech_or_civic=item, category=cat)
                queue.pop(0)
                dirty = True
                if _is_error(res):
                    lines.append(f"DROP {cat}: {item} ({_head(res)})")
                    continue
                lines.append(f"SET {cat}: {item}")
                break
            else:
                lines.append(f"IDLE {cat}: queue exhausted")

    # 3a. Builders with charges onto project districts (Royal Society dump)
    on_projects: set[int] = set()
    if plan.builders_to_projects:
        from civ_mcp.scripting import projects

        with civ.chain("builders-to-projects"):
            keep_off = user | {int(k) for k in plan.unit_orders}
            plines, on_projects = projects.dump_projects(civ, dry_run=dry_run, exclude=keep_off)
            lines += plines

    # 3. Builders
    used: set[Any] = set()
    avail: dict[Any, Any] = {}
    for b in builders:
        uid = _get(b, "unit_id")
        if (_get(b, "moves") or 0) <= 0 or (_get(b, "charges") or 0) <= 0:
            continue
        if uid in user:
            lines.append(f"SKIP builder {uid}: user-controlled")
        elif uid in on_projects:
            continue
        elif str(uid) in plan.unit_orders:
            lines.append(f"SKIP builder {uid}: has a unit order")
        elif (_get(b, "x"), _get(b, "y")) in hot:
            lines.append(f"SKIP builder {uid}: standing in a hot zone")
        else:
            avail[uid] = b
    map_info = _get(report, "map")
    for t in tasks:
        tx, ty, imp = _get(t, "x"), _get(t, "y"), _get(t, "improvement")
        if imp == "UNKNOWN" or not imp:
            lines.append(f"SKIP builder task at ({tx},{ty}): no known improvement (UNKNOWN)")
            continue
        if (tx, ty) in hot:
            lines.append(f"SKIP builder task {imp} ({tx},{ty}): hot zone")
            continue
        free = [b for uid, b in avail.items() if uid not in used]
        if not free:
            break
        pick = next((b for b in free if _get(b, "unit_id") == _get(t, "nearest_builder_id")), None)
        if pick is None:
            pick = min(free, key=lambda b: _cheb(_get(b, "x"), _get(b, "y"), tx, ty, map_info))
        uid = _get(pick, "unit_id")
        used.add(uid)
        with civ.chain(f"builder:{uid}"):
            if (_get(pick, "x"), _get(pick, "y")) == (tx, ty):
                if imp == "REPAIR":
                    res = civ.tool("unit_action", unit_id=uid, action="repair")
                    verb = "repair"
                else:
                    res = civ.tool(
                        "unit_action", unit_id=uid, action="improve", improvement=imp,
                        target_x=tx, target_y=ty,
                    )
                    verb = f"improve {imp}"
            else:
                res = civ.tool("unit_action", unit_id=uid, action="move", target_x=tx, target_y=ty)
                verb = f"move to ({tx},{ty}) for {imp}"
            tag = "FAIL" if _is_error(res) else "OK"
            lines.append(f"{tag} builder {uid}: {verb} {_head(res) if tag == 'FAIL' else ''}".rstrip())

    # 4. Unit orders
    for uid_s, o in list(plan.unit_orders.items()):
        uid = int(uid_s)
        u = units.get(uid)
        if u is None:
            del plan.unit_orders[uid_s]
            dirty = True
            lines.append(f"DROP order for unit {uid}: unit no longer exists")
            continue
        if uid in user:
            lines.append(f"SKIP unit {uid}: user-controlled, order kept")
            continue
        kind = o.get("type")
        with civ.chain(f"order:{uid}"):
            if kind in ("fortify", "alert", "sleep"):
                res = civ.tool("unit_action", unit_id=uid, action=kind)
                del plan.unit_orders[uid_s]
                dirty = True
                lines.append(f"{'FAIL' if _is_error(res) else 'OK'} unit {uid}: {kind}")
                continue
            if kind != "march":
                lines.append(f"SKIP unit {uid}: unknown order type {kind!r}")
                continue
            tx, ty = o.get("x"), o.get("y")
            ux, uy = _get(u, "x"), _get(u, "y")
            if (ux, uy) == (tx, ty):
                then = o.get("then")
                if then:
                    res = civ.tool("unit_action", unit_id=uid, action=then)
                    if _is_error(res):
                        lines.append(
                            f"FAIL unit {uid} at ({tx},{ty}): {then} ({_head(res)}); "
                            "order kept"
                        )
                        continue
                del plan.unit_orders[uid_s]
                dirty = True
                lines.append(f"ARRIVED unit {uid} at ({tx},{ty})" + (f", {then}" if then else ""))
                continue
            if (ux, uy) in hot or (tx, ty) in hot:
                lines.append(f"SKIP march unit {uid}: hot zone")
                continue
            if (_get(u, "moves") or 0) <= 0:
                lines.append(f"WAIT unit {uid}: no moves left")
                continue
            res = civ.tool("unit_action", unit_id=uid, action="move", target_x=tx, target_y=ty)
            lines.append(
                f"{'FAIL' if _is_error(res) else 'OK'} march unit {uid} -> ({tx},{ty})"
                + (f" {_head(res)}" if _is_error(res) else "")
            )

    if dirty and not dry_run:
        plan.save()
    return lines


# ---------------------------------------------------------------------------
# Review digest
# ---------------------------------------------------------------------------


def _flags(plan: Plan, turn: int) -> list[str]:
    flags: list[str] = []
    for d in plan.strategy.get("closing_doors") or []:
        dl = d.get("deadline_turn")
        if dl is None:
            continue
        left = dl - turn
        decision = d.get("decision", "undecided")
        if decision == "undecided" and left <= DEADLINE_WARN_TURNS:
            when = f"in {left} turns" if left >= 0 else f"{-left} turns ago"
            flags.append(f"DOOR {d.get('item')}: deadline T{dl} {when}, still undecided")
    cw = plan.strategy.get("commit_window") or {}
    if cw.get("from_turn") is not None:
        a, b = cw["from_turn"], cw.get("to_turn")
        if turn < a:
            flags.append(f"Commit window opens in {a - turn} turns (T{a})")
        elif b is None or turn <= b:
            state = cw.get("committed")
            flags.append(
                "Commit window OPEN: " + (f"committed to {state}" if state else "DECIDE NOW")
            )
        else:
            flags.append(f"Commit window closed at T{b} (committed={cw.get('committed')})")
    if review_due(plan, turn):
        flags.append(
            f"REVIEW DUE (last T{plan.strategy.get('last_review_turn')}, "
            f"every {plan.strategy.get('review_every')})"
        )
    return flags


def _diplomacy_lines(civs: list[Any]) -> list[str]:
    """Delegations, embassies and friendships to send, from get_diplomacy rows."""
    out: list[str] = []
    for c in civs:
        if not _get(c, "has_met"):
            continue
        pid, name = _get(c, "player_id"), _get(c, "civ_name")
        offered = _get(c, "available_actions") or []
        if not (_get(c, "has_delegation") or _get(c, "has_embassy")) and not _get(c, "is_at_war"):
            if "DIPLOMATIC_DELEGATION" in offered:
                out.append(f"- send DIPLOMATIC_DELEGATION (25g) to {name} (player {pid})")
            elif "RESIDENT_EMBASSY" in offered:
                out.append(f"- send RESIDENT_EMBASSY (50g) to {name} (player {pid})")
            else:
                out.append(f"- {name} (player {pid}): no delegation or embassy, none offered now")
        if _get(c, "diplomatic_state") == "FRIENDLY":
            out.append(
                f"- send DECLARE_FRIENDSHIP to {name} (player {pid}), unless a war target"
            )
    return out


def _diplomacy_block(civ: Any) -> list[str]:
    try:
        lines = _diplomacy_lines(civ.q("get_diplomacy") or [])
    except Exception as e:
        return [f"Diplomacy: unavailable ({_head(e)})"]
    return ["Diplomacy:"] + lines if lines else ["Diplomacy: nothing pending"]


def review_digest(civ: Any, plan: Plan | None = None) -> str:
    ident = civ.identity()
    game_id = _get(ident, "game_id")
    turn = _get(ident, "turn") or 0
    if plan is None:
        plan = Plan.load(game_id)
    ov = civ.overview()
    out = [f"== Review, turn {turn} =="]
    flags = _flags(plan, turn)
    out += [f"!! {f}" for f in flags]
    out.append(render_plan(plan, strategy_only=True))
    out.append(
        f"Now: gold {_get(ov, 'gold')} ({_get(ov, 'gold_per_turn')}/t), "
        f"sci {_get(ov, 'science_yield')}, cul {_get(ov, 'culture_yield')}, "
        f"cities {_get(ov, 'num_cities')}, research {_get(ov, 'current_research')}, "
        f"era {_get(ov, 'era_name')} {_get(ov, 'era_score')}"
    )
    out.append("-- Victory progress --")
    out.append(str(civ.tool("get_victory_progress")).strip())
    out += _diplomacy_block(civ)
    dip = [ln[:160] for ln in str(civ.tool("get_diplomacy")).splitlines() if ln.strip()]
    out.append("-- Diplomacy --")
    out += dip[:DIGEST_DIPLOMACY_LINES]
    if len(dip) > DIGEST_DIPLOMACY_LINES:
        out.append(f"... {len(dip) - DIGEST_DIPLOMACY_LINES} more lines (civ call get_diplomacy)")
    return "\n".join(out)
