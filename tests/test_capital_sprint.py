import math
from types import SimpleNamespace

from polybot.capital.manager import CapitalManager
from polybot.capital.sizing import DynamicTradeBudgetCalculator
from polybot.config import RiskConfig
from polybot.execution.ledger import TradeLedger
from polybot.main import _get_effective_risk_baseline_ts, _maybe_advance_live_sprint
from polybot.risk import RiskManager


def _make_sprint_mgr(tmp_path, total_usd=21.47, sprint_enabled=True, sprint_id="sprint_10_to_20"):
    db = tmp_path / "sprint_test.db"
    mgr = CapitalManager(
        db_path=db,
        starting_equity_usd=total_usd,
        sizing_mode="regime_kelly",
        risk_overlay="c08_equity_ema",
        vault_min_stake_usd=1.0,
        vault_max_stake_usd=25.0,
        sprint_enabled=sprint_enabled,
        sprint_id=sprint_id,
        sprint_active_seed_usd=10.0,
        sprint_target_active_usd=20.0,
        sprint_roll_fraction=0.985,
        sprint_max_stake_usd=20.50,
        sprint_max_bullets=2,
    )
    return db, mgr


def test_sprint_disabled_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("SPRINT_ENABLED", raising=False)
    cfg = RiskConfig.from_env()
    assert cfg.sprint_enabled is False
    _, mgr = _make_sprint_mgr(tmp_path, total_usd=21.47, sprint_enabled=False)
    assert mgr.ensure_sprint_initialized() is None
    assert mgr.is_sprint_active() is False
    assert math.isclose(mgr.state.active_capital, 21.47, rel_tol=1e-6)
    assert mgr.state.protected_capital == 0.0


def test_sprint_bullet1_split_wallet_sync_and_target_completion(tmp_path):
    db, mgr = _make_sprint_mgr(tmp_path, total_usd=21.47, sprint_enabled=True)
    evt = mgr.ensure_sprint_initialized(current_ts=1_798_500_000.0)
    assert evt is not None
    assert evt["event"] == "bullet1_started"
    assert math.isclose(mgr.state.active_capital, 10.00, abs_tol=1e-6)
    assert math.isclose(mgr.state.protected_capital, 11.47, abs_tol=1e-6)
    assert mgr.is_sprint_active() is True

    # Idempotent re-init + wallet sync during Bullet 1 preserves Protected $11.47
    assert mgr.ensure_sprint_initialized(current_ts=1_798_500_005.0) is None
    assert math.isclose(mgr.get_dynamic_edge_stake_usd(), 9.85, abs_tol=1e-6)

    mgr.sync_live_wallet_balance(22.37)
    assert math.isclose(mgr.state.active_capital, 10.90, abs_tol=1e-6)
    assert math.isclose(mgr.state.protected_capital, 11.47, abs_tol=1e-6)
    assert math.isclose(mgr.get_dynamic_edge_stake_usd(), 10.73, abs_tol=1e-6)

    # Restart reloads Sprint status cleanly from SQLite
    mgr_reloaded = CapitalManager(
        db_path=db,
        starting_equity_usd=22.37,
        sizing_mode="regime_kelly",
        risk_overlay="c08_equity_ema",
        sprint_enabled=True,
        sprint_id="sprint_10_to_20",
    )
    assert mgr_reloaded.is_sprint_active() is True
    assert math.isclose(mgr_reloaded.state.protected_capital, 11.47, abs_tol=1e-6)

    # Roll remaining wins until Active >= $20.00
    for idx in range(2, 10):
        stake = mgr_reloaded.get_dynamic_edge_stake_usd()
        win_pnl = round(stake * 0.091, 2)
        mgr_reloaded.process_settlement(
            settlement_id=f"win-{idx}",
            net_pnl_usd=win_pnl,
            fee_usd=0.01,
            signal_type="INITIAL",
        )
        done_evt = mgr_reloaded.evaluate_sprint_after_settlement(
            net_pnl_usd=win_pnl,
            current_ts=1_798_500_000.0 + idx * 300.0,
        )
        if done_evt is not None:
            assert done_evt["event"] == "sprint_completed"
            break

    assert mgr_reloaded.is_sprint_active() is False
    assert mgr_reloaded.state.protected_capital == 0.0
    assert mgr_reloaded.state.total_equity >= 31.47
    # Reverted to C11+C08 (~10% Kelly), NOT all-in $31
    post_stake = mgr_reloaded.get_dynamic_edge_stake_usd(er_120s=0.35, vol_ratio=1.0, model_prob=0.95)
    assert 1.0 <= post_stake <= 5.50
    assert mgr_reloaded.ensure_sprint_initialized() is None


