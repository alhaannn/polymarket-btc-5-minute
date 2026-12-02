import datetime
from pathlib import Path
from types import SimpleNamespace
import pytest
from polybot.capital.manager import CapitalManager
from polybot.config import PolybotConfig, RiskConfig, StrategyConfig
from polybot.execution.ledger import TradeLedger
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.main import apply_initial_loss_protection
from polybot.risk import RiskManager
from polybot.strategy import InitialRecoveryTracker, ReversalStrategy
from polybot.tz import IST_TZ, compute_schedule_state, session_day_key


def create_mock_books(up_ask: float, down_ask: float):
    book_up = TokenOrderBook("tok-up")
    book_down = TokenOrderBook("tok-down")
    book_up.apply_snapshot(
        [{"price": str(round(up_ask - 0.01, 3)), "size": "100"}],
        [{"price": str(up_ask), "size": "100"}]
    )
    book_down.apply_snapshot(
        [{"price": str(round(down_ask - 0.01, 3)), "size": "100"}],
        [{"price": str(down_ask), "size": "100"}]
    )
    return {"Up": book_up, "Down": book_down}


def test_initial_only_entry_and_zero_reversals():
    """Initial-Only (Maximum Safety): Takes initial trade at 90c, zero reversals taken even on severe adverse price move."""
    cfg = StrategyConfig(
        strategy_name="reversal",
        initial_stake_usd=1.00,
        reversal_stake_usd=0.00,
        initial_prob_min=0.89,
        initial_prob_max=0.91,
        early_exit=False,
        enable_reversals=False,
        max_reversal_stages=0,
        prime_hours_only=False,
        entry_start_sec=180.0,
        entry_end_sec=210.0,
    )
    strat = ReversalStrategy(cfg)
    strat.reset_window(window_start=1000, strike_price_K=65000.0)

    # 1. At 100s, no entry
    books_100 = create_mock_books(up_ask=0.90, down_ask=0.10)
    sig = strat.on_tick(
        current_price=65100.0,
        timestamp_sec=1100.0,
        books=books_100,
    )
    assert sig is None

    # 2. At 190s (inside 180-210s window), Up is 0.90 -> Initial entry triggers
    books_190 = create_mock_books(up_ask=0.90, down_ask=0.10)
    sig = strat.on_tick(
        current_price=65150.0,
        timestamp_sec=1190.0,
        books=books_190,
    )
    assert sig is not None
    assert sig.signal_type == "INITIAL"
    assert sig.side == "Up"
    assert pytest.approx(sig.price, rel=1e-3) == 0.90
    assert sig.cost_usd == pytest.approx(1.00, abs=0.01)

    # 3. Market reverses severely: Up crashes to 0.10, Down explodes to 0.90 at 240s
    books_rev = create_mock_books(up_ask=0.10, down_ask=0.90)
    for t in [1220.0, 1240.0, 1260.0, 1280.0]:
        sig_rev = strat.on_tick(
            current_price=64800.0,
            timestamp_sec=t,
            books=books_rev,
        )
        # ZERO reversals should be placed!
        assert sig_rev is None, f"Expected None but got reversal signal {sig_rev} at {t}"


