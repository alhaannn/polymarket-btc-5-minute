"""
Verification tests for porting Top 3 Kaggle M09 finalists to production:
- M09_088_094 + R07_TwapLead + R46_TrailingProbStop in EdgeStrategy
- C04_Vault + C10_DailyRiskCapOverlay and C08_EquityEMAOverlay in CapitalManager
- Opt-in default isolation (live unchanged) & Telegram label resolution
"""
from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from polybot.capital.manager import CapitalManager, normalize_risk_overlay
from polybot.config import RiskConfig, StrategyConfig
from polybot.execution.paper import PaperExecutionEngine
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.feeds.health import FeedHealthTracker
from polybot.strategy import EdgeStrategy
from scripts.s3_nightly_sync import resolve_paper_slot_meta


def _warm_chainlink_strategy(trailing_stop: bool = True):
    cfg = StrategyConfig(
        strategy_name="edge",
        strategy_variant="M09_R7_R46_C4_C10",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.94,
        min_edge=0.025,
        z_min=1.3,
        min_lead_usd=5.0,
        use_twap_model=True,
        prefer_binance_spot=False,
        require_twap_lead=True,
        platt_a=0.8727,
        platt_b=0.0,
        use_5m_crypto_fee=True,
        early_exit=False,
        trailing_prob_stop=trailing_stop,
        trailing_prob_drop=0.28,
        trailing_prob_min_rem_sec=20.0,
        trailing_prob_min_exit_edge=0.05,
        stake_usd=2.0,
    )
    strat = EdgeStrategy(cfg)
    strat.set_dynamic_budgets(2.0, 0.0)
    ws = 1_797_300_000
    k = 100_000.0
    strat.reset_window(ws, k)
    health = FeedHealthTracker()
    books = {"Up": TokenOrderBook("tok-up"), "Down": TokenOrderBook("tok-dn")}

    for i in range(40):
        t = ws + 180.0 + i
        px = k + 35.0 + (0.4 if i % 2 == 0 else -0.4)
        health.record_tick("chainlink", px, int(t * 1000), now_ts=t)
        health.record_tick("binance", px, int(t * 1000), now_ts=t)
        health.record_twap_tick(k + 15.0, int(t * 1000), now_ts=t)
        books["Up"].apply_snapshot([{"price": 0.89, "size": 50.0}], [{"price": 0.90, "size": 50.0}], ts=t)
        books["Down"].apply_snapshot([{"price": 0.09, "size": 50.0}], [{"price": 0.10, "size": 50.0}], ts=t)
        strat.on_tick(px, t, books, health)

    return cfg, strat, ws, k, health, books


def test_opt_in_defaults_leave_live_unchanged():
    sc = StrategyConfig()
    rc = RiskConfig()
    assert sc.trailing_prob_stop is False
    assert rc.risk_overlay == "none"
    assert normalize_risk_overlay("daily_risk_cap") == "c10_daily_cap"
    assert normalize_risk_overlay("equity_ema") == "c08_equity_ema"
    assert normalize_risk_overlay("") == "none"


