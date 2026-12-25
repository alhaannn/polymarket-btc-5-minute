from pathlib import Path
import pytest
from starlette.testclient import TestClient

from polybot.dashboard.server import create_dashboard_app
from polybot.dashboard.state import DashboardState
from polybot.execution.ledger import TradeLedger


@pytest.fixture
def client_and_state(tmp_path):
    ledger = TradeLedger(tmp_path / "dashboard_test_ledger.db")
    state = DashboardState()
    state.set_bot_status("RUNNING")
    state.update_clock("btc-updown-5m-1000", 1000, 1300, 185.0, 115.0, "ACTIVE", True)
    state.update_probabilities(up_prob=0.905, down_prob=0.095, up_bid=0.895, down_bid=0.085, latency_ms=12.5)

    app = create_dashboard_app(state, ledger)
    client = TestClient(app)
    return client, state, ledger


def test_dashboard_index_html(client_and_state):
    client, state, ledger = client_and_state
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Polymarket" in resp.text
    assert "Workstation" in resp.text


def test_dashboard_api_state(client_and_state):
    client, state, ledger = client_and_state
    resp = client.get("/api/state")
    assert resp.status_code == 200
    data = resp.json()
    assert data["bot_status"] == "RUNNING"
    assert data["current_slug"] == "btc-updown-5m-1000"
    assert data["phase"] == "ACTIVE"
    assert data["is_trading_allowed"] is True
    assert data["up_prob"] == 0.905
    assert data["down_prob"] == 0.095
    assert data["latency_ms"] == 12.5


def test_dashboard_api_performance_and_trades(client_and_state):
    client, state, ledger = client_and_state
    # Add a mock trade in ledger
    ledger.record_trade(
        order_id="test-ord-1",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        signal_type="INITIAL",
        stake_usd=1.0,
        shares=1.1,
        avg_price=0.90,
        fee_usd=0.001,
        exec_ts=1000.0,
        status="OPEN",
    )

    resp_trades = client.get("/api/trades")
    assert resp_trades.status_code == 200
    trades = resp_trades.json()
    assert len(trades) == 1
    assert trades[0]["order_id"] == "test-ord-1"

    resp_perf = client.get("/api/performance")
    assert resp_perf.status_code == 200
    perf = resp_perf.json()
    assert "lifetime" in perf
    assert perf["lifetime"]["total_trades"] == 1


def test_dashboard_api_control(client_and_state):
    client, state, ledger = client_and_state
    resp = client.post("/api/control", json={"action": "pause"})
    assert resp.status_code == 200
    assert state.pop_requested_action() == "PAUSE"


