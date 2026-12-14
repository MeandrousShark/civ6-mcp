"""Send mode follows the deal screen: INSPECT first, accept or PROPOSED second.

Live T125: a PROPOSED sent with nothing before it got an AI reply that stayed
pending. The deal screen (DiplomacyDealView.lua ProposeWorkingDeal(true),
OnProposeOrAcceptDeal) sends INSPECT first, waits for the processed answer,
and accepts when it can, sending PROPOSED only as its own Propose action.
"""

from __future__ import annotations

import asyncio

import pytest
from test_trade_deal_lua import _calls, _rt
from test_trade_pending_reply import PENDING_ROW, PendingConn, _csv, _gs as _pgs
from trade_fakes import INSPECT, PROPOSED, TradeConn, deal_event, response_event

import civ_mcp.lua as lq
from civ_mcp import trade_flow as tf
from civ_mcp.game_state import GameState
from civ_mcp.lua.trade_deal import TradeEvent

GOLD_10 = [{"type": "GOLD", "amount": 10}]
WINE = {"type": "RESOURCE", "name": "RESOURCE_WINE", "amount": 1}


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def fast(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def _gs(conn):
    return GameState(conn)  # type: ignore[arg-type]


def _accepted_on_inspect() -> list[str]:
    return [response_event("ACCEPTED", "AI_ACCEPT_DEAL", INSPECT)]


# ---------------------------------------------------------------------------
# Flow
# ---------------------------------------------------------------------------


def test_inspect_answer_that_matches_our_terms_is_accepted_without_a_proposal():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, [WINE]))
    assert out.startswith("ACCEPTED|Trade accepted with Egypt"), out
    assert conn.sends == ["inspect"]  # no bare PROPOSED
    assert conn.steps.index("events") < conn.steps.index("accept")
    assert conn.steps[-1] == "close"
    accept = next(w for w in conn.writes if 'print("ACCEPT_SENT|"' in w)
    # conditional on this call's terms, and only while no deal is pending
    assert "THEM|RESOURCE|1|RESOURCE_WINE|30" in accept and "US|GOLD|10||0" in accept
    assert 'print("PENDING_DEAL")' in accept


def test_inspect_answer_with_other_terms_is_reported_as_a_counter_not_accepted():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    conn.terms_differ = True
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, [WINE]))
    assert out.startswith("COUNTER|"), out
    assert "We give: 7 gold" in out and "Send the trade again" in out
    assert conn.sends == ["inspect"]  # no PROPOSED after a counter
    assert "accept" not in conn.steps and conn.accepted is False


def test_no_incoming_deal_after_an_inspect_accept_also_falls_back_to_proposed():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    conn.incoming = False
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("REJECTED|")
    assert conn.sends == ["inspect", "propose"] and "accept" not in conn.steps


def test_a_refused_inspection_is_reported_and_nothing_more_is_sent():
    conn = TradeConn()
    conn.inspect_response = [response_event("REJECTED", "AI_REFUSE_DEAL", INSPECT)]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out == "REJECTED|Trade rejected with Egypt"
    assert conn.sends == ["inspect"] and "accept" not in conn.steps


def test_an_unanswered_inspection_sends_nothing_further():
    conn = TradeConn()
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "did not answer the inspection" in out
    assert conn.sends == ["inspect"] and "accept" not in conn.steps


def test_an_adjusted_inspect_answer_is_a_counter_not_accepted():
    conn = TradeConn()
    conn.inspect_response = [response_event("ADJUSTED", "NONE", INSPECT)]
    conn.terms_differ = True
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, [WINE]))
    assert out.startswith("COUNTER|")
    assert conn.sends == ["inspect"] and "accept" not in conn.steps


def test_items_we_cannot_key_are_refused_before_anything_is_sent():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    city = [{"type": "CITY", "city_id": 5}]
    out = asyncio.run(_gs(conn).propose_trade(3, city, GOLD_10))
    assert out.startswith("Error:") and "can only verify" in out
    assert conn.sends == [] and "accept" not in conn.steps


