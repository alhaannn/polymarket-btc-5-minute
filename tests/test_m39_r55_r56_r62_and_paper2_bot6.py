"""Unit tests for M39 + R55 + R56 + R62 strategy parity and Paper2 Bot 6 ($20) cell accounting."""
from __future__ import annotations

import math
from pathlib import Path

from polybot.capital.live_cells import (
    PAPER2_BOT6_20_CELLS,
    LiveCellCoordinator,
    resolve_cell_specs_for_profile,
)
from polybot.config import StrategyConfig
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.filters import FilterEngine
from polybot.strategy import EdgeStrategy


def _make_book(bid: float, ask: float, size: float = 50.0) -> TokenOrderBook:
    book = TokenOrderBook(token_id="tok-test")
    book.apply_snapshot(
        [{"price": f"{bid:.2f}", "size": f"{size:.1f}"}],
        [{"price": f"{ask:.2f}", "size": f"{size:.1f}"}],
    )
    return book


def test_r55_adaptive_er_early_block_vs_late_twap_unlock() -> None:
    cfg = StrategyConfig(
        min_er_120s=0.20,
        r55_adaptive_er=True,
        r55_unlock_elapsed_sec=255.0,
        r55_min_twap_alpha=0.25,
        r55_relaxed_er=0.13,
        r55_min_twap_lead_usd=10.0,
    )
    flt = FilterEngine(cfg)

    # Early (< 255s): ER=0.16 must fail R18/R55
    err_early = flt.check_er_120s(
        0.16, side="Up", elapsed_sec=245.0, twap_locked_alpha=0.08, twap_partial_mean=50025.0, strike_k=50000.0
    )
    assert err_early is not None

    # Late (>= 255s), alpha >= 0.25, ER >= 0.13, partial TWAP >= $10 -> R55 unlocks cleanly
    ok_late = flt.check_er_120s(
        0.16, side="Up", elapsed_sec=260.0, twap_locked_alpha=0.33, twap_partial_mean=50015.0, strike_k=50000.0
    )
    assert ok_late is None

    # Late but partial TWAP lead < $10 or ER < 0.13 must stay blocked
    assert flt.check_er_120s(
        0.16, side="Up", elapsed_sec=260.0, twap_locked_alpha=0.33, twap_partial_mean=50006.0, strike_k=50000.0
    ) is not None
    assert flt.check_er_120s(
        0.11, side="Up", elapsed_sec=260.0, twap_locked_alpha=0.33, twap_partial_mean=50020.0, strike_k=50000.0
    ) is not None


def test_r56_variance_ratio_q4_blocks_mean_reverting_chop() -> None:
    cfg = StrategyConfig(min_vr_q4=0.98)
    flt = FilterEngine(cfg)
    assert flt.check_vr_q4(0.86) is not None
    assert flt.check_vr_q4(0.98) is None
    assert flt.check_vr_q4(1.24) is None

    strat = EdgeStrategy(cfg)
    base_ts = 1798700000
    # Feed oscillating 1s bars (zigzag -> low variance ratio < 0.98)
    for i in range(40):
        px = 50000.0 + (20.0 if (i % 2 == 0) else -20.0)
        strat._record_spot_history(px, float(base_ts + i))
    vr_chop = strat.get_variance_ratio_q4(float(base_ts + 39))
    assert math.isfinite(vr_chop) and vr_chop < 0.98
    assert flt.check_vr_q4(vr_chop) is not None

    # Feed steady trend bars -> high variance ratio >= 0.98
    strat_trend = EdgeStrategy(cfg)
    for i in range(40):
        strat_trend._record_spot_history(50000.0 + i * 3.0, float(base_ts + i))
    vr_trend = strat_trend.get_variance_ratio_q4(float(base_ts + 39))
    assert vr_trend >= 0.98
    assert flt.check_vr_q4(vr_trend) is None


