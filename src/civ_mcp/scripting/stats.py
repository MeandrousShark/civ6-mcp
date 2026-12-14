"""Turn-time statistics from the tool-call logs, plus Deity benchmarks.

Splits each turn's wall time into tool time (the sum of recorded call
durations) and model time (gaps between one call's end and the next call's
start). Gaps inside a script run are not model time.
"""

from __future__ import annotations

import bisect
import json
import math
import os
import statistics
from pathlib import Path
from typing import Any

# Gaps longer than this are breaks (away from the keyboard), not thinking.
MAX_MODEL_GAP_S = 600.0
# With no script data, calls closer together than this are one script burst.
SCRIPT_GAP_S = 0.15
# Timestamp tolerance when matching a log row to a calls.jsonl row.
MATCH_TOL_S = 0.05
TOP_TOOLS = 10

# (turn, minimum cities, label)
BENCHMARKS = [(50, 3, "3-4"), (70, 5, "5-6"), (100, 8, "8+")]


def _read_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)
    except OSError:
        pass
    return rows


def _load_calls(log_dir: Path, calls_path: Path | None) -> list[dict]:
    if calls_path is not None:
        return _read_jsonl(Path(calls_path))
    # An explicit CIV_SCRIPTING_DIR wins over the default location.
    if os.environ.get("CIV_SCRIPTING_DIR"):
        try:
            from civ_mcp.scripting.paths import state_dir

            p = Path(state_dir(create=False)) / "calls.jsonl"
            if p.exists():
                return _read_jsonl(p)
        except Exception:
            pass
    p = log_dir / "scripting" / "calls.jsonl"
    if p.exists():
        return _read_jsonl(p)
    if log_dir == Path.home() / ".civ6-mcp":
        try:
            from civ_mcp.scripting.paths import state_dir

            return _read_jsonl(Path(state_dir(create=False)) / "calls.jsonl")
        except Exception:
            return []
    return []


def _is_script(via: Any) -> bool:
    return isinstance(via, str) and via.startswith("script:")


def _match_via(rows: list[dict], calls: list[dict]) -> None:
    """Annotate log rows with ``_via`` from calls.jsonl.

    A row matches a calls row with the same name within the tolerance of its
    start or end; failing that, a lone calls row in the window matches by
    timestamp alone (the log's tool name can differ from the op name).
    """
    calls = sorted((c for c in calls if isinstance(c.get("ts"), (int, float))), key=lambda c: c["ts"])
    if not calls:
        return
    stamps = [c["ts"] for c in calls]
    for r in rows:
        if r["_via"]:
            continue
        hits: list[dict] = []
        for edge in {r["_end"], r["_start"]}:
            lo = bisect.bisect_left(stamps, edge - MATCH_TOL_S)
            hi = bisect.bisect_right(stamps, edge + MATCH_TOL_S)
            for c in calls[lo:hi]:
                if not any(c is h for h in hits):
                    hits.append(c)
        named = [
            c
            for c in hits
            if r.get("tool") in {c.get("name"), f"q.{c.get('name')}", f"lua.{c.get('name')}"}
        ]
        pick = named[0] if named else (hits[0] if len(hits) == 1 else None)
        if pick is not None and _is_script(pick.get("via")):
            r["_via"] = pick["via"]


# Larger magnitudes are treated as malformed (also keeps float() safe).
MAX_SANE = 10**18


def _num(v: Any) -> float | None:
    """A finite number from an int, float or numeric string, else None.
    Anything that fails to convert (huge ints, junk text) is None."""
    if isinstance(v, bool):
        return None
    try:
        if isinstance(v, str):
            v = float(v.strip())
        if isinstance(v, (int, float)):
            f = float(v)
            if math.isfinite(f) and abs(f) <= MAX_SANE:
                return f
    except (ValueError, OverflowError):
        pass
    return None


def _int(v: Any) -> int | None:
    n = _num(v)
    return int(n) if n is not None and n == int(n) else None


