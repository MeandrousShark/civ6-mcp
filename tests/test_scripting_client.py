"""Sync client: Obj wrapping, chain, report, and an end-to-end socket run."""

from __future__ import annotations

import asyncio
import os
import stat
import threading
import time

import pytest

from civ_mcp.scripting import Abort, DaemonError, RailsRefused
from civ_mcp.scripting import cli as cli_mod
from civ_mcp.scripting.client import Civ, Obj, wrap
from civ_mcp.scripting.daemon import Dispatcher, run_server
from test_scripting_fakes import (
    FakeApp,
    FakeSnapshotStore,
    make_snapshot_module,
    make_tools,
)


def test_obj_attribute_access():
    o = wrap({"a": 1, "b": [{"c": 2}], "d": {"e": 3}})
    assert o.a == 1 and o.b[0].c == 2 and o.d.e == 3
    assert isinstance(o.b[0], Obj)
    with pytest.raises(AttributeError):
        o.missing
    assert o.get("a") == 1 and list(o.keys()) == ["a", "b", "d"]


def test_unreachable_daemon_raises_daemon_error(tmp_path):
    civ = Civ(sock_path=tmp_path / "none.sock")
    with pytest.raises(DaemonError, match="civ daemon start"):
        civ.ping()


def test_chain_catches_only_script_errors(capsys):
    civ = Civ(sock_path="/nonexistent")
    with civ.chain("a"):
        raise Abort("nope")
    with civ.chain("b"):
        raise RailsRefused("blocked")
    with civ.chain("c"):
        raise DaemonError("down")
    with civ.chain("ok"):
        pass
    with pytest.raises(KeyError):
        with civ.chain("d"):
            raise KeyError("bug")
    assert [a["label"] for a in civ.aborted] == ["a", "b", "c"]
    assert "ABORT a: nope" in capsys.readouterr().out


def test_report_format():
    civ = Civ(sock_path="/nonexistent")
    civ.aborted = [{"label": "u1", "error": "hurt"}]
    civ.script_result = {
        "actions": [{"name": "unit_action", "params": {}, "result_head": "moved"}],
        "refused": [{"name": "end_turn", "params": {}, "reason": "no"}],
        "gold_spent": 120,
        "dry_run_calls": [{"name": "set_research", "params": {"tech_or_civic": "TECH_X"}}],
    }
    text = civ.report()
    for needle in (
        "actions: 1",
        "unit_action: moved",
        "u1: hurt",
        "end_turn: no",
        "gold spent: 120",
        "set_research(tech_or_civic='TECH_X')",
    ):
        assert needle in text


# -- end to end over a real unix socket ----------------------------------------


class ServerThread:
    def __init__(self, tmp_path):
        self.sock = tmp_path / "d.sock"
        self.events: list = []
        self.app = FakeApp()
        self.error: BaseException | None = None
        self.calls_file = tmp_path / "calls.jsonl"
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        async def main():
            disp = Dispatcher(
                self.app,
                make_tools(self.app),
                calls_file=self.calls_file,
                store=FakeSnapshotStore(events=self.events),
                snapshot_module=make_snapshot_module(self.events),
            )
            await run_server(disp, self.sock)

        try:
            asyncio.run(main())
        except BaseException as e:
            self.error = e

    def start(self):
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.sock.exists():
            assert time.monotonic() < deadline, f"server did not start: {self.error}"
            time.sleep(0.02)
        time.sleep(0.05)


@pytest.fixture
def server(tmp_path_factory):
    srv = ServerThread(tmp_path_factory.mktemp("sk"))
    srv.start()
    yield srv
    if srv.thread.is_alive():
        try:
            Civ(srv.sock).shutdown()
        except DaemonError:
            pass
        srv.thread.join(5)


def test_end_to_end(server):
    civ = Civ(server.sock, timeout=10)

    assert stat.S_IMODE(os.stat(server.sock).st_mode) == 0o600
    assert (server.sock.parent / "daemon.pid").read_text() == str(os.getpid())
    assert civ.ping().game_connected is True
    assert civ.identity().game_id == "rome_42"

    assert civ.tool("get_thing", x=3) == "thing 3"
    assert civ.tool("unit_action", unit_id="12", action="fortify").startswith("did fortify")
    with pytest.raises(DaemonError, match="Unknown tool"):
        civ.tool("nope")

    assert civ.overview().turn == 7
    units = civ.units()
    assert units[0].name == "Warrior" and units[0].pos == [1, 2]
    assert civ.cities()[0].name == "Roma"
    assert civ.lua("print(1)") == ["read-ok", "---END---"]
    assert civ.lua("print(2)", context="ingame", readonly=False)[0] == "write-ok"
    assert civ.snapshot().turn == 7 and civ.snapshot_text() == "report turn 7"
    assert any(t.name == "end_turn" for t in civ.tools())

    civ.begin_script(gold_cap=200, run_id="e2e")
    with pytest.raises(RailsRefused):
        civ.tool("end_turn", tactical="t")
    with civ.chain("unit 1"):
        civ.tool("unit_action", unit_id=1, action="skip")
        civ.tool("city_action", city_id=1, action="raze")
        raise AssertionError("not reached")
    civ.tool("purchase_item", city_id=1, item_type="BUILDING", item_name="BUILDING_LIBRARY")
    res = civ.end_script()
    assert [a["name"] for a in res.actions] == ["unit_action", "purchase_item"]
    assert len(res.refused) == 2 and res.gold_spent == 120
    assert [a["label"] for a in civ.aborted] == ["unit 1"]
    assert "gold spent: 120" in civ.report()

    # rails are cleared after end_script, and a second client never had any
    assert "Turn advanced" in Civ(server.sock).tool(
        "end_turn", tactical="t", strategic="s", tooling="x", planning="p", hypothesis="h"
    )
    assert [e[0] for e in server.events if e[0] in ("pre", "result")] == ["pre", "result"]


