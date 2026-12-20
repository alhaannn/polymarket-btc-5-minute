"""
Comprehensive Verification Tests for Phase 2C:
- 50-Window Exact Parity vs Legacy `BacktestEngine` + `EdgeStrategy`
- Complete R01-R50 Multi-Rule Evaluator Coverage (PreEntry, Tick, Sizing, Exit)
- Post-Entry Exits (`R44`, `R45`, `R46`), `R14_Maker` (`MAKER_QUEUE_ESTIMATED`), Partial Fills
- Stateful Cooldowns (`R38`), Daily Brakes & UTC Rollover (`R39`), Dual Overlays (`C08`/`C10`)
- Stage A-D Generators, >5 Rule Unbounded Search + LOO Pruning, & Deflated Sharpe Ratio
"""
from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Dict, List

import pytest

from polybot.backtest.engine import BacktestEngine
from polybot.backtest.loader import WindowDataLoader
from polybot.config import PolybotConfig, StrategyConfig
from polybot.research import compose_configuration, list_rules
from polybot.research.engine import MultiRuleEvaluator, SessionRunner, run_configurations_parallel
from polybot.research.features import precompute_window_feature_panels
from polybot.research.ingestion import parse_tar_gz_stream
from polybot.research.search import (
    ExperimentTrialTracker,
    SearchCandidateResult,
    beam_search_stage_b2,
    compute_deflated_sharpe_ratio,
    generate_stage_a_candidates,
    generate_stage_b1_pairs,
    generate_stage_cd_configs,
    greedy_and_evolutionary_stage_b3,
    valid_compounding_sets,
)
from polybot.strategy import EdgeStrategy


def _write_synthetic_window_tar(
    tmp_dir: Path,
    ws: int,
    spot_shift: float,
    winner: str,
    ask_up: float = 0.89,
    bid_up: float = 0.87,
    late_flip_shift: float | None = None,
    late_bid_up: float | None = None,
    ask_sz: float = 100.0,
) -> Path:
    up_tok, dn_tok = "tok_up", "tok_dn"
    k = 80000.0
    meta = json.dumps(
        {
            "slug": f"btc-updown-5m-{ws}",
            "window_start": ws,
            "window_end": ws + 300,
            "tokens": {"Up": up_tok, "Down": dn_tok},
            "K": k,
        }
    )
    res = json.dumps(
        {
            "slug": f"btc-updown-5m-{ws}",
            "winner": winner,
            "priceToBeat": k,
            "finalPrice": k + (spot_shift if winner == "Up" else -abs(spot_shift)),
        }
    )
    cl_rows: List[str] = []
    bn_rows: List[str] = []
    mkt_rows: List[str] = []

    for dt in range(180, 296, 1):
        ts_ms = (ws + dt) * 1000
        # Slight calm noise up to t=250s, optional reversal/surge afterward for exit tests
        cur_shift = late_flip_shift if (late_flip_shift is not None and dt >= 255) else spot_shift
        jitter = 0.4 if (dt % 2 == 0) else -0.4
        px = k + cur_shift + jitter
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink_twap", "price": k + cur_shift * 0.8}))
        bn_rows.append(
            json.dumps(
                {
                    "timestamp_ms": ts_ms,
                    "price": px,
                    "qty": 1.0,
                    "buy_qty": 0.7 if cur_shift >= 0 else 0.3,
                    "sell_qty": 0.3 if cur_shift >= 0 else 0.7,
                    "n": 4,
                }
            )
        )
        cur_bid = late_bid_up if (late_bid_up is not None and dt >= 255) else bid_up
        cur_ask = max(cur_bid + 0.01, ask_up) if (late_bid_up is None or dt < 255) else min(0.99, cur_bid + 0.02)
        if late_bid_up is not None and late_bid_up == 0.88 and dt >= 225:
            # Simulates ask dipping across resting 0.89 maker bid inside maker_timeout_sec
            cur_ask = 0.89
            cur_bid = 0.88
        if dt % 2 == 0 or dt == 225:
            mkt_rows.append(
                json.dumps(
                    {
                        "received_at_ms": ts_ms,
                        "raw": {
                            "event_type": "book",
                            "asset_id": up_tok,
                            "bids": [{"price": f"{cur_bid:.2f}", "size": f"{ask_sz:.1f}"}, {"price": f"{max(0.01, cur_bid - 0.01):.2f}", "size": "100"}],
                            "asks": [{"price": f"{cur_ask:.2f}", "size": f"{ask_sz:.1f}"}, {"price": f"{min(0.99, cur_ask + 0.01):.2f}", "size": "100"}],
                        },
                    }
                )
            )
            mkt_rows.append(
                json.dumps(
                    {
                        "received_at_ms": ts_ms,
                        "raw": {
                            "event_type": "book",
                            "asset_id": dn_tok,
                            "bids": [{"price": f"{max(0.01, 1.0 - cur_ask):.2f}", "size": f"{ask_sz:.1f}"}],
                            "asks": [{"price": f"{min(0.99, 1.0 - cur_bid):.2f}", "size": f"{ask_sz:.1f}"}],
                        },
                    }
                )
            )

    p = tmp_dir / f"{ws}.tar.gz"
    with tarfile.open(p, "w:gz") as tar:
        for fname, content in [
            ("metadata.json", meta),
            ("resolution.json", res),
            ("chainlink.jsonl", "\n".join(cl_rows)),
            ("binance.jsonl", "\n".join(bn_rows)),
            ("market.jsonl", "\n".join(mkt_rows)),
        ]:
            raw = content.encode("utf-8")
            ti = tarfile.TarInfo(name=f"{ws}/{fname}")
            ti.size = len(raw)
            tar.addfile(ti, io.BytesIO(raw))
    return p


