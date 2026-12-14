from __future__ import annotations

import json
from pathlib import Path

from civ_mcp.scripting import stats

T0 = 1_000_000.0


def _w(path: Path, rows):
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def _row(end, turn, tool, dur_ms, session="s1", game="g1"):
    return {"ts": end, "turn": turn, "type": "tool_call", "tool": tool,
            "duration_ms": dur_ms, "session": session, "game": game}


def _logs(tmp_path):
    rows = [
        _row(T0 + 1, 1, "get_units", 1000),
        # 5s model gap, then a call lasting 2s
        _row(T0 + 8, 1, "unit_action", 2000),
        # 0.05s gap: script burst
        _row(T0 + 8.05 + 1, 1, "unit_action", 1000),
        # gap over 600s is ignored
        _row(T0 + 2000, 1, "end_turn", 4000),
        {"ts": T0 + 2001, "turn": 1, "type": "error", "tool": "x", "game": "g1", "session": "s1"},
        _row(T0 + 2010, 2, "get_units", 1000),
    ]
    _w(tmp_path / "log_g1_s1.jsonl", rows)


def test_compute_splits_time(tmp_path):
    _logs(tmp_path)
    d = stats.compute(tmp_path)
    by = {t["turn"]: t for t in d["turns"]}
    t1 = by[1]
    assert t1["calls"] == 4
    assert t1["tool_s"] == 8.0
    assert t1["model_s"] == 5.0  # the 5s gap; 0.05 is script, the ~1990s gap is ignored
    assert t1["script_s"] == 0.05
    assert by[2]["model_s"] == 9.0 and by[2]["calls"] == 1
    assert d["totals"]["calls"] == 5 and d["totals"]["turns"] == 2
    assert d["top_tools"][0]["tool"] == "end_turn"
    assert d["medians"]["calls"] == 2.5


def test_last_n(tmp_path):
    _logs(tmp_path)
    d = stats.compute(tmp_path, last=1)
    assert [t["turn"] for t in d["turns"]] == [2]
    assert d["totals"]["calls"] == 1 and [x["tool"] for x in d["top_tools"]] == ["get_units"]


def test_script_gaps_from_calls_file(tmp_path):
    rows = [
        _row(T0 + 10, 3, "get_units", 1000),
        _row(T0 + 14, 3, "unit_action", 1000),  # gap 3s, same script run
        _row(T0 + 15, 3, "unit_action", 500),   # gap 0.5s inside run
        _row(T0 + 30, 3, "unit_action", 500),   # gap 14.5s, manual CLI call
    ]
    _w(tmp_path / "log_g1_s1.jsonl", rows)
    calls = [
        {"ts": T0 + 10, "op": "tool", "name": "get_units", "ms": 1000, "via": "script:r1", "turn": 3},
        {"ts": T0 + 14, "op": "tool", "name": "unit_action", "ms": 1000, "via": "script:r1", "turn": 3},
        {"ts": T0 + 15, "op": "tool", "name": "unit_action", "ms": 500, "via": "script:r1", "turn": 3},
        {"ts": T0 + 30, "op": "tool", "name": "unit_action", "ms": 500, "via": "cli", "turn": 3},
    ]
    cp = tmp_path / "calls.jsonl"
    _w(cp, calls)
    d = stats.compute(tmp_path, calls_path=cp)
    t = d["turns"][0]
    assert t["script_calls"] == 3 and d["totals"]["script_runs"] == 1
    assert t["script_s"] == 3.5  # 3.0s and 0.5s gaps inside the run
    assert t["model_s"] == 14.5


def test_benchmarks(tmp_path):
    rows = []
    for turn, cities in ((10, 1), (50, 3), (70, 4), (75, 6)):
        rows.append({"pid": 0, "is_agent": True, "turn": turn, "cities": cities,
                     "game": "g1", "timestamp": f"2026-01-01T00:00:{turn:02d}"})
        rows.append({"pid": 1, "is_agent": False, "turn": turn, "cities": 99, "game": "g1"})
    # a later session rewrote turn 70
    _w(tmp_path / "diary_g1_s1.jsonl", rows)
    _w(tmp_path / "diary_g1_s1_cities.jsonl", [{"is_agent": True, "turn": 100, "cities": 50, "game": "g1"}])
    _w(tmp_path / "log_g1_s1.jsonl", [_row(T0, 75, "get_units", 100)])
    d = stats.compute(tmp_path)
    b = {x["turn"]: x for x in d["benchmarks"]}
    assert b[50]["cities"] == 3 and b[50]["status"] == "ok"
    assert b[70]["cities"] == 4 and b[70]["status"] == "BEHIND"
    assert b[100]["status"] == "not reached"
    assert d["latest_turn"] == 75 and d["latest_cities"] == 6


def test_game_filter_and_default_latest(tmp_path):
    _w(tmp_path / "log_a_s1.jsonl", [_row(T0, 1, "get_units", 10, game="a")])
    _w(tmp_path / "log_b_s1.jsonl", [_row(T0 + 100, 1, "get_cities", 10, game="b")])
    assert stats.compute(tmp_path)["game"] == "b"
    d = stats.compute(tmp_path, game="a")
    assert d["top_tools"][0]["tool"] == "get_units"


