"""The event-paced trade flow: order of steps, waiting, and outcome classification."""

from __future__ import annotations

import asyncio

import pytest
from trade_fakes import EQUALIZE, PROPOSED, TradeConn, echo_event, response_event

from civ_mcp import trade_flow as tf
from civ_mcp.diplo_log import DiplomacyLogWatch
from civ_mcp.game_state import GameState
from civ_mcp.lua.trade_deal import TradeEvent, TradeSnapshot

GOLD_10 = {"type": "GOLD", "amount": 10}
GOLD_10_RES = [GOLD_10]
WINE = {"type": "RESOURCE", "name": "RESOURCE_WINE", "amount": 1}


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def _gs(conn):
    return GameState(conn)  # type: ignore[arg-type]


def _event(**kw) -> TradeEvent:
    base = dict(
        seq=1, frm=3, to=0, session_id=9, statement="MAKE_DEAL", subtype="NONE",
        act_raw=-1, act="?", resp_raw=0, resp="PENDING", rtype="ACKNOWLEDGE",
    )
    base.update(kw)
    return TradeEvent(**base)


# ---------------------------------------------------------------------------
# Step order
# ---------------------------------------------------------------------------


def test_steps_run_in_order_and_close_comes_last(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("ADJUSTED")]
    out = asyncio.run(_gs(conn).test_trade(3, GOLD_10_RES, [WINE]))
    steps = [s for s in conn.steps if s != "events"]
    assert steps == ["prepare", "request", "test", "counter", "close"]
    # the deal is only sent after the acknowledge was seen
    assert conn.steps.index("events") < conn.steps.index("test")
    assert "Trade test with Egypt" in out


def test_request_is_alone_in_its_call_and_close_is_alone():
    from civ_mcp import lua as lq

    request = lq.build_trade_request_session(3)
    assert request.count("RequestSession") == 1
    assert "SendWorkingDeal" not in request and "CloseSession" not in request
    assert "RequestSession" not in lq.build_test_trade(3, GOLD_10_RES, [])
    assert "CloseSession(sid)" not in lq.build_propose_trade(3, GOLD_10_RES, [])


def test_nothing_is_sent_without_the_acknowledge(no_sleep):
    conn = TradeConn()
    conn.ack = False
    out = asyncio.run(_gs(conn).test_trade(3, GOLD_10_RES, []))
    assert out.startswith("Error: the game did not acknowledge")
    assert "test" not in conn.steps and "propose" not in conn.steps
    assert conn.steps[-1] == "close"


def test_missing_event_hook_sends_nothing(no_sleep):
    conn = TradeConn()
    conn.recorder = False
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out.startswith("Error:") and "event hook" in out
    assert "request" not in conn.steps


def test_stale_session_is_closed_and_waited_for_before_requesting(no_sleep):
    conn = TradeConn()
    conn.stale = True
    conn.open_polls_before_send = 2
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    session_checks = [
        i for i, w in enumerate(conn.writes) if "SESSION_OPEN|" in w and "SESSION_CLOSED" in w
    ]
    request_at = next(i for i, w in enumerate(conn.writes) if 'print("REQUESTED")' in w)
    assert len([i for i in session_checks if i < request_at]) == 3
    assert conn.steps.index("request") > conn.steps.index("prepare")
    assert "propose" in conn.steps


def test_stale_session_that_never_closes_blocks_the_request(no_sleep):
    conn = TradeConn()
    conn.open_polls_before_send = 99
    out = asyncio.run(_gs(conn).test_trade(3, GOLD_10_RES, []))
    assert "would not close" in out
    assert "request" not in conn.steps


# ---------------------------------------------------------------------------
# test_trade outcomes
# ---------------------------------------------------------------------------


def test_equalize_failed_on_a_request_reports_rejected_without_reading_incoming(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("EQUALIZE_FAILED")]
    out = asyncio.run(_gs(conn).test_trade(3, GOLD_10_RES, [WINE]))
    assert "REJECTED" in out
    assert "counter" not in conn.steps


