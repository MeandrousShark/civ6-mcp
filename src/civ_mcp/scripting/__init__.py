"""Scripted play: a daemon that holds the game connection, and a client for scripts.

Typical script::

    from civ_mcp.scripting import Civ, Abort

    civ = Civ()
    for u in civ.units():
        with civ.chain(f"fortify {u.name}"):
            civ.tool("unit_action", unit_id=u.unit_id, action="fortify")
"""

from civ_mcp.scripting.errors import Abort, DaemonError, RailsRefused

__all__ = ["Abort", "Civ", "DaemonError", "RailsRefused"]


def __getattr__(name: str):
    # Lazy so importing the package doesn't pull in the client's socket code.
    if name == "Civ":
        from civ_mcp.scripting.client import Civ

        return Civ
    raise AttributeError(name)
