"""Rails: pure logic plus enforcement through the dispatcher."""

from __future__ import annotations

import asyncio
import os

import pytest

from civ_mcp.scripting.daemon import ConnState
from civ_mcp.scripting.rails import (
    Rails,
    fixed_price,
    is_spending,
    prune_pre_saves,
    result_head,
)
from test_scripting_fakes import make_dispatcher, req


# -- pure logic -----------------------------------------------------------------


@pytest.mark.parametrize(
    "name,params,destructive",
    [
        ("end_turn", {}, True),
        ("restart_game", {}, True),
        ("unit_action", {"action": "delete"}, False),
        ("city_action", {"action": "raze"}, False),
        ("send_diplomatic_action", {"action": "DENOUNCE"}, False),
        ("send_diplomatic_action", {"action": "DECLARE_FORMAL_WAR"}, False),
        ("send_diplomatic_action", {"action": "DECLARE_WAR"}, False),
        ("propose_trade", {"mode": "send"}, False),
        ("propose_trade", {}, False),
        ("reject_great_person", {}, False),
    ],
)
def test_blocked(name, params, destructive):
    r = Rails()
    assert r.block_reason(name, params, destructive)
    assert Rails(allow_destructive=True).block_reason(name, params, destructive) is None


@pytest.mark.parametrize(
    "name,params",
    [
        ("unit_action", {"action": "fortify"}),
        ("city_action", {"action": "attack"}),
        ("send_diplomatic_action", {"action": "DECLARE_FRIENDSHIP"}),
        ("propose_trade", {"mode": "test"}),
        ("purchase_item", {}),
    ],
)
def test_allowed(name, params):
    assert Rails().block_reason(name, params, False) is None


def test_spending_classification():
    assert is_spending("purchase_item", {"item_name": "X"})
    assert not is_spending("purchase_item", {"yield_type": "YIELD_FAITH"})
    assert is_spending("purchase_tile", {})
    assert is_spending("upgrade_unit", {})
    assert is_spending("send_diplomatic_action", {"action": "RESIDENT_EMBASSY"})
    assert not is_spending("send_diplomatic_action", {"action": "DENOUNCE"})
    assert not is_spending("unit_action", {})
    assert fixed_price("send_diplomatic_action", {"action": "DIPLOMATIC_DELEGATION"}) == 25
    assert fixed_price("send_diplomatic_action", {"action": "RESIDENT_EMBASSY"}) == 50
    assert fixed_price("purchase_item", {}) is None


def test_cap_reason():
    r = Rails(gold_cap=100)
    assert r.cap_reason(100) is None
    assert r.cap_reason(101)
    r.add_spend(60)
    assert r.cap_reason(40) is None and r.cap_reason(41)
    assert r.cap_reason(None) is None
    r.add_spend(40)
    assert r.cap_reason(None)
    assert Rails(gold_cap=None).cap_reason(10**9) is None


def test_result_head():
    assert result_head("a\nb") == "a"
    assert result_head("x" * 500) == "x" * 160
    assert result_head("") == ""


def test_prune_pre_saves(tmp_path):
    for i in range(5):
        p = tmp_path / f"0_MCPPRE_{i:04d}.Civ6Save"
        p.write_text("x")
        os.utime(p, (100 + i, 100 + i))
    (tmp_path / "0_MCP_0001.Civ6Save").write_text("x")
    # current save not yet on disk: keep 2 existing + the pending one
    removed = prune_pre_saves(tmp_path, keep=3, current="0_MCPPRE_0009")
    assert sorted(removed) == [f"0_MCPPRE_{i:04d}.Civ6Save" for i in range(3)]
    # current already on disk
    prune_pre_saves(tmp_path, keep=3, current="0_MCPPRE_0003")
    assert sorted(p.name for p in tmp_path.glob("0_MCPPRE_*")) == [
        "0_MCPPRE_0003.Civ6Save",
        "0_MCPPRE_0004.Civ6Save",
    ]
    assert (tmp_path / "0_MCP_0001.Civ6Save").exists()


# -- through the dispatcher -----------------------------------------------------


def begin(disp, st, **kw):
    kw.setdefault("run_id", "t")
    r = asyncio.run(disp.handle(req("begin_script", **kw), st))
    assert r["ok"]


