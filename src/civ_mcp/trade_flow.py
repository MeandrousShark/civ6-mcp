"""Event-paced trade flows (test_trade / propose_trade).

Each step is its own Lua call and the next one waits for the game to have
processed the previous one, the way the deal screens work:

1. close any stale session and wait until it is gone
2. request the MAKE_DEAL session (alone in its call)
3. wait for the AI's acknowledge statement (the session is initialised)
4. build the deal and send it: EQUALIZE to test; to send, INSPECT first (the
   deal screen's own first statement to an AI), then either accept the AI's
   answer when it equals our terms or send PROPOSED as the second statement
5. wait for the AI's answer statement, then read the outcome
6. CloseSession alone, wait until the session is gone, close the view

A session is never closed while the game's log shows an AI statement of it
queued and not yet processed: that orphans the statement and hangs the AI turn.

Waiting is done on the DiplomacyStatement events recorded by the recorder in
``civ_mcp.lua.trade_deal``, never on fixed sleeps or on reading the working
deal in the same chunk that sent it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypeVar

from civ_mcp import lua as lq
from civ_mcp.diplo_log import describe_pending
from civ_mcp.lua.trade_deal import TradeEvent, TradePoll, TradeSnapshot
from civ_mcp.narrate import narrate_test_trade

if TYPE_CHECKING:
    from civ_mcp.game_state import GameState

log = logging.getLogger(__name__)

EVENT_POLL_S = 0.2
ACK_POLLS = 30
ANSWER_POLLS = 30
ENACT_QUICK_POLLS = 5
ENACT_POLLS = 20
PENDING_DEAL_POLLS = 15  # the deal screen won't send while a deal is pending
PENDING_POLLS = 50  # extra polls while the log shows an AI reply still queued
WRAP_PENDING_POLLS = 15
QUEUE_SETTLE_POLLS = 6
QUEUE_SETTLE_S = 0.4

_T = TypeVar("_T")


class TradeFlowError(Exception):
    """A step failed in a way the caller should see as ``Error: <message>``."""


def is_acknowledge(e: TradeEvent, player: int) -> bool:
    """The AI's acknowledge of our session request (initialises the session)."""
    if e.frm != player or e.statement != "MAKE_DEAL" or e.subtype != "NONE":
        return False
    if e.rtype != "?":
        return e.rtype == "ACKNOWLEDGE"
    return e.resp_raw == 0


def classify_response(
    events: list[TradeEvent], player: int, sent_raw: int, session_id: int
) -> str | None:
    """The AI's answer to the deal we sent: ACCEPTED, REJECTED, ADJUSTED, FAILED or None.

    Only statements of our own session count.
    """
    for e in events:
        if e.frm != player or e.statement != "MAKE_DEAL" or e.session_id != session_id:
            continue
        decisive_sub = e.subtype in ("AI_ACCEPT_DEAL", "AI_REFUSE_DEAL")
        if e.resp_raw != sent_raw and not decisive_sub:
            continue
        if e.act == "ACCEPTED" or e.subtype == "AI_ACCEPT_DEAL":
            return "ACCEPTED"
        if e.act in ("REJECTED", "REJECTED_PERMANENT") or e.subtype == "AI_REFUSE_DEAL":
            return "REJECTED"
        if e.act == "EQUALIZE_FAILED":
            return "FAILED"
        if e.act == "ADJUSTED":
            return "ADJUSTED"
    return None


def deal_confirmed(events: list[TradeEvent], player: int, session_id: int) -> bool:
    """The AI echoed our acceptance (HUMAN_ACCEPT_DEAL), which enacts the deal."""
    return any(
        e.frm == player
        and e.statement == "MAKE_DEAL"
        and e.subtype == "HUMAN_ACCEPT_DEAL"
        and e.session_id == session_id
        for e in events
    )


_REFUSING_ACTS = ("REJECTED", "REJECTED_PERMANENT", "EQUALIZE_FAILED")


def incoming_deal_acts(events: list[TradeEvent], player: int, session_id: int) -> list[str]:
    """The AI's deal actions (DiplomacyIncomingDeal) recorded for our session."""
    return [
        e.act
        for e in events
        if e.frm == player and e.statement == "INCOMING_DEAL" and e.session_id == session_id
    ]