def test_50_window_exact_parity_vs_backtest_engine(tmp_path: Path):
    """
    Replay 50 consecutive windows (mix of valid favorite signals, out-of-band asks,
    and losses) through BOTH `BacktestEngine + EdgeStrategy` and `SessionRunner`.
    Assert identical trade counts, sides, fill prices, fees, and settled PnL.
    """
    base_ws = 1797030000
    tar_paths: List[Path] = []
    for i in range(50):
        # Vary prices and outcomes across 50 windows cleanly
        if i % 7 == 0:
            ask, bid, shift, win = 0.85, 0.83, 60.0, "Up"  # Blocked by R04_Floor087
        elif i % 11 == 0:
            ask, bid, shift, win = 0.95, 0.93, 90.0, "Up"  # Blocked by R13_Cap094
        elif i % 13 == 0:
            ask, bid, shift, win = 0.89, 0.87, 55.0, "Down"  # Valid entry that loses at settle
        else:
            ask, bid, shift, win = 0.89, 0.87, 60.0, "Up"  # Valid winning favorite
        tar_paths.append(_write_synthetic_window_tar(tmp_path, base_ws + i * 300, spot_shift=shift, winner=win, ask_up=ask, bid_up=bid))

    # 1. Production BacktestEngine baseline run
    loader = WindowDataLoader(tmp_path)
    win_objs = [loader.load_window(p) for p in tar_paths]
    pcfg = PolybotConfig()
    pcfg.strategy = StrategyConfig(
        strategy_name="edge",
        entry_start_sec=225.0,
        entry_end_sec=245.0,
        price_min=0.87,
        price_max=0.94,
        min_edge=0.025,
        z_min=1.2,
        vol_spike_ratio_max=2.0,
        spread_max=0.05,
        adverse_drift_max_pct=0.5,
        platt_a=0.8727,
        platt_b=0.0,
        use_twap_model=False,
        prefer_binance_spot=False,
        use_5m_crypto_fee=True,
        stake_usd=5.0,
        max_slippage=0.015,
        latency_ms=400,
    )
    bt_trades = BacktestEngine(pcfg, eval_interval_sec=0.25).run(win_objs, strategy=EdgeStrategy(pcfg.strategy))

    # 2. Research SessionRunner parity run
    rcfg = compose_configuration(
        "M01_B0",
        ["R01_End245", "R04_Floor087", "R10_VolSpk20", "R12_Start225", "R13_Cap094"],
        ["C01_Flat1"],
    )
    parsed_windows = [parse_tar_gz_stream(p, sample_interval_ms=1000) for p in tar_paths]
    sr = SessionRunner(
        rcfg,
        initial_equity_usd=200.0,
        latency_ms=400.0,
        max_slippage=0.015,
        flat_benchmark_stake_usd=5.0,
        parity_spot_only=True,
    )
    sr_rep = sr.run(parsed_windows)

    assert len(bt_trades) > 25  # Substantial trade sample fired across 50 windows
    assert sr_rep.total_trades == len(bt_trades)
    for bt, st in zip(bt_trades, sr_rep.trades):
        assert st.side == bt.side
        assert st.entry_price == pytest.approx(bt.entry_price, abs=1e-4)
        assert st.entry_fee_usd == pytest.approx(bt.fee_usd, abs=1e-4)
        assert st.pnl_usd == pytest.approx(bt.pnl_usd, abs=1e-3)
    assert sr_rep.net_pnl_usd == pytest.approx(sum(t.pnl_usd for t in bt_trades), abs=1e-2)


