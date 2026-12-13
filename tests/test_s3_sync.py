import datetime
import hashlib
import io
import json
import os
import sqlite3
import tarfile
from pathlib import Path

from polybot.config import PolybotConfig, RecorderConfig
from polybot.recorder import MarketRecorder
from scripts.s3_nightly_sync import IST, run_sync, verify_local_tar_gz


class FakePaginator:
    def __init__(self, store):
        self.store = store

    def paginate(self, Bucket, Prefix=""):
        contents = []
        for k, meta in sorted(self.store.items()):
            if k.startswith(Prefix):
                contents.append({"Key": k, "Size": meta["size"], "ETag": f'"{meta["etag"]}"'})
        return [{"Contents": contents}]


class FakeS3Client:
    def __init__(self, tamper_etag_on_key=None):
        self.store = {}
        self.tamper_etag_on_key = tamper_etag_on_key
        self.put_calls = []

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return FakePaginator(self.store)

    def put_object(self, Bucket, Key, Body, ContentMD5=None, ContentType=None):
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.put_calls.append(Key)
        etag = hashlib.md5(data).hexdigest()
        if self.tamper_etag_on_key and Key.endswith(self.tamper_etag_on_key):
            etag = "0" * 32
        self.store[Key] = {"data": data, "size": len(data), "etag": etag}
        return {"ETag": f'"{etag}"'}

    def head_object(self, Bucket, Key):
        meta = self.store[Key]
        return {"ContentLength": meta["size"], "ETag": f'"{meta["etag"]}"'}


def _make_valid_tar_gz(path: Path, slug: str) -> None:
    payload = json.dumps({"slug": slug, "K": 45000.0, "winner": "Up"}).encode("utf-8")
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo(name=f"{slug}/meta.json")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))


def _make_test_db(db_path: Path, day_ts: float) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE capital_state (id INTEGER PRIMARY KEY, total_equity_cents INTEGER, daily_shutdown_status TEXT)")
    conn.execute("INSERT INTO capital_state VALUES (1, 9250, 'NONE')")
    conn.execute("CREATE TABLE capital_transactions (idempotency_key TEXT, created_at_ts REAL)")
    conn.execute("INSERT INTO capital_transactions VALUES ('equity-reset-1', ?)", (day_ts - 100,))
    conn.execute("CREATE TABLE paper_trades (slug TEXT, exec_ts REAL, stake_usd REAL, pnl_usd REAL, status TEXT)")
    slug_ts = int(day_ts + 3600)
    conn.execute("INSERT INTO paper_trades VALUES (?, ?, 5.0, 0.45, 'SETTLED')", (f"btc-updown-5m-{slug_ts}", slug_ts + 230.0))
    conn.execute("INSERT INTO paper_trades VALUES (?, ?, 5.0, -5.02, 'SETTLED')", (f"btc-updown-5m-{slug_ts + 300}", slug_ts + 300 + 260.0))
    conn.commit()
    conn.close()


def test_verify_local_tar_gz_good_and_corrupt(tmp_path):
    good = tmp_path / "1796418600.tar.gz"
    _make_valid_tar_gz(good, "btc-updown-5m-1796418600")
    ok, err, sz, md5_hex, md5_b64 = verify_local_tar_gz(good)
    assert ok and err == ""
    assert sz == good.stat().st_size
    assert len(md5_hex) == 32 and md5_b64

    bad = tmp_path / "1796418900.tar.gz"
    bad.write_bytes(b"not-a-valid-gzip-stream")
    ok2, err2, *_ = verify_local_tar_gz(bad)
    assert not ok2 and "corrupt" in err2.lower()


