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
import gc
import math
import multiprocessing
import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from polybot.research.features.pipeline import CausalFeaturePipeline, FeatureSnapshot
from polybot.research.features.replay_stream import _extract_l2_pairs
from polybot.research.features.session import SessionContext
from polybot.research.ingestion.archive_reader import ParsedWindowStream, WindowManifestRecord


@dataclass(frozen=True, slots=True)
class PrecomputedWindowPanel:
    """Immutable precomputed causal snapshot stream for one settled 5-minute window."""

    manifest: WindowManifestRecord
    snapshots: Tuple[FeatureSnapshot, ...]
    avg_spread: float
    last_vol_15s: float
    default_stake_for_depth_usd: float = 2.0
    up_bids: Tuple[Tuple[Tuple[float, float], ...], ...] = ()
    up_asks: Tuple[Tuple[Tuple[float, float], ...], ...] = ()
    down_bids: Tuple[Tuple[Tuple[float, float], ...], ...] = ()
    down_asks: Tuple[Tuple[Tuple[float, float], ...], ...] = ()
    up_ltp: Tuple[float, ...] = ()
    down_ltp: Tuple[float, ...] = ()


def _dedup_sort_pairs(
    pairs: Sequence[Tuple[float, float]], reverse: bool
) -> Tuple[Tuple[float, float], ...]:
    """Match TokenOrderBook.apply_snapshot dict deduplication + sort order."""
    n = len(pairs)
    if n == 0:
        return ()
    if n == 1:
        p, s = pairs[0]
        return ((p, s),) if s > 0 else ()
    by_price: Dict[float, float] = {}
    for p, s in pairs:
        if s > 0:
            by_price[p] = s
    if not by_price:
        return ()
    if len(by_price) == 1:
        return tuple(by_price.items())
    return tuple(sorted(by_price.items(), key=lambda x: x[0], reverse=reverse))


def _sorted_l2_pairs(
    cols: Dict[str, np.ndarray], row_idx: int, side_prefix: str
) -> Tuple[Tuple[Tuple[float, float], ...], Tuple[Tuple[float, float], ...]]:
    bids, asks = _extract_l2_pairs(cols, row_idx, side_prefix)
    return _dedup_sort_pairs(bids, True), _dedup_sort_pairs(asks, False)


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
        up_bids_rows: List[Tuple[Tuple[float, float], ...]] = []
        up_asks_rows: List[Tuple[Tuple[float, float], ...]] = []
        dn_bids_rows: List[Tuple[Tuple[float, float], ...]] = []
        dn_asks_rows: List[Tuple[Tuple[float, float], ...]] = []
        up_ltp_rows: List[float] = []
        dn_ltp_rows: List[float] = []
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
            up_ltp_val = float(up_ltp_arr[i])
            dn_ltp_val = float(dn_ltp_arr[i])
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
                up_last_trade_price=up_ltp_val,
                down_last_trade_price=dn_ltp_val,
                stake_for_depth_usd=stake_depth,
            )
            if emit_panel:
                snaps.append(snap)
                up_bids_rows.append(up_b)
                up_asks_rows.append(up_a)
                dn_bids_rows.append(dn_b)
                dn_asks_rows.append(dn_a)
                up_ltp_rows.append(up_ltp_val)
                dn_ltp_rows.append(dn_ltp_val)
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
                    up_bids=tuple(up_bids_rows),
                    up_asks=tuple(up_asks_rows),
                    down_bids=tuple(dn_bids_rows),
                    down_asks=tuple(dn_asks_rows),
                    up_ltp=tuple(up_ltp_rows),
                    down_ltp=tuple(dn_ltp_rows),
                )
            )

    return tuple(panels)


_FORK_ELIGIBLE_WINDOWS: Sequence[ParsedWindowStream] = ()


def _precompute_chunk_worker(
    task: Tuple[Sequence[ParsedWindowStream], float, int],
) -> Tuple[PrecomputedWindowPanel, ...]:
    sub_windows, stake_depth, skip_n = task
    return _compute_panels_chunk(sub_windows, stake_depth=stake_depth, skip_first_n=skip_n)


def _precompute_fork_worker(
    task: Tuple[int, int, float, int],
) -> Tuple[PrecomputedWindowPanel, ...]:
    warm_start, end_idx, stake_depth, skip_n = task
    return _compute_panels_chunk(
        _FORK_ELIGIBLE_WINDOWS[warm_start:end_idx],
        stake_depth=stake_depth,
        skip_first_n=skip_n,
    )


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
    global _FORK_ELIGIBLE_WINDOWS
    if "fork" in multiprocessing.get_all_start_methods():
        fork_tasks = [
            (max(0, start_idx - warmup), end_idx, stake_depth, start_idx - max(0, start_idx - warmup))
            for start_idx, end_idx in chunk_bounds
        ]
        mp_ctx = multiprocessing.get_context("fork")
        _FORK_ELIGIBLE_WINDOWS = eligible
        try:
            with concurrent.futures.ProcessPoolExecutor(max_workers=len(fork_tasks), mp_context=mp_ctx) as pool:
                for chunk_panels in pool.map(_precompute_fork_worker, fork_tasks):
                    all_panels.extend(chunk_panels)
        finally:
            _FORK_ELIGIBLE_WINDOWS = ()
        return tuple(all_panels)

    with concurrent.futures.ProcessPoolExecutor(max_workers=len(tasks)) as pool:
        for chunk_panels in pool.map(_precompute_chunk_worker, tasks):
            all_panels.extend(chunk_panels)

    return tuple(all_panels)


def strip_raw_ticks(windows: Sequence[ParsedWindowStream]) -> int:
    """
    Free raw numpy tick arrays on `ParsedWindowStream` once `precompute_window_feature_panels()`
    has built causal snapshots & L2 tuple ladders, keeping only lightweight manifests.
    """
    cleared = 0
    seen: set[int] = set()
    for pw in windows:
        obj_id = id(pw)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        if pw.columns:
            pw.columns.clear()
            cleared += 1
    if cleared > 0:
        gc.collect()
    return cleared