def tool(disp, st, name, **params):
    return asyncio.run(disp.handle(req("tool", name=name, params=params), st))


def end(disp, st):
    return asyncio.run(disp.handle(req("end_script"), st))["result"]


def test_no_rails_without_begin(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    assert tool(disp, st, "end_turn", tactical="t")["ok"]
    assert tool(disp, st, "unit_action", unit_id=1, action="delete")["ok"]


def test_destructive_refused_and_recorded(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st)
    for name, params in [
        ("end_turn", {"tactical": "t"}),
        ("restart_game", {}),
        ("unit_action", {"unit_id": 1, "action": "delete"}),
        ("city_action", {"city_id": 1, "action": "raze"}),
        ("send_diplomatic_action", {"other_player_id": 2, "action": "DENOUNCE"}),
        ("propose_trade", {"other_player_id": 2}),
        ("reject_great_person", {"individual_id": 3}),
    ]:
        r = tool(disp, st, name, **params)
        assert not r["ok"] and r["kind"] == "refused", name
    assert app.calls == []
    res = end(disp, st)
    assert len(res["refused"]) == 7 and res["actions"] == []
    assert st.rails is None
    assert tool(disp, st, "unit_action", unit_id=1, action="delete")["ok"]


def test_allow_destructive(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, allow_destructive=True)
    assert tool(disp, st, "unit_action", unit_id=1, action="delete")["ok"]
    assert tool(disp, st, "propose_trade", other_player_id=2, mode="test")["ok"]


def test_actions_recorded_reads_not(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st)
    tool(disp, st, "get_thing")
    tool(disp, st, "unit_action", unit_id=5, action="fortify")
    res = end(disp, st)
    assert res["actions"] == [
        {
            "name": "unit_action",
            "params": {"unit_id": 5, "action": "fortify"},
            "result_head": "did fortify",
        }
    ]


def test_dry_run(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, dry_run=True)
    r = tool(disp, st, "unit_action", unit_id=5, action="fortify")
    assert r["result"] == "DRY-RUN: would call unit_action(unit_id=5, action='fortify')"
    assert tool(disp, st, "get_thing", x=4)["result"] == "thing 4"
    q = asyncio.run(disp.handle(req("query", method="get_units"), st))
    assert q["ok"]
    assert app.calls == [("get_thing", 4)]
    ro = asyncio.run(disp.handle(req("lua", code="a", context="ingame", readonly=True), st))
    assert ro["ok"]
    rw = asyncio.run(disp.handle(req("lua", code="b", context="ingame", readonly=False), st))
    assert not rw["ok"] and rw["kind"] == "refused"
    assert app.game.conn.write == ["a"]
    res = end(disp, st)
    assert res["dry_run_calls"] == [
        {"name": "unit_action", "params": {"unit_id": 5, "action": "fortify"}}
    ]
    assert res["actions"] == [] and len(res["refused"]) == 1


def test_gold_cap_uses_known_price(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, gold_cap=150)
    buy = dict(city_id=1, item_type="BUILDING", item_name="BUILDING_LIBRARY")
    assert tool(disp, st, "purchase_item", **buy)["ok"]  # 120 <= 150
    assert app.game.gold == 380
    r = tool(disp, st, "purchase_item", **buy)  # 120 + 120 > 150
    assert not r["ok"] and r["kind"] == "refused" and "gold cap" in r["error"]
    assert st.rails.gold_spent == 120
    res = end(disp, st)
    assert res["gold_spent"] == 120 and len(res["refused"]) == 1
    assert len(app.calls) == 1


def test_gold_cap_unknown_price_measures_actual(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, gold_cap=100)
    unknown = dict(city_id=1, item_type="UNIT", item_name="UNIT_SCOUT")  # price 80, not listed
    assert tool(disp, st, "purchase_item", **unknown)["ok"]
    assert st.rails.gold_spent == 80
    assert tool(disp, st, "purchase_item", **unknown)["ok"]  # 80 < 100, unknown price
    assert st.rails.gold_spent == 160
    r = tool(disp, st, "purchase_item", **unknown)
    assert r["kind"] == "refused"


def test_gold_cap_fixed_delegation_price(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, gold_cap=40)
    r = tool(disp, st, "send_diplomatic_action", other_player_id=2, action="RESIDENT_EMBASSY")
    assert r["kind"] == "refused"
    assert tool(disp, st, "send_diplomatic_action", other_player_id=2, action="DIPLOMATIC_DELEGATION")["ok"]
    # delegation fake spends no gold, so measured spend is 0
    assert st.rails.gold_spent == 0


def test_no_cap_no_overview_calls(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st)
    assert tool(disp, st, "purchase_item", city_id=1, item_type="UNIT", item_name="UNIT_SCOUT")["ok"]
    assert st.rails.gold_spent == 0


def test_rails_are_per_connection(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    a, b = ConnState(), ConnState()
    begin(disp, a)
    assert not tool(disp, a, "end_turn", tactical="t")["ok"]
    assert tool(disp, b, "end_turn", tactical="t")["ok"]


# -- review round -------------------------------------------------------------


@pytest.mark.parametrize("mode", ["send", "TEST", "", "Test", " test"])
def test_propose_trade_only_exact_test_mode(tmp_path, mode):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st)
    r = tool(disp, st, "propose_trade", other_player_id=2, mode=mode)
    assert r["kind"] == "refused" and app.calls == []


def test_propose_trade_test_mode_allowed_and_free(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, gold_cap=1)
    assert tool(disp, st, "propose_trade", other_player_id=2, mode="test", offer_gold=900)["ok"]
    assert st.rails.gold_spent == 0


def test_propose_trade_offer_gold_is_spending(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, allow_destructive=True, gold_cap=100)
    r = tool(disp, st, "propose_trade", other_player_id=2, mode="send", offer_gold=150)
    assert r["kind"] == "refused" and "gold cap" in r["error"]
    assert tool(disp, st, "propose_trade", other_player_id=2, mode="send", offer_gold=60)["ok"]
    assert st.rails.gold_spent == 60
    assert not is_spending("propose_trade", {"mode": "send", "offer_gold": 0})
    assert fixed_price("propose_trade", {"offer_gold": 60}) == 60


@pytest.mark.parametrize("accept", [True, "true", "1"])
def test_respond_to_trade_accept_blocked(tmp_path, accept):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st)
    r = tool(disp, st, "respond_to_trade", other_player_id=2, accept=accept)
    assert r["kind"] == "refused" and app.calls == []


