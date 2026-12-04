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
