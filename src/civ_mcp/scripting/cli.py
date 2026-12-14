"""``civ`` command line: daemon control, one-off calls, script runner."""

from __future__ import annotations

import argparse
import json
import os
import runpy
import signal
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from civ_mcp.nukes import NUKE_BANNER
from civ_mcp.scripting import paths
from civ_mcp.scripting.client import Civ
from civ_mcp.scripting.errors import Abort, DaemonError, RailsRefused


def parse_kv(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in pairs:
        if "=" not in p:
            raise SystemExit(f"expected key=value, got {p!r}")
        k, _, v = p.partition("=")
        out[k.strip()] = v
    return out


def _civ() -> Civ:
    return Civ()


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=1, ensure_ascii=False)


# --------------------------------------------------------------------------
# daemon
# --------------------------------------------------------------------------


def _ping(civ: Civ | None = None) -> dict | None:
    c = civ or _civ()
    try:
        return c.ping()
    except DaemonError:
        return None
    finally:
        c.close()


def cmd_daemon(args: argparse.Namespace) -> int:
    action = args.action
    if action == "run":
        import logging

        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
        )
        from civ_mcp.scripting import daemon

        try:
            daemon.run()
        except DaemonError as e:
            print(e, file=sys.stderr)
            return 1
        return 0
    if action == "status":
        info = _ping()
        if info is None:
            print("daemon not running")
            return 1
        print(
            f"daemon running: pid {info['pid']}, version {info['version']}, "
            f"game connected: {info['game_connected']}"
        )
        return 0
    if action == "start":
        info = _ping()
        if info is not None:
            print(f"daemon already running (pid {info['pid']})")
            return 0
        log_file = paths.log_path()
        with open(log_file, "ab") as out:
            proc = subprocess.Popen(
                [sys.executable, "-m", "civ_mcp.scripting.cli", "daemon", "run"],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                start_new_session=True,
            )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                print(f"daemon exited with code {proc.returncode}; see {log_file}")
                return 1
            info = _ping()
            if info is not None:
                print(f"daemon started (pid {info['pid']}), log: {log_file}")
                return 0
            time.sleep(0.5)
        print(f"daemon did not answer within 30s; see {log_file}")
        return 1
    if action == "stop":
        civ = _civ()
        try:
            civ.shutdown()
            print("daemon stopping")
            return 0
        except DaemonError:
            pass
        pid_file = paths.pid_path()
        try:
            pid = int(pid_file.read_text().strip())
            os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError):
            print("daemon not running")
            return 1
        print(f"sent SIGTERM to pid {pid}")
        return 0
    return 2


# --------------------------------------------------------------------------
# one-off calls
# --------------------------------------------------------------------------


def cmd_call(args: argparse.Namespace) -> int:
    params: dict[str, Any] = parse_kv(args.params)
    if args.json:
        params = {**json.loads(args.json), **params}
    print(_civ().tool(args.tool, **params))
    return 0


def cmd_tools(args: argparse.Namespace) -> int:
    needle = (args.filter or "").lower()
    for t in _civ().tools():
        sig = ", ".join(
            p["name"] if p["required"] else f"{p['name']}={p['default']!r}"
            for p in t["params"]
        )
        line = f"{t['name']}({sig})  {t['doc_first_line']}"
        if needle in line.lower():
            print(line)
    return 0


def cmd_q(args: argparse.Namespace) -> int:
    print(_dump(_civ().q(args.method, **parse_kv(args.params))))
    return 0


def cmd_lua(args: argparse.Namespace) -> int:
    context = "ingame" if (args.ingame or args.write) else "gamecore"
    lines = _civ().lua(args.code, context=context, readonly=not args.write)
    print("\n".join(lines))
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    civ = _civ()
    if args.json:
        print(_dump(civ.snapshot()))
    else:
        text = civ.snapshot_text()
        # Terminal bell for a nuclear strike, like the game's siren.
        print(("\a" if NUKE_BANNER in text else "") + text)
    return 0


# --------------------------------------------------------------------------
# run / orders
# --------------------------------------------------------------------------


def _tail(tb: str, n: int = 12) -> str:
    return "\n".join(tb.rstrip().splitlines()[-n:])


