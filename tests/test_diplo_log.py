"""Detecting AI session requests that were queued and never started."""

from __future__ import annotations

from pathlib import Path

from civ_mcp import diplo_log as dl

HEADER = "Game Turn, From, To, Initiator, Type, SubType, Message\n"

# Copied from a live log: T52 is processed normally, T69 never starts.
PROCESSED = """\
52, 2, 0, -1, MAKE_DEAL, NONE, 00000000, Requesting Session (B)
52, 2, 0, 2, MAKE_DEAL, NONE, INITIAL, Adding to pending
52, 2, 0, 2, MAKE_DEAL, NONE, INITIAL, Processing Statement
52, 2, 0, 2, MAKE_DEAL, NONE, INITIAL, Processing Immediately
"""
STUCK = """\
69, 1, 0, 0, MAKE_DEAL, NONE, ACKNOWLEDGE, Processing Immediately
69, 1, 0, -1, MAKE_DEAL, NONE, 00000000, Requesting Session (B)
69, 1, 0, 1, MAKE_DEAL, NONE, INITIAL, Adding to pending
69, 0, 1, -1, MAKE_DEAL, NONE, INITIAL, Requesting Session (A)
69, 0, 1, 0, MAKE_DEAL, NONE, INITIAL, Adding to pending
"""
AI_TO_AI = """\
71, 4, 5, -1, DIPLOMATIC_KUDO, NONE, 00000000, Requesting Session (B)
71, 4, 5, -1, DIPLOMATIC_KUDO, NONE, INITIAL, Requesting session between two AIs!
"""


def test_processed_request_is_not_flagged():
    assert dl.unprocessed_requests(PROCESSED, me=0, turn=52) == []


def test_unprocessed_request_toward_us_is_flagged_for_its_turn_only():
    found = dl.unprocessed_requests(STUCK, me=0, turn=69)
    assert found == [dl.QueuedRequest(69, 1, "MAKE_DEAL")]
    assert dl.unprocessed_requests(STUCK, me=0, turn=70) == []


def test_our_own_sessions_and_ai_to_ai_rows_are_ignored():
    assert dl.unprocessed_requests(AI_TO_AI, me=0, turn=71) == []
    assert dl.unprocessed_requests(AI_TO_AI, me=4, turn=71) == []
    own = "69, 0, 1, -1, MAKE_DEAL, NONE, 00000000, Requesting Session (B)\n"
    assert dl.unprocessed_requests(own, me=0, turn=69) == []


def test_a_later_processed_statement_from_the_same_ai_clears_it():
    text = STUCK + "69, 1, 0, 1, MAKE_DEAL, NONE, INITIAL, Processing Statement\n"
    assert dl.unprocessed_requests(text, me=0, turn=69) == []


def test_garbage_lines_are_skipped():
    text = "Game Turn, From\n\nx, y\n69, a, b, c, d, e, f, g\n" + STUCK
    assert len(dl.unprocessed_requests(text, me=0, turn=69)) == 1


def test_watch_reads_only_what_was_appended_after_mark(tmp_path: Path):
    path = tmp_path / "DiplomacyManager.csv"
    path.write_text(HEADER + STUCK)
    watch = dl.DiplomacyLogWatch(path)
    watch.mark()
    assert watch.unprocessed_requests(0, 69) == []
    with open(path, "a") as fh:
        fh.write(STUCK.replace("69,", "70,"))
    assert [r.turn for r in watch.unprocessed_requests(0, 70)] == [70]


def test_watch_handles_a_recreated_log(tmp_path: Path):
    path = tmp_path / "DiplomacyManager.csv"
    path.write_text(HEADER + PROCESSED * 20)
    watch = dl.DiplomacyLogWatch(path)
    watch.mark()
    path.write_text(HEADER + STUCK)  # shorter than the marked offset
    assert watch.unprocessed_requests(0, 69) == []  # re-marked, no replay from 0
    with open(path, "a") as fh:
        fh.write(STUCK.replace("69,", "70,"))
    assert [r.turn for r in watch.unprocessed_requests(0, 70)] == [70]


