"""Long-lived daemon: one game connection, tools exposed over a unix socket.

Wire format is newline-delimited JSON, one response line per request line.
``Dispatcher`` holds all behaviour and needs no sockets, so tests drive it
directly with a fake app. ``run_server`` wires it to a unix socket.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import inspect
import json
import logging
import os
import signal
import time
import types
import typing
from collections.abc import Callable, Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from civ_mcp import game_lifecycle, heartbeat
from civ_mcp.autosave import saves_work_on_this_platform
from civ_mcp.city_ref import as_city_id
from civ_mcp.connection import LuaError
from civ_mcp.scripting import paths
from civ_mcp.scripting.errors import DaemonError, RailsRefused
from civ_mcp.scripting.rails import (
    PRE_SAVE_PREFIX,
    PRICE_REQUIRED,
    Rails,
    fixed_price,
    is_spending,
    prune_pre_saves,
)

log = logging.getLogger(__name__)

REFLECTION_KEYS = ("tactical", "strategic", "tooling", "planning", "hypothesis")
QUERY_PREFIXES = ("get_", "list_", "check_")
QUERY_EXCLUDED = frozenset({"get_diary_snapshot"})
LOCKED_OPS = frozenset({"tool", "query", "lua", "snapshot", "save", "identity"})
STREAM_LIMIT = 1 << 26
PRE_SAVE_SKIPPED = (
    "pre-script save skipped on this platform; "
    "rollback point is the game's latest AutoSave"
)


def is_read_only(tool: Any) -> bool:
    """Annotated read-only, or named like a query (some get_* lack the hint)."""
    ann = getattr(tool, "annotations", None)
    return bool(getattr(ann, "read_only_hint", False)) or tool.name.startswith(
        ("get_", "list_")
    )


class ParamError(ValueError):
    """Bad op or tool parameters."""


# --------------------------------------------------------------------------
# JSON and parameter helpers
# --------------------------------------------------------------------------


def to_jsonable(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, enum.Enum):
        return to_jsonable(obj.value)
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    return str(obj)


def _hints(fn: Callable[..., Any]) -> dict[str, Any]:
    try:
        return typing.get_type_hints(fn)
    except Exception:
        return {}


def _type_name(hint: Any) -> str:
    if hint is inspect.Parameter.empty:
        return "any"
    if isinstance(hint, type):
        return hint.__name__
    return str(hint).replace("typing.", "")


def _coerce_value(value: Any, hint: Any, name: str) -> Any:
    if value is None or hint is inspect.Parameter.empty:
        return value
    origin = typing.get_origin(hint)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(hint) if a is not type(None)]
        if len(args) == 1:
            return _coerce_value(value, args[0], name)
        last: Exception | None = None
        for a in args:
            try:
                return _coerce_value(value, a, name)
            except ParamError as e:
                last = e
        raise last or ParamError(f"bad value for {name}")
    if hint is bool:
        if isinstance(value, str):
            v = value.strip().lower()
            if v in ("true", "1", "yes", "on"):
                return True
            if v in ("false", "0", "no", "off"):
                return False
            raise ParamError(f"{name}: expected bool, got {value!r}")
        return bool(value)
    if hint is int:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                raise ParamError(f"{name}: expected int, got {value!r}") from None
        return int(value)
    if hint is float:
        try:
            return float(value)
        except (TypeError, ValueError):
            raise ParamError(f"{name}: expected float, got {value!r}") from None
    if hint is str:
        return value if isinstance(value, str) else str(value)
    if (hint in (list, dict) or origin in (list, dict)) and isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            raise ParamError(f"{name}: expected JSON {_type_name(hint)}") from None
    return value


def coerce_params(fn: Callable[..., Any], raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and type-coerce JSON/CLI params against fn's signature."""
    sig = inspect.signature(fn)
    hints = _hints(fn)
    declared = {
        n: p
        for n, p in sig.parameters.items()
        if n not in ("ctx", "self")
        and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)
    }
    valid = ", ".join(
        n + ("" if p.default is p.empty else "?") for n, p in declared.items()
    )
    unknown = [k for k in raw if k not in declared]
    if unknown:
        raise ParamError(f"Unknown param(s) {unknown}. Valid: {valid or '(none)'}")
    missing = [
        n for n, p in declared.items() if p.default is p.empty and n not in raw
    ]
    if missing:
        raise ParamError(f"Missing required param(s) {missing}. Valid: {valid}")
    return {
        k: _coerce_value(v, hints.get(k, declared[k].annotation), k)
        for k, v in raw.items()
    }