def deal_event_conflicts(verdict: str, acts: list[str]) -> bool:
    """True when the incoming-deal events contradict an ACCEPTED statement.

    The events only corroborate: they never turn "no answer" into acceptance,
    and a missing event is not a conflict.
    """
    if verdict != "ACCEPTED":
        return False
    return any(a in _REFUSING_ACTS for a in acts) and "ACCEPTED" not in acts


@dataclass
class Expectation:
    """What a deal should change in our own state once enacted.

    Signed from our side: gold and gpt go down for what we give. Resources
    we give are not checked (whether an export lowers the amount is unknown);
    resources we receive must rise by at most the requested amount.
    """

    gold: int = 0
    gpt: int = 0
    favor: int = 0
    open_borders: bool = False
    resources_in: dict[str, int] = field(default_factory=dict)

    @property
    def resources(self) -> tuple[str, ...]:
        return tuple(self.resources_in)

    def checkable(self) -> bool:
        return bool(
            self.gold or self.gpt or self.favor or self.open_borders or self.resources_in
        )


def expectation(offer: list[dict], request: list[dict]) -> Expectation:
    exp = Expectation()
    for items, sign in ((offer, -1), (request, 1)):
        for item in items:
            kind = str(item["type"]).upper()
            amount = int(item.get("amount", 0) or 0)
            duration = int(item.get("duration", 0) or 0)
            if kind == "GOLD":
                if duration > 0:
                    exp.gpt += sign * amount
                else:
                    exp.gold += sign * amount
            elif kind == "FAVOR":
                exp.favor += sign * amount
            elif kind == "RESOURCE" and sign > 0:
                name = str(item["name"])
                exp.resources_in[name] = exp.resources_in.get(name, 0) + int(
                    item.get("amount", 1) or 1
                )
            elif kind == "AGREEMENT" and sign > 0 and item["subtype"] == "OPEN_BORDERS":
                exp.open_borders = True
    return exp


GOLD_TOLERANCE = 1


def state_enacted(before: TradeSnapshot, after: TradeSnapshot, exp: Expectation) -> bool:
    """True when every checkable part of the deal shows up in our state.

    Direction and size must match: giving 10 gold needs the balance to drop by
    10 (plus or minus GOLD_TOLERANCE for rounding or income, but never zero
    or the wrong sign), and a requested
    resource, favor or gold-per-turn amount must change by exactly that much.
    False when nothing is checkable.
    """
    if not exp.checkable():
        return False
    if exp.gold:
        delta = after.gold - before.gold
        if delta * exp.gold <= 0 or abs(delta - exp.gold) > GOLD_TOLERANCE:
            return False
    if exp.gpt and abs((after.gpt - before.gpt) - exp.gpt) >= 0.5:
        return False
    if exp.favor and after.favor - before.favor != exp.favor:
        return False
    if exp.open_borders and not (before.open_borders == 0 and after.open_borders == 1):
        return False
    for name, amount in exp.resources_in.items():
        if after.resources.get(name, 0) - before.resources.get(name, 0) != amount:
            return False
    return True


def accepted_terms(lines: list[str]) -> tuple[list[dict], list[dict]]:
    """The (offer, request) items of the deal we accepted, from AITEM lines."""
    offer: list[dict] = []
    request: list[dict] = []
    for line in lines:
        parts = line.split("|")
        if parts[0] != "AITEM" or len(parts) < 6:
            continue
        item: dict = {
            "type": parts[2],
            "amount": int(parts[3]) if parts[3].lstrip("-").isdigit() else 0,
            "duration": int(parts[4]) if parts[4].lstrip("-").isdigit() else 0,
        }
        if parts[2] == "RESOURCE":
            item["name"] = parts[5]
        if parts[2] == "AGREEMENT":
            item["subtype"] = parts[5]
        (offer if parts[1] == "US" else request).append(item)
    return offer, request


def _describe(item: dict) -> str:
    kind = str(item["type"]).upper()
    amount = int(item.get("amount", 0) or 0)
    duration = int(item.get("duration", 0) or 0)
    if kind == "GOLD":
        return f"{amount} gold/turn ({duration} turns)" if duration > 0 else f"{amount} gold"
    if kind == "RESOURCE":
        return f"{int(item.get('amount', 1) or 1)}x {item['name']}"
    if kind == "FAVOR":
        return f"{amount} Diplomatic Favor"
    if kind == "AGREEMENT":
        return str(item["subtype"]).replace("_", " ").title()
    if kind == "CITY":
        return "City"
    return kind.title()