def test_render_and_empty(tmp_path):
    assert "No tool-call logs" in stats.render(stats.compute(tmp_path))
    _logs(tmp_path)
    text = stats.render(stats.compute(tmp_path))
    assert "Median/turn" in text and "end_turn" in text and "T1" in text
    assert "\u2014" not in text


def test_params_via_preferred_and_run_counts_follow_last(tmp_path):
    rows = []
    for turn, run in ((1, "a"), (2, "b")):
        r = _row(T0 + turn * 100, turn, "unit_action", 100)
        r["params"] = {"_via": f"script:{run}"}
        rows.append(r)
    _w(tmp_path / "log_g1_s1.jsonl", rows)
    d = stats.compute(tmp_path)
    assert d["totals"]["script_runs"] == 2 and d["totals"]["script_calls"] == 2
    assert stats.compute(tmp_path, last=1)["totals"]["script_runs"] == 1


def test_match_by_timestamp_alone_when_names_differ(tmp_path):
    _w(tmp_path / "log_g1_s1.jsonl", [_row(T0 + 10, 1, "q.get_units", 100)])
    cp = tmp_path / "calls.jsonl"
    _w(cp, [{"ts": T0 + 10.01, "op": "query", "name": "weird", "via": "script:r9", "turn": 1}])
    assert stats.compute(tmp_path, calls_path=cp)["totals"]["script_calls"] == 1
    # two candidates in the window and no name match: ambiguous, not matched
    _w(cp, [{"ts": T0 + 10.01, "op": "q", "name": "a", "via": "script:r9", "turn": 1},
            {"ts": T0 + 10.02, "op": "q", "name": "b", "via": "cli", "turn": 1}])
    assert stats.compute(tmp_path, calls_path=cp)["totals"]["script_calls"] == 0


def test_env_dir_beats_default_location(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    (logs / "scripting").mkdir(parents=True)
    _w(logs / "log_g1_s1.jsonl", [_row(T0 + 10, 1, "get_units", 100)])
    _w(logs / "scripting" / "calls.jsonl", [])
    env = tmp_path / "envdir"
    env.mkdir()
    _w(env / "calls.jsonl", [{"ts": T0 + 10, "op": "tool", "name": "get_units", "via": "script:e", "turn": 1}])
    monkeypatch.setenv("CIV_SCRIPTING_DIR", str(env))
    assert stats.compute(logs)["totals"]["script_calls"] == 1
    monkeypatch.delenv("CIV_SCRIPTING_DIR")
    assert stats.compute(logs)["totals"]["script_calls"] == 0


def test_turn_split_across_sessions_is_one_row(tmp_path):
    # A daemon restart mid-turn starts a new session; the gap between sessions
    # isn't model time, but both halves belong to the same turn.
    _w(tmp_path / "log_g1_s1.jsonl", [
        _row(T0 + 1, 5, "get_units", 1000),
        _row(T0 + 4, 5, "get_cities", 1000),
    ])
    _w(tmp_path / "log_g1_s2.jsonl", [
        _row(T0 + 100, 5, "get_units", 1000, session="s2"),
        _row(T0 + 103, 5, "unit_action", 1000, session="s2"),
    ])
    d = stats.compute(tmp_path)
    assert [t["turn"] for t in d["turns"]] == [5]
    t = d["turns"][0]
    assert t["calls"] == 4 and t["tool_s"] == 4.0 and t["model_s"] == 4.0


def test_game_filter_is_exact_and_bad_rows_skipped(tmp_path):
    rows = [
        _row(T0 + 1, 1, "get_units", 1000, game="g1"),
        _row(T0 + 2, 2, "get_units", 1000, game="g10"),
        _row(T0 + 3, "x", "get_units", 1000, game="g1"),
        _row(T0 + 4, 1, "get_units", "fast", game="g1"),
        {"type": "tool_call", "game": "g1", "tool": "t", "ts": T0 + 5},
    ]
    _w(tmp_path / "log_g1_s1.jsonl", rows)
    d = stats.compute(tmp_path, game="g1")
    assert [t["turn"] for t in d["turns"]] == [1]
    assert d["totals"]["calls"] == 2


def test_huge_values_and_bad_durations_and_empty_game(tmp_path):
    rows = [
        _row(T0 + 1, 1, "get_units", 1000, game="g1"),
        _row(T0 + 2, 10**309, "get_units", 1000, game="g1"),
        _row(T0 + 3, 1, "get_units", "slow", game="g1"),
        _row(T0 + 50, 2, "get_units", 1000, game="g2"),
    ]
    _w(tmp_path / "log_g1_s1.jsonl", rows)
    skipped: dict[str, int] = {}
    kept = stats._tool_rows(tmp_path, "g1", skipped)
    assert len(kept) == 2
    assert skipped == {"log_rows": 1, "bad_durations": 1}
    d = stats.compute(tmp_path, game="")
    assert d["game"] == "g2"
