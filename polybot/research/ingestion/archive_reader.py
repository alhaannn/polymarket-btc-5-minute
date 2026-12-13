"""
In-Memory Streaming `.tar.gz` Archive Reader for Kaggle Stage-0 ETL.

Parses compact (Dec 2026+) and legacy pre-compact window archives directly in RAM
without disk extraction, preserving:
- Chainlink spot & 60s TWAP ticks (skipping `gap` events)
- Binance price, qty, buy_qty, sell_qty, and trade count `n` (skipping `gap` events)
- Up/Down CLOB L2 snapshots, deltas, and `last_trade_price` prints
- Authoritative metadata (`K`) and settlement resolution (`priceToBeat`, `winner`)
"""
from __future__ import annotations

import json
import math
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from polybot.feeds.clob_ws import TokenOrderBook

TOP_LEVELS = 5

L2_BOOK_COLUMNS: Tuple[str, ...] = tuple(
    [f"up_bid_p{i}" for i in range(TOP_LEVELS)]
    + [f"up_bid_s{i}" for i in range(TOP_LEVELS)]
    + [f"up_ask_p{i}" for i in range(TOP_LEVELS)]
    + [f"up_ask_s{i}" for i in range(TOP_LEVELS)]
    + [f"down_bid_p{i}" for i in range(TOP_LEVELS)]
    + [f"down_bid_s{i}" for i in range(TOP_LEVELS)]
    + [f"down_ask_p{i}" for i in range(TOP_LEVELS)]
    + [f"down_ask_s{i}" for i in range(TOP_LEVELS)]
)

FLAT_ROW_COLUMNS: Tuple[str, ...] = (
    "window_start",
    "timestamp_ms",
    "elapsed_sec",
    "cl_spot",
    "cl_twap_60s",
    "bn_spot",
    "bn_qty",
    "bn_buy_qty",
    "bn_sell_qty",
    "bn_trades",
    "up_last_trade_price",
    "down_last_trade_price",
) + L2_BOOK_COLUMNS


@dataclass(frozen=True)
class WindowManifestRecord:
    filename: str
    window_start: int
    window_end: int
    slug: str
    status: str  # COMPLETE | MISSING_RESOLUTION | MISSING_TWAP | MISSING_MARKET | ZERO_TICK_FEED | CORRUPT_ARCHIVE
    strike_price_k: float
    k_source: str  # resolution.priceToBeat | metadata.K | first_chainlink | none
    winner: Optional[str]
    final_price: Optional[float]
    chainlink_ticks: int
    chainlink_twap_ticks: int
    binance_ticks: int
    market_events: int
    rows_emitted: int
    error: str = ""


@dataclass
class ParsedWindowStream:
    manifest: WindowManifestRecord
    columns: Dict[str, np.ndarray] = field(default_factory=dict)


def _extract_ts_from_market_raw(raw: Any, fallback_ms: int) -> int:
    if isinstance(raw, list) and raw and isinstance(raw[0], dict):
        ts_v = raw[0].get("timestamp")
        if ts_v is not None:
            return int(ts_v)
    elif isinstance(raw, dict):
        ts_v = raw.get("timestamp")
        if ts_v is not None:
            return int(ts_v)
    return fallback_ms


def _fill_l2_side_levels(
    book: TokenOrderBook,
    out_arrays: Dict[str, np.ndarray],
    row_idx: int,
    prefix: str,
) -> None:
    """Copy top-5 bid/ask prices & sizes into pre-allocated flat float32 columns."""
    bids = book.get_sorted_bids()
    asks = book.get_sorted_asks()
    for lvl in range(TOP_LEVELS):
        if lvl < len(bids):
            out_arrays[f"{prefix}_bid_p{lvl}"][row_idx] = np.float32(bids[lvl][0])
            out_arrays[f"{prefix}_bid_s{lvl}"][row_idx] = np.float32(bids[lvl][1])
        else:
            out_arrays[f"{prefix}_bid_p{lvl}"][row_idx] = np.float32(np.nan)
            out_arrays[f"{prefix}_bid_s{lvl}"][row_idx] = np.float32(0.0)
        if lvl < len(asks):
            out_arrays[f"{prefix}_ask_p{lvl}"][row_idx] = np.float32(asks[lvl][0])
            out_arrays[f"{prefix}_ask_s{lvl}"][row_idx] = np.float32(asks[lvl][1])
        else:
            out_arrays[f"{prefix}_ask_p{lvl}"][row_idx] = np.float32(np.nan)
            out_arrays[f"{prefix}_ask_s{lvl}"][row_idx] = np.float32(0.0)


