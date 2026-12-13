import json
import time

from starlette.testclient import TestClient

from polybot.config import PolybotConfig
from polybot.dashboard.auth import AuthManager, hash_secret
from polybot.dashboard.recorder_server import create_recorder_dashboard_app
from polybot.recorder import MarketRecorder


def test_recorder_dashboard_state_logs_and_auth(tmp_path):
    cfg = PolybotConfig()
    cfg.recorder.raw_dir = tmp_path / "raw"
    cfg.recorder.manifest_file = cfg.recorder.raw_dir / "manifest.json"
    cfg.recorder.max_duration_hours = 168.0
    cfg.recorder.min_free_disk_gb = 1.5
    cfg.recorder.raw_dir.mkdir(parents=True, exist_ok=True)

    # Seed one compressed archive + manifest + active folder
    tar_path = cfg.recorder.raw_dir / "1796418000.tar.gz"
    tar_path.write_bytes(b"x" * 2048)
    (cfg.recorder.raw_dir / "manifest.json").write_text(
        json.dumps({
            "windows": {
                "1796418000": {"archive": "1796418000.tar.gz", "winner": "Up"}
            }
        }),
        encoding="utf-8",
    )

    rec = MarketRecorder(cfg)
    rec._running = True
    rec._started_at_ts = time.time() - 3600.0
    rec.current_window_start = 1796418300
    rec.strike_price_K = 48500.0
    rec.health.record_tick("chainlink", 48510.0, int(time.time() * 1000))
    rec.health.record_tick("binance", 48520.0, int(time.time() * 1000))
    rec._bn_raw_events = 100
    rec._bn_bucket_flushes = 10
    rec._clob_raw_events = 50
    rec._clob_kept_events = 25
    rec._log_buffer.appendleft({
        "ts": time.time(),
        "time_ist": "02:55:00",
        "level": "INFO",
        "logger": "polybot.recorder",
        "message": "HEARTBEAT test",
    })

    # Public (no auth) smoke test
    app_open = create_recorder_dashboard_app(rec, auth_mgr=None)
    client_open = TestClient(app_open)

    idx = client_open.get("/")
    assert idx.status_code == 200
    assert "Polymarket 5m Data Recorder" in idx.text

    st_res = client_open.get("/api/recorder/state")
    assert st_res.status_code == 200
    data = st_res.json()
    assert data["status"] == "RECORDING"
    assert data["session"]["max_duration_hours"] == 168.0
    assert data["feeds"]["binance"]["compression_ratio"] == 10.0
    assert data["feeds"]["clob"]["kept_pct"] == 50.0
    assert data["storage"]["compressed_windows"] == 1
    assert len(data["storage"]["recent_windows"]) == 1

    logs_res = client_open.get("/api/recorder/logs?limit=10")
    assert logs_res.status_code == 200
    assert logs_res.json()[0]["message"] == "HEARTBEAT test"

    # Auth-gated test + stop trigger
    auth = AuthManager(
        username="admin",
        password_hash=hash_secret("secret123"),
        session_secret="test-secret",
    )
    stopped_called = []
    rec.set_stop_callback(lambda: stopped_called.append(True))

    app_auth = create_recorder_dashboard_app(rec, auth_mgr=auth)
    client_auth = TestClient(app_auth, follow_redirects=False)

    assert client_auth.get("/").status_code == 303
    assert client_auth.get("/api/recorder/state").status_code == 401

    login_res = client_auth.post("/api/auth/login", json={"username": "admin", "password": "secret123"})
    assert login_res.status_code == 200

    assert client_auth.get("/api/recorder/state").status_code == 200
    stop_res = client_auth.post("/api/recorder/stop")
    assert stop_res.status_code == 200
    assert stopped_called == [True]
    assert rec.get_dashboard_snapshot()["status"] == "STOPPED"


