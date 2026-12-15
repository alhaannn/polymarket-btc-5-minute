"""
Chronological Walk-Forward & Held-Out Out-of-Sample Validation (`oos_validator.py`).

Enforces strict monotonic `window_start` ordering, zero leakage across Train/Val/OOS
boundaries, Two-Tier maturity rules (Interim Discovery vs Final Promotion >=14d),
Wilson score win-rate confidence intervals, and Deflated Sharpe Ratio tracking.
"""
from __future__ import annotations

import datetime
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from polybot.backtest.report import BacktestReporter
from polybot.research.composer import ResearchConfiguration
from polybot.research.engine.session_runner import SessionRunner, SimulationReport
from polybot.research.engine.sim_broker import SimPosition
from polybot.research.features.precompute import PrecomputedWindowPanel
from polybot.research.ingestion.archive_reader import ParsedWindowStream
from polybot.research.search.generators import compute_deflated_sharpe_ratio


@dataclass(frozen=True)
class ChronologicalSplit:
    train_windows: Tuple[ParsedWindowStream, ...]
    val_windows: Tuple[ParsedWindowStream, ...]
    oos_windows: Tuple[ParsedWindowStream, ...]
    dev_end_window_start: int
    oos_start_window_start: int
    total_days_span: float


@dataclass(frozen=True)
class PartitionMetrics:
    trades: int
    wins: int
    losses: int
    win_rate_pct: float
    be_win_rate_pct: float
    wilson_ci_lower_pct: float
    wilson_ci_upper_pct: float
    net_pnl_usd: float
    total_cost_usd: float
    roi_pct: float
    profit_factor: float
    expectancy_usd: float
    daily_sharpe: float
    sortino_ratio: float
    calmar_ratio: float
    max_drawdown_usd: float
    max_drawdown_pct: float
    green_days: int
    red_days: int
    green_day_pct: float
    avg_slippage_cents: float


@dataclass(frozen=True)
class OOSValidationReport:
    config_id: str
    maturity_tier: str  # "FINAL_PROMOTION_CERTIFIED" | "INTERIM_DISCOVERY_PASS" | "REJECTED_OOS_GATE"
    passed: bool
    rejection_reasons: Tuple[str, ...]
    total_days_span: float
    dev_metrics: PartitionMetrics
    oos_metrics: PartitionMetrics
    oos_retention_ratio: float
    deflated_sharpe_ratio: float
    fill_failure_rate: float
    has_estimated_maker_fills: bool
    regime_metrics: Dict[str, float] = field(default_factory=dict)


def split_chronological(
    windows: Sequence[ParsedWindowStream],
    train_ratio: float = 0.45,
    val_ratio: float = 0.25,
) -> ChronologicalSplit:
    """
    Strictly split valid chronological windows into contiguous Train / Val / Held-Out OOS
    slices without shuffling or overlap.
    """
    ordered = sorted(
        (w for w in windows if w.manifest.winner in ("Up", "Down") and w.manifest.strike_price_k > 0 and w.manifest.rows_emitted > 0),
        key=lambda w: w.manifest.window_start,
    )
    if len(ordered) < 3:
        raise ValueError(f"Need at least 3 valid settled windows for Train/Val/OOS split, got {len(ordered)}")

    n = len(ordered)
    n_train = max(1, int(round(n * train_ratio)))
    n_val = max(1, int(round(n * val_ratio)))
    if n_train + n_val >= n:
        n_train = max(1, n - 2)
        n_val = 1

    train = tuple(ordered[:n_train])
    val = tuple(ordered[n_train : n_train + n_val])
    oos = tuple(ordered[n_train + n_val :])

    assert train[-1].manifest.window_start < val[0].manifest.window_start
    assert val[-1].manifest.window_start < oos[0].manifest.window_start

    span_sec = ordered[-1].manifest.window_end - ordered[0].manifest.window_start
    days_span = max(span_sec / 86400.0, 0.0)
    return ChronologicalSplit(
        train_windows=train,
        val_windows=val,
        oos_windows=oos,
        dev_end_window_start=val[-1].manifest.window_start,
        oos_start_window_start=oos[0].manifest.window_start,
        total_days_span=round(days_span, 3),
    )