def test_run_sync_idempotent_backup_and_weekly_digest(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    data_dir = tmp_path / "data"
    raw_dir = data_dir / "raw"
    raw_dir.mkdir(parents=True)
    status_file = data_dir / "s3_sync_status.json"

    # Day 7 = 2026-12-11 IST (window at 10:00 IST)
    day7_dt = datetime.datetime(2026, 12, 11, 10, 0, 0, tzinfo=IST)
    w_ts = int(day7_dt.timestamp())
    arc = raw_dir / f"{w_ts}.tar.gz"
    _make_valid_tar_gz(arc, f"btc-updown-5m-{w_ts}")
    old_mtime = day7_dt.timestamp() - 3 * 86400
    os.utime(arc, (old_mtime, old_mtime))

    _make_test_db(data_dir / "paper_ledger.db", day7_dt.timestamp())

    fake_s3 = FakeS3Client()
    sent_msgs = []

    def fake_tg(tok, cid, html_msg):
        sent_msgs.append(html_msg)
        return True, ""

    # Run at 2026-12-12 00:02 IST so closed Day 7 (2026-12-11) triggers weekly reminder!
    run_now = datetime.datetime(2026, 12, 12, 0, 2, 0, tzinfo=IST).timestamp()
    res1 = run_sync(
        bucket="test-bkt",
        region="eu-west-1",
        data_dir=data_dir,
        raw_dir=raw_dir,
        status_file=status_file,
        start_ist_date="2026-12-05",
        prune_enabled=False,
        s3_client=fake_s3,
        telegram_sender=fake_tg,
        now_ts=run_now,
    )
    assert res1["overall_status"] == "VERIFIED"
    assert res1["uploaded_new_count"] == 1
    assert res1["verified_total_count"] == 1
    assert res1["db_ok_count"] == 1
    assert res1["pruned_count"] == 0
    assert arc.exists()
    assert len(sent_msgs) == 1
    assert "Weekly Backtest Reminder" in sent_msgs[0]
    assert "Day 7 Digest" in sent_msgs[0]

    # Second run is idempotent (0 new uploads) and tests --enable-prune deletes verified >48h file
    res2 = run_sync(
        bucket="test-bkt",
        region="eu-west-1",
        data_dir=data_dir,
        raw_dir=raw_dir,
        status_file=status_file,
        start_ist_date="2026-12-05",
        prune_enabled=True,
        prune_hours=48.0,
        s3_client=fake_s3,
        telegram_sender=fake_tg,
        now_ts=run_now + 10,
    )
    assert res2["uploaded_new_count"] == 0
    assert res2["already_verified_count"] == 1
    assert res2["pruned_count"] == 1
    assert not arc.exists()
    # Pruned historical day still stays counted in S3 days_history
    assert res2["days_history"][0]["s3_verified_windows"] == 1


def test_run_sync_alerts_on_corrupt_tar_and_etag_mismatch(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    data_dir = tmp_path / "data"
    raw_dir = data_dir / "raw"
    raw_dir.mkdir(parents=True)
    status_file = data_dir / "s3_sync_status.json"

    now_ts = datetime.datetime(2026, 12, 8, 19, 30, 0, tzinfo=IST).timestamp()
    good_ts = int(now_ts - 600)
    bad_ts = int(now_ts - 900)
    _make_valid_tar_gz(raw_dir / f"{good_ts}.tar.gz", f"btc-updown-5m-{good_ts}")
    (raw_dir / f"{bad_ts}.tar.gz").write_bytes(b"corrupt")
    os.utime(raw_dir / f"{good_ts}.tar.gz", (now_ts - 600, now_ts - 600))
    os.utime(raw_dir / f"{bad_ts}.tar.gz", (now_ts - 900, now_ts - 900))

    fake_s3 = FakeS3Client(tamper_etag_on_key=f"{good_ts}.tar.gz")
    sent_msgs = []
    res = run_sync(
        bucket="test-bkt",
        region="eu-west-1",
        data_dir=data_dir,
        raw_dir=raw_dir,
        status_file=status_file,
        prune_enabled=True,
        s3_client=fake_s3,
        telegram_sender=lambda t, c, m: (sent_msgs.append(m) or True, ""),
        now_ts=now_ts,
    )
    assert res["overall_status"] == "CORRUPT"
    assert res["corrupt_count"] == 1
    assert res["failed_count"] == 1
    assert res["pruned_count"] == 0
    assert len(sent_msgs) == 2
    assert "CRITICAL ALERT" in sent_msgs[1]


def test_recorder_snapshot_includes_s3_backup(tmp_path):
    data_dir = tmp_path / "data"
    raw_dir = data_dir / "raw"
    raw_dir.mkdir(parents=True)
    (data_dir / "s3_sync_status.json").write_text(
        json.dumps({"overall_status": "VERIFIED", "days_recorded": 4, "verified_cache": {"x": 1}}),
        encoding="utf-8",
    )
    cfg = PolybotConfig(recorder=RecorderConfig(data_dir=data_dir, raw_dir=raw_dir))
    rec = MarketRecorder(cfg)
    snap = rec.get_dashboard_snapshot()
    assert snap["s3_backup"]["overall_status"] == "VERIFIED"
    assert snap["s3_backup"]["days_recorded"] == 4
    assert "verified_cache" not in snap["s3_backup"]
    assert "s3_bill_estimate" in snap["s3_backup"]


def test_s3_billing_full_bucket_summary_and_cost():
    from polybot.s3_billing import estimate_s3_monthly_bill, scan_s3_bucket_usage, summarize_s3_objects

    gb = 1024 ** 3
    mb = 1024 ** 2
    sample = {
        "raw/w1.tar.gz": (4 * gb, "etag1"),
        "dbs/2026-12-13/paper.db": (20 * mb, "etag2"),
        "research/runs/r1/experiments.jsonl": (128 * mb, "etag3"),
        "status/latest_sync.json": (4096, "etag4"),
    }
    summary = summarize_s3_objects(sample)
    assert summary["s3_total_objects"] == 4
    assert summary["s3_raw_gb"] == 4.0
    assert summary["s3_dbs_mb"] == 20.0
    assert summary["s3_research_mb"] == 128.0
    assert summary["s3_total_gb"] > 4.14

    bill = estimate_s3_monthly_bill(
        total_bytes=summary["s3_total_bytes"],
        total_objects=summary["s3_total_objects"],
        raw_bytes=summary["prefixes"]["raw"]["bytes"],
        days_observed=4,
        region="eu-west-1",
    )
    assert bill["region"] == "eu-west-1"
    assert bill["storage_rate_per_gb_usd"] == 0.023
    assert bill["daily_growth_gb"] == 1.0
    assert bill["current_monthly_usd"] > 0.10
    assert bill["projected_30d_monthly_usd"] > bill["current_monthly_usd"]

    class _Paginator:
        def paginate(self, Bucket, Prefix=""):
            contents = [
                {"Key": k, "Size": sz, "ETag": f'"{etag}"'}
                for k, (sz, etag) in sample.items()
                if k.startswith(Prefix)
            ]
            return [{"Contents": contents}]

    class _Client:
        def get_paginator(self, name):
            assert name == "list_objects_v2"
            return _Paginator()

    live = scan_s3_bucket_usage(bucket="test-bkt", region="eu-west-1", s3_client=_Client(), days_observed=4)
    assert live["s3_total_objects"] == 4
    assert live["s3_research_mb"] == 128.0
    assert live["s3_bill_estimate"]["current_monthly_usd"] == bill["current_monthly_usd"]


def test_run_sync_emits_full_bucket_totals_and_bill(tmp_path):
    import hashlib

    data_dir = tmp_path / "data"
    raw_dir = data_dir / "raw"
    raw_dir.mkdir(parents=True)
    status_file = data_dir / "s3_sync_status.json"

    now_ts = datetime.datetime(2026, 12, 13, 19, 30, 0, tzinfo=IST).timestamp()
    w_ts = int(now_ts - 600)
    archive = raw_dir / f"{w_ts}.tar.gz"
    _make_valid_tar_gz(archive, f"btc-updown-5m-{w_ts}")
    os.utime(archive, (now_ts - 600, now_ts - 600))

    seed_objects = {
        "research/runs/kaggle_run/FINAL_RECOMMENDATION.md": (2 * 1024 * 1024, "abc123"),
    }

    class _Paginator:
        def paginate(self, Bucket, Prefix=""):
            contents = [
                {"Key": k, "Size": sz, "ETag": f'"{etag}"'}
                for k, (sz, etag) in seed_objects.items()
                if k.startswith(Prefix)
            ]
            return [{"Contents": contents}]

    class _MultiPrefixS3:
        def get_paginator(self, name):
            return _Paginator()

        def put_object(self, Bucket, Key, Body, ContentMD5=None, **kwargs):
            payload = Body.read() if hasattr(Body, "read") else Body
            seed_objects[Key] = (len(payload), hashlib.md5(payload).hexdigest())
            return {}

        def head_object(self, Bucket, Key):
            sz, etag = seed_objects[Key]
            return {"ContentLength": sz, "ETag": f'"{etag}"'}

    res = run_sync(
        bucket="test-bkt",
        region="eu-west-1",
        data_dir=data_dir,
        raw_dir=raw_dir,
        status_file=status_file,
        prune_enabled=False,
        s3_client=_MultiPrefixS3(),
        now_ts=now_ts,
    )
    assert res["overall_status"] == "VERIFIED"
    assert res["s3_research_mb"] == 2.0
    assert res["s3_total_bytes"] > 2 * 1024 * 1024
    assert res["s3_total_objects"] == 2  # raw archive + research object
    assert "status/latest_sync.json" in seed_objects
    assert res["s3_bill_estimate"]["current_monthly_usd"] > 0

