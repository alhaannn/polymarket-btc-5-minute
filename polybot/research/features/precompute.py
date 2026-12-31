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
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from polybot.research.features.pipeline import CausalFeaturePipeline, FeatureSnapshot
from polybot.research.features.replay_stream import _extract_l2_pairs
from polybot.research.features.session import SessionContext
from polybot.research.ingestion.archive_reader import L2_BOOK_COLUMNS, ParsedWindowStream, WindowManifestRecord

_PACKED_L2_COLS: Tuple[str, ...] = L2_BOOK_COLUMNS + (
    "up_last_trade_price",
    "down_last_trade_price",
)


def _pack_window_l2_float32(
    cols: Dict[str, np.ndarray],
    n_rows: int,
    row_indices: Optional[Sequence[int]] = None,
) -> Optional[np.ndarray]:
    """Pack Top-5 Up/Down L2 book levels + LTP into a single `(n_rows, 42)` float32 array."""
    if n_rows <= 0 or "up_bid_p0" not in cols:
        return None
    if row_indices is not None:
        idx_arr = np.asarray(row_indices, dtype=np.int64)
        out_rows = int(len(idx_arr))
        if out_rows <= 0:
            return None
        out = np.empty((out_rows, len(_PACKED_L2_COLS)), dtype=np.float32)
        for idx, col_name in enumerate(_PACKED_L2_COLS):
            arr = cols.get(col_name)
            if arr is None:
                out[:, idx] = np.nan if ("_p" in col_name or "price" in col_name) else 0.0
            else:
                out[:, idx] = np.asarray(arr, dtype=np.float32)[idx_arr]
        return out
    out = np.empty((n_rows, len(_PACKED_L2_COLS)), dtype=np.float32)
    for idx, col_name in enumerate(_PACKED_L2_COLS):
        arr = cols.get(col_name)
        if arr is None:
            out[:, idx] = np.nan if ("_p" in col_name or "price" in col_name) else 0.0
        else:
            out[:, idx] = np.asarray(arr, dtype=np.float32)
    return out


def _packed_pairs_slice(row: np.ndarray, p_off: int, s_off: int) -> List[Tuple[float, float]]:
    pairs: List[Tuple[float, float]] = []
    for k in range(5):
        p = float(row[p_off + k])
        s = float(row[s_off + k])
        if math.isfinite(p) and p > 0.0 and math.isfinite(s) and s > 0.0:
            pairs.append((p, s))
    return pairs


