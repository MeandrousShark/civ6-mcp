"""get_trade_destinations: the domestic header says yields go to the origin city."""

from __future__ import annotations

import civ_mcp.lua as lq
from civ_mcp.narrate import narrate_trade_destinations


def test_domestic_header_says_yields_go_to_origin_city():
    dests = [
        lq.TradeDestination(
            city_name="Ostia", owner_name="Domestic", x=3, y=4, is_domestic=True,
            origin_yields="Food:2 Prod:1",
        ),
        lq.TradeDestination(
            city_name="Sydney", owner_name="Australia", x=9, y=9, is_domestic=False,
        ),
    ]
    out = narrate_trade_destinations(dests)
    assert "Domestic (food + production to origin city):" in out
    assert "to destination" not in out
    assert "International (gold to origin):" in out
