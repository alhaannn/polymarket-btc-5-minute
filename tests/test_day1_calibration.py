import json
from dataclasses import replace
from pathlib import Path
import pytest

from polybot.backtest.calibrate import evaluate_path_a, evaluate_path_a_from_loader, format_report
from polybot.backtest.engine import BacktestEngine
from polybot.backtest.loader import BacktestEvent, WindowData, WindowDataLoader
from polybot.backtest.sweep import ParameterSweeper
from polybot.config import PolybotConfig, StrategyConfig
from polybot.execution.base import Order
from polybot.execution.paper import PaperExecutionEngine
from polybot.feeds.clob_ws import CLOBOrderBookFeed, TokenOrderBook
from polybot.feeds.health import FeedHealthTracker
from polybot.model import ProbabilityModel
from polybot.strategy import EdgeStrategy


def _make_historical_window(w_start: int, winner: str = "Up") -> WindowData:
    k = 60000.0
    target_price = k + 75.0 if winner == "Up" else k - 75.0
    ask_up = "0.78" if winner == "Up" else "0.22"
    bid_up = "0.76" if winner == "Up" else "0.20"
    ask_dn = "0.24" if winner == "Up" else "0.80"
    bid_dn = "0.22" if winner == "Up" else "0.78"

    events = [
        BacktestEvent(
            float(w_start + 1),
            "market",
            {
                "raw": {
                    "event_type": "book",
                    "asset_id": "tok-up",
                    "bids": [{"price": bid_up, "size": "100"}],
                    "asks": [{"price": ask_up, "size": "100"}],
                }
            },
        ),
        BacktestEvent(
            float(w_start + 2),
            "market",
            {
                "raw": {
                    "event_type": "book",
                    "asset_id": "tok-dn",
                    "bids": [{"price": bid_dn, "size": "100"}],
                    "asks": [{"price": ask_dn, "size": "100"}],
                }
            },
        ),
    ]
    for dt in range(5, 290, 5):
        p = k + (dt / 290.0) * (target_price - k)
        events.append(BacktestEvent(float(w_start + dt), "binance", {"price": p + 4.0}))
        events.append(BacktestEvent(float(w_start + dt), "chainlink", {"price": p}))
        # Keep book updates fresh against simulated historical clock (e.g. from year 2020)
        events.append(
            BacktestEvent(
                float(w_start + dt + 0.1),
                "market",
                {
                    "raw": {
                        "price_changes": [
                            {"asset_id": "tok-up", "price": ask_up, "size": "100", "side": "SELL"},
                            {"asset_id": "tok-dn", "price": ask_dn, "size": "100", "side": "SELL"},
                        ]
                    }
                },
            )
        )

    events.sort(key=lambda e: e.timestamp_sec)
    return WindowData(
        slug=f"btc-updown-5m-{w_start}",
        window_start=w_start,
        window_end=w_start + 300,
        tokens={"Up": "tok-up", "Down": "tok-dn"},
        strike_price_K=k,
        winner=winner,
        events=events,
    )


def test_simulated_clock_handles_historical_books_and_dict_snapshots():
    """BacktestEngine passes historical timestamps cleanly even for timestamps years in the past."""
    old_start = 1580000100  # Jan 2020 timestamp
    win = _make_historical_window(old_start, winner="Up")
    cfg = PolybotConfig(
        strategy=StrategyConfig(
            strategy_name="edge",
            stake_usd=5.0,
            use_twap_model=True,
            prefer_binance_spot=True,
            entry_start_sec=120.0,
            entry_end_sec=285.0,
            price_min=0.65,
            price_max=0.96,
            min_edge=0.02,
            z_min=0.5,
        )
    )
    trades = BacktestEngine(cfg).run([win])
    assert len(trades) == 1
    assert trades[0].side == "Up"
    assert trades[0].is_win is True
    assert trades[0].z_score > 0