@dataclass(frozen=True, slots=True)
class PrecomputedWindowPanel:
    """Immutable precomputed causal snapshot stream for one settled 5-minute window."""

    manifest: WindowManifestRecord
    snapshots: Tuple[FeatureSnapshot, ...]
    avg_spread: float
    last_vol_15s: float
    default_stake_for_depth_usd: float = 2.0
    l2_packed: Optional[np.ndarray] = None
    up_bids: Tuple[Tuple[Tuple[float, float], ...], ...] = ()
    up_asks: Tuple[Tuple[Tuple[float, float], ...], ...] = ()
    down_bids: Tuple[Tuple[Tuple[float, float], ...], ...] = ()
    down_asks: Tuple[Tuple[Tuple[float, float], ...], ...] = ()
    up_ltp: Tuple[float, ...] = ()
    down_ltp: Tuple[float, ...] = ()

    @property
    def has_ladders(self) -> bool:
        return self.l2_packed is not None or bool(self.up_bids)

    def row_l2_ladders(
        self, row_idx: int
    ) -> Tuple[
        Tuple[Tuple[float, float], ...],
        Tuple[Tuple[float, float], ...],
        Tuple[Tuple[float, float], ...],
        Tuple[Tuple[float, float], ...],
        float,
        float,
    ]:
        """Decode sorted `(up_bids, up_asks, down_bids, down_asks, up_ltp, down_ltp)` for tick `row_idx`."""
        if self.l2_packed is not None:
            row = self.l2_packed[row_idx]
            up_b = _dedup_sort_pairs(_packed_pairs_slice(row, 0, 5), True)
            up_a = _dedup_sort_pairs(_packed_pairs_slice(row, 10, 15), False)
            dn_b = _dedup_sort_pairs(_packed_pairs_slice(row, 20, 25), True)
            dn_a = _dedup_sort_pairs(_packed_pairs_slice(row, 30, 35), False)
            return up_b, up_a, dn_b, dn_a, float(row[40]), float(row[41])
        return (
            self.up_bids[row_idx],
            self.up_asks[row_idx],
            self.down_bids[row_idx],
            self.down_asks[row_idx],
            self.up_ltp[row_idx],
            self.down_ltp[row_idx],
        )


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
    progress_cb: Optional[Callable[[int], None]] = None,
    progress_queue: Optional[Any] = None,
    l2_start_elapsed_sec: float = 0.0,
    snapshot_start_elapsed_sec: float = 0.0,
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

        l2_cut_ms = int(round(max(0.0, float(l2_start_elapsed_sec)) * 1000.0))
        snap_cut_ms = int(round(max(0.0, float(snapshot_start_elapsed_sec)) * 1000.0))
        ws_ms = int(m.window_start) * 1000
        up_ask_p0_arr = cols.get("up_ask_p0")
        up_bid_p0_arr = cols.get("up_bid_p0")
        kept_indices: Optional[List[int]] = [] if snap_cut_ms > 0 else None

        for i in range(n_rows):
            ts_ms_i = int(ts_arr[i])
            dt_ms_i = ts_ms_i - ws_ms
            want_snap = emit_panel and (snap_cut_ms <= 0 or dt_ms_i >= snap_cut_ms)
            if not want_snap or (l2_cut_ms > 0 and dt_ms_i < l2_cut_ms):
                up_b, up_a = (), ()
                dn_b, dn_a = (), ()
            else:
                up_b, up_a = _sorted_l2_pairs(cols, i, "up")
                dn_b, dn_a = _sorted_l2_pairs(cols, i, "down")
            up_ltp_val = float(up_ltp_arr[i])
            dn_ltp_val = float(dn_ltp_arr[i])
            snap = pipeline.update(
                timestamp_ms=ts_ms_i,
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
                emit_snapshot=want_snap,
            )
            if emit_panel:
                if snap is not None:
                    snaps.append(snap)
                    if kept_indices is not None:
                        kept_indices.append(i)
                    sp = snap.up_book.get("spread", math.nan)
                    if not math.isfinite(sp) and up_ask_p0_arr is not None and up_bid_p0_arr is not None:
                        raw_sp = float(up_ask_p0_arr[i]) - float(up_bid_p0_arr[i])
                        if math.isfinite(raw_sp) and raw_sp > 0:
                            sp = raw_sp
                    if math.isfinite(sp) and sp > 0:
                        spreads.append(sp)
                    if snap.bn_vol_15s > 0:
                        last_vol_15s = snap.bn_vol_15s
                elif up_ask_p0_arr is not None and up_bid_p0_arr is not None:
                    raw_sp = float(up_ask_p0_arr[i]) - float(up_bid_p0_arr[i])
                    if math.isfinite(raw_sp) and raw_sp > 0:
                        spreads.append(raw_sp)

        if emit_panel:
            avg_sp = float(np.mean(spreads)) if spreads else 0.0
            panels.append(
                PrecomputedWindowPanel(
                    manifest=m,
                    snapshots=tuple(snaps),
                    avg_spread=avg_sp,
                    last_vol_15s=last_vol_15s,
                    default_stake_for_depth_usd=stake_depth,
                    l2_packed=_pack_window_l2_float32(cols, n_rows, row_indices=kept_indices),
                )
            )
            if progress_cb is not None:
                progress_cb(1)
            if progress_queue is not None:
                try:
                    progress_queue.put(1)
                except Exception:
                    pass

    return tuple(panels)


_FORK_ELIGIBLE_WINDOWS: Sequence[ParsedWindowStream] = ()
_FORK_PROGRESS_QUEUE: Optional[Any] = None


def _precompute_chunk_worker(
    task: Tuple[int, Sequence[ParsedWindowStream], float, int, float, float],
) -> Tuple[int, Tuple[PrecomputedWindowPanel, ...]]:
    chunk_idx, sub_windows, stake_depth, skip_n, l2_cut, snap_cut = task
    return chunk_idx, _compute_panels_chunk(
        sub_windows,
        stake_depth=stake_depth,
        skip_first_n=skip_n,
        l2_start_elapsed_sec=l2_cut,
        snapshot_start_elapsed_sec=snap_cut,
    )


def _precompute_fork_worker(
    task: Tuple[int, int, int, float, int, float, float],
) -> Tuple[int, Tuple[PrecomputedWindowPanel, ...]]:
    chunk_idx, warm_start, end_idx, stake_depth, skip_n, l2_cut, snap_cut = task
    return chunk_idx, _compute_panels_chunk(
        _FORK_ELIGIBLE_WINDOWS[warm_start:end_idx],
        stake_depth=stake_depth,
        skip_first_n=skip_n,
        progress_queue=_FORK_PROGRESS_QUEUE,
        l2_start_elapsed_sec=l2_cut,
        snapshot_start_elapsed_sec=snap_cut,
    )


