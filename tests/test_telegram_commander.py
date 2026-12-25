import datetime
import io
import json
import sqlite3
import tarfile
from pathlib import Path

from scripts.s3_nightly_sync import IST
from scripts.telegram_commander import TELEGRAM_MENU_COMMANDS, TelegramCommander


def _seed_paper_db(db_path: Path, day_ts: float, eq_cents: int, trades):
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE capital_state (id INTEGER PRIMARY KEY, total_equity_cents INTEGER, daily_shutdown_status TEXT)")
    conn.execute("INSERT INTO capital_state VALUES (1, ?, 'NONE')", (eq_cents,))
    conn.execute("CREATE TABLE capital_transactions (idempotency_key TEXT, created_at_ts REAL)")
    conn.execute("INSERT INTO capital_transactions VALUES ('equity-reset-1', ?)", (day_ts - 500,))
    conn.execute(
        "CREATE TABLE paper_trades (slug TEXT, side TEXT, winner TEXT, trigger_prob REAL, avg_price REAL, stake_usd REAL, pnl_usd REAL, exec_ts REAL, status TEXT)"
    )
    for row in trades:
        conn.execute("INSERT INTO paper_trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'SETTLED')", row)
    conn.commit()
    conn.close()


def _make_tar_with_binance(path: Path, ts_ms: int, buy_qty: float, sell_qty: float):
    line = (json.dumps({"price": 48000.0, "timestamp_ms": ts_ms, "buy_qty": buy_qty, "sell_qty": sell_qty}) + "\n").encode("utf-8")
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo(name="binance.jsonl")
        info.size = len(line)
        tar.addfile(info, io.BytesIO(line))


def test_whitelist_and_no_trade_control_commands(tmp_path):
    cmd = TelegramCommander(bot_token="tok", allowed_chat_id="1203757271", data_dir=tmp_path)
    # Unauthorized user is completely ignored
    assert cmd.handle_text("999999", "/status") is None
    assert cmd.handle_text(111111, "/pnl") is None
    # Pause / resume intentionally excluded
    names = {c["command"] for c in TELEGRAM_MENU_COMMANDS}
    assert "pause" not in names and "resume" not in names
    assert "Unknown Command" in cmd.handle_text("1203757271", "/pause b0")


