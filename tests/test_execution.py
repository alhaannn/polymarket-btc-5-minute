import pytest
from polybot.config import StrategyConfig
from polybot.execution.base import Order
from polybot.execution.fees import calculate_fee, FeeSchedule
from polybot.execution.paper import PaperExecutionEngine
from polybot.feeds.clob_ws import TokenOrderBook


def test_fee_calculation():
    schedule = FeeSchedule(taker_rate=0.001, maker_rate=0.000)
    # Taker fee: 100 shares @ 0.50 ($50) * 0.001 = $0.05
    fee_taker = calculate_fee(price=0.50, shares=100.0, order_type="taker", schedule=schedule)
    assert pytest.approx(fee_taker) == 0.05

    # Maker fee: 0%
    fee_maker = calculate_fee(price=0.50, shares=100.0, order_type="maker", schedule=schedule)
    assert pytest.approx(fee_maker) == 0.0


def test_paper_execution_latency_queue():
    cfg = StrategyConfig(latency_ms=400)
    engine = PaperExecutionEngine(cfg)

    book = TokenOrderBook("token-up")
    book.apply_snapshot([], [{"price": "0.90", "size": "100"}])
    books = {"Up": book}

    t0 = 1000.0
    order = Order(
        order_id="ord-1",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.90,
        usd_amount=5.0,
        shares=0.0,
        created_at_ts=t0,
        latency_ms=400,
    )
    engine.submit_order(order)
    assert len(engine.pending_orders) == 1

    # At t = 1000.2 (200ms < 400ms latency) -> should NOT fill yet
    fills_early = engine.process_pending_orders(current_ts=1000.2, books=books)
    assert len(fills_early) == 0
    assert len(engine.pending_orders) == 1

    # At t = 1000.41 (410ms >= 400ms latency) -> fills against the book
    fills_delayed = engine.process_pending_orders(current_ts=1000.41, books=books)
    assert len(fills_delayed) == 1
    assert len(engine.pending_orders) == 0
    f = fills_delayed[0]
    assert f.action == "BUY"
    assert pytest.approx(f.price) == 0.90
    assert pytest.approx(f.cost_usd) == 5.0


def test_paper_maker_order_and_timeout():
    cfg = StrategyConfig(latency_ms=0, maker_timeout_sec=5.0)
    engine = PaperExecutionEngine(cfg)

    book = TokenOrderBook("token-up")
    # Current best ask is 0.95 (above our limit of 0.90)
    book.apply_snapshot([{"price": "0.85", "size": "100"}], [{"price": "0.95", "size": "100"}])
    books = {"Up": book}

    t0 = 1000.0
    maker_order = Order(
        order_id="maker-1",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="maker",
        price=0.90,
        usd_amount=5.0,
        shares=0.0,
        created_at_ts=t0,
        latency_ms=0,
    )
    engine.submit_order(maker_order)

    # First check: market ask is 0.95 > 0.90 -> resting, no fill
    fills1 = engine.process_pending_orders(current_ts=1001.0, books=books)
    assert len(fills1) == 0
    assert len(engine.pending_orders) == 1

    # Market moves down: seller arrives with ask @ 0.90 (trades through our limit)
    book.apply_snapshot([{"price": "0.85", "size": "100"}], [{"price": "0.90", "size": "50"}])
    fills2 = engine.process_pending_orders(current_ts=1002.0, books=books)
    assert len(fills2) == 1
    assert fills2[0].price == 0.90
    assert len(engine.pending_orders) == 0


def test_position_settlement_pnl():
    engine = PaperExecutionEngine()
    book = TokenOrderBook("token-up")
    book.apply_snapshot([], [{"price": "0.90", "size": "100"}])
    books = {"Up": book}

    order = Order(
        order_id="ord-win",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.90,
        usd_amount=9.0,  # 10 shares @ 0.90
        shares=0.0,
        created_at_ts=1000.0,
        latency_ms=0,
    )
    engine.submit_order(order)
    engine.process_pending_orders(current_ts=1000.0, books=books)
    assert "btc-updown-5m-1000" in engine.open_positions

    # Up wins: 10 shares pay $10.00. Cost = $9.00, fee = $0.009 -> PnL ~= $0.991
    pos_win = engine.settle_window("btc-updown-5m-1000", winner="Up", settle_ts=1300.0)
    assert pos_win is not None
    assert pos_win.status == "SETTLED"
    assert pytest.approx(pos_win.payout_usd) == 10.0
    assert pytest.approx(pos_win.realized_pnl_usd, abs=0.02) == 0.991
    assert engine.get_total_realized_pnl() > 0