def test_r62_twap_guard_suppresses_false_r46_stop_only_when_locked_twap_safe() -> None:
    cfg = StrategyConfig(
        strategy_name="edge",
        price_min=0.90,
        price_max=0.96,
        min_edge=0.02,
        z_min=1.50,
        use_twap_model=True,
        twap_window_sec=60.0,
        early_exit=False,
        trailing_prob_stop=True,
        trailing_prob_drop=0.28,
        trailing_prob_min_rem_sec=20.0,
        trailing_prob_min_exit_edge=0.05,
        trailing_prob_max_exit_prob=0.50,
        trailing_prob_persist_sec=0.0,
        r62_twap_guard=True,
        r62_guard_min_alpha=0.20,
        r62_guard_twap_z=0.40,
    )
    strat = EdgeStrategy(cfg)
    ws = 1798700000
    k = 50000.0
    strat.reset_window(ws, k)
    strat.ewma_vol.update(50040.0, float(ws + 200))
    strat.ewma_vol.update(50045.0, float(ws + 230))
    strat.has_traded = True
    from polybot.strategy import TradeSignal
    strat.active_position = TradeSignal(
        slug=f"btc-updown-5m-{ws}",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.92,
        shares=5.0,
        cost_usd=4.60,
        fee_usd=0.02,
        elapsed_sec=230.0,
        expected_edge=0.03,
        timestamp_sec=float(ws + 230),
        signal_type="INITIAL",
        trigger_prob=0.95,
        model_prob=0.95,
    )
    strat._peak_post_entry_prob = 0.95
    # Locked partial TWAP comfortably above K ($50035 -> twap_z >> 0.40) at elapsed=260s (alpha=0.33 >= 0.20)
    books = {"Up": _make_book(bid=0.60, ask=0.65), "Down": _make_book(bid=0.35, ask=0.40)}
    sig_suppressed = strat._check_early_exit(
        current_price=49985.0,
        time_left_sec=40.0,
        books=books,
        timestamp_sec=float(ws + 260),
        locked_twap=50045.0,
    )
    assert sig_suppressed is None

    # If locked partial TWAP erodes below K -> R62 releases R46 safety exit
    sig_triggered = strat._check_early_exit(
        current_price=49950.0,
        time_left_sec=40.0,
        books=books,
        timestamp_sec=float(ws + 260),
        locked_twap=49980.0,
    )
    assert sig_triggered is not None and sig_triggered.action == "SELL"


def test_paper2_bot6_20_cell_lifecycle_ratchet_1l_stop_and_w35(tmp_path: Path) -> None:
    specs = resolve_cell_specs_for_profile("paper2_bot6_20")
    assert specs == PAPER2_BOT6_20_CELLS
    db_path = tmp_path / "paper2_ledger.db"
    coord = LiveCellCoordinator(db_path, specs=specs)
    ts0 = 1798700000.0  # Dec 31 morning IST
    coord.ensure_initialized(total_wallet_usd=20.00, default_paused=False, current_ts=ts0)

    cell = coord.get_cell("paper2_bot6_20")
    assert cell is not None
    assert cell["total_cents"] == 2000
    assert cell["active_cents"] == 667
    assert cell["protected_cents"] == 1333
    assert cell["cap_cents"] == 2500

    # Win enough to trigger +40% ratchet sweep ($6.67 -> >= $9.34 active)
    comb, alloc = coord.compute_combined_entry(current_ts=ts0)
    assert comb == 6.56  # floor(667 * 0.985) = 656 cents
    assert alloc == {"paper2_bot6_20": 656}
    coord.record_entry_placed(
        order_id="ord-1",
        slug="btc-updown-5m-1",
        side="Up",
        signal_type="INITIAL",
        actual_cost_usd=6.56,
        total_shares=7.10,
        avg_price=0.924,
        total_fee_usd=0.02,
        planned_alloc_cents=alloc,
        exec_ts=ts0 + 10,
    )
    events = coord.settle_order(
        order_id="ord-1",
        slug="btc-updown-5m-1",
        winner="Up",
        total_payout_usd=9.36,
        total_pnl_usd=2.80,
        total_fee_usd=0.02,
        current_ts=ts0 + 100,
    )
    assert any(e["event"] == "ratchet_sweep" for e in events)
    c_after_win = coord.get_cell("paper2_bot6_20")
    assert c_after_win["cycle_num"] == 2
    assert c_after_win["total_cents"] == 2280

    # Simulate W35 accrual above $20.00 floor on +$2.80 gain ($0.98 skim queued < $2.00 Bridge min)
    from polybot.tz import ist_today_str
    plan = coord.accrue_and_plan_daily_withdrawal(
        ist_today_str(ts0), skim_pct=0.35, floor_usd=20.00, min_withdraw_usd=2.00, current_ts=ts0 + 86400.0
    )
    assert plan["total_cents"] == 98 and plan["eligible"] is False

    # Hit 1 loss -> must halt for remainder of IST day (1L_MidStop)
    _, alloc2 = coord.compute_combined_entry(current_ts=ts0 + 200)
    coord.record_entry_placed(
        order_id="ord-2",
        slug="btc-updown-5m-2",
        side="Up",
        signal_type="INITIAL",
        actual_cost_usd=7.49,
        total_shares=8.10,
        avg_price=0.924,
        total_fee_usd=0.02,
        planned_alloc_cents=alloc2,
        exec_ts=ts0 + 210,
    )
    ev2 = coord.settle_order(
        order_id="ord-2",
        slug="btc-updown-5m-2",
        winner="Down",
        total_payout_usd=0.0,
        total_pnl_usd=-7.49,
        total_fee_usd=0.02,
        current_ts=ts0 + 300,
    )
    assert any(e["event"] == "daily_stop" for e in ev2)
    comb_stopped, _ = coord.compute_combined_entry(current_ts=ts0 + 400)
    assert comb_stopped == 0.0