def test_equalize_failed_on_a_gift_is_not_called_a_rejection(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("EQUALIZE_FAILED")]
    out = asyncio.run(_gs(conn).test_trade(3, GOLD_10_RES, []))
    assert "will not trade at all" not in out
    assert "UNCLEAR" in out and "as offered" in out


def test_accepted_probe_with_no_counter_terms_is_acceptable_not_rejected(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("ACCEPTED")]
    conn.counter_items = False
    out = asyncio.run(_gs(conn).test_trade(3, GOLD_10_RES, [WINE]))
    assert "will not trade at all" not in out
    assert "ACCEPTABLE" in out


def test_adjusted_probe_with_no_terms_is_unclear_not_rejected(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("ADJUSTED")]
    conn.counter_items = False
    out = asyncio.run(_gs(conn).test_trade(3, GOLD_10_RES, [WINE]))
    assert "will not trade at all" not in out
    assert "UNCLEAR" in out


def test_an_answer_from_another_session_does_not_decide_the_trade(no_sleep):
    conn = TradeConn()
    stray = response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED).replace("|0|9|", "|0|77|")
    conn.response = [stray]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out.startswith("Error:") and "did not answer" in out


def test_a_foreign_session_at_prepare_is_refused_and_not_closed(no_sleep):
    conn = TradeConn()
    conn.error_on = {"prepare": "ERR:AI_SESSION|An open session with this player was not started by us"}
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out.startswith("Error: AI_SESSION")
    assert "request" not in conn.steps


def test_unanswered_probe_is_an_error_not_a_rejection(no_sleep):
    conn = TradeConn()
    out = asyncio.run(_gs(conn).test_trade(3, GOLD_10_RES, []))
    assert out.startswith("Error: the AI did not answer")


def test_error_line_from_the_guard_is_returned_as_error(no_sleep):
    conn = TradeConn()
    conn.error_on = {"prepare": "ERR:NOT_MET|Have not met player 3"}
    out = asyncio.run(_gs(conn).test_trade(3, GOLD_10_RES, []))
    assert out.startswith("Error: NOT_MET: Have not met player 3")
    assert conn.state_calls == 0


# ---------------------------------------------------------------------------
# propose_trade outcomes
# ---------------------------------------------------------------------------


def test_accepted_by_the_ai_then_enacted_by_our_acceptance(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("ACCEPTED", "AI_ACCEPT_DEAL", PROPOSED)]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, [WINE]))
    assert out.startswith("ACCEPTED|Trade accepted with Egypt")
    assert "We give: 10 gold" in out and "They give: 1x Wine" in out
    assert "accept" in conn.steps and conn.steps[-1] == "close"


def test_ai_that_enacts_by_itself_is_not_reported_rejected(no_sleep):
    # INCOMING is empty; only our gold moved (500 -> 490).
    conn = TradeConn()
    conn.response = [response_event("ACCEPTED", "AI_ACCEPT_DEAL", PROPOSED)]
    conn.incoming = False
    conn.after_snapshot = ["SNAP|490|30.0|45|0"]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out.startswith("ACCEPTED|Trade accepted with Egypt")
    assert "accept" not in conn.steps
    assert "We give: 10 gold" in out


def test_acceptance_without_incoming_or_evidence_is_not_claimed(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("ACCEPTED", "AI_ACCEPT_DEAL", PROPOSED)]
    conn.incoming = False
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out.startswith("PROPOSED|")
    assert "could not be confirmed" in out


def test_accept_sent_but_no_confirmation_is_flagged(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("ACCEPTED", "AI_ACCEPT_DEAL", PROPOSED)]
    conn.echo = False
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out.startswith("PROPOSED|") and "not confirmed" in out