def test_m09_band_and_r46_trailing_prob_stop_triggers_and_closes_in_paper(tmp_path: Path):
    cfg, strat, ws, k, health, books = _warm_chainlink_strategy(trailing_stop=True)

    # 1. Ask @ 0.95 is outside M09 [0.88, 0.94] -> skipped cleanly
    t1 = ws + 225.0
    health.record_tick("chainlink", k + 75.0, int(t1 * 1000), now_ts=t1)
    health.record_twap_tick(k + 25.0, int(t1 * 1000), now_ts=t1)
    books["Up"].apply_snapshot([{"price": 0.93, "size": 50.0}], [{"price": 0.95, "size": 50.0}], ts=t1)
    assert strat.on_tick(k + 75.0, t1, books, health) is None

    # 2. Ask @ 0.90 enters cleanly
    t2 = ws + 226.0
    health.record_tick("chainlink", k + 75.0, int(t2 * 1000), now_ts=t2)
    health.record_twap_tick(k + 25.0, int(t2 * 1000), now_ts=t2)
    books["Up"].apply_snapshot([{"price": 0.89, "size": 50.0}], [{"price": 0.90, "size": 50.0}], ts=t2)
    sig_buy = strat.on_tick(k + 75.0, t2, books, health)
    assert sig_buy is not None
    assert sig_buy.action == "BUY"
    assert sig_buy.side == "Up"
    peak_entry = strat._peak_post_entry_prob
    assert peak_entry >= 0.92

    # Submit BUY into PaperExecutionEngine to confirm full lifecycle -> CLOSED_EARLY
    from polybot.execution.base import Order
    from polybot.execution.ledger import TradeLedger

    engine = PaperExecutionEngine(cfg, ledger=TradeLedger(tmp_path / "m09_r46.db"))
    buy_ord = Order(
        order_id="ord-buy-1",
        slug=sig_buy.slug,
        side=sig_buy.side,
        action="BUY",
        order_type="taker",
        price=sig_buy.price,
        usd_amount=sig_buy.cost_usd,
        shares=sig_buy.shares,
        created_at_ts=t2,
        latency_ms=400,
    )
    engine.submit_order(buy_ord)
    fills_buy = engine.process_pending_orders(t2 + 0.5, books)
    assert len(fills_buy) == 1

    # 3. Strengthen peak post-entry probability first
    t3 = ws + 235.0
    health.record_tick("chainlink", k + 120.0, int(t3 * 1000), now_ts=t3)
    books["Up"].apply_snapshot([{"price": 0.92, "size": 50.0}], [{"price": 0.93, "size": 50.0}], ts=t3)
    assert strat.on_tick(k + 120.0, t3, books, health) is None
    assert strat._peak_post_entry_prob > peak_entry

    # 4. Reversal drops spot below K with tau = 50s >= 20s, peak - p_cal >= 0.28,
    #    BUT best_bid <= p_cal (no >=0.05 exit edge) -> must NOT exit
    t4 = ws + 250.0
    health.record_tick("chainlink", k - 35.0, int(t4 * 1000), now_ts=t4)
    books["Up"].apply_snapshot([{"price": 0.10, "size": 50.0}], [{"price": 0.12, "size": 50.0}], ts=t4)
    assert strat.on_tick(k - 35.0, t4, books, health) is None

    # 5. Stale bid @ 0.45 while p_cal <= ~0.25 with tau = 40s >= 20s -> triggers R46 SELL!
    t5 = ws + 260.0
    health.record_tick("chainlink", k - 35.0, int(t5 * 1000), now_ts=t5)
    books["Up"].apply_snapshot([{"price": 0.45, "size": 50.0}], [{"price": 0.47, "size": 50.0}], ts=t5)
    sig_sell = strat.on_tick(k - 35.0, t5, books, health)
    assert sig_sell is not None
    assert sig_sell.action == "SELL"
    assert sig_sell.signal_type == "EARLY_EXIT"
    assert strat.active_position is None

    sell_ord = Order(
        order_id="ord-sell-1",
        slug=sig_sell.slug,
        side=sig_sell.side,
        action="SELL",
        order_type="taker",
        price=sig_sell.price,
        usd_amount=sig_sell.cost_usd,
        shares=sig_sell.shares,
        created_at_ts=t5,
        latency_ms=400,
    )
    engine.submit_order(sell_ord)
    fills_sell = engine.process_pending_orders(t5 + 0.5, books)
    assert len(fills_sell) == 1
    assert engine.settled_positions[-1].status == "CLOSED_EARLY"


