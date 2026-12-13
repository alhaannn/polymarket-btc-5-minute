"""
Unit tests for Phase 2A Kaggle S3 ingestion, streaming `.tar.gz` parsing,
flat L2 shard ETL, quarantine/resume recovery, and `--light` result fetch.
All tests use synthetic in-memory `.tar.gz` fixtures and mock S3 clients (zero network calls).
"""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pytest

from polybot.research.ingestion import (
    FLAT_ROW_COLUMNS,
    L2_BOOK_COLUMNS,
    download_verified_object,
    list_raw_archives,
    parse_tar_gz_stream,
    resolve_s3_config,
    run_streaming_etl,
)
from scripts.fetch_kaggle_results import fetch_run_artifacts


class _FakeBody:
    def __init__(self, data: bytes):
        self._data = data

    def iter_chunks(self, chunk_size: int = 262144):
        for i in range(0, len(self._data), chunk_size):
            yield self._data[i : i + chunk_size]

    def read(self) -> bytes:
        return self._data


class FakeS3Client:
    """In-memory mock S3 server supporting list_objects_v2, head_object, and Range get_object."""

    def __init__(self, objects: Dict[str, bytes], etag_overrides: Dict[str, str] | None = None):
        self.objects = dict(objects)
        self.etag_overrides = dict(etag_overrides or {})
        self.get_calls: List[Dict[str, Any]] = []

    def _etag(self, key: str) -> str:
        if key in self.etag_overrides:
            return self.etag_overrides[key]
        return hashlib.md5(self.objects[key]).hexdigest()

    def list_objects_v2(self, Bucket: str, Prefix: str = "") -> Dict[str, Any]:
        contents = []
        for k, v in sorted(self.objects.items()):
            if k.startswith(Prefix):
                contents.append({"Key": k, "Size": len(v), "ETag": f'"{self._etag(k)}"'})
        return {"Contents": contents}

    def head_object(self, Bucket: str, Key: str) -> Dict[str, Any]:
        data = self.objects[Key]
        return {"ContentLength": len(data), "ETag": f'"{self._etag(Key)}"'}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None) -> Dict[str, Any]:
        self.get_calls.append({"Key": Key, "Range": Range})
        data = self.objects[Key]
        if Range and Range.startswith("bytes="):
            start_str = Range[len("bytes=") :].split("-", 1)[0]
            offset = int(start_str) if start_str else 0
            data = data[offset:]
        return {"Body": _FakeBody(data)}


