import asyncio
import json
import tarfile
import time
from pathlib import Path

from polybot.config import PolybotConfig, RecorderConfig
from polybot.recorder import WindowWriter, MarketRecorder


def test_window_writer(tmp_path: Path):
    writer = WindowWriter(tmp_path)

    cl_tick = {"received_at_ms": 1700000001000, "feed": "chainlink", "price": 80100.5}
    bn_tick = {"received_at_ms": 1700000001050, "feed": "binance", "price": 80102.0}
    mkt_event = {"received_at_ms": 1700000001100, "price_changes": []}
    metadata = {"slug": "btc-updown-5m-1700000000", "window_start": 1700000000, "K": 80100.5}
    resolution = {"slug": "btc-updown-5m-1700000000", "winner": "Up"}

    writer.write_chainlink(cl_tick)
    writer.write_binance(bn_tick)
    writer.write_market(mkt_event)
    writer.write_metadata(metadata)
    writer.write_resolution(resolution)
    writer.close()

    # Verify content
    with open(tmp_path / "chainlink.jsonl", "r", encoding="utf-8") as f:
        lines = [json.loads(line) for line in f]
        assert len(lines) == 1
        assert lines[0]["price"] == 80100.5

    with open(tmp_path / "binance.jsonl", "r", encoding="utf-8") as f:
        lines = [json.loads(line) for line in f]
        assert len(lines) == 1
        assert lines[0]["price"] == 80102.0

    with open(tmp_path / "metadata.json", "r", encoding="utf-8") as f:
        meta_read = json.load(f)
        assert meta_read["slug"] == "btc-updown-5m-1700000000"

    with open(tmp_path / "resolution.json", "r", encoding="utf-8") as f:
        res_read = json.load(f)
        assert res_read["winner"] == "Up"


