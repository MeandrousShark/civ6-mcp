"""Per-turn token usage for a played game (analytics only).

Joins three token sources to the game's turn timeline from the tool-call logs:

- Claude Code transcripts (main session and subagents): per-message usage.
- Codex agent logs: one total per run (``tokens used``), no kind split.
- Gemini agent logs: no token counts; runs are counted with tokens unknown.

A timestamp is attributed to the turn of the tool call running at that moment,
else of the last call that ended before it, provided that call ended less than
MAX_MODEL_GAP_S earlier. A successful end_turn ("Turn A -> B") counts as turn A
while it runs and as turn B after it ends. Tokens with no such call, inside the
game's date span, are "outside game" (coding sessions and so on) and are left
out of the per-turn report. Tokens beyond the span (the last call plus the gap)
are ignored.
"""

from __future__ import annotations

import bisect
import os
import re
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from civ_mcp.scripting.stats import MAX_MODEL_GAP_S, MAX_SANE, _int, _tool_rows

BATCH = 10
TOP_TURNS = 10
KINDS = ("input", "cache_write", "cache_read", "output", "other")
SOURCES = ("main", "subagent", "codex", "gemini")
_LOG_NAME = re.compile(r"^(\d{8})-(\d{6})-\d+-(.+?)\.log$")
# The marker is a line of its own, with the count after it or on the next line.
_TOKENS_USED = re.compile(r"^\s*tokens used\s*:?\s*(\S*)\s*$", re.IGNORECASE)
_NUM = re.compile(r"^\s*([\d.,]+)\s*$")
_COUNT = re.compile(r"\d{1,3}(,\d{3})*|\d+")
_ADVANCE = re.compile(r"^\s*Turn (\d+)\s*(?:->|\u2192)\s*(\d+)")
# Transcripts older than the game by more than this cannot hold game messages.
FILE_SLACK_S = 86400.0


def default_transcripts_dir() -> Path:
    env = os.environ.get("CIV_TRANSCRIPTS_DIR")
    if env:
        return Path(env)
    root = Path.home() / "Projects" / "civ6-mcp"
    # Claude Code names the folder after the project path with / replaced by -.
    return Path.home() / ".claude" / "projects" / str(root).replace("/", "-")


def default_codex_dir() -> Path:
    return Path(os.environ.get("CIV_CODEX_LOGS_DIR") or Path.home() / ".local/state/codex-agent")


def default_gemini_dir() -> Path:
    return Path(os.environ.get("CIV_GEMINI_LOGS_DIR") or Path.home() / ".local/state/gemini-agent")


def _event(ts: float, source: str, model: str, **kinds: int) -> dict:
    e = {"ts": ts, "source": source, "model": model, "n": 1, "unknown": 0}
    for k in KINDS:
        e[k] = int(kinds.get(k, 0))
    return e


def _parse_iso(s: Any) -> float | None:
    if not isinstance(s, str):
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _iter_jsonl(path: Path) -> Iterator[dict]:
    """Stream rows, cheaply skipping lines that are not assistant messages."""
    import json

    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"assistant"' not in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    yield r
    except OSError:
        return


def _transcript_files(root: Path) -> list[tuple[Path, str]]:
    """(path, source) for session transcripts and subagent transcripts."""
    out: list[tuple[Path, str]] = []
    if not root.is_dir():
        return out
    for f in sorted(root.glob("*.jsonl")):
        out.append((f, "main"))
    for f in sorted(root.glob("*/subagents/*.jsonl")):
        out.append((f, "subagent"))
    return out


def _count(skipped: dict[str, int] | None, key: str) -> None:
    if skipped is not None:
        skipped[key] = skipped.get(key, 0) + 1


def _tokens(v: Any) -> int | None:
    """A non-negative int from a usage value, else None (None, text, negative)."""
    if v is None:
        return 0
    n = _int(v)  # None for text, huge or non-finite values
    return n if n is not None and n >= 0 else None


