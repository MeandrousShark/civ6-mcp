"""Promotion Lua must heal like the engine does, not to full HP."""

from civ_mcp.lua.governance import build_promote_unit


def test_promote_heals_by_game_parameter_not_to_full():
    lua = build_promote_unit(3, "PROMOTION_TORTOISE")
    assert "SetDamage(0)" not in lua
    assert 'GlobalParameters["EXPERIENCE_PROMOTE_HEALED"]' in lua
    assert "math.max(0, unit:GetDamage() - heal)" in lua
