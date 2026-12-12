"""Read the space race (projects done per civ), working around Lua state quirks.

``GetNumProjectsAdvanced`` is missing from some Lua states (seen live on the
default InGame state), so the query falls back to the other states the tuner
lists and remembers the first one that returns real project flags.
"""

from __future__ import annotations

import logging
import time

from civ_mcp import lua as lq

log = logging.getLogger(__name__)

# Retry the state scan this often after every state came back unknown.
RESCAN_AFTER_S = 300.0


async def fetch_space_race(conn) -> list[dict]:
    """Return parsed SPACEDONE rows, flags known when any state can read them."""
    code = lq.build_space_race_query()
    cached = getattr(conn, "_space_state", None)
    if isinstance(cached, int):
        try:
            rows = lq.parse_space_race(await conn.execute_in_state(cached, code))
            if rows and lq.space_flags_known(rows):
                return rows
        except Exception:
            log.warning("Cached space state %s failed", cached, exc_info=True)
        conn._space_state = None

    rows = lq.parse_space_race(await conn.execute_write(code))
    if not rows or lq.space_flags_known(rows):
        return rows

    failed_at = getattr(conn, "_space_scan_failed_at", None)
    if failed_at is not None and time.monotonic() - failed_at < RESCAN_AFTER_S:
        return rows
    skip = {getattr(conn, "gamecore_index", None), getattr(conn, "ingame_index", None)}
    for idx in dict(getattr(conn, "lua_states", {}) or {}):
        if idx in skip:
            continue
        try:
            alt = lq.parse_space_race(await conn.execute_in_state(idx, code))
        except Exception:
            log.warning("Space race read failed in Lua state %s", idx, exc_info=True)
            continue
        if alt and lq.space_flags_known(alt):
            log.info("Space race read from Lua state %s", idx)
            conn._space_state = idx
            return alt
    log.warning("Space race project flags unknown in every Lua state")
    conn._space_scan_failed_at = time.monotonic()
    return rows