def test_dashboard_edge_telemetry_and_non_destructive_stats_reset(tmp_path):
    import time
    from polybot.capital import CapitalManager
    from polybot.config import StrategyConfig
    from polybot.feeds.clob_ws import TokenOrderBook
    from polybot.feeds.health import FeedHealthTracker
    from polybot.strategy import EdgeStrategy

    db_file = tmp_path / "reset_stats_test.db"
    cap_mgr = CapitalManager(db_path=db_file, starting_equity_usd=20.0)
    ledger = TradeLedger(db_path=db_file)
    old_ts = time.time() - 60.0
    ledger.record_trade(
        order_id="old-1",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        signal_type="INITIAL",
        stake_usd=5.0,
        shares=5.5,
        avg_price=0.90,
        fee_usd=0.035,
        exec_ts=old_ts,
        status="OPEN",
    )
    ledger.settle_slug("btc-updown-5m-1000", winner="Down", settled_at_ts=old_ts + 30.0)

    # Non-destructive $50 equity reset must preserve trade history while clearing session stats
    cap_mgr.reset_equity_preserve_history(50.0)
    reset_ts = cap_mgr.ledger.get_latest_equity_reset_ts()
    assert reset_ts is not None

    state = DashboardState()
    state.execution_mode = "paper2"
    state.strategy_name = "edge"
    state.strategy_variant = "B11"
    state.starting_equity_usd = 50.0
    state.stake_usd = 5.0
    state.session_baseline_ts = reset_ts
    state.update_capital(cap_mgr.state.to_dict())

    strat = EdgeStrategy(StrategyConfig(
        strategy_name="edge",
        strategy_variant="B11",
        stake_usd=5.0,
        use_twap_model=True,
        use_5m_crypto_fee=True,
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.04,
        z_min=1.5,
    ))
    strat.reset_window(1000, 60000.0)
    health = FeedHealthTracker()
    health.record_tick("chainlink", 60050.0, 1250000, now_ts=1250.0)
    health.record_tick("binance", 60125.0, 1250000, now_ts=1250.0)
    b_up = TokenOrderBook("u1")
    b_up.apply_snapshot([{"price": "0.88", "size": "100"}], [{"price": "0.90", "size": "100"}], ts=1250.0)
    b_dn = TokenOrderBook("d1")
    b_dn.apply_snapshot([{"price": "0.09", "size": "100"}], [{"price": "0.11", "size": "100"}], ts=1250.0)
    state.edge_telemetry = strat.snapshot_telemetry(60050.0, 1250.0, {"Up": b_up, "Down": b_dn}, health=health, official_twap=60040.0)

    app = create_dashboard_app(state, ledger, capital_mgr=cap_mgr)
    client = TestClient(app)

    perf = client.get("/api/performance").json()
    assert perf["lifetime"]["total_trades"] == 0
    assert perf["lifetime"]["net_pnl_usd"] == 0.0
    assert perf["all_time_trades_count"] == 1

    trades = client.get("/api/trades").json()
    assert len(trades) == 1
    assert trades[0]["order_id"] == "old-1"

    st = client.get("/api/state").json()
    assert st["strategy_variant"] == "B11"
    assert st["edge_telemetry"]["strike_k"] == 60000.0
    assert st["edge_telemetry"]["chainlink_twap"] == 60040.0
    from polybot.execution.fees import calculate_polymarket_5m_crypto_fee
    assert st["edge_telemetry"]["sides"]["Up"]["fee_per_share"] == pytest.approx(
        calculate_polymarket_5m_crypto_fee(1.0, 0.90), abs=1e-5
    )

    idx = client.get("/")
    assert idx.status_code == 200
    assert "card-edge-oracle" in idx.text
    assert "panel-edge-gates" in idx.text
    assert "POLYBOT ORACLE" in idx.text
    assert "POLYBOLT ORACLE" not in idx.text
    assert st["edge_telemetry"]["crypto_fee_coeff"] == pytest.approx(0.05, abs=1e-6)

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    assert "0.07" not in js_resp.text
    assert "crypto_fee_coeff" in js_resp.text
    assert "C11 Kelly" in js_resp.text
    assert "C7 InvRisk" in js_resp.text
    assert "Bid30" in js_resp.text
    assert "SpotAdv50" in js_resp.text


def test_dashboard_capital_regime_kelly_and_inverse_risk_open_exposure(tmp_path: Path):
    """/api/capital computes dynamic stake and open_exposure for C11/C07 instead of falling back to flat stake."""
    from polybot.capital import CapitalManager
    from polybot.dashboard.server import create_dashboard_app
    from polybot.dashboard.state import DashboardState
    from polybot.execution.ledger import TradeLedger

    db_path = tmp_path / "cap_api.db"
    cap_mgr = CapitalManager(
        db_path=db_path,
        starting_equity_usd=10.0,
        sizing_mode="regime_kelly",
        risk_overlay="c08_equity_ema",
        vault_max_stake_usd=25.0,
    )
    ledger = TradeLedger(db_path)

    class _StubEngine:
        def get_open_exposure(self):
            return 2.50

    class _StubReconciler:
        def __init__(self):
            self.engine = _StubEngine()

    state = DashboardState()
    state.strategy_name = "edge"
    state.sizing_mode = "regime_kelly"
    state.stake_usd = 1.0
    state.edge_telemetry = {
        "vol_regime": "low",
        "er_120s": 0.90,
        "vol_spike_ratio": 1.0,
        "sides": {"Up": {"p_cal": 0.95}, "Down": {"p_cal": 0.05}},
    }

    app = create_dashboard_app(
        state=state,
        ledger=ledger,
        capital_mgr=cap_mgr,
        reconciler=_StubReconciler(),
    )
    client = TestClient(app)

    cap = client.get("/api/capital").json()
    assert cap["sizing_mode"] == "regime_kelly"
    assert cap["risk_overlay"] == "c08_equity_ema"
    assert cap["open_exposure"] == pytest.approx(2.50, abs=1e-6)
    assert cap["active_funds_reserved"] == pytest.approx(2.50, abs=1e-6)
    assert cap["spendable_active_funds"] == pytest.approx(7.50, abs=1e-6)
    assert cap["current_initial_budget"] >= 1.0

    # Verify inverse_risk also works cleanly
    cap_mgr.sizing_mode = "inverse_risk"
    cap_mgr.risk_overlay = "c10_daily_cap"
    cap2 = client.get("/api/capital").json()
    assert cap2["sizing_mode"] == "inverse_risk"
    assert cap2["c10_status"]["active"] is True
    assert cap2["current_initial_budget"] >= 1.0