def test_second_daemon_refused_and_shutdown_cleans_up(server):
    async def start_second():
        disp = Dispatcher(FakeApp(), [])
        await run_server(disp, server.sock)

    with pytest.raises(DaemonError, match="already running"):
        asyncio.run(start_second())

    civ = Civ(server.sock, timeout=10)
    civ.shutdown()
    server.thread.join(5)
    assert not server.thread.is_alive()
    assert not server.sock.exists()
    assert not (server.sock.parent / "daemon.pid").exists()


def test_stale_socket_is_replaced(tmp_path_factory):
    srv = ServerThread(tmp_path_factory.mktemp("st"))
    import socket as s

    stale = s.socket(s.AF_UNIX)
    stale.bind(str(srv.sock))
    stale.close()  # file remains, nobody listening
    assert srv.sock.exists()
    srv.start()
    try:
        assert Civ(srv.sock).ping().game_connected
    finally:
        Civ(srv.sock).shutdown()
        srv.thread.join(5)


# -- cli ----------------------------------------------------------------------


def test_cli_parse_kv():
    assert cli_mod.parse_kv(["a=1", "b=x=y"]) == {"a": "1", "b": "x=y"}
    with pytest.raises(SystemExit):
        cli_mod.parse_kv(["bad"])


def test_cli_call_tools_q_lua_run(server, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CIV_DAEMON_SOCK", str(server.sock))
    cli = cli_mod

    def main(*argv):
        try:
            cli.main(list(argv))
        except SystemExit as e:
            return e.code

    assert main("call", "get_thing", "x=5") == 0
    assert capsys.readouterr().out.strip() == "thing 5"
    assert main("call", "unit_action", "--json", '{"unit_id": 3, "action": "skip"}') == 0
    assert "did skip" in capsys.readouterr().out
    assert main("tools", "--filter", "unit_") == 0
    out = capsys.readouterr().out
    assert out.startswith("unit_action(unit_id, action,") and "get_thing" not in out
    assert main("q", "get_with_args", "count=2") == 0
    assert '"count": 2' in capsys.readouterr().out
    assert main("lua", "print(1)") == 0
    assert "read-ok" in capsys.readouterr().out
    assert main("lua", "print(2)", "--write") == 0
    assert "write-ok" in capsys.readouterr().out
    assert main("snapshot") == 0
    assert capsys.readouterr().out.strip() == "report turn 7"
    assert main("call", "end_turn") == 0  # empty reflections text, not an error
    capsys.readouterr()

    script = tmp_path / "s.py"
    script.write_text(
        "for i in (1, 2):\n"
        "    with civ.chain(f'u{i}'):\n"
        "        civ.tool('unit_action', unit_id=i, action='fortify')\n"
        "        if i == 2:\n"
        "            raise Abort('wounded')\n"
        "civ.tool('end_turn', tactical='t')\n"
    )
    code = main("run", str(script), "--no-save", "--run-id", "x1")
    out = capsys.readouterr().out
    assert code == 0
    assert "ABORT u2: wounded" in out and "actions: 2" in out
    assert "refused: 1" in out and "end_turn" in out

    bad = tmp_path / "bad.py"
    bad.write_text("civ.tool('get_thing')\nraise KeyError('oops')\n")
    assert main("run", str(bad), "--no-save") == 1
    capsys.readouterr()
    # rails were cleared by end_script in finally, so end_turn works again
    assert main("call", "end_turn", "tactical=t") == 0

    dry = tmp_path / "dry.py"
    dry.write_text("civ.tool('unit_action', unit_id=1, action='skip')\n")
    n_before = len(server.app.calls)
    assert main("run", str(dry), "--dry-run") == 0
    out = capsys.readouterr().out
    assert "DRY-RUN" not in out and "dry-run calls: 1" in out
    assert len(server.app.calls) == n_before


def test_cli_orders_run_id_unique(monkeypatch, capsys):
    from types import SimpleNamespace

    ids: list[str] = []

    class FakeCiv:
        def begin_script(self, dry_run=False, run_id="", **kw):
            ids.append(run_id)

        def snapshot(self):
            return {}

        def end_script(self):
            return {}

        def report(self):
            return "r"

    fake_orders = SimpleNamespace(apply_standing_orders=lambda civ, plan, report, dry_run: ["l"])
    monkeypatch.setattr(cli_mod, "_civ", lambda: FakeCiv())
    monkeypatch.setattr(cli_mod, "_load_plan", lambda civ: (fake_orders, object()))
    for _ in range(2):
        args = cli_mod.build_parser().parse_args(["orders"])
        cli_mod.cmd_orders(args)
        time.sleep(0.003)
    assert all(i.startswith("orders-") for i in ids) and len(set(ids)) == 2