def _compute_partition_metrics(
    trades: Sequence[SimPosition],
    starting_equity_usd: float,
) -> PartitionMetrics:
    n = len(trades)
    if n == 0:
        return PartitionMetrics(
            0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0.0, 0.0
        )

    wins = sum(1 for t in trades if t.pnl_usd > 0)
    losses = n - wins
    wr = wins / n * 100.0
    total_cost = sum(t.cost_usd for t in trades)
    total_fees = sum(t.entry_fee_usd + t.exit_fee_usd for t in trades)
    net_pnl = sum(t.pnl_usd for t in trades)
    avg_entry = sum(t.entry_price for t in trades) / n
    avg_fee_pct = (total_fees / total_cost) if total_cost > 0 else 0.0
    be_wr = avg_entry * (1.0 + avg_fee_pct) * 100.0

    ci_lo, ci_hi = BacktestReporter._wilson_score_interval(wins, n, confidence=0.95)
    gp = sum(t.pnl_usd for t in trades if t.pnl_usd > 0)
    gl = abs(sum(t.pnl_usd for t in trades if t.pnl_usd < 0))
    pf = (gp / gl) if gl > 1e-9 else (99.0 if gp > 0 else 0.0)

    eq = starting_equity_usd
    peak = eq
    max_dd_u = 0.0
    max_dd_p = 0.0
    day_map: Dict[str, float] = {}
    for t in trades:
        eq += t.pnl_usd
        peak = max(peak, eq)
        dd_u = peak - eq
        dd_p = (dd_u / peak * 100.0) if peak > 0 else 0.0
        max_dd_u = max(max_dd_u, dd_u)
        max_dd_p = max(max_dd_p, dd_p)
        d = datetime.datetime.fromtimestamp(t.window_start, tz=datetime.timezone.utc).date().isoformat()
        day_map[d] = day_map.get(d, 0.0) + t.pnl_usd

    daily_vals = np.asarray(list(day_map.values()), dtype=np.float64)
    if len(daily_vals) >= 2:
        mu_d = float(np.mean(daily_vals))
        std_d = float(np.std(daily_vals, ddof=1))
        sharpe = (mu_d / std_d) * math.sqrt(365.0) if std_d > 1e-9 else (10.0 if mu_d > 0 else 0.0)
        down_vals = daily_vals[daily_vals < 0]
        down_std = float(np.std(down_vals, ddof=1)) if len(down_vals) >= 2 else (abs(float(down_vals[0])) if len(down_vals) == 1 else 1e-9)
        sortino = (mu_d / max(down_std, 1e-9)) * math.sqrt(365.0) if mu_d > 0 else 0.0
    elif len(daily_vals) == 1:
        sharpe = 2.0 if daily_vals[0] > 0 else -2.0
        sortino = sharpe
    else:
        sharpe = sortino = 0.0

    calmar = (net_pnl / max_dd_u) if max_dd_u > 1e-9 else (99.0 if net_pnl > 0 else 0.0)
    green_days = sum(1 for v in day_map.values() if v > 0)
    red_days = sum(1 for v in day_map.values() if v < 0)
    g_pct = (green_days / len(day_map) * 100.0) if day_map else 0.0
    avg_slip = sum(t.slippage_cents for t in trades) / n

    return PartitionMetrics(
        trades=n,
        wins=wins,
        losses=losses,
        win_rate_pct=round(wr, 2),
        be_win_rate_pct=round(be_wr, 2),
        wilson_ci_lower_pct=round(ci_lo * 100.0, 2),
        wilson_ci_upper_pct=round(ci_hi * 100.0, 2),
        net_pnl_usd=round(net_pnl, 4),
        total_cost_usd=round(total_cost, 4),
        roi_pct=round((net_pnl / total_cost * 100.0) if total_cost > 0 else 0.0, 2),
        profit_factor=round(pf, 3),
        expectancy_usd=round(net_pnl / n, 4),
        daily_sharpe=round(sharpe, 3),
        sortino_ratio=round(sortino, 3),
        calmar_ratio=round(calmar, 3),
        max_drawdown_usd=round(max_dd_u, 4),
        max_drawdown_pct=round(max_dd_p, 2),
        green_days=green_days,
        red_days=red_days,
        green_day_pct=round(g_pct, 2),
        avg_slippage_cents=round(avg_slip, 4),
    )