def test_a_deal_event_that_refuses_stops_the_flow_instead_of_accepting():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect() + [deal_event("REJECTED")]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "contradicts" in out
    assert conn.sends == ["inspect"] and "accept" not in conn.steps


def test_no_path_accepts_without_the_built_terms():
    # Every accept chunk the flow can send carries a TERMS_DIFFER guard.
    for inspect_resp, prop_resp in (
        (_accepted_on_inspect(), []),
        ([response_event("ADJUSTED", "NONE", INSPECT)], []),
    ):
        conn = TradeConn()
        conn.inspect_response = inspect_resp
        conn.incoming = False
        conn.response = [response_event("ADJUSTED", "NONE", PROPOSED)]
        asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
        accepts = [w for w in conn.writes if 'print("ACCEPT_SENT|"' in w]
        assert all("TERMS_DIFFER" in w and "AreWorkingDealsEqual" in w for w in accepts)


def test_a_stale_incoming_deal_after_proposed_is_a_counter_not_accepted():
    # INSPECT accepted but left nothing incoming; PROPOSED is sent, and the
    # AI's ADJUSTED answer comes with an incoming deal that is not ours.
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    conn.response = [response_event("ADJUSTED", "NONE", PROPOSED)]
    state = {"n": 0}
    orig = conn.execute_write

    async def execute_write(lua):
        if 'print("ACCEPT_SENT|"' in lua:
            state["n"] += 1
            if state["n"] == 1:
                return ["NO_INCOMING"]
            conn.accepted = False
            return ["WEGIVE|9 gold", "TERMS_DIFFER|US|GOLD|9||0"]
        return await orig(lua)

    conn.execute_write = execute_write  # type: ignore[method-assign]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("COUNTER|") and conn.sends == ["inspect", "propose"]


def test_a_deal_event_alone_never_accepts():
    conn = TradeConn()
    conn.inspect_response = [deal_event("ACCEPTED")]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "incoming-deal event said ACCEPTED" in out
    assert conn.sends == ["inspect"] and "accept" not in conn.steps


def test_a_pending_deal_is_waited_for_then_sent():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    conn.pending_deal_polls = 3
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("ACCEPTED|") and conn.sends == ["inspect"]


def test_a_deal_that_stays_pending_is_refused_and_says_so():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    conn.pending_deal_polls = 99
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "pending deal" in out and "was not sent" in out
    assert conn.sends == [] and "accept" not in conn.steps


def test_a_stuck_accept_chunk_pending_deal_refuses_the_acceptance():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()

    real = conn.execute_write

    async def write(lua, timeout=5.0):
        if 'print("ACCEPT_SENT|"' in lua:
            return ["PENDING_DEAL"]
        return await real(lua, timeout)

    conn.execute_write = write  # type: ignore[method-assign]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "the acceptance was not sent" in out
    assert not conn.accepted


# ---------------------------------------------------------------------------
# The pending-reply guard still protects the new first statement
# ---------------------------------------------------------------------------


def test_an_inspect_answer_that_arrives_pending_is_pumped_then_accepted(tmp_path):
    csv = _csv(tmp_path)
    conn = PendingConn(csv, release_after_events=40)
    conn.inspect_response = []
    conn.release_response = None
    seen = {"n": 0}

    real = conn.execute_write

    async def write(lua, timeout=5.0):
        out = await real(lua, timeout)
        if 'print("EVT|"' in lua and conn.released and conn.last_action == INSPECT:
            seen["n"] += 1
            out = list(out) + _accepted_on_inspect()
        return out

    conn.execute_write = write  # type: ignore[method-assign]
    out = asyncio.run(_pgs(conn, csv).propose_trade(3, GOLD_10, []))
    assert out.startswith("ACCEPTED|"), out
    assert conn.event_polls > 40 and conn.sends == ["inspect"]
    assert "WARNING" not in out


