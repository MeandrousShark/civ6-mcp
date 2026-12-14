"""levy_military is priced before it runs, and refused under a cap when unpriceable."""

from __future__ import annotations

from civ_mcp.scripting.daemon import ConnState
from civ_mcp.scripting.rails import Rails
from test_scripting_rails import begin, tool
from test_scripting_fakes import make_dispatcher


def test_levy_over_remaining_cap_is_refused(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, gold_cap=150)
    r = tool(disp, st, "levy_military", player_id=9)  # costs 200
    assert r["kind"] == "refused" and "this costs 200" in r["error"]
    assert app.calls == []


def test_levy_within_cap_runs(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    st = ConnState()
    begin(disp, st, gold_cap=250)
    assert tool(disp, st, "levy_military", player_id=9)["ok"]
    assert st.rails.gold_spent == 200


def test_unpriceable_levy_fails_closed_under_cap(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    app.game.levy_cost = None
    st = ConnState()
    begin(disp, st, gold_cap=10_000)
    r = tool(disp, st, "levy_military", player_id=9)
    assert r["kind"] == "refused" and "price could not be read" in r["error"]
    assert app.calls == []


def test_unpriceable_levy_runs_without_cap(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    app.game.levy_cost = None
    st = ConnState()
    begin(disp, st)
    assert tool(disp, st, "levy_military", player_id=9)["ok"]


def test_cap_reason_required():
    assert Rails(gold_cap=None).cap_reason(None, required=True) is None
    assert Rails(gold_cap=5).cap_reason(None, required=False) is None
    assert "could not be read" in Rails(gold_cap=5).cap_reason(None, required=True)


def test_levy_charged_at_price_when_gold_read_fails(tmp_path):
    disp, app = make_dispatcher(tmp_path)
    app.game.levy_breaks_overview = True
    st = ConnState()
    begin(disp, st, gold_cap=300)
    assert tool(disp, st, "levy_military", player_id=9)["ok"]
    assert st.rails.gold_spent == 200  # not 0
    app.game.overview_fails = False
    r = tool(disp, st, "levy_military", player_id=9)  # 200 + 200 > 300
    assert r["kind"] == "refused"
