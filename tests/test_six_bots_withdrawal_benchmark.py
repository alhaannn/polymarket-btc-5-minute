"""
Tests for Notebook 08 (`08_six_bots_withdrawal_benchmark.ipynb`) and
`SixBotsBenchmarkRunner`:
- Exact cash-flow conservation across all 6 Capital-Splitting Bots & 5 Withdrawal policies
- Proportional split rebalancing ($10/$20/$50), +100% / +40% sprint sweep loops, and 1L IST midnight stops
- Milestone daily withdrawal calculator (`$10 / $20 / $35 / $50 / $100 / $250`)
- End-to-end `SixBotsBenchmarkRunner` execution + S3/CSV exports (`LIGHT_ARTIFACTS`)
- Valid nbformat 4 JSON and 45s console heartbeat parity in `08_six_bots_withdrawal_benchmark.ipynb`
"""
from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

from polybot.research.ingestion import run_streaming_etl
from polybot.research.pipeline import (
    MILESTONE_EQUITIES_USD,
    SIGNAL_TEMPLATES,
    SIX_BOT_SPECS,
    WITHDRAWAL_POLICIES,
    SixBotsBenchmarkConfig,
    SixBotsBenchmarkRunner,
    TradeReturnEvent,
    compute_milestone_withdrawal_schedule,
    simulate_bot_monte_carlo,
    simulate_bot_on_events,
)
from scripts.fetch_kaggle_results import LIGHT_ARTIFACTS


def _make_event(day_idx: int, slot: int, roi: float) -> TradeReturnEvent:
    # IST 00:00 UTC offset -> step cleanly across distinct IST calendar days
    ws = 1798000000 + day_idx * 86400 + slot * 300
    from polybot.research.pipeline.six_bots_withdrawal_benchmark import ist_day_from_ts

    return TradeReturnEvent(
        window_start=ws,
        ist_day=ist_day_from_ts(ws),
        roi=roi,
        entry_price=0.90,
        exit_rule_id="R46" if roi < 0 and roi > -0.9 else "SETTLE",
        is_win=roi > 0.0,
        split="OOS",
    )


def test_conservation_and_sprint_stop_across_all_6_bots():
    # Day 0: 10 winning trades (+10% each), Day 1: 1 loss then 4 wins (1L stop tests!), Day 2: 6 wins
    events = (
        [_make_event(0, i, 0.10) for i in range(10)]
        + [_make_event(1, 0, -1.0)]
        + [_make_event(1, i, 0.10) for i in range(1, 5)]
        + [_make_event(2, i, 0.10) for i in range(6)]
    )

    for bot in SIX_BOT_SPECS:
        for w_pol in WITHDRAWAL_POLICIES:
            res = simulate_bot_on_events(
                events=events,
                bot=bot,
                initial_seed_usd=20.0,
                active_cap_usd=50.0,
                withdrawal_policy=w_pol,
            )
            # Exact accounting identity: remaining equity + pocketed withdrawals == seed + trading PnL
            assert abs((res.final_equity_usd + res.total_withdrawn_usd) - (20.0 + res.net_trading_pnl_usd)) <= 0.03
            assert abs(res.final_equity_usd - (res.active_equity_usd + res.protected_equity_usd)) <= 0.02

    # Verify strict 1-loss IST midnight stop on Bot 2 vs Bot 1 continuous
    bot1 = SIX_BOT_SPECS[0]
    bot2 = SIX_BOT_SPECS[1]
    r1 = simulate_bot_on_events(events, bot1, initial_seed_usd=20.0, active_cap_usd=50.0)
    r2 = simulate_bot_on_events(events, bot2, initial_seed_usd=20.0, active_cap_usd=50.0)
    assert r1.skipped_daily_stop == 0
    assert r2.skipped_daily_stop == 4  # Day 1's 4 subsequent trades skipped after loss #1
    assert r2.sprint_cycles_completed >= 1  # Day 0 doubled initial 50% active bullet ($10 -> $20+)