def test_sprint_bullet1_loss_unlocks_bullet2_resets_risk_and_exhausts_on_second_loss(tmp_path):
    db, mgr = _make_sprint_mgr(tmp_path, total_usd=21.47, sprint_enabled=True)
    mgr.ensure_sprint_initialized(current_ts=1_798_500_000.0)
    ledger = TradeLedger(db)

    class _FakeDash:
        def __init__(self):
            self.session_shutdown_active = False
            self.session_shutdown_reason = ""
            self.cooldown_until_ts = None
            self.cooldown_reason = ""
            self.logs = []

        def add_log(self, tag, msg):
            self.logs.append((tag, msg))

    risk_cfg = RiskConfig(
        sizing_mode="regime_kelly",
        risk_overlay="c08_equity_ema",
        daily_loss_limit_usd=25.0,
        daily_loss_min_usd=6.0,
        pause_consecutive_losses=3,
        pause_duration_windows=3,
        sprint_enabled=True,
        sprint_id="sprint_10_to_20",
    )
    risk = RiskManager(risk_cfg)
    dash = _FakeDash()

    # Bullet 1 loses -$9.85 -> triggers RiskManager $6 daily loss limit before Bullet 2 unlocks!
    mgr.process_settlement("b1-loss", net_pnl_usd=-9.85, fee_usd=0.01, signal_type="INITIAL")
    risk.record_trade_settled(-9.85, 9.85, current_window_idx=100, current_ts=1_798_500_300.0)
    assert risk.check_trade_allowed(9.85, 101, active_capital_usd=10.0, current_ts=1_798_500_301.0)[0] is False

    evt2 = _maybe_advance_live_sprint(
        is_live=True,
        capital_mgr=mgr,
        ledger=ledger,
        risk=risk,
        dash_state=dash,
        net_pnl_usd=-9.85,
        current_ts=1_798_500_301.0,
    )
    assert evt2 is not None
    assert evt2["event"] == "bullet2_started"
    assert math.isclose(mgr.state.active_capital, 10.00, abs_tol=1e-6)
    assert math.isclose(mgr.state.protected_capital, 1.62, abs_tol=1e-6)
    assert mgr.is_sprint_active() is True
    assert math.isclose(mgr.get_dynamic_edge_stake_usd(), 9.85, abs_tol=1e-6)
    # Daily loss lock cleared so Bullet 2 can trade immediately!
    assert risk.check_trade_allowed(9.85, 101, active_capital_usd=mgr.state.active_capital, current_ts=1_798_500_302.0)[0] is True
    # Effective baseline advances past Bullet 1 across restarts
    assert _get_effective_risk_baseline_ts(mgr, risk_cfg) is not None

    # Wallet sync during Bullet 2 preserves $1.62 remnant
    mgr.sync_live_wallet_balance(11.62)
    assert math.isclose(mgr.state.active_capital, 10.00, abs_tol=1e-6)
    assert math.isclose(mgr.state.protected_capital, 1.62, abs_tol=1e-6)

    # Bullet 2 also loses -$9.85 -> Sprint exhausts cleanly, releases $1.77 remnant, reverts to C11+C08
    mgr.process_settlement("b2-loss", net_pnl_usd=-9.85, fee_usd=0.01, signal_type="INITIAL")
    evt3 = _maybe_advance_live_sprint(
        is_live=True,
        capital_mgr=mgr,
        ledger=ledger,
        risk=risk,
        dash_state=dash,
        net_pnl_usd=-9.85,
        current_ts=1_798_500_600.0,
    )
    assert evt3 is not None
    assert evt3["event"] == "sprint_exhausted"
    assert mgr.is_sprint_active() is False
    assert math.isclose(mgr.state.active_capital, 1.77, abs_tol=1e-6)
    assert mgr.state.protected_capital == 0.0
    assert mgr.ensure_sprint_initialized() is None


def test_sprint_budget_validator_accepts_full_roll_stakes(tmp_path):
    _, mgr = _make_sprint_mgr(tmp_path, total_usd=21.47, sprint_enabled=True)
    mgr.ensure_sprint_initialized(current_ts=1_798_500_000.0)
    stake = mgr.get_dynamic_edge_stake_usd()
    calc = DynamicTradeBudgetCalculator(min_order_usd=1.0, taker_fee_rate=0.001, sizing_mode="regime_kelly")
    res = calc.validate_order_budget(
        signal_type="INITIAL",
        active_capital_usd=mgr.state.active_capital,
        open_exposure_usd=0.0,
        override_budget_usd=stake,
        allow_adaptive_clamping=True,
    )
    assert res.allowed is True
    assert math.isclose(res.approved_budget_usd, stake, abs_tol=1e-6)


def test_dashboard_capital_exposes_sprint_status_and_card(tmp_path):
    from starlette.testclient import TestClient
    from polybot.dashboard.server import create_dashboard_app
    from polybot.dashboard.state import DashboardState

    db, mgr = _make_sprint_mgr(tmp_path, total_usd=21.47, sprint_enabled=True)
    mgr.ensure_sprint_initialized(current_ts=1_798_500_000.0)
    ledger = TradeLedger(db)
    state = DashboardState()
    state.execution_mode = "live"
    state.strategy_name = "edge"
    state.sizing_mode = "regime_kelly"
    app = create_dashboard_app(state, ledger, capital_mgr=mgr)
    client = TestClient(app)

    html_resp = client.get("/")
    assert html_resp.status_code == 200
    assert "strip-sprint-progress" in html_resp.text

    cap_resp = client.get("/api/capital")
    assert cap_resp.status_code == 200
    data = cap_resp.json()
    assert math.isclose(data["active_capital"], 10.00, abs_tol=1e-6)
    assert math.isclose(data["protected_capital"], 11.47, abs_tol=1e-6)
    assert math.isclose(data["current_initial_budget"], 9.85, abs_tol=1e-6)
    sp = data["sprint_status"]
    assert sp["enabled"] is True
    assert sp["active"] is True
    assert sp["bullet"] == 1
    assert sp["max_bullets"] == 2