def test_all_apple_html_commands(tmp_path):
    data_dir = tmp_path / "data"
    raw_dir = data_dir / "raw"
    logs_dir = tmp_path / "pm2logs"
    raw_dir.mkdir(parents=True)
    logs_dir.mkdir(parents=True)

    now_dt = datetime.datetime(2026, 12, 8, 22, 0, 0, tzinfo=IST)
    now_ts = now_dt.timestamp()
    w1 = int((now_dt - datetime.timedelta(hours=2)).timestamp())
    w2 = int((now_dt - datetime.timedelta(hours=1)).timestamp())

    _seed_paper_db(
        data_dir / "paper_ledger.db",
        now_ts - 10800,
        9228,
        [
            (f"btc-updown-5m-{w1}", "Up", "Up", 0.90, 0.90, 5.0, 0.55, w1 + 230.0),
            (f"btc-updown-5m-{w2}", "Up", "Down", 0.89, 0.91, 5.0, -5.03, w2 + 260.0),
        ],
    )
    _make_tar_with_binance(raw_dir / f"{w1}.tar.gz", int((w1 + 220) * 1000), 4.0, 1.0)
    _make_tar_with_binance(raw_dir / f"{w2}.tar.gz", int((w2 + 250) * 1000), 1.0, 8.0)

    status_file = data_dir / "s3_sync_status.json"
    status_file.write_text(
        json.dumps({
            "overall_status": "VERIFIED",
            "last_run_ist": "2026-12-08 20:00:00 IST",
            "bucket": "alphora-polymarket-btc-archive",
            "uploaded_new_count": 5,
            "verified_total_count": 1065,
            "failed_count": 0,
            "corrupt_count": 0,
            "db_ok_count": 4,
            "db_total_count": 4,
            "s3_total_gb": 2.833,
            "days_recorded": 4,
            "days_complete": 3,
            "prune_enabled": False,
            "days_history": [
                {"day_number": 4, "ist_date": "2026-12-08", "local_windows": 232, "s3_verified_windows": 232, "failed_count": 0, "corrupt_count": 0, "db_backed_up": True, "size_mb": 839.6},
            ],
        }),
        encoding="utf-8",
    )
    (logs_dir / "polybot-recorder-error.log").write_text("line1\nline2 <ok>\n", encoding="utf-8")

    sent = []
    cmd = TelegramCommander(
        bot_token="tok",
        allowed_chat_id="1203757271",
        data_dir=data_dir,
        raw_dir=raw_dir,
        status_file=status_file,
        pm2_log_dir=logs_dir,
        pm2_provider=lambda: [{"name": "polybot-paper", "status": "ONLINE", "uptime": "3d 1h", "mem_mb": 104.0, "cpu": 0.0, "restarts": 0}],
        recorder_provider=lambda: {
            "status": "RECORDING",
            "session": {"elapsed_formatted": "4d 4h", "progress_pct": 59.5, "stop_eta_ist": "2026-12-12 02:39 IST"},
            "window": {"slug": "btc-updown-5m-1796745000", "elapsed_sec": 120, "strike_K": 48100.5, "writer_queue_size": 3},
            "market": {"chainlink_price": 48120.0, "basis_usd": 12.5},
            "feeds": {"overall_healthy": True, "chainlink": {"gaps": 0}, "binance": {"gaps": 0}, "clob": {"connected": True}},
            "storage": {"disk_free_gb": 10.99, "raw_dir_mb": 2900.0, "compressed_windows": 1065},
        },
        sync_runner=lambda **kw: {
            "overall_status": "VERIFIED",
            "last_run_ist": "2026-12-08 22:45:00 IST",
            "uploaded_new_count": 12,
            "verified_total_count": 1077,
            "failed_count": 0,
            "corrupt_count": 0,
            "db_ok_count": 4,
            "db_total_count": 4,
            "s3_total_gb": 2.86,
            "ec2_free_gb": 10.95,
        },
        telegram_sender=lambda t, c, m: (sent.append(m) or True, ""),
    )

    (tmp_path / ".env").write_text(
        "STRATEGY_VARIANT=M05_R31_R46_C11_C08\nSIZING_MODE=regime_kelly\nRISK_OVERLAY=c08_equity_ema\nMICRO_STAKE_CAP_USD=15.00\nREQUIRE_OFI_ALIGN=true\nTRAILING_PROB_STOP=true\n",
        encoding="utf-8",
    )
    (tmp_path / ".env.paper").write_text(
        "STRATEGY_VARIANT=M10_R5x_R46_C07_C10\nSIZING_MODE=inverse_risk\nRISK_OVERLAY=c10_daily_cap\nENABLE_R48_CONF_TIER=true\nENABLE_R50_WR_THROTTLE=true\nTRAILING_PROB_STOP=true\n",
        encoding="utf-8",
    )
    (tmp_path / ".env.paper2").write_text(
        "STRATEGY_VARIANT=M08_ER20_R46_P50_C11_C08\nSIZING_MODE=regime_kelly\nRISK_OVERLAY=c08_equity_ema\nMIN_ER_120S=0.20\nTRAILING_PROB_STOP=true\nTRAILING_PROB_MAX_EXIT_PROB=0.50\nTRAILING_PROB_PERSIST_SEC=1.5\n",
        encoding="utf-8",
    )
    _seed_paper_db(data_dir / "live_ledger.db", now_ts - 10800, 1308, [
        (f"btc-updown-5m-{w1}", "Up", "Up", 0.90, 0.90, 1.0, 0.11, w1 + 225.0),
    ])

    assert "<blockquote>" in cmd.handle_text("1203757271", "/help")
    assert "polybot-paper" in cmd.handle_text("1203757271", "/status")
    pnl_msg = cmd.handle_text("1203757271", "/pnl", now_ts=now_ts)
    assert "$92.28" in pnl_msg and "PF " in pnl_msg and "M05_R31_R46_C11_C08" in pnl_msg
    assert "t≤245s" not in pnl_msg
    trades_msg = cmd.handle_text("1203757271", "/trades", now_ts=now_ts)
    assert "Recent Trades" in trades_msg and "M10_R5x_R46_C07_C10" in trades_msg
    streak_msg = cmd.handle_text("1203757271", "/streak", now_ts=now_ts)
    assert "BE%" in streak_msg and "AvgW" in streak_msg
    cfg_msg = cmd.handle_text("1203757271", "/config", now_ts=now_ts)
    assert "Active Fleet Configs" in cfg_msg and "R31" in cfg_msg and "ER≥0.20" in cfg_msg and "R46 P≤0.50 1.5s" in cfg_msg
    audit_msg = cmd.handle_text("1203757271", "/audit", now_ts=now_ts)
    assert "Exit &amp; ER Audit" in audit_msg and "M05+R31" in audit_msg and "M08+ER20" in audit_msg
    losses_msg = cmd.handle_text("1203757271", "/losses", now_ts=now_ts)
    assert str(w2) in losses_msg and "Up-&gt;Down" in losses_msg
    cmp_msg = cmd.handle_text("1203757271", "/compare", now_ts=now_ts)
    assert "B0 + R1+R2+R6" in cmp_msg and "1C 20%" in cmp_msg
    rec_msg = cmd.handle_text("1203757271", "/recorder", now_ts=now_ts)
    assert "btc-updown-5m-1796745000" in rec_msg
    s3_msg = cmd.handle_text("1203757271", "/s3", now_ts=now_ts)
    assert "1,065" in s3_msg or "1065" in s3_msg
    sync_msg = cmd.handle_text("1203757271", "/sync_now")
    assert "VERIFIED" in sync_msg and len(sent) == 1
    logs_msg = cmd.handle_text("1203757271", "/logs recorder")
    assert "line2 &lt;ok&gt;" in logs_msg