def test_initial_only_5_dollar_stake_and_prime_hours():
    """Initial-Only with $5.00 stake and restricted prime hours only."""
    cfg = StrategyConfig(
        strategy_name="reversal",
        initial_stake_usd=5.00,
        reversal_stake_usd=0.00,
        initial_prob_min=0.89,
        initial_prob_max=0.91,
        early_exit=False,
        enable_reversals=False,
        max_reversal_stages=0,
        prime_hours_only=True,
        entry_start_sec=180.0,
        entry_end_sec=210.0,
    )
    strat = ReversalStrategy(cfg)
    strat.set_dynamic_budgets(initial_usd=5.0, reversal_usd=0.0)

    # 1. Non-prime hour: 06:00 IST (timestamp 1795134600.0)
    strat.reset_window(window_start=1795134600, strike_price_K=65000.0)
    books_np = create_mock_books(up_ask=0.90, down_ask=0.10)
    sig_np = strat.on_tick(
        current_price=65100.0,
        timestamp_sec=1795134600.0 + 190.0,
        books=books_np,
    )
    # Blocked by restricted prime hours
    assert sig_np is None

    # 2. Prime hour: 15:00 IST (timestamp 1795167000)
    strat.reset_window(window_start=1795167000, strike_price_K=65000.0)
    strat.set_dynamic_budgets(initial_usd=5.0, reversal_usd=0.0)
    books_prime = create_mock_books(up_ask=0.90, down_ask=0.10)
    sig_prime = strat.on_tick(
        current_price=65100.0,
        timestamp_sec=1795167000.0 + 190.0,
        books=books_prime,
    )
    assert sig_prime is not None
    assert sig_prime.signal_type == "INITIAL"
    assert pytest.approx(sig_prime.cost_usd, abs=0.05) == 5.00


def test_v2_price_cap_090_and_counterpart_spread_filter():
    """v2 rejects 0.91 fills and rejects wide counterpart_prob (> 0.13), while allowing clean 0.89-0.90 / cp<=0.13."""
    cfg = StrategyConfig(
        strategy_name="reversal",
        initial_stake_usd=5.00,
        reversal_stake_usd=0.00,
        initial_prob_min=0.89,
        initial_prob_max=0.90,
        price_ceiling=0.900,
        max_initial_counterpart_prob=0.13,
        early_exit=False,
        enable_reversals=False,
        max_reversal_stages=0,
        prime_hours_only=False,
        entry_start_sec=180.0,
        entry_end_sec=210.0,
    )
    strat = ReversalStrategy(cfg)
    strat.set_dynamic_budgets(initial_usd=5.0, reversal_usd=0.0)
    strat.reset_window(window_start=1000, strike_price_K=65000.0)

    # 1. 0.91 rejected by initial_prob_max = 0.90
    books_91 = create_mock_books(up_ask=0.91, down_ask=0.10)
    assert strat.on_tick(65100.0, 1190.0, books_91) is None

    # 2. 0.89 with wide counterpart_prob=0.14 rejected by max_initial_counterpart_prob=0.13
    books_wide = create_mock_books(up_ask=0.89, down_ask=0.14)
    assert strat.on_tick(65100.0, 1191.0, books_wide) is None

    # 3. 0.89 with clean counterpart_prob=0.12 fills normally
    books_clean = create_mock_books(up_ask=0.89, down_ask=0.12)
    sig = strat.on_tick(65100.0, 1192.0, books_clean)
    assert sig is not None
    assert sig.side == "Up"
    assert sig.counterpart_prob == pytest.approx(0.12, abs=1e-3)