def test_c10_daily_risk_cap_and_c08_equity_ema_overlays(tmp_path: Path):
    import time
    # C10: $20 starting equity -> daily loss budget = max($2.00, 0.12 * $20) = $2.40
    day1_ts = time.time()
    mgr10 = CapitalManager(
        db_path=tmp_path / "c10.db",
        starting_equity_usd=20.0,
        sizing_mode="vault_10",
        risk_overlay="c10_daily_cap",
        disable_daily_shutdown=True,
    )
    assert mgr10.get_dynamic_edge_stake_usd(current_ts=day1_ts) == pytest.approx(2.00)

    # Loss of $1.50 today -> remaining daily budget = $2.40 - $1.50 = $0.90 (< $1.00 min) -> HALT (0.0)
    mgr10.process_settlement("c10-l1", net_pnl_usd=-1.50, fee_usd=0.02, signal_type="EDGE")
    assert mgr10.get_dynamic_edge_stake_usd(current_ts=day1_ts) == pytest.approx(0.00)

    # Next UTC day resets budget -> resumes $1.85 base stake
    assert mgr10.get_dynamic_edge_stake_usd(current_ts=day1_ts + 86400.0) == pytest.approx(1.85)

    # Non-destructive reset clears same-day prior loss history cleanly
    mgr10.reset_equity_preserve_history(20.0)
    assert mgr10.get_dynamic_edge_stake_usd(current_ts=day1_ts) == pytest.approx(2.00)

    # C08: Equity-Curve 20-Trade EMA throttles size when current equity < EMA_20 without ever exceeding base
    mgr08 = CapitalManager(
        db_path=tmp_path / "c08.db",
        starting_equity_usd=50.0,
        sizing_mode="vault_10",
        risk_overlay="c08_equity_ema",
        disable_daily_shutdown=True,
    )
    # Ramp equity up so EMA climbs smoothly
    for idx in range(10):
        mgr08.process_settlement(f"c08-w{idx}", net_pnl_usd=3.0, fee_usd=0.02, signal_type="EDGE")
    # Draw down from peak -> total_equity drops below EMA_20
    mgr08.process_settlement("c08-loss", net_pnl_usd=-12.0, fee_usd=0.02, signal_type="EDGE")

    base_no_overlay = mgr08.get_vault_stake_usd()
    throttled = mgr08.get_dynamic_edge_stake_usd()
    assert base_no_overlay > 1.00
    assert 1.00 <= throttled < base_no_overlay


def test_telegram_labels_for_top3_m09_paper_configs(tmp_path: Path):
    proj = tmp_path / "proj"
    data_dir = proj / "data"
    data_dir.mkdir(parents=True)

    (proj / ".env.paper").write_text(
        "SIZING_MODE=vault_10\nTRAILING_PROB_STOP=true\nRISK_OVERLAY=c10_daily_cap\n",
        encoding="utf-8",
    )
    (proj / ".env.paper1").write_text(
        "SIZING_MODE=vault_10\nTRAILING_PROB_STOP=true\nRISK_OVERLAY=none\n",
        encoding="utf-8",
    )
    (proj / ".env.paper2").write_text(
        "SIZING_MODE=vault_10\nTRAILING_PROB_STOP=true\nRISK_OVERLAY=c08_equity_ema\n",
        encoding="utf-8",
    )

    rep = {"active_usd": 20.0, "vault_usd": 0.0, "vault_next_ms": 25.0}
    l0, n0 = resolve_paper_slot_meta(data_dir, "B0", "B0 (paper)", rep)
    l1, n1 = resolve_paper_slot_meta(data_dir, "B9", "B9 (paper1)", rep)
    l2, n2 = resolve_paper_slot_meta(data_dir, "B11", "B11 (paper2)", rep)

    assert l0 == "M09·C4+10" and "C10 DailyCap" in n0
    assert l1 == "M09·C4"
    assert l2 == "M09·C4+08" and "C08 EMA20" in n2