def test_bot4_ratchet_sweeps_faster_than_bot3():
    # 5 consecutive wins of +10% each -> 1.1^4 = 1.464x crosses Bot 4's +40% ratchet (not Bot 3's +100%)
    events = [_make_event(0, i, 0.10) for i in range(5)]
    bot3 = next(b for b in SIX_BOT_SPECS if b.bot_id == "Bot3_Split25_Loop2x_1L")
    bot4 = next(b for b in SIX_BOT_SPECS if b.bot_id == "Bot4_Split20_Ratchet40_1L")

    r3 = simulate_bot_on_events(events, bot3, initial_seed_usd=20.0, active_cap_usd=50.0)
    r4 = simulate_bot_on_events(events, bot4, initial_seed_usd=20.0, active_cap_usd=50.0)
    assert r4.sprint_cycles_completed >= 1
    assert r3.sprint_cycles_completed == 0


def test_milestone_withdrawal_schedule_and_floor_protection():
    events = []
    for d in range(8):
        for s in range(6):
            roi = -0.50 if (d == 3 and s == 2) else 0.10
            events.append(_make_event(d, s, roi))

    sched = compute_milestone_withdrawal_schedule(
        events=events,
        bots=SIX_BOT_SPECS[:2],
        milestones_usd=(10.0, 20.0, 50.0, 100.0),
        withdrawal_policies=(WITHDRAWAL_POLICIES[0], WITHDRAWAL_POLICIES[-1]),
        active_cap_usd=50.0,
        n_mc_paths=40,
        horizon_days=10,
        seed=7,
    )
    assert len(sched) == 4 * 2 * 2
    lad_20 = [r for r in sched if r["withdrawal_policy"] == "W_MilestoneLadder" and r["milestone_equity_usd"] == 20.0]
    lad_100 = [r for r in sched if r["withdrawal_policy"] == "W_MilestoneLadder" and r["milestone_equity_usd"] == 100.0]
    assert lad_20 and lad_100
    assert lad_20[0]["skim_pct_at_milestone"] == 25.0
    assert lad_100[0]["skim_pct_at_milestone"] == 55.0
    assert lad_100[0]["mc30_median_withdrawn_usd"] > lad_20[0]["mc30_median_withdrawn_usd"]
    assert MILESTONE_EQUITIES_USD == (10.0, 20.0, 35.0, 50.0, 100.0, 250.0)

    mc_res = simulate_bot_monte_carlo(
        events=events,
        bot=SIX_BOT_SPECS[5],
        initial_seed_usd=20.0,
        active_cap_usd=50.0,
        withdrawal_policy=WITHDRAWAL_POLICIES[-1],
        horizon_days=10,
        n_paths=25,
        seed=11,
    )
    assert mc_res["n_paths"] == 25
    assert mc_res["median_wealth_usd"] >= 20.0


def _write_synthetic_window_tar(tmp_dir: Path, ws: int, winner: str, reverse_late: bool = False) -> Path:
    k = 90000.0
    up_tok = f"up_{ws}"
    dn_tok = f"dn_{ws}"
    meta = {"window_start": ws, "window_end": ws + 300, "strike_price_k": k, "up_token_id": up_tok, "down_token_id": dn_tok}
    res = {"winner": winner, "final_twap_60s": k + 50.0 if winner == "Up" else k - 50.0}
    cl_rows, bn_rows, mkt_rows = [], [], []
    for dt in range(180, 275, 2):
        ts_ms = (ws + dt) * 1000
        if reverse_late and dt >= 245:
            px = k - 15.0
            bid_u, ask_u = 0.44, 0.46
        else:
            px = k + 75.0 + (0.4 if dt % 4 == 0 else -0.4)
            bid_u, ask_u = 0.88, 0.90
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink_twap", "price": k + 35.0}))
        bn_rows.append(json.dumps({"timestamp_ms": ts_ms, "price": px, "qty": 1.0, "buy_qty": 0.8, "sell_qty": 0.2, "n": 3}))
        mkt_rows.append(json.dumps({"received_at_ms": ts_ms, "raw": {"event_type": "book", "asset_id": up_tok, "bids": [{"price": f"{bid_u:.2f}", "size": "100"}], "asks": [{"price": f"{ask_u:.2f}", "size": "100"}]}}))
        mkt_rows.append(json.dumps({"received_at_ms": ts_ms, "raw": {"event_type": "book", "asset_id": dn_tok, "bids": [{"price": f"{max(0.01, 1.0-ask_u):.2f}", "size": "100"}], "asks": [{"price": f"{min(0.99, 1.0-bid_u):.2f}", "size": "100"}]}}))

    out_tar = tmp_dir / f"{ws}.tar.gz"
    with tarfile.open(out_tar, "w:gz") as tf:
        for name, txt in (
            (f"{ws}/metadata.json", json.dumps(meta)),
            (f"{ws}/resolution.json", json.dumps(res)),
            (f"{ws}/chainlink.jsonl", "\n".join(cl_rows)),
            (f"{ws}/binance.jsonl", "\n".join(bn_rows)),
            (f"{ws}/market.jsonl", "\n".join(mkt_rows)),
        ):
            data = txt.encode("utf-8")
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return out_tar