def test_settle_multiple_positions_reversal():
    """Verify both Initial and Reversal orders in the same window settle and clear exposure."""
    cfg = StrategyConfig(latency_ms=0)
    engine = PaperExecutionEngine(cfg)
    book_up = TokenOrderBook(token_id="tok-up")
    book_up.asks = {0.90: 100.0}
    book_down = TokenOrderBook(token_id="tok-down")
    book_down.asks = {0.90: 100.0}
    books = {"Up": book_up, "Down": book_down}

    # Initial order: $1.00 on Down
    ord1 = Order("ord-init", "btc-updown-5m-2000", "Down", "BUY", "taker", 0.90, 1.0, 0.0, 2000.0, latency_ms=0, signal_type="INITIAL")
    # Reversal order: $10.00 on Up
    ord2 = Order("ord-rev", "btc-updown-5m-2000", "Up", "BUY", "taker", 0.90, 10.0, 0.0, 2020.0, latency_ms=0, signal_type="REVERSAL")

    engine.submit_order(ord1)
    engine.submit_order(ord2)
    engine.process_pending_orders(current_ts=2021.0, books=books)

    assert pytest.approx(engine.get_open_exposure()) == 11.0

    # Settle window with Up winning
    settled = engine.settle_window_all("btc-updown-5m-2000", winner="Up", settle_ts=2300.0)
    assert len(settled) == 2
    assert engine.get_open_exposure() == 0.0

    # Check PnLs: Down lost $1.00, Up won
    down_pos = next(p for p in settled if p.side == "Down")
    up_pos = next(p for p in settled if p.side == "Up")
    assert down_pos.payout_usd == 0.0
    assert down_pos.realized_pnl_usd < 0.0
    assert up_pos.payout_usd > up_pos.total_cost_usd
    assert up_pos.realized_pnl_usd > 0.0


def test_paper_execution_price_ceiling_enforcement():
    """Verify that paper taker orders are rejected if latency slippage pushes fill price above price_ceiling."""
    cfg = StrategyConfig(strategy_name="reversal", latency_ms=100, price_ceiling=0.910)
    engine = PaperExecutionEngine(cfg)

    # Place taker order expected at 0.90
    order = Order(
        order_id="ord-ceil",
        slug="btc-test-1",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.90,
        usd_amount=2.0,
        shares=0.0,
        created_at_ts=1000.0,
        latency_ms=100,
        signal_type="INITIAL",
    )
    engine.submit_order(order)
    assert order.status == "PENDING"

    # Orderbook slips to 0.920 > 0.910
    book_up = TokenOrderBook("tok-up")
    book_up.apply_snapshot([], [{"price": "0.920", "size": "100"}])
    books = {"Up": book_up, "Down": TokenOrderBook("tok-down")}

    # Process pending fills at t=1000.2 (>100ms)
    fills = engine.process_pending_orders(current_ts=1000.2, books=books)
    assert len(fills) == 0
    assert order.status == "REJECTED"


def test_paper_execution_blocks_upward_latency_price_spike():
    """Reproduces Dec 13 Loss #1 (0.850 -> 0.920 in 400ms): must reject upward post-latency slippage."""
    cfg = StrategyConfig(strategy_name="edge", latency_ms=400, max_slippage=0.015, min_edge=0.025, use_5m_crypto_fee=True)
    engine = PaperExecutionEngine(cfg)
    order = Order(
        order_id="ord-spike",
        slug="btc-updown-5m-1797118200",
        side="Down",
        action="BUY",
        order_type="taker",
        price=0.850,
        usd_amount=2.01,
        shares=2.36,
        created_at_ts=1000.0,
        latency_ms=400,
        trigger_prob=0.850,
        model_prob=0.929,
        min_edge=0.025,
    )
    engine.submit_order(order)

    book_dn = TokenOrderBook("tok-dn")
    book_dn.apply_snapshot([{"price": "0.900", "size": "100"}], [{"price": "0.920", "size": "100"}])
    fills = engine.process_pending_orders(current_ts=1000.41, books={"Up": TokenOrderBook("tok-up"), "Down": book_dn})
    assert len(fills) == 0
    assert order.status == "REJECTED"


