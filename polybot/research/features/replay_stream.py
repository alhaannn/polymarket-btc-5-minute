"""
Chronological Replay Adapter (`ParsedWindowStream` / Flat Parquet Rows -> `FeatureSnapshot`).

Directly consumes ingested flat shards or streamed `.tar.gz` archives while preserving
warm cross-window state across windows (`BLK-01`..`BLK-04` resolved).
"""
from __future__ import annotations

import math
from typing import Dict, Iterator, List, Tuple

import numpy as np

from polybot.research.features.pipeline import CausalFeaturePipeline, FeatureSnapshot
from polybot.research.features.session import SessionContext, SettledWindowSummary
from polybot.research.ingestion.archive_reader import TOP_LEVELS, ParsedWindowStream


def _extract_l2_pairs(columns: Dict[str, np.ndarray], row_idx: int, side_prefix: str) -> Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]:
    bids: List[Tuple[float, float]] = []
    asks: List[Tuple[float, float]] = []
    for lvl in range(TOP_LEVELS):
        bp = float(columns[f"{side_prefix}_bid_p{lvl}"][row_idx])
        bs = float(columns[f"{side_prefix}_bid_s{lvl}"][row_idx])
        if math.isfinite(bp) and bs > 0:
            bids.append((bp, bs))
        ap = float(columns[f"{side_prefix}_ask_p{lvl}"][row_idx])
        as_ = float(columns[f"{side_prefix}_ask_s{lvl}"][row_idx])
        if math.isfinite(ap) and as_ > 0:
            asks.append((ap, as_))
    return bids, asks


def stream_window_features(
    parsed_window: ParsedWindowStream,
    pipeline: CausalFeaturePipeline,
    stake_for_depth_usd: float = 2.0,
) -> Iterator[FeatureSnapshot]:
    """
    Advance a single parsed window chronologically through `CausalFeaturePipeline`,
    yielding backward-looking `FeatureSnapshot` objects at each grid step.
    """
    m = parsed_window.manifest
    cols = parsed_window.columns
    if not cols or m.rows_emitted == 0:
        return

    pipeline.on_window_start(m.window_start, m.strike_price_k, window_end=m.window_end)
    n_rows = len(cols["timestamp_ms"])
    spreads: List[float] = []
    last_vol_15s = 0.0

    for i in range(n_rows):
        up_bids, up_asks = _extract_l2_pairs(cols, i, "up")
        dn_bids, dn_asks = _extract_l2_pairs(cols, i, "down")
        snap = pipeline.update(
            timestamp_ms=int(cols["timestamp_ms"][i]),
            cl_spot=float(cols["cl_spot"][i]),
            cl_twap_60s=float(cols["cl_twap_60s"][i]),
            bn_spot=float(cols["bn_spot"][i]),
            bn_qty=float(cols["bn_qty"][i]),
            bn_buy_qty=float(cols["bn_buy_qty"][i]),
            bn_sell_qty=float(cols["bn_sell_qty"][i]),
            up_bids=up_bids,
            up_asks=up_asks,
            down_bids=dn_bids,
            down_asks=dn_asks,
            up_last_trade_price=float(cols["up_last_trade_price"][i]),
            down_last_trade_price=float(cols["down_last_trade_price"][i]),
            stake_for_depth_usd=stake_for_depth_usd,
        )
        sp = snap.up_book.get("spread", math.nan)
        if math.isfinite(sp) and sp > 0:
            spreads.append(sp)
        if snap.bn_vol_15s > 0:
            last_vol_15s = snap.bn_vol_15s
        yield snap

    if m.winner in ("Up", "Down"):
        avg_sp = float(np.mean(spreads)) if spreads else 0.0
        pipeline.session.record_window_settlement(
            SettledWindowSummary(
                window_start=m.window_start,
                window_end=m.window_end,
                winner=m.winner,
                y_up=1 if m.winner == "Up" else 0,
                avg_spread=avg_sp,
                vol_15s_total_btc=last_vol_15s,
            )
        )
