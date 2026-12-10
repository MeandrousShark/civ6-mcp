"""Exceptions shared by the scripting client, daemon and helpers."""

from __future__ import annotations


class Abort(Exception):
    """Stop the current guarded chain (one unit or one task) and report why.

    Raised by script guards when the game state is not what the plan assumed.
    ``Civ.chain`` catches it, records it and lets the rest of the script run.
    """


class RailsRefused(Exception):
    """A safety rail blocked a call (destructive action, gold cap, dry-run lua)."""


class DaemonError(Exception):
    """The daemon returned an error, or could not be reached."""
