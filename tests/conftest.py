import os
from pathlib import Path
import pytest


@pytest.fixture(autouse=True)
def isolate_test_environment(monkeypatch, tmp_path):
    """Ensures test runs default to standard test conditions and never mutate data/paper_ledger.db."""
    monkeypatch.setenv("DISABLE_DAILY_SHUTDOWN", "false")
    monkeypatch.setenv("SIZING_MODE", "canonical")
    monkeypatch.setenv("DAILY_LOSS_LIMIT_USD", "25.0")

    from polybot.execution.ledger import TradeLedger
    from polybot.capital.ledger import CapitalLedger

    orig_trade_init = TradeLedger.__init__
    orig_cap_init = CapitalLedger.__init__
    isolated_db = tmp_path / "isolated_default_paper_ledger.db"

    def _safe_trade_init(self, db_path: Path | str = Path("data/paper_ledger.db")):
        p = Path(db_path)
        if not p.is_absolute() and p == Path("data/paper_ledger.db"):
            db_path = isolated_db
        return orig_trade_init(self, db_path)

    def _safe_cap_init(self, db_path: Path | str = Path("data/paper_ledger.db")):
        p = Path(db_path)
        if not p.is_absolute() and p == Path("data/paper_ledger.db"):
            db_path = isolated_db
        return orig_cap_init(self, db_path)

    monkeypatch.setattr(TradeLedger, "__init__", _safe_trade_init)
    monkeypatch.setattr(CapitalLedger, "__init__", _safe_cap_init)