def _apply_market_payload(
    raw: Any,
    books: Dict[str, TokenOrderBook],
    token_to_side: Dict[str, str],
    last_trades: Dict[str, float],
    ts_sec: float,
) -> None:
    """Update L2 TokenOrderBook state or record last_trade_price print."""
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                side = token_to_side.get(str(item.get("asset_id", "")))
                if side and side in books:
                    books[side].apply_snapshot(item.get("bids", []), item.get("asks", []), ts=ts_sec)
        return

    if not isinstance(raw, dict):
        return

    ev_type = raw.get("event_type")
    if ev_type == "book" or ("bids" in raw and "asks" in raw and raw.get("asset_id")):
        side = token_to_side.get(str(raw.get("asset_id", "")))
        if side and side in books:
            books[side].apply_snapshot(raw.get("bids", []), raw.get("asks", []), ts=ts_sec)

    for chg in raw.get("price_changes", []) or []:
        if not isinstance(chg, dict):
            continue
        side = token_to_side.get(str(chg.get("asset_id", "")))
        if side and side in books:
            p = float(chg.get("price") or 0.0)
            s = float(chg.get("size") or 0.0)
            books[side].apply_delta(p, s, str(chg.get("side", "")), ts=ts_sec)

    if ev_type == "last_trade_price":
        side = token_to_side.get(str(raw.get("asset_id", "")))
        if side in last_trades:
            try:
                p = float(raw.get("price") or 0.0)
                if p > 0:
                    last_trades[side] = p
            except (TypeError, ValueError):
                pass