def _terms(we_give: list[str], they_give: list[str]) -> str:
    if not we_give and not they_give:
        return ""
    text = "\nActual deal terms:"
    if we_give:
        text += "\n  We give: " + ", ".join(we_give)
    if they_give:
        text += "\n  They give: " + ", ".join(they_give)
    return text


def _raise_on_error(lines: list[str]) -> None:
    err = lq.first_error(lines)
    if err:
        raise TradeFlowError(err)


async def _fetch_events(gs: GameState, player: int, since: int) -> TradePoll:
    lines = await gs.conn.execute_write(lq.build_trade_events(player, since))
    poll = lq.parse_trade_events(lines)
    if poll.error:
        raise TradeFlowError(poll.error)
    if not poll.recorder:
        raise TradeFlowError(
            "the game's diplomacy event hook is not available, so trades cannot "
            "be paced safely; nothing was sent"
        )
    return poll


async def _poll_events(
    gs: GameState,
    player: int,
    since: int,
    done: Callable[[list[TradeEvent]], _T | None],
    polls: int,
) -> tuple[TradePoll, _T | None]:
    """Poll the recorded events until ``done`` returns a value, or give up.

    Gives up early once the session is gone and ``done`` still has nothing
    (after a few polls, since a fresh session takes a moment to appear). If
    the log then shows an AI statement queued and unprocessed, keeps polling
    until it is processed (its event is what ``done`` waits for) or the extra
    budget runs out.
    """
    poll = TradePoll()
    for i in range(polls):
        poll = await _fetch_events(gs, player, since)
        hit = done(poll.events)
        if hit is not None:
            return poll, hit
        if not poll.session_open and i >= 2:
            break
        await asyncio.sleep(EVENT_POLL_S)
    if await gs.pending_ai_statements():
        for _ in range(PENDING_POLLS):
            # Look at the log first: an event that lands as it clears is read below.
            still_pending = bool(await gs.pending_ai_statements())
            poll = await _fetch_events(gs, player, since)
            hit = done(poll.events)
            if hit is not None:
                return poll, hit
            if not still_pending:
                break
            await asyncio.sleep(EVENT_POLL_S)
    return poll, None


class ForeignSessionError(TradeFlowError):
    """An AI-started session was open before we began; nothing was touched."""


@dataclass
class _Flow:
    session_id: int | None = None
    skip_cleanup: bool = False


async def _open_session(gs: GameState, player: int, flow: _Flow) -> str:
    """Steps 1 to 3. Returns the civ name; flow.session_id is our acknowledged session."""
    # Checked before arming (which forgets earlier log rows) and before the
    # prepare step (which closes a stale session of ours).
    stuck = await gs.pending_ai_statements()
    if stuck:
        raise ForeignSessionError(
            "an AI reply from an earlier trade call is still queued unprocessed "
            f"({describe_pending(stuck)}); nothing was touched, because closing "
            "its session would orphan the reply and hang the AI turn. Give the "
            "game a moment, answer it in the diplomacy screen, or reload the "
            "last autosave"
        )
    lines = await gs.conn.execute_write(lq.build_trade_prepare(player))
    if any(line.startswith("ERR:AI_SESSION") for line in lines):
        raise ForeignSessionError(lq.first_error(lines))
    _raise_on_error(lines)
    name = ""
    seq = 0
    gen = ""
    recorder = False
    for line in lines:
        parts = line.split("|")
        if parts[0] == "CIV" and len(parts) >= 3:
            name = parts[2]
        elif parts[0] == "REC":
            recorder = parts[1:2] == ["1"]
        elif parts[0] == "GEN" and len(parts) > 1:
            gen = parts[1]
        elif parts[0] == "SEQ" and len(parts) > 1:
            seq = int(parts[1])
    if not recorder:
        raise TradeFlowError(
            "the game's diplomacy event hook is not available, so trades cannot "
            "be paced safely; nothing was sent"
        )
    # Rows the game logs from here on may be evidence about this trade.
    gs.arm_diplomacy_watch(gen)
    if not await gs._wait_session_closed(player, own_only=True):
        raise TradeFlowError("an earlier diplomacy session with that player would not close")

    lines = await gs.conn.execute_write(lq.build_trade_request_session(player))
    _raise_on_error(lines)
    _poll, ack = await _poll_events(
        gs,
        player,
        seq,
        lambda evs: next((e for e in evs if is_acknowledge(e, player)), None),
        ACK_POLLS,
    )
    if ack is None:
        raise TradeFlowError(
            "the game did not acknowledge the trade session in time; nothing was sent"
        )
    flow.session_id = ack.session_id
    return name