def test_all_50_rules_implemented_and_execute_cleanly(tmp_path: Path):
    all_rules = list_rules()
    assert len(all_rules) == 53
    assert MultiRuleEvaluator.IMPLEMENTED_RULE_IDS == {r.rule_id for r in all_rules}

    p = _write_synthetic_window_tar(tmp_path, 1797050000, spot_shift=65.0, winner="Up", ask_up=0.89, bid_up=0.87)
    pw = parse_tar_gz_stream(p, sample_interval_ms=1000)

    # Execute every single valid (M01 + [rule] + C02) solo rule configuration cleanly
    for r in all_rules:
        cfg = compose_configuration("M01_B0", [r.rule_id], ["C02_Smooth10"])
        rep = SessionRunner(cfg, initial_equity_usd=20.0).run([pw])
        assert rep.final_equity_usd >= 0.0


def test_post_entry_exits_r44_r45_r46_and_maker_r14(tmp_path: Path):
    ws = 1797060000
    # 1. R44 Dynamic Prob Stop + R46 Trailing Prob Stop cut a sudden mid-window reversal early!
    p_rev = _write_synthetic_window_tar(
        tmp_path, ws, spot_shift=65.0, winner="Down", ask_up=0.88, bid_up=0.86, late_flip_shift=-95.0, late_bid_up=0.35
    )
    pw_rev = parse_tar_gz_stream(p_rev, sample_interval_ms=1000)

    for exit_rule in ("R44_DynamicProbStop", "R46_TrailingProbStop"):
        cfg_exit = compose_configuration("M13_BnLead", [exit_rule], ["C01_Flat1"])
        rep_exit = SessionRunner(cfg_exit, initial_equity_usd=20.0, flat_benchmark_stake_usd=5.0).run([pw_rev])
        assert rep_exit.total_trades == 1
        t = rep_exit.trades[0]
        assert t.status == "CLOSED_EARLY"
        assert t.exit_rule_id == exit_rule
        # Early exit salvaged >$1.50 compared to -$5.00 settlement wipeout!
        assert t.pnl_usd > -3.60

    # 2. R45 Profit Lock Take Profit triggers at bid >= 0.985 with tau >= 25s
    p_tp = _write_synthetic_window_tar(
        tmp_path, ws + 300, spot_shift=65.0, winner="Up", ask_up=0.88, bid_up=0.86, late_flip_shift=120.0, late_bid_up=0.99
    )
    pw_tp = parse_tar_gz_stream(p_tp, sample_interval_ms=1000)
    cfg_tp = compose_configuration("M13_BnLead", ["R45_ProfitLockTakeProfit"], ["C01_Flat1"])
    rep_tp = SessionRunner(cfg_tp, initial_equity_usd=20.0, flat_benchmark_stake_usd=5.0).run([pw_tp])
    assert rep_tp.total_trades == 1
    assert rep_tp.trades[0].status == "CLOSED_EARLY"
    assert rep_tp.trades[0].exit_rule_id == "R45_ProfitLockTakeProfit"
    assert rep_tp.trades[0].pnl_usd > 0.40

    # 3. R14_Maker tags fills as MAKER_QUEUE_ESTIMATED with zero maker fee
    p_mk = _write_synthetic_window_tar(
        tmp_path, ws + 600, spot_shift=65.0, winner="Up", ask_up=0.90, bid_up=0.88, late_bid_up=0.88
    )
    pw_mk = parse_tar_gz_stream(p_mk, sample_interval_ms=1000)
    cfg_mk = compose_configuration("M13_BnLead", ["R14_Maker"], ["C01_Flat1"])
    rep_mk = SessionRunner(cfg_mk, initial_equity_usd=20.0, flat_benchmark_stake_usd=5.0).run([pw_mk])
    assert rep_mk.total_trades == 1
    assert rep_mk.trades[0].order_type == "maker"
    assert rep_mk.trades[0].entry_fee_usd == 0.0
    assert rep_mk.trades[0].fill_caveat == "MAKER_QUEUE_ESTIMATED"

    # 4. R54_PersistedBidStop exits sustained bid <= 0.30 (2s, tau >= 20s) on both direct & precomputed replay,
    #    while ignoring 0.25 < min_bid (e.g. 0.02 dust) and rejecting mutual conflict with R46_TrailingProbStop.
    from polybot.research.features.precompute import precompute_window_feature_panels
    from polybot.research import validate_configuration

    assert not validate_configuration("M09_088_094", ["R46_TrailingProbStop", "R54_PersistedBidStop"], ["C01_Flat1"]).is_valid

    p_r54 = _write_synthetic_window_tar(
        tmp_path, ws + 900, spot_shift=65.0, winner="Down", ask_up=0.88, bid_up=0.86, late_flip_shift=-95.0, late_bid_up=0.22
    )
    pw_r54 = parse_tar_gz_stream(p_r54, sample_interval_ms=1000)
    cfg_r54 = compose_configuration("M13_BnLead", ["R54_PersistedBidStop"], ["C01_Flat1"])
    rep_direct = SessionRunner(cfg_r54, initial_equity_usd=20.0, flat_benchmark_stake_usd=5.0).run([pw_r54])
    assert rep_direct.total_trades == 1
    assert rep_direct.trades[0].status == "CLOSED_EARLY"
    assert rep_direct.trades[0].exit_rule_id == "R54_PersistedBidStop"

    panels_r54 = precompute_window_feature_panels([pw_r54], max_workers=1)
    rep_pre = SessionRunner(cfg_r54, initial_equity_usd=20.0, flat_benchmark_stake_usd=5.0).run([pw_r54], precomputed_panels=panels_r54)
    assert rep_pre.total_trades == 1
    assert rep_pre.trades[0].status == "CLOSED_EARLY"
    assert rep_pre.trades[0].exit_rule_id == "R54_PersistedBidStop"
    assert rep_pre.net_pnl_usd == pytest.approx(rep_direct.net_pnl_usd, abs=1e-9)

    p_dust = _write_synthetic_window_tar(
        tmp_path, ws + 1200, spot_shift=65.0, winner="Down", ask_up=0.88, bid_up=0.86, late_flip_shift=-95.0, late_bid_up=0.02
    )
    pw_dust = parse_tar_gz_stream(p_dust, sample_interval_ms=1000)
    rep_dust = SessionRunner(cfg_r54, initial_equity_usd=20.0, flat_benchmark_stake_usd=5.0).run([pw_dust])
    assert rep_dust.total_trades == 1
    assert rep_dust.trades[0].status == "SETTLED"


