"""Filesystem locations for the scripting daemon, plans and snapshots."""

from __future__ import annotations

import os
from pathlib import Path

STATE_DIR_ENV = "CIV_SCRIPTING_DIR"
SOCKET_ENV = "CIV_DAEMON_SOCK"


def state_dir(create: bool = True) -> Path:
    env = os.environ.get(STATE_DIR_ENV)
    d = Path(env).expanduser() if env else Path.home() / ".civ6-mcp" / "scripting"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def socket_path() -> Path:
    env = os.environ.get(SOCKET_ENV)
    if env:
        return Path(env).expanduser()
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "civ6-mcp" / "daemon.sock"
    return state_dir() / "daemon.sock"


def pid_path(sock: Path | str | None = None) -> Path:
    base = Path(sock) if sock else socket_path()
    return base.parent / "daemon.pid"


def log_path() -> Path:
    return state_dir() / "daemon.log"


def calls_path() -> Path:
    return state_dir() / "calls.jsonl"


def snapshots_dir() -> Path:
    d = state_dir() / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def plan_path(game_id: str) -> Path:
    return state_dir() / f"plan_{game_id}.json"
