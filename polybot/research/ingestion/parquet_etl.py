"""
Streaming Stage-0 Parquet ETL Engine (`B = 100` Windows per Batch).

Converts streamed S3 `.tar.gz` archives directly into flat `float32`/`float64`/`int64`
columnar shards, emits a cryptographic `dataset_manifest.json`, logs corrupt or incomplete
archives to `quarantine_log.jsonl`, and immediately unlinks temporary `.tar.gz` files
after each batch to bound disk footprint.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from polybot.research.ingestion.archive_reader import (
    FLAT_ROW_COLUMNS,
    ParsedWindowStream,
    WindowManifestRecord,
    parse_tar_gz_stream,
)
from polybot.research.ingestion.s3_client import S3ArchiveObject, download_verified_object


@dataclass(frozen=True)
class ETLResult:
    manifest_path: Path
    quarantine_path: Path
    dataset_manifest_sha256: str
    windows_processed: int
    windows_quarantined: int
    shards_written: int
    output_format: str
    temp_tars_deleted: int


def _concatenate_columns(parsed_list: Sequence[ParsedWindowStream]) -> Dict[str, np.ndarray]:
    merged: Dict[str, List[np.ndarray]] = {c: [] for c in FLAT_ROW_COLUMNS}
    for p in parsed_list:
        if not p.columns:
            continue
        for c in FLAT_ROW_COLUMNS:
            merged[c].append(p.columns[c])
    return {
        c: (np.concatenate(arrs) if arrs else np.empty(0))
        for c, arrs in merged.items()
    }


def _parse_tar_worker(args: Tuple[Path, int]) -> Tuple[Optional[ParsedWindowStream], Optional[str]]:
    tar_p, sample_ms = args
    try:
        return parse_tar_gz_stream(tar_p, sample_interval_ms=sample_ms), None
    except Exception as exc:
        return None, str(exc)
def _pyarrow_available() -> bool:
    try:
        import pyarrow  # type: ignore  # noqa: F401
        import pyarrow.parquet  # type: ignore  # noqa: F401
        return True
    except ImportError:
        return False


def build_pyarrow_schema() -> Any:
    """Explicit flat primitive PyArrow schema (zero nested list columns)."""
    import pyarrow as pa  # type: ignore

    fields = []
    for col in FLAT_ROW_COLUMNS:
        if col in ("window_start", "timestamp_ms"):
            fields.append(pa.field(col, pa.int64()))
        elif col == "bn_trades":
            fields.append(pa.field(col, pa.int32()))
        elif col in ("cl_spot", "cl_twap_60s", "bn_spot"):
            fields.append(pa.field(col, pa.float64()))
        else:
            fields.append(pa.field(col, pa.float32()))
    return pa.schema(fields)


def write_flat_shard(
    columns: Dict[str, np.ndarray],
    shard_base_path: Path,
    output_format: str = "auto",
) -> Tuple[Path, str]:
    """
    Write flat column arrays to disk atomically as Parquet (`pyarrow`) or compressed `.npz` fallback
    when `output_format='auto'` and `pyarrow` is absent.
    """
    use_parquet = (output_format == "parquet") or (output_format == "auto" and _pyarrow_available())
    if output_format == "parquet" and not _pyarrow_available():
        raise RuntimeError("output_format='parquet' requested, but pyarrow is not installed.")

    shard_base_path.parent.mkdir(parents=True, exist_ok=True)
    if use_parquet:
        import pyarrow as pa  # type: ignore
        import pyarrow.parquet as pq  # type: ignore

        out_path = shard_base_path.with_suffix(".parquet")
        tmp_path = shard_base_path.with_suffix(".parquet.tmp")
        table = pa.Table.from_pydict({c: columns[c] for c in FLAT_ROW_COLUMNS}, schema=build_pyarrow_schema())
        pq.write_table(table, tmp_path, compression="snappy")
        os.replace(tmp_path, out_path)
        return out_path, "parquet"

    out_path = shard_base_path.with_suffix(".npz")
    tmp_path = shard_base_path.with_suffix(".tmp.npz")
    np.savez_compressed(tmp_path, **{c: columns[c] for c in FLAT_ROW_COLUMNS})
    os.replace(tmp_path, out_path)
    return out_path, "npz"


def _compute_manifest_sha256(windows: Sequence[Dict[str, Any]], shards: Sequence[Dict[str, Any]]) -> str:
    payload = json.dumps({"windows": windows, "shards": shards}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _append_quarantine(quarantine_path: Path, records: Sequence[Dict[str, Any]]) -> None:
    if not records:
        return
    quarantine_path.parent.mkdir(parents=True, exist_ok=True)
    with quarantine_path.open("a", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")


def run_streaming_etl(
    output_dir: Path,
    s3_client: Optional[Any] = None,
    bucket: Optional[str] = None,
    s3_archives: Optional[Sequence[S3ArchiveObject]] = None,
    local_tar_paths: Optional[Sequence[Path]] = None,
    temp_tar_dir: Optional[Path] = None,
    batch_size: int = 100,
    sample_interval_ms: int = 250,
    cleanup_downloaded_tars: bool = True,
    output_format: str = "auto",
    resume: bool = True,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    download_workers: int = 1,
    parse_workers: int = 1,
) -> ETLResult:
    """
    Execute batched Stage-0 streaming ingestion from S3 (or local `.tar.gz` paths) into
    flat feature + L2 shards with resume tracking, quarantine logging, and batch tar cleanup.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    shards_dir = output_dir / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "dataset_manifest.json"
    quarantine_path = output_dir / "quarantine_log.jsonl"
    tmp_dir = Path(temp_tar_dir) if temp_tar_dir else (output_dir / "_tmp_tars")
    tmp_dir.mkdir(parents=True, exist_ok=True)

    existing_windows: Dict[str, Dict[str, Any]] = {}
    existing_shards: List[Dict[str, Any]] = []
    if resume and manifest_path.exists():
        try:
            prev = json.loads(manifest_path.read_text(encoding="utf-8"))
            for w in prev.get("windows", []):
                existing_windows[str(w["filename"])] = w
            existing_shards = list(prev.get("shards", []))
        except Exception:
            existing_windows = {}
            existing_shards = []

    if s3_archives is not None:
        if s3_client is None or not bucket:
            raise ValueError("s3_client and bucket are required when ingesting s3_archives.")
        items: List[Tuple[str, Optional[S3ArchiveObject], Optional[Path]]] = [
            (a.filename, a, None) for a in s3_archives if a.filename not in existing_windows
        ]
    elif local_tar_paths is not None:
        items = [
            (p.name, None, Path(p)) for p in local_tar_paths if Path(p).name not in existing_windows
        ]
    else:
        raise ValueError("Specify either s3_archives or local_tar_paths.")

    batch_len = max(1, int(batch_size))
    shard_idx = len(existing_shards)
    windows_processed = 0
    windows_quarantined = 0
    temp_tars_deleted = 0
    shards_written = 0
    used_format = output_format
    total_items = len(items)
    completed_items = 0
    if progress_callback is not None and total_items > 0:
        progress_callback(0, total_items, "")

    for offset in range(0, len(items), batch_len):
        batch = items[offset : offset + batch_len]
        parsed_valid: List[ParsedWindowStream] = []
        batch_quarantine: List[Dict[str, Any]] = []
        downloaded_temp_paths: List[Path] = []

        try:
            def _download_only(item_tuple: Tuple[str, Optional[S3ArchiveObject], Optional[Path]]) -> Tuple[str, Optional[S3ArchiveObject], Path, Optional[Any]]:
                fname, s3_obj, local_p = item_tuple
                if s3_obj is not None:
                    tar_p = tmp_dir / fname
                    dl = download_verified_object(
                        s3_client=s3_client,
                        bucket=str(bucket),
                        key=s3_obj.key,
                        dest_path=tar_p,
                        expected_size=s3_obj.size_bytes,
                        expected_etag=s3_obj.etag,
                    )
                    return fname, s3_obj, tar_p, dl
                return fname, None, Path(local_p), None  # type: ignore[arg-type]

            dl_workers = max(1, int(download_workers))
            p_workers = max(1, int(parse_workers))
            if dl_workers > 1 and len(batch) > 1:
                dl_list: List[Optional[Tuple[str, Optional[S3ArchiveObject], Path, Optional[Any]]]] = [None] * len(batch)
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(dl_workers, len(batch))) as pool:
                    fut_to_idx = {pool.submit(_download_only, item_tuple): b_idx for b_idx, item_tuple in enumerate(batch)}
                    for fut in concurrent.futures.as_completed(fut_to_idx):
                        dl_list[fut_to_idx[fut]] = fut.result()
                downloaded_items = [x for x in dl_list if x is not None]
            else:
                downloaded_items = [_download_only(item_tuple) for item_tuple in batch]

            parse_indices: List[int] = []
            parse_args: List[Tuple[Path, int]] = []
            parsed_map: Dict[int, Tuple[Optional[ParsedWindowStream], Optional[str]]] = {}
            for b_idx, (fname, s3_obj, tar_p, dl) in enumerate(downloaded_items):
                if s3_obj is not None:
                    downloaded_temp_paths.append(tar_p)
                if dl is not None and dl.status in ("FAILED_INTEGRITY", "FAILED_ERROR"):
                    windows_quarantined += 1
                    batch_quarantine.append(
                        {
                            "filename": fname,
                            "s3_key": s3_obj.key,  # type: ignore[union-attr]
                            "status": dl.status,
                            "error": dl.error,
                        }
                    )
                    completed_items += 1
                    if progress_callback is not None:
                        progress_callback(completed_items, total_items, fname)
                else:
                    parse_indices.append(b_idx)
                    parse_args.append((tar_p, sample_interval_ms))

            if p_workers > 1 and len(parse_args) >= 4:
                with concurrent.futures.ProcessPoolExecutor(max_workers=min(p_workers, len(parse_args))) as p_pool:
                    fut_to_bidx = {p_pool.submit(_parse_tar_worker, pa): parse_indices[k] for k, pa in enumerate(parse_args)}
                    for fut in concurrent.futures.as_completed(fut_to_bidx):
                        b_idx = fut_to_bidx[fut]
                        parsed_map[b_idx] = fut.result()
                        completed_items += 1
                        if progress_callback is not None:
                            progress_callback(completed_items, total_items, downloaded_items[b_idx][0])
            else:
                for b_idx, pa in zip(parse_indices, parse_args):
                    parsed_map[b_idx] = _parse_tar_worker(pa)
                    completed_items += 1
                    if progress_callback is not None:
                        progress_callback(completed_items, total_items, downloaded_items[b_idx][0])

            for b_idx in parse_indices:
                fname, s3_obj, _, _ = downloaded_items[b_idx]
                parsed, parse_err = parsed_map[b_idx]
                if parse_err is not None or parsed is None:
                    raise RuntimeError(parse_err or "empty parse result")

                m_dict = asdict(parsed.manifest)
                if s3_obj is not None:
                    m_dict["s3_key"] = s3_obj.key
                    m_dict["s3_etag"] = s3_obj.etag
                    m_dict["s3_size_bytes"] = s3_obj.size_bytes

                if parsed.manifest.status == "CORRUPT_ARCHIVE":
                    windows_quarantined += 1
                    batch_quarantine.append(m_dict)
                    continue

                if parsed.manifest.rows_emitted > 0:
                    parsed_valid.append(parsed)
                existing_windows[fname] = m_dict
                windows_processed += 1

            _append_quarantine(quarantine_path, batch_quarantine)

            if parsed_valid:
                cols = _concatenate_columns(parsed_valid)
                shard_path, used_format = write_flat_shard(
                    cols,
                    shards_dir / f"shard_{shard_idx:04d}",
                    output_format=output_format,
                )
                row_count = int(len(cols["timestamp_ms"]))
                existing_shards.append(
                    {
                        "shard_file": shard_path.name,
                        "format": used_format,
                        "row_count": row_count,
                        "window_count": len(parsed_valid),
                        "window_start_min": min(p.manifest.window_start for p in parsed_valid),
                        "window_start_max": max(p.manifest.window_start for p in parsed_valid),
                    }
                )
                shard_idx += 1
                shards_written += 1
        finally:
            if cleanup_downloaded_tars:
                for dp in downloaded_temp_paths:
                    if dp.exists():
                        try:
                            dp.unlink()
                            temp_tars_deleted += 1
                        except OSError:
                            pass
                    part_p = Path(f"{dp}.part")
                    if part_p.exists():
                        try:
                            part_p.unlink()
                        except OSError:
                            pass

    sorted_windows = sorted(existing_windows.values(), key=lambda w: int(w.get("window_start", 0)))
    status_counts: Dict[str, int] = {}
    for w in sorted_windows:
        st = str(w.get("status", "UNKNOWN"))
        status_counts[st] = status_counts.get(st, 0) + 1

    manifest_sha = _compute_manifest_sha256(sorted_windows, existing_shards)
    manifest_payload = {
        "schema_version": "2A.1",
        "sample_interval_ms": int(sample_interval_ms),
        "schema_columns": list(FLAT_ROW_COLUMNS),
        "window_count": len(sorted_windows),
        "status_counts": status_counts,
        "quarantine_count": windows_quarantined,
        "shards": existing_shards,
        "dataset_manifest_sha256": manifest_sha,
        "windows": sorted_windows,
    }
    tmp_manifest = manifest_path.with_suffix(".json.tmp")
    tmp_manifest.write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")
    os.replace(tmp_manifest, manifest_path)

    return ETLResult(
        manifest_path=manifest_path,
        quarantine_path=quarantine_path,
        dataset_manifest_sha256=manifest_sha,
        windows_processed=windows_processed,
        windows_quarantined=windows_quarantined,
        shards_written=shards_written,
        output_format=used_format,
        temp_tars_deleted=temp_tars_deleted,
    )


