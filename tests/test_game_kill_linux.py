"""kill_game on Linux must find the Proton game process and prove it is gone.

Live: the game runs as CivilizationVI.exe under Proton, so the old
`pgrep -f Civ6` / `pkill -x Civ6` found nothing, kill_game said "not
running", and restart_and_load launched a second instance.
"""

from __future__ import annotations

import os
import signal

import pytest

from civ_mcp import game_launcher as gl

GAME = "S:\\common\\Sid Meier's Civilization VI\\Base\\Binaries\\Win64Steam\\CivilizationVI.exe"


def _proc(root, pid, ppid, *argv, comm="x"):
    d = root / str(pid)
    d.mkdir()
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    (d / "stat").write_text(f"{pid} ({comm}) S {ppid} 0 0 0\n")


@pytest.fixture
def fake_proc(tmp_path, monkeypatch):
    root = tmp_path / "proc"
    root.mkdir()
    monkeypatch.setattr(os, "getpid", lambda: 900)
    # our shell chain: init -> shell -> us, and the daemon beside it
    _proc(root, 1, 0, "/sbin/init")
    _proc(root, 800, 1, "/bin/bash", "-c", "pkill CivilizationVI.exe Civ6 AppId=289070")
    _proc(root, 900, 800, "python", "-m", "civ_mcp", "Civ6", "CivilizationVI.exe")
    _proc(root, 910, 1, "python", "-m", "civ_mcp.scripting.cli", "daemon", "run")
    # Steam's launch chain and the game
    _proc(root, 50, 1, "steam-runtime-launch-client", "--", "sh", "-c", "SteamLaunch AppId=289070")
    _proc(root, 51, 50, "/steam/reaper", "SteamLaunch", "AppId=289070", "--", "proton")
    _proc(root, 52, 51, "python3", "proton", "waitforexitandrun", GAME)
    _proc(root, 53, 52, "c:\\windows\\system32\\steam.exe", GAME)
    _proc(root, 54, 51, "wineserver")
    _proc(root, 55, 51, GAME, comm="CivilizationVI.")
    _proc(root, 70, 1, "/usr/bin/steam")
    return root


def test_detects_game_exe_and_reaper_only(fake_proc):
    assert gl._linux_game_pids(str(fake_proc)) == [55]
    assert gl._linux_launcher_pids(str(fake_proc)) == [51]


def test_never_matches_our_shell_ancestors_or_the_daemon(fake_proc):
    assert gl._linux_protected_pids(str(fake_proc)) >= {900, 800, 1}
    tree = gl._linux_process_tree([51, 800, 900], str(fake_proc))
    assert 800 not in tree and 900 not in tree and 910 not in tree
    assert set(tree) == {51, 52, 53, 54, 55}


def test_process_tree_includes_wine_chain_but_not_steam(fake_proc):
    tree = gl._linux_process_tree([51], str(fake_proc))
    assert 70 not in tree and 50 not in tree
    assert {52, 53, 54, 55} <= set(tree)


def test_exe_basenames_handle_windows_and_posix_paths():
    assert gl._arg_basename(GAME) == "civilizationvi.exe"
    assert gl._arg_basename("/opt/Civ6") == "civ6"


class Killer:
    """Fake os.kill over the fake /proc: SIGKILL removes the process dir."""

    def __init__(self, root, survivors=(), exe_dies_chain_stays=False):
        self.root = root
        self.survivors = set(survivors)
        self.exe_dies_chain_stays = exe_dies_chain_stays
        self.sent: list[tuple[int, int]] = []

    def __call__(self, pid, sig):
        import shutil

        self.sent.append((pid, sig))
        if pid in self.survivors:
            return
        d = self.root / str(pid)
        if not d.exists():
            raise ProcessLookupError
        shutil.rmtree(d)


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(gl.time, "sleep", lambda _s: None)
    monkeypatch.setattr(gl, "_KILL_EXE_WAIT_SECONDS", 2)
    monkeypatch.setattr(gl, "_KILL_CHAIN_WAIT_SECONDS", 2)


def test_kill_sigkills_game_then_lingering_chain(fake_proc, monkeypatch, quick):
    killer = Killer(fake_proc)
    monkeypatch.setattr(os, "kill", killer)
    assert gl._kill_game_linux(str(fake_proc)) == ""
    pids = [p for p, _ in killer.sent]
    assert pids[0] == 55
    assert {51, 52, 53, 54} <= set(pids)
    assert all(sig == signal.SIGKILL for _, sig in killer.sent)
    assert not set(pids) & {800, 900, 910, 70, 50, 1}
    assert gl._linux_game_pids(str(fake_proc)) == []
    assert gl._linux_launcher_pids(str(fake_proc)) == []


def test_kill_reports_failure_when_process_survives(fake_proc, monkeypatch, quick):
    monkeypatch.setattr(os, "kill", Killer(fake_proc, survivors={55}))
    err = gl._kill_game_linux(str(fake_proc))
    assert "still alive" in err and "55" in err


def test_kill_game_sync_reports_error_not_success(monkeypatch):
    monkeypatch.setattr(gl.sys, "platform", "linux")
    monkeypatch.setattr(gl, "is_game_running", lambda: True)
    monkeypatch.setattr(gl, "_kill_game_linux", lambda: "Game processes still alive after SIGKILL: [1]")
    out = gl._kill_game_sync()
    assert out.startswith("ERROR")


def test_kill_game_sync_not_running(monkeypatch):
    monkeypatch.setattr(gl, "is_game_running", lambda: False)
    assert gl._kill_game_sync() == "Game is not running."


def test_restart_and_load_aborts_before_launch_if_game_still_alive(monkeypatch):
    import asyncio

    calls: list[str] = []

    async def noop(*a, **k):
        return []

    async def kill():
        calls.append("kill")
        return "ERROR: still alive"

    async def launch():
        calls.append("launch")
        return "launched"

    monkeypatch.setattr(gl, "dismiss_crash_dialogs", noop)
    monkeypatch.setattr(gl, "kill_game", kill)
    monkeypatch.setattr(gl, "launch_game", launch)
    monkeypatch.setattr(gl, "is_game_running", lambda: True)
    out = asyncio.run(gl.restart_and_load(None))
    assert calls == ["kill"]
    assert "ABORTED" in out


def test_launch_refuses_when_stale_process_survives_kill(monkeypatch):
    monkeypatch.setattr(gl.sys, "platform", "linux")
    monkeypatch.setattr(gl.time, "sleep", lambda _s: None)
    monkeypatch.setattr(gl, "_dismiss_crash_dialogs_sync", lambda: None)
    monkeypatch.setattr(gl, "is_game_running", lambda: True)
    monkeypatch.setattr(gl, "_is_tuner_port_open", lambda: False)
    monkeypatch.setattr(gl, "_wait_for_tuner_port", lambda: False)
    monkeypatch.setattr(gl, "_kill_game_sync", lambda: "ERROR: nope")
    popen: list = []
    monkeypatch.setattr(gl.subprocess, "Popen", lambda *a, **k: popen.append(a))
    out = gl._launch_game_sync()
    assert "refusing to launch" in out
    assert popen == []
