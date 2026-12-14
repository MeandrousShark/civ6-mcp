"""A scripted fake game connection for the event-paced trade flow.

It answers each step's Lua (picked by a marker in the chunk) the way the
game would, so GameState.test_trade / propose_trade can run end to end.
"""

from __future__ import annotations

import re

EQUALIZE = 7
PROPOSED = 2
ACCEPTED_RAW = 3
INSPECT = 6


def ack_event(player: int = 3, seq: int = 2) -> str:
    return f"EVT|{seq}|{player}|0|9|MAKE_DEAL|NONE|-1|?|0|PENDING|ACKNOWLEDGE"


def response_event(
    act: str, sub: str = "NONE", responding: int = EQUALIZE, player: int = 3, seq: int = 3
) -> str:
    return f"EVT|{seq}|{player}|0|9|MAKE_DEAL|{sub}|1|{act}|{responding}|?|POSITIVE"


def deal_event(act: str = "ACCEPTED", player: int = 3, seq: int = 4, sid: int = 9) -> str:
    """The recorder's INCOMING_DEAL pseudo statement (DiplomacyIncomingDeal)."""
    return f"EVT|{seq}|{player}|0|{sid}|INCOMING_DEAL|NONE|2|{act}|-1|?|?"


def echo_event(player: int = 3, seq: int = 6) -> str:
    return f"EVT|{seq}|{player}|0|9|MAKE_DEAL|HUMAN_ACCEPT_DEAL|-1|?|-1|?|POSITIVE"


