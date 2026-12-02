"""
Empirical calibration and Path-A out-of-sample evaluation tool for PolyBolt + Binance + CLOB archives.
Usage:
    python -m polybot.backtest.calibrate --data data/raw
"""
from __future__ import annotations

import argparse
import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
    windows: List[WindowData],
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


def evaluate_path_a(windows: List[WindowData], train_ratio: float = 0.70) -> Dict[str, Any]:
    """Runs empirical calibration + chronological train/test hypothesis evaluation."""
    valid = [w for w in windows if w.winner and w.strike_price_K > 0]
    split_idx = max(1, int(len(valid) * train_ratio))
    train_wins = valid[:split_idx]
    test_wins = valid[split_idx:] if split_idx < len(valid) else []

    train_samples, train_gaps = extract_calibration_samples(train_wins)
    test_samples, test_gaps = extract_calibration_samples(test_wins)

    twap_probs = [s.p_twap_raw for s in train_samples]
    twap_outs = [s.outcome for s in train_samples]
    platt_a, platt_b = fit_platt_scaling(twap_probs, twap_outs)
    cal_model = ProbabilityModel(platt_a=platt_a, platt_b=platt_b)

    test_spot_probs = [s.p_spot_raw for s in test_samples]
    test_twap_probs = [s.p_twap_raw for s in test_samples]
    test_cal_probs = [cal_model._calibrate(p) for p in test_twap_probs]
    test_outs = [s.outcome for s in test_samples]

    outcomes: List[HypothesisOutcome] = []
    for name, scfg in build_hypothesis_configs(platt_a=platt_a, platt_b=platt_b):
        cfg = PolybotConfig(strategy=scfg)
        strat_tr = ReversalStrategy(scfg) if scfg.strategy_name == "reversal" else EdgeStrategy(scfg)
        tr_trades = BacktestEngine(cfg).run(train_wins, strategy=strat_tr)
        tr_sum = BacktestReporter.compute_summary(tr_trades)

        strat_te = ReversalStrategy(scfg) if scfg.strategy_name == "reversal" else EdgeStrategy(scfg)
        te_trades = BacktestEngine(cfg).run(test_wins, strategy=strat_te) if test_wins else []
        te_sum = BacktestReporter.compute_summary(te_trades)
        outcomes.append(HypothesisOutcome(name=name, train_summary=tr_sum, test_summary=te_sum))

    all_gaps = train_gaps + test_gaps
    mean_gap = (sum(all_gaps) / len(all_gaps)) if all_gaps else 0.0

    return {
        "discovered_windows": len(windows),
        "valid_windows": len(valid),
        "train_windows": len(train_wins),
        "test_windows": len(test_wins),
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
    args = parser.parse_args()

    loader = WindowDataLoader(args.data)
    paths = loader.discover_windows()
    windows = [w for w in (loader.load_window(p) for p in paths) if w is not None]
    res = evaluate_path_a(windows, train_ratio=args.train_ratio)
    print(format_report(res))


if __name__ == "__main__":
    main()
