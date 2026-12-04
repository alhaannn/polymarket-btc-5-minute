"""
Empirical calibration and Path-A out-of-sample evaluation tool for PolyBolt + Binance + CLOB archives.
Usage:
    python -m polybot.backtest.calibrate --data data/raw
"""
from __future__ import annotations

import argparse
import math
from dataclasses import dataclass, replace
import gc
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from polybot.backtest.engine import BacktestEngine
from polybot.backtest.loader import WindowData, WindowDataLoader
from polybot.backtest.report import BacktestReporter, PerformanceSummary
from polybot.config import PolybotConfig, StrategyConfig
from polybot.model import ProbabilityModel, RollingEWMAVol
from polybot.strategy import EdgeStrategy, ReversalStrategy


@dataclass
class CalibrationSample:
    slug: str
    elapsed_sec: float
    side: str
    p_spot_raw: float
    p_twap_raw: float
    outcome: int  # 1 if winner == side else 0


@dataclass
class HypothesisOutcome:
    name: str
    train_summary: PerformanceSummary
    test_summary: PerformanceSummary


def _clip_prob(p: float) -> float:
    return max(1e-6, min(1.0 - 1e-6, p))


def fit_platt_scaling(
    probs: List[float],
    outcomes: List[int],
    lr: float = 0.05,
    epochs: int = 800,
    l2: float = 1e-3,
) -> Tuple[float, float]:
    """Fits log-odds Platt scaling parameters (a, b) minimizing regularized log-loss."""
    if len(probs) < 10 or len(set(outcomes)) < 2:
        return 1.0, 0.0

    logits = [math.log(_clip_prob(p) / (1.0 - _clip_prob(p))) for p in probs]
    a, b = 1.0, 0.0
    n = float(len(logits))

    for _ in range(epochs):
        grad_a = 0.0
        grad_b = 0.0
        for x, y in zip(logits, outcomes):
            z = max(-30.0, min(30.0, a * x + b))
            pred = 1.0 / (1.0 + math.exp(-z))
            err = pred - y
            grad_a += err * x
            grad_b += err
        grad_a = (grad_a / n) + l2 * (a - 1.0)
        grad_b = (grad_b / n) + l2 * b
        a -= lr * grad_a
        b -= lr * grad_b
        a = max(0.1, min(5.0, a))
        b = max(-3.0, min(3.0, b))
    return round(a, 4), round(b, 4)


def log_loss(probs: List[float], outcomes: List[int]) -> float:
    if not probs:
        return 0.6931
    total = 0.0
    for p, y in zip(probs, outcomes):
        pc = _clip_prob(p)
        total -= (y * math.log(pc) + (1 - y) * math.log(1.0 - pc))
    return total / len(probs)


def extract_calibration_samples(
    windows: Iterable[WindowData],
    sample_elapsed_secs: Tuple[float, ...] = (180.0, 210.0, 240.0, 260.0, 275.0),
) -> Tuple[List[CalibrationSample], List[float]]:
    """Extracts point-in-time Spot & 60s-TWAP model samples plus Binance-Chainlink gaps."""
    model = ProbabilityModel()
    samples: List[CalibrationSample] = []
    bn_cl_gaps: List[float] = []

    for win in windows:
        if not win.winner or win.strike_price_K <= 0:
            continue
        vol = RollingEWMAVol(short_span=30, long_span=180)
        target_idx = 0
        targets = sorted(sample_elapsed_secs)
        cl_price = win.strike_price_K
        bn_price = 0.0
        twap_sum = 0.0
        twap_count = 0
        last_twap_ts = 0.0

        for ev in win.events:
            ts = ev.timestamp_sec
            elapsed = ts - win.window_start
            if ev.event_type == "chainlink":
                p = float(ev.payload.get("price", 0.0))
                if p > 0:
                    cl_price = p
                    vol.update(p, ts)
                    if elapsed >= 240.0 and (ts - last_twap_ts) >= 0.5:
                        twap_sum += p
                        twap_count += 1
                        last_twap_ts = ts
                    if bn_price > 0:
                        bn_cl_gaps.append(bn_price - cl_price)
            elif ev.event_type == "binance":
                p = float(ev.payload.get("price", 0.0))
                if p > 0:
                    bn_price = p

            while target_idx < len(targets) and elapsed >= targets[target_idx]:
                t_sec = targets[target_idx]
                t_left = max(1.0, 300.0 - t_sec)
                sigma = vol.get_short_vol_per_sec()
                locked = (twap_sum / twap_count) if twap_count > 0 else None
                for side in ("Up", "Down"):
                    m_spot = model.compute_probability(cl_price, win.strike_price_K, t_left, sigma, side=side)
                    m_twap = model.compute_twap_probability(
                        cl_price, win.strike_price_K, t_left, sigma, side=side, locked_twap_price=locked
                    )
                    samples.append(CalibrationSample(
                        slug=win.slug,
                        elapsed_sec=t_sec,
                        side=side,
                        p_spot_raw=m_spot.p_raw,
                        p_twap_raw=m_twap.p_raw,
                        outcome=1 if win.winner == side else 0,
                    ))
                target_idx += 1

    return samples, bn_cl_gaps