def test_paper_execution_blocks_post_latency_edge_erosion_and_price_max():
    """Even within wider slippage tolerance, edge erosion (< min_edge) or > price_max after 400ms must reject."""
    cfg = StrategyConfig(strategy_name="edge", latency_ms=400, max_slippage=0.06, min_edge=0.025, price_max=0.96, use_5m_crypto_fee=True)
    engine = PaperExecutionEngine(cfg)

    # Reproduces Dec 13 Loss #2 (0.900 -> 0.940 vs P_cal=0.931)
    ord_edge = Order(
        order_id="ord-edge-erode",
        slug="btc-updown-5m-1797179400",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.900,
        usd_amount=2.65,
        shares=2.94,
        created_at_ts=1000.0,
        latency_ms=400,
        trigger_prob=0.900,
        model_prob=0.931,
        min_edge=0.025,
    )
    engine.submit_order(ord_edge)
    b1 = TokenOrderBook("tok-up")
    b1.apply_snapshot([{"price": "0.920", "size": "100"}], [{"price": "0.940", "size": "100"}])
    assert len(engine.process_pending_orders(current_ts=1000.41, books={"Up": b1})) == 0
    assert ord_edge.status == "REJECTED"
    assert "post-latency edge" in ord_edge.reject_reason

    # Fill exceeding price_max=0.96 after latency must reject
    ord_pmax = Order(
        order_id="ord-pmax",
        slug="btc-updown-5m-1797179700",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.950,
        usd_amount=2.00,
        shares=2.10,
        created_at_ts=1001.0,
        latency_ms=400,
        trigger_prob=0.950,
        model_prob=0.998,
        min_edge=0.025,
    )
    engine.submit_order(ord_pmax)
    b2 = TokenOrderBook("tok-up")
    b2.apply_snapshot([{"price": "0.960", "size": "100"}], [{"price": "0.970", "size": "100"}])
    assert len(engine.process_pending_orders(current_ts=1001.41, books={"Up": b2})) == 0
    assert ord_pmax.status == "REJECTED"
    assert "price_max" in ord_pmax.reject_reason

    # Small harmless upward tick (0.880 -> 0.890 = +1.14% <= 1.5%, edge=+5.3% >= 2.5%) still fills cleanly
    cfg_std = StrategyConfig(strategy_name="edge", latency_ms=400, max_slippage=0.015, min_edge=0.025, price_max=0.96, use_5m_crypto_fee=True)
    eng_std = PaperExecutionEngine(cfg_std)
    ord_ok = Order(
        order_id="ord-ok",
        slug="btc-updown-5m-1797180000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.880,
        usd_amount=2.00,
        shares=2.27,
        created_at_ts=1002.0,
        latency_ms=400,
        trigger_prob=0.880,
        model_prob=0.950,
        min_edge=0.025,
    )
    eng_std.submit_order(ord_ok)
    b3 = TokenOrderBook("tok-up")
    b3.apply_snapshot([{"price": "0.880", "size": "100"}], [{"price": "0.890", "size": "100"}])
    fills_ok = eng_std.process_pending_orders(current_ts=1002.41, books={"Up": b3})
    assert len(fills_ok) == 1
    assert fills_ok[0].price == pytest.approx(0.890)


def test_paper_live_parity_price_min_floor_and_optional_edge_gate():
    """Verify paper rejects crash fills < price_min and respects enforce_post_latency_edge=False."""
    cfg = StrategyConfig(
        strategy_name="edge",
        latency_ms=200,
        price_min=0.88,
        price_max=0.94,
        max_slippage=0.015,
        reject_adverse_price_drop=0.025,
        min_edge=0.025,
        enforce_post_latency_edge=False,
        use_5m_crypto_fee=True,
    )
    engine = PaperExecutionEngine(cfg)

    # 1. Crash fill below price_min (0.89 -> 0.83) must reject with '< price_min' or 'adverse drop'
    ord_crash = Order(
        order_id="ord-crash", slug="btc-updown-5m-1000", side="Up", action="BUY",
        order_type="taker", price=0.89, usd_amount=1.0, shares=1.12,
        created_at_ts=1000.0, latency_ms=200, trigger_prob=0.89, model_prob=0.94, min_edge=0.025,
    )
    engine.submit_order(ord_crash)
    b_crash = TokenOrderBook("tok-up")
    b_crash.apply_snapshot([{"price": "0.82", "size": "100"}], [{"price": "0.83", "size": "100"}])
    assert len(engine.process_pending_orders(current_ts=1000.21, books={"Up": b_crash})) == 0
    assert ord_crash.status == "REJECTED"
    assert engine.is_retryable_entry_miss(ord_crash, ord_crash.reject_reason) is False

    # 2. +1c tick (0.93 -> 0.94) inside price_max & max_slippage fills when enforce_post_latency_edge=False
    ord_tick = Order(
        order_id="ord-tick", slug="btc-updown-5m-2000", side="Up", action="BUY",
        order_type="taker", price=0.93, usd_amount=1.0, shares=1.08,
        created_at_ts=1001.0, latency_ms=200, trigger_prob=0.93, model_prob=0.96, min_edge=0.025,
    )
    engine.submit_order(ord_tick)
    b_tick = TokenOrderBook("tok-up")
    b_tick.apply_snapshot([{"price": "0.93", "size": "100"}], [{"price": "0.94", "size": "100"}])
    fills = engine.process_pending_orders(current_ts=1001.21, books={"Up": b_tick})
    assert len(fills) == 1
    assert fills[0].price == pytest.approx(0.94)


