"""Safety rails for scripts: blocked actions, gold cap, dry-run, action log.

Pure logic. The daemon creates one ``Rails`` per connection on
``begin_script`` and consults it around every tool and lua call.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PRE_SAVE_PREFIX = "0_MCPPRE_"
PRE_SAVE_KEEP = 3

SPENDING_TOOLS = frozenset(
    {
        "purchase_item",
        "purchase_tile",
        "patronize_great_person",
        "upgrade_unit",
        "send_diplomatic_action",
        "set_policies",
        "change_government",
        "propose_trade",
        "respond_to_trade",
        "levy_military",
    }
)
# Spending tools the cap refuses when their price can't be read (fail closed).
PRICE_REQUIRED = frozenset({"levy_military"})
FIXED_PRICES = {"DIPLOMATIC_DELEGATION": 25, "RESIDENT_EMBASSY": 50}
FAITH = "YIELD_FAITH"


def _s(params: dict[str, Any], key: str, default: str = "") -> str:
    v = params.get(key, default)
    return "" if v is None else str(v)


def _is_war_or_denounce(action: str) -> bool:
    a = action.upper()
    return (
        "DENOUNCE" in a
        or "DECLARE_WAR" in a
        or (a.startswith("DECLARE_") and a.endswith("_WAR"))
    )


def result_head(result: Any) -> str:
    text = str(result).strip()
    first = text.splitlines()[0] if text else ""
    return first[:160]


def format_call(name: str, params: dict[str, Any]) -> str:
    args = ", ".join(f"{k}={v!r}" for k, v in params.items())
    return f"{name}({args})"


def _offer_gold(params: dict[str, Any]) -> int:
    try:
        return max(int(params.get("offer_gold") or 0), 0)
    except (TypeError, ValueError):
        return 0


def _accepts(params: dict[str, Any]) -> bool:
    v = params.get("accept")
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes", "on")
    return bool(v)


def is_spending(name: str, params: dict[str, Any]) -> bool:
    if name not in SPENDING_TOOLS:
        return False
    if name == "propose_trade":
        return _s(params, "mode") != "test" and _offer_gold(params) > 0
    if name in ("purchase_item", "patronize_great_person"):
        return _s(params, "yield_type", "YIELD_GOLD").upper() != FAITH
    if name == "send_diplomatic_action":
        return _s(params, "action").upper() in FIXED_PRICES
    if name == "respond_to_trade":
        return _accepts(params)
    return True


def fixed_price(name: str, params: dict[str, Any]) -> int | None:
    if name == "send_diplomatic_action":
        return FIXED_PRICES.get(_s(params, "action").upper())
    if name == "propose_trade":
        return _offer_gold(params)
    return None


@dataclass
class Rails:
    dry_run: bool = False
    gold_cap: int | None = None
    allow_destructive: bool = False
    run_id: str = ""
    gold_spent: int = 0
    actions: list[dict[str, Any]] = field(default_factory=list)
    refused: list[dict[str, Any]] = field(default_factory=list)
    dry_run_calls: list[dict[str, Any]] = field(default_factory=list)

    @property
    def via(self) -> str:
        return f"script:{self.run_id}"

    def block_reason(
        self, name: str, params: dict[str, Any], destructive_hint: bool = False
    ) -> str | None:
        """Why this call is refused inside a script, or None if allowed."""
        if self.allow_destructive:
            return None
        if name == "end_turn":
            return "end_turn is not allowed in scripts (use `civ call end_turn`)"
        if destructive_hint:
            return f"{name} is destructive; pass --allow-destructive to run it"
        action = _s(params, "action").lower()
        if name == "unit_action" and action == "delete":
            return "unit_action delete is blocked in scripts"
        if name == "city_action" and action == "raze":
            return "city_action raze is blocked in scripts"
        if name == "send_diplomatic_action" and _is_war_or_denounce(action):
            return f"{_s(params, 'action')} is blocked in scripts"
        # The server only treats the exact string "test" as a dry run
        if name == "propose_trade" and params.get("mode") != "test":
            return "propose_trade is blocked in scripts unless mode=test"
        if name == "respond_to_trade" and _accepts(params):
            return "respond_to_trade accept=true is blocked in scripts"
        if name == "reject_great_person":
            return "reject_great_person is blocked in scripts"
        return None

    def cap_reason(self, price: int | None, required: bool = False) -> str | None:
        """Gold cap check. ``price`` is the known cost, or None if unknown.

        With ``required`` an unknown price is refused under a cap.
        """
        if self.gold_cap is None:
            return None
        if price is None and required:
            return f"gold cap {self.gold_cap} set and the price could not be read"
        if price is not None:
            if self.gold_spent + price > self.gold_cap:
                return (
                    f"gold cap {self.gold_cap} exceeded: spent {self.gold_spent}, "
                    f"this costs {price}"
                )
            return None
        if self.gold_spent >= self.gold_cap:
            return f"gold cap {self.gold_cap} reached (spent {self.gold_spent})"
        return None

    def refuse(self, name: str, params: dict[str, Any], reason: str) -> str:
        self.refused.append({"name": name, "params": params, "reason": reason})
        return reason

    def record_dry_run(self, name: str, params: dict[str, Any]) -> str:
        self.dry_run_calls.append({"name": name, "params": params})
        return f"DRY-RUN: would call {format_call(name, params)}"

    def record_action(self, name: str, params: dict[str, Any], result: Any) -> None:
        self.actions.append(
            {"name": name, "params": params, "result_head": result_head(result)}
        )

    def add_spend(self, amount: float) -> None:
        if amount > 0:
            self.gold_spent += int(round(amount))

    def summary(self) -> dict[str, Any]:
        return {
            "actions": self.actions,
            "refused": self.refused,
            "gold_spent": self.gold_spent,
            "dry_run_calls": self.dry_run_calls,
        }


def prune_pre_saves(
    directory: Path | str, keep: int = PRE_SAVE_KEEP, current: str | None = None
) -> list[str]:
    """Delete all but the newest ``keep`` pre-script saves; return removed names.

    ``current`` is the save just requested. The game writes it asynchronously,
    so it may not exist yet; it always counts as one of the kept saves.
    """
    d = Path(directory)
    files = [p for p in d.glob(f"{PRE_SAVE_PREFIX}*.Civ6Save") if p.stem != current]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    room = keep - 1 if current else keep
    removed = []
    for old in files[max(room, 0) :]:
        try:
            os.remove(old)
            removed.append(old.name)
        except OSError:
            pass
    return removed