class TradeConn:
    """Fake connection; the knobs are plain attributes set by each test."""

    def __init__(self) -> None:
        self.lua_states = {149: "DiplomacyActionView"}
        self.writes: list[str] = []
        self.steps: list[str] = []
        self.state_calls = 0
        # Session state
        self.stale = False
        self.recorder = True
        self.open_polls_before_send = 0  # session-open reports before the deal is sent
        self.open_polls_after_send = 0  # ...and after (a lost CloseSession)
        # Replies
        self.ack = True
        self.response: list[str] | None = None  # event lines sent after the deal
        self.error_on: dict[str, str] = {}  # step -> ERR line
        self.incoming = True  # AI left a deal to accept
        self.counter_items = True  # INCOMING has items after an EQUALIZE answer
        self.echo = True  # AI echoes our acceptance
        self.snapshots = [
            ["SNAP|500|30.0|45|0"],  # before (in the send chunk)
        ]
        self.after_snapshot = ["SNAP|500|30.0|45|0"]
        self.queue_reply = ["DQ|0|70|0|0|g1"]
        self.own_reply: list[str] = []
        self.gate_steps: list[str] = []
        self.queue_replies: list[list[str]] = []  # consumed first, one per check
        self.preflight_replies: list[list[str]] = []
        self.open_reply = "SESSION_OPEN|9|OWN"
        self.accept_reply: list[str] | None = None  # replaces the accept chunk's reply
        # The AI's answer to INSPECT; defaults to `response` as an answer to INSPECT.
        self.inspect_response: list[str] | None = None
        self.terms_differ = False  # a conditional accept finds other terms incoming
        self.counter_lines: list[str] = ["WEGIVE|7 gold", "THEYGIVE|1x Wine"]
        self.built_mismatch = False  # the game builds a deal that is not the request
        self.pending_deal_polls = 0  # send/accept chunks report PENDING_DEAL this often
        self.last_action = PROPOSED
        self.sends: list[str] = []  # "inspect" / "propose" in order
        self.clear_replies: list[list[str]] = []  # consumed first, one per clear
        self.clear_reply = ["TRADE_CLEANED|CLOSED"]
        self.raise_on: str | None = None
        self.sent = False
        self.accepted = False
        self.checks = 0
        self.recloses = 0
        self.clears = 0

    async def ensure_game_states(self):
        return None

    async def execute_in_state(self, idx, lua, timeout=5.0):
        self.state_calls += 1
        return ["DAV|CLOSED|x"]

    async def execute_read(self, lua, timeout=5.0):
        return []

    def _step(self, name: str):
        self.steps.append(name)
        if self.raise_on == name:
            raise ConnectionError("lost")
        err = self.error_on.get(name)
        return [err] if err else None

    async def execute_write(self, lua, timeout=5.0):
        self.writes.append(lua)
        if 'print("DQ|"' in lua:
            self.gate_steps.append("queue")
            if self.queue_replies:
                return self.queue_replies.pop(0)
            return self.queue_reply
        if 'print("ENDTURN_OK")' in lua:
            self.gate_steps.append("preflight")
            return self.preflight_replies.pop(0) if self.preflight_replies else ["ENDTURN_OK"]
        if "TRADE_CLEANED" in lua:
            self.clears += 1
            if self.clear_replies:
                return self.clear_replies.pop(0)
            return self.clear_reply
        if 'print("OWN_SESSION|"' in lua or '"OWN_SESSION|"' in lua:
            return self.own_reply
        if "SESSION_OPEN|" in lua and "SESSION_CLOSED" in lua and "CloseSession" not in lua:
            self.checks += 1
            limit = self.open_polls_after_send if self.sent else self.open_polls_before_send
            return [self.open_reply] if self.checks <= limit else ["SESSION_CLOSED"]
        if "OK:SESSION_CLOSED" in lua:
            self.steps.append("close")
            self.recloses += 1
            return ["OK:SESSION_CLOSED"]
        if 'print("STALE|"' in lua:
            err = self._step("prepare")
            if err:
                return err
            lines = ["CIV|3|Egypt", f"REC|{1 if self.recorder else 0}", "GEN|g1"]
            if self.stale:
                lines.append("STALE|8")
            return lines + ["SEQ|1"]
        if 'print("REQUESTED")' in lua:
            return self._step("request") or ["REQUESTED"]
        if 'print("SENT|"' in lua:
            if 'print("PENDING_DEAL")' in lua and self.pending_deal_polls > 0:
                self.pending_deal_polls -= 1
                return ["PENDING_DEAL"]
            inspect = "DealProposalAction.INSPECT" in lua
            propose = "SNAP|" in lua
            if propose and self.built_mismatch:
                return ["TERMS|US|GOLD|99||0", "BUILT_MISMATCH"]
            # Both send statements of propose_trade count as the "propose" step.
            err = self._step("propose" if propose else "test")
            if err:
                return err
            self.sent = True
            self.checks = 0
            self.sends.append("inspect" if inspect else "propose" if propose else "test")
            raw = INSPECT if inspect else PROPOSED if propose else EQUALIZE
            self.last_action = raw
            lines = ["CIV|3|Egypt"]
            if propose:
                # What the real chunk prints: the keys of the deal as built (the
                # expected shape with an unknown duration filled in as 30).
                m = re.search(r'string\.gmatch\("([^"]*)"', lua)
                if m:
                    lines.append("TERMS|" + m.group(1).replace("|*", "|30"))
            if not propose:
                lines += ["PROPOSED_ITEMS", "ITEM|US|GOLD|10|0||", "ITEM|THEM|GOLD|10|0||"]
            else:
                lines += self.snapshots[0]
            return lines + [f"SENT|{raw}|2"]
        if 'print("AI_COUNTER")' in lua:
            self._step("counter")
            if not self.counter_items:
                return ["AI_COUNTER", "REJECTED"]
            return ["AI_COUNTER", "ITEM|US|GOLD|10|0||", "ITEM|THEM|GOLD|10|0||"]
        if 'print("ACCEPT_SENT|"' in lua:
            if 'print("PENDING_DEAL")' in lua and self.pending_deal_polls > 0:
                self.pending_deal_polls -= 1
                return ["PENDING_DEAL"]
            if "TERMS_DIFFER" in lua and self.terms_differ:
                self._step("accept_declined")
                return self.counter_lines + ["TERMS_DIFFER|US|GOLD|9||0"]
            if self.accept_reply is not None:
                self._step("accept")
                self.accepted = True
                return self.accept_reply
            if not self.incoming:
                self._step("accept_declined")
                return ["NO_INCOMING"]
            if "adjusted answer is a counter" in lua:
                self._step("accept_declined")
                return self.counter_lines + ["TERMS_DIFFER|adjusted answer is a counter"]
            self._step("accept")
            self.accepted = True
            return ["WEGIVE|10 gold", "THEYGIVE|1x Wine", "ACCEPT_SENT|4"]
        if 'print("EVT|"' in lua:
            self._step("events")
            lines = ["REC|1" if self.recorder else "REC|0", "SES|3", "SEQ|9"]
            if not self.sent:
                if self.ack:
                    lines.append(ack_event())
            else:
                if self.last_action == INSPECT and self.inspect_response is not None:
                    lines += self.inspect_response
                else:
                    for line in self.response or []:
                        parts = line.split("|")
                        if self.last_action == INSPECT and parts[9:10] == [str(PROPOSED)]:
                            parts[9] = str(INSPECT)
                        lines.append("|".join(parts))
                if self.accepted and self.echo:
                    lines.append(echo_event())
            return lines
        if 'print("SNAP|"' in lua:
            self._step("snapshot")
            return self.after_snapshot
        return []
