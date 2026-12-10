"""Persistent, reconnectable FireTuner connection to Civilization VI.

Wraps tuner_client.py into a stateful connection manager with:
- Lua state index discovery (GameCore_Tuner, InGame)
- asyncio lock for serializing commands
- Sentinel-based multi-line response collection
- Output prefix parsing (O\x00<context>: <value>)
- Reconnection on connection loss
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
import re

from civ_mcp import tuner_client
from civ_mcp.lua._helpers import SENTINEL

log = logging.getLogger(__name__)

# Set to 1 to go back to the old timed drains around every command.
LEGACY_DRAIN_ENV = "CIV_MCP_LEGACY_DRAIN"

_BEGIN = "---CIVMCP-BEGIN:"
_DONE = "---CIVMCP-DONE:"
_MARKER_SUFFIX = "---"
# After the chunk's own SENTINEL, how long to wait for the DONE marker
# before giving up (it normally arrives in the same frame).
_AFTER_SENTINEL_WAIT = 0.5
_call_ids = itertools.count(1)

# InGame (UI) commands like UnitManager.RequestOperation are queued and
# applied by the game core a little later, and several tools read the result
# back right away. The old drains spaced calls ~0.3s apart, which hid this,
# so keep a minimum gap after a non-GameCore call that looks like it changes
# something. UI-state reads (Get/Is/Can/Has) don't need it.
SETTLE_ENV = "CIV_MCP_SETTLE_S"
_DEFAULT_SETTLE = 0.25

# Any `.Verb(` or `:Verb(` call with a mutating verb. Errs toward matching:
# a false match only costs one settle gap.
_MUTATION_RE = re.compile(
    r"[.:]\s*(?:Request|Send|Set|Add|Change|Remove|Clear|Dismiss|Close|Load|Save"
    r"|Activate|Accept|Reject|Promote|Purchase|Recruit|Patronize|Destroy|Kill"
    r"|Finish|Grant|Broadcast|Execute|Select|Deselect|LookAt|Hide)[A-Za-z]*\s*\("
)


def _may_mutate(code: str) -> bool:
    return _MUTATION_RE.search(code) is not None


def _settle_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get(SETTLE_ENV, _DEFAULT_SETTLE)))
    except ValueError:
        return _DEFAULT_SETTLE


def _wrap_chunk(code: str, tag: str) -> str:
    """Frame a Lua chunk with BEGIN/DONE markers unique to this call.

    The chunk runs inside a vararg function so a top-level ``return`` still
    reaches the DONE print. Everything stays on the chunk's own line numbers:
    the prefix shares line 1 and the suffix starts on a new line (so a
    trailing ``--`` comment can't swallow it).
    """
    return (
        f'print("{_BEGIN}{tag}{_MARKER_SUFFIX}") '
        f"local function __civ_mcp_chunk(...) {code}\n"
        f'end __civ_mcp_chunk() print("{_DONE}{tag}{_MARKER_SUFFIX}")'
    )


class LuaError(Exception):
    """Raised when Lua code execution returns an error."""


class GameConnection:
    """Persistent FireTuner TCP connection to Civ 6."""

    def __init__(self, host: str = "127.0.0.1", port: int = 4318):
        self.host = host
        self.port = port
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()
        self.app_identity: str | None = None  # APP: reply from the last handshake
        self.lua_states: dict[int, str] = {}  # index -> name
        self.gamecore_index: int | None = None
        self.ingame_index: int | None = None
        self._last_ui_call_end = float("-inf")  # when a mutating UI call ended
        self._unsettled = False  # last framed call ended without its DONE marker

    @property
    def is_connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def connect(self) -> None:
        """Connect to Civ 6 and discover Lua state indexes."""
        log.info("Connecting to Civ 6 at %s:%d", self.host, self.port)
        try:
            self._reader, self._writer = await tuner_client.connect(
                self.host, self.port
            )
        except (asyncio.TimeoutError, OSError) as e:
            raise ConnectionError(
                f"Cannot connect to Civ 6 at {self.host}:{self.port}. "
                "Is the game running with EnableTuner=1?"
            ) from e
        self._unsettled = False
        self._last_ui_call_end = float("-inf")
        app_identity, raw_states = await tuner_client.handshake(
            self._reader, self._writer
        )
        self.app_identity = app_identity
        log.info("Connected: %s", app_identity)

        # The state list is alternating [index_number, state_name] pairs
        self.lua_states = tuner_client.pair_lua_states(raw_states)
        self.gamecore_index = tuner_client.find_lua_state(
            self.lua_states, tuner_client.GAMECORE_STATE
        )
        self.ingame_index = tuner_client.find_lua_state(
            self.lua_states, tuner_client.INGAME_STATE
        )

        log.info(
            "Discovered %d Lua states (GameCore=%s, InGame=%s)",
            len(self.lua_states),
            self.gamecore_index,
            self.ingame_index,
        )

    async def disconnect(self) -> None:
        if self._writer and not self._writer.is_closing():
            self._writer.close()
            await self._writer.wait_closed()
        self._writer = None
        self._reader = None

    async def ensure_connected(self) -> None:
        """Connect (or reconnect) if not connected. Raises ConnectionError on failure."""
        if self.is_connected:
            return
        log.info("Connecting to Civ 6...")
        await self.connect()

    async def reconnect(self) -> None:
        """Force a fresh connection and re-discover Lua states."""
        await self.disconnect()
        await self.connect()

    async def ensure_game_states(self) -> None:
        """Connect if needed and make sure in-game Lua states are discovered."""
        await self._ensure_game_states()

    async def _ensure_game_states(self) -> None:
        """Ensure we have GameCore and InGame state indexes.

        If connected but missing game states (e.g. connected at main menu),
        reconnect to re-discover states now that a game may be loaded.
        """
        await self.ensure_connected()
        if self.gamecore_index is None or self.ingame_index is None:
            log.info("Game states not found, reconnecting to re-discover...")
            await self.reconnect()
        if self.gamecore_index is None or self.ingame_index is None:
            raise ConnectionError(
                "GameCore_Tuner/InGame states not found. "
                "Make sure a game is in progress (not at the main menu)."
            )

    async def execute_read(self, lua_code: str, timeout: float = 5.0) -> list[str]:
        """Execute Lua in GameCore context (read state). Returns parsed output lines."""
        await self._ensure_game_states()
        return await self._execute_and_collect(self.gamecore_index, lua_code, timeout)

    async def execute_write(self, lua_code: str, timeout: float = 5.0) -> list[str]:
        """Execute Lua in InGame context (issue commands). Returns parsed output lines."""
        await self._ensure_game_states()
        return await self._execute_and_collect(self.ingame_index, lua_code, timeout)

    async def execute_in_state(
        self, state_index: int, lua_code: str, timeout: float = 5.0
    ) -> list[str]:
        """Execute Lua in an arbitrary state index. Returns parsed output lines."""
        return await self._execute_and_collect(state_index, lua_code, timeout)

    async def _execute_and_collect(
        self, state_index: int, lua_code: str, timeout: float
    ) -> list[str]:
        """Send Lua code and collect output lines until sentinel or timeout.

        Auto-reconnects once on dead socket (e.g. after game crash/reload).
        """
        await self.ensure_connected()
        async with self._lock:
            try:
                return await self._locked_execute(state_index, lua_code, timeout)
            except (ConnectionError, OSError, asyncio.IncompleteReadError):
                # Dead socket — reconnect once and retry (still holding lock)
                log.info("Connection lost, reconnecting...")
                await self.reconnect()
                return await self._locked_execute(state_index, lua_code, timeout)

    async def _locked_execute(
        self, state_index: int, lua_code: str, timeout: float
    ) -> list[str]:
        """Inner execute — must be called while holding self._lock."""
        if os.environ.get(LEGACY_DRAIN_ENV, "").strip() in ("1", "true", "yes"):
            return await self._locked_execute_legacy(state_index, lua_code, timeout)
        return await self._locked_execute_framed(state_index, lua_code, timeout)

    async def _locked_execute_framed(
        self, state_index: int, lua_code: str, timeout: float
    ) -> list[str]:
        """Run a chunk framed by per-call markers.

        Only output between our BEGIN and DONE markers is ours; anything else
        (an earlier call that timed out, engine prints) is dropped. Reading
        stops at DONE, so a chunk that never prints SENTINEL no longer costs a
        2s idle timeout. Lines after the chunk's SENTINEL are ignored, as
        before. Waits only happen after a UI-state call (settle) or after a
        call that didn't finish cleanly (drain).
        """
        assert self._reader is not None
        assert self._writer is not None

        loop = asyncio.get_running_loop()
        settle = _settle_seconds() - (loop.time() - self._last_ui_call_end)
        if settle > 0:
            await asyncio.sleep(settle)
        clean_start = not self._unsettled
        if self._unsettled:
            # Its late output (maybe an ERR:) could otherwise fail this call.
            await tuner_client.drain_messages(self._reader, timeout=0.1)
            self._unsettled = False

        try:
            return await self._framed_roundtrip(
                state_index, lua_code, timeout, clean_start
            )
        finally:
            # Only main InGame calls are filtered; popup and other states (rare)
            # can mutate through bare calls like pcall(Close).
            if state_index != self.gamecore_index and (
                state_index != self.ingame_index or _may_mutate(lua_code)
            ):
                self._last_ui_call_end = loop.time()

    async def _framed_roundtrip(
        self, state_index: int, lua_code: str, timeout: float, clean_start: bool
    ) -> list[str]:
        """One framed command and its reply.

        If our BEGIN never arrives but a complete unmarked reply (ending in
        SENTINEL, outside any other call's frame) does, and no earlier call
        was left unfinished, that reply is taken as ours: nothing else could
        have produced it.
        """
        assert self._reader is not None
        assert self._writer is not None

        tag = f"{os.getpid()}-{next(_call_ids)}"
        begin = f"{_BEGIN}{tag}{_MARKER_SUFFIX}"
        done = f"{_DONE}{tag}{_MARKER_SUFFIX}"

        await tuner_client.send_message(
            self._writer,
            tuner_client.TAG_COMMAND,
            f"CMD:{state_index}:{_wrap_chunk(lua_code, tag)}",
        )

        lines: list[str] = []
        started = False
        saw_sentinel = False
        finished = False
        unframed: list[str] = []
        unframed_done = False
        in_foreign = False
        pending_err: str | None = None  # ERR before BEGIN on an unclean start
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            short = saw_sentinel or (
                not started and (unframed_done or pending_err is not None)
            )
            idle = _AFTER_SENTINEL_WAIT if short else 2.0
            msg = await tuner_client.recv_message_timeout(
                self._reader, timeout=min(remaining, idle)
            )
            if msg is None:
                break

            if msg.payload.startswith("ERR:"):
                if in_foreign:
                    in_foreign = False  # an earlier call died; not ours
                    continue
                if not started and not clean_start:
                    # Ours (e.g. a syntax error) or a late one from the call
                    # that timed out; our BEGIN arriving settles which.
                    pending_err = msg.payload
                    continue
                raise LuaError(msg.payload)

            text = _parse_output(msg.payload)
            if text is None:
                continue
            stripped = text.strip()
            if stripped == begin:
                started = True
                continue
            if stripped == done:
                finished = True
                break
            if not started:
                if stripped.startswith(_BEGIN):
                    in_foreign = True
                elif stripped.startswith(_DONE):
                    in_foreign = False
                elif in_foreign or unframed_done:
                    pass
                elif stripped == SENTINEL:
                    unframed_done = True
                else:
                    unframed.append(text)
                continue
            if saw_sentinel:
                continue
            if stripped.startswith((_BEGIN, _DONE)):
                continue
            if stripped == SENTINEL:
                saw_sentinel = True
                continue
            lines.append(text)

        if not started and pending_err is not None:
            raise LuaError(pending_err)
        if not started and unframed_done and clean_start:
            log.debug("Lua call %s: no BEGIN marker, using the unmarked reply", tag)
            return unframed
        if not finished:
            # Timed out or went idle: late output may still arrive.
            self._unsettled = True
            if not started:
                log.debug("Lua call %s: BEGIN marker never arrived", tag)
        return lines

    async def _locked_execute_legacy(
        self, state_index: int, lua_code: str, timeout: float
    ) -> list[str]:
        """Original path: timed drains before and after every command."""
        assert self._reader is not None
        assert self._writer is not None

        # Drain any stale messages
        await tuner_client.drain_messages(self._reader, timeout=0.1)

        await tuner_client.send_message(
            self._writer, tuner_client.TAG_COMMAND, f"CMD:{state_index}:{lua_code}"
        )

        lines: list[str] = []
        deadline = asyncio.get_running_loop().time() + timeout

        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break

            msg = await tuner_client.recv_message_timeout(
                self._reader, timeout=min(remaining, 2.0)
            )
            if msg is None:
                break

            if msg.payload.startswith("ERR:"):
                raise LuaError(msg.payload)

            text = _parse_output(msg.payload)
            if text is not None:
                if text.strip() == SENTINEL:
                    break
                lines.append(text)
            # Ignore non-output messages (e.g. tag=3 empty ack)

        # Drain any trailing unsolicited output
        await tuner_client.drain_messages(self._reader, timeout=0.2)
        return lines


def _parse_output(payload: str) -> str | None:
    """Extract value from a print() output message.

    Format: O\\x00<context_name>: <value>
    Returns the value part, or None if not an output message.
    """
    if not payload.startswith("O"):
        return None

    # Find the ': ' separator after the context name
    sep = payload.find(": ", 2)
    if sep >= 0:
        return payload[sep + 2 :]

    # Fallback: strip the O and null byte prefix
    return payload.lstrip("O").lstrip("\x00").strip()