def parse_tar_gz_stream(
    tar_path: Path,
    sample_interval_ms: int = 250,
) -> ParsedWindowStream:
    """
    Stream-parse a single `.tar.gz` window archive purely in memory and resample
    events cleanly onto a flat columnar uniform grid.
    """
    interval_ms = max(50, int(sample_interval_ms))
    stem = tar_path.name[:-7] if tar_path.name.endswith(".tar.gz") else tar_path.stem
    fallback_ws = int(stem) if stem.isdigit() else 0

    try:
        with tarfile.open(tar_path, "r:gz") as tar:
            members = [m for m in tar.getmembers() if m.isfile()]
            if not members:
                raise ValueError("Archive contains zero files")

            meta_data: Dict[str, Any] = {}
            res_data: Dict[str, Any] = {}
            for m in members:
                if m.name.endswith("metadata.json"):
                    f = tar.extractfile(m)
                    if f:
                        meta_data = json.load(f)
                elif m.name.endswith("resolution.json"):
                    f = tar.extractfile(m)
                    if f:
                        res_data = json.load(f)

            ws = int(meta_data.get("window_start") or fallback_ws)
            we = int(meta_data.get("window_end") or (ws + 300))
            slug = str(meta_data.get("slug") or res_data.get("slug") or f"btc-updown-5m-{ws}")
            tokens = dict(meta_data.get("tokens") or {})
            winner = res_data.get("winner")
            final_price_raw = res_data.get("finalPrice")
            final_price = float(final_price_raw) if final_price_raw is not None else None

            # (ts_ms, kind_order, kind, payload)
            events: List[Tuple[int, int, str, Any]] = []
            cl_ticks = 0
            cl_twap_ticks = 0
            bn_ticks = 0
            mkt_events = 0
            first_cl_price: Optional[float] = None

            for m in members:
                if m.name.endswith("chainlink.jsonl"):
                    f = tar.extractfile(m)
                    if not f:
                        continue
                    for raw_line in f:
                        line = raw_line.decode("utf-8").strip()
                        if not line:
                            continue
                        d = json.loads(line)
                        if d.get("event_type") == "gap":
                            continue
                        price = float(d.get("price") or d.get("value") or 0.0)
                        if price <= 0:
                            continue
                        ts_ms = int(d.get("timestamp_ms") or d.get("received_at_ms") or d.get("timestamp") or 0)
                        if d.get("feed") == "chainlink_twap":
                            cl_twap_ticks += 1
                            events.append((ts_ms, 0, "twap", price))
                        else:
                            cl_ticks += 1
                            if first_cl_price is None:
                                first_cl_price = price
                            events.append((ts_ms, 0, "cl", price))

                elif m.name.endswith("binance.jsonl"):
                    f = tar.extractfile(m)
                    if not f:
                        continue
                    for raw_line in f:
                        line = raw_line.decode("utf-8").strip()
                        if not line:
                            continue
                        d = json.loads(line)
                        if d.get("event_type") == "gap":
                            continue
                        price = float(d.get("price") or d.get("p") or 0.0)
                        if price <= 0:
                            continue
                        ts_ms = int(d.get("timestamp_ms") or d.get("received_at_ms") or d.get("T") or 0)
                        # Support both compact (qty/buy_qty/sell_qty/n) and legacy (raw.q/raw.m)
                        if "buy_qty" in d or "sell_qty" in d:
                            buy_q = float(d.get("buy_qty") or 0.0)
                            sell_q = float(d.get("sell_qty") or 0.0)
                            qty = float(d.get("qty") or (buy_q + sell_q))
                            n_tr = int(d.get("n") or 1)
                        else:
                            raw_bn = d.get("raw") if isinstance(d.get("raw"), dict) else {}
                            qty = float(raw_bn.get("q") or d.get("qty") or 0.0)
                            is_bm = bool(raw_bn.get("m", False))
                            buy_q = 0.0 if is_bm else qty
                            sell_q = qty if is_bm else 0.0
                            n_tr = 1
                        bn_ticks += 1
                        events.append((ts_ms, 1, "bn", (price, qty, buy_q, sell_q, n_tr)))

                elif m.name.endswith("market.jsonl"):
                    f = tar.extractfile(m)
                    if not f:
                        continue
                    for raw_line in f:
                        line = raw_line.decode("utf-8").strip()
                        if not line:
                            continue
                        d = json.loads(line)
                        orig_raw = d.get("raw", d)
                        ts_ms = int(d.get("received_at_ms") or _extract_ts_from_market_raw(orig_raw, ws * 1000))
                        mkt_events += 1
                        events.append((ts_ms, 2, "mkt", orig_raw))

            if res_data.get("priceToBeat") is not None and float(res_data["priceToBeat"]) > 0:
                k_val = float(res_data["priceToBeat"])
                k_src = "resolution.priceToBeat"
            elif meta_data.get("K") is not None and float(meta_data["K"]) > 0:
                k_val = float(meta_data["K"])
                k_src = "metadata.K"
            elif first_cl_price is not None and first_cl_price > 0:
                k_val = float(first_cl_price)
                k_src = "first_chainlink"
            else:
                k_val = 0.0
                k_src = "none"

            if cl_ticks == 0 and bn_ticks == 0:
                status = "ZERO_TICK_FEED"
            elif not res_data or not winner:
                status = "MISSING_RESOLUTION"
            elif mkt_events == 0:
                status = "MISSING_MARKET"
            elif cl_twap_ticks == 0:
                status = "MISSING_TWAP"
            else:
                status = "COMPLETE"

            columns = _resample_events_to_flat_columns(
                window_start=ws,
                window_end=we,
                tokens=tokens,
                events=events,
                interval_ms=interval_ms,
            )
            n_rows = int(len(columns.get("timestamp_ms", ())))
            return ParsedWindowStream(
                manifest=WindowManifestRecord(
                    filename=tar_path.name,
                    window_start=ws,
                    window_end=we,
                    slug=slug,
                    status=status,
                    strike_price_k=k_val,
                    k_source=k_src,
                    winner=str(winner) if winner else None,
                    final_price=final_price,
                    chainlink_ticks=cl_ticks,
                    chainlink_twap_ticks=cl_twap_ticks,
                    binance_ticks=bn_ticks,
                    market_events=mkt_events,
                    rows_emitted=n_rows,
                ),
                columns=columns,
            )
    except Exception as exc:
        return ParsedWindowStream(
            manifest=WindowManifestRecord(
                filename=tar_path.name,
                window_start=fallback_ws,
                window_end=fallback_ws + 300 if fallback_ws else 0,
                slug=f"btc-updown-5m-{fallback_ws}" if fallback_ws else tar_path.name,
                status="CORRUPT_ARCHIVE",
                strike_price_k=0.0,
                k_source="none",
                winner=None,
                final_price=None,
                chainlink_ticks=0,
                chainlink_twap_ticks=0,
                binance_ticks=0,
                market_events=0,
                rows_emitted=0,
                error=str(exc),
            ),
            columns={},
        )