def test_six_bots_runner_end_to_end_smoke(tmp_path: Path):
    tars_dir = tmp_path / "tars"
    tars_dir.mkdir(parents=True)
    base_ws = 1797800000
    tars = [
        _write_synthetic_window_tar(
            tars_dir,
            base_ws + i * 300,
            winner=("Down" if i % 6 == 5 else "Up"),
            reverse_late=(i % 6 == 5),
        )
        for i in range(12)
    ]
    cache_dir = tmp_path / "parquet_cache"
    run_streaming_etl(output_dir=cache_dir, local_tar_paths=tars, batch_size=6, sample_interval_ms=250)

    cfg = SixBotsBenchmarkConfig(
        mode="parquet_only",
        run_id="smoke_six_bots",
        cache_dir=cache_dir,
        working_dir=tmp_path / "work",
        precompute_workers=1,
        replay_workers=1,
        warmup_windows=2,
        seed_equities_usd=(10.0,),
        active_caps_usd=(25.0,),
        milestone_equities_usd=(10.0, 20.0, 50.0),
        n_mc_simulations=20,
        n_mc_matrix_paths=10,
        n_mc_milestone_paths=10,
        mc_horizon_days=5,
        log_interval_sec=5.0,
        console_log_interval_sec=45.0,
    )
    res = SixBotsBenchmarkRunner(cfg).run(
        signal_specs=SIGNAL_TEMPLATES[:2],
        bots=SIX_BOT_SPECS[:3],
        withdrawal_policies=(WITHDRAWAL_POLICIES[0], WITHDRAWAL_POLICIES[-1]),
    )
    assert res.total_windows == 12
    assert len(res.signal_baselines) == 2
    assert len(res.matrix_rows) >= 6
    assert len(res.withdrawal_schedule_rows) == 3 * 3 * 2

    bundle = Path(res.export_summary["bundle_dir"])
    for fname in (
        "six_bots_signal_baselines.csv",
        "six_bots_full_matrix.csv",
        "six_bots_mc_summary.csv",
        "six_bots_withdrawal_schedule.csv",
        "FINAL_RECOMMENDATION.md",
        "validation_report.md",
    ):
        assert (bundle / fname).exists(), f"Missing exported artifact: {fname}"
        if fname.endswith(".csv"):
            assert fname in LIGHT_ARTIFACTS


def test_notebook_08_valid_json_and_45s_heartbeat():
    assert SixBotsBenchmarkConfig(run_id="x").replay_workers == 1
    assert SixBotsBenchmarkConfig(run_id="x").console_log_interval_sec == 45.0
    nb_path = Path("kaggle/notebooks/08_six_bots_withdrawal_benchmark.ipynb")
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    full_src = "\n".join("".join(c["source"]) for c in nb["cells"])
    assert 'CONSOLE_LOG_INTERVAL_SEC = float(os.getenv("POLYBOT_CONSOLE_LOG_INTERVAL_SEC", "45.0"))' in full_src
    assert 'REPLAY_WORKERS = int(os.getenv("POLYBOT_REPLAY_WORKERS", "1"))' in full_src
    assert "SixBotsBenchmarkRunner" in full_src
    assert "dataset_manifest.json" in full_src
    assert "fetch_kaggle_results.py" in full_src