def evaluate_oos_validation(
    config: ResearchConfiguration,
    split: ChronologicalSplit,
    initial_equity_usd: float = 20.0,
    flat_benchmark_stake_usd: Optional[float] = None,
    n_trials: int = 1,
    allow_partial_fills: bool = False,
    min_days_for_final_tier: float = 14.0,
    precomputed_panels: Optional[Sequence[PrecomputedWindowPanel]] = None,
    full_report: Optional[SimulationReport] = None,
    base_stake_usd: float = 1.00,
    sub_initial_base_bet: bool = False,
) -> OOSValidationReport:
    """
    Execute causal end-to-end replay across `[train + val + oos]`, then score strict
    Two-Tier Out-of-Sample gates (`INTERIM_DISCOVERY_PASS` vs `FINAL_PROMOTION_CERTIFIED`).
    """
    if full_report is None:
        all_windows = split.train_windows + split.val_windows + split.oos_windows
        runner = SessionRunner(
            config=config,
            initial_equity_usd=initial_equity_usd,
            flat_benchmark_stake_usd=flat_benchmark_stake_usd,
            allow_partial_fills=allow_partial_fills,
            base_stake_usd=base_stake_usd,
            sub_initial_base_bet=sub_initial_base_bet,
        )
        full_report = runner.run(all_windows, precomputed_panels=precomputed_panels)

    dev_trades = [t for t in full_report.trades if t.window_start < split.oos_start_window_start]
    oos_trades = [t for t in full_report.trades if t.window_start >= split.oos_start_window_start]

    dev_m = _compute_partition_metrics(dev_trades, initial_equity_usd)
    oos_start_eq = initial_equity_usd + sum(t.pnl_usd for t in dev_trades)
    oos_m = _compute_partition_metrics(oos_trades, max(1.0, oos_start_eq))

    retention = (
        (oos_m.expectancy_usd / dev_m.expectancy_usd)
        if dev_m.expectancy_usd > 1e-6
        else (1.0 if oos_m.expectancy_usd > 0 else 0.0)
    )
    total_attempts = full_report.total_trades + full_report.fill_rejection_count
    fill_fail_rate = (full_report.fill_rejection_count / total_attempts) if total_attempts > 0 else 0.0
    maker_est = any(t.fill_caveat == "MAKER_QUEUE_ESTIMATED" for t in full_report.trades)

    dsr = compute_deflated_sharpe_ratio(
        observed_sharpe=oos_m.daily_sharpe,
        n_obs=max(len({datetime.datetime.fromtimestamp(t.window_start, tz=datetime.timezone.utc).date() for t in oos_trades}), 2),
        n_trials=n_trials,
    )

    # Regime consistency breakdown across Asia (0-8 UTC), London (8-16 UTC), US/NY (16-24 UTC)
    regime_pnl: Dict[str, float] = {"session_asia_pnl": 0.0, "session_london_pnl": 0.0, "session_ny_pnl": 0.0}
    for t in full_report.trades:
        hr = (t.window_start // 3600) % 24
        if hr < 8:
            regime_pnl["session_asia_pnl"] += t.pnl_usd
        elif hr < 16:
            regime_pnl["session_london_pnl"] += t.pnl_usd
        else:
            regime_pnl["session_ny_pnl"] += t.pnl_usd

    reasons: List[str] = []
    if oos_m.net_pnl_usd <= 0.0:
        reasons.append(f"OOS net PnL <= 0 (${oos_m.net_pnl_usd:.2f})")
    if oos_m.profit_factor < 1.05:
        reasons.append(f"OOS Profit Factor {oos_m.profit_factor:.2f} < 1.05")
    if dev_m.expectancy_usd > 0 and retention < 0.35:
        reasons.append(f"OOS expectancy retention {retention:.2f} < 0.35 collapse guard")
    if fill_fail_rate > 0.20:
        reasons.append(f"Execution fill rejection rate {fill_fail_rate * 100:.1f}% > 20%")

    combined_trades = dev_m.trades + oos_m.trades
    is_final_horizon = split.total_days_span >= min_days_for_final_tier
    if is_final_horizon:
        if oos_m.trades < 50 or combined_trades < 150:
            reasons.append(f"Final Tier sample too small (OOS={oos_m.trades}<50 or Total={combined_trades}<150)")
        tier = "FINAL_PROMOTION_CERTIFIED" if not reasons else "REJECTED_OOS_GATE"
    else:
        if oos_m.trades < 20 or combined_trades < 60:
            reasons.append(f"Interim Tier sample too small (OOS={oos_m.trades}<20 or Total={combined_trades}<60)")
        tier = "INTERIM_DISCOVERY_PASS" if not reasons else "REJECTED_OOS_GATE"

    return OOSValidationReport(
        config_id=config.config_id,
        maturity_tier=tier,
        passed=(tier in ("FINAL_PROMOTION_CERTIFIED", "INTERIM_DISCOVERY_PASS")),
        rejection_reasons=tuple(reasons),
        total_days_span=split.total_days_span,
        dev_metrics=dev_m,
        oos_metrics=oos_m,
        oos_retention_ratio=round(retention, 3),
        deflated_sharpe_ratio=round(dsr, 4),
        fill_failure_rate=round(fill_fail_rate, 4),
        has_estimated_maker_fills=maker_est,
        regime_metrics={k: round(v, 4) for k, v in regime_pnl.items()},
    )