def test_edge_strategy_phantom_sell_prevented_after_buy_rejection(tmp_path: Path):
    from polybot.execution.base import Order
    from polybot.execution.ledger import TradeLedger

    cfg, strat, ws, k, health, books = _warm_chainlink_strategy(trailing_stop=True)
    assert not hasattr(strat, "on_order_rejected")

    t1 = ws + 225.0
    health.record_tick("chainlink", k + 75.0, int(t1 * 1000), now_ts=t1)
    health.record_twap_tick(k + 25.0, int(t1 * 1000), now_ts=t1)
    books["Up"].apply_snapshot([{"price": 0.89, "size": 50.0}], [{"price": 0.90, "size": 50.0}], ts=t1)

    sig = strat.on_tick(k + 75.0, t1, books, health)
    assert sig is not None and sig.action == "BUY"
    assert strat.has_traded is True and strat.active_position is not None

    # Simulate 400ms BUY rejection -> clear_unfilled_position leaves has_traded=True, clears active_position
    strat.clear_unfilled_position()
    assert strat.has_traded is True
    assert strat.active_position is None

    # Subsequent reversal dip MUST NOT generate a phantom SELL signal
    t2 = ws + 235.0
    health.record_tick("chainlink", k - 5.0, int(t2 * 1000), now_ts=t2)
    books["Up"].apply_snapshot([{"price": 0.62, "size": 50.0}], [{"price": 0.64, "size": 50.0}], ts=t2)
    assert strat.on_tick(k - 5.0, t2, books, health) is None

    # Second defense inside PaperExecutionEngine: reject orphan SELL if no open BUY position exists
    ledger = TradeLedger(tmp_path / "orphan_sell.db")
    engine = PaperExecutionEngine(cfg, ledger)
    orphan_sell = Order(
        order_id="orphan-sell-1",
        slug=sig.slug,
        side=sig.side,
        action="SELL",
        order_type="taker",
        price=0.62,
        usd_amount=0.68,
        shares=1.09,
        created_at_ts=t2,
        latency_ms=400,
    )
    engine.submit_order(orphan_sell)
    fills = engine.process_pending_orders(t2 + 0.5, books)
    assert fills == []
    assert orphan_sell.status == "REJECTED"
    assert orphan_sell.reject_reason == "no_open_position"


def test_c10_small_account_floor_keeps_paper_trading_below_10_only(tmp_path: Path):
    day1_ts = datetime.datetime(2026, 12, 15, 10, 0, 0, tzinfo=datetime.timezone.utc).timestamp()
    mgr = CapitalManager(
        db_path=tmp_path / "c10_small.db",
        starting_equity_usd=10.0,
        sizing_mode="vault_10",
        risk_overlay="c10_daily_cap",
        c10_floor_small_account_usd=10.0,
        disable_daily_shutdown=True,
    )
    assert mgr.get_dynamic_edge_stake_usd(current_ts=day1_ts) == pytest.approx(1.00)

    # Lose $1.27 on $10.00 -> equity=$8.73 (< $10.00) -> matches Notebook 06 sub_initial_base_bet ($1.00 floor)
    mgr.process_settlement("c10-s1", net_pnl_usd=-0.26, fee_usd=0.02, signal_type="EDGE")
    mgr.process_settlement("c10-s2", net_pnl_usd=-1.01, fee_usd=0.01, signal_type="EDGE")
    assert mgr.state.total_equity == pytest.approx(8.73, abs=1e-2)
    assert mgr.get_dynamic_edge_stake_usd(current_ts=day1_ts) == pytest.approx(1.00)

    # Once equity scales >= $10.00 ($12.00), C10 strict daily-loss halt applies normally when rem_budget < $1.00
    mgr2 = CapitalManager(
        db_path=tmp_path / "c10_above10.db",
        starting_equity_usd=12.0,
        sizing_mode="vault_10",
        risk_overlay="c10_daily_cap",
        c10_floor_small_account_usd=10.0,
        disable_daily_shutdown=True,
    )
    mgr2.process_settlement("c10-a1", net_pnl_usd=-1.20, fee_usd=0.01, signal_type="EDGE")
    assert mgr2.state.total_equity == pytest.approx(10.80, abs=1e-2)
    assert mgr2.get_dynamic_edge_stake_usd(current_ts=day1_ts) == pytest.approx(0.00)