def test_rotate_and_compress(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(parents=True)

    cfg = PolybotConfig()
    cfg.recorder.raw_dir = raw_dir
    cfg.recorder.manifest_file = raw_dir / "manifest.json"
    cfg.recorder.max_uncompressed_windows = 2  # Keep 2 uncompressed

    recorder = MarketRecorder(cfg)

    # Create 4 dummy windows
    for i in range(4):
        w_start = 1700000000 + i * 300
        wdir = raw_dir / str(w_start)
        wdir.mkdir()
        with open(wdir / "metadata.json", "w", encoding="utf-8") as f:
            json.dump({"window_start": w_start}, f)
        with open(wdir / "resolution.json", "w", encoding="utf-8") as f:
            json.dump({"winner": "Up" if i % 2 == 0 else "Down"}, f)

    # Rotate
    recorder._rotate_and_compress()

    # Out of 4 windows, first 2 should be compressed into .tar.gz and dir deleted
    w0_tar = raw_dir / "1700000000.tar.gz"
    w1_tar = raw_dir / "1700000300.tar.gz"
    assert w0_tar.exists()
    assert w1_tar.exists()
    assert not (raw_dir / "1700000000").exists()
    assert not (raw_dir / "1700000300").exists()

    # The last 2 uncompressed remain as directories
    assert (raw_dir / "1700000600").is_dir()
    assert (raw_dir / "1700000900").is_dir()

    # Manifest should record compressed windows
    assert cfg.recorder.manifest_file.exists()
    with open(cfg.recorder.manifest_file, "r", encoding="utf-8") as f:
        manifest = json.load(f)
        assert "1700000000" in manifest["windows"]
        assert manifest["windows"]["1700000000"]["winner"] == "Up"
        assert manifest["windows"]["1700000300"]["winner"] == "Down"


def test_pending_resolution_not_compressed_prematurely_and_polls_slowly(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(parents=True)

    cfg = PolybotConfig()
    cfg.recorder.raw_dir = raw_dir
    cfg.recorder.manifest_file = raw_dir / "manifest.json"
    cfg.recorder.max_uncompressed_windows = 1

    recorder = MarketRecorder(cfg)
    for w in (1700000000, 1700000300):
        wdir = raw_dir / str(w)
        wdir.mkdir()
        with open(wdir / "metadata.json", "w", encoding="utf-8") as f:
            json.dump({"window_start": w, "slug": f"btc-updown-5m-{w}"}, f)

    recorder.current_window_start = 1700000300
    recorder._pending_resolutions.append({
        "slug": "btc-updown-5m-1700000000",
        "window_start": 1700000000,
        "window_dir": str(raw_dir / "1700000000"),
        "check_count": 0,
        "added_ts": time.time(),
        "last_check_ts": 0.0,
    })

    calls = {"n": 0}
    def fake_get_winner(slug: str):
        calls["n"] += 1
        return "Up" if calls["n"] >= 2 else None

    recorder.client.get_winner = fake_get_winner  # type: ignore[method-assign]

    # Compress should NOT archive 1700000000 while pending resolution
    recorder._rotate_and_compress()
    assert (raw_dir / "1700000000").is_dir()
    assert not (raw_dir / "1700000000.tar.gz").exists()

    # Rapid calls within <10s should only hit API once (throttled), and not drop after 60 iterations
    async def run_checks():
        for _ in range(70):
            await recorder._check_pending_resolutions(max_wait_sec=1200.0, poll_interval_sec=10.0)
        assert calls["n"] == 1
        assert len(recorder._pending_resolutions) == 1

        # Advance last_check_ts past poll_interval_sec -> 2nd check resolves & compresses
        recorder._pending_resolutions[0]["last_check_ts"] = time.time() - 15.0
        await recorder._check_pending_resolutions(max_wait_sec=1200.0, poll_interval_sec=10.0)
        assert calls["n"] == 2
        assert len(recorder._pending_resolutions) == 0

    asyncio.run(run_checks())
    assert (raw_dir / "1700000000.tar.gz").exists()
    with open(cfg.recorder.manifest_file, "r", encoding="utf-8") as f:
        manifest = json.load(f)
        assert manifest["windows"]["1700000000"]["winner"] == "Up"


def test_rotate_recovers_manifest_without_windows_key_and_cleans_existing_tar(tmp_path: Path):
    raw_dir = tmp_path / "raw_recover"
    raw_dir.mkdir(parents=True)
    cfg = PolybotConfig()
    cfg.recorder.raw_dir = raw_dir
    cfg.recorder.manifest_file = raw_dir / "manifest.json"
    cfg.recorder.max_uncompressed_windows = 1

    # Simulate legacy/foreign manifest.json missing the "windows" key
    cfg.recorder.manifest_file.write_text(json.dumps({"entries": {}}), encoding="utf-8")
    for i in range(2):
        w_start = 1700000000 + i * 300
        wdir = raw_dir / str(w_start)
        wdir.mkdir()
        (wdir / "metadata.json").write_text(json.dumps({"window_start": w_start}), encoding="utf-8")
        (wdir / "resolution.json").write_text(json.dumps({"winner": "Up"}), encoding="utf-8")

    # Pre-existing tar archive alongside leftover uncompressed dir
    with tarfile.open(raw_dir / "1700000000.tar.gz", "w:gz") as tar:
        tar.add(raw_dir / "1700000000", arcname="1700000000")

    recorder = MarketRecorder(cfg)
    recorder._rotate_and_compress()
    assert not (raw_dir / "1700000000").exists()
    assert (raw_dir / "1700000300").is_dir()
    assert "1700000000" in json.loads(cfg.recorder.manifest_file.read_text(encoding="utf-8"))["windows"]


def test_compact_recorder_aggregation_filtering_and_auto_stop(tmp_path: Path, monkeypatch):
    raw_dir = tmp_path / "raw_compact"
    raw_dir.mkdir(parents=True)
    cfg = PolybotConfig()
    cfg.recorder.raw_dir = raw_dir
    cfg.recorder.compact_recording = True
    cfg.recorder.binance_sample_ms = 100
    cfg.recorder.max_duration_hours = 168.0
    cfg.recorder.min_free_disk_gb = 1.5

    recorder = MarketRecorder(cfg)
    wdir = raw_dir / "1700000000"
    recorder.current_writer = WindowWriter(wdir)
    recorder.current_metadata = {"tokens": {"Up": "tok-up", "Down": "tok-dn"}}

    # 1. Binance sub-100ms fills coalesce into 1 bucket keeping volume & aggressor flow
    recorder._on_binance_tick({"received_at_ms": 1700000000010, "timestamp_ms": 1700000000005, "price": 60000.0, "raw": {"q": "0.10", "m": False}})
    recorder._on_binance_tick({"received_at_ms": 1700000000050, "timestamp_ms": 1700000000045, "price": 60000.2, "raw": {"q": "0.25", "m": True}})
    recorder._on_binance_tick({"received_at_ms": 1700000000150, "timestamp_ms": 1700000000145, "price": 60000.5, "raw": {"q": "0.05", "m": False}})
    recorder._flush_binance_bucket()

    # 2. CLOB strips bloat/old-window tokens while retaining active books, deltas, and trade prints
    recorder._on_clob_message({
        "received_at_ms": 1700000000100,
        "raw": {"market": "0xold", "price_changes": [{"asset_id": "tok-old-window", "price": "0.50", "size": "10", "side": "BUY", "hash": "abc"}]},
    })
    recorder._on_clob_message({
        "received_at_ms": 1700000000200,
        "raw": {"market": "0xnew", "event_type": "book", "asset_id": "tok-up", "hash": "xyz", "bids": [{"price": "0.89", "size": "50"}], "asks": [{"price": "0.90", "size": "50"}]},
    })
    recorder._on_clob_message({
        "received_at_ms": 1700000000300,
        "raw": {"event_type": "last_trade_price", "asset_id": "tok-dn", "price": "0.10", "size": "5", "side": "SELL"},
    })
    recorder.current_writer.close()

    bn_lines = [json.loads(line) for line in (wdir / "binance.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(bn_lines) == 2
    assert bn_lines[0]["n"] == 2
    assert bn_lines[0]["buy_qty"] == 0.1
    assert bn_lines[0]["sell_qty"] == 0.25
    assert "raw" not in bn_lines[0]

    mkt_lines = [json.loads(line) for line in (wdir / "market.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(mkt_lines) == 2
    assert "market" not in mkt_lines[0]["raw"]
    assert "hash" not in mkt_lines[0]["raw"]
    assert mkt_lines[1]["raw"]["event_type"] == "last_trade_price"

    # 3. Auto-stop checks: 168h elapsed OR free disk below 1.5 GB
    recorder._started_at_ts = 1000.0
    assert recorder._check_auto_stop_limits(now_ts=1000.0 + 167 * 3600.0) is None
    assert "168.00h" in (recorder._check_auto_stop_limits(now_ts=1000.0 + 168.5 * 3600.0) or "")

    from collections import namedtuple
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    monkeypatch.setattr("polybot.recorder.shutil.disk_usage", lambda _p: DiskUsage(20 * 1024**3, 19 * 1024**3, 1 * 1024**3))
    assert "safety floor" in (recorder._check_auto_stop_limits(now_ts=2000.0) or "")