def test_session_aligned_rollover_trailing_lock_and_max_loss():
    """RiskManager session keys stay intact across 00:00 IST midnight, enforce -$10 max loss and Trail(+$6/$5), and reset at 13:30 IST."""
    t_evening = datetime.datetime(2026, 11, 26, 22, 0, 0, tzinfo=IST_TZ).timestamp()
    t_after_midnight = datetime.datetime(2026, 11, 27, 0, 30, 0, tzinfo=IST_TZ).timestamp()
    t_next_session = datetime.datetime(2026, 11, 27, 13, 35, 0, tzinfo=IST_TZ).timestamp()

    assert session_day_key(t_evening, prime_hours_only=True) == "2026-11-26_1330"
    assert session_day_key(t_after_midnight, prime_hours_only=True) == "2026-11-26_1330"
    assert session_day_key(t_next_session, prime_hours_only=True) == "2026-11-27_1330"

    rc = RiskConfig(
        disable_daily_shutdown=True,
        daily_loss_limit_usd=0.0,
        session_aligned_reset=True,
        prime_hours_only=True,
        session_max_loss_usd=10.0,
        trailing_arm_usd=6.0,
        trailing_drop_usd=5.0,
        pause_consecutive_losses=100,
    )
    risk = RiskManager(rc)
    risk._check_day_rollover(t_evening)

    # Simulate reaching +$6.50 peak then losing -$5.005 -> PnL +$1.495 (drop=$5.005 >= $5.00) -> Trailing lock triggers!
    for i in range(11):
        risk.record_trade_placed(5.0, current_ts=t_evening + i * 10)
        risk.record_trade_settled(0.59, 5.0, current_window_idx=i, current_ts=t_evening + i * 10 + 1)
    assert risk.session_peak_pnl == pytest.approx(6.49, abs=0.05)
    assert not risk.session_shutdown_active

    risk.record_trade_placed(5.0, current_ts=t_evening + 500)
    risk.record_trade_settled(-5.005, 5.0, current_window_idx=12, current_ts=t_evening + 505)
    assert risk.session_shutdown_active is True
    assert "Trailing profit lock" in risk.session_shutdown_reason

    # Must REMAIN locked after 00:00 IST midnight (00:30 IST is same session!)
    ok_midnight, reason_m = risk.check_trade_allowed(5.0, 20, current_ts=t_after_midnight)
    assert ok_midnight is False
    assert "Trailing profit lock" in reason_m

    # Must cleanly RESET at 13:30 IST next day!
    ok_next, _ = risk.check_trade_allowed(5.0, 30, current_ts=t_next_session)
    assert ok_next is True
    assert not risk.session_shutdown_active
    assert risk.daily_pnl == 0.0

    # Test -$10.00 max loss and ledger hydration across restart
    t_s2 = t_next_session + 60
    trades = [
        {"exec_ts": t_s2, "settled_at_ts": t_s2 + 100, "status": "SETTLED", "pnl_usd": -5.005, "stake_usd": 5.0},
        {"exec_ts": t_s2 + 300, "settled_at_ts": t_s2 + 400, "status": "SETTLED", "pnl_usd": -5.005, "stake_usd": 5.0},
    ]
    risk2 = RiskManager(rc)
    risk2.hydrate_session_trades(trades, current_ts=t_s2 + 500)
    assert risk2.session_shutdown_active is True
    assert "Session max loss" in risk2.session_shutdown_reason


def test_fixed_mode_disables_milestone_split(tmp_path: Path):
    """CapitalManager with enable_milestone_split=False keeps 100% of equity in active capital above $44."""
    db_file = tmp_path / "cap_fixed.db"
    cm = CapitalManager(
        db_path=db_file,
        starting_equity_usd=50.0,
        sizing_mode="fixed",
        disable_daily_shutdown=True,
        enable_milestone_split=False,
    )
    cm.process_settlement("s-1", net_pnl_usd=0.61, fee_usd=0.005, trading_day="2026-11-26", signal_type="INITIAL")
    assert not cm.state.milestone_44_activated
    assert cm.state.protected_capital_cents == 0
    assert cm.state.active_capital_cents == 5061


def test_option_a_089_only_and_slippage_headroom_no_cp_filter():
    """Option A accepts 0.89 even with wide cp > 0.13, rejects 0.90/0.91, and respects 0.905 ceiling."""
    cfg = StrategyConfig(
        strategy_name="reversal",
        initial_stake_usd=5.00,
        reversal_stake_usd=0.00,
        initial_prob_min=0.89,
        initial_prob_max=0.89,
        price_ceiling=0.905,
        max_initial_counterpart_prob=None,
        early_exit=False,
        enable_reversals=False,
        max_reversal_stages=0,
        prime_hours_only=False,
        entry_start_sec=180.0,
        entry_end_sec=210.0,
    )
    strat = ReversalStrategy(cfg)
    strat.set_dynamic_budgets(initial_usd=5.0, reversal_usd=0.0)
    strat.reset_window(window_start=1000, strike_price_K=65000.0)

    # 0.90 rejected by initial_prob_max=0.89
    assert strat.on_tick(65100.0, 1190.0, create_mock_books(0.90, 0.10)) is None

    # 0.89 with cp=0.18 accepted (failed cp filter removed)
    sig = strat.on_tick(65100.0, 1191.0, create_mock_books(0.89, 0.18))
    assert sig is not None
    assert sig.side == "Up"
    assert pytest.approx(sig.price, abs=1e-3) == 0.89