def test_r46_max_exit_prob_blocks_favored_pullback_and_allows_flipped_reversal():
    """Verify TRAILING_PROB_MAX_EXIT_PROB=0.50 stops R46 from selling >50% favorites while catching <=0.50 reversals."""
    cfg, strat, ws, k, health, books = _warm_chainlink_strategy(trailing_stop=True)
    cfg.trailing_prob_max_exit_prob = 0.50

    # Enter Up @ 0.90
    t_enter = ws + 225.0
    health.record_tick("chainlink", k + 75.0, int(t_enter * 1000), now_ts=t_enter)
    health.record_twap_tick(k + 25.0, int(t_enter * 1000), now_ts=t_enter)
    books["Up"].apply_snapshot([{"price": 0.89, "size": 50.0}], [{"price": 0.90, "size": 50.0}], ts=t_enter)
    sig_buy = strat.on_tick(k + 75.0, t_enter, books, health)
    assert sig_buy is not None and sig_buy.action == "BUY"

    # Push peak_post_entry_prob up to ~0.998
    t_peak = ws + 235.0
    health.record_tick("chainlink", k + 180.0, int(t_peak * 1000), now_ts=t_peak)
    books["Up"].apply_snapshot([{"price": 0.93, "size": 50.0}], [{"price": 0.94, "size": 50.0}], ts=t_peak)
    assert strat.on_tick(k + 180.0, t_peak, books, health) is None
    assert strat._peak_post_entry_prob >= 0.98

    # Mild pullback: still above K (P_cal in ~0.55-0.72), peak - P_cal >= 0.28 and bid - P_cal >= 0.05
    # With max_exit_prob=0.50, MUST NOT panic-sell!
    t_pull = ws + 245.0
    spot_pull = k + 10.0
    health.record_tick("chainlink", spot_pull, int(t_pull * 1000), now_ts=t_pull)
    books["Up"].apply_snapshot([{"price": 0.85, "size": 50.0}], [{"price": 0.87, "size": 50.0}], ts=t_pull)
    m_pull = strat._compute_side_model(spot_pull, 55.0, strat.ewma_vol.get_short_vol_per_sec(), "Up", None)
    assert 0.50 < m_pull.p_calibrated <= 0.72
    assert strat._peak_post_entry_prob - m_pull.p_calibrated >= 0.28
    assert strat.on_tick(spot_pull, t_pull, books, health) is None
    assert strat.active_position is not None

    # Actual adverse flip: spot drops below K so P_cal <= 0.50 with bid >= P_cal + 0.05 -> MUST trigger R46!
    t_rev = ws + 255.0
    spot_rev = k - 15.0
    health.record_tick("chainlink", spot_rev, int(t_rev * 1000), now_ts=t_rev)
    books["Up"].apply_snapshot([{"price": 0.60, "size": 50.0}], [{"price": 0.62, "size": 50.0}], ts=t_rev)
    m_rev = strat._compute_side_model(spot_rev, 45.0, strat.ewma_vol.get_short_vol_per_sec(), "Up", None)
    assert m_rev.p_calibrated <= 0.50
    sig_sell = strat.on_tick(spot_rev, t_rev, books, health)
    assert sig_sell is not None
    assert sig_sell.action == "SELL"
    assert sig_sell.signal_type == "EARLY_EXIT"