def test_session_cooldowns_daily_brakes_and_dual_overlays(tmp_path: Path):
    base_ws = 1797033600  # Exact UTC midnight 00:00
    # Windows 0, 1 lose ($2 stake each on $25 equity -> -$4 total day loss > 8% of $25 = $2 brake!)
    # Windows 2, 3 are skipped by R38 & R39 same UTC day; window at next UTC day (+86400s) resumes!
    w_loss0 = parse_tar_gz_stream(_write_synthetic_window_tar(tmp_path, base_ws, 60.0, "Down"), sample_interval_ms=1000)
    w_loss1 = parse_tar_gz_stream(_write_synthetic_window_tar(tmp_path, base_ws + 300, 60.0, "Down"), sample_interval_ms=1000)
    w_same_day = parse_tar_gz_stream(_write_synthetic_window_tar(tmp_path, base_ws + 600, 60.0, "Up"), sample_interval_ms=1000)
    w_next_day = parse_tar_gz_stream(_write_synthetic_window_tar(tmp_path, base_ws + 86400, 60.0, "Up"), sample_interval_ms=1000)

    cfg_brake = compose_configuration("M13_BnLead", ["R38_ConsecLossCooldown", "R39_DailyLossBrake"], ["C02_Smooth10"])
    rep_brake = SessionRunner(cfg_brake, initial_equity_usd=25.0).run([w_loss0, w_loss1, w_same_day, w_next_day])
    # Day 1 fires only first loss (exceeds -$2.00 = -8% of $25 daily limit immediately!), blocks losses 1 & same_day,
    # and resumes cleanly on w_next_day!
    assert rep_brake.total_trades == 2
    assert rep_brake.trades[0].window_start == base_ws
    assert rep_brake.trades[1].window_start == base_ws + 86400

    # Verify C04 + C08 overlay stays strictly <= C04 solo across drawdowns
    cfg_solo = compose_configuration("M13_BnLead", [], ["C04_Vault"])
    cfg_ov = compose_configuration("M13_BnLead", [], ["C04_Vault", "C08_EquityEMAOverlay"])
    seq = [w_loss0, w_loss1, w_same_day, w_next_day]
    rep_solo = SessionRunner(cfg_solo, initial_equity_usd=100.0).run(seq)
    rep_ov = SessionRunner(cfg_ov, initial_equity_usd=100.0).run(seq)
    for t_s, t_o in zip(rep_solo.trades, rep_ov.trades):
        assert t_o.cost_usd <= t_s.cost_usd + 1e-6