def test_watch_fails_safe_when_the_log_is_missing(tmp_path: Path):
    watch = dl.DiplomacyLogWatch(tmp_path / "nope.csv")
    watch.mark()
    assert watch.unprocessed_requests(0, 69) == []


def test_find_log_path_env_override_and_platform_candidates(tmp_path: Path):
    log = tmp_path / "x.csv"
    log.write_text(HEADER)
    assert dl.find_log_path({dl.LOG_ENV: str(log)}) == log
    assert dl.find_log_path({dl.LOG_ENV: str(tmp_path / "missing.csv")}) is None

    linux = dl.candidate_log_paths("linux", tmp_path)
    assert any("compatdata" in str(p) and "289070" in str(p) for p in linux)
    assert all(p.name == dl.LOG_NAME for p in linux)
    assert "My Games" in str(dl.candidate_log_paths("win32", tmp_path)[0])
    assert "Library" in str(dl.candidate_log_paths("darwin", tmp_path)[0])

    # an existing candidate is found when nothing overrides it
    found = linux[0]
    found.parent.mkdir(parents=True)
    found.write_text(HEADER)
    assert dl.find_log_path({}, "linux", tmp_path) == found
    assert dl.find_log_path({}, "darwin", tmp_path) is None


def test_watch_remarks_instead_of_replaying_when_the_log_path_changes(tmp_path: Path, monkeypatch):
    first = tmp_path / "a.csv"
    second = tmp_path / "b.csv"
    first.write_text(HEADER)
    second.write_text(HEADER + STUCK * 3)
    monkeypatch.setenv(dl.LOG_ENV, str(first))
    watch = dl.DiplomacyLogWatch()
    watch.mark()
    monkeypatch.setenv(dl.LOG_ENV, str(second))
    assert watch.unprocessed_requests(0, 69) == []
    with open(second, "a") as fh:
        fh.write(STUCK.replace("69,", "70,"))
    assert [r.turn for r in watch.unprocessed_requests(0, 70)] == [70]


# ---------------------------------------------------------------------------
# AI replies that stay queued (T125: America's POSITIVE after a proposed deal)
# ---------------------------------------------------------------------------

# Tail of the live T125 log: the second session was answered and processed,
# the third (a proposed deal) got a POSITIVE that was never processed.
STUCK_REPLY = """\
125, 0, 4, -1, MAKE_DEAL, NONE, INITIAL, Requesting Session (A)
125, 0, 4, 0, MAKE_DEAL, NONE, INITIAL, Adding to pending
125, 0, 4, 0, MAKE_DEAL, NONE, INITIAL, Processing Statement
125, 4, 0, 0, MAKE_DEAL, NONE, ACKNOWLEDGE, Adding to pending
125, 4, 0, 0, MAKE_DEAL, NONE, ACKNOWLEDGE, Processing Statement
125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Processing Statement
125, 0, 4, -1, MAKE_DEAL, NONE, INITIAL, Requesting Session (A)
125, 0, 4, 0, MAKE_DEAL, NONE, INITIAL, Adding to pending
125, 0, 4, 0, MAKE_DEAL, NONE, INITIAL, Processing Statement
125, 4, 0, 0, MAKE_DEAL, NONE, ACKNOWLEDGE, Adding to pending
125, 4, 0, 0, MAKE_DEAL, NONE, ACKNOWLEDGE, Processing Statement
125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Adding to pending
"""


def test_a_reply_that_stays_pending_is_flagged():
    found = dl.pending_ai_statements(STUCK_REPLY, me=0, turn=125)
    assert found == [dl.PendingStatement(125, 4, "MAKE_DEAL", "POSITIVE", "POSITIVE")]


def test_a_reply_that_is_processed_later_is_not_flagged():
    text = STUCK_REPLY + "125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Processing Statement\n"
    assert dl.pending_ai_statements(text, me=0, turn=125) == []


def test_pending_replies_only_count_on_their_own_turn():
    assert dl.pending_ai_statements(STUCK_REPLY, me=0, turn=126) == []
    assert dl.pending_ai_statements(STUCK_REPLY, me=0, turn=124) == []