async def _stuck_warning(gs: GameState, player: int, stuck: list) -> str:
    """Warning for a queued AI reply: the session and deal are left as they are."""
    log.error("AI statement still pending; trade session left open: %s", stuck)
    diag = ""
    try:
        for line in await gs.conn.execute_write(lq.build_trade_diag(player)):
            if line.startswith("DIAG|"):
                diag = f" Game state: {line[5:]}."
    except Exception:
        log.debug("Trade diag failed", exc_info=True)
    return (
        f"\nWARNING: the AI's reply ({describe_pending(stuck)}) is still queued "
        f"unprocessed in the game. The session with player {player} was left open "
        "on purpose, because closing it would orphan the reply and hang the AI "
        "turn. The deal was not enacted. end_turn will refuse until the reply "
        "clears: wait a moment, answer it in the diplomacy screen, or reload the "
        f"last autosave.{diag}"
    )


async def _await_no_pending(gs: GameState) -> list:
    """The AI statements still queued after a short wait ([] when none)."""
    pending = await gs.pending_ai_statements()
    for _ in range(WRAP_PENDING_POLLS):
        if not pending:
            break
        await asyncio.sleep(EVENT_POLL_S)
        pending = await gs.pending_ai_statements()
    return pending


async def _wrap_up(
    gs: GameState, player: int, close_view: bool, session_id: int | None
) -> str:
    """Step 6: CloseSession alone, wait for it, clear the deal, close the view.

    Only a session we started is closed, and not while an AI statement of it
    is still queued unprocessed. Returns warning text to append to the result
    ('' when all is clean).
    """
    warning = ""
    stuck = await _await_no_pending(gs)
    if stuck:
        return await _stuck_warning(gs, player, stuck)
    # Looked at again immediately before the close: a reply that arrived
    # since would be orphaned by it.
    stuck = await gs.pending_ai_statements()
    if stuck:
        return await _stuck_warning(gs, player, stuck)
    try:
        lines = await gs.conn.execute_write(lq.build_close_own_session(player, session_id))
        if any(line.startswith("NOT_OWN_SESSION|") for line in lines):
            log.warning("Session with player %d is not ours; left open", player)
    except Exception:
        log.warning("Trade session close call failed", exc_info=True)
    failure = await gs._finish_trade_session(
        player, close_view=close_view, session_id=session_id
    )
    if failure:
        warning += failure
    risk = await gs.diplomacy_queue_risk()
    if risk is not None:
        warning += f"\nWARNING: {risk.text}"
    return warning


async def test_trade(
    gs: GameState, player: int, offer: list[dict], request: list[dict]
) -> str:
    result = ""
    ok = False
    flow = _Flow()
    try:
        result = await _test(gs, player, offer, request, flow)
        ok = True
    except ForeignSessionError as e:
        flow.skip_cleanup = True
        return f"Error: {e}"
    except TradeFlowError as e:
        result = f"Error: {e}"
    finally:
        warning = (
            ""
            if flow.skip_cleanup
            else await _wrap_up(gs, player, close_view=ok, session_id=flow.session_id)
        )
    return result + warning


_GIFT_NOTE = (
    "UNCLEAR - the AI answered EQUALIZE_FAILED. For a one-way gift that means it "
    "would take the gift as offered or has nothing to give back, and the game "
    "cannot tell which"
)