def test_r46_persisted_bid_stop_blocks_transient_dip_and_triggers_on_sustained_collapse(monkeypatch):
    """Verify STOP_LOSS_BID_MAX=0.30 + 2s persistence ignores brief flashes and exits real collapses."""
    monkeypatch.setenv("STOP_LOSS_BID_MAX", "0.30")
    monkeypatch.setenv("STOP_LOSS_BID_MIN", "0.05")
    monkeypatch.setenv("STOP_LOSS_BID_PERSIST_SEC", "2.0")
    env_cfg = StrategyConfig.from_env()
    assert env_cfg.stop_loss_bid_max == pytest.approx(0.30)
    assert env_cfg.stop_loss_bid_min == pytest.approx(0.05)
    assert env_cfg.stop_loss_bid_persist_sec == pytest.approx(2.0)

    cfg, strat, ws, k, health, books = _warm_chainlink_strategy(trailing_stop=True)
    cfg.stop_loss_bid_max = 0.30
    cfg.stop_loss_bid_min = 0.05
    cfg.stop_loss_bid_persist_sec = 2.0

    # Enter Up @ 0.90
    t_enter = ws + 225.0
    health.record_tick("chainlink", k + 75.0, int(t_enter * 1000), now_ts=t_enter)
    health.record_twap_tick(k + 25.0, int(t_enter * 1000), now_ts=t_enter)
    books["Up"].apply_snapshot([{"price": 0.89, "size": 50.0}], [{"price": 0.90, "size": 50.0}], ts=t_enter)
    sig_buy = strat.on_tick(k + 75.0, t_enter, books, health)
    assert sig_buy is not None and sig_buy.action == "BUY"

    telem = strat.snapshot_telemetry(k + 75.0, t_enter, books, health)
    assert telem["stop_loss_bid_max"] == pytest.approx(0.30)
    assert telem["stop_loss_bid_persist_sec"] == pytest.approx(2.0)

    # 1. Brief 1.0s dip to bid=0.23 then bounce to 0.34 (1797762600 pattern) -> timer resets, NO exit
    books["Up"].apply_snapshot([{"price": 0.23, "size": 50.0}], [{"price": 0.25, "size": 50.0}], ts=ws + 260.0)
    assert strat.on_tick(k - 10.0, ws + 260.0, books, health) is None
    assert strat.on_tick(k - 10.0, ws + 261.0, books, health) is None
    books["Up"].apply_snapshot([{"price": 0.34, "size": 50.0}], [{"price": 0.36, "size": 50.0}], ts=ws + 261.5)
    assert strat.on_tick(k - 5.0, ws + 261.5, books, health) is None
    assert strat._bid_stop_since_ts is None

    # 2. Empty/dust book (bid=0.02 < 0.05 floor) -> must NOT sell into $0.02 dust
    books["Up"].apply_snapshot([{"price": 0.02, "size": 50.0}], [{"price": 0.05, "size": 50.0}], ts=ws + 262.0)
    assert strat.on_tick(k - 25.0, ws + 262.0, books, health) is None
    assert strat.on_tick(k - 25.0, ws + 264.5, books, health) is None

    # 3. Real collapse: bid <= 0.30 held for 2.0s with tau >= 20s -> triggers EARLY_EXIT
    books["Up"].apply_snapshot([{"price": 0.24, "size": 50.0}], [{"price": 0.26, "size": 50.0}], ts=ws + 270.0)
    assert strat.on_tick(k - 15.0, ws + 270.0, books, health) is None
    assert strat.on_tick(k - 15.0, ws + 271.5, books, health) is None
    sig_sell = strat.on_tick(k - 15.0, ws + 272.0, books, health)
    assert sig_sell is not None
    assert sig_sell.action == "SELL"
    assert sig_sell.signal_type == "EARLY_EXIT"
    assert sig_sell.price == pytest.approx(0.24)
    assert strat.active_position is None

    # 4. Tau < 20s guard: even sustained bid=0.20 with 15s left must NOT trigger
    cfg2, strat2, ws2, k2, health2, books2 = _warm_chainlink_strategy(trailing_stop=True)
    cfg2.stop_loss_bid_max = 0.30
    cfg2.stop_loss_bid_min = 0.05
    cfg2.stop_loss_bid_persist_sec = 2.0
    health2.record_tick("chainlink", k2 + 75.0, int((ws2 + 225.0) * 1000), now_ts=ws2 + 225.0)
    health2.record_twap_tick(k2 + 25.0, int((ws2 + 225.0) * 1000), now_ts=ws2 + 225.0)
    books2["Up"].apply_snapshot([{"price": 0.89, "size": 50.0}], [{"price": 0.90, "size": 50.0}], ts=ws2 + 225.0)
    assert strat2.on_tick(k2 + 75.0, ws2 + 225.0, books2, health2) is not None
    books2["Up"].apply_snapshot([{"price": 0.20, "size": 50.0}], [{"price": 0.22, "size": 50.0}], ts=ws2 + 281.0)
    assert strat2.on_tick(k2 - 10.0, ws2 + 281.0, books2, health2) is None
    assert strat2.on_tick(k2 - 10.0, ws2 + 284.0, books2, health2) is None