def build_hypothesis_configs(platt_a: float = 1.0, platt_b: float = 0.0) -> List[Tuple[str, StrategyConfig]]:
    """Defines the benchmark + 4 Path-A candidate strategies evaluated out-of-sample."""
    base = StrategyConfig(stake_usd=5.0, latency_ms=400, taker_fee_rate=0.001, maker_fee_rate=0.0)
    return [
        (
            "A_benchmark_reversal_89_91",
            replace(
                base,
                strategy_name="reversal",
                initial_stake_usd=5.0,
                reversal_stake_usd=0.0,
                enable_reversals=False,
                initial_prob_min=0.89,
                initial_prob_max=0.91,
                price_ceiling=0.910,
                reversal_window_start_sec=180.0,
                initial_snipe_end_sec=210.0,
            ),
        ),
        (
            "B_twap_late_220_285",
            replace(
                base,
                strategy_name="edge",
                use_twap_model=True,
                platt_a=platt_a,
                platt_b=platt_b,
                entry_start_sec=220.0,
                entry_end_sec=285.0,
                price_min=0.85,
                price_max=0.96,
                min_edge=0.025,
                z_min=1.2,
                reject_adverse_price_drop=0.005,
            ),
        ),
        (
            "C_binance_lag_065_085",
            replace(
                base,
                strategy_name="edge",
                use_twap_model=True,
                prefer_binance_spot=True,
                platt_a=platt_a,
                platt_b=platt_b,
                entry_start_sec=120.0,
                entry_end_sec=275.0,
                price_min=0.65,
                price_max=0.85,
                min_edge=0.030,
                z_min=1.0,
                reject_adverse_price_drop=0.005,
            ),
        ),
        (
            "D_high_z_anchor_92_96",
            replace(
                base,
                strategy_name="edge",
                use_twap_model=True,
                platt_a=platt_a,
                platt_b=platt_b,
                entry_start_sec=220.0,
                entry_end_sec=275.0,
                price_min=0.92,
                price_max=0.96,
                min_edge=0.015,
                z_min=2.0,
                reject_adverse_price_drop=0.005,
            ),
        ),
        (
            "E_dynamic_maker_twap",
            replace(
                base,
                strategy_name="edge",
                order_style="maker",
                use_twap_model=True,
                prefer_binance_spot=True,
                platt_a=platt_a,
                platt_b=platt_b,
                entry_start_sec=200.0,
                entry_end_sec=280.0,
                price_min=0.65,
                price_max=0.94,
                min_edge=0.020,
                z_min=1.2,
            ),
        ),
    ]