def test_paper_execution_engine_async_order_to_cell_coord_lifecycle(tmp_path: Path) -> None:
    """Ensure delayed PaperExecutionEngine Order->Fill flow works cleanly with LiveCellCoordinator (BUY + early SELL)."""
    from polybot.execution.base import Order
    from polybot.execution.ledger import TradeLedger
    from polybot.execution.paper import PaperExecutionEngine

    db_path = tmp_path / "paper2_async.db"
    ts0 = 1798709000.0
    coord = LiveCellCoordinator(db_path, specs=PAPER2_BOT6_20_CELLS)
    coord.ensure_initialized(total_wallet_usd=20.00, default_paused=False, current_ts=ts0)
    cfg = StrategyConfig(
        strategy_name="edge",
        price_min=0.90,
        price_max=0.96,
        min_edge=0.02,
        latency_ms=200,
        use_5m_crypto_fee=True,
        enforce_post_latency_edge=False,
        max_slippage=0.03,
    )
    engine = PaperExecutionEngine(config=cfg, ledger=TradeLedger(db_path=db_path))

    up_book = _make_book(0.91, 0.92, size=80.0)
    dn_book = _make_book(0.07, 0.08, size=80.0)
    books = {"Up": up_book, "Down": dn_book}

    comb_b, allocs = coord.compute_combined_entry(current_ts=ts0)
    assert comb_b >= 6.0 and allocs

    buy_order = Order(
        order_id="paper-btc-async-1",
        slug="btc-updown-5m-1798708800",
        side="Down",
        action="BUY",
        order_type="taker",
        price=0.92,
        usd_amount=comb_b,
        shares=round(comb_b / 0.92, 4),
        created_at_ts=ts0,
        latency_ms=200,
        trigger_prob=0.92,
        model_prob=0.97,
        min_edge=0.02,
    )
    # Use balanced Up/Down book so Down @ 0.92 matches
    books_dn = {"Up": _make_book(0.07, 0.08, size=80.0), "Down": _make_book(0.91, 0.92, size=80.0)}
    submitted = engine.submit_order(buy_order)
    assert submitted is buy_order and not hasattr(submitted, "fee_usd")
    assert engine.process_pending_orders(ts0 + 0.05, books_dn) == []

    fills = engine.process_pending_orders(ts0 + 0.25, books_dn)
    assert len(fills) == 1
    f_buy = fills[0]
    coord.record_entry_placed(
        order_id=f_buy.order_id,
        slug=f_buy.slug,
        side=f_buy.side,
        signal_type=f_buy.signal_type,
        actual_cost_usd=float(f_buy.cost_usd),
        total_shares=float(f_buy.shares),
        avg_price=float(f_buy.price),
        total_fee_usd=float(f_buy.fee_usd),
        planned_alloc_cents=allocs,
        exec_ts=float(f_buy.filled_at_ts),
    )

    # Simulate R62/R46 early exit SELL via PaperExecutionEngine -> settled_positions -> coord.settle_order
    sell_order = Order(
        order_id="paper-btc-async-sell-1",
        slug="btc-updown-5m-1798708800",
        side="Down",
        action="SELL",
        order_type="taker",
        price=0.45,
        usd_amount=f_buy.shares * 0.45,
        shares=f_buy.shares,
        created_at_ts=ts0 + 10.0,
        latency_ms=200,
        signal_type="EARLY_EXIT",
        linked_order_id=f_buy.order_id,
        trigger_prob=0.45,
    )
    books_sell = {"Up": _make_book(0.54, 0.55, size=80.0), "Down": _make_book(0.45, 0.46, size=80.0)}
    engine.submit_order(sell_order)
    sell_fills = engine.process_pending_orders(ts0 + 10.25, books_sell)
    assert len(sell_fills) == 1
    closed_pos = next((p for p in reversed(engine.settled_positions) if p.order_id == f_buy.order_id), None)
    assert closed_pos is not None
    coord.settle_order(
        order_id=closed_pos.order_id,
        slug=sell_fills[0].slug,
        winner="EXIT_EARLY",
        total_payout_usd=float(closed_pos.payout_usd),
        total_pnl_usd=float(closed_pos.realized_pnl_usd),
        total_fee_usd=float(closed_pos.total_fees_usd),
        current_ts=ts0 + 10.25,
    )
    cell_after = coord.get_cell("paper2_bot6_20")
    assert cell_after["total_cents"] < 2000
    assert cell_after["stopped_today"] == 1