def test_spot_confirmed_bid_stop_requires_adverse_spot_and_15s_persist():
    """STOP_LOSS_REQUIRE_ADVERSE_SPOT=true + $0.50 / 1.5s blocks exits while spot is still ahead of K."""
    cfg, strat, ws, k, health, books = _warm_chainlink_strategy(trailing_stop=True)
    cfg.stop_loss_bid_max = 0.50
    cfg.stop_loss_bid_min = 0.05
    cfg.stop_loss_bid_persist_sec = 1.5
    cfg.stop_loss_require_adverse_spot = True

    t_enter = ws + 225.0
    health.record_tick("chainlink", k + 75.0, int(t_enter * 1000), now_ts=t_enter)
    health.record_twap_tick(k + 25.0, int(t_enter * 1000), now_ts=t_enter)
    books["Up"].apply_snapshot([{"price": 0.89, "size": 50.0}], [{"price": 0.90, "size": 50.0}], ts=t_enter)
    sig_buy = strat.on_tick(k + 75.0, t_enter, books, health)
    assert sig_buy is not None and sig_buy.action == "BUY"

    telem = strat.snapshot_telemetry(k + 75.0, t_enter, books, health)
    assert telem["stop_loss_require_adverse_spot"] is True
    assert telem["stop_loss_bid_max"] == pytest.approx(0.50)
    assert telem["stop_loss_bid_persist_sec"] == pytest.approx(1.5)

    # 1. Bid drops to 0.44 for 3 seconds, BUT Chainlink spot stays ahead (k + 6.0 > k) -> MUST NOT exit!
    books["Up"].apply_snapshot([{"price": 0.44, "size": 50.0}], [{"price": 0.46, "size": 50.0}], ts=ws + 250.0)
    assert strat.on_tick(k + 6.0, ws + 250.0, books, health) is None
    assert strat.on_tick(k + 6.0, ws + 253.0, books, health) is None
    assert strat._bid_stop_since_ts is None

    # 2. Spot crosses adversarially (k - 2.0 <= k) AND bid <= 0.50 holds for 1.5s -> triggers EARLY_EXIT!
    books["Up"].apply_snapshot([{"price": 0.45, "size": 50.0}], [{"price": 0.47, "size": 50.0}], ts=ws + 255.0)
    assert strat.on_tick(k - 2.0, ws + 255.0, books, health) is None
    assert strat.on_tick(k - 2.0, ws + 256.2, books, health) is None
    sig_sell = strat.on_tick(k - 2.0, ws + 256.6, books, health)
    assert sig_sell is not None
    assert sig_sell.action == "SELL"
    assert sig_sell.signal_type == "EARLY_EXIT"
    assert sig_sell.price == pytest.approx(0.45)
    assert strat.active_position is None


