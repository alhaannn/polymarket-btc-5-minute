"""
Verification tests for Week-3 production & paper-lab promotions:
- R31_OFIAlignment (`BinanceFeed` taker flow -> `FeedHealthTracker` -> `FilterEngine` -> `EdgeStrategy`)
- R48_ConfidenceTierMultiplier (post-compounding [0.75x, 1.25x] capped stake + book re-walk)
- R50_RollingWinRateThrottle (persistent 20-trade trailing WR vs break-even Z elevation)
- C07_InverseRiskBudget (`sizing_mode="inverse_risk"` + C10/C08 overlays in `CapitalManager`)
- Dashboard UI labels in `polybot/dashboard/static/app.js`
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from polybot.capital.ledger import CapitalLedger
from polybot.capital.manager import CapitalManager
from polybot.config import StrategyConfig
from polybot.feeds.binance import BinanceFeed
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.feeds.health import FeedHealthTracker
from polybot.strategy import EdgeStrategy


def test_w3_rule_defaults_backward_compatible():
    cfg = StrategyConfig()
    assert cfg.require_ofi_align is False
    assert cfg.enable_r48_conf_tier is False
    assert cfg.enable_r50_wr_throttle is False


def test_binance_feed_flow_and_r31_ofi_alignment():
    ticks = []
    bf = BinanceFeed(on_tick=lambda t: ticks.append(t))
    bf._process_message(json.dumps({"e": "trade", "s": "BTCUSDT", "p": "100000.0", "q": "1.5", "m": False, "T": 1797300000000}))
    bf._process_message(json.dumps({"e": "trade", "s": "BTCUSDT", "p": "99999.0", "q": "0.5", "m": True, "T": 1797300001000}))

    assert len(ticks) == 2
    assert ticks[0]["qty"] == pytest.approx(1.5)
    assert ticks[0]["is_buyer_maker"] is False
    assert ticks[1]["is_buyer_maker"] is True

    cfg = StrategyConfig(
        strategy_name="edge",
        entry_start_sec=180.0,
        entry_end_sec=245.0,
        price_min=0.85,
        price_max=0.96,
        min_edge=0.025,
        z_min=1.2,
        min_lead_usd=5.0,
        use_twap_model=True,
        platt_a=0.8727,
        use_5m_crypto_fee=True,
        early_exit=False,
        require_ofi_align=True,
        stake_usd=2.0,
    )
    strat = EdgeStrategy(cfg)
    ws = 1_797_300_000
    k = 100_000.0
    strat.reset_window(ws, k)
    health = FeedHealthTracker()
    books = {"Up": TokenOrderBook("tok-up"), "Down": TokenOrderBook("tok-dn")}

    for i in range(40):
        t = ws + 160.0 + i
        px = k + 35.0 + (0.3 if i % 2 == 0 else -0.3)
        health.record_tick("chainlink", px, int(t * 1000), now_ts=t)
        health.record_tick("binance", px, int(t * 1000), now_ts=t)
        books["Up"].apply_snapshot([{"price": 0.87, "size": 50.0}], [{"price": 0.88, "size": 50.0}], ts=t)
        books["Down"].apply_snapshot([{"price": 0.11, "size": 50.0}], [{"price": 0.12, "size": 50.0}], ts=t)
        strat.on_tick(px, t, books, health)

    # Misaligned negative 5s taker flow blocks Up entry
    t_bad = ws + 205.0
    health.record_tick("chainlink", k + 75.0, int(t_bad * 1000), now_ts=t_bad)
    health.record_tick("binance", k + 75.0, int(t_bad * 1000), now_ts=t_bad)
    health.record_binance_flow(int(t_bad * 1000), 1.5, is_buyer_maker=True)  # -1.5 BTC sell
    books["Up"].apply_snapshot([{"price": 0.87, "size": 50.0}], [{"price": 0.88, "size": 50.0}], ts=t_bad)
    assert strat.on_tick(k + 75.0, t_bad, books, health) is None

    # Strong buyer-initiated burst flips 5s & 30s OFI positive -> Up entry triggers cleanly
    t_ok = ws + 206.0
    health.record_tick("chainlink", k + 75.0, int(t_ok * 1000), now_ts=t_ok)
    health.record_tick("binance", k + 75.0, int(t_ok * 1000), now_ts=t_ok)
    health.record_binance_flow(int(t_ok * 1000), 4.0, is_buyer_maker=False)  # +4.0 BTC buy
    books["Up"].apply_snapshot([{"price": 0.87, "size": 50.0}], [{"price": 0.88, "size": 50.0}], ts=t_ok)
    sig = strat.on_tick(k + 75.0, t_ok, books, health)
    assert sig is not None and sig.action == "BUY" and sig.side == "Up"


def test_r48_confidence_tier_and_r50_wr_throttle():
    cfg = StrategyConfig(
        strategy_name="edge",
        entry_start_sec=220.0,
        entry_end_sec=245.0,
        price_min=0.87,
        price_max=0.95,
        min_edge=0.025,
        z_min=1.6,
        min_lead_usd=5.0,
        use_twap_model=True,
        platt_a=0.8727,
        use_5m_crypto_fee=True,
        early_exit=False,
        enable_r48_conf_tier=True,
        enable_r50_wr_throttle=True,
        r48_max_stake_usd=25.0,
        stake_usd=4.0,
    )
    strat = EdgeStrategy(cfg)
    strat.set_dynamic_budgets(4.0, 0.0, max_cap_usd=25.0)

    # Record 5 straight losses at 0.90 -> WR=0.0 < (0.90-0.02) -> max Z bump +0.40 => 2.00
    for _ in range(5):
        strat.record_settled_trade(won=False, avg_entry_price=0.90, fee_usd=0.02, shares=4.44)
    assert strat._effective_z_min() == pytest.approx(2.00)

    ws = 1_797_305_000
    k = 100_000.0
    strat.reset_window(ws, k)
    # Must persist across reset_window()
    assert strat._effective_z_min() == pytest.approx(2.00)

    health = FeedHealthTracker()
    books = {"Up": TokenOrderBook("tok-up"), "Down": TokenOrderBook("tok-dn")}
    sig = None
    for i in range(42):
        t = ws + 180.0 + i
        px = k + 60.0 + i * 2.0 + (4.0 if i % 2 == 0 else -4.0)
        health.record_tick("chainlink", px, int(t * 1000), now_ts=t)
        health.record_tick("binance", px, int(t * 1000), now_ts=t)
        books["Up"].apply_snapshot([{"price": 0.87, "size": 50.0}], [{"price": 0.88, "size": 50.0}], ts=t)
        books["Down"].apply_snapshot([{"price": 0.11, "size": 50.0}], [{"price": 0.12, "size": 50.0}], ts=t)
        sig = strat.on_tick(px, t, books, health)
        if sig is not None:
            break
    assert sig is not None
    assert sig.cost_usd == pytest.approx(5.00)


def test_c07_inverse_risk_budget_with_c10_and_invariants(tmp_path: Path):
    ledger = CapitalLedger(str(tmp_path / "c07_test.db"))
    mgr = CapitalManager(
        ledger=ledger,
        starting_equity_usd=20.0,
        sizing_mode="inverse_risk",
        risk_overlay="c10_daily_cap",
        c10_daily_loss_pct=0.12,
        c10_min_daily_budget_usd=2.05,
        vault_min_stake_usd=1.0,
        vault_max_stake_usd=25.0,
    )
    mgr.verify_invariants()

    # For active=$20, p=0.95 -> loss_prob=0.05 -> raw=0.20/0.05=$4.00, C07 cap=0.15*20=$3.00
    assert mgr.get_inverse_risk_stake_usd(model_prob=0.95) == pytest.approx(3.00)
    # With C10 12% daily budget ($2.40) overlay active, dynamic stake clamps cleanly to $2.40
    st_95 = mgr.get_dynamic_edge_stake_usd(model_prob=0.95)
    assert st_95 == pytest.approx(2.40)

    # Settlement grows equity without Vault lock
    mgr.process_settlement("settle-c07-1", net_pnl_usd=1.00, fee_usd=0.01)
    assert mgr.state.total_equity == pytest.approx(21.00)
    assert mgr.state.protected_capital == pytest.approx(0.00)
    mgr.verify_invariants()


def test_dashboard_app_js_supports_w3_strategies():
    app_js = (Path(__file__).resolve().parents[1] / "polybot" / "dashboard" / "static" / "app.js").read_text(encoding="utf-8")
    assert "isRegimeKelly" in app_js
    assert "isInverseRisk" in app_js
    assert "M10_R5x" in app_js
    assert "M08" in app_js
    assert "M05" in app_js