def _allocate_flat_columns(n_rows: int) -> Dict[str, np.ndarray]:
    cols: Dict[str, np.ndarray] = {
        "window_start": np.zeros(n_rows, dtype=np.int64),
        "timestamp_ms": np.zeros(n_rows, dtype=np.int64),
        "elapsed_sec": np.zeros(n_rows, dtype=np.float32),
        "cl_spot": np.full(n_rows, np.nan, dtype=np.float64),
        "cl_twap_60s": np.full(n_rows, np.nan, dtype=np.float64),
        "bn_spot": np.full(n_rows, np.nan, dtype=np.float64),
        "bn_qty": np.zeros(n_rows, dtype=np.float32),
        "bn_buy_qty": np.zeros(n_rows, dtype=np.float32),
        "bn_sell_qty": np.zeros(n_rows, dtype=np.float32),
        "bn_trades": np.zeros(n_rows, dtype=np.int32),
        "up_last_trade_price": np.full(n_rows, np.nan, dtype=np.float32),
        "down_last_trade_price": np.full(n_rows, np.nan, dtype=np.float32),
    }
    for col_name in L2_BOOK_COLUMNS:
        fill_val = np.nan if "_p" in col_name else 0.0
        cols[col_name] = np.full(n_rows, fill_val, dtype=np.float32)
    return cols


def _resample_events_to_flat_columns(
    window_start: int,
    window_end: int,
    tokens: Dict[str, str],
    events: List[Tuple[int, int, str, Any]],
    interval_ms: int,
) -> Dict[str, np.ndarray]:
    """Replay sorted events onto uniform grid boundaries inside [window_start, window_end]."""
    start_ms = window_start * 1000
    end_ms = window_end * 1000
    grid_ms = list(range(start_ms, end_ms + 1, interval_ms))
    n_rows = len(grid_ms)
    cols = _allocate_flat_columns(n_rows)

    events.sort(key=lambda e: (e[0], e[1]))
    books: Dict[str, TokenOrderBook] = {
        "Up": TokenOrderBook(str(tokens.get("Up", "up_token"))),
        "Down": TokenOrderBook(str(tokens.get("Down", "down_token"))),
    }
    token_to_side = {
        str(tokens.get("Up", "up_token")): "Up",
        str(tokens.get("Down", "down_token")): "Down",
    }
    last_trades: Dict[str, float] = {"Up": math.nan, "Down": math.nan}

    cl_spot = math.nan
    cl_twap = math.nan
    bn_spot = math.nan

    ev_idx = 0
    n_events = len(events)

    for row_idx, g_ms in enumerate(grid_ms):
        bin_qty = 0.0
        bin_buy = 0.0
        bin_sell = 0.0
        bin_trades = 0

        while ev_idx < n_events and events[ev_idx][0] <= g_ms:
            ts_ms, _, kind, payload = events[ev_idx]
            ev_idx += 1
            if kind == "cl":
                cl_spot = float(payload)
            elif kind == "twap":
                cl_twap = float(payload)
            elif kind == "bn":
                p, q, bq, sq, ntr = payload
                bn_spot = float(p)
                bin_qty += float(q)
                bin_buy += float(bq)
                bin_sell += float(sq)
                bin_trades += int(ntr)
            elif kind == "mkt":
                _apply_market_payload(payload, books, token_to_side, last_trades, ts_ms / 1000.0)

        cols["window_start"][row_idx] = window_start
        cols["timestamp_ms"][row_idx] = g_ms
        cols["elapsed_sec"][row_idx] = np.float32((g_ms - start_ms) / 1000.0)
        cols["cl_spot"][row_idx] = cl_spot
        cols["cl_twap_60s"][row_idx] = cl_twap
        cols["bn_spot"][row_idx] = bn_spot
        cols["bn_qty"][row_idx] = np.float32(bin_qty)
        cols["bn_buy_qty"][row_idx] = np.float32(bin_buy)
        cols["bn_sell_qty"][row_idx] = np.float32(bin_sell)
        cols["bn_trades"][row_idx] = np.int32(bin_trades)
        cols["up_last_trade_price"][row_idx] = np.float32(last_trades["Up"])
        cols["down_last_trade_price"][row_idx] = np.float32(last_trades["Down"])
        _fill_l2_side_levels(books["Up"], cols, row_idx, "up")
        _fill_l2_side_levels(books["Down"], cols, row_idx, "down")

    return cols