def describe_tool(tool: Any) -> dict[str, Any]:
    fn = tool.fn
    sig = inspect.signature(fn)
    hints = _hints(fn)
    params = []
    for n, p in sig.parameters.items():
        if n in ("ctx", "self") or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        required = p.default is p.empty
        params.append(
            {
                "name": n,
                "type": _type_name(hints.get(n, p.annotation)),
                "default": None if required else to_jsonable(p.default),
                "required": required,
            }
        )
    doc = (fn.__doc__ or "").strip().splitlines()
    return {
        "name": tool.name,
        "params": params,
        "read_only": is_read_only(tool),
        "doc_first_line": doc[0].strip() if doc else "",
    }


# --------------------------------------------------------------------------
# Dispatcher
# --------------------------------------------------------------------------


class ConnState:
    """Per-connection state: the active rails, if a script is running."""

    def __init__(self) -> None:
        self.rails: Rails | None = None


class Dispatcher:
    def __init__(
        self,
        app: Any,
        tools: Iterable[Any] | dict[str, Any] | None = None,
        *,
        calls_file: Path | None = None,
        store: Any = None,
        snapshot_module: Any = None,
        save_dir: Path | str | None = None,
        heartbeat_module: Any = heartbeat,
    ) -> None:
        self.app = app
        if tools is None:
            from civ_mcp.server import mcp

            tools = mcp._tool_manager.list_tools()
        items = tools.values() if isinstance(tools, dict) else tools
        self.tools: dict[str, Any] = {t.name: t for t in items}
        self.ctx = SimpleNamespace(
            request_context=SimpleNamespace(lifespan_context=app), session=None
        )
        self._calls_file = calls_file
        self._store = store
        self._snapshot_module = snapshot_module
        self._save_dir = save_dir
        self._heartbeat = heartbeat_module
        self._bound = False
        self._lock = asyncio.Lock()
        self.stop = asyncio.Event()

    # -- plumbing ----------------------------------------------------------

    @property
    def gs(self) -> Any:
        return self.app.game

    def _snap(self) -> Any:
        if self._snapshot_module is None:
            from civ_mcp.scripting import snapshot

            self._snapshot_module = snapshot
        return self._snapshot_module

    def _get_store(self) -> Any:
        if self._store is None:
            self._store = self._snap().SnapshotStore()
        return self._store

    async def _game_id(self) -> str:
        civ, seed = await self.gs.get_game_identity()
        return f"{civ}_{seed}"

    async def _bind(self) -> None:
        """Bind logger/spatial/heartbeat to the live game, as get_game_overview does.

        Without this the log sink buffers rows and the diary is never written.
        """
        app = self.app
        logger = getattr(app, "logger", None)
        spatial = getattr(app, "spatial", None)
        try:
            ov = await self.gs.get_game_overview()
            for obj in (logger, spatial):
                if obj is not None and hasattr(obj, "set_turn"):
                    obj.set_turn(ov.turn)
        except Exception:
            log.debug("bind: overview failed", exc_info=True)
        try:
            civ, seed = await self.gs.get_game_identity()
            for obj in (logger, spatial, self._heartbeat):
                if obj is not None and hasattr(obj, "bind_game"):
                    obj.bind_game(civ, seed)
            if spatial is not None:
                self.gs.spatial = spatial
            self._bound = True
        except Exception:
            log.debug("bind: identity failed", exc_info=True)

    async def _ensure_bound(self) -> None:
        if not self._bound:
            await self._bind()

    async def _gold(self) -> float | None:
        try:
            return float((await self.gs.get_game_overview()).gold)
        except Exception:
            log.debug("gold lookup failed", exc_info=True)
            return None

    def _record_call(
        self, op: str, name: str, ms: int, st: ConnState, started: float
    ) -> None:
        turn = getattr(self.app.logger, "_turn", None)
        row = {
            "ts": started,
            "op": op,
            "name": name,
            "ms": ms,
            "via": st.rails.via if st.rails else "cli",
            "turn": turn,
        }
        try:
            f = self._calls_file or paths.calls_path()
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        except OSError:
            log.debug("calls.jsonl write failed", exc_info=True)

    async def _log(
        self, tool: str, params: dict[str, Any], result: str, ms: int, st: ConnState
    ) -> None:
        if st.rails:
            params = {**params, "_via": st.rails.via}
        try:
            await self.app.logger.log_tool_call(tool, params, result[:200], ms)
        except Exception:
            log.debug("log_tool_call failed", exc_info=True)

    # -- entry point -------------------------------------------------------

    async def handle(self, request: dict[str, Any], st: ConnState) -> dict[str, Any]:
        rid = request.get("id")
        t0 = time.monotonic()
        kind = "error"
        try:
            op = request.get("op")
            fn = getattr(self, f"op_{op}", None) if isinstance(op, str) else None
            if fn is None:
                raise ParamError(f"Unknown op {op!r}")
            if op in LOCKED_OPS:
                async with self._lock:
                    result = to_jsonable(await fn(request, st))
            else:
                result = to_jsonable(await fn(request, st))
            return {
                "id": rid,
                "ok": True,
                "result": result,
                "ms": int((time.monotonic() - t0) * 1000),
            }
        except RailsRefused as e:
            kind, err = "refused", str(e)
        except LuaError as e:
            kind, err = "lua", str(e)
        except ConnectionError as e:
            kind, err = "connection", str(e)
        except ParamError as e:
            err = str(e)
        except Exception as e:
            log.exception("op failed")
            err = f"{type(e).__name__}: {e}"
        return {
            "id": rid,
            "ok": False,
            "error": err,
            "kind": kind,
            "ms": int((time.monotonic() - t0) * 1000),
        }

    # -- simple ops --------------------------------------------------------

    async def op_ping(self, req: dict, st: ConnState) -> dict:
        from civ_mcp.version import VERSION

        conn = getattr(self.gs, "conn", None)
        return {
            "pid": os.getpid(),
            "version": VERSION,
            "game_connected": bool(getattr(conn, "is_connected", False)),
        }

    async def op_identity(self, req: dict, st: ConnState) -> dict:
        await self._ensure_bound()
        civ, seed = await self.gs.get_game_identity()
        ov = await self.gs.get_game_overview()
        return {"civ": civ, "seed": seed, "game_id": f"{civ}_{seed}", "turn": ov.turn}

    async def op_tools(self, req: dict, st: ConnState) -> list:
        return [describe_tool(t) for t in self.tools.values()]

    async def op_shutdown(self, req: dict, st: ConnState) -> None:
        asyncio.get_running_loop().call_later(0.1, self.stop.set)
        return None

    # -- tool op -----------------------------------------------------------

    async def _price(self, name: str, params: dict[str, Any]) -> int | None:
        fixed = fixed_price(name, params)
        if fixed is not None:
            return fixed
        if name == "levy_military":
            try:
                return int(await self.gs.get_levy_cost(int(params["player_id"])))
            except Exception:
                return None
        if name != "purchase_item":
            return None
        try:
            cid = as_city_id(params["city_id"])
            if cid is None:
                cid = await self.gs.resolve_city_id(params["city_id"])
            opts = await self.gs.list_city_production(cid)
        except Exception:
            return None
        for o in opts:
            if o.item_name == params.get("item_name") and o.gold_cost > 0:
                return int(o.gold_cost)
        return None

    async def _before_end_turn(self, params: dict[str, Any]) -> tuple[str, int] | None:
        if any(not str(params.get(k) or "").strip() for k in REFLECTION_KEYS):
            return None
        try:
            game_id = await self._game_id()
            store = self._get_store()
            if getattr(self.gs, "_end_turn_blocked", False):
                # Retry after a diplomacy/WC blocker: keep the original pre snapshot
                pre = store.load_pre_end_turn(game_id)
                if isinstance(pre, dict) and pre.get("turn") is not None:
                    return game_id, int(pre["turn"])
            snap = await self._snap().capture(self.gs)
            if isinstance(snap, dict) and "nukes" in snap and snap["nukes"] is None:
                # A failed fallout scan never replaces the last good baseline.
                self._snap().keep_nuke_baseline(snap, store.load_pre_end_turn(game_id))
            store.save_pre_end_turn(game_id, snap)
            turn = snap.get("turn") if isinstance(snap, dict) else None
            if turn is None:
                turn = (await self.gs.get_game_overview()).turn
            return game_id, int(turn)
        except Exception:
            log.warning("end_turn snapshot hook failed", exc_info=True)
            return None

    def _after_end_turn(self, hook: tuple[str, int], result: str) -> None:
        try:
            self._get_store().save_end_turn_result(hook[0], hook[1], result)
        except Exception:
            log.warning("end_turn result hook failed", exc_info=True)

    async def op_tool(self, req: dict, st: ConnState) -> str:
        name = req.get("name")
        tool = self.tools.get(name) if isinstance(name, str) else None
        if tool is None:
            raise ParamError(f"Unknown tool {name!r}")
        params = coerce_params(tool.fn, req.get("params") or {})
        ann = getattr(tool, "annotations", None)
        read_only = is_read_only(tool)
        destructive = bool(getattr(ann, "destructive_hint", False))
        rails = st.rails
        gold_before: float | None = None
        priced = False
        price: int | None = None
        if rails:
            reason = rails.block_reason(name, params, destructive)
            if reason:
                raise RailsRefused(rails.refuse(name, params, reason))
            if not read_only:
                if rails.dry_run:
                    return rails.record_dry_run(name, params)
                if rails.gold_cap is not None and is_spending(name, params):
                    price = await self._price(name, params)
                    reason = rails.cap_reason(price, required=name in PRICE_REQUIRED)
                    if reason:
                        raise RailsRefused(rails.refuse(name, params, reason))
                    priced = True
                    gold_before = await self._gold()
        await self._ensure_bound()
        hook = None
        if name == "end_turn":
            await self._bind()
            hook = await self._before_end_turn(params)
        started = time.time()
        t0 = time.monotonic()
        result = await tool.fn(self.ctx, **params)
        ms = int((time.monotonic() - t0) * 1000)
        if hook:
            self._after_end_turn(hook, result)
        if name == "end_turn" or destructive:
            # Turn advanced or a game was loaded: rebind on the next look
            self._bound = False
            if name == "end_turn":
                await self._bind()
        if rails and not read_only:
            rails.record_action(name, params, result)
            if priced:
                after = await self._gold() if gold_before is not None else None
                if gold_before is not None and after is not None:
                    rails.add_spend(gold_before - after)
                elif price is not None and not str(result).startswith("Error"):
                    # Balance unreadable: charge the known price, never 0
                    rails.add_spend(price)
        self._record_call("tool", name, ms, st, started)
        return result

    # -- query / lua -------------------------------------------------------

    def query_methods(self) -> list[str]:
        return sorted(
            n
            for n in dir(self.gs)
            if n.startswith(QUERY_PREFIXES)
            and n not in QUERY_EXCLUDED
            and callable(getattr(self.gs, n, None))
        )

    async def op_query(self, req: dict, st: ConnState) -> Any:
        method = req.get("method")
        if (
            not isinstance(method, str)
            or not method.startswith(QUERY_PREFIXES)
            or method in QUERY_EXCLUDED
            or not callable(getattr(self.gs, method, None))
        ):
            raise ParamError(
                f"Method {method!r} not allowed. Allowed: {self.query_methods()}"
            )
        fn = getattr(self.gs, method)
        params = coerce_params(fn, req.get("params") or {})
        await self._ensure_bound()
        started = time.time()
        t0 = time.monotonic()
        raw = await fn(**params)
        ms = int((time.monotonic() - t0) * 1000)
        result = to_jsonable(raw)
        await self._log(f"q.{method}", params, json.dumps(result), ms, st)
        self._record_call("query", method, ms, st, started)
        return result

    async def op_lua(self, req: dict, st: ConnState) -> list:
        code = req.get("code")
        if not isinstance(code, str) or not code.strip():
            raise ParamError("lua: code is required")
        context = req.get("context", "gamecore")
        if context not in ("gamecore", "ingame"):
            raise ParamError("lua: context must be 'gamecore' or 'ingame'")
        readonly = bool(req.get("readonly", True))
        ingame = context == "ingame"
        name = "lua.ingame" if ingame else "q.lua"
        rails = st.rails
        write = not readonly
        if rails and write and rails.dry_run:
            raise RailsRefused(
                rails.refuse(
                    name,
                    {"code": code[:200]},
                    "non-readonly lua is refused in dry-run "
                    "(pass readonly=true for read-only code)",
                )
            )
        await self._ensure_bound()
        started = time.time()
        t0 = time.monotonic()
        conn = self.gs.conn
        lines = await (conn.execute_write(code) if ingame else conn.execute_read(code))
        ms = int((time.monotonic() - t0) * 1000)
        if rails and write:
            rails.record_action(name, {"code": code[:200]}, "\n".join(lines))
        await self._log(name, {"code": code[:200]}, "\n".join(lines), ms, st)
        self._record_call("lua", name, ms, st, started)
        return list(lines)

    # -- snapshot / save / rails ------------------------------------------

    async def op_snapshot(self, req: dict, st: ConnState) -> dict:
        started = time.time()
        t0 = time.monotonic()
        await self._bind()
        snap = self._snap()
        store = self._get_store()
        game_id = await self._game_id()
        cur = await snap.capture(self.gs)
        reported = store.load_reported_societies(game_id)
        report = snap.build_report(
            cur,
            store.load_pre_end_turn(game_id),
            store.load_end_turn_result(game_id),
            reported_societies=reported,
        )
        after = snap.reported_after(cur, reported)
        if after is not None:
            store.save_reported_societies(game_id, after)
        text = snap.render(report)
        ms = int((time.monotonic() - t0) * 1000)
        await self._log("snapshot", {}, text, ms, st)
        self._record_call("snapshot", "snapshot", ms, st, started)
        return {"report": report, "text": text}

    async def op_save(self, req: dict, st: ConnState) -> str:
        if not saves_work_on_this_platform():
            return PRE_SAVE_SKIPPED
        ov = await self.gs.get_game_overview()
        name = f"{PRE_SAVE_PREFIX}{ov.turn:04d}"
        result = await game_lifecycle.save_game(self.gs.conn, name)
        from civ_mcp import game_launcher

        try:
            prune_pre_saves(self._save_dir or game_launcher.SINGLE_SAVE_DIR, current=name)
        except OSError:
            log.debug("pre-save prune failed", exc_info=True)
        return result

    async def op_begin_script(self, req: dict, st: ConnState) -> None:
        cap = req.get("gold_cap")
        st.rails = Rails(
            dry_run=bool(req.get("dry_run", False)),
            gold_cap=None if cap is None else int(cap),
            allow_destructive=bool(req.get("allow_destructive", False)),
            run_id=str(req.get("run_id") or ""),
        )
        return None

    async def op_end_script(self, req: dict, st: ConnState) -> dict:
        rails, st.rails = st.rails, None
        if rails is None:
            return {"actions": [], "refused": [], "gold_spent": 0, "dry_run_calls": []}
        return rails.summary()