def test_rejection_is_reported_and_nothing_is_accepted(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out == "REJECTED|Trade rejected with Egypt"
    assert "accept" not in conn.steps


def test_no_answer_and_no_evidence_is_an_error(no_sleep):
    conn = TradeConn()
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out.startswith("Error:") and "did not answer" in out


# ---------------------------------------------------------------------------
# Safety check after every trade call
# ---------------------------------------------------------------------------


def test_trade_result_carries_the_queued_session_warning(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    conn.queue_reply = ["DQ|0|70|1|0"]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert "WARNING: an AI diplomacy request is queued" in out
    assert "reload the last autosave" in out


def test_queued_check_ignores_a_queue_behind_an_open_session(no_sleep):
    conn = TradeConn()
    conn.queue_reply = ["DQ|0|70|1|1|g1"]
    assert asyncio.run(_gs(conn).diplomacy_queue_risk()) is None


def test_queued_check_gives_a_queue_time_to_clear(no_sleep):
    conn = TradeConn()
    conn.queue_replies = [["DQ|0|70|1|0|g1"], ["DQ|0|70|0|0|g1"]]
    assert asyncio.run(_gs(conn).diplomacy_queue_risk()) is None


def test_engine_queue_flag_blocks(no_sleep):
    conn = TradeConn()
    conn.queue_reply = ["DQ|0|70|1|0|g1"]
    risk = asyncio.run(_gs(conn).diplomacy_queue_risk())
    assert risk is not None and risk.blocking
    assert "HasQueuedSession is true" in risk.text
    assert "reload the last autosave" in risk.text


def _stuck_log(tmp_path):
    csv = tmp_path / "DiplomacyManager.csv"
    csv.write_text("Game Turn, From, To, Initiator, Type, SubType, Message\n")
    return csv


def _append_stuck(csv, turn=70):
    with open(csv, "a") as fh:
        fh.write(f"{turn}, 1, 0, -1, MAKE_DEAL, NONE, 00000000, Requesting Session (B)\n")
        fh.write(f"{turn}, 1, 0, 1, MAKE_DEAL, NONE, INITIAL, Adding to pending\n")


def _armed_gs(conn, csv):
    gs = _gs(conn)
    gs._diplo_log = DiplomacyLogWatch(csv)
    gs.arm_diplomacy_watch("g1")
    return gs


def test_csv_row_alone_warns_but_never_blocks_when_the_engine_says_no(tmp_path, no_sleep):
    csv = _stuck_log(tmp_path)
    conn = TradeConn()
    gs = _armed_gs(conn, csv)
    assert asyncio.run(gs.diplomacy_queue_risk()) is None
    _append_stuck(csv)
    risk = asyncio.run(gs.diplomacy_queue_risk())
    assert risk is not None and not risk.blocking
    assert "unprocessed MAKE_DEAL request from player 1" in risk.text


def test_csv_row_never_blocks_even_when_the_engine_flag_is_unavailable(tmp_path, no_sleep):
    csv = _stuck_log(tmp_path)
    conn = TradeConn()
    conn.queue_reply = ["DQ|0|70|?|0|g1"]
    gs = _armed_gs(conn, csv)
    _append_stuck(csv)
    risk = asyncio.run(gs.diplomacy_queue_risk())
    assert risk is not None and not risk.blocking
    from civ_mcp.end_turn import _end_turn_gate

    assert asyncio.run(_end_turn_gate(gs)) is None


def test_truncated_log_is_remarked_not_replayed(tmp_path, no_sleep):
    csv = _stuck_log(tmp_path)
    conn = TradeConn()
    conn.queue_reply = ["DQ|0|70|?|0|g1"]
    gs = _armed_gs(conn, csv)
    _append_stuck(csv)
    csv.write_text("Game Turn, From, To, Initiator, Type, SubType, Message\n")  # rotated
    risk = asyncio.run(gs.diplomacy_queue_risk())
    assert risk is None


def test_stale_csv_rows_are_ignored_after_a_reload_or_without_arming(tmp_path, no_sleep):
    csv = _stuck_log(tmp_path)
    conn = TradeConn()
    conn.queue_reply = ["DQ|0|70|?|0|g1"]
    gs = _armed_gs(conn, csv)
    _append_stuck(csv)
    gs.disarm_diplomacy_watch()  # load_game_save / menu load / restart
    assert asyncio.run(gs.diplomacy_queue_risk()) is None
    # a rebuilt Lua state (any load path) carries a different generation
    gs = _armed_gs(conn, csv)
    _append_stuck(csv)
    conn.queue_reply = ["DQ|0|70|?|0|g2"]
    assert asyncio.run(gs.diplomacy_queue_risk()) is None
    conn.queue_reply = ["DQ|0|70|?|0|"]
    assert asyncio.run(gs.diplomacy_queue_risk()) is None
    # rows of an earlier turn never count
    gs = _armed_gs(conn, csv)
    _append_stuck(csv, turn=69)
    conn.queue_reply = ["DQ|0|70|?|0|g1"]
    assert asyncio.run(gs.diplomacy_queue_risk()) is None


def test_queued_check_can_be_switched_off(monkeypatch, no_sleep):
    monkeypatch.setenv("CIV_MCP_SKIP_DIPLOMACY_QUEUE_CHECK", "1")
    conn = TradeConn()
    conn.queue_reply = ["DQ|0|70|1|0|g1"]
    assert asyncio.run(_gs(conn).diplomacy_queue_risk()) is None


def test_queued_check_never_raises(no_sleep):
    class Boom(TradeConn):
        async def execute_write(self, lua, timeout=5.0):
            raise ConnectionError("down")

    assert asyncio.run(_gs(Boom()).diplomacy_queue_risk()) is None


# ---------------------------------------------------------------------------
# end_turn gate (behavioral)
# ---------------------------------------------------------------------------


def test_end_turn_gate_refuses_on_the_engine_queue_flag(no_sleep):
    from civ_mcp.end_turn import _end_turn_gate

    conn = TradeConn()
    conn.queue_reply = ["DQ|0|70|1|0|g1"]
    out = asyncio.run(_end_turn_gate(_gs(conn)))
    assert out is not None and out.startswith("Cannot end turn: an AI diplomacy request is queued")
    assert "preflight" not in conn.gate_steps


def test_end_turn_gate_passes_when_nothing_is_queued(no_sleep):
    from civ_mcp.end_turn import _end_turn_gate

    conn = TradeConn()
    assert asyncio.run(_end_turn_gate(_gs(conn))) is None
    assert conn.gate_steps == ["queue", "preflight"]


def test_end_turn_gate_does_not_refuse_on_stale_csv_after_a_same_turn_reload(tmp_path, no_sleep):
    from civ_mcp.end_turn import _end_turn_gate

    csv = _stuck_log(tmp_path)
    conn = TradeConn()
    conn.queue_reply = ["DQ|0|70|0|0|g1"]
    gs = _armed_gs(conn, csv)
    _append_stuck(csv)  # the stuck request from before the reload, same turn
    # still armed and engine says no queue: warn, do not refuse
    assert asyncio.run(_end_turn_gate(gs)) is None
    gs.disarm_diplomacy_watch()
    conn.queue_reply = ["DQ|0|70|?|0|g1"]
    assert asyncio.run(_end_turn_gate(gs)) is None


def test_end_turn_gate_reruns_preflight_after_the_queue_poll(no_sleep):
    from civ_mcp.end_turn import _end_turn_gate

    conn = TradeConn()
    # the queue is seen first, then it opens as a session while we poll
    conn.queue_replies = [["DQ|0|70|1|0|g1"], ["DQ|0|70|0|1|g1"]]
    conn.preflight_replies = [["ENDTURN_BLOCKED|a diplomacy session with Egypt is open"]] * 2
    out = asyncio.run(_end_turn_gate(_gs(conn)))
    assert out is not None and "session with Egypt is open" in out
    assert conn.gate_steps.index("queue") < conn.gate_steps.index("preflight")


def test_end_turn_gate_queue_promotion_lets_the_turn_end(no_sleep):
    from civ_mcp.end_turn import _end_turn_gate

    conn = TradeConn()
    conn.queue_replies = [["DQ|0|70|1|0|g1"], ["DQ|0|70|0|0|g1"]]
    assert asyncio.run(_end_turn_gate(_gs(conn))) is None


def test_gate_is_called_by_end_turn_after_the_session_sweep():
    import inspect

    from civ_mcp import end_turn

    src = inspect.getsource(end_turn.execute_end_turn)
    assert src.index("_close_diplomacy_before_end_turn(gs)") < src.index("_end_turn_gate(gs)")
    assert src.index("_end_turn_gate(gs)") < src.index("execute_write(lua)")


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_acknowledge_needs_the_ai_ack_not_its_greeting():
    assert tf.is_acknowledge(_event(), 3)
    assert not tf.is_acknowledge(_event(frm=0, to=3), 3)
    assert not tf.is_acknowledge(_event(subtype="POSITIVE", rtype="POSITIVE"), 3)
    assert tf.is_acknowledge(_event(rtype="?", resp_raw=0), 3)
    assert not tf.is_acknowledge(_event(rtype="?", resp_raw=5), 3)


def test_classify_response():
    c = lambda evs, sent: tf.classify_response(evs, 3, sent, 9)  # noqa: E731
    assert c([], EQUALIZE) is None
    assert c([_event(act="ADJUSTED", resp_raw=EQUALIZE, rtype="POSITIVE")], EQUALIZE) == "ADJUSTED"
    assert c([_event(act="EQUALIZE_FAILED", resp_raw=EQUALIZE)], EQUALIZE) == "FAILED"
    # an answer to some other action is ignored unless it is an explicit accept/refuse
    assert c([_event(act="ADJUSTED", resp_raw=99)], EQUALIZE) is None
    assert c([_event(subtype="AI_ACCEPT_DEAL", resp_raw=99)], PROPOSED) == "ACCEPTED"
    assert c([_event(subtype="AI_REFUSE_DEAL", resp_raw=99)], PROPOSED) == "REJECTED"
    assert c([_event(frm=0, to=3, act="ACCEPTED", resp_raw=PROPOSED)], PROPOSED) is None
    # another session's answer never decides ours
    other = _event(subtype="AI_REFUSE_DEAL", session_id=4)
    assert c([other], PROPOSED) is None


def test_deal_confirmed_needs_the_ai_echo_of_our_session():
    echo = _event(subtype="HUMAN_ACCEPT_DEAL")
    assert tf.deal_confirmed([echo], 3, 9)
    assert not tf.deal_confirmed([echo], 3, 10)
    assert not tf.deal_confirmed([_event(frm=0, to=3, subtype="HUMAN_ACCEPT_DEAL")], 3, 9)
    assert not tf.deal_confirmed([_event(subtype="AI_ACCEPT_DEAL")], 3, 9)


def _snap(gold=500, gpt=30.0, favor=45, ob=0, wine=0):
    return TradeSnapshot(gold, gpt, favor, ob, {"RESOURCE_WINE": wine})


def test_expectation_is_signed_from_our_side():
    exp = tf.expectation(
        [GOLD_10, {"type": "GOLD", "amount": 4, "duration": 30}, {**WINE, "name": "RESOURCE_TEA"}],
        [WINE, {"type": "AGREEMENT", "subtype": "OPEN_BORDERS"}, {"type": "FAVOR", "amount": 5}],
    )
    assert (exp.gold, exp.gpt, exp.favor, exp.open_borders) == (-10, -4, 5, True)
    assert exp.resources_in == {"RESOURCE_WINE": 1}
    assert not tf.Expectation().checkable()


def test_state_evidence_needs_the_right_direction_and_size():
    give10 = tf.expectation([GOLD_10], [])
    assert tf.state_enacted(_snap(), _snap(gold=490), give10)
    assert not tf.state_enacted(_snap(), _snap(), give10)
    # income raised the balance by 1: a change, but not our deal
    assert not tf.state_enacted(_snap(), _snap(gold=501), give10)
    assert not tf.state_enacted(_snap(), _snap(gold=495), give10)

    get_wine = tf.expectation([], [WINE])
    assert tf.state_enacted(_snap(), _snap(wine=1), get_wine)
    assert not tf.state_enacted(_snap(wine=2), _snap(wine=1), get_wine)
    assert not tf.state_enacted(_snap(), _snap(wine=3), get_wine)

    gpt = tf.expectation([{"type": "GOLD", "amount": 4, "duration": 30}], [])
    assert tf.state_enacted(_snap(), _snap(gpt=26.0), gpt)
    assert not tf.state_enacted(_snap(), _snap(gpt=34.0), gpt)

    ob = tf.expectation([], [{"type": "AGREEMENT", "subtype": "OPEN_BORDERS"}])
    assert tf.state_enacted(_snap(), _snap(ob=1), ob)
    assert not tf.state_enacted(_snap(ob=1), _snap(ob=0), ob)

    favor = tf.expectation([], [{"type": "FAVOR", "amount": 5}])
    assert tf.state_enacted(_snap(), _snap(favor=50), favor)
    assert not tf.state_enacted(_snap(), _snap(favor=40), favor)


def test_every_checkable_part_must_show_up():
    both = tf.expectation([GOLD_10], [WINE])
    assert not tf.state_enacted(_snap(), _snap(gold=490), both)
    assert tf.state_enacted(_snap(), _snap(gold=490, wine=1), both)
    assert not tf.state_enacted(_snap(), _snap(), tf.expectation([], []))


def test_income_alone_does_not_confirm_a_proposal(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("ACCEPTED", "AI_ACCEPT_DEAL", PROPOSED)]
    conn.incoming = False
    conn.after_snapshot = ["SNAP|501|30.0|45|0"]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out.startswith("PROPOSED|")


# ---------------------------------------------------------------------------
# Enactment magnitude, adjusted terms, ownership, cleanup wording
# ---------------------------------------------------------------------------

IRON = {"type": "RESOURCE", "name": "RESOURCE_IRON", "amount": 10}


def test_a_one_unit_resource_delta_does_not_confirm_a_request_for_ten():
    exp = tf.expectation([], [IRON])
    before = TradeSnapshot(500, 30.0, 45, 0, {"RESOURCE_IRON": 0})
    assert not tf.state_enacted(before, TradeSnapshot(500, 30.0, 45, 0, {"RESOURCE_IRON": 1}), exp)
    assert tf.state_enacted(before, TradeSnapshot(500, 30.0, 45, 0, {"RESOURCE_IRON": 10}), exp)
    favor = tf.expectation([], [{"type": "FAVOR", "amount": 10}])
    assert not tf.state_enacted(_snap(), _snap(favor=46), favor)


def test_accepted_terms_are_read_from_the_accept_reply():
    offer, request = tf.accepted_terms(
        [
            "AITEM|US|GOLD|7|0|",
            "AITEM|THEM|RESOURCE|2|30|RESOURCE_WINE",
            "AITEM|THEM|AGREEMENT|0|30|OPEN_BORDERS",
            "WEGIVE|7 gold",
        ]
    )
    assert offer == [{"type": "GOLD", "amount": 7, "duration": 0}]
    assert request[0]["name"] == "RESOURCE_WINE" and request[1]["subtype"] == "OPEN_BORDERS"


ADJUSTED_ACCEPT = [
    "WEGIVE|7 gold",
    "THEYGIVE|1x Wine",
    "AITEM|US|GOLD|7|0|",
    "AITEM|THEM|RESOURCE|1|30|RESOURCE_WINE",
    "SNAP|500|30.0|45|0",
    "SNAPRES|RESOURCE_WINE|0",
    "ACCEPT_SENT|4",
]


def _adjusted_conn(after):
    conn = TradeConn()
    conn.response = [response_event("ADJUSTED", "NONE", PROPOSED)]
    conn.terms_differ = True  # the AI's counter is not the deal we proposed
    conn.counter_lines = ["WEGIVE|7 gold", "THEYGIVE|1x Wine"]
    conn.echo = False
    conn.after_snapshot = after
    return conn


def test_a_counter_is_reported_with_its_terms_and_never_accepted(no_sleep):
    conn = _adjusted_conn(["SNAP|493|30.0|45|0", "SNAPRES|RESOURCE_WINE|1"])
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, [WINE]))
    assert out.startswith("COUNTER|"), out
    assert "We give: 7 gold" in out and "They give: 1x Wine" in out
    assert "Send the trade again with these terms" in out
    assert not conn.accepted and "accept" not in conn.steps