async def _test(
    gs: GameState, player: int, offer: list[dict], request: list[dict], flow: _Flow
) -> str:
    await _open_session(gs, player, flow)
    session_id = flow.session_id
    assert session_id is not None
    sent_lines = await gs.conn.execute_write(
        lq.build_test_trade(player, offer, request, session_id)
    )
    _raise_on_error(sent_lines)
    sent = lq.parse_sent(sent_lines)
    if sent is None:
        raise TradeFlowError("the trade probe was not sent")
    sent_raw, sent_seq = sent
    _poll, verdict = await _poll_events(
        gs,
        player,
        sent_seq,
        lambda evs: classify_response(evs, player, sent_raw, session_id),
        ANSWER_POLLS,
    )
    if verdict is None:
        raise TradeFlowError("the AI did not answer the trade probe in time")
    gift = bool(offer) and not request
    if verdict == "REJECTED" or (verdict == "FAILED" and not gift):
        tail = ["AI_COUNTER", "REJECTED"]
    elif verdict == "FAILED":
        tail = ["AI_COUNTER", f"NOTE|{_GIFT_NOTE}"]
    else:
        tail = await gs.conn.execute_write(lq.build_trade_counter(player))
        _raise_on_error(tail)
        if not any(line.startswith("ITEM|") for line in tail):
            if verdict == "ACCEPTED":
                note = (
                    "ACCEPTABLE - the AI accepted the deal as proposed "
                    "(it returned no counter terms)"
                )
            else:
                note = (
                    "UNCLEAR - the AI answered with an adjustment but returned no "
                    "terms; probe again before sending"
                )
            tail = ["AI_COUNTER", f"NOTE|{note}"]
    return narrate_test_trade(lq.parse_test_trade_response(sent_lines + tail))


async def propose_trade(
    gs: GameState, player: int, offer: list[dict], request: list[dict]
) -> str:
    result = ""
    ok = False
    flow = _Flow()
    try:
        result = await _propose(gs, player, offer, request, flow)
        ok = True
    except ForeignSessionError as e:
        flow.skip_cleanup = True
        return f"Error: {e}"
    except TradeFlowError as e:
        result = f"Error: {e}"
    finally:
        warning = (
            ""
            if flow.skip_cleanup
            else await _wrap_up(gs, player, close_view=ok, session_id=flow.session_id)
        )
    return result + warning


async def _wait_enacted(
    gs: GameState,
    player: int,
    since: int,
    session_id: int,
    before: TradeSnapshot | None,
    exp: Expectation,
    polls: int,
) -> bool:
    """Poll for evidence the deal was enacted: AI echo event or our state moved."""
    for _ in range(polls):
        lines = await gs.conn.execute_write(lq.build_trade_events(player, since))
        if deal_confirmed(lq.parse_trade_events(lines).events, player, session_id):
            return True
        if before is not None and exp.checkable():
            after = lq.parse_trade_snapshot(
                await gs.conn.execute_write(
                    lq.build_trade_snapshot(player, list(exp.resources))
                )
            )
            if after is not None and state_enacted(before, after, exp):
                return True
        await asyncio.sleep(EVENT_POLL_S)
    return False


async def _send_step(
    gs: GameState, build: Callable[[], str], what: str
) -> list[str]:
    """Run a send or accept chunk, waiting while the game has a deal pending.

    The deal screen hides Propose/Accept while DealManager.HasPendingDeal is
    true (DiplomacyDealView.lua IsAutoPropose, UpdateDealStatus), so the chunk
    reports PENDING_DEAL without touching anything and is retried a few
    times, then refused.
    """
    for _ in range(PENDING_DEAL_POLLS):
        lines = await gs.conn.execute_write(build())
        _raise_on_error(lines)
        if "PENDING_DEAL" not in lines:
            return lines
        await asyncio.sleep(EVENT_POLL_S)
    raise TradeFlowError(
        f"the game still reports a pending deal with that player (HasPendingDeal), "
        f"as the deal screen does before it will send; {what} was not sent"
    )


def _counter_result(name: str, lines: list[str]) -> str:
    we_give = [line.split("|", 1)[1] for line in lines if line.startswith("WEGIVE|")]
    they_give = [line.split("|", 1)[1] for line in lines if line.startswith("THEYGIVE|")]
    terms = _terms(we_give, they_give)
    if not terms:
        return (
            f"COUNTER|{name} answered with an adjusted deal, but its terms could not "
            "be read from the game; nothing was accepted. Check the deal screen "
            "before sending anything again."
        )
    return (
        f"COUNTER|{name} did not accept the proposal as made and countered; nothing "
        f"was accepted.{terms}\nSend the trade again with these terms to take it."
    )


