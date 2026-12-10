"""Dispatcher behaviour with a fake app: ops, coercion, hooks, telemetry."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Optional

import pytest

from civ_mcp.scripting import daemon
from civ_mcp.scripting.daemon import ConnState, ParamError, coerce_params, to_jsonable
from test_scripting_fakes import (
    FakeSnapshotStore,
    make_dispatcher,
    make_snapshot_module,
    req,
)


def run(coro):
    return asyncio.run(coro)


def call(disp, op, st=None, **fields):
    return run(disp.handle(req(op, **fields), st or ConnState()))


# -- coercion -----------------------------------------------------------------


def test_coerce_types_and_optional():
    async def fn(ctx, a: int, b: bool = False, c: Optional[int] = None, d: float = 1.0, e: str = ""):
        pass

    out = coerce_params(
        fn, {"a": "5", "b": "true", "c": "7", "d": "2.5", "e": 9}
    )
    assert out == {"a": 5, "b": True, "c": 7, "d": 2.5, "e": "9"}
    assert coerce_params(fn, {"a": 1, "b": "0", "c": None})["b"] is False


def test_coerce_errors_list_valid_params():
    async def fn(ctx, a: int, b: str = ""):
        pass

    with pytest.raises(ParamError, match=r"Unknown.*Valid: a, b\?"):
        coerce_params(fn, {"a": 1, "zzz": 2})
    with pytest.raises(ParamError, match="Missing required"):
        coerce_params(fn, {})
    with pytest.raises(ParamError, match="expected int"):
        coerce_params(fn, {"a": "x"})


def test_coerce_against_real_registry():
    from civ_mcp.server import mcp

    tool = next(t for t in mcp._tool_manager.list_tools() if t.name == "unit_action")
    out = coerce_params(
        tool.fn, {"unit_id": "65537", "action": "move", "target_x": "3", "target_y": "4"}
    )
    assert out["unit_id"] == 65537 and out["target_y"] == 4


def test_to_jsonable_dataclass_tuple():
    from test_scripting_fakes import FakeUnit

    assert to_jsonable(([FakeUnit(1, "w")], ["n"])) == [
        [{"unit_id": 1, "name": "w", "hp": 100, "pos": [1, 2]}],
        ["n"],
    ]


# -- simple ops ---------------------------------------------------------------


def test_ping_identity_unknown(tmp_path):
    disp, _ = make_dispatcher(tmp_path)
    r = call(disp, "ping")
    assert r["ok"] and r["result"]["game_connected"] is True and "pid" in r["result"]
    r = call(disp, "identity")
    assert r["result"] == {"civ": "rome", "seed": 42, "game_id": "rome_42", "turn": 7}
    r = call(disp, "nope")
    assert not r["ok"] and r["kind"] == "error" and "Unknown op" in r["error"]


def test_tools_op(tmp_path):
    disp, _ = make_dispatcher(tmp_path)
    tools = {t["name"]: t for t in call(disp, "tools")["result"]}
    gt = tools["get_thing"]
    assert gt["read_only"] and gt["doc_first_line"] == "Read a thing."
    assert gt["params"] == [{"name": "x", "type": "int", "default": 0, "required": False}]
    ua = {p["name"]: p for p in tools["unit_action"]["params"]}
    assert ua["unit_id"]["required"] and ua["target_x"]["default"] is None
    assert not tools["unit_action"]["read_only"]
    assert "ctx" not in [p["name"] for p in tools["unit_action"]["params"]]


def test_tool_op_runs_and_coerces(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    r = call(disp, "tool", name="unit_action", params={"unit_id": "9", "action": "fortify"})
    assert r["ok"] and r["result"].startswith("did fortify")
    assert app.calls == [("unit_action", 9, "fortify", None)]
    r = call(disp, "tool", name="nope", params={})
    assert not r["ok"] and "Unknown tool" in r["error"]
    r = call(disp, "tool", name="unit_action", params={"action": "x"})
    assert not r["ok"] and "Missing required" in r["error"]
    r = call(disp, "tool", name="set_flag", params={"flag": "true"})
    assert r["result"] == "flag True"


def test_tool_exception_becomes_error(tmp_path):
    disp, _ = make_dispatcher(tmp_path)

    async def boom(ctx, *args):
        raise ConnectionError("game gone")

    disp.tools["boom"] = type("T", (), {"name": "boom", "fn": boom, "annotations": None})()
    r = call(disp, "tool", name="boom", params={})
    assert not r["ok"] and r["kind"] == "connection"


# -- query --------------------------------------------------------------------


def test_query_serializes_and_logs(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    r = call(disp, "query", method="get_units")
    assert r["result"][0]["unit_id"] == 65536
    r = call(disp, "query", method="get_cities")
    assert r["result"] == [[{"city_id": 1, "name": "Roma"}], ["note"]]
    r = call(disp, "query", method="get_with_args", params={"count": "3", "flag": "1"})
    assert r["result"] == {"count": 3, "flag": True}
    tool, params, result, _ = app.logger.rows[0]
    assert tool == "q.get_units" and params == {} and len(result) <= 200


def test_query_allowlist(tmp_path):
    disp, _ = make_dispatcher(tmp_path)
    for m in ("get_diary_snapshot", "hidden_method", "conn", "execute_end_turn", "__init__"):
        r = call(disp, "query", method=m)
        assert not r["ok"] and "not allowed" in r["error"], m
    assert "get_diary_snapshot" not in disp.query_methods()
    assert "get_units" in disp.query_methods()


# -- lua ----------------------------------------------------------------------


def test_lua_contexts_and_logging(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    r = call(disp, "lua", code="print(1)")
    assert r["result"][0] == "read-ok" and app.game.conn.read == ["print(1)"]
    r = call(disp, "lua", code="print(2)", context="ingame", readonly=False)
    assert r["result"][0] == "write-ok" and app.game.conn.write == ["print(2)"]
    assert [row[0] for row in app.logger.rows] == ["q.lua", "lua.ingame"]
    r = call(disp, "lua", code="x", context="bogus")
    assert not r["ok"]


# -- script mode telemetry ------------------------------------------------------


def test_calls_jsonl_via(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    call(disp, "tool", st, name="get_thing", params={})
    call(disp, "begin_script", st, run_id="r1", dry_run=False)
    call(disp, "query", st, method="get_units")
    call(disp, "lua", st, code="print(1)")
    call(disp, "tool", st, name="unit_action", params={"unit_id": 1, "action": "skip"})
    rows = [json.loads(l) for l in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert [(r["op"], r["name"], r["via"]) for r in rows] == [
        ("tool", "get_thing", "cli"),
        ("query", "get_units", "script:r1"),
        ("lua", "q.lua", "script:r1"),
        ("tool", "unit_action", "script:r1"),
    ]
    assert all(r["turn"] == 7 and r["ts"] > 0 and r["ms"] >= 0 for r in rows)
    q = [row for row in app.logger.rows if row[0] == "q.get_units"][0]
    assert q[1]["_via"] == "script:r1"


# -- end_turn hook --------------------------------------------------------------

REFL = dict(tactical="t", strategic="s", tooling="x", planning="p", hypothesis="h")


def test_end_turn_hook_order(tmp_path):
    events: list = []
    store = FakeSnapshotStore(events=events)
    disp, app = make_dispatcher(
        tmp_path, store=store, snapshot_module=make_snapshot_module(events)
    )
    r = call(disp, "tool", name="end_turn", params=REFL)
    assert r["result"] == "Turn advanced"
    assert [e[0] for e in events] == ["capture", "pre", "result"]
    assert events[1][1] == "rome_42"
    assert events[2][1:] == ("rome_42", 7, "Turn advanced")  # turn before advancing


def test_end_turn_empty_reflections_skips_hook(tmp_path):
    events: list = []
    disp, app = make_dispatcher(
        tmp_path,
        store=FakeSnapshotStore(events=events),
        snapshot_module=make_snapshot_module(events),
    )
    r = call(disp, "tool", name="end_turn", params={"tactical": "only"})
    assert r["ok"] and events == []
    r = call(disp, "tool", name="end_turn", params={})
    assert "Empty reflections" in r["result"] and events == []


def test_end_turn_hook_failure_does_not_block(tmp_path):
    events: list = []
    disp, app = make_dispatcher(
        tmp_path,
        store=FakeSnapshotStore(events=events),
        snapshot_module=make_snapshot_module(events, fail_capture=True),
    )
    r = call(disp, "tool", name="end_turn", params=REFL)
    assert r["ok"] and r["result"] == "Turn advanced"
    assert [e[0] for e in events] == ["capture"]


def test_snapshot_op(tmp_path):
    events: list = []
    store = FakeSnapshotStore(events=events, prev={"turn": 6}, end=(6, "txt"))
    disp, _ = make_dispatcher(
        tmp_path, store=store, snapshot_module=make_snapshot_module(events)
    )
    r = call(disp, "snapshot")
    assert r["result"] == {
        "report": {"turn": 7, "had_prev": True, "end": [6, "txt"]},
        "text": "report turn 7",
    }
    rows = [json.loads(l) for l in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert [(r["op"], r["name"]) for r in rows] == [("snapshot", "snapshot")]


# -- save ---------------------------------------------------------------------


def test_save_skipped_when_platform_cannot(tmp_path, monkeypatch):
    disp, _ = make_dispatcher(tmp_path)
    monkeypatch.setattr(daemon, "saves_work_on_this_platform", lambda: False)
    r = call(disp, "save", label="x")
    assert "skipped" in r["result"] and "AutoSave" in r["result"]


def test_save_writes_and_prunes(tmp_path, monkeypatch):
    saves = tmp_path / "saves"
    saves.mkdir()
    import os

    for i in range(5):
        p = saves / f"0_MCPPRE_{i:04d}.Civ6Save"
        p.write_text("x")
        os.utime(p, (1000 + i, 1000 + i))
    (saves / "0_MCP_0001.Civ6Save").write_text("keep")
    disp, app = make_dispatcher(tmp_path, save_dir=saves)
    monkeypatch.setattr(daemon, "saves_work_on_this_platform", lambda: True)
    names: list[str] = []

    async def fake_save(conn, name):
        names.append(name)
        return f"Saved: {name}"

    monkeypatch.setattr(daemon.game_lifecycle, "save_game", fake_save)
    r = call(disp, "save", label="x")
    assert r["result"] == "Saved: 0_MCPPRE_0007" and names == ["0_MCPPRE_0007"]
    left = sorted(p.name for p in saves.iterdir())
    assert left == [
        "0_MCPPRE_0003.Civ6Save",
        "0_MCPPRE_0004.Civ6Save",
        "0_MCP_0001.Civ6Save",
    ]


# -- misc ---------------------------------------------------------------------


def test_shutdown_sets_stop(tmp_path):
    disp, _ = make_dispatcher(tmp_path)

    async def go():
        r = await disp.handle(req("shutdown"), ConnState())
        await asyncio.wait_for(disp.stop.wait(), 2)
        return r

    assert run(go())["ok"]


def test_end_script_without_begin(tmp_path):
    disp, _ = make_dispatcher(tmp_path)
    r = call(disp, "end_script")
    assert r["result"] == {"actions": [], "refused": [], "gold_spent": 0, "dry_run_calls": []}


# -- review round -------------------------------------------------------------


def test_get_prefix_tool_is_read_only_without_annotation(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    tools = {t["name"]: t for t in call(disp, "tools")["result"]}
    assert tools["get_dedications"]["read_only"] is True
    st = ConnState()
    call(disp, "begin_script", st, run_id="d", dry_run=True)
    r = call(disp, "tool", st, name="get_dedications", params={})
    assert r["result"] == "dedications" and ("get_dedications",) in app.calls
    res = call(disp, "end_script", st)["result"]
    assert res["actions"] == [] and res["dry_run_calls"] == []


def test_first_op_binds_telemetry_once(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    call(disp, "ping")
    assert app.logger.bound == []
    call(disp, "query", method="get_units")
    call(disp, "tool", name="get_thing", params={})
    call(disp, "lua", code="print(1)")
    for obj in (app.logger, app.spatial, app.heartbeat):
        assert obj.bound == [("rome", 42)]
    assert app.logger.turns == [7] and app.spatial.turns == [7]
    assert app.game.spatial is app.spatial


def test_bind_tolerates_apps_without_spatial(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    del app.spatial
    r = call(disp, "query", method="get_units")
    assert r["ok"] and app.logger.bound == [("rome", 42)]


def test_snapshot_and_end_turn_rebind(tmp_path):
    events: list = []
    disp, app = make_dispatcher(
        tmp_path,
        store=FakeSnapshotStore(events=events),
        snapshot_module=make_snapshot_module(events),
    )
    call(disp, "snapshot")
    call(disp, "snapshot")
    assert app.logger.turns == [7, 7]
    app.logger.turns.clear()
    call(disp, "tool", name="end_turn", params=REFL)
    # before the turn advances, then after
    assert app.logger.turns == [7, 8]


def test_end_turn_retry_keeps_pre_snapshot(tmp_path):
    events: list = []
    store = FakeSnapshotStore(events=events, prev={"turn": 6})
    disp, app = make_dispatcher(
        tmp_path, store=store, snapshot_module=make_snapshot_module(events)
    )
    app.game._end_turn_blocked = True
    app.game.turn = 7
    r = call(disp, "tool", name="end_turn", params=REFL)
    assert r["ok"]
    assert [e[0] for e in events] == ["result"]  # no capture, no pre overwrite
    assert events[0][1:3] == ("rome_42", 6)


def test_end_turn_blocked_without_stored_pre_captures(tmp_path):
    events: list = []
    disp, app = make_dispatcher(
        tmp_path,
        store=FakeSnapshotStore(events=events),
        snapshot_module=make_snapshot_module(events),
    )
    app.game._end_turn_blocked = True
    call(disp, "tool", name="end_turn", params=REFL)
    assert [e[0] for e in events] == ["capture", "pre", "result"]


def test_tool_and_query_ops_do_not_interleave(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    log: list[str] = []

    async def slow(ctx, tag: str = "") -> str:
        log.append(f"start {tag}")
        await asyncio.sleep(0.05)
        log.append(f"end {tag}")
        return tag

    disp.tools["slow"] = SimpleNamespace(name="slow", fn=slow, annotations=None)

    async def go():
        a = disp.handle(req("tool", name="slow", params={"tag": "a"}), ConnState())
        b = disp.handle(req("tool", name="slow", params={"tag": "b"}), ConnState())
        p = disp.handle(req("ping"), ConnState())
        return await asyncio.gather(a, b, p)

    run(go())
    assert log == ["start a", "end a", "start b", "end b"]