def test_clob_dict_book_snapshot_and_twap_lock_in():
    """CLOBOrderBookFeed parses dict book events and TWAP tightens confidence inside final 60s."""
    feed = CLOBOrderBookFeed()
    feed.track_tokens({"Up": "u1", "Down": "d1"})
    feed._process_message(
        json.dumps({
            "event_type": "book",
            "asset_id": "u1",
            "bids": [{"price": "0.87", "size": "50"}],
            "asks": [{"price": "0.89", "size": "50"}],
        })
    )
    assert feed.get_book("Up").best_ask() == 0.89

    model = ProbabilityModel()
    spot_out = model.compute_probability(60040.0, 60000.0, time_left_sec=20.0, vol_per_sec=0.00015, side="Up")
    twap_out = model.compute_twap_probability(
        60040.0, 60000.0, time_left_sec=20.0, vol_per_sec=0.00015, side="Up", locked_twap_price=60050.0
    )
    assert twap_out.p_calibrated > spot_out.p_calibrated


def test_adverse_price_drop_guard_and_sweeper_isolation(tmp_path: Path):
    """Rejects toxic post-latency fill drops and sweeper merges custom params cleanly without DB leaks."""
    from polybot.execution.ledger import TradeLedger
    cfg = StrategyConfig(reject_adverse_price_drop=0.005, max_slippage=0.05, stake_usd=5.0)
    engine = PaperExecutionEngine(cfg, ledger=TradeLedger(tmp_path / "tmp_test.db"))

    book = TokenOrderBook("tok-up")
    book.apply_snapshot([{"price": "0.85", "size": "100"}], [{"price": "0.86", "size": "100"}], ts=1000.0)
    order = Order(
        order_id="o1",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.89,
        usd_amount=5.0,
        shares=5.6,
        created_at_ts=999.0,
        latency_ms=400,
        trigger_prob=0.89,
    )
    engine.submit_order(order)
    fills = engine.process_pending_orders(1000.0, {"Up": book})
    assert fills == []
    assert order.status == "REJECTED"
    assert "adverse drop" in getattr(order, "reject_reason", "")

    # Sweeper & calibrate end-to-end across synthetic windows
    windows = [_make_historical_window(1700000000 + i * 300, winner="Up" if i % 4 != 3 else "Down") for i in range(10)]
    sweeper = ParameterSweeper(PolybotConfig(strategy=replace(cfg, use_twap_model=True, price_min=0.65, price_max=0.95)))
    sweep_res = sweeper.run_sweep(
        windows,
        train_ratio=0.7,
        param_grid={"min_edge": [0.02], "z_min": [0.5], "use_twap_model": [False, True]},
    )
    assert len(sweep_res) == 2

    cal_res = evaluate_path_a(windows, train_ratio=0.7)
    rep = format_report(cal_res)
    assert cal_res["valid_windows"] == 10
    assert len(cal_res["hypotheses"]) == 5
    assert "PATH-A CALIBRATION" in rep

    # Streaming loader path check on directory archives
    raw_dir = tmp_path / "raw_stream"
    raw_dir.mkdir()
    for idx in range(4):
        ws = 1700100000 + idx * 300
        wdir = raw_dir / str(ws)
        wdir.mkdir()
        (wdir / "metadata.json").write_text(
            json.dumps({"slug": f"btc-updown-5m-{ws}", "window_start": ws, "tokens": {"Up": "u1", "Down": "d1"}}),
            encoding="utf-8",
        )
        (wdir / "resolution.json").write_text(
            json.dumps({"winner": "Up", "priceToBeat": 60000.0, "finalPrice": 60040.0}),
            encoding="utf-8",
        )
        (wdir / "chainlink.jsonl").write_text(
            "\n".join([
                json.dumps({"timestamp_ms": (ws + t) * 1000, "feed": "chainlink", "price": 60000.0 + t * 0.2})
                for t in range(10, 290, 20)
            ]) + "\n",
            encoding="utf-8",
        )
        (wdir / "market.jsonl").write_text(
            json.dumps({"received_at_ms": (ws + 1) * 1000, "raw": {"event_type": "book", "asset_id": "u1", "bids": [{"price": "0.78", "size": "100"}], "asks": [{"price": "0.80", "size": "100"}]}}) + "\n",
            encoding="utf-8",
        )
    loader = WindowDataLoader(raw_dir)
    paths = loader.discover_windows()
    stream_res = evaluate_path_a_from_loader(loader, paths, train_ratio=0.75)
    assert stream_res["valid_windows"] == 4
    assert len(stream_res["hypotheses"]) == 5