async def _accept_answer(
    gs: GameState,
    player: int,
    session_id: int,
    name: str,
    before: TradeSnapshot | None,
    built: list[str],
    accept: bool = True,
) -> str | None:
    """Accept the AI's answer (the deal screen's Accept) only if it is our deal.

    ``built`` are the exact term keys of the deal this call proposed. The
    chunk refuses (TERMS_DIFFER) unless the incoming deal matches them item
    for item, durations included, and the game's AreWorkingDealsEqual agrees;
    that is reported as a COUNTER and nothing is accepted. ``accept=False``
    (an ADJUSTED answer, always a counter) only reads the terms. None is
    returned when the AI left no incoming deal at all.
    """
    accept_lines = await _send_step(
        gs,
        lambda: lq.build_trade_accept(
            player, session_id, built, check_pending=True, accept=accept
        ),
        "the acceptance",
    )
    if any(line.startswith("INCOMING_READ_ERROR|") for line in accept_lines):
        raise TradeFlowError(
            "the AI's answer could not be read from the game; nothing was accepted "
            "or proposed. " + next(l for l in accept_lines if l.startswith("INCOMING_READ_ERROR|"))
        )
    if any(line.startswith("ERR:") for line in accept_lines):
        raise TradeFlowError(
            next(l for l in accept_lines if l.startswith("ERR:")) + "; nothing was accepted"
        )
    if any(line.startswith("SESSION_CHANGED|") for line in accept_lines):
        raise TradeFlowError(
            "the session we opened was replaced by another one before we could "
            "accept; nothing was accepted and the new session was left alone"
        )
    if any(line.startswith("TERMS_DIFFER|") for line in accept_lines):
        return _counter_result(name, accept_lines)
    if any(line == "NO_INCOMING" for line in accept_lines):
        # The only reply that means "nothing to accept". An ADJUSTED answer with
        # nothing readable is still a counter, never an error or a proposal.
        return None if accept else _counter_result(name, [])
    if not any(line.startswith("ACCEPT_SENT|") for line in accept_lines):
        # Empty output (a timed-out read) or anything unrecognized: the state is
        # unknown, so nothing further is proposed or accepted.
        raise TradeFlowError(
            "the game's reply to the acceptance step was empty or not recognized "
            f"({accept_lines[:3]!r}); nothing was accepted or proposed"
        )
    we_give = [line.split("|", 1)[1] for line in accept_lines if line.startswith("WEGIVE|")]
    they_give = [line.split("|", 1)[1] for line in accept_lines if line.startswith("THEYGIVE|")]
    accept_seq = int(
        next(line.split("|")[1] for line in accept_lines if line.startswith("ACCEPT_SENT|"))
    )
    # Verify against the terms we actually accepted, from a baseline taken
    # just before accepting.
    accepted_exp = expectation(*accepted_terms(accept_lines))
    accept_before = lq.parse_trade_snapshot(accept_lines) or before
    if await _wait_enacted(
        gs, player, accept_seq, session_id, accept_before, accepted_exp, ENACT_POLLS
    ):
        return f"ACCEPTED|Trade accepted with {name}{_terms(we_give, they_give)}"
    return (
        f"PROPOSED|Trade accepted by {name} but enactment was not confirmed in time"
        f"{_terms(we_give, they_give)}\nCheck gold, resources and open borders before relying on it."
    )


async def _send_built(
    gs: GameState,
    build: Callable[[], str],
    shape: list[str],
) -> tuple[list[str], list[str]]:
    """Send a deal chunk; returns (reply lines, the exact keys of the deal built).

    The chunk checks the deal it built against ``shape`` before sending and
    sends nothing on a mismatch.
    """
    lines = await _send_step(gs, build, "the proposal")
    if any(line == "BUILT_MISMATCH" for line in lines):
        raise TradeFlowError(
            "the deal the game built does not match the request "
            f"(built {lq.parse_terms(lines)}, wanted {shape}); nothing was sent"
        )
    built = lq.parse_terms(lines)
    if not built:
        raise TradeFlowError("the game did not report the deal it built; nothing was accepted")
    return lines, built


