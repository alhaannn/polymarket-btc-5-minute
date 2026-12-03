"""
Historical data loader for backtesting.
Reads and merges raw ticks from both polybot JSONL archives and
open-source polyticker directories into a chronological event stream.
"""
from __future__ import annotations

import json
import logging
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple

log = logging.getLogger("polybot.backtest.loader")


@dataclass
class BacktestEvent:
    timestamp_sec: float
    event_type: str  # "chainlink", "binance", "market"
    payload: Dict[str, Any]


@dataclass
class WindowData:
    slug: str
    window_start: int
    window_end: int
    tokens: Dict[str, str]  # {"Up": ..., "Down": ...}
    strike_price_K: float
    winner: Optional[str]
    events: List[BacktestEvent] = field(default_factory=list)


class WindowDataLoader:
    """Discovers and parses recorded window folders and .tar.gz archives."""

    def __init__(self, raw_data_dir: Path | str = Path("data/raw")):
        self.raw_data_dir = Path(raw_data_dir)

    def discover_windows(self) -> List[Path]:
        """Finds all window directories and .tar.gz archives, sorted chronologically."""
        if not self.raw_data_dir.exists():
            return []

        entries: List[Tuple[int, Path]] = []
        for p in self.raw_data_dir.iterdir():
            name = p.name
            if p.is_dir() and name.isdigit():
                entries.append((int(name), p))
            elif p.is_file() and name.endswith(".tar.gz"):
                stem = name[:-7]
                if stem.isdigit():
                    entries.append((int(stem), p))

        entries.sort(key=lambda x: x[0])
        return [p for _, p in entries]

    @staticmethod
    def _compact_market_raw(raw: Any) -> Any:
        """Retains only orderbook snapshot/delta fields required by BacktestEngine to keep RAM minimal."""
        if isinstance(raw, list):
            items = [
                {
                    "asset_id": item["asset_id"],
                    "bids": item.get("bids", []),
                    "asks": item.get("asks", []),
                }
                for item in raw
                if isinstance(item, dict) and item.get("asset_id")
            ]
            return items if items else None
        if isinstance(raw, dict):
            if raw.get("event_type") == "book" or ("bids" in raw and "asks" in raw and raw.get("asset_id")):
                return {
                    "event_type": "book",
                    "asset_id": raw["asset_id"],
                    "bids": raw.get("bids", []),
                    "asks": raw.get("asks", []),
                }
            chgs = raw.get("price_changes")
            if chgs:
                compact_chgs = [
                    {
                        "asset_id": c["asset_id"],
                        "price": c["price"],
                        "size": c["size"],
                        "side": c.get("side", ""),
                    }
                    for c in chgs
                    if isinstance(c, dict) and c.get("asset_id")
                ]
                if compact_chgs:
                    return {"price_changes": compact_chgs}
        return None

    def has_valid_metadata(self, path: Path) -> bool:
        """Lightweight metadata/resolution check (reads only JSON metadata without parsing tick streams)."""
        try:
            meta, res = {}, {}
            has_chainlink = False
            if path.is_dir():
                mf, rf = path / "metadata.json", path / "resolution.json"
                if mf.exists():
                    meta = json.loads(mf.read_text(encoding="utf-8"))
                if rf.exists():
                    res = json.loads(rf.read_text(encoding="utf-8"))
                cf = path / "chainlink.jsonl"
                has_chainlink = cf.exists() and cf.stat().st_size > 0
            elif path.is_file() and path.name.endswith(".tar.gz"):
                found_meta = False
                found_res = False
                with tarfile.open(path, "r:gz") as tar:
                    for m in tar:
                        if m.name.endswith("metadata.json"):
                            f = tar.extractfile(m)
                            if f:
                                meta = json.load(f)
                            found_meta = True
                        elif m.name.endswith("resolution.json"):
                            f = tar.extractfile(m)
                            if f:
                                res = json.load(f)
                            found_res = True
                        elif m.name.endswith("chainlink.jsonl") and m.size > 0:
                            has_chainlink = True
                        if found_meta and found_res:
                            k_early = float(res.get("priceToBeat") or meta.get("K") or 0.0)
                            if not res.get("winner") or k_early > 0 or has_chainlink:
                                break
            else:
                return False
            if not res.get("winner"):
                return False
            k_val = float(res.get("priceToBeat") or meta.get("K") or 0.0)
            return k_val > 0 or has_chainlink
        except Exception:
            return False

    def filter_valid_windows(self, paths: Optional[List[Path]] = None) -> List[Path]:
        """Filters valid resolved windows using an incremental manifest.json cache for .tar.gz archives."""
        target_paths = self.discover_windows() if paths is None else paths
        manifest_path = self.raw_data_dir / "manifest.json"
        cached_entries: Dict[str, Dict[str, Any]] = {}
        if manifest_path.exists():
            try:
                raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(raw_manifest, dict) and isinstance(raw_manifest.get("entries"), dict):
                    cached_entries = raw_manifest["entries"]
            except Exception:
                cached_entries = {}

        valid_paths: List[Path] = []
        dirty = False
        for p in target_paths:
            if p.is_file() and p.name.endswith(".tar.gz"):
                try:
                    st = p.stat()
                    sig_size = int(st.st_size)
                    sig_mtime = round(st.st_mtime, 3)
                except OSError:
                    continue
                cached = cached_entries.get(p.name)
                if (
                    isinstance(cached, dict)
                    and cached.get("size") == sig_size
                    and cached.get("mtime") == sig_mtime
                    and isinstance(cached.get("valid"), bool)
                ):
                    is_valid = cached["valid"]
                else:
                    is_valid = self.has_valid_metadata(p)
                    cached_entries[p.name] = {
                        "size": sig_size,
                        "mtime": sig_mtime,
                        "valid": is_valid,
                    }
                    dirty = True
                if is_valid:
                    valid_paths.append(p)
            else:
                if self.has_valid_metadata(p):
                    valid_paths.append(p)

        if dirty and self.raw_data_dir.exists():
            tmp_path = manifest_path.with_suffix(".json.tmp")
            try:
                tmp_path.write_text(
                    json.dumps({"entries": cached_entries}, indent=2, sort_keys=True),
                    encoding="utf-8",
                )
                tmp_path.replace(manifest_path)
            except Exception as e:
                log.warning("Could not write window manifest %s: %s", manifest_path, e)
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
        return valid_paths

    def load_window(self, path: Path, include_market: bool = True) -> Optional[WindowData]:
        """Loads a single window from an uncompressed directory or .tar.gz archive."""
        if path.is_dir():
            return self._load_from_directory(path, include_market=include_market)
        elif path.is_file() and path.name.endswith(".tar.gz"):
            return self._load_from_tar(path, include_market=include_market)
        return None

    def _load_from_directory(self, dir_path: Path, include_market: bool = True) -> Optional[WindowData]:
        meta_file = dir_path / "metadata.json"
        res_file = dir_path / "resolution.json"

        metadata: Dict[str, Any] = {}
        if meta_file.exists():
            try:
                with open(meta_file, "r", encoding="utf-8") as f:
                    metadata = json.load(f)
            except Exception:
                pass

        resolution: Dict[str, Any] = {}
        if res_file.exists():
            try:
                with open(res_file, "r", encoding="utf-8") as f:
                    resolution = json.load(f)
            except Exception:
                pass

        window_start = int(metadata.get("window_start") or dir_path.name)
        window_end = int(metadata.get("window_end") or window_start + 300)
        slug = metadata.get("slug") or f"btc-updown-5m-{window_start}"
        tokens = metadata.get("tokens") or {}
        winner = resolution.get("winner")

        events: List[BacktestEvent] = []
        first_cl_price: Optional[float] = None

        # Load Chainlink ticks
        cl_file = dir_path / "chainlink.jsonl"
        if cl_file.exists():
            with open(cl_file, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                        if data.get("event_type") == "gap":
                            continue
                        price = float(data.get("price") or data.get("value") or 0.0)
                        ev_type = "chainlink_twap" if data.get("feed") == "chainlink_twap" else "chainlink"
                        if ev_type == "chainlink" and price > 0 and first_cl_price is None:
                            first_cl_price = price
                        ts_ms = int(data.get("timestamp_ms") or data.get("received_at_ms") or data.get("timestamp") or 0)
                        events.append(BacktestEvent(
                            timestamp_sec=ts_ms / 1000.0,
                            event_type=ev_type,
                            payload={"price": price},
                        ))
                    except Exception:
                        continue

        # Load Binance ticks
        bn_file = dir_path / "binance.jsonl"
        if bn_file.exists():
            with open(bn_file, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                        price = float(data.get("price") or data.get("p") or 0.0)
                        ts_ms = int(data.get("timestamp_ms") or data.get("received_at_ms") or data.get("T") or 0)
                        events.append(BacktestEvent(
                            timestamp_sec=ts_ms / 1000.0,
                            event_type="binance",
                            payload={"price": price},
                        ))
                    except Exception:
                        continue

        # Load Market orderbook events
        mkt_file = dir_path / "market.jsonl"
        if include_market and mkt_file.exists():
            with open(mkt_file, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                        raw = self._compact_market_raw(data.get("raw", data))
                        if raw is None:
                            continue
                        orig_raw = data.get("raw", data)
                        ts_val = None
                        if isinstance(orig_raw, list) and orig_raw and isinstance(orig_raw[0], dict):
                            ts_val = orig_raw[0].get("timestamp")
                        elif isinstance(orig_raw, dict):
                            ts_val = orig_raw.get("timestamp")
                        ts_ms = int(data.get("received_at_ms") or ts_val or (window_start * 1000))
                        events.append(BacktestEvent(
                            timestamp_sec=ts_ms / 1000.0,
                            event_type="market",
                            payload={"raw": raw},
                        ))
                    except Exception:
                        continue

        events.sort(key=lambda e: e.timestamp_sec)
        k_val = float(resolution.get("priceToBeat") or metadata.get("K") or first_cl_price or 0.0)

        return WindowData(
            slug=slug,
            window_start=window_start,
            window_end=window_end,
            tokens=tokens,
            strike_price_K=k_val,
            winner=winner,
            events=events,
        )

    def _load_from_tar(self, tar_path: Path, include_market: bool = True) -> Optional[WindowData]:
        """Extracts and parses archive directly in memory."""
        try:
            with tarfile.open(tar_path, "r:gz") as tar:
                # Find metadata and resolution
                meta_data, res_data = {}, {}
                for member in tar.getmembers():
                    if member.name.endswith("metadata.json"):
                        f = tar.extractfile(member)
                        if f:
                            meta_data = json.load(f)
                    elif member.name.endswith("resolution.json"):
                        f = tar.extractfile(member)
                        if f:
                            res_data = json.load(f)

                stem = tar_path.name[:-7]
                window_start = int(meta_data.get("window_start") or stem)
                window_end = int(meta_data.get("window_end") or window_start + 300)
                slug = meta_data.get("slug") or f"btc-updown-5m-{window_start}"
                tokens = meta_data.get("tokens") or {}
                winner = res_data.get("winner")

                events: List[BacktestEvent] = []
                first_cl_price: Optional[float] = None

                for member in tar.getmembers():
                    if member.name.endswith("chainlink.jsonl"):
                        f = tar.extractfile(member)
                        if f:
                            for line in f:
                                line_str = line.decode("utf-8").strip()
                                if not line_str:
                                    continue
                                d = json.loads(line_str)
                                if d.get("event_type") == "gap":
                                    continue
                                price = float(d.get("price") or d.get("value") or 0.0)
                                ev_type = "chainlink_twap" if d.get("feed") == "chainlink_twap" else "chainlink"
                                if ev_type == "chainlink" and price > 0 and first_cl_price is None:
                                    first_cl_price = price
                                ts = int(d.get("timestamp_ms") or d.get("received_at_ms") or 0)
                                events.append(BacktestEvent(ts / 1000.0, ev_type, {"price": price}))
                    elif member.name.endswith("binance.jsonl"):
                        f = tar.extractfile(member)
                        if f:
                            for line in f:
                                line_str = line.decode("utf-8").strip()
                                if not line_str:
                                    continue
                                d = json.loads(line_str)
                                price = float(d.get("price") or d.get("p") or 0.0)
                                ts = int(d.get("timestamp_ms") or d.get("received_at_ms") or d.get("T") or 0)
                                events.append(BacktestEvent(ts / 1000.0, "binance", {"price": price}))
                    elif include_market and member.name.endswith("market.jsonl"):
                        f = tar.extractfile(member)
                        if f:
                            for line in f:
                                line_str = line.decode("utf-8").strip()
                                if not line_str:
                                    continue
                                d = json.loads(line_str)
                                orig_raw = d.get("raw", d)
                                raw = self._compact_market_raw(orig_raw)
                                if raw is None:
                                    continue
                                ts_val = None
                                if isinstance(orig_raw, list) and orig_raw and isinstance(orig_raw[0], dict):
                                    ts_val = orig_raw[0].get("timestamp")
                                elif isinstance(orig_raw, dict):
                                    ts_val = orig_raw.get("timestamp")
                                ts = int(d.get("received_at_ms") or ts_val or (window_start * 1000))
                                events.append(BacktestEvent(ts / 1000.0, "market", {"raw": raw}))

                events.sort(key=lambda e: e.timestamp_sec)
                k_val = float(res_data.get("priceToBeat") or meta_data.get("K") or first_cl_price or 0.0)

                return WindowData(
                    slug=slug,
                    window_start=window_start,
                    window_end=window_end,
                    tokens=tokens,
                    strike_price_K=k_val,
                    winner=winner,
                    events=events,
                )
        except Exception as e:
            log.warning("Failed to load archive %s: %s", tar_path.name, e)
            return None
