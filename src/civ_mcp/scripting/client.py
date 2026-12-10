"""Sync client for scripts: talks to the daemon over its unix socket.

Stdlib only. One persistent connection per ``Civ`` instance.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from civ_mcp.scripting import paths
from civ_mcp.scripting.errors import Abort, DaemonError, RailsRefused


class Obj(dict):
    """Dict with attribute access (``unit.hp``); built by ``wrap``."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def wrap(value: Any) -> Any:
    if isinstance(value, dict):
        return Obj({k: wrap(v) for k, v in value.items()})
    if isinstance(value, list):
        return [wrap(v) for v in value]
    return value


class Civ:
    def __init__(self, sock_path: str | Path | None = None, timeout: float = 900) -> None:
        self.sock_path = str(sock_path) if sock_path else str(paths.socket_path())
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = b""
        self._next_id = 1
        self.aborted: list[dict[str, str]] = []
        self.script_result: dict[str, Any] | None = None

    # -- transport ---------------------------------------------------------

    def _connect(self) -> socket.socket:
        if self._sock is None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(self.timeout)
            try:
                s.connect(self.sock_path)
            except OSError as e:
                s.close()
                raise DaemonError(
                    f"cannot reach daemon at {self.sock_path}: {e}. "
                    "Start it with `civ daemon start`."
                ) from e
            self._sock = s
            self._buf = b""
        return self._sock

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self) -> Civ:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _readline(self, sock: socket.socket) -> bytes:
        while b"\n" not in self._buf:
            chunk = sock.recv(1 << 16)
            if not chunk:
                raise ConnectionError("daemon closed the connection")
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        return line

    def call(self, op: str, **fields: Any) -> Any:
        """Send one request; return the decoded result or raise."""
        sock = self._connect()
        rid = self._next_id
        self._next_id += 1
        payload = json.dumps({"id": rid, "op": op, **fields}).encode() + b"\n"
        try:
            sock.sendall(payload)
            resp = json.loads(self._readline(sock))
        except (OSError, ValueError) as e:
            self.close()
            raise DaemonError(f"daemon connection failed during {op}: {e}") from e
        if not resp.get("ok"):
            err = resp.get("error", "unknown error")
            if resp.get("kind") == "refused":
                raise RailsRefused(err)
            raise DaemonError(f"[{resp.get('kind', 'error')}] {err}")
        return resp.get("result")

    # -- api ---------------------------------------------------------------

    def ping(self) -> Obj:
        return wrap(self.call("ping"))

    def tools(self) -> list[Obj]:
        return wrap(self.call("tools"))

    def tool(self, name: str, **params: Any) -> str:
        clean = {k: v for k, v in params.items() if v is not None}
        return self.call("tool", name=name, params=clean)

    def q(self, method: str, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v is not None}
        return wrap(self.call("query", method=method, params=clean))

    def lua(self, code: str, context: str = "gamecore", readonly: bool = True) -> list[str]:
        return self.call("lua", code=code, context=context, readonly=readonly)

    def identity(self) -> Obj:
        return wrap(self.call("identity"))

    def overview(self) -> Obj:
        return self.q("get_game_overview")

    def units(self) -> list[Obj]:
        return self.q("get_units")

    def cities(self) -> list[Obj]:
        return self.q("get_cities")[0]

    def threats(self) -> list[Obj]:
        return self.q("get_threat_scan")

    def builder_tasks(self) -> Obj:
        tasks, builders = self.q("get_builder_tasks")
        return Obj({"tasks": tasks, "builders": builders})

    def snapshot(self) -> Obj:
        return wrap(self.call("snapshot")["report"])

    def snapshot_text(self) -> str:
        return self.call("snapshot")["text"]

    def save(self, label: str = "") -> str:
        return self.call("save", label=label)

    def begin_script(
        self,
        dry_run: bool = False,
        gold_cap: int | None = None,
        allow_destructive: bool = False,
        run_id: str = "",
    ) -> None:
        self.aborted = []
        self.script_result = None
        self.call(
            "begin_script",
            dry_run=dry_run,
            gold_cap=gold_cap,
            allow_destructive=allow_destructive,
            run_id=run_id,
        )

    def end_script(self) -> Obj:
        self.script_result = self.call("end_script")
        return wrap(self.script_result)

    def shutdown(self) -> None:
        self.call("shutdown")
        self.close()

    @contextmanager
    def chain(self, label: str) -> Iterator[None]:
        """Guard one unit or task: a failure is recorded and the script goes on."""
        try:
            yield
        except (Abort, RailsRefused, DaemonError) as e:
            self.aborted.append({"label": label, "error": str(e)})
            print(f"ABORT {label}: {e}")

    def report(self) -> str:
        res = self.script_result or {}
        actions = res.get("actions", [])
        refused = res.get("refused", [])
        dry = res.get("dry_run_calls", [])
        lines = [f"actions: {len(actions)}"]
        for a in actions:
            lines.append(f"  {a['name']}: {a.get('result_head', '')}")
        if self.aborted:
            lines.append(f"aborted chains: {len(self.aborted)}")
            for a in self.aborted:
                lines.append(f"  {a['label']}: {a['error']}")
        if refused:
            lines.append(f"refused: {len(refused)}")
            for r in refused:
                lines.append(f"  {r['name']}: {r['reason']}")
        if res.get("gold_spent"):
            lines.append(f"gold spent: {res['gold_spent']}")
        if dry:
            lines.append(f"dry-run calls: {len(dry)}")
            for d in dry:
                args = ", ".join(f"{k}={v!r}" for k, v in d["params"].items())
                lines.append(f"  {d['name']}({args})")
        return "\n".join(lines)
