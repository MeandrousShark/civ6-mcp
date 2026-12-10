"""Tests for the framed (marker-based) Lua execution in GameConnection.

An in-process fake tuner speaks the FireTuner wire format and runs each
command in a real Lua 5.1 interpreter (lupa), so the BEGIN/DONE wrapper is
checked as actual Lua, not just as a string.
"""

import asyncio
import struct
import time

import lupa.lua51 as lua51
import pytest

from civ_mcp import tuner_client
from civ_mcp.connection import (
    LEGACY_DRAIN_ENV,
    SETTLE_ENV,
    GameConnection,
    LuaError,
    _may_mutate,
)


SILENT_STATE = 98  # never answers
SLOW_STATE = 99  # answers after SLOW_DELAY, like a call that timed out
SLOW_DELAY = 0.35


def _frame(tag: int, payload: str) -> bytes:
    data = payload.encode("utf-8") + b"\x00"
    return struct.pack(tuner_client.HEADER_FMT, len(data), tag) + data


class FakeTuner:
    """Answers the handshake and runs CMD payloads in Lua 5.1."""

    def __init__(self) -> None:
        self.stale: list[str] = []  # outputs sent before the next command runs
        self.commands: list[str] = []
        self.cmd_times: list[tuple[int, float]] = []
        self.stale_err: tuple[list[str], str] | None = None  # (prefix lines, ERR)
        self.server: asyncio.base_events.Server | None = None
        self.port = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader, writer) -> None:
        try:
            while True:
                msg = await tuner_client.recv_message(reader)
                if msg.payload == "APP:":
                    writer.write(_frame(4, "FakeCiv"))
                elif msg.payload == "LSQ:":
                    writer.write(_frame(4, "0\x00GameCore_Tuner\x001\x00InGame"))
                elif msg.payload.startswith("CMD:"):
                    _, idx, code = msg.payload.split(":", 2)
                    self.commands.append(code)
                    self.cmd_times.append((int(idx), time.monotonic()))
                    for text in self.stale:
                        writer.write(_frame(3, f"O\x00GameCore_Tuner: {text}"))
                    self.stale = []
                    if self.stale_err is not None:
                        pre, err = self.stale_err
                        for text in pre:
                            writer.write(_frame(3, f"O\x00GameCore_Tuner: {text}"))
                        writer.write(_frame(3, err))
                        self.stale_err = None
                    if int(idx) == SILENT_STATE:
                        pass  # no such state: no reply at all
                    elif int(idx) == SLOW_STATE:
                        outs = self._run(code)
                        loop = asyncio.get_running_loop()
                        loop.call_later(SLOW_DELAY, lambda: [writer.write(o) for o in outs])
                    else:
                        for out in self._run(code):
                            writer.write(out)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    @staticmethod
    def _run(code: str) -> list[bytes]:
        out: list[bytes] = []
        rt = lua51.LuaRuntime()

        def _print(*args):
            text = "\t".join(str(a) for a in args)
            out.append(_frame(3, f"O\x00GameCore_Tuner: {text}"))

        rt.globals().print = _print
        try:
            rt.execute(code)
        except lua51.LuaError as e:
            out.append(_frame(3, f"ERR:{e}"))
        return out



@pytest.fixture
def tuner_and_conn(monkeypatch):
    monkeypatch.delenv(LEGACY_DRAIN_ENV, raising=False)

    async def make():
        tuner = FakeTuner()
        await tuner.start()
        conn = GameConnection(port=tuner.port)
        await conn.connect()
        return tuner, conn

    return make


def run(coro):
    return asyncio.run(coro)