def test_stage_ad_generators_unbounded_multi_rule_and_dsr():
    stage_a = generate_stage_a_candidates()
    assert len(stage_a["models_solo"]) == 36
    stage_a_active = generate_stage_a_candidates(active_only=True)
    assert len(stage_a_active["models_solo"]) == 15
    assert len(stage_a["compounding_suite"]) == 25  # 9 base + 16 valid (base + C08/C10)
    assert len(valid_compounding_sets()) == 25

    # Correlation pruning drops pairs > 0.90
    pool = ["R07_TwapLead", "R11_SprdDepth", "R16_EmaSlopeAlign", "R19_RocSurgeGuard", "R24_TwapSpotConvergence", "R29_OrderbookImbalance", "R35_DualFeedAgree", "R37_CrossBookMidCheck"]
    corr = {("R16_EmaSlopeAlign", "R19_RocSurgeGuard"): 0.95}
    b1_pairs = generate_stage_b1_pairs("M13_BnLead", pool, ["C01_Flat1"], correlation_matrix=corr, max_abs_corr=0.90)
    assert all(
        not ({"R16_EmaSlopeAlign", "R19_RocSurgeGuard"} == {r.rule_id for r in cfg.rules})
        for cfg in b1_pairs
    )

    # Synthetic additive objective where 6 specific rules add +1.0 each and 2 noise rules add 0.0 -> tests >5 rules + LOO!
    useful = {"R07_TwapLead", "R11_SprdDepth", "R16_EmaSlopeAlign", "R24_TwapSpotConvergence", "R35_DualFeedAgree", "R37_CrossBookMidCheck"}

    def _mock_eval(cfg) -> SearchCandidateResult:
        rset = {r.rule_id for r in cfg.rules}
        score = float(sum(1 for r in rset if r in useful))
        return SearchCandidateResult(config=cfg, score=score, net_pnl_usd=score * 10.0, trades=100)

    tracker = ExperimentTrialTracker()
    beam = beam_search_stage_b2("M13_BnLead", [["R07_TwapLead", "R11_SprdDepth"]], pool, ["C01_Flat1"], _mock_eval, beam_width=5, expansion_steps=2, tracker=tracker)
    assert len(beam[0].config.rules) >= 4

    best_b3 = greedy_and_evolutionary_stage_b3(
        "M13_BnLead",
        seed_rules=["R07_TwapLead", "R19_RocSurgeGuard"],  # R19 is zero-value noise!
        rule_pool=pool,
        compounding_ids=["C01_Flat1"],
        evaluator_fn=_mock_eval,
        max_generations=8,
        enable_evolution_mutations=6,
        tracker=tracker,
    )
    surviving_ids = {r.rule_id for r in best_b3.config.rules}
    assert surviving_ids == useful  # Reached 6 rules (>5!) and LOO pruned noise rule R19!

    cd = generate_stage_cd_configs([("M13_BnLead", sorted(surviving_ids))])
    assert len(cd) == 25

    dsr_good = compute_deflated_sharpe_ratio(observed_sharpe=3.0, n_obs=120, n_trials=tracker.n_trials)
    dsr_weak = compute_deflated_sharpe_ratio(observed_sharpe=0.3, n_obs=120, n_trials=500)
    assert 0.80 < dsr_good <= 1.0
    assert 0.0 <= dsr_weak < 0.25


