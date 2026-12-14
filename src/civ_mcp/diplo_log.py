"""Watch the game's DiplomacyManager.csv for AI session requests that never start.

When a session we closed too early leaves an AI-requested session queued
toward us, the log shows the request ("Requesting Session (B)", then
"Adding to pending") but never "Processing Statement" for it, and that AI's
next turn hangs. Normal AI requests are processed within the same turn.

Row format (one per line, header first):
``Game Turn, From, To, Initiator, Type, SubType, Response, Message``

The log lives in the game's user data folder, whose location depends on the
platform (and on Proton on Linux). ``CIV_MCP_DIPLOMACY_LOG`` overrides it.
Everything here fails safe: a missing or unreadable log just means no
evidence from this source.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

LOG_ENV = "CIV_MCP_DIPLOMACY_LOG"
LOG_NAME = "DiplomacyManager.csv"
_GAME_DIR = "Sid Meier's Civilization VI"
_STEAM_APP_ID = "289070"
_MAX_READ_BYTES = 1_000_000

_REQUEST_B = "Requesting Session (B)"
_PENDING = "Adding to pending"
_PROCESSING = "Processing Statement"


@dataclass(frozen=True)
class QueuedRequest:
    turn: int
    from_player: int
    statement: str


@dataclass(frozen=True)
class PendingStatement:
    """An AI statement toward us that was queued and never processed."""

    turn: int
    from_player: int
    statement: str
    subtype: str
    response: str


def candidate_log_paths(
    platform: str | None = None, home: Path | None = None
) -> list[Path]:
    """Where DiplomacyManager.csv usually is, for the given platform."""
    platform = platform or sys.platform
    home = home or Path.home()
    if platform == "win32":
        return [home / "Documents" / "My Games" / _GAME_DIR / "Logs" / LOG_NAME]
    if platform == "darwin":
        return [
            home / "Library" / "Application Support" / _GAME_DIR / _GAME_DIR / "Logs" / LOG_NAME
        ]
    proton_tail = (
        Path("steamapps")
        / "compatdata"
        / _STEAM_APP_ID
        / "pfx"
        / "drive_c"
        / "users"
        / "steamuser"
        / "AppData"
        / "Local"
        / "Firaxis Games"
        / _GAME_DIR
        / "Logs"
        / LOG_NAME
    )
    return [
        home / ".local" / "share" / "Steam" / proton_tail,
        home / ".steam" / "steam" / proton_tail,
        home / ".steam" / "root" / proton_tail,
        home / ".local" / "share" / "aspyr-media" / _GAME_DIR / _GAME_DIR / "Logs" / LOG_NAME,
    ]


def find_log_path(
    environ: dict[str, str] | None = None,
    platform: str | None = None,
    home: Path | None = None,
) -> Path | None:
    """The log to read: the env override, else the newest existing candidate."""
    env = os.environ if environ is None else environ
    override = (env.get(LOG_ENV) or "").strip()
    if override:
        path = Path(override).expanduser()
        return path if path.is_file() else None
    found: list[tuple[float, Path]] = []
    for path in candidate_log_paths(platform, home):
        try:
            if path.is_file():
                found.append((path.stat().st_mtime, path))
        except OSError:
            continue
    return max(found)[1] if found else None


def unprocessed_requests(text: str, me: int, turn: int) -> list[QueuedRequest]:
    """AI-initiated sessions toward ``me`` queued but never processed on ``turn``.

    An AI request shows as a "Requesting Session (B)" row, then "Adding to
    pending" with the AI as initiator, and a "Processing Statement" row once
    the game starts it. Rows between two AIs and our own sessions are skipped.
    """
    requested: set[tuple[int, str]] = set()
    pending: dict[tuple[int, str], QueuedRequest] = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",", 7)]
        if len(parts) < 8:
            continue
        try:
            row_turn, frm, to, initiator = (int(p) for p in parts[:4])
        except ValueError:
            continue
        statement, response, message = parts[4], parts[6], parts[7]
        if to != me or frm == me:
            continue
        key = (frm, statement)
        if message == _REQUEST_B:
            requested.add(key)
        elif (
            message == _PENDING
            and initiator == frm
            and response == "INITIAL"
            and key in requested
        ):
            pending.setdefault(key, QueuedRequest(row_turn, frm, statement))
        elif message == _PROCESSING and initiator == frm:
            pending.pop(key, None)
            requested.discard(key)
    return [r for r in pending.values() if r.turn == turn]


def pending_ai_statements(text: str, me: int, turn: int) -> list[PendingStatement]:
    """AI statements toward ``me`` logged "Adding to pending" and never processed.

    A "Processing Statement" row clears a pending row only when both have the
    same turn, sender, receiver, initiator, type, subtype and response (the
    game logs one of each per statement, and processes them in order), so a
    row of another turn or exchange can't cancel it. A reply the AI sends that
    stays pending after the deal was proposed (seen live, T125) is never
    processed by the game, and the AI turn then hangs. Only rows of ``turn``
    are returned. AI session requests (INITIAL, with a "Requesting Session
    (B)" row) are covered by ``unprocessed_requests`` and skipped here; rows
    we send and rows between two AIs are skipped.
    """
    waiting: dict[tuple, int] = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",", 7)]
        if len(parts) < 8:
            continue
        try:
            row_turn, frm, to, initiator = (int(p) for p in parts[:4])
        except ValueError:
            continue
        # Replies to an exchange we started (initiator = us); statements an AI
        # opened toward us wait for our answer by design.
        if to != me or frm == me or initiator != me:
            continue
        statement, subtype, response, message = parts[4], parts[5], parts[6], parts[7]
        key = (row_turn, frm, to, initiator, statement, subtype, response)
        if message == _PENDING and response != "INITIAL":
            waiting[key] = waiting.get(key, 0) + 1
        elif message == _PROCESSING and waiting.get(key):
            waiting[key] -= 1
    return [
        PendingStatement(key[0], key[1], key[4], key[5], key[6])
        for key, count in waiting.items()
        for _ in range(count)
        if key[0] == turn
    ]


def describe_pending(rows: list[PendingStatement]) -> str:
    return "; ".join(
        f"player {r.from_player} {r.statement} {r.subtype}/{r.response} on turn {r.turn}"
        for r in rows
    )


class DiplomacyLogWatch:
    """Reads only what the game appended to the log since the last ``mark``."""

    def __init__(self, path: Path | None = None) -> None:
        self._fixed_path = path
        self._offset = 0
        self._marked_path: Path | None = None
        self.ever_marked = False  # False until the first mark (process start)

    def _path(self) -> Path | None:
        return self._fixed_path if self._fixed_path is not None else find_log_path()

    def mark(self) -> None:
        """Ignore everything already in the log (call at start and after a load).

        The offset belongs to the file it was taken from; if the log that is
        found later is a different file, the next read re-marks instead.
        """
        path = self._path()
        self._marked_path = path
        self.ever_marked = True
        try:
            self._offset = path.stat().st_size if path else 0
        except OSError:
            self._offset = 0

    def _new_text(self, whole: bool = False) -> str | None:
        """What the game appended since ``mark``; None when it can't be read.

        ``whole`` reads the log's tail regardless of the mark.
        """
        path = self._path()
        if path is None:
            return None
        if not whole and path != self._marked_path:
            self.mark()
            return None
        try:
            size = path.stat().st_size
            if not whole and size < self._offset:
                self._offset = size
                return None
            start = max(0 if whole else self._offset, size - _MAX_READ_BYTES)
            with open(path, "rb") as fh:
                fh.seek(start)
                data = fh.read()
        except OSError:
            log.debug("Diplomacy log unreadable", exc_info=True)
            return None
        return data.decode("utf-8", errors="replace")

    def unprocessed_requests(self, me: int, turn: int) -> list[QueuedRequest]:
        """Queued AI requests seen since ``mark``; [] when the log can't be read."""
        text = self._new_text()
        return [] if text is None else unprocessed_requests(text, me, turn)

    def pending_ai_statements(
        self, me: int, turn: int, whole: bool = False
    ) -> list[PendingStatement]:
        """Unprocessed AI statements seen since ``mark`` (or in the whole log
        tail with ``whole``); [] when unreadable."""
        text = self._new_text(whole)
        return [] if text is None else pending_ai_statements(text, me, turn)
