"""Shared fakes for the scripting tests (no tests in this module)."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Optional

from mcp.types import ToolAnnotations

from civ_mcp.scripting.daemon import Dispatcher


@dataclass
class FakeUnit:
    unit_id: int
    name: str
    hp: int = 100
    pos: tuple[int, int] = (1, 2)


@dataclass
class FakeOverview:
    turn: int = 7
    gold: float = 500.0


@dataclass
class FakeOption:
    item_name: str
    gold_cost: int = -1


class FakeLogger:
    def __init__(self) -> None:
        self._turn = 7
        self.rows: list[tuple[str, dict, str, int]] = []
        self.bound: list[tuple[str, int]] = []
        self.turns: list[int] = []

    def set_turn(self, turn: int) -> None:
        self._turn = turn
        self.turns.append(turn)

    def bind_game(self, civ: str, seed: int) -> None:
        self.bound.append((civ, seed))

    async def log_tool_call(self, tool, params, result, duration_ms) -> None:
        self.rows.append((tool, dict(params), result, duration_ms))


class FakeConn:
    is_connected = True

    def __init__(self) -> None:
        self.read: list[str] = []
        self.write: list[str] = []

    async def execute_read(self, code: str, timeout: float = 5.0) -> list[str]:
        self.read.append(code)
        return ["read-ok", "---END---"]

    async def execute_write(self, code: str, timeout: float = 5.0) -> list[str]:
        self.write.append(code)
        return ["write-ok", "---END---"]


class FakeGS:
    def __init__(self) -> None:
        self.conn = FakeConn()
        self.gold = 500.0
        self.turn = 7
        self.production = [FakeOption("BUILDING_LIBRARY", 120), FakeOption("UNIT_SCOUT")]
        self.levy_cost: int | None = 200  # None: unreadable
        self.levy_breaks_overview = False  # the post-levy gold read fails
        self.overview_fails = False

    async def get_game_identity(self):
        return ("rome", 42)

    async def get_game_overview(self) -> FakeOverview:
        if self.overview_fails:
            raise TimeoutError("no reply")
        return FakeOverview(turn=self.turn, gold=self.gold)

    async def get_units(self) -> list[FakeUnit]:
        return [FakeUnit(65536, "Warrior")]

    async def get_cities(self):
        return ([{"city_id": 1, "name": "Roma"}], ["note"])

    async def list_city_production(self, city_id: int):
        return self.production

    async def get_levy_cost(self, player_id: int) -> int:
        if self.levy_cost is None:
            raise ValueError("unreadable")
        return self.levy_cost

    async def get_diary_snapshot(self):
        raise AssertionError("must not be reachable")

    async def get_with_args(self, count: int, flag: bool = False):
        return {"count": count, "flag": flag}

    def hidden_method(self):
        return "no"


class FakeSpatial:
    def __init__(self) -> None:
        self.bound: list[tuple[str, int]] = []
        self.turns: list[int] = []

    def set_turn(self, turn: int) -> None:
        self.turns.append(turn)

    def bind_game(self, civ: str, seed: int) -> None:
        self.bound.append((civ, seed))


class FakeApp:
    def __init__(self) -> None:
        self.game = FakeGS()
        self.logger = FakeLogger()
        self.spatial = FakeSpatial()
        self.heartbeat = FakeSpatial()


def make_tools(app: FakeApp) -> list[SimpleNamespace]:
    calls = app.calls = []  # type: ignore[attr-defined]

    async def get_thing(ctx, x: int = 0) -> str:
        """Read a thing.

        More text.
        """
        calls.append(("get_thing", x))
        return f"thing {x}"

    async def unit_action(
        ctx,
        unit_id: int,
        action: str,
        target_x: Optional[int] = None,
        target_y: Optional[int] = None,
    ) -> str:
        """Do a unit thing."""
        calls.append(("unit_action", unit_id, action, target_x))
        return f"did {action}\nsecond line"

    async def city_action(ctx, city_id: int, action: str) -> str:
        calls.append(("city_action", city_id, action))
        return "ok"

    async def purchase_item(
        ctx, city_id: int, item_type: str, item_name: str, yield_type: str = "YIELD_GOLD"
    ) -> str:
        calls.append(("purchase_item", city_id, item_name))
        price = 120 if item_name == "BUILDING_LIBRARY" else 80
        app.game.gold -= price
        return f"bought {item_name}"

    async def send_diplomatic_action(ctx, other_player_id: int, action: str) -> str:
        calls.append(("send_diplomatic_action", other_player_id, action))
        return "sent"

    async def propose_trade(
        ctx, other_player_id: int, mode: str = "send", offer_gold: int = 0
    ) -> str:
        calls.append(("propose_trade", other_player_id, mode))
        if mode != "test":
            app.game.gold -= offer_gold
        return f"trade {mode}"

    async def reject_great_person(ctx, individual_id: int) -> str:
        calls.append(("reject_great_person", individual_id))
        return "rejected"

    async def respond_to_trade(ctx, other_player_id: int, accept: bool) -> str:
        calls.append(("respond_to_trade", other_player_id, accept))
        return f"responded {accept}"

    async def set_policies(ctx, assignments: str) -> str:
        calls.append(("set_policies", assignments))
        app.game.gold -= 30
        return "policies set"

    async def levy_military(ctx, player_id: int) -> str:
        calls.append(("levy_military", player_id))
        app.game.gold -= 200
        app.game.overview_fails = app.game.levy_breaks_overview
        return "LEVIED"

    async def get_dedications(ctx) -> str:
        """Unannotated query."""
        calls.append(("get_dedications",))
        return "dedications"

    async def set_flag(ctx, flag: bool = False) -> str:
        calls.append(("set_flag", flag))
        return f"flag {flag}"

    async def end_turn(
        ctx,
        tactical: str = "",
        strategic: str = "",
        tooling: str = "",
        planning: str = "",
        hypothesis: str = "",
    ) -> str:
        calls.append(("end_turn",))
        if not tactical.strip():
            return "Empty reflections: tactical"
        app.game.turn += 1
        return "Turn advanced"

    async def restart_game(ctx) -> str:
        calls.append(("restart_game",))
        return "restarted"

    ro = ToolAnnotations(read_only_hint=True)
    de = ToolAnnotations(destructive_hint=True)
    specs = [
        (get_thing, ro),
        (unit_action, None),
        (city_action, None),
        (purchase_item, None),
        (send_diplomatic_action, None),
        (propose_trade, None),
        (reject_great_person, None),
        (respond_to_trade, None),
        (set_policies, None),
        (levy_military, None),
        (get_dedications, None),
        (set_flag, None),
        (end_turn, de),
        (restart_game, de),
    ]
    return [SimpleNamespace(name=f.__name__, fn=f, annotations=a) for f, a in specs]


@dataclass
class FakeSnapshotStore:
    events: list = field(default_factory=list)
    prev: dict | None = None
    end: tuple | None = None

    def save_pre_end_turn(self, game_id, snap):
        self.events.append(("pre", game_id, snap))

    def load_pre_end_turn(self, game_id):
        return self.prev

    def save_end_turn_result(self, game_id, turn, text):
        self.events.append(("result", game_id, turn, text))

    def load_end_turn_result(self, game_id):
        return self.end

    def save_reported_societies(self, game_id, types):
        self.events.append(("reported", game_id, sorted(types)))

    def load_reported_societies(self, game_id):
        return None


def make_snapshot_module(events: list, fail_capture: bool = False) -> SimpleNamespace:
    async def capture(gs):
        events.append(("capture",))
        if fail_capture:
            raise RuntimeError("boom")
        return {"turn": gs.turn, "cities": []}

    def build_report(cur, prev, end_turn, reported_societies=None):
        return {"turn": cur["turn"], "had_prev": prev is not None, "end": end_turn}

    def reported_after(cur, reported):
        return set(reported or ())

    def render(report):
        return f"report turn {report['turn']}"

    return SimpleNamespace(
        capture=capture, build_report=build_report, reported_after=reported_after, render=render
    )


def make_dispatcher(tmp_path, **kw) -> tuple[Dispatcher, FakeApp]:
    app = FakeApp()
    kw.setdefault("heartbeat_module", app.heartbeat)
    disp = Dispatcher(
        app, make_tools(app), calls_file=tmp_path / "calls.jsonl", **kw
    )
    return disp, app


def req(op: str, **fields) -> dict:
    return {"id": 1, "op": op, **fields}