# --------------------------------------------------------------------------
# Unix socket server
# --------------------------------------------------------------------------


async def _ping_socket(path: Path, timeout: float = 2.0) -> dict | None:
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(str(path)), timeout
        )
    except (OSError, asyncio.TimeoutError):
        return None
    try:
        writer.write(b'{"id":0,"op":"ping"}\n')
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout)
        resp = json.loads(line)
        return resp.get("result") if resp.get("ok") else None
    except (OSError, asyncio.TimeoutError, ValueError):
        return None
    finally:
        writer.close()


async def ensure_socket_free(path: Path) -> None:
    """Raise if a live daemon owns ``path``; remove a stale socket file."""
    if not os.path.lexists(path):
        return
    info = await _ping_socket(path)
    if info is not None:
        raise DaemonError(f"daemon already running (pid {info.get('pid')}) at {path}")
    path.unlink(missing_ok=True)


async def _client_loop(
    disp: Dispatcher,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    writers: set[asyncio.StreamWriter],
) -> None:
    writers.add(writer)
    st = ConnState()
    try:
        while True:
            line = await reader.readline()
            if not line:
                break
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError("request must be an object")
            except ValueError as e:
                resp = {
                    "id": None,
                    "ok": False,
                    "error": f"bad request: {e}",
                    "kind": "error",
                    "ms": 0,
                }
            else:
                resp = await disp.handle(req, st)
            writer.write(json.dumps(resp, separators=(",", ":")).encode() + b"\n")
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError, ValueError):
        pass
    finally:
        writers.discard(writer)
        writer.close()