async def _propose(
    gs: GameState, player: int, offer: list[dict], request: list[dict], flow: _Flow
) -> str:
    shape = lq.term_keys(offer, request)
    if shape is None:
        flow.skip_cleanup = True
        raise TradeFlowError(
            "send mode can only verify the terms of gold, gold per turn, resources, "
            "favor and Open Borders; this deal has other items, so nothing was sent"
        )
    name = await _open_session(gs, player, flow)
    session_id = flow.session_id
    assert session_id is not None
    exp = expectation(offer, request)

    # Statement 1: INSPECT, as the deal screen auto-proposes to an AI. Only an
    # answer that is processed (its event recorded) lets us go on.
    lines, built = await _send_built(
        gs, lambda: lq.build_inspect_trade(player, offer, request, session_id, True, shape), shape
    )
    sent = lq.parse_sent(lines)
    if sent is None:
        raise TradeFlowError("the proposal was not sent")
    sent_raw, sent_seq = sent
    before = lq.parse_trade_snapshot(lines)
    poll, verdict = await _poll_events(
        gs,
        player,
        sent_seq,
        lambda evs: classify_response(evs, player, sent_raw, session_id),
        ANSWER_POLLS,
    )
    acts = incoming_deal_acts(poll.events, player, session_id)
    if verdict is None:
        extra = f" (the game's incoming-deal event said {acts[-1]})" if acts else ""
        raise TradeFlowError(
            f"{name} did not answer the inspection of the proposal in time{extra}; "
            "nothing was proposed or accepted"
        )
    if verdict in ("REJECTED", "FAILED"):
        # The deal screen offers no Propose or Accept after a refusal (its Accept
        # shows only for ACCEPTED, PROPOSED or ADJUSTED), so nothing more is sent.
        return f"REJECTED|Trade rejected with {name}"
    if deal_event_conflicts(verdict, acts):
        raise TradeFlowError(
            f"{name}'s answer contradicts the game's incoming-deal event ({acts[-1]}); "
            "nothing was proposed or accepted"
        )
    # ACCEPTED or ADJUSTED: the deal screen shows Accept; we use it only for
    # exactly the deal we built. Anything else is a counter and is reported.
    done = await _accept_answer(
        gs, player, session_id, name, before, built, accept=verdict != "ADJUSTED"
    )
    if done is not None:
        return done
    # Accepted with nothing incoming to accept: propose it as the second
    # statement (the AI may enact our own terms itself).

    # Statement 2: PROPOSED.
    lines, built = await _send_built(
        gs,
        lambda: lq.build_propose_trade(player, offer, request, session_id, True, shape),
        shape,
    )
    sent = lq.parse_sent(lines)
    if sent is None:
        raise TradeFlowError("the proposal was not sent")
    sent_raw, sent_seq = sent
    before = lq.parse_trade_snapshot(lines) or before
    poll, verdict = await _poll_events(
        gs,
        player,
        sent_seq,
        lambda evs: classify_response(evs, player, sent_raw, session_id),
        ANSWER_POLLS,
    )
    if verdict in ("REJECTED", "FAILED"):
        return f"REJECTED|Trade rejected with {name}"

    own_terms = _terms([_describe(i) for i in offer], [_describe(i) for i in request])
    # An AI that agrees to the original terms may enact the deal itself,
    # leaving nothing to accept.
    if verdict != "ADJUSTED" and await _wait_enacted(
        gs, player, sent_seq, session_id, before, exp, ENACT_QUICK_POLLS
    ):
        return f"ACCEPTED|Trade accepted with {name}{own_terms}"
    if verdict is None:
        acts = incoming_deal_acts(poll.events, player, session_id)
        extra = f" (the game's incoming-deal event said {acts[-1]})" if acts else ""
        raise TradeFlowError(
            f"{name} did not answer the proposal in time{extra}; the trade was not confirmed"
        )
    result = await _accept_answer(
        gs, player, session_id, name, before, built, accept=verdict != "ADJUSTED"
    )
    if result is None:
        return (
            f"PROPOSED|Trade proposed to {name} and answered {verdict}, but it could "
            "not be confirmed as enacted; check gold, resources and diplomacy"
        )
    return result