def build_day2_sweep_configs(platt_a: float = 1.0, platt_b: float = 0.0) -> List[Tuple[str, StrategyConfig]]:
    """Day-2 sweep grid focused around winning late-TWAP edge + basis-adjusted Binance + re-quoting maker."""
    base = StrategyConfig(
        strategy_name="edge",
        stake_usd=5.0,
        latency_ms=400,
        taker_fee_rate=0.001,
        maker_fee_rate=0.0,
        use_twap_model=True,
        platt_a=platt_a,
        platt_b=platt_b,
        reject_adverse_price_drop=0.005,
    )
    return [
        (
            "A_bench_89_91",
            replace(
                base,
                strategy_name="reversal",
                initial_stake_usd=5.0,
                reversal_stake_usd=0.0,
                enable_reversals=False,
                initial_prob_min=0.89,
                initial_prob_max=0.91,
                price_ceiling=0.910,
                reversal_window_start_sec=180.0,
                initial_snipe_end_sec=210.0,
            ),
        ),
        ("B0_220_285_p85_96_e25_z12", replace(base, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.85, price_max=0.96, min_edge=0.025, z_min=1.2)),
        ("B1_210_285_p85_96_e25_z12", replace(base, entry_start_sec=210.0, entry_end_sec=285.0, price_min=0.85, price_max=0.96, min_edge=0.025, z_min=1.2)),
        ("B2_235_285_p85_96_e25_z12", replace(base, entry_start_sec=235.0, entry_end_sec=285.0, price_min=0.85, price_max=0.96, min_edge=0.025, z_min=1.2)),
        ("B3_240_290_p85_96_e20_z10", replace(base, entry_start_sec=240.0, entry_end_sec=290.0, price_min=0.85, price_max=0.96, min_edge=0.020, z_min=1.0)),
        ("B4_250_290_p85_96_e20_z10", replace(base, entry_start_sec=250.0, entry_end_sec=290.0, price_min=0.85, price_max=0.96, min_edge=0.020, z_min=1.0)),
        ("B5_220_285_p75_94_e30_z12", replace(base, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.75, price_max=0.94, min_edge=0.030, z_min=1.2)),
        ("B6_220_285_p78_95_e25_z12", replace(base, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.78, price_max=0.95, min_edge=0.025, z_min=1.2)),
        ("B7_220_285_p80_94_e30_z12", replace(base, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.80, price_max=0.94, min_edge=0.030, z_min=1.2)),
        ("B8_220_285_p85_94_e30_z12", replace(base, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.85, price_max=0.94, min_edge=0.030, z_min=1.2)),
        ("B9_220_285_p85_95_e30_z15", replace(base, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.85, price_max=0.95, min_edge=0.030, z_min=1.5)),
        ("B10_220_285_p85_96_e35_z12", replace(base, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.85, price_max=0.96, min_edge=0.035, z_min=1.2)),
        ("B11_220_285_p85_96_e40_z15", replace(base, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.85, price_max=0.96, min_edge=0.040, z_min=1.5)),
        ("B12_220_285_p80_95_e40_z14", replace(base, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.80, price_max=0.95, min_edge=0.040, z_min=1.4)),
        ("C1_bn_200_285_p75_94_e30", replace(base, prefer_binance_spot=True, entry_start_sec=200.0, entry_end_sec=285.0, price_min=0.75, price_max=0.94, min_edge=0.030, z_min=1.2)),
        ("C2_bn_220_285_p82_95_e30", replace(base, prefer_binance_spot=True, entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.82, price_max=0.95, min_edge=0.030, z_min=1.2)),
        ("E1_mkr_220_285_p80_94_e25", replace(base, order_style="maker", entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.80, price_max=0.94, min_edge=0.025, z_min=1.2)),
        ("E2_mkr_220_285_p75_94_e30", replace(base, order_style="maker", entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.75, price_max=0.94, min_edge=0.030, z_min=1.2)),
        ("E3_mkr_bn_210_285_p75_94", replace(base, order_style="maker", prefer_binance_spot=True, entry_start_sec=210.0, entry_end_sec=285.0, price_min=0.75, price_max=0.94, min_edge=0.030, z_min=1.2)),
    ]


def build_day3_frozen_configs(
    platt_a: float = 0.8727,
    platt_b: float = 0.0,
    use_5m_crypto_fee: bool = True,
) -> List[Tuple[str, StrategyConfig]]:
    """Frozen Day-2 winners + benchmark for strictly untouched Day-3 out-of-sample verification."""
    by_name = dict(build_day2_sweep_configs(platt_a=platt_a, platt_b=platt_b))
    frozen_names = [
        "A_bench_89_91",
        "B9_220_285_p85_95_e30_z15",
        "B11_220_285_p85_96_e40_z15",
        "B0_220_285_p85_96_e25_z12",
    ]
    return [(n, replace(by_name[n], use_5m_crypto_fee=use_5m_crypto_fee)) for n in frozen_names]


def evaluate_path_a(windows: List[WindowData], train_ratio: float = 0.70) -> Dict[str, Any]:
    """Runs empirical calibration + chronological train/test hypothesis evaluation from in-memory windows."""
    valid = [w for w in windows if w.winner and w.strike_price_K > 0]
    split_idx = max(1, int(len(valid) * train_ratio))
    train_wins = valid[:split_idx]
    test_wins = valid[split_idx:] if split_idx < len(valid) else []
    return _evaluate_streams(
        discovered_count=len(windows),
        valid_count=len(valid),
        train_iter=train_wins,
        test_iter=test_wins,
        train_count=len(train_wins),
        test_count=len(test_wins),
    )