def test_recorder_dashboard_auth_from_config(tmp_path):
    from polybot.main import run_recorder
    import asyncio
    from unittest.mock import AsyncMock, patch

    cfg = PolybotConfig()
    cfg.recorder.raw_dir = tmp_path / "raw"
    cfg.recorder.manifest_file = cfg.recorder.raw_dir / "manifest.json"
    cfg.dashboard.enabled = True
    cfg.dashboard.auth_enabled = True
    cfg.dashboard.auth_username = "admin"
    cfg.dashboard.auth_password_hash = hash_secret("pw123")
    cfg.dashboard.auth_session_secret = "s3cr3t"
    cfg.dashboard.port = 18084

    async def _exercise():
        with patch("polybot.recorder.MarketRecorder.start", new=AsyncMock()) as m_start, \
             patch("polybot.recorder.MarketRecorder.stop", new=AsyncMock()) as m_stop, \
             patch("polybot.dashboard.recorder_server.RecorderDashboardServer.start", new=AsyncMock()) as d_start, \
             patch("polybot.dashboard.recorder_server.RecorderDashboardServer.stop", new=AsyncMock()) as d_stop, \
             patch("polybot.main.MarketRecorder") as cls_rec:
            inst = cls_rec.return_value
            inst.auto_stop_requested = True
            inst.stop_reason = "test"
            inst.start = m_start
            inst.stop = m_stop
            await run_recorder(cfg, started_at_ts=1796418579.0)
            d_start.assert_awaited_once()
            d_stop.assert_awaited_once()
            m_start.assert_awaited_once_with(started_at_ts=1796418579.0)

    asyncio.run(_exercise())


def test_recorder_dashboard_s3_refresh_and_continuous_mode(tmp_path):
    from unittest.mock import patch

    cfg = PolybotConfig()
    cfg.recorder.data_dir = tmp_path / "data"
    cfg.recorder.raw_dir = cfg.recorder.data_dir / "raw"
    cfg.recorder.raw_dir.mkdir(parents=True)
    cfg.recorder.max_duration_hours = 0.0
    cfg.dashboard.auth_enabled = False

    rec = MarketRecorder(cfg)
    app = create_recorder_dashboard_app(rec, auth_mgr=None)
    client = TestClient(app)

    fake_live = {
        "bucket": "test-bkt",
        "region": "eu-west-1",
        "fetched_at_ts": 1796800000.0,
        "s3_total_bytes": 6 * (1024 ** 3),
        "s3_total_gb": 6.0,
        "s3_raw_gb": 5.8,
        "s3_dbs_mb": 14.5,
        "s3_research_mb": 2.6,
        "s3_status_mb": 0.01,
        "s3_total_objects": 2043,
        "prefixes": {"raw": {"bytes": int(5.8 * (1024 ** 3)), "objects": 2012}},
        "s3_bill_estimate": {
            "region": "eu-west-1",
            "current_monthly_usd": 0.184,
            "projected_30d_monthly_usd": 0.77,
        },
    }

    with patch("polybot.recorder.scan_s3_bucket_usage", return_value=fake_live):
        refresh_res = client.post("/api/recorder/s3/refresh")

    assert refresh_res.status_code == 200
    body = refresh_res.json()
    assert body["status"] == "ok"
    assert body["s3_backup"]["live_s3_source"] == "s3_live"
    assert body["s3_backup"]["s3_total_gb"] == 6.0
    assert body["s3_backup"]["s3_research_mb"] == 2.6
    assert body["s3_backup"]["s3_total_objects"] == 2043
    assert body["s3_backup"]["s3_bill_estimate"]["current_monthly_usd"] > 0

    state = client.get("/api/recorder/state").json()
    assert state["session"]["max_duration_hours"] == 0.0
    assert state["s3_backup"]["s3_total_gb"] == 6.0

    html_text = client.get("/").text
    assert "rec-s3-bill" in html_text
    assert "btn-s3-refresh" in html_text
