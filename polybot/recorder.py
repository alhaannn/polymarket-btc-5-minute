"""
24/7 Lossless Data Recorder for Polymarket BTC 5-minute Up/Down markets.
Records raw Chainlink ticks, Binance trades, and CLOB order book updates in JSONL.
Rotates and compresses past windows into .tar.gz archives with manifest tracking.
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import shutil
import tarfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from polybot.config import PolybotConfig, RecorderConfig
from polybot.feeds.binance import BinanceFeed
from polybot.feeds.clob_ws import CLOBOrderBookFeed
from polybot.feeds.health import FeedHealthTracker
from polybot.feeds.rtds import RTDSFeed
from polybot.gamma import PolymarketClient
from polybot.s3_billing import (
    DEFAULT_AWS_REGION,
    DEFAULT_S3_BUCKET,
    estimate_s3_monthly_bill,
    scan_s3_bucket_usage,
)

log = logging.getLogger("polybot.recorder")


import queue
import threading


class WindowWriter:
    """High-performance non-blocking batch writer for a 5-minute window."""

    def __init__(self, window_dir: Path):
        self.window_dir = window_dir
        self.window_dir.mkdir(parents=True, exist_ok=True)

        self.chainlink_path = self.window_dir / "chainlink.jsonl"
        self.binance_path = self.window_dir / "binance.jsonl"
        self.market_path = self.window_dir / "market.jsonl"
        self.metadata_path = self.window_dir / "metadata.json"
        self.resolution_path = self.window_dir / "resolution.json"

        self._queue: queue.Queue = queue.Queue(maxsize=200000)
        self._stop_event = threading.Event()
        self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True, name="WindowWriterWorker")
        self._worker_thread.start()

    def _worker_loop(self) -> None:
        with open(self.chainlink_path, "a", encoding="utf-8") as f_cl, \
             open(self.binance_path, "a", encoding="utf-8") as f_bn, \
             open(self.market_path, "a", encoding="utf-8") as f_mkt:

            files = {
                "chainlink": f_cl,
                "binance": f_bn,
                "market": f_mkt,
            }

            last_flush = time.time()
            batch_count = 0

            while not self._stop_event.is_set() or not self._queue.empty():
                try:
                    item = self._queue.get(timeout=0.25)
                except queue.Empty:
                    item = None

                if item is not None:
                    feed_type, line = item
                    target_file = files.get(feed_type)
                    if target_file:
                        target_file.write(line if line.endswith("\n") else line + "\n")
                        batch_count += 1
                    self._queue.task_done()

                now = time.time()
                # Batch flush every 0.5 seconds or every 250 items
                if batch_count >= 250 or (now - last_flush >= 0.5 and batch_count > 0):
                    for f in files.values():
                        f.flush()
                    batch_count = 0
                    last_flush = now

            # Ensure final flush on shutdown
            for f in files.values():
                f.flush()

    def write_chainlink(self, tick: Any) -> None:
        line = tick if isinstance(tick, str) else json.dumps(tick)
        try:
            self._queue.put_nowait(("chainlink", line))
        except queue.Full:
            log.warning("Writer queue full for chainlink tick")

    def write_binance(self, tick: Any) -> None:
        line = tick if isinstance(tick, str) else json.dumps(tick)
        try:
            self._queue.put_nowait(("binance", line))
        except queue.Full:
            log.warning("Writer queue full for binance tick")

    def write_market(self, event: Any) -> None:
        line = event if isinstance(event, str) else json.dumps(event)
        try:
            self._queue.put_nowait(("market", line))
        except queue.Full:
            log.warning("Writer queue full for market event")

    def write_metadata(self, metadata: Dict[str, Any]) -> None:
        with open(self.metadata_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f, indent=2)

    def write_resolution(self, resolution: Dict[str, Any]) -> None:
        with open(self.resolution_path, "w", encoding="utf-8") as f:
            json.dump(resolution, f, indent=2)

    def close(self) -> None:
        self._stop_event.set()
        if self._worker_thread.is_alive():
            self._worker_thread.join(timeout=3.0)



class MarketRecorder:
    """24/7 background recorder orchestrating feeds and multi-window rotation."""

    def __init__(self, config: Optional[PolybotConfig] = None):
        self.config = config or PolybotConfig()
        self.client = PolymarketClient(
            gamma_url=self.config.feeds.gamma_rest_url,
            clob_url=self.config.feeds.clob_rest_url,
        )
        self.health = FeedHealthTracker(
            max_staleness_sec=self.config.feeds.max_feed_staleness_sec,
            max_divergence_pct=self.config.feeds.max_divergence_pct,
        )

        self.rtds_feed = RTDSFeed(
            ws_url=self.config.feeds.rtds_ws_url,
            ping_interval_sec=self.config.feeds.rtds_ping_interval_sec,
            on_tick=self._on_chainlink_tick,
            on_twap_tick=self._on_chainlink_twap_tick,
            clob_rest_url=self.config.feeds.clob_rest_url,
        )
        self.binance_feed = BinanceFeed(
            ws_url=self.config.feeds.binance_ws_url,
            on_tick=self._on_binance_tick,
        )
        self.clob_feed = CLOBOrderBookFeed(
            ws_url=self.config.feeds.clob_ws_url,
            rest_client=self.client,
            on_raw_message=self._on_clob_message,
        )

        self.current_window_start: Optional[int] = None
        self.current_writer: Optional[WindowWriter] = None
        self.current_metadata: Optional[Dict[str, Any]] = None
        self.strike_price_K: Optional[float] = None

        self._pending_resolutions: List[Dict[str, Any]] = []
        self._running = False
        self.auto_stop_requested = False
        self.stop_reason: Optional[str] = None
        self._started_at_ts: Optional[float] = None
        self._orchestrator_task: Optional[asyncio.Task] = None
        self._bn_bucket: Optional[Dict[str, Any]] = None

        # Lightweight O(1) telemetry counters for recorder dashboard
        self._bn_raw_events: int = 0
        self._bn_bucket_flushes: int = 0
        self._clob_raw_events: int = 0
        self._clob_kept_events: int = 0
        self._clob_last_event_ts: Optional[float] = None
        self._window_cl_ticks: int = 0
        self._window_bn_ticks: int = 0
        self._window_bn_buckets: int = 0
        self._window_mkt_events: int = 0
        self._stop_callback: Optional[Callable[[], None]] = None
        self._disk_stats_cache: Dict[str, Any] = {}
        self._disk_stats_cached_ts: float = 0.0
        self._s3_status_cache: Dict[str, Any] = {}
        self._s3_status_cached_ts: float = 0.0
        self._s3_live_cache: Dict[str, Any] = {}
        self._s3_live_cached_ts: float = 0.0
        self._s3_live_ttl_sec: float = 300.0
        self._s3_live_error: str = ""
        self._log_buffer: collections.deque = collections.deque(maxlen=150)
        self._log_handler: Optional[logging.Handler] = None

    def _refresh_s3_live_usage_cache(
        self,
        force: bool = False,
        s3_client: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Queries AWS S3 across all bucket prefixes (using EC2 IAM role / env credentials)
        to keep total S3 space consumed and estimated monthly bill live (300s TTL).
        """
        now_ts = time.time()
        if (
            not force
            and self._s3_live_cache
            and (now_ts - self._s3_live_cached_ts) < self._s3_live_ttl_sec
        ):
            return dict(self._s3_live_cache)

        bucket = os.getenv("S3_ARCHIVE_BUCKET", DEFAULT_S3_BUCKET)
        region = os.getenv("AWS_REGION", DEFAULT_AWS_REGION)
        days_observed = int((self._s3_status_cache or {}).get("days_recorded", 0) or 0)
        try:
            live = scan_s3_bucket_usage(
                bucket=bucket,
                region=region,
                s3_client=s3_client,
                days_observed=days_observed,
            )
            self._s3_live_cache = live
            self._s3_live_cached_ts = time.time()
            self._s3_live_error = ""
            # Invalidate merged 10s snapshot cache so UI reflects refreshed S3 numbers immediately
            self._s3_status_cached_ts = 0.0
            return dict(live)
        except Exception as exc:
            self._s3_live_cached_ts = now_ts
            self._s3_live_error = str(exc)[:180]
            return dict(self._s3_live_cache)

    def _get_s3_backup_status(self) -> Dict[str, Any]:
        """Reads S3 sync ledger from data/s3_sync_status.json and overlays live S3 bucket usage & bill."""
        now_ts = time.time()
        if self._s3_status_cache and (now_ts - self._s3_status_cached_ts) < 10.0:
            return self._s3_status_cache

        status_path = self.config.recorder.data_dir / "s3_sync_status.json"
        default_bucket = os.getenv("S3_ARCHIVE_BUCKET", DEFAULT_S3_BUCKET)
        default_region = os.getenv("AWS_REGION", DEFAULT_AWS_REGION)
        default_payload: Dict[str, Any] = {
            "overall_status": "NOT_RUN",
            "bucket": default_bucket,
            "region": default_region,
            "last_run_ist": "--",
            "uploaded_new_count": 0,
            "verified_total_count": 0,
            "failed_count": 0,
            "corrupt_count": 0,
            "db_ok_count": 0,
            "db_total_count": 0,
            "s3_total_bytes": 0,
            "s3_total_gb": 0.0,
            "s3_raw_gb": 0.0,
            "s3_dbs_mb": 0.0,
            "s3_research_mb": 0.0,
            "s3_status_mb": 0.0,
            "s3_total_objects": 0,
            "days_recorded": 0,
            "days_complete": 0,
            "days_failed": 0,
            "prune_enabled": False,
            "prune_hours": 48.0,
            "telegram_sent": False,
            "days_history": [],
            "live_s3_source": "ledger_json",
            "live_s3_checked_ts": None,
            "live_s3_error": "",
        }
        try:
            if status_path.exists():
                raw = json.loads(status_path.read_text(encoding="utf-8"))
                raw.pop("verified_cache", None)
                default_payload.update(raw)
        except Exception as exc:
            default_payload["overall_status"] = "READ_ERROR"
            default_payload["error"] = str(exc)

        if self._s3_live_cache:
            for key in (
                "bucket",
                "region",
                "s3_total_bytes",
                "s3_total_gb",
                "s3_raw_gb",
                "s3_dbs_mb",
                "s3_research_mb",
                "s3_status_mb",
                "s3_total_objects",
                "s3_bill_estimate",
            ):
                if key in self._s3_live_cache:
                    default_payload[key] = self._s3_live_cache[key]
            live_prefixes = self._s3_live_cache.get("prefixes") or self._s3_live_cache.get("s3_prefixes")
            if live_prefixes is not None:
                default_payload["s3_prefixes"] = live_prefixes
            default_payload["live_s3_source"] = "s3_live"
            default_payload["live_s3_checked_ts"] = self._s3_live_cache.get("fetched_at_ts")
            days_obs = int(default_payload.get("days_recorded", 0) or 0)
            raw_bytes = int((default_payload.get("s3_prefixes") or {}).get("raw", {}).get("bytes", 0) or 0)
            default_payload["s3_bill_estimate"] = estimate_s3_monthly_bill(
                total_bytes=int(default_payload.get("s3_total_bytes", 0) or 0),
                total_objects=int(default_payload.get("s3_total_objects", 0) or 0),
                raw_bytes=raw_bytes,
                days_observed=days_obs,
                region=str(default_payload.get("region") or default_region),
            )
        elif not default_payload.get("s3_bill_estimate"):
            total_bytes = int(default_payload.get("s3_total_bytes", 0) or 0)
            if total_bytes <= 0 and float(default_payload.get("s3_total_gb", 0.0) or 0.0) > 0:
                total_bytes = int(float(default_payload["s3_total_gb"]) * (1024 ** 3))
            default_payload["s3_bill_estimate"] = estimate_s3_monthly_bill(
                total_bytes=total_bytes,
                total_objects=int(
                    default_payload.get("s3_total_objects")
                    or default_payload.get("verified_total_count")
                    or 0
                ),
                raw_bytes=int(float(default_payload.get("s3_raw_gb") or default_payload.get("s3_total_gb") or 0.0) * (1024 ** 3)),
                days_observed=int(default_payload.get("days_recorded", 0) or 0),
                region=str(default_payload.get("region") or default_region),
            )

        if self._s3_live_error:
            default_payload["live_s3_error"] = self._s3_live_error

        self._s3_status_cache = default_payload
        self._s3_status_cached_ts = now_ts
        return default_payload

    def _on_chainlink_tick(self, tick: Dict[str, Any]) -> None:
        price = tick["price"]
        ts_ms = tick["timestamp_ms"]
        gap = self.health.record_tick("chainlink", price, ts_ms)
        if gap and self.current_writer:
            self.current_writer.write_chainlink({
                "received_at_ms": tick["received_at_ms"],
                "event_type": "gap",
                "gap_duration_sec": gap.gap_duration_sec,
                "start_ts_ms": gap.start_ts_ms,
                "end_ts_ms": gap.end_ts_ms,
            })

        if self.strike_price_K is None and price > 0:
            self.strike_price_K = price
            if self.current_metadata and self.current_writer:
                self.current_metadata["K"] = price
                self.current_writer.write_metadata(self.current_metadata)

        if self.current_writer:
            self._window_cl_ticks += 1
            self.current_writer.write_chainlink(tick)

    def _on_chainlink_twap_tick(self, tick: Dict[str, Any]) -> None:
        if self.current_writer:
            self.current_writer.write_chainlink(tick)

    def _flush_binance_bucket(self) -> None:
        """Flushes any buffered 100ms Binance flow bucket to the current writer."""
        if self._bn_bucket and self.current_writer:
            self.current_writer.write_binance(self._bn_bucket)
            self._bn_bucket_flushes += 1
            self._window_bn_buckets += 1
        self._bn_bucket = None

    def _compact_binance_tick(self, tick: Dict[str, Any]) -> None:
        """Coalesces high-frequency Binance sub-trades into compact 100ms buckets while keeping volume & aggressor flow."""
        sample_ms = max(0, int(getattr(self.config.recorder, "binance_sample_ms", 100)))
        raw_trade = tick.get("raw") if isinstance(tick.get("raw"), dict) else {}
        qty = float(raw_trade.get("q") or tick.get("qty") or 0.0)
        is_buyer_maker = bool(raw_trade.get("m", False))
        buy_q = 0.0 if is_buyer_maker else qty
        sell_q = qty if is_buyer_maker else 0.0
        ts_ms = int(tick.get("timestamp_ms") or tick.get("received_at_ms") or int(time.time() * 1000))
        recv_ms = int(tick.get("received_at_ms") or ts_ms)
        price = float(tick["price"])

        if sample_ms <= 0:
            if self.current_writer:
                self.current_writer.write_binance({
                    "received_at_ms": recv_ms,
                    "timestamp_ms": ts_ms,
                    "price": price,
                    "qty": round(qty, 6),
                    "buy_qty": round(buy_q, 6),
                    "sell_qty": round(sell_q, 6),
                    "n": 1,
                })
            return

        b = self._bn_bucket
        if b is None:
            self._bn_bucket = {
                "received_at_ms": recv_ms,
                "timestamp_ms": ts_ms,
                "price": price,
                "qty": round(qty, 6),
                "buy_qty": round(buy_q, 6),
                "sell_qty": round(sell_q, 6),
                "n": 1,
            }
            return

        dt_ms = ts_ms - int(b["timestamp_ms"])
        if dt_ms < sample_ms and abs(price - float(b["price"])) < 1.0:
            b["received_at_ms"] = recv_ms
            b["timestamp_ms"] = ts_ms
            b["price"] = price
            b["qty"] = round(float(b["qty"]) + qty, 6)
            b["buy_qty"] = round(float(b["buy_qty"]) + buy_q, 6)
            b["sell_qty"] = round(float(b["sell_qty"]) + sell_q, 6)
            b["n"] = int(b["n"]) + 1
            return

        self._flush_binance_bucket()
        self._bn_bucket = {
            "received_at_ms": recv_ms,
            "timestamp_ms": ts_ms,
            "price": price,
            "qty": round(qty, 6),
            "buy_qty": round(buy_q, 6),
            "sell_qty": round(sell_q, 6),
            "n": 1,
        }

    def _compact_market_event(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Strips bloated hashes and stale previous-window tokens while retaining books, deltas, and trade prints."""
        recv_ms = event.get("received_at_ms")
        raw = event.get("raw", event)
        active_tokens = set((self.current_metadata or {}).get("tokens", {}).values())

        def _relevant(aid: Optional[str]) -> bool:
            return bool(aid) and (not active_tokens or aid in active_tokens)

        if isinstance(raw, list):
            items = [
                {
                    "asset_id": it["asset_id"],
                    "timestamp": it.get("timestamp"),
                    "bids": it.get("bids", []),
                    "asks": it.get("asks", []),
                }
                for it in raw
                if isinstance(it, dict) and _relevant(it.get("asset_id"))
            ]
            return {"received_at_ms": recv_ms, "raw": items} if items else None

        if isinstance(raw, dict):
            ev_type = raw.get("event_type")
            if ev_type == "book" or ("bids" in raw and "asks" in raw and raw.get("asset_id")):
                aid = raw.get("asset_id")
                if not _relevant(aid):
                    return None
                return {
                    "received_at_ms": recv_ms,
                    "raw": {
                        "event_type": "book",
                        "asset_id": aid,
                        "timestamp": raw.get("timestamp"),
                        "bids": raw.get("bids", []),
                        "asks": raw.get("asks", []),
                    },
                }
            chgs = raw.get("price_changes")
            if chgs:
                compact_chgs = [
                    {
                        "asset_id": c["asset_id"],
                        "price": c.get("price"),
                        "size": c.get("size"),
                        "side": c.get("side", ""),
                        **({"best_bid": c["best_bid"]} if "best_bid" in c else {}),
                        **({"best_ask": c["best_ask"]} if "best_ask" in c else {}),
                    }
                    for c in chgs
                    if isinstance(c, dict) and _relevant(c.get("asset_id"))
                ]
                if compact_chgs:
                    return {
                        "received_at_ms": recv_ms,
                        "raw": {
                            "timestamp": raw.get("timestamp"),
                            "price_changes": compact_chgs,
                        },
                    }
                return None
            if ev_type == "last_trade_price" and _relevant(raw.get("asset_id")):
                return {
                    "received_at_ms": recv_ms,
                    "raw": {
                        "event_type": "last_trade_price",
                        "asset_id": raw["asset_id"],
                        "price": raw.get("price"),
                        "size": raw.get("size"),
                        "side": raw.get("side"),
                        "timestamp": raw.get("timestamp"),
                    },
                }
            return None
        return None

    def _on_binance_tick(self, tick: Dict[str, Any]) -> None:
        price = tick["price"]
        ts_ms = tick["timestamp_ms"]
        gap = self.health.record_tick("binance", price, ts_ms)
        if gap and self.current_writer:
            self.current_writer.write_binance({
                "received_at_ms": tick["received_at_ms"],
                "event_type": "gap",
                "gap_duration_sec": gap.gap_duration_sec,
                "start_ts_ms": gap.start_ts_ms,
                "end_ts_ms": gap.end_ts_ms,
            })

        if self.current_writer:
            self._bn_raw_events += 1
            self._window_bn_ticks += 1
            if getattr(self.config.recorder, "compact_recording", True):
                self._compact_binance_tick(tick)
            else:
                self._bn_bucket_flushes += 1
                self._window_bn_buckets += 1
                self.current_writer.write_binance(tick)

    def _on_clob_message(self, event: Dict[str, Any]) -> None:
        self._clob_last_event_ts = time.time()
        self._clob_raw_events += 1
        if not self.current_writer:
            return
        if getattr(self.config.recorder, "compact_recording", True):
            compact = self._compact_market_event(event)
            if compact is not None:
                self._clob_kept_events += 1
                self._window_mkt_events += 1
                self.current_writer.write_market(compact)
        else:
            self._clob_kept_events += 1
            self._window_mkt_events += 1
            self.current_writer.write_market(event)

    def _check_auto_stop_limits(self, now_ts: Optional[float] = None) -> Optional[str]:
        """Checks max recording duration (hours) and free-disk safety floor (GB)."""
        now_val = time.time() if now_ts is None else now_ts
        max_hrs = float(getattr(self.config.recorder, "max_duration_hours", 0.0) or 0.0)
        if max_hrs > 0 and self._started_at_ts is not None:
            elapsed_hrs = (now_val - self._started_at_ts) / 3600.0
            if elapsed_hrs >= max_hrs:
                return f"Max recording duration reached ({elapsed_hrs:.2f}h >= {max_hrs:.2f}h)"

        min_free_gb = float(getattr(self.config.recorder, "min_free_disk_gb", 0.0) or 0.0)
        if min_free_gb > 0:
            check_path = self.config.recorder.raw_dir
            if not check_path.exists():
                check_path = check_path.parent
            try:
                free_gb = shutil.disk_usage(check_path).free / (1024 ** 3)
                if free_gb < min_free_gb:
                    return f"Free disk {free_gb:.2f} GB dropped below safety floor {min_free_gb:.2f} GB"
            except OSError:
                pass
        return None

    def set_stop_callback(self, callback: Optional[Callable[[], None]]) -> None:
        """Registers callback invoked when graceful shutdown is requested via dashboard."""
        self._stop_callback = callback

    def request_stop(self, reason: str = "Stopped manually from Recorder Dashboard") -> None:
        """Requests graceful recorder shutdown cleanly."""
        self.stop_reason = reason
        self._running = False
        log.warning("Manual recorder stop requested: %s", reason)
        if self._stop_callback:
            self._stop_callback()

    def _attach_log_buffer(self) -> None:
        if self._log_handler is not None:
            return
        recorder_ref = self

        class _RingHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                try:
                    msg = record.getMessage()
                    ts = float(getattr(record, "created", time.time()))
                    from polybot.tz import ist_time_str
                    recorder_ref._log_buffer.appendleft({
                        "ts": ts,
                        "time_ist": ist_time_str(ts),
                        "level": record.levelname,
                        "logger": record.name,
                        "message": msg,
                    })
                except Exception:
                    pass

        handler = _RingHandler(level=logging.INFO)
        logging.getLogger("polybot").addHandler(handler)
        self._log_handler = handler

    def _detach_log_buffer(self) -> None:
        if self._log_handler is not None:
            logging.getLogger("polybot").removeHandler(self._log_handler)
            self._log_handler = None

    def get_recent_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Returns recent buffered recorder log lines (newest first)."""
        return list(self._log_buffer)[:limit]

    async def start(self, started_at_ts: Optional[float] = None) -> None:
        self._running = True
        self.auto_stop_requested = False
        self.stop_reason = None
        self._started_at_ts = float(started_at_ts) if started_at_ts is not None else time.time()
        self.config.recorder.raw_dir.mkdir(parents=True, exist_ok=True)
        self._attach_log_buffer()
        self._refresh_disk_stats_cache(force=True)
        log.info("Starting feeds...")
        await self.rtds_feed.start()
        await self.binance_feed.start()
        await self.clob_feed.start()
        self._orchestrator_task = asyncio.create_task(self._run_orchestrator())

    async def stop(self) -> None:
        log.info("Stopping recorder...")
        self._running = False
        if self._orchestrator_task and not self._orchestrator_task.done():
            self._orchestrator_task.cancel()
        await self.rtds_feed.stop()
        await self.binance_feed.stop()
        await self.clob_feed.stop()
        self._flush_binance_bucket()
        if self.current_writer:
            self.current_writer.close()
        self._detach_log_buffer()

    async def _run_orchestrator(self) -> None:
        last_heartbeat = time.time()
        while self._running:
            try:
                now = int(time.time())
                stop_reason = self._check_auto_stop_limits(now_ts=float(now))
                if stop_reason:
                    self.stop_reason = stop_reason
                    self.auto_stop_requested = True
                    log.warning("Recorder auto-stop triggered: %s", stop_reason)
                    self._flush_binance_bucket()
                    if self.current_writer:
                        self.current_writer.close()
                        self.current_writer = None
                    self._rotate_and_compress()
                    self._running = False
                    break

                window_start = (now // 300) * 300

                if self.current_window_start != window_start:
                    await self._switch_window(window_start)

                await self._check_pending_resolutions()

                if (time.time() - self._disk_stats_cached_ts) >= 15.0:
                    await asyncio.to_thread(self._refresh_disk_stats_cache)

                if (time.time() - self._s3_live_cached_ts) >= self._s3_live_ttl_sec:
                    await asyncio.to_thread(self._refresh_s3_live_usage_cache)

                # Periodic heartbeat every 30 seconds
                if time.time() - last_heartbeat >= 30.0:
                    last_heartbeat = time.time()
                    elapsed = now - (self.current_window_start or now)
                    cl_p = self.health.chainlink.last_price or 0.0
                    bn_p = self.health.binance.last_price or 0.0
                    log.info(
                        "HEARTBEAT | Window %s (t+%ds) | Chainlink: $%.2f (%d ticks) | Binance: $%.2f (%d ticks) | K: %s",
                        self.current_window_start,
                        elapsed,
                        cl_p,
                        self.health.chainlink.tick_count,
                        bn_p,
                        self.health.binance.tick_count,
                        f"${self.strike_price_K:.2f}" if self.strike_price_K else "Pending",
                    )

                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.error("Recorder orchestrator error: %s", e, exc_info=True)
                await asyncio.sleep(2.0)

    async def _switch_window(self, new_window_start: int) -> None:
        log.info("Transitioning to window %d (current=%s)...", new_window_start, self.current_window_start)
        self._flush_binance_bucket()
        # Close current writer
        if self.current_writer and self.current_window_start:
            self.current_writer.close()
            # Queue for resolution polling
            if self.current_metadata:
                self._pending_resolutions.append({
                    "slug": self.current_metadata["slug"],
                    "window_start": self.current_window_start,
                    "window_dir": str(self.config.recorder.raw_dir / str(self.current_window_start)),
                    "check_count": 0,
                    "added_ts": time.time(),
                    "last_check_ts": 0.0,
                })

        self.current_window_start = new_window_start
        self._window_cl_ticks = 0
        self._window_bn_ticks = 0
        self._window_bn_buckets = 0
        self._window_mkt_events = 0
        now_ts = time.time()
        mid_window_join = (now_ts - new_window_start) > 5.0
        self.strike_price_K = self.health.chainlink.last_price

        window_dir = self.config.recorder.raw_dir / str(new_window_start)
        self.current_writer = WindowWriter(window_dir)

        # Discover market metadata without blocking WS event loop
        slug = f"btc-updown-5m-{new_window_start}"
        market_info = None
        for _ in range(5):
            market_info = await asyncio.to_thread(self.client.get_market, new_window_start)
            if market_info:
                break
            await asyncio.sleep(1.5)

        tokens = market_info.get("tokens", {}) if market_info else {}
        self.current_metadata = {
            "slug": slug,
            "window_start": new_window_start,
            "window_end": new_window_start + 300,
            "tokens": tokens,
            "K": self.strike_price_K,
            "mid_window_join": mid_window_join,
            "created_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "discovered": bool(market_info),
        }
        self.current_writer.write_metadata(self.current_metadata)

        if tokens:
            self.clob_feed.track_tokens(tokens)
            log.info("Tracking market %s with tokens: %s", slug, tokens)
        else:
            log.warning("Market tokens not found yet for %s", slug)

    async def _check_pending_resolutions(self, max_wait_sec: float = 1200.0, poll_interval_sec: float = 10.0) -> None:
        """Poll Gamma every ~10s (up to 20 min) for settlement outcomePrices of recently closed windows."""
        now_ts = time.time()
        for item in list(self._pending_resolutions):
            slug = item["slug"]
            added_ts = float(item.get("added_ts") or now_ts)
            if (now_ts - added_ts) > max_wait_sec:
                log.warning("Window %s resolution timed out after %.0fs", slug, now_ts - added_ts)
                self._pending_resolutions.remove(item)
                self._rotate_and_compress()
                continue

            last_chk = float(item.get("last_check_ts") or 0.0)
            if (now_ts - last_chk) < poll_interval_sec:
                continue

            item["last_check_ts"] = now_ts
            item["check_count"] = int(item.get("check_count", 0)) + 1
            winner = await asyncio.to_thread(self.client.get_winner, slug)
            if winner:
                details = self.client.get_last_resolution_details(slug) if hasattr(self.client, "get_last_resolution_details") else {}
                log.info("Resolved %s -> Winner: %s (priceToBeat=%s, finalPrice=%s)", slug, winner, details.get("priceToBeat"), details.get("finalPrice"))
                wdir = Path(item["window_dir"])
                if wdir.exists():
                    res_path = wdir / "resolution.json"
                    res_payload = {
                        "slug": slug,
                        "winner": winner,
                        "resolved_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    }
                    if details.get("priceToBeat") is not None:
                        res_payload["priceToBeat"] = details["priceToBeat"]
                    if details.get("finalPrice") is not None:
                        res_payload["finalPrice"] = details["finalPrice"]
                    with open(res_path, "w", encoding="utf-8") as f:
                        json.dump(res_payload, f, indent=2)
                self._pending_resolutions.remove(item)
                # Rotate and compress
                self._rotate_and_compress()

    def _rotate_and_compress(self) -> None:
        """Compress older completed window folders into .tar.gz and update manifest."""
        raw_dir = self.config.recorder.raw_dir
        manifest_path = self.config.recorder.manifest_file

        manifest: Dict[str, Any] = {"windows": {}}
        if manifest_path.exists():
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        manifest = loaded
            except Exception:
                pass
        if not isinstance(manifest.get("windows"), dict):
            manifest["windows"] = {}

        # Find completed window dirs (never compress active window or windows still awaiting resolution)
        pending_names = {str(p.get("window_start")) for p in self._pending_resolutions}
        if self.current_window_start is not None:
            pending_names.add(str(self.current_window_start))
        subdirs = [d for d in raw_dir.iterdir() if d.is_dir() and d.name.isdigit()]
        subdirs.sort(key=lambda x: int(x.name))

        # Keep at least max_uncompressed_windows uncompressed
        to_compress = [
            d for d in subdirs[:-self.config.recorder.max_uncompressed_windows]
            if d.name not in pending_names
        ]
        for sdir in to_compress:
            w_start = sdir.name
            tar_path = raw_dir / f"{w_start}.tar.gz"
            if not tar_path.exists() or tar_path.stat().st_size == 0:
                log.info("Compressing window %s into %s...", w_start, tar_path.name)
                with tarfile.open(tar_path, "w:gz") as tar:
                    tar.add(sdir, arcname=sdir.name)

            # Read resolution if available
            res_file = sdir / "resolution.json"
            winner = None
            if res_file.exists():
                try:
                    with open(res_file, "r", encoding="utf-8") as rf:
                        winner = json.load(rf).get("winner")
                except Exception:
                    pass

            if w_start not in manifest["windows"]:
                manifest["windows"][w_start] = {
                    "archive": tar_path.name,
                    "compressed_at": time.time(),
                    "winner": winner,
                }
            # Remove uncompressed directory once valid tar exists
            if tar_path.exists() and tar_path.stat().st_size > 0:
                shutil.rmtree(sdir, ignore_errors=True)

        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        self._refresh_disk_stats_cache(force=True)

    def _refresh_disk_stats_cache(self, force: bool = False) -> Dict[str, Any]:
        """Refreshes cached disk usage, raw folder footprint, and recent window list (throttled to 15s)."""
        now_ts = time.time()
        if not force and self._disk_stats_cache and (now_ts - self._disk_stats_cached_ts) < 15.0:
            return self._disk_stats_cache

        raw_dir = self.config.recorder.raw_dir
        manifest_path = self.config.recorder.manifest_file
        disk_info: Dict[str, Any] = {
            "disk_total_gb": 0.0,
            "disk_used_gb": 0.0,
            "disk_free_gb": 0.0,
            "disk_used_pct": 0.0,
        }
        try:
            check_path = raw_dir if raw_dir.exists() else raw_dir.parent
            du = shutil.disk_usage(check_path)
            gib = float(1024 ** 3)
            disk_info = {
                "disk_total_gb": round(du.total / gib, 2),
                "disk_used_gb": round(du.used / gib, 2),
                "disk_free_gb": round(du.free / gib, 2),
                "disk_used_pct": round((du.used / du.total) * 100.0, 1) if du.total > 0 else 0.0,
            }
        except OSError:
            pass

        manifest_windows: Dict[str, Any] = {}
        if manifest_path.exists():
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict) and isinstance(loaded.get("windows"), dict):
                        manifest_windows = loaded["windows"]
            except Exception:
                pass

        raw_bytes = 0
        tar_bytes = 0
        tar_count = 0
        uncompressed_dirs: List[Path] = []
        tar_sizes_kb: Dict[str, float] = {}

        if raw_dir.exists():
            try:
                for entry in raw_dir.iterdir():
                    if entry.is_file():
                        sz = entry.stat().st_size
                        raw_bytes += sz
                        if entry.name.endswith(".tar.gz"):
                            tar_bytes += sz
                            tar_count += 1
                            tar_sizes_kb[entry.name[:-7]] = round(sz / 1024.0, 1)
                    elif entry.is_dir() and entry.name.isdigit():
                        uncompressed_dirs.append(entry)
                        for subf in entry.iterdir():
                            if subf.is_file():
                                raw_bytes += subf.stat().st_size
            except OSError:
                pass

        pending_map = {str(p.get("window_start")): p for p in self._pending_resolutions}
        from polybot.tz import ist_datetime_str

        windows_by_ts: Dict[int, Dict[str, Any]] = {}
        for w_str, meta in manifest_windows.items():
            if not str(w_str).isdigit():
                continue
            w_ts = int(w_str)
            size_kb = tar_sizes_kb.get(str(w_str))
            windows_by_ts[w_ts] = {
                "window_start": w_ts,
                "slug": f"btc-updown-5m-{w_ts}",
                "time_ist": ist_datetime_str(w_ts, "%m-%d %H:%M IST"),
                "status": "COMPRESSED",
                "winner": meta.get("winner"),
                "size_kb": size_kb,
                "files": {"cl": True, "bn": True, "mkt": True, "meta": True, "res": meta.get("winner") is not None},
            }

        for udir in uncompressed_dirs:
            w_ts = int(udir.name)
            try:
                dir_kb = round(sum(f.stat().st_size for f in udir.iterdir() if f.is_file()) / 1024.0, 1)
            except OSError:
                dir_kb = 0.0
            winner = None
            res_file = udir / "resolution.json"
            if res_file.exists():
                try:
                    with open(res_file, "r", encoding="utf-8") as rf:
                        winner = json.load(rf).get("winner")
                except Exception:
                    pass
            if self.current_window_start == w_ts:
                w_status = "RECORDING"
            elif str(w_ts) in pending_map:
                w_status = "PENDING_RES"
            else:
                w_status = "UNCOMPRESSED"
            windows_by_ts[w_ts] = {
                "window_start": w_ts,
                "slug": f"btc-updown-5m-{w_ts}",
                "time_ist": ist_datetime_str(w_ts, "%m-%d %H:%M IST"),
                "status": w_status,
                "winner": winner,
                "size_kb": dir_kb,
                "files": {
                    "cl": (udir / "chainlink.jsonl").exists(),
                    "bn": (udir / "binance.jsonl").exists(),
                    "mkt": (udir / "market.jsonl").exists(),
                    "meta": (udir / "metadata.json").exists(),
                    "res": res_file.exists(),
                },
            }

        recent_windows = [windows_by_ts[k] for k in sorted(windows_by_ts.keys(), reverse=True)[:50]]
        avg_tar_kb = round((tar_bytes / 1024.0) / tar_count, 1) if tar_count > 0 else None
        projected_7d_gb = round((2016 * avg_tar_kb) / (1024.0 * 1024.0), 2) if avg_tar_kb is not None else None

        self._disk_stats_cache = {
            **disk_info,
            "raw_dir_mb": round(raw_bytes / (1024.0 * 1024.0), 2),
            "compressed_windows": tar_count,
            "uncompressed_windows": len(uncompressed_dirs),
            "total_windows_captured": len(windows_by_ts),
            "avg_window_tar_kb": avg_tar_kb,
            "projected_7d_gb": projected_7d_gb,
            "recent_windows": recent_windows,
            "cached_at_ts": now_ts,
        }
        self._disk_stats_cached_ts = now_ts
        return self._disk_stats_cache

    def get_dashboard_snapshot(self) -> Dict[str, Any]:
        """Returns lightweight JSON-serializable telemetry snapshot for the Recorder Dashboard."""
        from polybot.tz import format_duration, ist_datetime_str, ist_time_str

        now_ts = time.time()
        disk_stats = self._refresh_disk_stats_cache(force=False)

        max_hrs = float(getattr(self.config.recorder, "max_duration_hours", 0.0) or 0.0)
        min_free_gb = float(getattr(self.config.recorder, "min_free_disk_gb", 0.0) or 0.0)
        elapsed_sec = max(0.0, now_ts - self._started_at_ts) if self._started_at_ts else 0.0
        elapsed_hrs = elapsed_sec / 3600.0

        remaining_sec: Optional[float] = None
        stop_eta_ist: Optional[str] = None
        progress_pct: Optional[float] = None
        if max_hrs > 0 and self._started_at_ts is not None:
            target_ts = self._started_at_ts + (max_hrs * 3600.0)
            remaining_sec = max(0.0, target_ts - now_ts)
            stop_eta_ist = ist_datetime_str(target_ts, "%Y-%m-%d %H:%M IST")
            progress_pct = min(100.0, round((elapsed_hrs / max_hrs) * 100.0, 2))

        cl_price = self.health.chainlink.last_price
        bn_price = self.health.binance.last_price
        basis_usd = round(bn_price - cl_price, 2) if (cl_price is not None and bn_price is not None) else None
        basis_pct = round(((bn_price - cl_price) / cl_price) * 100.0, 4) if (cl_price and bn_price is not None) else None

        cl_stale = self.health.get_staleness_sec("chainlink", now_ts=now_ts)
        bn_stale = self.health.get_staleness_sec("binance", now_ts=now_ts)
        clob_stale = max(0.0, now_ts - self._clob_last_event_ts) if self._clob_last_event_ts else float("inf")
        healthy, health_reason = self.health.is_healthy(now_ts=now_ts)

        up_bid = self.clob_feed.get_effective_bid("Up")
        up_ask = self.clob_feed.get_effective_ask("Up")
        dn_bid = self.clob_feed.get_effective_bid("Down")
        dn_ask = self.clob_feed.get_effective_ask("Down")

        w_start = self.current_window_start
        w_elapsed = max(0, int(now_ts) - w_start) if w_start else 0
        w_remaining = max(0, 300 - w_elapsed) if w_start else 0
        queue_size = self.current_writer._queue.qsize() if self.current_writer else 0

        status = "STOPPED"
        if self.auto_stop_requested:
            status = "AUTO_STOPPED"
        elif self._running:
            status = "RECORDING"

        pending_list = [
            {
                "slug": p.get("slug"),
                "waiting_sec": round(max(0.0, now_ts - float(p.get("added_ts") or now_ts)), 1),
                "check_count": int(p.get("check_count", 0)),
            }
            for p in self._pending_resolutions
        ]

        bn_ratio = round(self._bn_raw_events / self._bn_bucket_flushes, 1) if self._bn_bucket_flushes > 0 else 1.0
        clob_kept_pct = round((self._clob_kept_events / self._clob_raw_events) * 100.0, 1) if self._clob_raw_events > 0 else 100.0

        return {
            "status": status,
            "stop_reason": self.stop_reason,
            "server_time_ist": ist_time_str(now_ts),
            "compact_recording": bool(getattr(self.config.recorder, "compact_recording", True)),
            "binance_sample_ms": int(getattr(self.config.recorder, "binance_sample_ms", 100)),
            "session": {
                "started_at_ts": self._started_at_ts,
                "started_at_ist": ist_datetime_str(self._started_at_ts, "%Y-%m-%d %H:%M IST") if self._started_at_ts else None,
                "elapsed_hrs": round(elapsed_hrs, 2),
                "elapsed_formatted": format_duration(elapsed_sec),
                "max_duration_hours": max_hrs,
                "remaining_formatted": format_duration(remaining_sec) if remaining_sec is not None else "Unlimited",
                "stop_eta_ist": stop_eta_ist,
                "progress_pct": progress_pct,
                "min_free_disk_gb": min_free_gb,
            },
            "window": {
                "window_start": w_start,
                "slug": (self.current_metadata or {}).get("slug") or (f"btc-updown-5m-{w_start}" if w_start else None),
                "elapsed_sec": min(300, w_elapsed),
                "remaining_sec": w_remaining,
                "strike_K": self.strike_price_K,
                "discovered": bool((self.current_metadata or {}).get("discovered", False)),
                "cl_ticks": self._window_cl_ticks,
                "bn_ticks": self._window_bn_ticks,
                "bn_buckets": self._window_bn_buckets,
                "mkt_events": self._window_mkt_events,
                "writer_queue_size": queue_size,
                "writer_queue_max": 200000,
            },
            "market": {
                "chainlink_price": cl_price,
                "binance_price": bn_price,
                "basis_usd": basis_usd,
                "basis_pct": basis_pct,
                "up_bid": up_bid,
                "up_ask": up_ask,
                "up_spread": round(up_ask - up_bid, 4) if (up_bid is not None and up_ask is not None) else None,
                "down_bid": dn_bid,
                "down_ask": dn_ask,
                "down_spread": round(dn_ask - dn_bid, 4) if (dn_bid is not None and dn_ask is not None) else None,
            },
            "feeds": {
                "overall_healthy": healthy,
                "health_reason": health_reason,
                "chainlink": {
                    "ticks": self.health.chainlink.tick_count,
                    "staleness_ms": round(cl_stale * 1000.0, 0) if cl_stale != float("inf") else None,
                    "gaps": len(self.health.chainlink.gaps),
                },
                "binance": {
                    "raw_ticks": self._bn_raw_events,
                    "buckets_written": self._bn_bucket_flushes,
                    "compression_ratio": bn_ratio,
                    "staleness_ms": round(bn_stale * 1000.0, 0) if bn_stale != float("inf") else None,
                    "gaps": len(self.health.binance.gaps),
                },
                "clob": {
                    "connected": bool(getattr(self.clob_feed, "_ws_connected", False)),
                    "raw_events": self._clob_raw_events,
                    "kept_events": self._clob_kept_events,
                    "kept_pct": clob_kept_pct,
                    "staleness_ms": round(clob_stale * 1000.0, 0) if clob_stale != float("inf") else None,
                },
            },
            "storage": disk_stats,
            "pending_resolutions": pending_list,
            "s3_backup": self._get_s3_backup_status(),
        }