def test_window_manifest_cache_for_tar_archives(tmp_path: Path, monkeypatch):
    """filter_valid_windows persists manifest.json for .tar.gz archives and invalidates on change."""
    import tarfile

    raw_dir = tmp_path / "raw_tar"
    raw_dir.mkdir()
    tar_path = raw_dir / "1700200000.tar.gz"
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "metadata.json").write_text(json.dumps({"window_start": 1700200000, "K": 60000.0}), encoding="utf-8")
    (src_dir / "resolution.json").write_text(json.dumps({"winner": "Up", "priceToBeat": 60000.0}), encoding="utf-8")
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(src_dir / "metadata.json", arcname="1700200000/metadata.json")
        tar.add(src_dir / "resolution.json", arcname="1700200000/resolution.json")

    loader = WindowDataLoader(raw_dir)
    discovered = loader.discover_windows()
    assert discovered == [tar_path]

    valid1 = loader.filter_valid_windows(discovered)
    assert valid1 == [tar_path]
    assert (raw_dir / "validity_index.json").exists()

    # Second pass must hit validity_index.json without calling has_valid_metadata
    def _should_not_scan(_path: Path) -> bool:
        raise AssertionError("Expected validity_index.json hit without decompressing archive")

    monkeypatch.setattr(loader, "has_valid_metadata", _should_not_scan)
    assert loader.filter_valid_windows() == [tar_path]
    # discover_windows must ignore validity_index.json
    assert loader.discover_windows() == [tar_path]


def test_per_side_adverse_drift_and_day2_sweep_configs():
    """Per-side FilterEngine lead tracking avoids Up/Down contamination and Day-2 sweep builds valid configs."""
    from polybot.backtest.calibrate import build_day2_sweep_configs
    from polybot.filters import FilterEngine

    fe = FilterEngine(StrategyConfig(adverse_drift_max_pct=0.40))
    # Interleave Up (steady +50 -> +48) and Down (-50 -> -48)
    for dt, val in ((0.0, 50.0), (15.0, 49.0), (30.0, 48.0)):
        fe.record_lead(100.0 + dt, val, side="Up")
        fe.record_lead(100.0 + dt, -val, side="Down")
    assert fe.check_adverse_drift("Up", window_sec=30.0) is None

    sweep_cfgs = build_day2_sweep_configs(platt_a=0.8727, platt_b=0.0)
    assert len(sweep_cfgs) >= 15
    assert sweep_cfgs[0][0] == "A_bench_89_91"
    assert any(c.order_style == "maker" for _, c in sweep_cfgs)
    assert any(c.prefer_binance_spot for _, c in sweep_cfgs)

    from polybot.backtest.calibrate import build_day3_frozen_configs
    frozen = build_day3_frozen_configs()
    assert [name for name, _ in frozen] == [
        "A_bench_89_91",
        "B9_220_285_p85_95_e30_z15",
        "B11_220_285_p85_96_e40_z15",
        "B0_220_285_p85_96_e25_z12",
    ]
    assert all(cfg.use_5m_crypto_fee is True for _, cfg in frozen)


def test_exact_5m_crypto_fee_in_edge_strategy_and_paper_execution(tmp_path: Path):
    """Exact 0.07*p*(1-p) fee gates EdgeStrategy entries and deducts realistic fees in PaperExecutionEngine."""
    from polybot.execution.fees import calculate_polymarket_5m_crypto_fee
    from polybot.execution.ledger import TradeLedger

    win = _make_historical_window(1700300000, winner="Up")
    cfg = PolybotConfig(
        strategy=StrategyConfig(
            strategy_name="edge",
            stake_usd=5.0,
            use_twap_model=True,
            use_5m_crypto_fee=True,
            entry_start_sec=220.0,
            entry_end_sec=285.0,
            price_min=0.75,
            price_max=0.95,
            min_edge=0.02,
            z_min=0.5,
        )
    )
    trades = BacktestEngine(cfg).run([win])
    assert len(trades) == 1
    expected_fee = calculate_polymarket_5m_crypto_fee(trades[0].shares, trades[0].entry_price)
    assert pytest.approx(trades[0].fee_usd, rel=1e-4) == expected_fee
    assert trades[0].fee_usd > trades[0].cost_usd * 0.005  # > 0.5% at ~0.78 ask

    # Verify PaperExecutionEngine directly respects use_5m_crypto_fee flag
    eng = PaperExecutionEngine(cfg.strategy, ledger=TradeLedger(tmp_path / "fee_test.db"))
    book = TokenOrderBook("u1")
    book.apply_snapshot([{"price": "0.89", "size": "100"}], [{"price": "0.90", "size": "100"}], ts=1000.0)
    ord_ = Order(
        order_id="f1",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.90,
        usd_amount=5.0,
        shares=5.0 / 0.90,
        created_at_ts=999.0,
        latency_ms=400,
    )
    eng.submit_order(ord_)
    fills = eng.process_pending_orders(1000.0, {"Up": book})
    assert len(fills) == 1
    assert pytest.approx(fills[0].fee_usd, abs=1e-5) == calculate_polymarket_5m_crypto_fee(fills[0].shares, 0.90)