def _build_tar_bytes(window_start: int, files: Dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for fname, text in files.items():
            raw = text.encode("utf-8")
            info = tarfile.TarInfo(name=f"{window_start}/{fname}")
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def _make_compact_window_bytes(ws: int = 1797016800) -> bytes:
    up_tok = "tok_up_1"
    dn_tok = "tok_dn_1"
    meta = json.dumps(
        {
            "slug": f"btc-updown-5m-{ws}",
            "window_start": ws,
            "window_end": ws + 300,
            "tokens": {"Up": up_tok, "Down": dn_tok},
            "K": 50000.0,
        }
    )
    res = json.dumps(
        {
            "slug": f"btc-updown-5m-{ws}",
            "winner": "Up",
            "priceToBeat": 50010.5,
            "finalPrice": 50085.0,
        }
    )
    cl_lines = "\n".join(
        [
            json.dumps({"timestamp_ms": ws * 1000 + 100, "feed": "chainlink", "price": 50015.0}),
            json.dumps({"timestamp_ms": ws * 1000 + 150, "event_type": "gap", "gap_duration_sec": 3.0}),
            json.dumps({"timestamp_ms": ws * 1000 + 200, "feed": "chainlink_twap", "price": 50012.0}),
        ]
    )
    bn_lines = "\n".join(
        [
            json.dumps(
                {
                    "timestamp_ms": ws * 1000 + 100,
                    "price": 50020.0,
                    "qty": 1.5,
                    "buy_qty": 1.2,
                    "sell_qty": 0.3,
                    "n": 7,
                }
            ),
            json.dumps({"received_at_ms": ws * 1000 + 180, "event_type": "gap", "gap_duration_sec": 2.0}),
            json.dumps(
                {
                    "timestamp_ms": ws * 1000 + 210,
                    "price": 50022.0,
                    "qty": 0.5,
                    "buy_qty": 0.5,
                    "sell_qty": 0.0,
                    "n": 2,
                }
            ),
        ]
    )
    mkt_lines = "\n".join(
        [
            json.dumps(
                {
                    "received_at_ms": ws * 1000 + 50,
                    "raw": {
                        "event_type": "book",
                        "asset_id": up_tok,
                        "bids": [{"price": "0.88", "size": "40"}, {"price": "0.87", "size": "60"}],
                        "asks": [{"price": "0.90", "size": "25"}, {"price": "0.91", "size": "50"}],
                    },
                }
            ),
            json.dumps(
                {
                    "received_at_ms": ws * 1000 + 60,
                    "raw": {
                        "event_type": "book",
                        "asset_id": dn_tok,
                        "bids": [{"price": "0.09", "size": "30"}],
                        "asks": [{"price": "0.11", "size": "45"}],
                    },
                }
            ),
            json.dumps(
                {
                    "received_at_ms": ws * 1000 + 220,
                    "raw": {
                        "event_type": "last_trade_price",
                        "asset_id": up_tok,
                        "price": "0.89",
                        "size": "10",
                        "side": "BUY",
                    },
                }
            ),
        ]
    )
    return _build_tar_bytes(
        ws,
        {
            "metadata.json": meta,
            "resolution.json": res,
            "chainlink.jsonl": cl_lines,
            "binance.jsonl": bn_lines,
            "market.jsonl": mkt_lines,
        },
    )


def _make_legacy_window_no_res_bytes(ws: int = 1793038500) -> bytes:
    meta = json.dumps({"slug": f"btc-updown-5m-{ws}", "window_start": ws, "window_end": ws + 300, "K": 80100.0})
    cl_lines = json.dumps({"timestamp_ms": ws * 1000 + 500, "feed": "chainlink", "price": 80110.0})
    bn_lines = "\n".join(
        [
            json.dumps(
                {
                    "timestamp_ms": ws * 1000 + 100,
                    "feed": "binance",
                    "price": 80115.0,
                    "raw": {"q": "0.25", "m": False},
                }
            ),
            json.dumps(
                {
                    "timestamp_ms": ws * 1000 + 150,
                    "feed": "binance",
                    "price": 80114.0,
                    "raw": {"q": "0.10", "m": True},
                }
            ),
        ]
    )
    return _build_tar_bytes(
        ws,
        {
            "metadata.json": meta,
            "chainlink.jsonl": cl_lines,
            "binance.jsonl": bn_lines,
            "market.jsonl": "",
        },
    )


def test_s3_config_redacts_secrets_and_download_resumes_part_files(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIATESTKEYSECRET123")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "VERYSECRETVALUE999")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "TEMPSESSIONTOKEN777")
    monkeypatch.setenv("S3_ARCHIVE_BUCKET", "custom-test-bucket")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")

    cfg = resolve_s3_config(use_kaggle_secrets=False)
    rep = repr(cfg)
    assert "AKIATESTKEYSECRET123" not in rep
    assert "VERYSECRETVALUE999" not in rep
    assert "TEMPSESSIONTOKEN777" not in rep
    assert cfg.bucket == "custom-test-bucket"

    payload = b"0123456789" * 500
    s3 = FakeS3Client(
        {"raw/1797016800.tar.gz": payload, "raw/bad_hash.tar.gz": payload},
        etag_overrides={"raw/bad_hash.tar.gz": "0" * 32},
    )

    dest = tmp_path / "1797016800.tar.gz"
    part = tmp_path / "1797016800.tar.gz.part"
    part.write_bytes(payload[:1200])  # Simulate interrupted previous download

    res_resume = download_verified_object(s3, cfg.bucket, "raw/1797016800.tar.gz", dest)
    assert res_resume.status == "RESUMED"
    assert dest.read_bytes() == payload
    assert not part.exists()
    assert s3.get_calls[0]["Range"] == "bytes=1200-"

    res_cached = download_verified_object(s3, cfg.bucket, "raw/1797016800.tar.gz", dest)
    assert res_cached.status == "SKIPPED_CACHED"

    bad_dest = tmp_path / "bad_hash.tar.gz"
    res_bad = download_verified_object(s3, cfg.bucket, "raw/bad_hash.tar.gz", bad_dest, max_attempts=2)
    assert res_bad.status == "FAILED_INTEGRITY"
    assert not bad_dest.exists()


def test_archive_reader_handles_compact_legacy_gaps_and_corrupt(tmp_path: Path):
    compact_p = tmp_path / "1797016800.tar.gz"
    compact_p.write_bytes(_make_compact_window_bytes(1797016800))

    parsed = parse_tar_gz_stream(compact_p, sample_interval_ms=250)
    assert parsed.manifest.status == "COMPLETE"
    assert parsed.manifest.strike_price_k == pytest.approx(50010.5)
    assert parsed.manifest.k_source == "resolution.priceToBeat"
    assert parsed.manifest.winner == "Up"
    assert parsed.manifest.chainlink_ticks == 1
    assert parsed.manifest.chainlink_twap_ticks == 1
    assert parsed.manifest.binance_ticks == 2
    assert len(L2_BOOK_COLUMNS) == 40
    assert set(FLAT_ROW_COLUMNS) == set(parsed.columns.keys())

    # Bin at t+0.250s covers both +100ms & +210ms Binance events, skipping gap event cleanly
    assert parsed.columns["bn_qty"][1] == pytest.approx(2.0)
    assert parsed.columns["bn_buy_qty"][1] == pytest.approx(1.7)
    assert parsed.columns["bn_sell_qty"][1] == pytest.approx(0.3)
    assert parsed.columns["bn_trades"][1] == 9
    assert parsed.columns["cl_spot"][1] == pytest.approx(50015.0)
    assert parsed.columns["cl_twap_60s"][1] == pytest.approx(50012.0)
    assert parsed.columns["up_last_trade_price"][1] == pytest.approx(0.89, abs=1e-4)
    assert parsed.columns["up_bid_p0"][1] == pytest.approx(0.88, abs=1e-4)
    assert parsed.columns["up_ask_p0"][1] == pytest.approx(0.90, abs=1e-4)
    assert parsed.columns["down_ask_p0"][1] == pytest.approx(0.11, abs=1e-4)
    assert parsed.columns["up_bid_p0"].dtype == np.float32

    legacy_p = tmp_path / "1793038500.tar.gz"
    legacy_p.write_bytes(_make_legacy_window_no_res_bytes(1793038500))
    parsed_leg = parse_tar_gz_stream(legacy_p, sample_interval_ms=250)
    assert parsed_leg.manifest.status == "MISSING_RESOLUTION"
    assert parsed_leg.manifest.strike_price_k == pytest.approx(80100.0)
    assert parsed_leg.manifest.k_source == "metadata.K"
    assert parsed_leg.columns["bn_buy_qty"][1] == pytest.approx(0.25)
    assert parsed_leg.columns["bn_sell_qty"][1] == pytest.approx(0.10)

    corrupt_p = tmp_path / "1793038800.tar.gz"
    corrupt_p.write_bytes(b"not-a-valid-gzip-stream")
    parsed_bad = parse_tar_gz_stream(corrupt_p)
    assert parsed_bad.manifest.status == "CORRUPT_ARCHIVE"
    assert parsed_bad.manifest.error


def test_batched_streaming_etl_manifest_quarantine_and_temp_cleanup(tmp_path: Path):
    objects = {
        "raw/1797016800.tar.gz": _make_compact_window_bytes(1797016800),
        "raw/1797017100.tar.gz": _make_compact_window_bytes(1797017100),
        "raw/1793038500.tar.gz": _make_legacy_window_no_res_bytes(1793038500),
        "raw/1793038800.tar.gz": b"corrupt-payload-bytes",
    }
    s3 = FakeS3Client(objects)
    archives = list_raw_archives(s3, bucket="test-bkt", prefix="raw/")
    assert len(archives) == 4

    out_dir = tmp_path / "parquet_cache"
    temp_dir = tmp_path / "tmp_tars"
    res = run_streaming_etl(
        output_dir=out_dir,
        s3_client=s3,
        bucket="test-bkt",
        s3_archives=archives,
        temp_tar_dir=temp_dir,
        batch_size=2,
        sample_interval_ms=1000,
        cleanup_downloaded_tars=True,
        output_format="auto",
        resume=True,
    )

    assert res.windows_processed == 3
    assert res.windows_quarantined == 1
    assert res.shards_written == 2  # batches [2 valid] + [1 valid, 1 corrupt]
    assert res.temp_tars_deleted == 4
    assert list(temp_dir.glob("*.tar.gz")) == []

    manifest = json.loads(res.manifest_path.read_text(encoding="utf-8"))
    assert manifest["window_count"] == 3
    assert manifest["status_counts"]["COMPLETE"] == 2
    assert manifest["status_counts"]["MISSING_RESOLUTION"] == 1
    assert len(manifest["dataset_manifest_sha256"]) == 64

    quarantine_lines = res.quarantine_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(quarantine_lines) == 1
    assert "1793038800.tar.gz" in quarantine_lines[0]

    # Resume re-run skips all already-completed windows cleanly
    res_again = run_streaming_etl(
        output_dir=out_dir,
        s3_client=s3,
        bucket="test-bkt",
        s3_archives=archives,
        temp_tar_dir=temp_dir,
        batch_size=2,
        cleanup_downloaded_tars=True,
        output_format="auto",
        resume=True,
    )
    assert res_again.windows_processed == 0
    assert res_again.shards_written == 0


def test_fetch_kaggle_results_light_default_vs_full(tmp_path: Path):
    run_id = "run_2026_12_12_test"
    prefix = f"research/runs/{run_id}"
    objects = {
        f"{prefix}/FINAL_RECOMMENDATION.md": b"# Winner\n",
        f"{prefix}/validation_report.md": b"# Validation\n",
        f"{prefix}/leaderboard_summary.csv": b"config_id,pnl\nM01,10.0\n",
        f"{prefix}/committee_selection.json": b'{"winner": "M13"}',
        f"{prefix}/dataset_manifest.json": b'{"window_count": 1978}',
        f"{prefix}/reproducibility_meta.json": b'{"git_commit": "abc123"}',
        f"{prefix}/experiments.jsonl": b'{"big": "log"}\n' * 500,
        f"{prefix}/monte_carlo_summary.parquet": b"PAR1" + b"\x00" * 5000,
        f"{prefix}/equity_drawdown_curves.parquet": b"PAR1" + b"\x00" * 5000,
    }
    s3 = FakeS3Client(objects)

    light_out = tmp_path / "light_dest"
    summary_light = fetch_run_artifacts(s3, "test-bkt", run_id, out_dir=light_out, full=False)
    assert summary_light["mode"] == "light"
    assert summary_light["downloaded_count"] == 6
    assert summary_light["skipped_heavy_count"] == 3
    assert summary_light["failed_count"] == 0
    assert not (light_out / run_id / "monte_carlo_summary.parquet").exists()
    assert not (light_out / run_id / "experiments.jsonl").exists()
    assert (light_out / run_id / "FINAL_RECOMMENDATION.md").exists()

    full_out = tmp_path / "full_dest"
    summary_full = fetch_run_artifacts(s3, "test-bkt", run_id, out_dir=full_out, full=True)
    assert summary_full["mode"] == "full"
    assert summary_full["downloaded_count"] == 9
    assert summary_full["skipped_heavy_count"] == 0
    assert (full_out / run_id / "monte_carlo_summary.parquet").exists()
    assert (full_out / run_id / "experiments.jsonl").exists()