def cmd_run(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.is_file():
        print(f"no such script: {path}", file=sys.stderr)
        return 2
    run_id = args.run_id or f"{path.stem}-{datetime.now().strftime('%H%M%S')}"
    civ = _civ()
    code = 0
    started = False
    try:
        if not args.dry_run and not args.no_save:
            print(civ.save(run_id))
        civ.begin_script(
            dry_run=args.dry_run,
            gold_cap=args.gold_cap,
            allow_destructive=args.allow_destructive,
            run_id=run_id,
        )
        started = True
        try:
            runpy.run_path(
                str(path), init_globals={"civ": civ, "Abort": Abort}, run_name="__main__"
            )
        except (Abort, RailsRefused) as e:
            civ.aborted.append({"label": "script", "error": str(e)})
            print(f"ABORT script: {e}")
        except Exception:
            print(_tail(traceback.format_exc()), file=sys.stderr)
            code = 1
    except DaemonError as e:
        print(f"daemon error: {e}", file=sys.stderr)
        code = 1
    finally:
        if started:
            try:
                civ.end_script()
            except DaemonError as e:
                print(f"end_script failed: {e}", file=sys.stderr)
                code = 1
    print(civ.report())
    return code


def _load_plan(civ: Civ) -> Any:
    from civ_mcp.scripting import orders

    game_id = civ.identity()["game_id"]
    if not paths.plan_path(game_id).exists():
        raise SystemExit(f"no plan for {game_id}; run `civ plan init`")
    return orders, _strict_plan(game_id)


def _strict_plan(game_id: str) -> Any:
    """Plan that raises SystemExit if the file can't be read (user_units fail closed)."""
    from civ_mcp.scripting import orders

    try:
        return orders.Plan.load(game_id, strict=True)
    except orders.PlanError as e:
        raise SystemExit(str(e)) from e


def cmd_plan(args: argparse.Namespace) -> int:
    civ = _civ()
    game_id = civ.identity()["game_id"]
    path = paths.plan_path(game_id)
    if args.action == "path":
        print(path)
        return 0
    if args.action == "init":
        from civ_mcp.scripting import orders

        if path.exists():
            print(f"plan exists: {path}")
        else:
            orders.Plan.empty(game_id).save()
            print(f"plan created: {path}")
        return 0
    if args.action == "user-units" and not path.exists() and _is_valid_add(args.rest):
        from civ_mcp.scripting import orders

        orders.Plan.empty(game_id).save()
        print(f"no plan for {game_id}; created it ({path})")
    orders, plan = _load_plan(civ)
    if args.action == "user-units":
        return _plan_user_units(plan, args.rest)
    print(orders.render_plan(plan))
    return 0


def _is_valid_add(rest: list[str]) -> bool:
    """True for `add ID ...` with at least one integer id (so bad input creates no plan)."""
    return bool(rest) and rest[0] == "add" and len(rest) > 1 and all(x.lstrip("-").isdigit() for x in rest[1:])


def _plan_user_units(plan: Any, rest: list[str]) -> int:
    """`civ plan user-units [list|add|remove] [ID ...]`."""
    verb = rest[0] if rest else "list"
    if verb not in ("list", "add", "remove"):
        print(f"usage: civ plan user-units [list|add|remove] [ID ...], got {verb!r}", file=sys.stderr)
        return 2
    try:
        ids = [int(x) for x in rest[1:]]
    except ValueError:
        print(f"unit ids must be integers: {rest[1:]}", file=sys.stderr)
        return 2
    if verb != "list" and not ids:
        print(f"civ plan user-units {verb} needs at least one unit id", file=sys.stderr)
        return 2
    if verb == "add":
        plan.user_units += [u for u in ids if u not in plan.user_units]
        plan.save()
    elif verb == "remove":
        plan.user_units = [u for u in plan.user_units if u not in ids]
        plan.save()
    print("User units: " + (", ".join(str(u) for u in plan.user_units) or "none"))
    return 0


def cmd_skip(args: argparse.Namespace) -> int:
    """Skip every unit with moves left except user-controlled units."""
    from civ_mcp.scripting import orders

    civ = _civ()
    plan = _strict_plan(civ.identity()["game_id"])
    if plan.user_units:
        from civ_mcp.scripting import helpers

        alive = helpers.confirmed_unit_ids(civ)
        if alive is None:
            print("Unit list not confirmed complete, keeping all user units")
        dropped = orders.prune_user_units(plan, alive)
        for line in dropped:
            print(line)
        if dropped and plan.path.exists():
            plan.save()
    keep = sorted(set(plan.user_units) | set(args.exclude or []))
    if keep:
        print("Leaving alone: " + ", ".join(str(u) for u in keep))
    print(civ.tool("skip_remaining_units", exclude_ids=",".join(str(u) for u in keep)))
    return 0


def cmd_dump_projects(args: argparse.Namespace) -> int:
    from civ_mcp.scripting import orders, projects

    civ = _civ()
    plan = _strict_plan(civ.identity()["game_id"])
    keep_off = set(plan.user_units) | {int(k) for k in plan.unit_orders}
    civ.begin_script(dry_run=args.dry_run, run_id=f"dump-projects-{int(time.time() * 1000)}")
    lines: list[str] = []
    try:
        lines, _ = projects.dump_projects(
            civ, max_turns=args.max_turns, dry_run=args.dry_run, exclude=keep_off
        )
    finally:
        civ.end_script()
    print("\n".join(lines))
    print(civ.report())
    return 0


def cmd_orders(args: argparse.Namespace) -> int:
    civ = _civ()
    orders, plan = _load_plan(civ)
    civ.begin_script(
        dry_run=args.dry_run, run_id=f"orders-{int(time.time() * 1000)}"
    )
    lines: list[str] = []
    try:
        report = civ.snapshot()
        lines = orders.apply_standing_orders(
            civ, plan, report=report, dry_run=args.dry_run
        )
    finally:
        civ.end_script()
    print("\n".join(lines))
    print(civ.report())
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    from civ_mcp.scripting import orders

    print(orders.review_digest(_civ()))
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    from civ_mcp.scripting import stats

    log_dir = Path.home() / ".civ6-mcp"
    if args.tokens:
        from civ_mcp.scripting import tokens

        d = tokens.compute(
            log_dir,
            game=args.game,
            last=args.last,
            transcripts_dir=args.transcripts,
            codex_dir=args.codex_logs,
            gemini_dir=args.gemini_logs,
        )
        print(tokens.render(d))
        return 0
    print(stats.render(stats.compute(log_dir, game=args.game, last=args.last)))
    return 0


# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="civ", description="Scripted Civ 6 play")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("daemon", help="control the daemon")
    s.add_argument("action", choices=["run", "start", "stop", "status"])
    s.set_defaults(fn=cmd_daemon)

    s = sub.add_parser("call", help="call a tool")
    s.add_argument("tool")
    s.add_argument("params", nargs="*", help="key=value")
    s.add_argument("--json", help="params as a JSON object")
    s.set_defaults(fn=cmd_call)

    s = sub.add_parser("tools", help="list tools")
    s.add_argument("--filter")
    s.set_defaults(fn=cmd_tools)

    s = sub.add_parser("q", help="run a GameState read method, print JSON")
    s.add_argument("method")
    s.add_argument("params", nargs="*", help="key=value")
    s.set_defaults(fn=cmd_q)

    s = sub.add_parser("lua", help="run Lua (GameCore, read-only by default)")
    s.add_argument("code")
    s.add_argument("--ingame", action="store_true", help="InGame context")
    s.add_argument("--write", action="store_true", help="allow writes (implies --ingame)")
    s.set_defaults(fn=cmd_lua)

    s = sub.add_parser("snapshot", help="turn snapshot report")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_snapshot)

    s = sub.add_parser("run", help="run a script with rails")
    s.add_argument("file")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--gold-cap", type=int)
    s.add_argument("--allow-destructive", action="store_true")
    s.add_argument("--no-save", action="store_true")
    s.add_argument("--run-id")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("plan", help="show or init the plan file, or edit user units")
    s.add_argument(
        "action", nargs="?", default="show", choices=["show", "path", "init", "user-units"]
    )
    s.add_argument("rest", nargs="*", help="user-units: list | add ID... | remove ID...")
    s.set_defaults(fn=cmd_plan)

    s = sub.add_parser("skip", help="skip every unit with moves left, except user units")
    s.add_argument("--exclude", type=int, nargs="*", help="more unit ids to leave alone")
    s.set_defaults(fn=cmd_skip)

    s = sub.add_parser(
        "dump-projects", help="march builders to project districts and dump their charges"
    )
    s.add_argument("--dry-run", action="store_true", help="print the plan, send nothing")
    s.add_argument("--max-turns", type=int, default=2, help="pathing limit (default 2)")
    s.set_defaults(fn=cmd_dump_projects)

    s = sub.add_parser("orders", help="apply standing orders")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_orders)

    s = sub.add_parser("review", help="periodic review digest")
    s.set_defaults(fn=cmd_review)

    s = sub.add_parser("stats", help="time and benchmark stats")
    s.add_argument("--game")
    s.add_argument("--last", type=int)
    s.add_argument("--tokens", action="store_true", help="per-turn token usage report")
    s.add_argument("--transcripts", type=Path, help="Claude transcripts dir (with --tokens)")
    s.add_argument("--codex-logs", type=Path, help="codex-agent log dir (with --tokens)")
    s.add_argument("--gemini-logs", type=Path, help="gemini-agent log dir (with --tokens)")
    s.set_defaults(fn=cmd_stats)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        code = args.fn(args)
    except RailsRefused as e:
        print(f"refused: {e}", file=sys.stderr)
        code = 3
    except DaemonError as e:
        print(f"error: {e}", file=sys.stderr)
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()