def test_r22_vwap_overextension_cap_blocks_extreme_spot_z():
    """R22 (MAX_VWAP_Z=2.8) blocks extreme rubber-band spot extension when enabled while leaving default off."""
    from polybot.filters import FilterEngine

    fe_default = FilterEngine(StrategyConfig(max_vwap_z=None))
    assert fe_default.check_vwap_overextension(4.5) is None

    fe_r22 = FilterEngine(StrategyConfig(max_vwap_z=2.8))
    assert fe_r22.check_vwap_overextension(2.7) is None
    err = fe_r22.check_vwap_overextension(3.1)
    assert err is not None and "R22" in err


def test_r18_min_er_120s_gate_and_r46_trailing_prob_persist_sec():
    """R18 MIN_ER_120S=0.20 blocks choppy spots while R46 TRAILING_PROB_PERSIST_SEC=1.5 requires sustained drop."""
    from polybot.feeds.clob_ws import TokenOrderBook
    from polybot.filters import FilterEngine
    from polybot.strategy import EdgeStrategy, TradeSignal

    # 1. FilterEngine check_er_120s
    fe_off = FilterEngine(StrategyConfig(min_er_120s=0.0))
    assert fe_off.check_er_120s(0.05) is None
    fe_20 = FilterEngine(StrategyConfig(min_er_120s=0.20))
    assert fe_20.check_er_120s(0.25) is None
    err = fe_20.check_er_120s(0.14)
    assert err is not None and "R18" in err

    # 2. EdgeStrategy R46 trailing_prob_persist_sec=1.5
    cfg = StrategyConfig(
        strategy_name="edge",
        trailing_prob_stop=True,
        early_exit=False,
        trailing_prob_drop=0.28,
        trailing_prob_min_rem_sec=20.0,
        trailing_prob_min_exit_edge=0.05,
        trailing_prob_max_exit_prob=0.50,
        trailing_prob_persist_sec=1.5,
        stop_loss_bid_max=None,
    )
    strat = EdgeStrategy(cfg)
    strat.reset_window(1000, 50000.0)
    strat.has_traded = True
    strat._peak_post_entry_prob = 0.90
    strat.active_position = TradeSignal(
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.90,
        shares=1.11,
        cost_usd=1.0,
        fee_usd=0.005,
        elapsed_sec=225.0,
        model_prob=0.90,
        expected_edge=0.04,
        timestamp_sec=1225.0,
    )
    strat.ewma_vol.update(50050.0, 1220.0)
    strat.ewma_vol.update(49980.0, 1230.0)

    b_up = TokenOrderBook("u")
    # Bid=0.60 well above P_cal (<0.50 when spot<K) so edge >= 0.05 and P_cal <= 0.50 hold
    b_up.apply_snapshot([{"price": "0.60", "size": "50"}], [{"price": "0.62", "size": "50"}], ts=1230.0)
    books = {"Up": b_up, "Down": TokenOrderBook("d")}

    # Tick at t=1230.0 (elapsed=0.0s < 1.5s): starts persistence timer, no exit yet
    assert strat._check_early_exit(49950.0, 70.0, books, 1230.0) is None
    assert strat._trailing_prob_since_ts == 1230.0

    # Tick at t=1231.0 (held=1.0s < 1.5s): still holds
    assert strat._check_early_exit(49950.0, 69.0, books, 1231.0) is None

    # Tick at t=1231.6 (held=1.6s >= 1.5s): fires R46 exit!
    sig = strat._check_early_exit(49950.0, 68.4, books, 1231.6)
    assert sig is not None and sig.action == "SELL" and sig.signal_type == "EARLY_EXIT"
