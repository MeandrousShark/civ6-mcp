"""Keep tests away from the real game's DiplomacyManager.csv."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_real_diplomacy_log(monkeypatch, tmp_path):
    monkeypatch.setenv("CIV_MCP_DIPLOMACY_LOG", str(tmp_path / "absent" / "DiplomacyManager.csv"))