def test_collects_lines_until_sentinel(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            lines = await conn.execute_read(
                'print("a"); print("b"); print("---END---"); return'
            )
            assert lines == ["a", "b"]
            # The wrapped chunk keeps the user's code on line 1.
            assert tuner.commands[0].startswith('print("---CIVMCP-BEGIN:')
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_top_level_return_still_reaches_done(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            code = 'local x = 1 if x == 1 then print("early") print("---END---") return end print("late")'
            assert await conn.execute_read(code) == ["early"]
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_chunk_without_sentinel_returns_fast(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            start = time.monotonic()
            lines = await conn.execute_read('print("no sentinel here")')
            elapsed = time.monotonic() - start
            assert lines == ["no sentinel here"]
            # The old path waited for a 2s idle timeout here.
            assert elapsed < 0.5
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_trailing_comment_does_not_swallow_wrapper(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            assert await conn.execute_read('print("ok") -- trailing comment') == ["ok"]
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_stale_output_from_earlier_call_is_dropped(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            tuner.stale = ["old line", "---END---", "---CIVMCP-DONE:999-1---"]
            lines = await conn.execute_read('print("fresh"); print("---END---")')
            assert lines == ["fresh"]
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_lua_error_raises(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            with pytest.raises(LuaError):
                await conn.execute_read('error("boom")')
            with pytest.raises(LuaError):
                await conn.execute_read("this is not lua")
            # The connection stays usable afterwards.
            assert await conn.execute_read('print("still ok")') == ["still ok"]
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_framed_is_faster_than_legacy(tuner_and_conn, monkeypatch):
    code = 'print("x"); print("---END---")'

    async def timed(conn, n=5):
        start = time.monotonic()
        for _ in range(n):
            assert await conn.execute_read(code) == ["x"]
        return (time.monotonic() - start) / n

    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            framed = await timed(conn)
            monkeypatch.setenv(LEGACY_DRAIN_ENV, "1")
            legacy = await timed(conn)
            assert legacy >= 0.3
            assert framed < 0.1
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_silent_state_returns_nothing_even_with_stale_output(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            tuner.stale = [
                "---CIVMCP-BEGIN:1-55---", "EraCompletePopup", "---END---",
                "---CIVMCP-DONE:1-55---",
            ]
            lines = await conn.execute_in_state(
                SILENT_STATE, 'print(ContextPtr:GetID()); print("---END---")', timeout=0.3
            )
            assert lines == []
            assert conn._unsettled
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_late_error_from_timed_out_call_does_not_poison_next(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            assert await conn.execute_in_state(SLOW_STATE, 'error("late")', timeout=0.3) == []
            # The late ERR lands during the next call's drain, not in its result.
            assert await conn.execute_read('print("next"); print("---END---")') == ["next"]
            assert not conn._unsettled
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


MOVE_LUA = (
    "local UnitManager = {RequestOperation = function() end} "
    'UnitManager.RequestOperation(1, 2, {}); print("move"); print("---END---")'
)


def test_settle_gap_after_ingame_write_only(tuner_and_conn, monkeypatch):
    monkeypatch.setenv(SETTLE_ENV, "0.2")

    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            await conn.execute_write(MOVE_LUA)
            await conn.execute_read('print("readback"); print("---END---")')
            await conn.execute_read('print("again"); print("---END---")')
            (_, t_write), (_, t_read), (_, t_read2) = tuner.cmd_times
            assert t_read - t_write >= 0.19  # readback waited for the engine
            assert t_read2 - t_read < 0.1  # GameCore -> GameCore: no wait
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_ingame_read_does_not_trigger_settle(tuner_and_conn, monkeypatch):
    monkeypatch.setenv(SETTLE_ENV, "0.3")

    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            await conn.execute_write('print(Locale and 1 or 0); print("---END---")')
            await conn.execute_read('print("next"); print("---END---")')
            (_, t_ui), (_, t_read) = tuner.cmd_times
            assert t_read - t_ui < 0.15
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_other_ui_state_always_settles(tuner_and_conn, monkeypatch):
    # Popup states mutate through bare calls (pcall(Close)) the regex can't see.
    monkeypatch.setenv(SETTLE_ENV, "0.2")

    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            await conn.execute_in_state(2, 'pcall(function() end); print("---END---")')
            await conn.execute_read('print("next"); print("---END---")')
            (_, t_popup), (_, t_read) = tuner.cmd_times
            assert t_read - t_popup >= 0.19
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


@pytest.mark.parametrize(
    "code",
    [
        "UnitManager.RequestOperation(u, op, p)",
        "UI.RequestPlayerOperation(me, op, p)",
        "CityManager.RequestCommand(c, cmd, p)",
        "NotificationManager.Dismiss(me, id)",
        "DiplomacyManager.CloseSession(s)",
        "DiplomacyManager.AddResponse(s, me, 'POSITIVE')",
        "DealManager.SendWorkingDeal(EncodeType, me, them)",
        "Network.SaveGame(g)",
        "UI.LookAtPlot(x, y)",
        "ContextPtr:SetHide(true)",
        "pDeal:AddItemOfType(t, me)",
        "bq:RemoveAt(0)",
        "u:ChangeStoredPromotions(1)",
        "Events.HideLeaderScreen()",
    ],
)
def test_mutating_ui_calls_are_detected(code):
    assert _may_mutate(code)


@pytest.mark.parametrize(
    "code",
    [
        "Players[id]:GetUnits():Members()",
        "UnitManager.CanStartOperation(u, op, nil, true)",
        "Locale.Lookup(name)",
        "cfg:IsHuman()",
        "p:HasTrait('x')",
        "-- RequestOperation is not called here",
    ],
)
def test_reads_are_not_mutations(code):
    assert not _may_mutate(code)


def test_unmarked_complete_reply_is_used_on_a_clean_connection(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            # Something answered without running our wrapper (no BEGIN/DONE).
            tuner.stale = ["unmarked", "---END---"]
            assert await conn.execute_in_state(SILENT_STATE, "x", timeout=1.0) == ["unmarked"]
            assert not conn._unsettled
            # A foreign frame's body is never taken as ours.
            tuner.stale = ["---CIVMCP-BEGIN:1-9---", "theirs", "---END---", "---CIVMCP-DONE:1-9---"]
            assert await conn.execute_in_state(SILENT_STATE, "x", timeout=0.6) == []
            # After that timeout the connection isn't clean, so no guessing.
            tuner.stale = ["late", "---END---"]
            assert await conn.execute_in_state(SILENT_STATE, "x", timeout=0.6) == []
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_late_error_inside_foreign_frame_is_ignored(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            conn._unsettled = True  # as after a timed-out call
            tuner.stale_err = ["---CIVMCP-BEGIN:1-7---"], "ERR:Runtime Error: old"
            lines = await conn.execute_read('print("mine"); print("---END---")')
            assert lines == ["mine"]
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())


def test_bare_late_error_on_unclean_start_is_ignored_once_begin_arrives(tuner_and_conn):
    async def go():
        tuner, conn = await tuner_and_conn()
        try:
            conn._unsettled = True
            tuner.stale_err = [], "ERR:Runtime Error: old"
            assert await conn.execute_read('print("mine"); print("---END---")') == ["mine"]
            # On an unclean start our own syntax error still raises.
            conn._unsettled = True
            with pytest.raises(LuaError):
                await conn.execute_read("this is not lua")
        finally:
            await conn.disconnect()
            await tuner.stop()

    run(go())