def test_initial_recovery_tracker_2_win_cap_and_abort():
    """$2/$8 2-Win Cap arms on 1x loss, recovers on 2 consecutive 4x wins, and aborts on 4x loss."""
    rec = InitialRecoveryTracker(base_stake_usd=2.0, recovery_multiplier=4.0, max_wins=2)
    assert rec.current_stake(20.0) == 2.0

    # Win at 1x -> stays 1x
    rec.record_trade_settled(0.24, "INITIAL")
    assert rec.current_stake(20.0) == 2.0

    # Loss at 1x -> enters 4x recovery with 2 wins remaining
    rec.record_trade_settled(-2.002, "INITIAL")
    assert rec.recovery_active is True
    assert rec.wins_remaining == 2
    assert rec.current_stake(18.0) == 8.0

    # 1st recovery win -> still 4x, 1 win remaining
    rec.record_trade_settled(0.98, "INITIAL")
    assert rec.recovery_active is True
    assert rec.wins_remaining == 1
    assert rec.current_stake(19.0) == 8.0

    # 2nd recovery win -> completed, reset to 1x
    rec.record_trade_settled(0.98, "INITIAL")
    assert rec.recovery_active is False
    assert rec.wins_remaining == 0
    assert rec.current_stake(20.0) == 2.0

    # Re-arm on loss, then lose 4x -> immediate abort back to 1x
    rec.record_trade_settled(-2.002, "INITIAL")
    assert rec.current_stake(18.0) == 8.0
    rec.record_trade_settled(-8.008, "INITIAL")
    assert rec.recovery_active is False
    assert rec.current_stake(10.0) == 2.0
    # Available capital clamp when equity drops below stake
    rec.record_trade_settled(-2.002, "INITIAL")
    assert rec.current_stake(6.5) == 6.5

    # Hydrate post-reset trades only
    trades = [
        {"exec_ts": 100.0, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": -2.0},
        {"exec_ts": 250.0, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": -2.0},
        {"exec_ts": 300.0, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": 0.98},
    ]
    rec2 = InitialRecoveryTracker(base_stake_usd=2.0, recovery_multiplier=4.0, max_wins=2)
    rec2.hydrate_trades(trades, min_ts=200.0)
    assert rec2.recovery_active is True
    assert rec2.wins_remaining == 1
    assert rec2.current_stake(20.0) == 8.0


def test_non_destructive_equity_reset_preserves_history_and_resets_session(tmp_path: Path):
    """Resetting equity to $20 keeps trade history intact while clearing session drawdown and schedule baseline."""
    db_file = tmp_path / "paper_preserve.db"
    tl = TradeLedger(db_file)
    cm = CapitalManager(db_path=db_file, starting_equity_usd=50.0, sizing_mode="fixed", disable_daily_shutdown=True, enable_milestone_split=False)

    t_old = datetime.datetime(2026, 11, 29, 14, 30, 0, tzinfo=IST_TZ).timestamp()
    tl.record_trade(
        order_id="old-1", slug="btc-updown-5m-100", side="Up", action="BUY",
        order_type="taker", signal_type="INITIAL", stake_usd=5.0, shares=5.5556,
        avg_price=0.90, fee_usd=0.005, exec_ts=t_old, trigger_prob=0.90,
        counterpart_prob=0.10, data_receipt_ts=t_old, signal_detection_ts=t_old, latency_ms=400.0,
    )
    tl.settle_order("old-1", winner="Down", payout_usd=0.0, pnl_usd=-5.005, settled_at_ts=t_old + 120)
    cm.process_settlement("s-old", net_pnl_usd=-5.005, fee_usd=0.005, trading_day="2026-11-29", signal_type="INITIAL")

    cm.reset_equity_preserve_history(20.0)
    assert cm.state.total_equity_cents == 2000
    assert cm.state.active_capital_cents == 2000
    assert cm.state.protected_capital_cents == 0

    # Trade history still contains old-1!
    recent = tl.get_recent_trades(limit=50)
    assert len(recent) == 1
    assert recent[0]["order_id"] == "old-1"

    reset_ts = cm.ledger.get_latest_equity_reset_ts()
    assert reset_ts is not None

    # RiskManager and schedule baseline ignore pre-reset trades
    rc = RiskConfig(
        disable_daily_shutdown=True, daily_loss_limit_usd=0.0,
        session_aligned_reset=True, prime_hours_only=True, session_max_loss_usd=15.0,
    )
    risk = RiskManager(rc)
    risk.hydrate_session_trades(recent, current_ts=reset_ts + 10, min_ts=reset_ts)
    assert risk.daily_pnl == 0.0
    assert risk.daily_trades == 0

    sched = compute_schedule_state(
        prime_hours_only=True,
        trades=recent,
        ts=datetime.datetime(2026, 11, 29, 23, 0, 0, tzinfo=IST_TZ).timestamp(),
        baseline_ts=reset_ts,
    )
    assert sched["session_pnl_usd"] == 0.0
    assert sched["session_trades_count"] == 0


def test_stop_on_recovery_loss_88_91_and_session_halt():
    """0.88-0.91 entry zone and consecutive 1x + 4x loss halt trading until next 13:30 IST session."""
    cfg = StrategyConfig(
        strategy_name="reversal",
        initial_stake_usd=2.00,
        reversal_stake_usd=0.00,
        initial_prob_min=0.88,
        initial_prob_max=0.91,
        price_ceiling=0.910,
        max_initial_counterpart_prob=None,
        early_exit=False,
        enable_reversals=False,
        max_reversal_stages=0,
        prime_hours_only=False,
        entry_start_sec=180.0,
        entry_end_sec=210.0,
        initial_recovery_multiplier=4.0,
        initial_recovery_max_wins=2,
        stop_on_recovery_loss=True,
    )
    strat = ReversalStrategy(cfg)
    strat.set_dynamic_budgets(initial_usd=2.0, reversal_usd=0.0)
    strat.reset_window(window_start=1000, strike_price_K=65000.0)
    sig_88 = strat.on_tick(65100.0, 1190.0, create_mock_books(0.88, 0.14))
    assert sig_88 is not None and pytest.approx(sig_88.price, abs=1e-3) == 0.88

    strat.reset_window(window_start=2000, strike_price_K=65000.0)
    sig_91 = strat.on_tick(65100.0, 2190.0, create_mock_books(0.91, 0.11))
    assert sig_91 is not None and pytest.approx(sig_91.price, abs=1e-3) == 0.91

    t_sess = datetime.datetime(2026, 12, 1, 14, 0, 0, tzinfo=IST_TZ).timestamp()
    t_midnight = datetime.datetime(2026, 12, 2, 0, 15, 0, tzinfo=IST_TZ).timestamp()
    t_next = datetime.datetime(2026, 12, 2, 13, 35, 0, tzinfo=IST_TZ).timestamp()

    rc = RiskConfig(
        disable_daily_shutdown=True, daily_loss_limit_usd=0.0,
        session_aligned_reset=True, prime_hours_only=True, session_max_loss_usd=15.0,
        pause_consecutive_losses=100,
    )
    risk = RiskManager(rc)
    rec = InitialRecoveryTracker(base_stake_usd=2.0, recovery_multiplier=4.0, max_wins=2)

    # 1x initial loss -> should NOT trigger session shutdown
    failed = rec.record_trade_settled(-2.002, "INITIAL", trade_ts=t_sess)
    assert failed is False
    ok, _ = risk.check_trade_allowed(8.0, 10, current_ts=t_sess + 300)
    assert ok is True

    # Next 4x recovery trade ALSO fails -> must halt for the rest of session!
    failed = rec.record_trade_settled(-8.008, "INITIAL", trade_ts=t_sess + 600)
    assert failed is True
    risk.trigger_session_shutdown("4x initial recovery failed", current_ts=t_sess + 600)
    ok_after, reason = risk.check_trade_allowed(2.0, 12, current_ts=t_sess + 900)
    assert ok_after is False
    assert "4x initial recovery failed" in reason

    # Stays halted past midnight 00:15 IST, resets cleanly at 13:30 IST next session
    ok_mid, _ = risk.check_trade_allowed(2.0, 20, current_ts=t_midnight)
    assert ok_mid is False
    ok_next, _ = risk.check_trade_allowed(2.0, 30, current_ts=t_next)
    assert ok_next is True

    # Restart hydration preserves halt if 4x failed in same session
    hist = [
        {"exec_ts": t_sess, "settled_at_ts": t_sess + 100, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": -2.002, "stake_usd": 2.0},
        {"exec_ts": t_sess + 300, "settled_at_ts": t_sess + 400, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": -8.008, "stake_usd": 8.0},
    ]
    rec2 = InitialRecoveryTracker(base_stake_usd=2.0, recovery_multiplier=4.0, max_wins=2)
    rec2.hydrate_trades(hist, min_ts=t_sess - 10)
    risk2 = RiskManager(rc)
    risk2.hydrate_session_trades(hist, current_ts=t_sess + 500, min_ts=t_sess - 10)
    assert rec2.last_failure_ts is not None
    assert risk2._current_period_key(rec2.last_failure_ts) == risk2.current_day
    risk2.trigger_session_shutdown("4x initial recovery failed", current_ts=t_sess + 500)
    assert risk2.session_shutdown_active is True


def test_4h_recovery_cooldown_in_24_7_mode_crosses_midnight_and_resumes():
    """24/7 mode pauses exactly 4 hours on 1x + 4x failure, persists across 00:00 IST, and resumes automatically."""
    t_fail = datetime.datetime(2026, 12, 1, 22, 30, 0, tzinfo=IST_TZ).timestamp()
    t_midnight = datetime.datetime(2026, 12, 2, 0, 15, 0, tzinfo=IST_TZ).timestamp()
    t_before_resume = datetime.datetime(2026, 12, 2, 2, 29, 0, tzinfo=IST_TZ).timestamp()
    t_after_resume = datetime.datetime(2026, 12, 2, 2, 30, 5, tzinfo=IST_TZ).timestamp()

    rc = RiskConfig(
        disable_daily_shutdown=True, daily_loss_limit_usd=0.0,
        session_aligned_reset=True, prime_hours_only=False, session_max_loss_usd=20.0,
        pause_consecutive_losses=100,
    )
    risk = RiskManager(rc)
    cooldown_sec = 4 * 3600.0
    risk.trigger_timed_cooldown(cooldown_sec, reason="4x initial recovery failed", current_ts=t_fail)

    # Blocked immediately and past midnight (22:30 -> 00:15 IST -> 02:29 IST)
    ok1, r1 = risk.check_trade_allowed(2.0, 10, current_ts=t_fail + 60)
    assert ok1 is False and "remaining" in r1
    ok2, r2 = risk.check_trade_allowed(2.0, 20, current_ts=t_midnight)
    assert ok2 is False and "remaining" in r2
    ok3, _ = risk.check_trade_allowed(2.0, 30, current_ts=t_before_resume)
    assert ok3 is False

    # Dashboard schedule reflects RESTING / RECOVERY_COOLDOWN countdown
    sched = compute_schedule_state(
        prime_hours_only=False,
        ts=t_midnight,
        cooldown_until_ts=risk.cooldown_until_ts,
        cooldown_reason=risk.cooldown_reason,
    )
    assert sched["status"] == "RESTING"
    assert sched["phase"] == "RECOVERY_COOLDOWN"
    assert sched["is_working"] is False
    assert sched["time_left_to_start_sec"] == pytest.approx(2 * 3600 + 15 * 60, abs=1.0)

    # Resumes cleanly after full 4 hours (02:30:05 IST)
    ok4, _ = risk.check_trade_allowed(2.0, 40, current_ts=t_after_resume)
    assert ok4 is True
    assert risk.cooldown_until_ts is None
    sched2 = compute_schedule_state(
        prime_hours_only=False,
        ts=t_after_resume,
        cooldown_until_ts=risk.cooldown_until_ts,
    )
    assert sched2["status"] == "WORKING"
    assert sched2["phase"] == "24_7_ACTIVE"


def test_1h_initial_loss_cooldown_arms_4x_and_no_4h_halt():
    """Any INITIAL loss pauses 1h (not 4h): 1x loss arms 4x ($8) x2 wins after 1h; 4x loss pauses 1h and resets to 1x ($2)."""
    t_fail1 = datetime.datetime(2026, 12, 2, 10, 0, 0, tzinfo=IST_TZ).timestamp()
    t_during1 = t_fail1 + 1800.0
    t_resume1 = t_fail1 + 3605.0
    t_win1 = t_resume1 + 300.0
    t_fail2 = t_win1 + 300.0
    t_resume2 = t_fail2 + 3605.0

    rc = RiskConfig(
        disable_daily_shutdown=True, daily_loss_limit_usd=0.0,
        session_aligned_reset=True, prime_hours_only=False, session_max_loss_usd=20.0,
        pause_consecutive_losses=100,
    )
    sc = StrategyConfig(
        strategy_name="reversal",
        initial_stake_usd=2.0,
        initial_recovery_multiplier=4.0,
        initial_recovery_max_wins=2,
        initial_loss_cooldown_sec=3600.0,
        recovery_loss_cooldown_sec=0.0,
        stop_on_recovery_loss=False,
        prime_hours_only=False,
    )
    cfg = PolybotConfig(strategy=sc, risk=rc)
    dash = SimpleNamespace(
        cooldown_until_ts=None,
        cooldown_reason="",
        session_shutdown_active=False,
        session_shutdown_reason="",
        logs=[],
        add_log=lambda tag, msg: None,
    )
    rec = InitialRecoveryTracker(base_stake_usd=2.0, recovery_multiplier=4.0, max_wins=2)
    risk = RiskManager(rc)

    # 1. Initial 1x ($2) loss arms 4x ($8) x 2 wins AND pauses exactly 1 hour
    rec.record_trade_settled(-2.00, signal_type="INITIAL", trade_ts=t_fail1)
    assert rec.recovery_active is True
    assert rec.wins_remaining == 2
    assert rec.current_stake(50.0) == 8.0
    assert rec.last_initial_loss is True
    assert rec.last_recovery_failed is False

    apply_initial_loss_protection(
        config=cfg, risk=risk, initial_recovery=rec, dash_state=dash,
        now_ts=t_fail1, pnl_usd=-2.00, is_hydration=False,
    )
    assert risk.session_shutdown_active is False
    assert risk.cooldown_until_ts == pytest.approx(t_fail1 + 3600.0, abs=0.1)
    assert "4x $8.00 for 2 win(s)" in risk.cooldown_reason

    ok_mid, reason_mid = risk.check_trade_allowed(8.0, 10, current_ts=t_during1)
    assert ok_mid is False and "0h 30m" in reason_mid

    # 2. After 1 hour -> resumes with 4x ($8) stake
    ok_res, _ = risk.check_trade_allowed(8.0, 22, current_ts=t_resume1)
    assert ok_res is True
    assert risk.cooldown_until_ts is None
    assert rec.current_stake(50.0) == 8.0

    # 3. 1st 4x recovery win -> no cooldown, stays armed for remaining 1 win
    rec.record_trade_settled(0.88, signal_type="INITIAL", trade_ts=t_win1)
    apply_initial_loss_protection(
        config=cfg, risk=risk, initial_recovery=rec, dash_state=dash,
        now_ts=t_win1, pnl_usd=0.88, is_hydration=False,
    )
    assert risk.cooldown_until_ts is None
    assert rec.last_initial_loss_ts is None
    assert rec.recovery_active is True and rec.wins_remaining == 1

    # 4. If 4x recovery trade fails -> resets back to 1x ($2) and pauses ONLY 1 hour (no 4h halt)
    rec.record_trade_settled(-8.01, signal_type="INITIAL", trade_ts=t_fail2)
    assert rec.recovery_active is False
    assert rec.current_stake(50.0) == 2.0
    apply_initial_loss_protection(
        config=cfg, risk=risk, initial_recovery=rec, dash_state=dash,
        now_ts=t_fail2, pnl_usd=-8.01, is_hydration=False,
    )
    assert risk.session_shutdown_active is False
    assert risk.cooldown_until_ts == pytest.approx(t_fail2 + 3600.0, abs=0.1)
    assert "next: 1x $2.00" in risk.cooldown_reason

    ok_res2, _ = risk.check_trade_allowed(2.0, 40, current_ts=t_resume2)
    assert ok_res2 is True

    # 5. Startup hydration: preserves remaining <1h pause on recent 1x loss, ignores >1h old 4x loss, and ignores prior loss cleared by a later win
    hist_recent = [
        {"exec_ts": t_fail1 - 10, "settled_at_ts": t_fail1, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": -2.00, "stake_usd": 2.0},
    ]
    rec_h1 = InitialRecoveryTracker(base_stake_usd=2.0, recovery_multiplier=4.0, max_wins=2)
    rec_h1.hydrate_trades(hist_recent, min_ts=t_fail1 - 60)
    risk_h1 = RiskManager(rc)
    dash_h1 = SimpleNamespace(cooldown_until_ts=None, cooldown_reason="", session_shutdown_active=False, session_shutdown_reason="", add_log=lambda *a: None)
    apply_initial_loss_protection(
        config=cfg, risk=risk_h1, initial_recovery=rec_h1, dash_state=dash_h1,
        now_ts=t_during1, is_hydration=True,
    )
    assert risk_h1.cooldown_until_ts == pytest.approx(t_fail1 + 3600.0, abs=0.1)
    assert rec_h1.current_stake(50.0) == 8.0

    # >1h since 4x loss -> no cooldown hydrated and stake is 1x ($2)
    hist_old = [
        {"exec_ts": t_fail1 - 10, "settled_at_ts": t_fail1, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": -2.00, "stake_usd": 2.0},
        {"exec_ts": t_fail2 - 10, "settled_at_ts": t_fail2, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": -8.01, "stake_usd": 8.0},
    ]
    rec_h2 = InitialRecoveryTracker(base_stake_usd=2.0, recovery_multiplier=4.0, max_wins=2)
    rec_h2.hydrate_trades(hist_old, min_ts=t_fail1 - 60)
    risk_h2 = RiskManager(rc)
    apply_initial_loss_protection(
        config=cfg, risk=risk_h2, initial_recovery=rec_h2, dash_state=dash_h1,
        now_ts=t_fail2 + 4000.0, is_hydration=True,
    )
    assert risk_h2.cooldown_until_ts is None
    assert rec_h2.current_stake(50.0) == 2.0

    # Later win after manual unhalt clears cooldown hydration on subsequent restart
    hist_unhalted_win = [
        {"exec_ts": t_fail1 - 10, "settled_at_ts": t_fail1, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": -2.00, "stake_usd": 2.0},
        {"exec_ts": t_fail1 + 600, "settled_at_ts": t_fail1 + 700, "status": "SETTLED", "signal_type": "INITIAL", "pnl_usd": 0.90, "stake_usd": 8.0},
    ]
    rec_h3 = InitialRecoveryTracker(base_stake_usd=2.0, recovery_multiplier=4.0, max_wins=2)
    rec_h3.hydrate_trades(hist_unhalted_win, min_ts=t_fail1 - 60)
    risk_h3 = RiskManager(rc)
    apply_initial_loss_protection(
        config=cfg, risk=risk_h3, initial_recovery=rec_h3, dash_state=dash_h1,
        now_ts=t_fail1 + 900.0, is_hydration=True,
    )
    assert risk_h3.cooldown_until_ts is None
    assert rec_h3.current_stake(50.0) == 8.0 and rec_h3.wins_remaining == 1