def test_a_stuck_inspect_reply_never_leads_to_a_proposal_or_a_close(tmp_path):
    csv = _csv(tmp_path)
    conn = PendingConn(csv)
    out = asyncio.run(_pgs(conn, csv).propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "left open on purpose" in out
    assert conn.sends == ["inspect"]
    assert "close" not in conn.steps and conn.clears == 0
    assert PENDING_ROW.strip() in csv.read_text()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_term_keys_cover_gold_resources_favor_and_open_borders_with_durations():
    keys = lq.term_keys(
        [{"type": "GOLD", "amount": 10, "duration": 30}, {"type": "FAVOR", "amount": 4}],
        [
            WINE,
            {"type": "AGREEMENT", "subtype": "OPEN_BORDERS"},
            {"type": "AGREEMENT", "subtype": "OPEN_BORDERS", "duration": 20},
            {"type": "GOLD", "amount": 5},
        ],
    )
    assert keys == sorted(
        [
            "US|GOLD|10||30",
            "US|FAVOR|4||0",
            "THEM|RESOURCE|1|RESOURCE_WINE|30",
            "THEM|AGREEMENT|0|OPEN_BORDERS|*",
            "THEM|AGREEMENT|0|OPEN_BORDERS|20",
            "THEM|GOLD|5||0",
        ]
    )
    assert lq.term_keys([{"type": "CITY", "city_id": 1}], []) is None
    assert lq.term_keys([{"type": "AGREEMENT", "subtype": "JOINT_WAR"}], []) is None


def test_keys_match_is_a_multiset_match_with_wildcard_durations():
    assert lq.keys_match(["A|1", "B|*"], ["B|35", "A|1"])
    assert not lq.keys_match(["A|1", "B|*"], ["B|35"])
    assert lq.keys_match(["US|GOLD|10||30"], ["US|GOLD|10||30"])
    assert not lq.keys_match(["US|GOLD|10||30"], ["US|GOLD|10||10"])
    assert lq.keys_match(["THEM|AGREEMENT|0|OPEN_BORDERS|*"], ["THEM|AGREEMENT|0|OPEN_BORDERS|10"])
    assert not lq.keys_match(["US|GOLD|10||30"], ["US|GOLD|10||30", "US|GOLD|10||30"])


def _ev(**kw) -> TradeEvent:
    base = dict(
        seq=1, frm=3, to=0, session_id=9, statement="INCOMING_DEAL", subtype="NONE",
        act_raw=2, act="ACCEPTED", resp_raw=-1, resp="?", rtype="?",
    )
    base.update(kw)
    return TradeEvent(**base)


def test_incoming_deal_events_are_filtered_by_player_and_session():
    evs = [_ev(), _ev(session_id=4, act="REJECTED"), _ev(frm=5, act="REJECTED"),
           _ev(statement="MAKE_DEAL", act="REJECTED")]
    assert tf.incoming_deal_acts(evs, 3, 9) == ["ACCEPTED"]


def test_only_a_refusal_without_an_acceptance_contradicts_an_accept():
    assert tf.deal_event_conflicts("ACCEPTED", ["REJECTED"])
    assert tf.deal_event_conflicts("ACCEPTED", ["EQUALIZE_FAILED"])
    assert not tf.deal_event_conflicts("ACCEPTED", [])
    assert not tf.deal_event_conflicts("ACCEPTED", ["ACCEPTED"])
    assert not tf.deal_event_conflicts("ACCEPTED", ["REJECTED", "ACCEPTED"])
    assert not tf.deal_event_conflicts("ADJUSTED", ["REJECTED"])


# ---------------------------------------------------------------------------
# Lua builders (lupa)
# ---------------------------------------------------------------------------

DEAL_HANDLER_ENV = """
DEALHANDLERS = {}
Events.DiplomacyIncomingDeal = {
    Add = function(h) DEALHANDLERS[#DEALHANDLERS + 1] = h end,
    Remove = function(h) end,
}
"""


def test_recorder_records_incoming_deal_actions_with_the_open_session():
    lua, lines = _rt(session=9)
    lua.execute(DEAL_HANDLER_ENV)
    lua.execute(lq.build_trade_prepare(3))
    assert lua.eval("#DEALHANDLERS") == 1
    lua.eval("DEALHANDLERS[1]")(3, 0, 2)  # AI -> us, DealProposalAction.ACCEPTED
    lua.eval("DEALHANDLERS[1]")(5, 6, 2)  # not ours
    lines.clear()
    lua.execute(lq.build_trade_events(3, 0))
    poll = lq.parse_trade_events(lines)
    assert poll.recorder
    assert [(e.statement, e.act, e.session_id, e.frm) for e in poll.events] == [
        ("INCOMING_DEAL", "ACCEPTED", 9, 3)
    ]


def test_recorder_without_the_incoming_deal_event_still_installs():
    lua, lines = _rt(session=9)
    lua.execute(lq.build_trade_prepare(3))
    assert "REC|1" in lines


def test_inspect_chunk_sends_inspect_once_and_waits_while_a_deal_is_pending():
    lua, lines = _rt(session=9)
    lua.execute(lq.build_inspect_trade(3, GOLD_10, [], session_id=9))
    assert [c for c in _calls(lua) if c.startswith("Send")] == ["Send|6"]
    assert any(line.startswith("SENT|6|") for line in lines)

    lua, lines = _rt(session=9)
    lua.execute("DealManager.HasPendingDeal = function() return true end")
    lua.execute(lq.build_inspect_trade(3, GOLD_10, [], session_id=9))
    assert "PENDING_DEAL" in lines
    assert not any(c.startswith(("Send", "Clear")) for c in _calls(lua))
    # test mode is unchanged by the guard
    lua, lines = _rt(session=9)
    lua.execute("DealManager.HasPendingDeal = function() return true end")
    lua.execute(lq.build_test_trade(3, GOLD_10, [], session_id=9))
    assert any(line.startswith("SENT|") for line in lines)


INCOMING = (
    "{{GetFromPlayerID = function() return 0 end, GetType = function() return 1 end,"
    " GetSubType = function() return 0 end, GetAmount = function() return 10 end,"
    " GetDuration = function() return 0 end},"
    "{GetFromPlayerID = function() return 3 end, GetType = function() return 4 end,"
    " GetSubType = function() return 0 end, GetAmount = function() return 5 end,"
    " GetDuration = function() return 0 end}}"
)
FAVOR_5 = [{"type": "FAVOR", "amount": 5}]


def test_conditional_accept_sends_only_when_the_incoming_terms_match():
    lua, lines = _rt(session=9, incoming=INCOMING)
    keys = lq.term_keys(GOLD_10, FAVOR_5)
    lua.execute(lq.build_trade_accept(3, 9, keys))
    assert any(line.startswith("ACCEPT_SENT|") for line in lines)
    assert [c for c in _calls(lua) if c.startswith("Send")] == ["Send|2"]


@pytest.mark.parametrize(
    "offer,request_",
    [
        ([{"type": "GOLD", "amount": 9}], FAVOR_5),  # other amount
        (GOLD_10, [{"type": "FAVOR", "amount": 6}]),
        (GOLD_10, []),  # an extra incoming item
        (GOLD_10, FAVOR_5 + FAVOR_5),  # a missing incoming item
        (FAVOR_5, GOLD_10),  # same items, other side
    ],
)
def test_conditional_accept_refuses_other_terms(offer, request_):
    lua, lines = _rt(session=9, incoming=INCOMING)
    lua.execute(lq.build_trade_accept(3, 9, lq.term_keys(offer, request_)))
    assert any(line.startswith("TERMS_DIFFER|") for line in lines)
    assert not any(c.startswith("Send") for c in _calls(lua))


def test_accept_waits_while_a_deal_is_pending_and_never_runs_without_built_terms():
    keys = lq.term_keys(GOLD_10, FAVOR_5)
    lua, lines = _rt(session=9, incoming=INCOMING)
    lua.execute("DealManager.HasPendingDeal = function() return true end")
    lua.execute(lq.build_trade_accept(3, 9, keys, check_pending=True))
    assert "PENDING_DEAL" in lines
    assert not any(c.startswith("Send") for c in _calls(lua))

    # no expected terms: the builder fails closed, even with an incoming deal
    lua, lines = _rt(session=9, incoming=INCOMING)
    lua.execute(lq.build_trade_accept(3, 9))
    assert any(l.startswith("ERR:NO_EXPECTED_TERMS") for l in lines)
    assert not any(c.startswith("Send") for c in _calls(lua))


def test_a_read_failure_of_the_incoming_deal_is_not_no_incoming():
    keys = lq.term_keys(GOLD_10, [])
    lua, lines = _rt(session=9, incoming=INCOMING)
    lua.execute(
        "local orig = DealManager.GetWorkingDeal "
        "DealManager.GetWorkingDeal = function(dir, ...) "
        "if dir == DealDirection.INCOMING then error('boom') end return orig(dir, ...) end"
    )
    lua.execute(lq.build_trade_accept(3, 9, keys))
    assert any(l.startswith("INCOMING_READ_ERROR|") for l in lines)
    assert "NO_INCOMING" not in lines
    assert not any(c.startswith("Send") for c in _calls(lua))


def test_accept_false_reads_the_terms_and_never_sends_even_when_they_match():
    lua, lines = _rt(session=9, incoming=INCOMING)
    lua.execute(lq.build_trade_accept(3, 9, lq.term_keys(GOLD_10, FAVOR_5), accept=False))
    assert "WEGIVE|10 gold" in lines
    assert any(l.startswith("TERMS_DIFFER|") for l in lines)
    assert not any(c.startswith("Send") for c in _calls(lua))


def test_an_incoming_read_failure_stops_the_flow_without_proposing():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    orig = conn.execute_write

    async def execute_write(lua):
        if 'print("ACCEPT_SENT|"' in lua:
            return ["INCOMING_READ_ERROR|boom"]
        return await orig(lua)

    conn.execute_write = execute_write  # type: ignore[method-assign]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "could not be read" in out
    assert conn.sends == ["inspect"]  # no PROPOSED


def test_an_adjusted_answer_is_a_counter_even_when_its_terms_match():
    conn = TradeConn()
    conn.inspect_response = [response_event("ADJUSTED", "NONE", INSPECT)]
    conn.terms_differ = False  # the incoming deal equals what we built
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("COUNTER|"), out
    assert "accept" not in conn.steps and conn.accepted is False
    assert conn.sends == ["inspect"]


def test_an_adjusted_answer_after_proposed_is_also_never_accepted():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    conn.response = [response_event("ADJUSTED", "NONE", PROPOSED)]
    state = {"n": 0}
    orig = conn.execute_write

    async def execute_write(lua):
        if 'print("ACCEPT_SENT|"' in lua:
            state["n"] += 1
            if state["n"] == 1:
                return ["NO_INCOMING"]
        return await orig(lua)

    conn.execute_write = execute_write  # type: ignore[method-assign]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("COUNTER|"), out
    assert conn.accepted is False and "accept" not in conn.steps


# ---------------------------------------------------------------------------
# Duration-aware terms (QA finding 2)
# ---------------------------------------------------------------------------


def _incoming_gold(amount: int, duration: int) -> str:
    return (
        "{{GetFromPlayerID = function() return 0 end, GetType = function() return 1 end,"
        " GetSubType = function() return 0 end,"
        f" GetAmount = function() return {amount} end,"
        f" GetDuration = function() return {duration} end}}}}"
    )


def test_a_30_turn_gpt_answer_is_not_accepted_for_a_10_turn_proposal():
    gpt_10 = [{"type": "GOLD", "amount": 10, "duration": 10}]
    lua, lines = _rt(session=9, incoming=_incoming_gold(10, 30))
    lua.execute(lq.build_trade_accept(3, 9, lq.term_keys(gpt_10, []), check_pending=True))
    assert any(line.startswith("TERMS_DIFFER|") for line in lines)
    assert not any(c.startswith("Send") for c in _calls(lua))
    # the same duration is accepted
    lua, lines = _rt(session=9, incoming=_incoming_gold(10, 10))
    lua.execute(lq.build_trade_accept(3, 9, lq.term_keys(gpt_10, []), check_pending=True))
    assert [c for c in _calls(lua) if c.startswith("Send")] == ["Send|2"]


def test_the_games_own_deal_equality_check_must_agree_before_accepting():
    lua, lines = _rt(session=9, incoming=INCOMING, not_equal="true")
    lua.execute(lq.build_trade_accept(3, 9, lq.term_keys(GOLD_10, FAVOR_5)))
    assert any(line.startswith("TERMS_DIFFER|") for line in lines)
    assert not any(c.startswith("Send") for c in _calls(lua))


def test_the_send_chunk_prints_the_built_terms_and_sends_nothing_on_a_mismatch():
    shape = lq.term_keys(GOLD_10, [])
    lua, lines = _rt(session=9)
    lua.execute(lq.build_inspect_trade(3, GOLD_10, [], session_id=9, expected=shape))
    assert "TERMS|US|GOLD|10||0" in lines and any(l.startswith("SENT|") for l in lines)
    assert lq.parse_terms(lines) == ["US|GOLD|10||0"]

    lua, lines = _rt(session=9)
    wrong = lq.term_keys([{"type": "GOLD", "amount": 10, "duration": 30}], [])
    lua.execute(lq.build_inspect_trade(3, GOLD_10, [], session_id=9, expected=wrong))
    assert "BUILT_MISMATCH" in lines
    assert not any(c.startswith("Send") for c in _calls(lua))


OB_ITEM = [{"type": "AGREEMENT", "subtype": "OPEN_BORDERS"}]


def test_an_open_borders_item_without_a_duration_accepts_whatever_the_game_set():
    shape = lq.term_keys([], OB_ITEM)
    lua, lines = _rt(session=9, row_turns=10)
    lua.execute(lq.build_inspect_trade(3, [], OB_ITEM, session_id=9, expected=shape))
    assert "BUILT_MISMATCH" not in lines and any(l.startswith("SENT|") for l in lines)


def test_a_built_deal_with_a_different_resource_duration_is_not_sent():
    shape = lq.term_keys([], [WINE])  # expects the default 30 turns
    lua, lines = _rt(session=9, possible="{}")
    lua.execute(
        lq.build_inspect_trade(3, [], [dict(WINE, duration=10)], session_id=9, expected=shape)
    )
    assert "TERMS|THEM|RESOURCE|1|RESOURCE_WINE|10" in lines
    assert "BUILT_MISMATCH" in lines
    assert not any(c.startswith("Send") for c in _calls(lua))


# ---------------------------------------------------------------------------
# Unknown reads and ADJUSTED with nothing readable (QA round 3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reply", [[], ["NO_SESSION"], ["garbage"]])
def test_an_empty_or_unrecognized_accept_reply_never_leads_to_proposed(reply):
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    orig = conn.execute_write

    async def execute_write(lua):
        if 'print("ACCEPT_SENT|"' in lua:
            return reply
        return await orig(lua)

    conn.execute_write = execute_write  # type: ignore[method-assign]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("Error:") and "empty or not recognized" in out
    assert conn.sends == ["inspect"]  # no PROPOSED


def test_an_explicit_no_incoming_still_allows_the_proposed_fallback():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    conn.incoming = False
    conn.response = [response_event("REJECTED", "AI_REFUSE_DEAL", PROPOSED)]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("REJECTED|") and conn.sends == ["inspect", "propose"]


def test_adjusted_with_no_incoming_terms_is_a_counter_on_the_inspect_path():
    conn = TradeConn()
    conn.inspect_response = [response_event("ADJUSTED", "NONE", INSPECT)]
    conn.incoming = False
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("COUNTER|"), out
    assert "could not be read" in out and "Check the deal screen" in out
    assert "Send the trade again" not in out
    assert conn.sends == ["inspect"] and "accept" not in conn.steps


def test_adjusted_with_no_incoming_terms_is_a_counter_after_proposed():
    conn = TradeConn()
    conn.inspect_response = _accepted_on_inspect()
    conn.incoming = False
    conn.response = [response_event("ADJUSTED", "NONE", PROPOSED)]
    out = asyncio.run(_gs(conn).propose_trade(3, GOLD_10, []))
    assert out.startswith("COUNTER|") and "could not be read" in out
    assert "Send the trade again" not in out
    assert conn.sends == ["inspect", "propose"] and "accept" not in conn.steps