def evaluate_path_a_from_loader(
    loader: WindowDataLoader,
    paths: List[Path],
    train_ratio: float = 0.70,
    config_builder: Any = build_hypothesis_configs,
    max_windows: Optional[int] = None,
    skip_windows: int = 0,
    platt_override: Optional[Tuple[float, float]] = None,
) -> Dict[str, Any]:
    """Memory-safe fast streaming evaluator: Pass 1 reads prices only, Pass 2 replays strategies in 1 shared pass."""
    valid_paths = loader.filter_valid_windows(paths)
    if skip_windows > 0:
        valid_paths = valid_paths[skip_windows:]
    if max_windows is not None and max_windows > 0:
        valid_paths = valid_paths[:max_windows]

    if not valid_paths:
        split_idx = 0
    elif train_ratio <= 0.0 and platt_override is not None:
        split_idx = 0
    else:
        split_idx = max(1, int(len(valid_paths) * train_ratio))
    tr_paths = valid_paths[:split_idx]
    te_paths = valid_paths[split_idx:] if split_idx < len(valid_paths) else []
    verbose = len(valid_paths) >= 10
    if verbose:
        print(
            f"[calibrate] Valid windows: {len(valid_paths)}/{len(paths)} "
            f"(train={len(tr_paths)}, test={len(te_paths)})",
            flush=True,
        )

    # Pass 1: fast price-only load (skips 100k+ market.jsonl lines/window)
    train_samples: List[CalibrationSample] = []
    train_gaps: List[float] = []
    if platt_override is None:
        for idx, p in enumerate(tr_paths, 1):
            w = loader.load_window(p, include_market=False)
            if w is not None and w.winner and w.strike_price_K > 0:
                s_list, g_list = extract_calibration_samples([w])
                train_samples.extend(s_list)
                train_gaps.extend(g_list)
            del w
            gc.collect()
            if verbose and (idx % 25 == 0 or idx == len(tr_paths)):
                print(f"[calibrate] Pass 1 (prices) {idx}/{len(tr_paths)}", flush=True)
        platt_a, platt_b = fit_platt_scaling([s.p_twap_raw for s in train_samples], [s.outcome for s in train_samples])
    else:
        platt_a, platt_b = platt_override
    cal_model = ProbabilityModel(platt_a=platt_a, platt_b=platt_b)

    hyps = config_builder(platt_a=platt_a, platt_b=platt_b)
    train_runs = [
        (BacktestEngine(PolybotConfig(strategy=scfg)), ReversalStrategy(scfg) if scfg.strategy_name == "reversal" else EdgeStrategy(scfg))
        for _, scfg in hyps
    ]
    test_runs = [
        (BacktestEngine(PolybotConfig(strategy=scfg)), ReversalStrategy(scfg) if scfg.strategy_name == "reversal" else EdgeStrategy(scfg))
        for _, scfg in hyps
    ]
    train_trades_map: List[List[Any]] = [[] for _ in hyps]
    test_trades_map: List[List[Any]] = [[] for _ in hyps]

    # Pass 2: load full window once, run all 5 strategies in a single shared event pass
    for idx, p in enumerate(tr_paths, 1):
        w = loader.load_window(p, include_market=True)
        if w is not None and w.winner and w.strike_price_K > 0:
            batch_res = BacktestEngine.run_batch_window(w, train_runs)
            for i, trs in enumerate(batch_res):
                train_trades_map[i].extend(trs)
        del w
        gc.collect()
        if verbose and (idx % 25 == 0 or idx == len(tr_paths)):
            print(f"[calibrate] Pass 2 (train replay) {idx}/{len(tr_paths)}", flush=True)

    test_samples: List[CalibrationSample] = []
    test_gaps: List[float] = []
    for idx, p in enumerate(te_paths, 1):
        w = loader.load_window(p, include_market=True)
        if w is not None and w.winner and w.strike_price_K > 0:
            s_list, g_list = extract_calibration_samples([w])
            test_samples.extend(s_list)
            test_gaps.extend(g_list)
            batch_res = BacktestEngine.run_batch_window(w, test_runs)
            for i, trs in enumerate(batch_res):
                test_trades_map[i].extend(trs)
        del w
        gc.collect()
        if verbose and (idx % 25 == 0 or idx == len(te_paths)):
            print(f"[calibrate] Pass 2 (test replay) {idx}/{len(te_paths)}", flush=True)

    return _finalize_evaluation_report(
        discovered_count=len(paths),
        valid_count=len(valid_paths),
        train_count=len(tr_paths),
        test_count=len(te_paths),
        train_samples=train_samples,
        test_samples=test_samples,
        all_gaps=train_gaps + test_gaps,
        platt_a=platt_a,
        platt_b=platt_b,
        cal_model=cal_model,
        hyps=hyps,
        train_trades_map=train_trades_map,
        test_trades_map=test_trades_map,
    )