def test_precomputed_panels_exact_parity_and_parallel_workers(tmp_path: Path):
    """
    Verify SessionRunner(..., precomputed_panels=panels) is bit-for-bit identical to
    uncached SessionRunner across online learners (M14_PlattWF, M21_OnlineLogistic),
    dynamic-depth models/rules (M29, R41), early exits (R44_DynamicProbStop), and
    dual compounding (C04_Vault + C08_EquityEMAOverlay), plus ProcessPoolExecutor parity.
    """
    base_ws = 1797100000
    parsed = []
    for i in range(12):
        if i in (4, 9):
            p = _write_synthetic_window_tar(
                tmp_path, base_ws + i * 300, spot_shift=65.0, winner="Down", ask_up=0.88, bid_up=0.86, late_flip_shift=-95.0, late_bid_up=0.35
            )
        elif i % 3 == 0:
            p = _write_synthetic_window_tar(
                tmp_path, base_ws + i * 300, spot_shift=70.0, winner="Up", ask_up=0.86, bid_up=0.84
            )
        else:
            p = _write_synthetic_window_tar(
                tmp_path, base_ws + i * 300, spot_shift=60.0, winner="Up", ask_up=0.88, bid_up=0.86
            )
        parsed.append(parse_tar_gz_stream(p, sample_interval_ms=1000))

    panels = precompute_window_feature_panels(parsed, default_stake_usd=2.0)
    assert len(panels) == len(parsed)

    cfgs = [
        compose_configuration("M14_PlattWF", ["R44_DynamicProbStop"], ["C04_Vault", "C08_EquityEMAOverlay"]),
        compose_configuration("M21_OnlineLogistic", ["R44_DynamicProbStop"], ["C04_Vault", "C08_EquityEMAOverlay"]),
        compose_configuration("M29_NetUtilitySpread", ["R41_SlippageBufferGate"], ["C04_Vault", "C08_EquityEMAOverlay"]),
    ]

    uncached_reports = {}
    for cfg in cfgs:
        rep_uncached = SessionRunner(cfg, initial_equity_usd=25.0).run(parsed)
        rep_cached = SessionRunner(cfg, initial_equity_usd=25.0).run(parsed, precomputed_panels=panels)
        uncached_reports[cfg.config_id] = rep_uncached

        assert rep_cached.total_trades == rep_uncached.total_trades
        assert rep_cached.net_pnl_usd == rep_uncached.net_pnl_usd
        assert rep_cached.final_equity_usd == rep_uncached.final_equity_usd
        assert rep_cached.vault_equity_usd == rep_uncached.vault_equity_usd
        assert rep_cached.total_fees_usd == rep_uncached.total_fees_usd
        assert rep_cached.max_drawdown_usd == rep_uncached.max_drawdown_usd
        assert len(rep_cached.trades) == len(rep_uncached.trades)
        for tc, tu in zip(rep_cached.trades, rep_uncached.trades):
            assert tc.side == tu.side
            assert tc.status == tu.status
            assert tc.exit_rule_id == tu.exit_rule_id
            assert tc.entry_price == tu.entry_price
            assert tc.cost_usd == tu.cost_usd
            assert tc.entry_fee_usd == tu.entry_fee_usd
            assert tc.exit_fee_usd == tu.exit_fee_usd
            assert tc.pnl_usd == tu.pnl_usd

    parallel_reports = run_configurations_parallel(
        cfgs,
        parsed,
        precomputed_panels=panels,
        max_workers=2,
        initial_equity_usd=25.0,
    )
    assert set(parallel_reports.keys()) == {c.config_id for c in cfgs}
    for cfg in cfgs:
        rp = parallel_reports[cfg.config_id]
        ru = uncached_reports[cfg.config_id]
        assert rp.total_trades == ru.total_trades
        assert rp.net_pnl_usd == ru.net_pnl_usd
        assert rp.final_equity_usd == ru.final_equity_usd
        assert rp.vault_equity_usd == ru.vault_equity_usd