def test_paper_entry_retry_policy_and_strategy_loop():
    """Verify paper retry helper retries transient misses (3x / 2s cooldown) and latches on downward crashes."""
    from polybot.execution.base import Position
    from polybot.feeds.health import FeedHealthTracker
    from polybot.strategy import EdgeStrategy

    cfg = StrategyConfig(
        strategy_name="edge",
        entry_start_sec=220.0,
        entry_end_sec=285.0,
        price_min=0.88,
        price_max=0.94,
        min_edge=0.01,
        z_min=0.5,
        min_lead_usd=5.0,
        use_twap_model=False,
        require_twap_lead=False,
        latency_ms=200,
        reject_adverse_price_drop=0.025,
        enforce_post_latency_edge=False,
        entry_retry_max_attempts=3,
        entry_retry_cooldown_sec=2.0,
        stake_usd=1.0,
    )
    engine = PaperExecutionEngine(cfg)

    ord_init = Order(
        order_id="ord-init", slug="btc-updown-5m-1000", side="Up", action="BUY",
        order_type="taker", price=0.91, usd_amount=1.0, shares=1.09,
        created_at_ts=1240.0, signal_type="INITIAL",
    )
    assert engine.is_retryable_entry_miss(ord_init, "slippage 2.20% > max 1.50%") is True
    assert engine.is_retryable_entry_miss(ord_init, "post-latency fill 0.950 > price_max 0.940") is True
    assert engine.is_retryable_entry_miss(ord_init, "insufficient depth for btc-updown-5m-1000 Up") is True
    assert engine.is_retryable_entry_miss(ord_init, "adverse drop: fill 0.890 < trigger 0.930 - 0.025") is False
    assert engine.is_retryable_entry_miss(ord_init, "post-latency fill 0.850 < price_min 0.880") is False

    # Position already open -> never retry
    engine.open_positions["btc-updown-5m-1000"] = Position(
        slug="btc-updown-5m-1000", side="Up", shares=1.1, avg_entry_price=0.91,
        total_cost_usd=1.0, total_fees_usd=0.005, opened_at_ts=1240.0,
    )
    assert engine.is_retryable_entry_miss(ord_init, "slippage 2.20% > max 1.50%") is False

    # Strategy 3-attempt retry with 2.0s cooldown
    strat = EdgeStrategy(cfg)
    strat.configure_entry_retries(max_attempts=cfg.entry_retry_max_attempts, retry_cooldown_sec=cfg.entry_retry_cooldown_sec)
    strat.reset_window(window_start=1000, strike_price_K=80000.0)
    for i in range(15):
        strat.ewma_vol.update(80000.0 + i * 2, 1000.0 + i)

    health = FeedHealthTracker()
    health.record_tick("chainlink", 80200.0, 1245000)
    b_up = TokenOrderBook("tok-up")
    b_dn = TokenOrderBook("tok-dn")
    b_up.apply_snapshot([{"price": "0.89", "size": "100"}], [{"price": "0.91", "size": "100"}])
    b_dn.apply_snapshot([{"price": "0.07", "size": "100"}], [{"price": "0.09", "size": "100"}])
    books = {"Up": b_up, "Down": b_dn}

    s1 = strat.on_tick(80200.0, 1240.0, books, health)
    assert s1 is not None and strat.on_live_entry_retry_eligible("slippage 2.2%", current_ts=1240.0) is True
    assert strat.on_tick(80200.0, 1241.0, books, health) is None  # cooldown active
    health.record_tick("chainlink", 80200.0, 1242500)
    s2 = strat.on_tick(80200.0, 1242.5, books, health)
    assert s2 is not None and strat.on_live_entry_retry_eligible("slippage 2.2%", current_ts=1242.5) is True
    health.record_tick("chainlink", 80200.0, 1245000)
    s3 = strat.on_tick(80200.0, 1245.0, books, health)
    assert s3 is not None
    assert strat.on_live_entry_retry_eligible("slippage 2.2%", current_ts=1245.0) is False
    assert strat.has_traded is True