def test_processing_rows_without_a_pending_row_do_not_hide_a_later_pending_one():
    text = (
        "125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Processing Statement\n"
        "125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Adding to pending\n"
    )
    assert len(dl.pending_ai_statements(text, me=0, turn=125)) == 1


def test_each_pending_row_needs_its_own_processing_row():
    text = (
        "125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Adding to pending\n"
        "125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Adding to pending\n"
        "125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Processing Statement\n"
    )
    assert len(dl.pending_ai_statements(text, me=0, turn=125)) == 1


def test_our_rows_other_civs_and_ai_requests_are_not_pending_replies():
    # our own statements, a reply toward another civ, and an AI session
    # request (covered by unprocessed_requests) never count
    assert dl.pending_ai_statements(STUCK, me=0, turn=69) == []
    assert dl.pending_ai_statements(STUCK_REPLY, me=2, turn=125) == []
    assert dl.pending_ai_statements(AI_TO_AI, me=0, turn=71) == []


def test_a_different_sender_or_statement_does_not_clear_the_pending_row():
    text = (
        "125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Adding to pending\n"
        "125, 1, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Processing Statement\n"
        "125, 4, 0, 0, MAKE_DEAL, NONE, ACKNOWLEDGE, Processing Statement\n"
    )
    assert len(dl.pending_ai_statements(text, me=0, turn=125)) == 1


def test_watch_reads_pending_replies_since_mark(tmp_path: Path):
    path = tmp_path / "DiplomacyManager.csv"
    path.write_text(HEADER + STUCK_REPLY)
    watch = dl.DiplomacyLogWatch(path)
    watch.mark()
    assert watch.pending_ai_statements(0, 125) == []  # earlier rows are ignored
    with open(path, "a") as fh:
        fh.write("125, 4, 0, 0, MAKE_DEAL, POSITIVE, POSITIVE, Adding to pending\n")
    assert len(watch.pending_ai_statements(0, 125)) == 1


def _row(turn, frm, to, init, resp, msg, stmt="MAKE_DEAL", sub="POSITIVE"):
    return f"{turn}, {frm}, {to}, {init}, {stmt}, {sub}, {resp}, {msg}\n"


def test_a_processing_row_of_another_turn_does_not_clear_a_pending_row():
    text = _row(70, 4, 0, 0, "POSITIVE", "Adding to pending") + _row(
        69, 4, 0, 0, "POSITIVE", "Processing Statement"
    )
    assert [r.turn for r in dl.pending_ai_statements(text, 0, 70)] == [70]
    # and an earlier turn's pending row is not cleared by this turn's processing
    text = _row(69, 4, 0, 0, "POSITIVE", "Adding to pending") + _row(
        70, 4, 0, 0, "POSITIVE", "Processing Statement"
    )
    assert dl.pending_ai_statements(text, 0, 69) != []


def test_a_processing_row_of_another_initiator_or_receiver_does_not_clear_it():
    pending = _row(70, 4, 0, 0, "POSITIVE", "Adding to pending")
    other_initiator = _row(70, 4, 0, 4, "POSITIVE", "Processing Statement")
    other_receiver = _row(70, 4, 2, 0, "POSITIVE", "Processing Statement")
    assert len(dl.pending_ai_statements(pending + other_initiator, 0, 70)) == 1
    assert len(dl.pending_ai_statements(pending + other_receiver, 0, 70)) == 1
    assert dl.pending_ai_statements(
        pending + _row(70, 4, 0, 0, "POSITIVE", "Processing Statement"), 0, 70
    ) == []


def test_statements_the_ai_opened_toward_us_are_not_pending_replies():
    text = _row(70, 4, 0, 4, "POSITIVE", "Adding to pending")
    assert dl.pending_ai_statements(text, 0, 70) == []


def test_whole_log_scan_ignores_the_mark(tmp_path: Path):
    log = tmp_path / "DiplomacyManager.csv"
    log.write_text(_row(70, 4, 0, 0, "POSITIVE", "Adding to pending"))
    watch = dl.DiplomacyLogWatch(log)
    assert watch.ever_marked is False
    watch.mark()
    assert watch.ever_marked is True
    assert watch.pending_ai_statements(0, 70) == []
    assert len(watch.pending_ai_statements(0, 70, whole=True)) == 1