def claude_events(
    root: Path, since: float = 0.0, skipped: dict[str, int] | None = None
) -> list[dict]:
    """One event per assistant message id (streaming repeats are collapsed).

    The event is stamped with the first copy's timestamp and carries the usage
    of the copy with the most output tokens (the final one; later copy on a
    tie). Non-numeric usage values count as 0 and the message is tallied in
    ``skipped["bad_usage"]``; messages without a usable timestamp are dropped
    and tallied in ``skipped["bad_transcript_rows"]``. Files last modified more
    than FILE_SLACK_S before ``since`` are not read.
    """
    best: dict[str, tuple[tuple[int, float], dict]] = {}
    first_ts: dict[str, float] = {}
    flagged: set[str] = set()
    for path, source in _transcript_files(root):
        try:
            if path.stat().st_mtime < since - FILE_SLACK_S:
                continue
        except OSError:
            continue
        for r in _iter_jsonl(path):
            if r.get("type") != "assistant":
                continue
            msg = r.get("message")
            if not isinstance(msg, dict):
                continue
            ts = _parse_iso(r.get("timestamp"))
            if ts is None:
                _count(skipped, "bad_transcript_rows")
                continue
            key = str(msg.get("id") or r.get("uuid") or f"{path}:{ts}")
            # Every copy fixes the message time, even one with no usage.
            first_ts[key] = min(first_ts.get(key, ts), ts)
            u = msg.get("usage")
            if not isinstance(u, dict):
                continue
            vals = {
                "input": _tokens(u.get("input_tokens")),
                "cache_write": _tokens(u.get("cache_creation_input_tokens")),
                "cache_read": _tokens(u.get("cache_read_input_tokens")),
                "output": _tokens(u.get("output_tokens")),
            }
            if any(v is None for v in vals.values()) and key not in flagged:
                flagged.add(key)
                _count(skipped, "bad_usage")
            e = _event(
                ts,
                source,
                str(msg.get("model") or "?"),
                **{k: v or 0 for k, v in vals.items()},
            )
            if not sum(e[k] for k in KINDS):
                continue
            rank = (e["output"], ts)
            if key not in best or rank >= best[key][0]:
                best[key] = (rank, e)
    out = []
    for key, (_, e) in best.items():
        e["ts"] = first_ts[key]
        out.append(e)
    return out


def _log_start(name: str) -> tuple[float, str] | None:
    m = _LOG_NAME.match(name)
    if not m:
        return None
    try:
        # Filenames carry local time.
        ts = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").timestamp()
    except ValueError:
        return None
    return ts, m.group(3)


def _parse_count(text: str) -> int | None:
    """Digits with well-formed thousands commas only; anything else is None."""
    if not _COUNT.fullmatch(text):
        return None
    try:
        n = int(text.replace(",", ""))
    except ValueError:  # beyond Python's int digit limit
        return None
    return n if n <= MAX_SANE else None


def _codex_tokens(text_lines: list[str]) -> tuple[int | None, bool]:
    """Last 'tokens used' total (same line or next numeric line) and whether a
    'tokens used' marker was seen without a parseable number."""
    found: int | None = None
    bad = False
    for i, line in enumerate(text_lines):
        m = _TOKENS_USED.search(line)
        if not m:
            continue
        cand = m.group(1)
        if not cand:
            for nxt in text_lines[i + 1 : i + 3]:
                n = _NUM.match(nxt)
                if n:
                    cand = n.group(1)
                    break
        n_val = _parse_count(cand) if cand else None
        if n_val is None:
            bad = True
        else:
            found = n_val
    return found, bad and found is None


def codex_events(root: Path, skipped: dict[str, int] | None = None) -> list[dict]:
    out: list[dict] = []
    if not root.is_dir():
        return out
    for f in sorted(root.glob("*.log")):
        st = _log_start(f.name)
        if st is None:
            continue
        ts, role = st
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        model = role
        for line in lines[:30]:
            if line.startswith("model:"):
                model = line.split(":", 1)[1].strip() or role
                break
        n, bad = _codex_tokens(lines)
        if bad:
            _count(skipped, "bad_codex_counts")
        e = _event(ts, "codex", model, other=n or 0)
        if n is None:
            e["unknown"] = 1
        out.append(e)
    return out