def _tool_rows(
    log_dir: Path, game: str | None, skipped: dict[str, int] | None = None
) -> list[dict]:
    """Tool-call rows for ``game`` (exact id). Rows with a missing or
    non-numeric ts or turn are dropped and counted in ``skipped["log_rows"]``;
    a bad (non-numeric or negative) duration counts as 0 and is tallied in
    ``skipped["bad_durations"]``."""
    game = game or None
    rows: list[dict] = []
    for f in sorted(log_dir.glob("log_*.jsonl")):
        for r in _read_jsonl(f):
            if r.get("type") != "tool_call":
                continue
            if game and game != str(r.get("game", "")):
                continue
            ts = _num(r.get("ts"))
            turn = _int(r.get("turn"))
            if ts is None or turn is None:
                if skipped is not None:
                    skipped["log_rows"] = skipped.get("log_rows", 0) + 1
                continue
            raw = r.get("duration_ms")
            d_ms = _num(raw)
            if raw is not None and (d_ms is None or d_ms < 0) and skipped is not None:
                skipped["bad_durations"] = skipped.get("bad_durations", 0) + 1
            dur = max(d_ms or 0.0, 0.0) / 1000.0
            r["ts"] = ts
            r["turn"] = turn
            r["_end"] = ts
            r["_start"] = ts - dur
            r["_dur"] = dur
            params = r.get("params")
            via = params.get("_via") if isinstance(params, dict) else None
            r["_via"] = via if _is_script(via) else None
            r["_session"] = r.get("session") or f.stem
            rows.append(r)
    return rows


def _median(xs: list[float]) -> float:
    return float(statistics.median(xs)) if xs else 0.0


def _diary_cities(log_dir: Path, game: str | None) -> dict[int, tuple[str, int]]:
    """Latest city count per turn for the agent's civ: {turn: (timestamp, cities)}."""
    game = game or None
    best: dict[int, tuple[str, int]] = {}
    for f in sorted(log_dir.glob("diary_*.jsonl")):
        if f.stem.endswith("_cities"):
            continue
        for r in _read_jsonl(f):
            if not r.get("is_agent") or "turn" not in r or "cities" not in r:
                continue
            if game and game != str(r.get("game", "")):
                continue
            ts = str(r.get("timestamp", ""))
            t = _int(r["turn"])
            n = _int(r["cities"])
            if t is None or n is None:
                continue
            if t not in best or ts >= best[t][0]:
                best[t] = (ts, n)
    return best