def test_status_falls_back_to_paper_feeds_when_recorder_stopped(tmp_path):
    cmd = TelegramCommander(
        bot_token="tok",
        allowed_chat_id="1203757271",
        data_dir=tmp_path,
        pm2_provider=lambda: [{"name": "polybot-paper", "status": "ONLINE", "uptime": "6h", "mem_mb": 72.0, "cpu": 0.0, "restarts": 0}],
        recorder_provider=lambda: None,
        paper_provider=lambda: {
            "feed_status": "CONNECTED",
            "staleness_sec": 0.25,
            "edge_telemetry": {"feed_healthy": True, "feed_reason": "OK"},
        },
    )
    st_msg = cmd.handle_text("1203757271", "/status")
    assert "🟢 Feeds" in st_msg
    assert "LIVE (Paper" in st_msg
    assert "UNAVAILABLE" not in st_msg


def test_anchor_seed_propagates_to_telegram_and_live_digest(tmp_path):
    """Once equity-reset-anchor-2000 exists in live_ledger.db, Telegram and digest use $20.00 seed."""
    from polybot.capital import CapitalManager
    from scripts.live_daily_digest import query_live_snapshot, resolve_live_digest_meta
    from scripts.telegram_commander import _compute_rich_bot_stats

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "live_ledger.db"
    cap_mgr = CapitalManager(db_path=db_path, starting_equity_usd=19.64, sizing_mode="regime_kelly", risk_overlay="c08_equity_ema")
    cap_mgr.process_settlement("s-pre-anchor", net_pnl_usd=0.60, fee_usd=0.01, trading_day="2026-12-25")
    cap_mgr.ensure_equity_milestone_anchor(20.0)

    (tmp_path / ".env").write_text(
        "STRATEGY_VARIANT=M08_ER20_R46_P50_C11_C08\n"
        "STARTING_EQUITY_USD=19.64\n"
        "SIZING_MODE=regime_kelly\n"
        "RISK_OVERLAY=c08_equity_ema\n",
        encoding="utf-8",
    )
    (data_dir / "live_control_state.json").write_text('{"paused": false}', encoding="utf-8")

    stats = _compute_rich_bot_stats(data_dir, "live", ".env", "live_ledger.db", 0.0, 9999999999.0)
    assert stats is not None
    assert stats["seed_usd"] == 20.0
    assert abs(stats["acct_roi"] - ((20.24 - 20.0) / 20.0 * 100.0)) < 1e-4

    rep = query_live_snapshot(data_dir, 0.0, 9999999999.0)
    assert rep is not None and rep.get("anchor_seed_usd") == 20.0
    meta = resolve_live_digest_meta(tmp_path / ".env", data_dir / "live_control_state.json", rep=rep)
    assert meta["seed_usd"] == 20.0