def gemini_events(root: Path) -> list[dict]:
    """Gemini logs have no token counts, so every run is tokens unknown."""
    out: list[dict] = []
    if not root.is_dir():
        return out
    for f in sorted(root.glob("*.log")):
        st = _log_start(f.name)
        if st is None:
            continue
        ts, role = st
        model = role
        try:
            with f.open(encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    m = re.search(r"Model ID (\S+)", line)
                    if m:
                        model = m.group(1)
                        break
                    if i > 40:
                        break
        except OSError:
            continue
        e = _event(ts, "gemini", model)
        e["unknown"] = 1
        out.append(e)
    return out


def _turns_of(r: dict) -> tuple[int, int]:
    """(turn while the call runs, turn after it ends) for a log row.

    A successful end_turn reports "Turn A -> B": it runs in A and B starts when
    it returns. The row's own turn tag is A in most logs and B in some, so it
    is ignored when the result parses.
    """
    turn = int(r["turn"])
    if r.get("tool") == "end_turn" and r.get("success") is not False:
        m = _ADVANCE.match(str(r.get("result") or ""))
        if m and m.group(1) != m.group(2):
            return int(m.group(1)), int(m.group(2))
    return turn, turn


class Timeline:
    """Maps a timestamp to the game turn being played, or None."""

    def __init__(self, rows: list[dict]):
        self.by_end = sorted(rows, key=lambda r: r["_end"])
        self.ends = [r["_end"] for r in self.by_end]
        self.by_start = sorted(rows, key=lambda r: r["_start"])
        self.starts = [r["_start"] for r in self.by_start]
        self.max_end: list[float] = []
        m = float("-inf")
        for r in self.by_start:
            m = max(m, r["_end"])
            self.max_end.append(m)
        self.span: tuple[float, float] | None = (
            (self.starts[0], self.ends[-1]) if rows else None
        )

    def turn_at(self, ts: float) -> int | None:
        # A call still running (overlapping calls included) decides the turn;
        # a call spans [start, end), so at its end the next turn has begun.
        j = bisect.bisect_right(self.starts, ts) - 1
        while j >= 0 and self.max_end[j] > ts:
            if self.by_start[j]["_end"] > ts:
                return _turns_of(self.by_start[j])[0]
            j -= 1
        i = bisect.bisect_right(self.ends, ts) - 1
        if i >= 0 and ts - self.ends[i] < MAX_MODEL_GAP_S:
            return _turns_of(self.by_end[i])[1]
        return None

    def turns(self) -> dict[int, float]:
        """Every turn seen (either side of an end_turn) with its first time."""
        first: dict[int, float] = {}

        def note(turn: int, at: float) -> None:
            if turn not in first or at < first[turn]:
                first[turn] = at

        for r in self.by_start:
            during, after = _turns_of(r)
            note(during, float(r["_start"]))
            if after != during:
                note(after, float(r["_end"]))
        return first


def _blank() -> dict:
    d = {k: 0 for k in KINDS}
    d.update(n=0, unknown=0)
    return d


def _add(acc: dict, e: dict) -> None:
    for k in KINDS:
        acc[k] += e[k]
    acc["n"] += e["n"]
    acc["unknown"] += e["unknown"]


def _total(d: dict) -> int:
    return sum(d[k] for k in KINDS)


def _fresh(d: dict) -> int:
    """Everything but cache reads."""
    return _total(d) - d["cache_read"]


def _finish(d: dict) -> dict:
    d["total"] = _total(d)
    return d


def compute(
    log_dir: Path,
    game: str | None = None,
    last: int | None = None,
    transcripts_dir: Path | None = None,
    codex_dir: Path | None = None,
    gemini_dir: Path | None = None,
) -> dict:
    log_dir = Path(log_dir)
    game = game or None  # an empty id means "not given"
    skipped: dict[str, int] = {}
    rows = _tool_rows(log_dir, game, skipped)
    if game is None and rows:
        game = max(rows, key=lambda r: r["_end"]).get("game")
        rows = [r for r in rows if r.get("game") == game]
    tl = Timeline(rows)

    # Turn order by first appearance, as in stats.compute.
    first = tl.turns()
    order = sorted(first, key=lambda t: first[t])
    if last is not None and last > 0:
        order = order[-last:]
    keep = set(order)

    events: list[dict] = []
    if tl.span is not None:
        lo, hi = tl.span
        events += claude_events(
            Path(transcripts_dir) if transcripts_dir else default_transcripts_dir(),
            lo,
            skipped,
        )
        events += codex_events(Path(codex_dir) if codex_dir else default_codex_dir(), skipped)
        events += gemini_events(Path(gemini_dir) if gemini_dir else default_gemini_dir())
        # Nothing after the last call plus the gap can be play.
        events = [e for e in events if lo <= e["ts"] < hi + MAX_MODEL_GAP_S]

    turns: dict[int, dict] = {t: _blank() for t in order}
    by_source: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    total = _blank()
    outside = _blank()
    for e in events:
        turn = tl.turn_at(e["ts"])
        if turn is None:
            _add(outside, e)
            continue
        if turn not in keep:
            continue
        _add(turns[turn], e)
        _add(total, e)
        _add(by_source.setdefault(e["source"], _blank()), e)
        _add(by_model.setdefault(f"{e['source']}:{e['model']}", _blank()), e)

    turn_list = []
    for t in order:
        d = _finish(dict(turns[t]))
        d["turn"] = t
        d["fresh"] = _fresh(d)
        turn_list.append(d)

    batches: dict[int, dict] = {}
    for d in turn_list:
        b = batches.setdefault(max(d["turn"] - 1, 0) // BATCH, {"turns": 0, **_blank()})
        b["turns"] += 1
        for k in (*KINDS, "n", "unknown"):
            b[k] += d[k]
    batch_list = []
    for idx in sorted(batches):
        b = _finish(batches[idx])
        b["label"] = f"T{idx * BATCH + 1}-{idx * BATCH + BATCH}"
        batch_list.append(b)

    totals_col = [float(d["total"]) for d in turn_list]
    fresh_col = [float(d["fresh"]) for d in turn_list]

    def mean(xs: list[float]) -> float:
        return statistics.fmean(xs) if xs else 0.0

    def med(xs: list[float]) -> float:
        return float(statistics.median(xs)) if xs else 0.0

    return {
        "game": game,
        "turns": turn_list,
        "totals": _finish(total),
        "by_source": {k: _finish(by_source[k]) for k in SOURCES if k in by_source},
        "by_model": {k: _finish(v) for k, v in sorted(by_model.items())},
        "batches": batch_list,
        "top_turns": sorted(turn_list, key=lambda d: -d["total"])[:TOP_TURNS],
        "per_turn": {
            "mean_total": mean(totals_col),
            "median_total": med(totals_col),
            "mean_fresh": mean(fresh_col),
            "median_fresh": med(fresh_col),
        },
        "outside": _finish(outside),
        "skipped": skipped,
        "last_only": bool(last and last > 0),
    }


def _n(x: float) -> str:
    x = float(x)
    for div, suf in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if abs(x) >= div:
            return f"{x / div:.2f}{suf}" if abs(x) < 100 * div else f"{x / div:.0f}{suf}"
    return f"{x:.0f}"


def _row(label: str, d: dict, w: int) -> str:
    return (
        f"  {label:<{w}} {_n(d['input']):>8} {_n(d['cache_write']):>8} "
        f"{_n(d['cache_read']):>8} {_n(d['output']):>8} {_n(d['other']):>8} "
        f"{_n(d['total']):>8} {d['n']:>6}"
    )


def _head(label: str, w: int) -> str:
    return (
        f"  {label:<{w}} {'input':>8} {'cwrite':>8} {'cread':>8} {'output':>8} "
        f"{'other':>8} {'total':>8} {'calls':>6}"
    )


def _skipped_lines(d: dict) -> list[str]:
    sk = {k: v for k, v in d.get("skipped", {}).items() if v}
    if not sk:
        return []
    return ["Skipped malformed data: " + ", ".join(f"{k} {v}" for k, v in sorted(sk.items()))]


def render(d: dict) -> str:
    L: list[str] = []
    tot = d["totals"]
    L.append(f"Game {d.get('game')} | {len(d['turns'])} turns | token usage (play only)")
    if not d["turns"]:
        L.append("No tool-call logs found.")
        L.extend(_skipped_lines(d))
        return "\n".join(L)
    L.append("Columns: input, cwrite (cache write), cread (cache read), output; other is")
    L.append("codex's single total (no kind split). calls = API messages or agent runs.")
    L.append(_head("Totals", 10))
    L.append(_row("all", tot, 10))
    if tot["unknown"]:
        L.append(f"  {tot['unknown']} agent runs had no token count (gemini always; counted as 0)")
    L.append("By source:")
    for k, v in d["by_source"].items():
        L.append(_row(k, v, 10))
    L.append("By model:")
    w = max([10] + [len(k) for k in d["by_model"]])
    for k, v in d["by_model"].items():
        L.append(_row(k, v, w))
    L.append("Per 10-turn batch:")
    L.append(
        f"  {'batch':<10} {'turns':>5} {'total':>8} {'per turn':>9} {'no cread':>9} {'output':>8}"
    )
    for b in d["batches"]:
        per = b["total"] / b["turns"] if b["turns"] else 0
        L.append(
            f"  {b['label']:<10} {b['turns']:>5} {_n(b['total']):>8} {_n(per):>9} "
            f"{_n(b['total'] - b['cache_read']):>9} {_n(b['output']):>8}"
        )
    pt = d["per_turn"]
    L.append(
        f"Per turn: mean {_n(pt['mean_total'])}, median {_n(pt['median_total'])} total; "
        f"mean {_n(pt['mean_fresh'])}, median {_n(pt['median_fresh'])} without cache reads"
    )
    L.append(f"Top {len(d['top_turns'])} turns by total tokens:")
    L.append(f"  {'turn':<6} {'total':>8} {'no cread':>9} {'output':>8} {'calls':>6}")
    for t in d["top_turns"]:
        L.append(
            f"  T{t['turn']:<5} {_n(t['total']):>8} {_n(t['fresh']):>9} "
            f"{_n(t['output']):>8} {t['n']:>6}"
        )
    out = d["outside"]
    L.append(
        f"Outside game (tool work during the game's dates): {_n(out['total'])} total, "
        f"{_n(out['output'])} output, {out['n']} calls, {out['unknown']} runs without counts"
    )
    if d["turns"] and d.get("last_only"):
        L.append("  (--last limits the tables above; outside-game covers the whole game)")
    L.extend(_skipped_lines(d))
    return "\n".join(L)