def compute(
    log_dir: Path,
    game: str | None = None,
    last: int | None = None,
    calls_path: Path | None = None,
) -> dict:
    log_dir = Path(log_dir)
    game = game or None  # an empty id means "not given"
    rows = _tool_rows(log_dir, game)
    if game is None and rows:
        # Default to the most recently played game so runs don't mix.
        game = max(rows, key=lambda r: r["_end"]).get("game")
        rows = [r for r in rows if r.get("game") == game]
    rows.sort(key=lambda r: r["_end"])
    calls = _load_calls(log_dir, calls_path)
    have_calls = any(_is_script(c.get("via")) for c in calls) or any(
        r["_via"] for r in rows
    )

    by_session: dict[str, list[dict]] = {}
    for r in rows:
        by_session.setdefault(r["_session"], []).append(r)

    # Gaps are measured within a session; a turn split across sessions (a
    # daemon restart) still adds up to one row.
    turns: dict[int, dict] = {}
    tools: dict[str, list[float]] = {}
    turn_runs: dict[int, set[str]] = {}
    for srows in by_session.values():
        if calls:
            _match_via(srows, calls)
        prev: dict | None = None
        for r in srows:
            turn = int(r.get("turn") or 0)
            key = turn
            t = turns.setdefault(
                key,
                {
                    "turn": turn,
                    "first_ts": r["_start"],
                    "tool_s": 0.0,
                    "model_s": 0.0,
                    "script_s": 0.0,
                    "calls": 0,
                    "script_calls": 0,
                },
            )
            t["tool_s"] += r["_dur"]
            t["calls"] += 1
            tools.setdefault(r.get("tool", "?"), []).append(r["_dur"])
            if r["_via"]:
                t["script_calls"] += 1
                turn_runs.setdefault(key, set()).add(r["_via"])
            if prev is not None:
                gap = r["_start"] - prev["_end"]
                if gap > 0 and gap <= MAX_MODEL_GAP_S:
                    same_run = r["_via"] is not None and r["_via"] == prev["_via"]
                    if same_run or gap < SCRIPT_GAP_S:
                        t["script_s"] += gap
                    else:
                        t["model_s"] += gap
            prev = r

    turn_list = sorted(turns.values(), key=lambda t: t["first_ts"])
    if last is not None and last > 0:
        turn_list = turn_list[-last:]
    for t in turn_list:
        t["wall_s"] = t["tool_s"] + t["model_s"] + t["script_s"]
        for k in ("tool_s", "model_s", "script_s", "wall_s"):
            t[k] = round(t[k], 2)
        del t["first_ts"]

    keep = {t["turn"] for t in turn_list}
    script_runs: set[str] = set()
    for k in keep:
        script_runs |= turn_runs.get(k, set())
    if last is not None and last > 0:
        tools = {}
        for r in rows:
            if int(r.get("turn") or 0) in keep:
                tools.setdefault(r.get("tool", "?"), []).append(r["_dur"])

    def col(k: str) -> list[float]:
        return [t[k] for t in turn_list]

    totals = {
        "turns": len(turn_list),
        "wall_s": round(sum(col("wall_s")), 1),
        "tool_s": round(sum(col("tool_s")), 1),
        "model_s": round(sum(col("model_s")), 1),
        "script_s": round(sum(col("script_s")), 1),
        "calls": sum(t["calls"] for t in turn_list),
        "script_calls": sum(t["script_calls"] for t in turn_list),
        "script_runs": len(script_runs),
    }
    medians = {
        "wall_s": round(_median(col("wall_s")), 1),
        "tool_s": round(_median(col("tool_s")), 1),
        "model_s": round(_median(col("model_s")), 1),
        "calls": _median([float(c) for c in col("calls")]),
    }
    top = sorted(
        (
            {"tool": n, "calls": len(d), "total_s": round(sum(d), 1)}
            for n, d in tools.items()
        ),
        key=lambda x: -x["total_s"],
    )[:TOP_TOOLS]

    cities = _diary_cities(log_dir, game)
    latest = max(cities) if cities else None
    bench = []
    for turn, need, label in BENCHMARKS:
        eligible = [t for t in cities if t <= turn]
        if latest is None or latest < turn or not eligible:
            bench.append({"turn": turn, "target": label, "cities": None, "status": "not reached"})
            continue
        n = cities[max(eligible)][1]
        bench.append(
            {
                "turn": turn,
                "target": label,
                "cities": n,
                "status": "ok" if n >= need else "BEHIND",
            }
        )
    return {
        "game": game,
        "turns": turn_list,
        "totals": totals,
        "medians": medians,
        "top_tools": top,
        "benchmarks": bench,
        "latest_turn": latest,
        "latest_cities": cities[latest][1] if latest is not None else None,
        "has_script_data": have_calls,
    }


def _mmss(s: float) -> str:
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}"


def render(d: dict) -> str:
    L: list[str] = []
    tot, med = d["totals"], d["medians"]
    L.append(f"Game {d.get('game')} | {tot['turns']} turns")
    if not d["turns"]:
        L.append("No tool-call logs found.")
    else:
        L.append(
            f"Total: wall {_mmss(tot['wall_s'])}, tools {_mmss(tot['tool_s'])}, "
            f"model {_mmss(tot['model_s'])}, script gaps {_mmss(tot['script_s'])}, "
            f"{tot['calls']} calls ({tot['script_calls']} via scripts, "
            f"{tot['script_runs']} runs)"
        )
        L.append(
            f"Median/turn: wall {_mmss(med['wall_s'])}, tools {_mmss(med['tool_s'])}, "
            f"model {_mmss(med['model_s'])}, {med['calls']:.0f} calls"
        )
        if not d.get("has_script_data"):
            L.append("(no script-run data; gaps under 0.15s counted as script time)")
        L.append("Per turn (last 15): turn wall tools model calls")
        for t in d["turns"][-15:]:
            L.append(
                f"  T{t['turn']:<4} {_mmss(t['wall_s']):>6} {_mmss(t['tool_s']):>6} "
                f"{_mmss(t['model_s']):>6} {t['calls']:>4}"
            )
        L.append("Top tools by time:")
        for x in d["top_tools"]:
            L.append(f"  {x['tool']:<28} {x['calls']:>5} calls {_mmss(x['total_s']):>7}")
    L.append("Benchmarks (cities):")
    for b in d["benchmarks"]:
        have = "-" if b["cities"] is None else b["cities"]
        L.append(f"  T{b['turn']}: {have} (target {b['target']}) {b['status']}")
    if d.get("latest_turn") is not None:
        L.append(f"  last diary: T{d['latest_turn']}, {d['latest_cities']} cities")
    return "\n".join(L)