def test_notebooks_recursive_kaggle_discovery_and_parallel_wiring():
    nb_dir = Path(__file__).resolve().parents[1] / "kaggle" / "notebooks"
    for name in ("02_stage_ab_rule_discovery.ipynb", "03_stage_cd_compounding_mc.ipynb", "04_committee_selection.ipynb"):
        raw = (nb_dir / name).read_text(encoding="utf-8")
        nb = json.loads(raw)
        assert nb.get("nbformat") == 4
        joined = "\n".join("".join(c.get("source", [])) for c in nb.get("cells", []))
        assert 'rglob("polybot")' in joined
        if name != "04_committee_selection.ipynb":
            assert 'rglob("dataset_manifest.json")' in joined
            assert "precompute_window_feature_panels" in joined
            assert "run_configurations_parallel" in joined


def test_zero_alloc_tuple_broker_exact_parity_with_token_orderbook():
    from polybot.feeds.clob_ws import TokenOrderBook
    from polybot.research.engine.sim_broker import (
        _partial_walk_asks,
        _partial_walk_asks_tuples,
        _simulate_buy_tuples,
        _simulate_sell_tuples,
    )
    from polybot.research.features.precompute import _dedup_sort_pairs

    raw_bids = [(0.87, 30.0), (0.86, 50.0), (0.87, 45.0), (0.84, 100.0)]
    raw_asks = [(0.89, 25.0), (0.91, 40.0), (0.89, 35.0), (0.93, 80.0)]

    book = TokenOrderBook("Up")
    book.apply_snapshot(
        [{"price": p, "size": s} for p, s in raw_bids],
        [{"price": p, "size": s} for p, s in raw_asks],
    )
    opp_book = TokenOrderBook("Down")
    opp_book.apply_snapshot(
        [{"price": 0.10, "size": 50.0}, {"price": 0.08, "size": 50.0}],
        [{"price": 0.92, "size": 50.0}],
    )

    sorted_bids = _dedup_sort_pairs(raw_bids, True)
    sorted_asks = _dedup_sort_pairs(raw_asks, False)
    opp_bids = _dedup_sort_pairs([(0.10, 50.0), (0.08, 50.0)], True)

    assert book.simulate_buy(45.0, opposing_bids=opp_book.get_sorted_bids()) == _simulate_buy_tuples(
        sorted_asks, 45.0, opposing_bids=opp_bids
    )
    assert _partial_walk_asks(book, 200.0, opp_book, 1.0) == _partial_walk_asks_tuples(
        sorted_asks, 200.0, opp_bids, 1.0
    )
    assert book.simulate_sell(60.0) == _simulate_sell_tuples(sorted_bids, 60.0)

    # Verify fallback to synthetic opposing bids when direct asks are empty
    empty_book = TokenOrderBook("Up")
    assert empty_book.simulate_buy(5.0, opposing_bids=opp_book.get_sorted_bids()) == _simulate_buy_tuples(
        (), 5.0, opposing_bids=opp_bids
    )