async def run_server(
    disp: Dispatcher, sock_path: Path | str, *, install_signals: bool = False
) -> None:
    path = Path(sock_path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    await ensure_socket_free(path)
    writers: set[asyncio.StreamWriter] = set()
    server = await asyncio.start_unix_server(
        lambda r, w: _client_loop(disp, r, w, writers),
        path=str(path),
        limit=STREAM_LIMIT,
    )
    os.chmod(path, 0o600)
    pid_file = paths.pid_path(path)
    pid_file.write_text(str(os.getpid()))
    if install_signals:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, disp.stop.set)
    log.info("daemon listening on %s (pid %d)", path, os.getpid())
    try:
        await disp.stop.wait()
    finally:
        server.close()
        for w in list(writers):
            w.close()
        try:
            await asyncio.wait_for(server.wait_closed(), 5)
        except asyncio.TimeoutError:
            pass
        path.unlink(missing_ok=True)
        pid_file.unlink(missing_ok=True)


async def serve(sock_path: Path | str | None = None) -> None:
    from civ_mcp.server import lifespan, mcp

    path = Path(sock_path) if sock_path else paths.socket_path()
    await ensure_socket_free(path)
    async with lifespan(mcp) as app:
        disp = Dispatcher(app, mcp._tool_manager.list_tools())
        await run_server(disp, path, install_signals=True)


def run(sock_path: Path | str | None = None) -> None:
    asyncio.run(serve(sock_path))
