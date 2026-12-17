"""
Dependence-Aware Block-Bootstrap Monte Carlo Engine (`>= 10,000` Paths).

Supports:
- Contiguous chronological session-block resampling (preserves volatility & loss clustering)
- Vectorized NumPy CPU OR PyTorch CUDA GPU execution (`backend="auto"|"cpu"|"gpu"`)
- Exact `$20.00` & `$10.00` initial seed bankroll simulation with `$1.00` Polymarket min order
- Synthetic Stress Overlays (Cost Shock, 3-Loss Cold Streak, -2.5% Win-Rate Haircut)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from polybot.research.engine.sim_broker import SimPosition


@dataclass(frozen=True)
class SeedMonteCarloStats:
    seed_usd: float
    n_simulations: int
    horizon_trades: int
    median_terminal_equity_usd: float
    p05_terminal_equity_usd: float
    p25_terminal_equity_usd: float
    p75_terminal_equity_usd: float
    p95_terminal_equity_usd: float
    median_return_pct: float
    median_max_drawdown_pct: float
    p95_max_drawdown_pct: float
    p95_max_drawdown_usd: float
    ruin_prob_pct: float
    max_losing_streak_p95: int
    losing_day_freq_median_pct: float
    recovery_trades_p95: int


@dataclass(frozen=True)
class MonteCarloReport:
    config_id: str
    backend_used: str
    block_size_trades: int
    baseline_20: SeedMonteCarloStats
    baseline_10: SeedMonteCarloStats
    stress_cost_shock_20: SeedMonteCarloStats
    stress_cold_streak_20: SeedMonteCarloStats
    stress_wr_haircut_20: SeedMonteCarloStats
    mc_gate_passed: bool
    mc_rejection_reasons: Tuple[str, ...] = ()


def _partition_session_blocks(
    trades: Sequence[SimPosition],
    block_hours: float = 6.0,
) -> Tuple[np.ndarray, List[np.ndarray]]:
    """Group historical return ratios (`pnl / cost`) into contiguous session blocks."""
    if not trades:
        return np.zeros(0, dtype=np.float32), []

    sorted_tr = sorted(trades, key=lambda t: t.window_start)
    rois = np.array(
        [(t.pnl_usd / t.cost_usd) if t.cost_usd > 0 else 0.0 for t in sorted_tr],
        dtype=np.float32,
    )
    block_sec = max(3600.0, float(block_hours) * 3600.0)
    buckets: Dict[int, List[float]] = {}
    for t, r in zip(sorted_tr, rois):
        bid = int(t.window_start // block_sec)
        buckets.setdefault(bid, []).append(float(r))

    blocks = [np.asarray(v, dtype=np.float32) for _, v in sorted(buckets.items())]
    return rois, blocks


def _sample_block_bootstrap_matrix(
    rois: np.ndarray,
    blocks: Sequence[np.ndarray],
    n_simulations: int,
    horizon_trades: int,
    rng: np.random.Generator,
    block_len_override: Optional[int] = None,
) -> np.ndarray:
    """Build `[n_simulations, horizon_trades]` matrix of contiguous circular/session blocks."""
    n = len(rois)
    if n == 0 or horizon_trades <= 0:
        return np.zeros((n_simulations, max(1, horizon_trades)), dtype=np.float32)

    b_len = block_len_override or max(3, min(16, int(round(np.mean([len(b) for b in blocks]))) if blocks else 4))
    n_blocks_needed = int(math.ceil(horizon_trades / b_len))
    starts = rng.integers(0, n, size=(n_simulations, n_blocks_needed), dtype=np.int32)
    offsets = np.arange(b_len, dtype=np.int32)[None, None, :]
    idx = (starts[:, :, None] + offsets) % n
    flat_idx = idx.reshape(n_simulations, n_blocks_needed * b_len)[:, :horizon_trades]
    return rois[flat_idx]


def _simulate_chunk_vectors(
    ret_matrix: np.ndarray,
    seed_usd: float,
    risk_fraction: float = 0.10,
    min_order_usd: float = 1.00,
    max_stake_usd: float = 25.00,
    ruin_floor_ratio: float = 0.50,
    prepend_cold_losses: int = 0,
    backend: str = "cpu",
    sub_initial_base_bet: bool = False,
    base_stake_usd: float = 1.00,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Run vectorized simulation for a single batch of `n_sim` paths and return raw 1D metric vectors."""
    n_sim, t_steps = ret_matrix.shape
    ruin_threshold = min(5.0, seed_usd * ruin_floor_ratio)

    use_gpu = False
    if backend in ("gpu", "auto"):
        try:
            import torch  # type: ignore

            if torch.cuda.is_available() and backend in ("gpu", "auto"):
                use_gpu = True
        except ImportError:
            use_gpu = False

    if prepend_cold_losses > 0:
        cold = np.full((n_sim, prepend_cold_losses), -1.0, dtype=np.float32)
        ret_matrix = np.concatenate([cold, ret_matrix], axis=1)
        t_steps = ret_matrix.shape[1]

    if use_gpu:
        import torch  # type: ignore

        dev = torch.device("cuda")
        rmat = torch.tensor(ret_matrix, dtype=torch.float32, device=dev)
        eq = torch.full((n_sim,), seed_usd, dtype=torch.float32, device=dev)
        peak = eq.clone()
        max_dd_pct = torch.zeros(n_sim, dtype=torch.float32, device=dev)
        max_dd_usd = torch.zeros(n_sim, dtype=torch.float32, device=dev)
        cur_streak = torch.zeros(n_sim, dtype=torch.int32, device=dev)
        max_streak = torch.zeros(n_sim, dtype=torch.int32, device=dev)
        cur_uw = torch.zeros(n_sim, dtype=torch.int32, device=dev)
        max_uw = torch.zeros(n_sim, dtype=torch.int32, device=dev)
        ruined = torch.zeros(n_sim, dtype=torch.bool, device=dev)

        for step in range(t_steps):
            alive = (~ruined) & (eq >= min_order_usd)
            raw_stake = torch.clamp(eq * risk_fraction, min=min_order_usd, max=max_stake_usd)
            if sub_initial_base_bet:
                raw_stake = torch.where(eq < seed_usd, torch.full_like(eq, base_stake_usd), raw_stake)
            stake = torch.where(alive, torch.minimum(raw_stake, eq), torch.zeros_like(eq))
            pnl = stake * rmat[:, step]
            eq = torch.clamp(eq + pnl, min=0.0)
            ruined = ruined | (eq < ruin_threshold) | (eq < min_order_usd)

            is_loss = pnl < 0
            cur_streak = torch.where(is_loss, cur_streak + 1, torch.zeros_like(cur_streak))
            max_streak = torch.maximum(max_streak, cur_streak)

            new_peak = eq > peak
            peak = torch.maximum(peak, eq)
            dd_u = peak - eq
            dd_p = torch.where(peak > 0, (dd_u / peak) * 100.0, torch.zeros_like(dd_u))
            max_dd_usd = torch.maximum(max_dd_usd, dd_u)
            max_dd_pct = torch.maximum(max_dd_pct, dd_p)

            cur_uw = torch.where(new_peak, torch.zeros_like(cur_uw), cur_uw + 1)
            max_uw = torch.maximum(max_uw, cur_uw)

        eq_np = eq.cpu().numpy().astype(np.float64)
        dd_pct_np = max_dd_pct.cpu().numpy().astype(np.float64)
        dd_usd_np = max_dd_usd.cpu().numpy().astype(np.float64)
        streak_np = max_streak.cpu().numpy().astype(np.int32)
        rec_np = max_uw.cpu().numpy().astype(np.int32)
        ruin_np = ruined.cpu().numpy().astype(bool)
        rmat_np = ret_matrix
    else:
        eq_np = np.full(n_sim, seed_usd, dtype=np.float64)
        peak_np = eq_np.copy()
        dd_pct_np = np.zeros(n_sim, dtype=np.float64)
        dd_usd_np = np.zeros(n_sim, dtype=np.float64)
        cur_streak = np.zeros(n_sim, dtype=np.int32)
        streak_np = np.zeros(n_sim, dtype=np.int32)
        cur_uw = np.zeros(n_sim, dtype=np.int32)
        rec_np = np.zeros(n_sim, dtype=np.int32)
        ruin_np = np.zeros(n_sim, dtype=bool)
        rmat_np = ret_matrix

        for step in range(t_steps):
            alive = (~ruin_np) & (eq_np >= min_order_usd)
            raw_stake = np.clip(eq_np * risk_fraction, min_order_usd, max_stake_usd)
            if sub_initial_base_bet:
                raw_stake = np.where(eq_np < seed_usd, base_stake_usd, raw_stake)
            stake = np.where(alive, np.minimum(raw_stake, eq_np), 0.0)
            pnl = stake * rmat_np[:, step]
            eq_np = np.maximum(0.0, eq_np + pnl)
            ruin_np = ruin_np | (eq_np < ruin_threshold) | (eq_np < min_order_usd)

            is_loss = pnl < 0
            cur_streak = np.where(is_loss, cur_streak + 1, 0)
            streak_np = np.maximum(streak_np, cur_streak)

            new_peak = eq_np > peak_np
            peak_np = np.maximum(peak_np, eq_np)
            dd_u = peak_np - eq_np
            dd_p = np.where(peak_np > 0, (dd_u / peak_np) * 100.0, 0.0)
            dd_usd_np = np.maximum(dd_usd_np, dd_u)
            dd_pct_np = np.maximum(dd_pct_np, dd_p)

            cur_uw = np.where(new_peak, 0, cur_uw + 1)
            rec_np = np.maximum(rec_np, cur_uw)

    day_chunk = max(4, min(12, t_steps))
    n_day_chunks = max(1, t_steps // day_chunk)
    day_slice = rmat_np[:, : n_day_chunks * day_chunk].reshape(n_sim, n_day_chunks, day_chunk)
    day_sums = day_slice.sum(axis=2)
    red_freq = (day_sums < 0).mean(axis=1) * 100.0
    return eq_np, dd_pct_np, dd_usd_np, streak_np, rec_np, ruin_np, red_freq


def _summarize_mc_vectors(
    seed_usd: float,
    horizon_trades: int,
    eq_np: np.ndarray,
    dd_pct_np: np.ndarray,
    dd_usd_np: np.ndarray,
    streak_np: np.ndarray,
    rec_np: np.ndarray,
    ruin_np: np.ndarray,
    red_freq: np.ndarray,
) -> SeedMonteCarloStats:
    p05, p25, p50, p75, p95 = np.percentile(eq_np, [5.0, 25.0, 50.0, 75.0, 95.0])
    med_ret_pct = ((p50 - seed_usd) / seed_usd) * 100.0
    return SeedMonteCarloStats(
        seed_usd=round(seed_usd, 2),
        n_simulations=int(len(eq_np)),
        horizon_trades=int(horizon_trades),
        median_terminal_equity_usd=round(float(p50), 2),
        p05_terminal_equity_usd=round(float(p05), 2),
        p25_terminal_equity_usd=round(float(p25), 2),
        p75_terminal_equity_usd=round(float(p75), 2),
        p95_terminal_equity_usd=round(float(p95), 2),
        median_return_pct=round(float(med_ret_pct), 2),
        median_max_drawdown_pct=round(float(np.median(dd_pct_np)), 2),
        p95_max_drawdown_pct=round(float(np.percentile(dd_pct_np, 95.0)), 2),
        p95_max_drawdown_usd=round(float(np.percentile(dd_usd_np, 95.0)), 2),
        ruin_prob_pct=round(float(ruin_np.mean() * 100.0), 3),
        max_losing_streak_p95=int(np.percentile(streak_np, 95.0)),
        losing_day_freq_median_pct=round(float(np.median(red_freq)), 2),
        recovery_trades_p95=int(np.percentile(rec_np, 95.0)),
    )


def _simulate_equity_matrix(
    ret_matrix: np.ndarray,
    seed_usd: float,
    risk_fraction: float = 0.10,
    min_order_usd: float = 1.00,
    max_stake_usd: float = 25.00,
    ruin_floor_ratio: float = 0.50,
    prepend_cold_losses: int = 0,
    backend: str = "cpu",
) -> SeedMonteCarloStats:
    """Simulate sequential equity trajectories across a single return matrix."""
    vecs = _simulate_chunk_vectors(
        ret_matrix,
        seed_usd=seed_usd,
        risk_fraction=risk_fraction,
        min_order_usd=min_order_usd,
        max_stake_usd=max_stake_usd,
        ruin_floor_ratio=ruin_floor_ratio,
        prepend_cold_losses=prepend_cold_losses,
        backend=backend,
    )
    return _summarize_mc_vectors(seed_usd, ret_matrix.shape[1] + prepend_cold_losses, *vecs)


def run_monte_carlo_stress(
    config_id: str,
    trades: Sequence[SimPosition],
    n_simulations: int = 10_000,
    horizon_trades: Optional[int] = None,
    block_hours: float = 6.0,
    risk_fraction: float = 0.10,
    rng_seed: int = 20261213,
    backend: str = "auto",
    chunk_size: int = 1000,
    sub_initial_base_bet: bool = False,
    base_stake_usd: float = 1.00,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> MonteCarloReport:
    """
    Execute >= 10,000 dependence-aware block-bootstrap Monte Carlo simulations in streaming
    chunks (`chunk_size=1000`, <50 MB peak RAM) at `$20` & `$10` seeds plus stress scenarios.
    """
    rois, blocks = _partition_session_blocks(trades, block_hours=block_hours)
    h_trades = horizon_trades or max(len(trades), 120)
    b_len = max(3, min(16, int(round(np.mean([len(b) for b in blocks]))) if blocks else 4))
    c_size = max(1, min(int(chunk_size), int(n_simulations)))

    resolved_backend = "cpu"
    if backend in ("gpu", "auto"):
        try:
            import torch  # type: ignore

            if torch.cuda.is_available():
                resolved_backend = "gpu"
        except ImportError:
            pass

    rng = np.random.default_rng(rng_seed)
    acc: Dict[str, List[Tuple[np.ndarray, ...]]] = {
        "b20": [],
        "b10": [],
        "s_cost": [],
        "s_cold": [],
        "s_wr": [],
    }

    done = 0
    while done < n_simulations:
        cur_n = min(c_size, n_simulations - done)
        done += cur_n
        base_chunk = _sample_block_bootstrap_matrix(rois, blocks, cur_n, h_trades, rng, block_len_override=b_len)

        acc["b20"].append(
            _simulate_chunk_vectors(
                base_chunk,
                seed_usd=20.0,
                risk_fraction=risk_fraction,
                backend=resolved_backend,
                sub_initial_base_bet=sub_initial_base_bet,
                base_stake_usd=base_stake_usd,
            )
        )
        acc["b10"].append(
            _simulate_chunk_vectors(
                base_chunk,
                seed_usd=10.0,
                risk_fraction=risk_fraction,
                backend=resolved_backend,
                sub_initial_base_bet=sub_initial_base_bet,
                base_stake_usd=base_stake_usd,
            )
        )

        cost_shock_chunk = np.maximum(-1.0, base_chunk - 0.015)
        acc["s_cost"].append(
            _simulate_chunk_vectors(
                cost_shock_chunk,
                seed_usd=20.0,
                risk_fraction=risk_fraction,
                backend=resolved_backend,
                sub_initial_base_bet=sub_initial_base_bet,
                base_stake_usd=base_stake_usd,
            )
        )
        del cost_shock_chunk

        acc["s_cold"].append(
            _simulate_chunk_vectors(
                base_chunk,
                seed_usd=20.0,
                risk_fraction=risk_fraction,
                prepend_cold_losses=3,
                backend=resolved_backend,
                sub_initial_base_bet=sub_initial_base_bet,
                base_stake_usd=base_stake_usd,
            )
        )

        haircut_mask = (base_chunk > 0.0) & (rng.random(base_chunk.shape) < 0.025)
        haircut_chunk = np.where(haircut_mask, np.float32(-1.0), base_chunk)
        acc["s_wr"].append(
            _simulate_chunk_vectors(
                haircut_chunk,
                seed_usd=20.0,
                risk_fraction=risk_fraction,
                backend=resolved_backend,
                sub_initial_base_bet=sub_initial_base_bet,
                base_stake_usd=base_stake_usd,
            )
        )
        del haircut_mask, haircut_chunk, base_chunk
        if progress_callback is not None:
            progress_callback(done, n_simulations)

    def _merge(key: str, seed_usd: float, hz: int) -> SeedMonteCarloStats:
        parts = acc[key]
        merged = tuple(np.concatenate([p[idx] for p in parts]) for idx in range(7))
        return _summarize_mc_vectors(seed_usd, hz, *merged)

    b20 = _merge("b20", 20.0, h_trades)
    b10 = _merge("b10", 10.0, h_trades)
    s_cost = _merge("s_cost", 20.0, h_trades)
    s_cold = _merge("s_cold", 20.0, h_trades + 3)
    s_wr = _merge("s_wr", 20.0, h_trades)

    # Section 13.2 Mandatory Tail-Risk Hard Rejection Gate (at $20 seed)
    mc_reasons: List[str] = []
    if b20.p05_terminal_equity_usd < 14.0:
        mc_reasons.append(f"MC 5th-pct terminal equity ${b20.p05_terminal_equity_usd:.2f} < $14.00 (0.70x $20 seed)")
    if b20.p95_max_drawdown_pct > 35.0:
        mc_reasons.append(f"MC 95th-pct Max DD {b20.p95_max_drawdown_pct:.1f}% > 35.0%")
    if b20.ruin_prob_pct > 1.0:
        mc_reasons.append(f"MC ruin probability {b20.ruin_prob_pct:.2f}% > 1.0%")

    return MonteCarloReport(
        config_id=config_id,
        backend_used=resolved_backend,
        block_size_trades=b_len,
        baseline_20=b20,
        baseline_10=b10,
        stress_cost_shock_20=s_cost,
        stress_cold_streak_20=s_cold,
        stress_wr_haircut_20=s_wr,
        mc_gate_passed=(len(mc_reasons) == 0),
        mc_rejection_reasons=tuple(mc_reasons),
    )