def _load_shard_columns(shard_path: Path) -> Dict[str, np.ndarray]:
    if shard_path.suffix == ".parquet":
        import pyarrow.parquet as pq  # type: ignore

        table = pq.read_table(shard_path)
        return {name: table[name].to_numpy(zero_copy_only=False) for name in FLAT_ROW_COLUMNS if name in table.column_names}
    with np.load(shard_path, allow_pickle=False) as zf:
        return {name: zf[name] for name in FLAT_ROW_COLUMNS if name in zf.files}


def load_windows_from_parquet_cache(
    cache_dir: Path,
    max_windows: Optional[int] = None,
) -> Tuple[Dict[str, Any], List[ParsedWindowStream]]:
    """
    Reload chronological `ParsedWindowStream` objects directly from a Stage-0 Parquet/NPZ
    cache (`dataset_manifest.json` + `shards/`) for Kaggle Notebooks 01-04.
    """
    cache_dir = Path(cache_dir)
    manifest = json.loads((cache_dir / "dataset_manifest.json").read_text(encoding="utf-8"))
    win_meta_by_ws: Dict[int, WindowManifestRecord] = {}
    for raw_w in manifest.get("windows", []):
        rec = WindowManifestRecord(
            filename=str(raw_w["filename"]),
            window_start=int(raw_w["window_start"]),
            window_end=int(raw_w["window_end"]),
            slug=str(raw_w["slug"]),
            status=str(raw_w["status"]),
            strike_price_k=float(raw_w["strike_price_k"]),
            k_source=str(raw_w["k_source"]),
            winner=raw_w.get("winner"),
            final_price=raw_w.get("final_price"),
            chainlink_ticks=int(raw_w["chainlink_ticks"]),
            chainlink_twap_ticks=int(raw_w["chainlink_twap_ticks"]),
            binance_ticks=int(raw_w["binance_ticks"]),
            market_events=int(raw_w["market_events"]),
            rows_emitted=int(raw_w["rows_emitted"]),
            error=str(raw_w.get("error", "")),
        )
        win_meta_by_ws[rec.window_start] = rec

    shards_dir = cache_dir / "shards"
    out_streams: List[ParsedWindowStream] = []
    for sh_info in manifest.get("shards", []):
        sh_path = shards_dir / str(sh_info["shard_file"])
        if not sh_path.exists():
            continue
        cols = _load_shard_columns(sh_path)
        ws_arr = cols.get("window_start")
        if ws_arr is None or len(ws_arr) == 0:
            continue
        unique_ws, idx_starts, counts = np.unique(ws_arr, return_index=True, return_counts=True)
        for ws_val, s_idx, cnt in zip(unique_ws.tolist(), idx_starts.tolist(), counts.tolist()):
            if max_windows is not None and len(out_streams) >= max_windows:
                break
            rec = win_meta_by_ws.get(int(ws_val))
            if rec is None:
                continue
            slice_cols = {k: arr[s_idx : s_idx + cnt] for k, arr in cols.items()}
            out_streams.append(ParsedWindowStream(manifest=rec, columns=slice_cols))
        if max_windows is not None and len(out_streams) >= max_windows:
            break

    out_streams.sort(key=lambda p: p.manifest.window_start)
    return manifest, out_streams