def test_respond_to_trade_reject_and_allow_destructive(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st)
    assert tool(disp, st, "respond_to_trade", other_player_id=2, accept=False)["ok"]
    end(disp, st)
    begin(disp, st, allow_destructive=True)
    assert tool(disp, st, "respond_to_trade", other_player_id=2, accept=True)["ok"]


def test_policy_change_counts_as_spending(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, gold_cap=40)
    assert is_spending("set_policies", {}) and is_spending("change_government", {})
    assert tool(disp, st, "set_policies", assignments="0=POLICY_X")["ok"]
    assert st.rails.gold_spent == 30
    assert tool(disp, st, "set_policies", assignments="0=POLICY_Y")["ok"]  # 30 < 40, unknown price
    assert st.rails.gold_spent == 60
    r = tool(disp, st, "set_policies", assignments="0=POLICY_Z")
    assert r["kind"] == "refused"


def test_dry_run_refuses_any_context_write_lua(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, dry_run=True)
    for ctx in ("gamecore", "ingame"):
        r = asyncio.run(
            disp.handle(req("lua", code="x", context=ctx, readonly=False), st)
        )
        assert r["kind"] == "refused", ctx
    assert app.game.conn.read == [] and app.game.conn.write == []


def test_write_lua_allowed_outside_dry_run(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st)
    r = asyncio.run(disp.handle(req("lua", code="x", context="gamecore", readonly=False), st))
    assert r["ok"] and app.game.conn.read == ["x"]
    assert [a["name"] for a in end(disp, st)["actions"]] == ["q.lua"]


def test_accepted_trade_counts_as_spending():
    from civ_mcp.scripting.rails import is_spending

    assert is_spending("respond_to_trade", {"other_player_id": 1, "accept": True})
    assert is_spending("respond_to_trade", {"other_player_id": 1, "accept": "true"})
    assert not is_spending("respond_to_trade", {"other_player_id": 1, "accept": False})