def test_strip_raw_ticks_and_slim_report_parity(tmp_path: Path):
    from polybot.research.features import precompute_window_feature_panels, strip_raw_ticks

    parsed = []
    base_ws = 1797150000
    for i in range(6):
        p = _write_synthetic_window_tar(tmp_path, base_ws + i * 300, spot_shift=70.0, winner="Up", ask_up=0.87, bid_up=0.85)
        parsed.append(parse_tar_gz_stream(p, sample_interval_ms=1000))

    panels = precompute_window_feature_panels(parsed, default_stake_usd=2.0, max_workers=1)
    cfg = compose_configuration("M16_StudentT", ["R07_TwapLead", "R11_SprdDepth"], ["C04_Vault"])

    full_rep = SessionRunner(cfg, initial_equity_usd=20.0).run(parsed, precomputed_panels=panels)
    cleared = strip_raw_ticks(parsed)
    assert cleared == 6
    assert all(len(pw.columns) == 0 for pw in parsed)

    val_ws = parsed[3].manifest.window_start
    slim_rep = SessionRunner(
        cfg,
        initial_equity_usd=20.0,
        slim_report=True,
        val_start_ws=val_ws,
    ).run(parsed, precomputed_panels=panels)

    assert slim_rep.total_trades == full_rep.total_trades
    assert slim_rep.net_pnl_usd == full_rep.net_pnl_usd
    assert slim_rep.max_drawdown_usd == full_rep.max_drawdown_usd
    assert slim_rep.val_pnl_usd == round(
        sum(t.pnl_usd for t in full_rep.trades if t.window_start >= val_ws), 4
    )
    assert slim_rep.trades == []
    assert slim_rep.equity_curve == []
    assert slim_rep.daily_pnl == {}


def test_phase_separated_dev_oos_stitch_exact_parity(tmp_path: Path):
    """
    Verify Dev -> capture_resume_state -> free dev_panels -> OOS resume_state
    produces bit-for-bit identical SimulationReport as contiguous full replay.
    """
    from polybot.research.features import precompute_window_feature_panels

    base_ws = 1797170000
    parsed = []
    for i in range(12):
        if i in (4, 9):
            p = _write_synthetic_window_tar(
                tmp_path, base_ws + i * 300, spot_shift=65.0, winner="Down", ask_up=0.88, bid_up=0.86, late_flip_shift=-95.0, late_bid_up=0.35
            )
        else:
            p = _write_synthetic_window_tar(
                tmp_path, base_ws + i * 300, spot_shift=70.0, winner="Up", ask_up=0.86, bid_up=0.84
            )
        parsed.append(parse_tar_gz_stream(p, sample_interval_ms=1000))

    all_panels = precompute_window_feature_panels(parsed, default_stake_usd=2.0, max_workers=1)
    dev_w = parsed[:8]
    oos_w = parsed[8:]
    dev_panels = all_panels[:8]
    oos_panels = all_panels[8:]

    for cfg in (
        compose_configuration("M14_PlattWF", ["R44_DynamicProbStop"], ["C04_Vault", "C08_EquityEMAOverlay"]),
        compose_configuration("M21_OnlineLogistic", ["R07_TwapLead"], ["C02_Smooth10"]),
        compose_configuration("M16_StudentT", ["R07_TwapLead", "R11_SprdDepth"], ["C04_Vault"]),
    ):
        mono = SessionRunner(cfg, initial_equity_usd=20.0).run(parsed, precomputed_panels=all_panels)

        dev_rep = SessionRunner(cfg, initial_equity_usd=20.0).run(
            dev_w, precomputed_panels=dev_panels, capture_resume_state=True
        )
        assert dev_rep.resume_state is not None
        stitched = SessionRunner(cfg, initial_equity_usd=20.0).run(
            oos_w, precomputed_panels=oos_panels, resume_state=dev_rep.resume_state
        )

        assert stitched.final_equity_usd == mono.final_equity_usd
        assert stitched.vault_equity_usd == mono.vault_equity_usd
        assert stitched.net_pnl_usd == mono.net_pnl_usd
        assert stitched.max_drawdown_usd == mono.max_drawdown_usd
        assert stitched.max_drawdown_pct == mono.max_drawdown_pct
        assert stitched.total_trades == mono.total_trades
        assert stitched.daily_pnl == mono.daily_pnl
        assert stitched.equity_curve == mono.equity_curve
        assert len(stitched.trades) == len(mono.trades)
        for ts, tm in zip(stitched.trades, mono.trades):
            assert (ts.window_start, ts.side, ts.status, ts.entry_price, ts.cost_usd, ts.pnl_usd) == (
                tm.window_start, tm.side, tm.status, tm.entry_price, tm.cost_usd, tm.pnl_usd
            )