def _finalize_evaluation_report(
    *,
    discovered_count: int,
    valid_count: int,
    train_count: int,
    test_count: int,
    train_samples: List[CalibrationSample],
    test_samples: List[CalibrationSample],
    all_gaps: List[float],
    platt_a: float,
    platt_b: float,
    cal_model: ProbabilityModel,
    hyps: List[Tuple[str, StrategyConfig]],
    train_trades_map: List[List[Any]],
    test_trades_map: List[List[Any]],
) -> Dict[str, Any]:
    test_spot_probs = [s.p_spot_raw for s in test_samples]
    test_twap_probs = [s.p_twap_raw for s in test_samples]
    test_cal_probs = [cal_model._calibrate(p) for p in test_twap_probs]
    test_outs = [s.outcome for s in test_samples]

    outcomes = [
        HypothesisOutcome(
            name=hyps[i][0],
            train_summary=BacktestReporter.compute_summary(train_trades_map[i]),
            test_summary=BacktestReporter.compute_summary(test_trades_map[i]),
        )
        for i in range(len(hyps))
    ]
    mean_gap = (sum(all_gaps) / len(all_gaps)) if all_gaps else 0.0
    return {
        "discovered_windows": discovered_count,
        "valid_windows": valid_count,
        "train_windows": train_count,
        "test_windows": test_count,
        "train_samples": len(train_samples),
        "test_samples": len(test_samples),
        "mean_binance_cl_gap_usd": round(mean_gap, 2),
        "platt_a": platt_a,
        "platt_b": platt_b,
        "oos_spot_brier": ProbabilityModel.calculate_brier_score(test_spot_probs, test_outs) if test_samples else None,
        "oos_twap_brier": ProbabilityModel.calculate_brier_score(test_twap_probs, test_outs) if test_samples else None,
        "oos_cal_brier": ProbabilityModel.calculate_brier_score(test_cal_probs, test_outs) if test_samples else None,
        "oos_spot_logloss": log_loss(test_spot_probs, test_outs) if test_samples else None,
        "oos_cal_logloss": log_loss(test_cal_probs, test_outs) if test_samples else None,
        "hypotheses": outcomes,
    }


def _evaluate_streams(
    *,
    discovered_count: int,
    valid_count: int,
    train_iter: Iterable[WindowData],
    test_iter: Iterable[WindowData],
    train_count: int,
    test_count: int,
) -> Dict[str, Any]:
    train_list = list(train_iter)
    test_list = list(test_iter)

    train_samples, train_gaps = extract_calibration_samples(train_list)
    test_samples, test_gaps = extract_calibration_samples(test_list)

    platt_a, platt_b = fit_platt_scaling([s.p_twap_raw for s in train_samples], [s.outcome for s in train_samples])
    cal_model = ProbabilityModel(platt_a=platt_a, platt_b=platt_b)

    hyps = build_hypothesis_configs(platt_a=platt_a, platt_b=platt_b)
    train_trades_map: List[List[Any]] = []
    test_trades_map: List[List[Any]] = []
    for _, scfg in hyps:
        cfg = PolybotConfig(strategy=scfg)
        s_tr = ReversalStrategy(scfg) if scfg.strategy_name == "reversal" else EdgeStrategy(scfg)
        train_trades_map.append(BacktestEngine(cfg).run(train_list, strategy=s_tr))
        s_te = ReversalStrategy(scfg) if scfg.strategy_name == "reversal" else EdgeStrategy(scfg)
        test_trades_map.append(BacktestEngine(cfg).run(test_list, strategy=s_te) if test_list else [])

    return _finalize_evaluation_report(
        discovered_count=discovered_count,
        valid_count=valid_count,
        train_count=train_count,
        test_count=test_count,
        train_samples=train_samples,
        test_samples=test_samples,
        all_gaps=train_gaps + test_gaps,
        platt_a=platt_a,
        platt_b=platt_b,
        cal_model=cal_model,
        hyps=hyps,
        train_trades_map=train_trades_map,
        test_trades_map=test_trades_map,
    )