def precompute_window_feature_panels(
    windows: Sequence[ParsedWindowStream],
    default_stake_usd: float = 2.0,
    max_workers: Optional[int] = 4,
    warmup_windows: int = 20,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    l2_start_elapsed_sec: float = 0.0,
    snapshot_start_elapsed_sec: float = 0.0,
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

    n = len(eligible)
    if progress_callback is not None:
        progress_callback(0, n)

    stake_depth = float(default_stake_usd)
    cpu_cap = max(1, os.cpu_count() or 1)
    workers = max(1, min(int(max_workers), cpu_cap)) if max_workers is not None else cpu_cap
    warmup = max(0, int(warmup_windows))

    l2_cut = float(max(0.0, l2_start_elapsed_sec))
    snap_cut = float(max(0.0, snapshot_start_elapsed_sec))
    if workers <= 1 or n <= max(warmup, workers * 2):
        seq_done = 0

        def _on_seq_win(inc: int) -> None:
            nonlocal seq_done
            seq_done += inc
            if progress_callback is not None:
                progress_callback(seq_done, n)

        return _compute_panels_chunk(
            eligible,
            stake_depth=stake_depth,
            skip_first_n=0,
            progress_cb=_on_seq_win if progress_callback is not None else None,
            l2_start_elapsed_sec=l2_cut,
            snapshot_start_elapsed_sec=snap_cut,
        )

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

    chunk_results: List[Optional[Tuple[PrecomputedWindowPanel, ...]]] = [None] * len(chunk_bounds)
    global _FORK_ELIGIBLE_WINDOWS, _FORK_PROGRESS_QUEUE
    if "fork" in multiprocessing.get_all_start_methods():
        mp_ctx = multiprocessing.get_context("fork")
        progress_q = mp_ctx.SimpleQueue()
        fork_tasks = [
            (c_idx, max(0, start_idx - warmup), end_idx, stake_depth, start_idx - max(0, start_idx - warmup), l2_cut, snap_cut)
            for c_idx, (start_idx, end_idx) in enumerate(chunk_bounds)
        ]
        _FORK_ELIGIBLE_WINDOWS = eligible
        _FORK_PROGRESS_QUEUE = progress_q
        completed_wins = 0
        try:
            with concurrent.futures.ProcessPoolExecutor(max_workers=len(fork_tasks), mp_context=mp_ctx) as pool:
                pending = {pool.submit(_precompute_fork_worker, ft) for ft in fork_tasks}
                while pending:
                    done_futs, pending = concurrent.futures.wait(
                        pending,
                        timeout=0.25,
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                    drained = 0
                    while not progress_q.empty():
                        try:
                            drained += int(progress_q.get())
                        except Exception:
                            break
                    if drained > 0:
                        completed_wins = min(n, completed_wins + drained)
                        if progress_callback is not None:
                            progress_callback(completed_wins, n)
                    for fut in done_futs:
                        c_idx, chunk_panels = fut.result()
                        chunk_results[c_idx] = chunk_panels
                while not progress_q.empty():
                    try:
                        completed_wins = min(n, completed_wins + int(progress_q.get()))
                    except Exception:
                        break
                if progress_callback is not None and completed_wins < n:
                    progress_callback(n, n)
        finally:
            _FORK_ELIGIBLE_WINDOWS = ()
            _FORK_PROGRESS_QUEUE = None
            try:
                progress_q.close()
            except Exception:
                pass
        all_panels: List[PrecomputedWindowPanel] = []
        for cp in chunk_results:
            if cp:
                all_panels.extend(cp)
        return tuple(all_panels)

    tasks: List[Tuple[int, Sequence[ParsedWindowStream], float, int, float, float]] = []
    for c_idx, (start_idx, end_idx) in enumerate(chunk_bounds):
        warm_start = max(0, start_idx - warmup)
        skip_n = start_idx - warm_start
        tasks.append((c_idx, eligible[warm_start:end_idx], stake_depth, skip_n, l2_cut, snap_cut))

    completed_spawn = 0
    with concurrent.futures.ProcessPoolExecutor(max_workers=len(tasks)) as pool:
        futs = [pool.submit(_precompute_chunk_worker, t) for t in tasks]
        for fut in concurrent.futures.as_completed(futs):
            c_idx, chunk_panels = fut.result()
            chunk_results[c_idx] = chunk_panels
            completed_spawn = min(n, completed_spawn + len(chunk_panels))
            if progress_callback is not None:
                progress_callback(completed_spawn, n)

    all_panels = []
    for cp in chunk_results:
        if cp:
            all_panels.extend(cp)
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
