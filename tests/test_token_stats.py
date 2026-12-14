from __future__ import annotations

import json
from typing import Any
from datetime import datetime, timezone
from pathlib import Path

from civ_mcp.scripting import tokens

T0 = 1_700_000_000.0


def _w(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def _row(end, turn, tool, dur_ms: Any = 1000, game="g1", result=None):
    r = {
        "ts": end,
        "turn": turn,
        "type": "tool_call",
        "tool": tool,
        "duration_ms": dur_ms,
        "session": "s1",
        "game": game,
    }
    if result is not None:
        r["result"] = result
    return r


def _msg(ts, mid, out, inp=1, cw=0, cr=0, model="claude-opus-5-5"):
    return {
        "type": "assistant",
        "timestamp": datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z"),
        "uuid": f"u-{mid}-{out}",
        "message": {
            "id": mid,
            "model": model,
            "usage": {
                "input_tokens": inp,
                "cache_creation_input_tokens": cw,
                "cache_read_input_tokens": cr,
                "output_tokens": out,
            },
        },
    }


def _setup(tmp_path):
    logs = tmp_path / "logs"
    tr = tmp_path / "tr"
    codex = tmp_path / "codex"
    gem = tmp_path / "gemini"
    for d in (logs, tr, codex, gem):
        d.mkdir()
    _w(
        logs / "log_g1_s1.jsonl",
        [
            _row(T0 + 10, 1, "get_units"),
            _row(T0 + 20, 1, "end_turn", result="Turn 1 -> 2 | Score: 8"),
            _row(T0 + 30, 2, "get_units"),
            _row(T0 + 40, 2, "end_turn", result="Turn 2 -> 3 | Score: 9"),
            # far later turns, past the 600s gap
            _row(T0 + 9000, 10, "get_units"),
            _row(T0 + 9010, 11, "get_units"),
        ],
    )
    return logs, tr, codex, gem


def test_turn_bucketing_and_dedupe(tmp_path):
    logs, tr, codex, gem = _setup(tmp_path)
    _w(
        tr / "sess.jsonl",
        [
            # three streaming copies of one message: counted once, final usage
            _msg(T0 + 15, "m1", 5, inp=2, cw=100, cr=1000),
            _msg(T0 + 15.1, "m1", 50, inp=2, cw=100, cr=1000),
            _msg(T0 + 15.2, "m1", 20, inp=2, cw=100, cr=1000),
            # after turn 1's end_turn: planning for turn 2
            _msg(T0 + 21, "m2", 7, inp=1),
            # after the end_turn of turn 2 (3 has no calls yet): turn 3
            _msg(T0 + 45, "m3", 9, inp=1),
            # turn 11, gap from the previous row stays in turn 10 or 11
            _msg(T0 + 9012, "m4", 4, inp=1),
        ],
    )
    d = tokens.compute(logs, transcripts_dir=tr, codex_dir=codex, gemini_dir=gem)
    by = {t["turn"]: t for t in d["turns"]}
    assert by[1]["output"] == 50 and by[1]["cache_read"] == 1000 and by[1]["cache_write"] == 100
    assert by[1]["n"] == 1
    assert by[2]["output"] == 7 and by[3]["output"] == 9
    assert by[11]["output"] == 4
    assert d["totals"]["output"] == 50 + 7 + 9 + 4
    assert d["by_source"]["main"]["n"] == 4
    assert d["by_model"]["main:claude-opus-5-5"]["total"] == d["totals"]["total"]


def test_subagent_transcript_and_other_dirs(tmp_path):
    logs, tr, codex, gem = _setup(tmp_path)
    _w(tr / "sess.jsonl", [_msg(T0 + 12, "a", 10)])
    _w(
        tr / "sess" / "subagents" / "agent-x.jsonl",
        [_msg(T0 + 13, "b", 30, model="claude-sonnet-5-5")],
    )
    # a message id shared across files is counted once
    _w(tr / "sess" / "subagents" / "agent-y.jsonl", [_msg(T0 + 13, "b", 30, model="claude-sonnet-5-5")])
    stamp = datetime.fromtimestamp(T0 + 14).strftime("%Y%m%d-%H%M%S")
    (codex / f"{stamp}-123-coder-luna.log").write_text(
        "OpenAI Codex\nmodel: gpt-6-luna\n--\nwork\ntokens used\n12,345\ndone\n"
    )
    (codex / f"{stamp}-124-qa-gpt.log").write_text("model: gpt-6-sol\nno count here\n")
    (gem / f"{stamp}-125-qa-neon.log").write_text(
        "I1 resolver.go:85] Model ID gemini-4-neon-high not in local config\n"
    )
    d = tokens.compute(logs, transcripts_dir=tr, codex_dir=codex, gemini_dir=gem)
    src = d["by_source"]
    assert src["main"]["output"] == 10
    assert src["subagent"]["output"] == 30 and src["subagent"]["n"] == 1
    assert src["codex"]["other"] == 12345 and src["codex"]["n"] == 2
    assert src["codex"]["unknown"] == 1
    assert src["gemini"]["unknown"] == 1 and src["gemini"]["total"] == 0
    assert d["totals"]["unknown"] == 2
    assert d["totals"]["total"] == 10 + 1 + 30 + 1 + 12345
    assert "codex:gpt-6-luna" in d["by_model"]
    assert "gemini:gemini-4-neon-high" in d["by_model"]
    assert "subagent:claude-sonnet-5-5" in d["by_model"]


def test_outside_game_excluded(tmp_path):
    logs, tr, codex, gem = _setup(tmp_path)
    _w(
        tr / "sess.jsonl",
        [
            _msg(T0 + 12, "in", 10),
            # inside the game's dates but 5000s from any row: coding work
            _msg(T0 + 5000, "out", 999, cr=5000),
            # before the first row: not part of the game at all
            _msg(T0 - 100, "pre", 777),
        ],
    )
    d = tokens.compute(logs, transcripts_dir=tr, codex_dir=codex, gemini_dir=gem)
    assert d["totals"]["output"] == 10
    assert d["outside"]["output"] == 999 and d["outside"]["cache_read"] == 5000
    assert d["outside"]["n"] == 1


def test_batches_and_last(tmp_path):
    logs, tr, codex, gem = _setup(tmp_path)
    _w(
        tr / "sess.jsonl",
        [
            _msg(T0 + 12, "a", 10),
            _msg(T0 + 32, "b", 20),
            _msg(T0 + 9005, "c", 40),  # turn 10
            _msg(T0 + 9012, "d", 80),  # turn 11
        ],
    )
    d = tokens.compute(logs, transcripts_dir=tr, codex_dir=codex, gemini_dir=gem)
    labels = {b["label"]: b for b in d["batches"]}
    assert set(labels) == {"T1-10", "T11-20"}
    assert labels["T1-10"]["turns"] == 4  # 1, 2, 3 (after end_turn), 10 and labels["T1-10"]["output"] == 10 + 20 + 40
    assert labels["T11-20"]["turns"] == 1 and labels["T11-20"]["output"] == 80
    assert d["top_turns"][0]["turn"] == 11
    assert d["per_turn"]["mean_total"] == d["totals"]["total"] / 5

    last = tokens.compute(
        logs, last=2, transcripts_dir=tr, codex_dir=codex, gemini_dir=gem
    )
    assert [t["turn"] for t in last["turns"]] == [10, 11]
    assert last["totals"]["output"] == 40 + 80

    text = tokens.render(d)
    assert "T1-10" in text and "T11-20" in text and "Outside game" in text
    assert not any(c in text for c in (chr(0x2014), chr(0x2013)))


def test_no_logs(tmp_path):
    d = tokens.compute(tmp_path, transcripts_dir=tmp_path, codex_dir=tmp_path, gemini_dir=tmp_path)
    assert d["turns"] == [] and d["totals"]["total"] == 0
    assert "No tool-call logs" in tokens.render(d)


def _run(tmp_path, rows, msgs, **kw):
    logs, tr = tmp_path / "logs", tmp_path / "tr"
    logs.mkdir()
    tr.mkdir()
    _w(logs / "log_g1_s1.jsonl", rows)
    _w(tr / "sess.jsonl", msgs)
    return tokens.compute(
        logs, transcripts_dir=tr, codex_dir=tmp_path / "c", gemini_dir=tmp_path / "g", **kw
    )


def test_end_turn_tag_formats_and_last_row(tmp_path):
    rows = [
        _row(T0 + 10, 5, "get_units"),
        # closing-turn tag, 4s call (starts T0+16)
        _row(T0 + 20, 5, "end_turn", dur_ms=4000, result="Turn 5 -> 6 | Score: 1"),
        _row(T0 + 30, 6, "get_units"),
        # opening-turn tag
        _row(T0 + 40, 7, "end_turn", dur_ms=4000, result="Turn 6 -> 7 | Score: 1"),
        # a refused end_turn does not advance
        _row(T0 + 50, 7, "end_turn", result="Cannot end turn: diplomacy pending"),
        # last row of the game is an end_turn
        _row(T0 + 60, 7, "end_turn", result="Turn 7 -> 8 | Score: 1"),
    ]
    msgs = [
        _msg(T0 + 18, "a", 1),  # during the call: closing turn 5
        _msg(T0 + 21, "b", 2),  # after: turn 6
        _msg(T0 + 38, "c", 4),  # during the opening-tagged call: turn 6
        _msg(T0 + 41, "d", 8),  # after: turn 7
        _msg(T0 + 51, "e", 16),  # after the refused call: still 7
        _msg(T0 + 61, "f", 32),  # after the final end_turn: turn 8
    ]
    d = _run(tmp_path, rows, msgs)
    by = {t["turn"]: t["output"] for t in d["turns"]}
    assert by == {5: 1, 6: 2 + 4, 7: 8 + 16, 8: 32}


def test_malformed_data_is_skipped_not_fatal(tmp_path):
    rows = [
        _row(T0 + 10, 1, "get_units"),
        _row(T0 + 20, 1, "get_units", dur_ms="slow"),
        _row(T0 + 30, "abc", "get_units"),
        _row(T0 + 31, None, "get_units"),
        {"type": "tool_call", "game": "g1", "tool": "x", "ts": "bad", "turn": 1},
        _row(T0 + 40, 1, "get_units", dur_ms="500"),
    ]
    bad = _msg(T0 + 15, "m1", 5)
    bad["message"]["usage"]["input_tokens"] = "unknown"
    bad["message"]["usage"]["cache_read_input_tokens"] = -3
    neg = _msg(T0 + 16, "m2", 7)
    notime = _msg(T0 + 17, "m3", 9)
    notime["timestamp"] = "yesterday"
    logs_tr = (rows, [bad, neg, notime])
    d = _run(tmp_path, *logs_tr)
    assert d["totals"]["output"] == 5 + 7
    assert d["totals"]["input"] == 1  # m2 only; "unknown" counted as 0
    assert d["skipped"] == {
        "log_rows": 3,
        "bad_durations": 1,
        "bad_usage": 1,
        "bad_transcript_rows": 1,
    }
    assert [t["turn"] for t in d["turns"]] == [1]
    assert "Skipped malformed data" in tokens.render(d)


def test_malformed_codex_count(tmp_path):
    logs, tr, codex, gem = _setup(tmp_path)
    stamp = datetime.fromtimestamp(T0 + 12).strftime("%Y%m%d-%H%M%S")
    (codex / f"{stamp}-1-qa-gpt.log").write_text("model: m\ntokens used\n,,,\n")
    (codex / f"{stamp}-2-qa-gpt.log").write_text("model: m\ntokens used: ,,,\n")
    d = tokens.compute(logs, transcripts_dir=tr, codex_dir=codex, gemini_dir=gem)
    assert d["by_source"]["codex"]["unknown"] == 2
    assert d["skipped"]["bad_codex_counts"] == 2


def test_game_id_is_exact(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    _w(
        logs / "log_a.jsonl",
        [_row(T0 + 10, 1, "x", game="g1"), _row(T0 + 20, 2, "x", game="g10")],
    )
    d = tokens.compute(logs, game="g1", transcripts_dir=tmp_path, codex_dir=tmp_path, gemini_dir=tmp_path)
    assert [t["turn"] for t in d["turns"]] == [1]


def test_gap_boundary_and_tail(tmp_path):
    rows = [_row(T0 + 10, 1, "get_units"), _row(T0 + 5000, 2, "get_units")]
    gap = tokens.MAX_MODEL_GAP_S
    msgs = [
        _msg(T0 + 10 + gap - 1, "in", 1),
        _msg(T0 + 10 + gap, "edge", 2),
        _msg(T0 + 10 + gap + 1, "out", 4),
        # after the last row: inside the gap is play, at the gap and beyond is not
        _msg(T0 + 5000 + gap - 1, "tail_in", 8),
        _msg(T0 + 5000 + gap, "tail_edge", 16),
        _msg(T0 + 5000 + gap + 1, "tail_out", 32),
    ]
    d = _run(tmp_path, rows, msgs)
    assert d["totals"]["output"] == 1 + 8
    assert d["outside"]["output"] == 2 + 4  # in the game's dates, no active call


def test_overlapping_long_call_is_active(tmp_path):
    rows = [
        # starts T0+10, ends T0+2010 (turn 1); another call ends T0+20 (turn 2)
        _row(T0 + 2010, 1, "slow", dur_ms=2_000_000),
        _row(T0 + 20, 2, "quick"),
    ]
    d = _run(tmp_path, rows, [_msg(T0 + 1500, "a", 3)])
    assert d["totals"]["output"] == 3 and d["outside"]["n"] == 0
    assert {t["turn"]: t["output"] for t in d["turns"]}[1] == 3


def test_streaming_uses_first_timestamp_and_max_usage(tmp_path):
    rows = [
        _row(T0 + 10, 1, "get_units"),
        _row(T0 + 20, 1, "end_turn", result="Turn 1 -> 2"),
        _row(T0 + 30, 2, "get_units"),
    ]
    # first copy during turn 1; later copies (bigger usage) land after end_turn
    msgs = [_msg(T0 + 15, "m", 1), _msg(T0 + 25, "m", 99)]
    d = _run(tmp_path, rows, msgs)
    by = {t["turn"]: t["output"] for t in d["turns"]}
    assert by[1] == 99 and by[2] == 0


def test_old_transcript_files_skipped_only_beyond_slack(tmp_path):
    import os

    logs, tr, codex, gem = _setup(tmp_path)
    old, recent = tr / "old.jsonl", tr / "recent.jsonl"
    _w(old, [_msg(T0 + 12, "o", 100)])
    _w(recent, [_msg(T0 + 13, "r", 10)])
    os.utime(old, (T0 - 2 * 86400, T0 - 2 * 86400))
    os.utime(recent, (T0 - 3600, T0 - 3600))
    d = tokens.compute(logs, transcripts_dir=tr, codex_dir=codex, gemini_dir=gem)
    assert d["totals"]["output"] == 10


def test_huge_numbers_never_crash(tmp_path):
    rows = [
        _row(T0 + 10, 1, "get_units"),
        {"type": "tool_call", "game": "g1", "tool": "x", "ts": 10**309, "turn": 1},
        _row(T0 + 11, 10**309, "get_units"),
        _row(T0 + 12, 1, "get_units", dur_ms=10**309),
    ]
    huge = _msg(T0 + 15, "m", 5)
    huge["message"]["usage"]["input_tokens"] = 10**309
    d = _run(tmp_path, rows, [huge])
    assert d["totals"]["output"] == 5 and d["totals"]["input"] == 0
    assert d["skipped"]["bad_usage"] == 1
    assert d["skipped"]["log_rows"] == 2
    assert d["skipped"]["bad_durations"] == 1
    tokens.render(d)


def test_codex_count_must_be_well_formed(tmp_path):
    logs, tr, codex, gem = _setup(tmp_path)
    stamp = datetime.fromtimestamp(T0 + 12).strftime("%Y%m%d-%H%M%S")
    bodies = {
        "1": "tokens used\n12.5\n",
        "2": "tokens used\n1,,2\n",
        "3": "tokens used\n" + "9" * 4500 + "\n",
        "4": "tokens used: 1,23\n",
        "5": "tokens used\n1,234,567\n",
        "6": "tokens used\n1234567\n",
    }
    for k, body in bodies.items():
        (codex / f"{stamp}-{k}-qa-gpt.log").write_text("model: m\n" + body)
    d = tokens.compute(logs, transcripts_dir=tr, codex_dir=codex, gemini_dir=gem)
    c = d["by_source"]["codex"]
    assert c["unknown"] == 4 and d["skipped"]["bad_codex_counts"] == 4
    assert c["other"] == 1_234_567 * 2


def test_copy_without_usage_still_fixes_first_timestamp(tmp_path):
    rows = [
        _row(T0 + 10, 1, "get_units"),
        _row(T0 + 20, 1, "end_turn", result="Turn 1 -> 2"),
        _row(T0 + 30, 2, "get_units"),
    ]
    early = _msg(T0 + 15, "m", 1)
    del early["message"]["usage"]
    d = _run(tmp_path, rows, [early, _msg(T0 + 25, "m", 50)])
    by = {t["turn"]: t["output"] for t in d["turns"]}
    assert by[1] == 50 and by[2] == 0


def test_event_at_end_turn_end_goes_to_new_turn(tmp_path):
    rows = [
        _row(T0 + 10, 1, "get_units"),
        _row(T0 + 20, 1, "end_turn", dur_ms=4000, result="Turn 1 -> 2"),
    ]
    msgs = [_msg(T0 + 19.9, "a", 1), _msg(T0 + 20, "b", 2)]
    d = _run(tmp_path, rows, msgs)
    by = {t["turn"]: t["output"] for t in d["turns"]}
    assert by == {1: 1, 2: 2}


def test_all_rows_rejected_still_reports_skips(tmp_path):
    rows = [{"type": "tool_call", "game": "g1", "tool": "x", "ts": T0, "turn": "?"}]
    d = _run(tmp_path, rows, [])
    text = tokens.render(d)
    assert "No tool-call logs" in text and "log_rows 1" in text


def test_empty_game_means_not_given(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    _w(
        logs / "log_a.jsonl",
        [_row(T0 + 10, 1, "x", game="old"), _row(T0 + 20, 2, "x", game="new")],
    )
    d = tokens.compute(logs, game="", transcripts_dir=tmp_path, codex_dir=tmp_path, gemini_dir=tmp_path)
    assert d["game"] == "new" and [t["turn"] for t in d["turns"]] == [2]
