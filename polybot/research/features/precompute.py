"""
Precomputed Within-Window Causal Feature Panels (`precompute.py`).

Decouples pure within-window point-in-time feature computation (`CausalFeaturePipeline`
+ cross-window `RollingEWMAVol` / `FeedHealthTracker` warmth) from per-configuration
trading state (`SessionContext` equity, risk brakes, compounding, online weights).

Calling `precompute_window_feature_panels(windows)` once per dataset load allows
evaluating hundreds of `(Model, Rules, Compounding)` candidate configurations across
multiple CPU workers with exact bit-for-bit parity against uncached `SessionRunner`.
"""
from __future__ import annotations

import concurrent.futures
import math
import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from polybot.research.features.pipeline import CausalFeaturePipeline, FeatureSnapshot
from polybot.research.features.replay_stream import _extract_l2_pairs
from polybot.research.features.session import SessionContext
from polybot.research.ingestion.archive_reader import ParsedWindowStream, WindowManifestRecord


@dataclass(frozen=True)
class PrecomputedWindowPanel:
    """Immutable precomputed causal snapshot stream for one settled 5-minute window."""

    manifest: WindowManifestRecord
    snapshots: Tuple[FeatureSnapshot, ...]
    avg_spread: float
    last_vol_15s: float
    default_stake_for_depth_usd: float = 2.0


def _sorted_l2_pairs(
    cols: Dict[str, np.ndarray], row_idx: int, side_prefix: str
) -> Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]:
    bids, asks = _extract_l2_pairs(cols, row_idx, side_prefix)
    if len(bids) > 1:
        bids.sort(key=lambda x: x[0], reverse=True)
    if len(asks) > 1:
        asks.sort(key=lambda x: x[0])
    return bids, asks


def _compute_panels_chunk(
    eligible_windows: Sequence[ParsedWindowStream],
    stake_depth: float,
    skip_first_n: int = 0,
) -> Tuple[PrecomputedWindowPanel, ...]:
    """Compute causal feature panels across `eligible_windows`, keeping panels after `skip_first_n` warmup windows."""
    session = SessionContext()
    pipeline = CausalFeaturePipeline(session=session)
    panels: List[PrecomputedWindowPanel] = []

    for idx, pw in enumerate(eligible_windows):
        m = pw.manifest
        cols = pw.columns
        emit_panel = idx >= skip_first_n

        pipeline.on_window_start(m.window_start, m.strike_price_k, window_end=m.window_end)
        snaps: List[FeatureSnapshot] = []
        spreads: List[float] = []
        last_vol_15s = 0.0

        ts_arr = cols["timestamp_ms"]
        cl_arr = cols["cl_spot"]
        twap_arr = cols["cl_twap_60s"]
        bn_arr = cols["bn_spot"]
        qty_arr = cols["bn_qty"]
        buy_arr = cols["bn_buy_qty"]
        sell_arr = cols["bn_sell_qty"]
        up_ltp_arr = cols["up_last_trade_price"]
        dn_ltp_arr = cols["down_last_trade_price"]
        n_rows = len(ts_arr)

        for i in range(n_rows):
            up_b, up_a = _sorted_l2_pairs(cols, i, "up")
            dn_b, dn_a = _sorted_l2_pairs(cols, i, "down")
            snap = pipeline.update(
                timestamp_ms=int(ts_arr[i]),
                cl_spot=float(cl_arr[i]),
                cl_twap_60s=float(twap_arr[i]),
                bn_spot=float(bn_arr[i]),
                bn_qty=float(qty_arr[i]),
                bn_buy_qty=float(buy_arr[i]),
                bn_sell_qty=float(sell_arr[i]),
                up_bids=up_b,
                up_asks=up_a,
                down_bids=dn_b,
                down_asks=dn_a,
                up_last_trade_price=float(up_ltp_arr[i]),
                down_last_trade_price=float(dn_ltp_arr[i]),
                stake_for_depth_usd=stake_depth,
            )
            if emit_panel:
                snaps.append(snap)
                sp = snap.up_book.get("spread", math.nan)
                if math.isfinite(sp) and sp > 0:
                    spreads.append(sp)
                if snap.bn_vol_15s > 0:
                    last_vol_15s = snap.bn_vol_15s

        if emit_panel:
            avg_sp = float(np.mean(spreads)) if spreads else 0.0
            panels.append(
                PrecomputedWindowPanel(
                    manifest=m,
                    snapshots=tuple(snaps),
                    avg_spread=avg_sp,
                    last_vol_15s=last_vol_15s,
                    default_stake_for_depth_usd=stake_depth,
                )
            )

    return tuple(panels)


def _precompute_chunk_worker(
    task: Tuple[Sequence[ParsedWindowStream], float, int],
) -> Tuple[PrecomputedWindowPanel, ...]:
    sub_windows, stake_depth, skip_n = task
    return _compute_panels_chunk(sub_windows, stake_depth=stake_depth, skip_first_n=skip_n)


def precompute_window_feature_panels(
    windows: Sequence[ParsedWindowStream],
    default_stake_usd: float = 2.0,
    max_workers: Optional[int] = 4,
    warmup_windows: int = 20,
) -> Tuple[PrecomputedWindowPanel, ...]:
    """
    Compute causal `FeatureSnapshot` sequences across `windows` in chronological order.

    When `max_workers > 1` and there are enough eligible windows, splits work across
    contiguous chronological chunks with a `warmup_windows` overlap before each chunk
    so `RollingEWMAVol`, `FeedHealthTracker`, and rolling trackers match sequential
    precomputation while scaling across multi-core CPUs.
    """
    eligible = [
        pw
        for pw in windows
        if pw.columns
        and pw.manifest.rows_emitted > 0
        and pw.manifest.strike_price_k > 0
        and pw.manifest.winner in ("Up", "Down")
    ]
    if not eligible:
        return ()

    stake_depth = float(default_stake_usd)
    cpu_cap = max(1, os.cpu_count() or 1)
    workers = max(1, min(int(max_workers), cpu_cap)) if max_workers is not None else cpu_cap
    warmup = max(0, int(warmup_windows))

    if workers <= 1 or len(eligible) <= max(warmup, workers * 2):
        return _compute_panels_chunk(eligible, stake_depth=stake_depth, skip_first_n=0)

    n = len(eligible)
    workers = min(workers, n)
    chunk_bounds: List[Tuple[int, int]] = []
    base = n // workers
    rem = n % workers
    pos = 0
    for w_idx in range(workers):
        size = base + (1 if w_idx < rem else 0)
        if size > 0:
            chunk_bounds.append((pos, pos + size))
            pos += size

    tasks: List[Tuple[Sequence[ParsedWindowStream], float, int]] = []
    for start_idx, end_idx in chunk_bounds:
        warm_start = max(0, start_idx - warmup)
        skip_n = start_idx - warm_start
        tasks.append((eligible[warm_start:end_idx], stake_depth, skip_n))

    all_panels: List[PrecomputedWindowPanel] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=len(tasks)) as pool:
        for chunk_panels in pool.map(_precompute_chunk_worker, tasks):
            all_panels.extend(chunk_panels)

    return tuple(all_panels)
