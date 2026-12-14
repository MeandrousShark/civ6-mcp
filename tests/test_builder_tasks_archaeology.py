"""get_builder_tasks labels antiquity sites and shipwrecks as Archaeologist targets."""

from __future__ import annotations

import civ_mcp.lua as lq
from civ_mcp.narrate import narrate_builder_tasks
from civ_mcp.scripting import orders
from test_scripting_orders import FakeCiv, _plan, _report
from test_tile_swap_and_builder_tasks import _runtime


def test_scan_labels_artifacts_including_water():
    lua, lines = _runtime()
    lua.execute(
        """
        GameInfo.Resources[5] = {ResourceType = "RESOURCE_ANTIQUITY_SITE", ResourceClassType = "RESOURCECLASS_ARTIFACT"}
        GameInfo.Resources[6] = {ResourceType = "RESOURCE_SHIPWRECK", ResourceClassType = "RESOURCECLASS_ARTIFACT"}
        local a = AddCity(1, "Aquileia", 0, 0)
        AddPlot(1, 0, {city = a, res = 5})
        AddPlot(0, 2, {city = a, res = 6, water = true})
        -- someone else's antiquity site: not ours to list
        AddPlot(2, 0, {city = a, res = 5, owner = 3})
        """
    )
    lua.execute(lq.build_builder_tasks_query())
    tasks = sorted(ln for ln in lines if ln.startswith("TASK|"))
    assert tasks == [
        "TASK|archaeology|0,2|ARCHAEOLOGIST|SHIPWRECK|artifact|Aquileia|-1|999",
        "TASK|archaeology|1,0|ARCHAEOLOGIST|ANTIQUITY_SITE|artifact|Aquileia|-1|999",
    ]


def _parsed():
    return lq.parse_builder_tasks(
        [
            "TASK|archaeology|1,0|ARCHAEOLOGIST|ANTIQUITY_SITE|artifact|Aquileia|-1|999",
            "TASK|high|3,3|IMPROVEMENT_FARM|WHEAT|bonus|Aquileia|10|2",
            "BUILDER|10|10|3,4|3|2.0",
        ]
    )


def test_narration_keeps_them_out_of_builder_work():
    out = narrate_builder_tasks(*_parsed())
    assert "(1 tasks, 1 idle builders)" in out
    assert "ARCHAEOLOGIST TARGETS (antiquity sites/shipwrecks, not builder work):" in out
    assert "(1,0) ANTIQUITY_SITE [Aquileia]" in out


def test_standing_orders_skip_them(tmp_path):
    tasks, builders = _parsed()
    civ = FakeCiv(tasks=[t.__dict__ for t in tasks], builders=[b.__dict__ for b in builders])
    orders.apply_standing_orders(civ, _plan(tmp_path), report=_report())
    moves = [c[1] for c in civ.calls if c[0] == "unit_action"]
    assert moves == [{"unit_id": 10, "action": "move", "target_x": 3, "target_y": 3}]