def test_a_counter_is_not_accepted_even_when_our_gold_would_move_to_match(no_sleep):
    conn = _adjusted_conn(["SNAP|490|30.0|45|0", "SNAPRES|RESOURCE_WINE|1"])
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, [WINE]))
    assert out.startswith("COUNTER|") and not conn.accepted


def test_accept_is_refused_when_the_session_was_replaced(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("ADJUSTED", "NONE", PROPOSED)]
    conn.accept_reply = ["SESSION_CHANGED|77"]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, [WINE]))
    assert out.startswith("Error:") and "replaced" in out
    assert not conn.accepted or conn.accept_reply == ["SESSION_CHANGED|77"]


def test_send_step_error_for_a_replaced_session_is_reported(no_sleep):
    conn = TradeConn()
    conn.error_on = {"propose": "ERR:SESSION_CHANGED|The session we opened was replaced"}
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert out.startswith("Error: SESSION_CHANGED")


def test_wrap_up_leaves_a_replacing_ai_session_alone(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    conn.open_polls_after_send = 99
    conn.open_reply = "SESSION_OPEN|77|AI"
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert "started by player 3 replaced ours" in out
    assert conn.clears == 0
    assert conn.state_calls == 0  # the diplomacy view was not closed


def test_clear_failure_is_retried_inline_and_then_worded_truthfully(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    conn.clear_replies = [["TRADE_CLEANED|CLEAR_FAILED"], ["TRADE_CLEANED|CLOSED"]]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert "WARNING" not in out and conn.clears == 2

    conn = TradeConn()
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    conn.clear_reply = ["TRADE_CLEANED|CLEAR_FAILED"]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert conn.clears == 3
    assert "could not be cleared" in out and "Nothing retries" in out
    assert "end_turn will try again" not in out


def test_every_restart_in_server_disarms_the_watch_around_it():
    import pathlib

    lines = pathlib.Path(tf.__file__).with_name("server.py").read_text().splitlines()
    calls = [i for i, l in enumerate(lines) if "game_launcher.restart_and_load(" in l]
    assert len(calls) >= 4
    for i in calls:
        assert any("disarm_diplomacy_watch" in l for l in lines[max(0, i - 3) : i]), i
        assert any("disarm_diplomacy_watch" in l for l in lines[i + 1 : i + 4]), i


def test_gold_evidence_needs_the_right_sign_and_a_nonzero_change():
    one = tf.expectation([{"type": "GOLD", "amount": 1}], [])
    assert not tf.state_enacted(_snap(), _snap(), one)
    assert not tf.state_enacted(_snap(), _snap(gold=501), one)
    assert tf.state_enacted(_snap(), _snap(gold=499), one)
    ten = tf.expectation([GOLD_10], [])
    assert not tf.state_enacted(_snap(), _snap(), ten)
    assert not tf.state_enacted(_snap(), _snap(gold=511), ten)


def test_reclose_never_goes_through_an_unchecked_close(no_sleep):
    conn = TradeConn()
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    conn.open_polls_after_send = 8  # a lost CloseSession, so a reclose happens
    asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    closes = [w for w in conn.writes if "OK:SESSION_CLOSED" in w and "CloseSession" in w]
    assert closes
    assert all("GetSessionInfo" in w and "NOT_OWN_SESSION" in w for w in closes)


def test_clear_call_exceptions_are_retried_and_worded_truthfully(no_sleep):
    class FlakyClear(TradeConn):
        fails = 2

        async def execute_write(self, lua, timeout=5.0):
            if "TRADE_CLEANED" in lua and self.fails > 0:
                self.fails -= 1
                self.clears += 1
                raise ConnectionError("blip")
            return await super().execute_write(lua, timeout)

    conn = FlakyClear()
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert "WARNING" not in out and conn.clears == 3

    conn = FlakyClear()
    conn.fails = 99
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10_RES, []))
    assert "could not be cleared" in out and "Nothing retries" in out
    assert "end_turn will try again" not in out