def format_report(res: Dict[str, Any]) -> str:
    lines = [
        "================================================================================",
        "               PATH-A CALIBRATION & OUT-OF-SAMPLE EVALUATION",
        "================================================================================",
        f"Windows: discovered={res['discovered_windows']} valid={res['valid_windows']} "
        f"(train={res['train_windows']}, test={res['test_windows']})",
        f"Mean (Binance - Chainlink) basis: ${res['mean_binance_cl_gap_usd']:+.2f}",
        f"Platt calibration (fit on train): a={res['platt_a']:.4f}, b={res['platt_b']:.4f}",
    ]
    if res["oos_spot_brier"] is not None:
        lines.append(
            f"OOS Brier: Spot={res['oos_spot_brier']:.4f} | Raw TWAP={res['oos_twap_brier']:.4f} "
            f"| Calibrated TWAP={res['oos_cal_brier']:.4f}"
        )
        lines.append(
            f"OOS LogLoss: Spot={res['oos_spot_logloss']:.4f} | Calibrated TWAP={res['oos_cal_logloss']:.4f}"
        )
    lines.append("")
    lines.append(
        f"| {'Hypothesis':<28} | Tr N | Tr WR  | Tr ROI  | Te N | Te WR  | Te BE  | Te PnL   | Te ROI  |"
    )
    lines.append(f"|{'-' * 30}|{'-' * 6}|{'-' * 8}|{'-' * 9}|{'-' * 6}|{'-' * 8}|{'-' * 8}|{'-' * 10}|{'-' * 9}|")
    for h in res["hypotheses"]:
        tr, te = h.train_summary, h.test_summary
        tr_roi = (tr.net_pnl_usd / tr.total_cost_usd * 100.0) if tr.total_cost_usd > 0 else 0.0
        te_roi = (te.net_pnl_usd / te.total_cost_usd * 100.0) if te.total_cost_usd > 0 else 0.0
        lines.append(
            f"| {h.name:<28} | {tr.total_trades:>4} | {tr.win_rate:>5.1f}% | {tr_roi:>+6.2f}% "
            f"| {te.total_trades:>4} | {te.win_rate:>5.1f}% | {te.break_even_win_rate:>5.1f}% "
            f"| ${te.net_pnl_usd:>+7.2f} | {te_roi:>+6.2f}% |"
        )
    lines.append("================================================================================")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibrate ProbabilityModel and evaluate Path-A hypotheses")
    parser.add_argument("--data", type=str, default="data/raw", help="Path to raw recorded windows directory")
    parser.add_argument("--train-ratio", type=float, default=0.70, help="Chronological train split ratio")
    parser.add_argument("--mode", choices=["day1", "sweep", "frozen"], default="day1", help="Evaluation grid: day1, sweep, or frozen Day-3 gate")
    parser.add_argument("--skip-windows", type=int, default=0, help="Skip first N chronological valid windows (e.g. 249 for untouched Day-3 hold-out)")
    parser.add_argument("--max-windows", type=int, default=0, help="Optional cap on valid chronological windows (e.g. 249 to freeze Day-1 split)")
    parser.add_argument("--platt-a", type=float, default=None, help="Optional pre-fitted Platt scale a (skips Pass 1 if --platt-b is also set)")
    parser.add_argument("--platt-b", type=float, default=None, help="Optional pre-fitted Platt intercept b")
    args = parser.parse_args()

    loader = WindowDataLoader(args.data)
    paths = loader.discover_windows()
    builder_map = {
        "day1": build_hypothesis_configs,
        "sweep": build_day2_sweep_configs,
        "frozen": build_day3_frozen_configs,
    }
    builder = builder_map[args.mode]
    platt_override = (args.platt_a, args.platt_b) if (args.platt_a is not None and args.platt_b is not None) else None
    res = evaluate_path_a_from_loader(
        loader,
        paths,
        train_ratio=args.train_ratio,
        config_builder=builder,
        max_windows=(args.max_windows or None),
        skip_windows=args.skip_windows,
        platt_override=platt_override,
    )
    print(format_report(res))


if __name__ == "__main__":
    main()
