"""
Tests for Notebook 09 (`09_high_wr_volume_upgrade.ipynb`), `M37-M46` predictors,
`R55-R62` anti-chop / TWAP-lock / TWAP-guarded R46 exit rules, and
`HighWRUpgradeBenchmarkRunner`.
"""
from __future__ import annotations

import dataclasses
import io
import json
import tarfile
from pathlib import Path

from polybot.research.composer import compose_configuration
from polybot.research.engine.rule_evaluator import MultiRuleEvaluator, evaluate_post_entry_exits
from polybot.research.features.pipeline import FeatureSnapshot
from polybot.research.features.session import SessionContext
from polybot.research.ingestion import run_streaming_etl
from polybot.research.models import HIGH_WR_MODEL_IDS
from polybot.research.pipeline import (
    HighWRBenchmarkConfig,
    HighWRUpgradeBenchmarkRunner,
    build_stage_a_candidates,
    build_stage_b_candidates,
    select_top_stage_a_models,
)
from polybot.research.predictors import create_predictor
from polybot.research.predictors.base import ModelPrediction
from scripts.fetch_kaggle_results import LIGHT_ARTIFACTS


def _make_snapshot(**overrides) -> FeatureSnapshot:
    base = dict(
        window_start=1798000000,
        window_end=1798000300,
        timestamp_ms=1798000260000,
        elapsed_sec=260.0,
        tau_sec=40.0,
        strike_price_k=80000.0,
        cl_spot=80060.0,
        cl_twap_60s=80045.0,
        bn_spot=80062.0,
        kalman_cl_latent=80055.0,
        kalman_basis=2.0,
        vol_30s=0.00018,
        vol_180s=0.00018,
        vol_ratio=1.0,
        vol_parkinson=0.00018,
        vol_changepoint=0.00018,
        vwap_180s=80035.0,
        std_180s=25.0,
        sma_60s=80040.0,
        std_60s=20.0,
        ou_theta=0.05,
        ewma_drift_15s=0.0,
        ema_15s=80055.0,
        ema_60s=80040.0,
        macd_hist=5.0,
        kaufman_er_120s=0.25,
        roc_10s_z=0.5,
        vel_5s=1.0,
        vel_15s=1.0,
        delta_10s=5.0,
        spot_30s_ago=80040.0,
        variance_ratio_q4=1.10,
        sec_since_last_jump=45.0,
        ofi_5s=2.0,
        ofi_15s=3.0,
        ofi_30s=4.0,
        bn_vol_15s=5.0,
        hawkes_intensity=2.0,
        skew_120s=0.0,
        ex_kurt_120s=0.5,
        twap_locked_alpha=0.333,
        twap_partial_mean=80050.0,
        persistent_up_sec=35.0,
        persistent_down_sec=0.0,
        up_book={
            "best_bid": 0.89,
            "best_ask": 0.90,
            "spread": 0.01,
            "imbalance": 0.25,
            "bid_depth_usd": 120.0,
            "ask_depth_usd": 90.0,
            "microprice": 0.896,
            "ltp": 0.90,
        },
        down_book={
            "best_bid": 0.09,
            "best_ask": 0.11,
            "spread": 0.02,
            "imbalance": -0.20,
            "bid_depth_usd": 90.0,
            "ask_depth_usd": 120.0,
            "microprice": 0.098,
            "ltp": 0.10,
        },
        up_last_trade_price=0.90,
        down_last_trade_price=0.10,
        max_feed_age_ms=100.0,
    )
    base.update(overrides)
    return FeatureSnapshot(**base)


def test_m37_to_m46_causal_predictor_behaviors():
    assert len(HIGH_WR_MODEL_IDS) == 13
    sess = SessionContext()
    calm_snap = _make_snapshot()
    for mid in HIGH_WR_MODEL_IDS:
        pred = create_predictor(mid).predict_side(calm_snap, sess, "Up")
        assert 0.0 < pred.p_cal < 1.0
        assert pred.p_cal > 0.70

    # M41_ChanVolBridge87 drops probability sharply when fast changepoint vol spikes
    stressed_snap = _make_snapshot(vol_changepoint=0.00075)
    p41_calm = create_predictor("M41_ChanVolBridge87").predict_side(calm_snap, sess, "Up")
    p41_stress = create_predictor("M41_ChanVolBridge87").predict_side(stressed_snap, sess, "Up")
    assert p41_stress.p_cal < p41_calm.p_cal

    # M38_StrictConsensus88 takes conservative lower bound when Kalman lags spot
    div_snap = _make_snapshot(kalman_cl_latent=80010.0)
    p38_div = create_predictor("M38_StrictConsensus88").predict_side(div_snap, sess, "Up")
    p38_calm = create_predictor("M38_StrictConsensus88").predict_side(calm_snap, sess, "Up")
    assert p38_div.p_cal < p38_calm.p_cal

    # M45_MicroBook88 penalizes wide spread + negative imbalance
    thin_book = {**calm_snap.up_book, "best_bid": 0.85, "best_ask": 0.90, "spread": 0.05, "imbalance": -0.60}
    p45_tight = create_predictor("M45_MicroBook88").predict_side(calm_snap, sess, "Up")
    p45_thin = create_predictor("M45_MicroBook88").predict_side(_make_snapshot(up_book=thin_book), sess, "Up")
    assert p45_thin.p_cal < p45_tight.p_cal


def test_r55_to_r62_tick_rules_and_twap_guarded_r46_exit():
    sess = SessionContext()
    cfg_r55_59 = compose_configuration(
        model_id="M46_M08_Refined88",
        rule_ids=(
            "R55_AdaptiveER_TwapLock",
            "R56_VarianceRatioTrend",
            "R57_SidePersistence15s",
            "R58_JumpCooldown20s",
            "R59_DualSpotTwapAgree",
            "R60_BookImbalanceAlign",
            "R61_TwapLeadStrength",
        ),
        compounding_ids=("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"),
    )
    ev = MultiRuleEvaluator(cfg_r55_59)
    snap_ok = _make_snapshot(kaufman_er_120s=0.15, elapsed_sec=260.0, twap_locked_alpha=0.33, twap_partial_mean=80050.0)
    pred_ok = ModelPrediction("M46_M08_Refined88", "Up", 0.95, 0.94, 1.8, 0.90, 0.03, True)
    assert ev.evaluate_tick(snap_ok, pred_ok, sess).passed is True

    # VR_q4 < 0.98 blocked by R56
    assert "R56_VarianceRatioTrend" in ev.evaluate_tick(_make_snapshot(variance_ratio_q4=0.80), pred_ok, sess).blocked_by
    # Persistence < 15s blocked by R57
    assert "R57_SidePersistence15s" in ev.evaluate_tick(_make_snapshot(persistent_up_sec=6.0), pred_ok, sess).blocked_by
    # Recent jump < 20s blocked by R58
    assert "R58_JumpCooldown20s" in ev.evaluate_tick(_make_snapshot(sec_since_last_jump=4.0), pred_ok, sess).blocked_by

    # R62_TwapGuardedR46Exit: suppresses panic exit when locked [240s, t] TWAP strongly leads K (>= 0.40 sigma)
    cfg_r62 = compose_configuration(
        model_id="M08_087_095",
        rule_ids=("R62_TwapGuardedR46Exit",),
        compounding_ids=("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"),
    )
    safe_locked_snap = _make_snapshot(
        elapsed_sec=265.0,
        tau_sec=35.0,
        twap_locked_alpha=0.42,
        twap_partial_mean=80060.0,
        vol_30s=0.00015,
        up_book={"best_bid": 0.65, "best_ask": 0.67, "spread": 0.02, "imbalance": 0.0},
    )
    res_suppressed = evaluate_post_entry_exits(
        snapshot=safe_locked_snap,
        side="Up",
        entry_price=0.90,
        current_model_prob=0.42,
        peak_post_entry_prob=0.95,
        config=cfg_r62,
        r46_persist_sec=2.0,
    )
    assert res_suppressed.should_exit is False

    # When locked TWAP collapses adverse/near K, R62 MUST fire!
    adverse_locked_snap = dataclasses.replace(safe_locked_snap, twap_partial_mean=79990.0)
    res_fires = evaluate_post_entry_exits(
        snapshot=adverse_locked_snap,
        side="Up",
        entry_price=0.90,
        current_model_prob=0.42,
        peak_post_entry_prob=0.95,
        config=cfg_r62,
        r46_persist_sec=2.0,
    )
    assert res_fires.should_exit is True
    assert res_fires.rule_id == "R62_TwapGuardedR46Exit"


def _write_synth_tar(
    dest: Path,
    ws: int,
    shift_usd: float,
    winner: str,
    ask_up: float,
    late_flip_usd: float | None = None,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    up_tok, dn_tok = "tok_up", "tok_dn"
    k = 80000.0
    slug = f"btc-updown-5m-{ws}"
    meta = json.dumps(
        {
            "slug": slug,
            "window_start": ws,
            "window_end": ws + 300,
            "tokens": {"Up": up_tok, "Down": dn_tok},
            "K": k,
        }
    )
    res = json.dumps(
        {
            "slug": slug,
            "winner": winner,
            "priceToBeat": k,
            "finalPrice": k + (shift_usd if winner == "Up" else -abs(shift_usd)),
        }
    )
    cl_rows, bn_rows, mkt_rows = [], [], []
    for dt in range(180, 290, 2):
        ts_ms = (ws + dt) * 1000
        if late_flip_usd is not None and dt >= 252:
            px = k + late_flip_usd
            twap_px = k + late_flip_usd
            cur_ask_up = 0.38
            cur_bid_up = 0.35
        else:
            px = k + shift_usd * (0.6 + 0.4 * ((dt - 180) / 110.0))
            twap_px = k + shift_usd * 0.7
            cur_ask_up = ask_up
            cur_bid_up = round(ask_up - 0.01, 2)
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px - 1.0}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms + 50, "feed": "chainlink_twap", "price": twap_px}))
        bn_rows.append(
            json.dumps(
                {
                    "timestamp_ms": ts_ms + 10,
                    "price": px,
                    "qty": 1.2,
                    "buy_qty": 0.9 if (px > k) else 0.3,
                    "sell_qty": 0.3 if (px > k) else 0.9,
                    "n": 4,
                }
            )
        )
        if dt in (180, 220, 240, 252, 260, 275):
            mkt_rows.append(
                json.dumps(
                    {
                        "received_at_ms": ts_ms + 20,
                        "raw": {
                            "event_type": "book",
                            "asset_id": up_tok,
                            "bids": [{"price": f"{cur_bid_up:.2f}", "size": "80"}],
                            "asks": [{"price": f"{cur_ask_up:.2f}", "size": "80.0"}],
                        },
                    }
                )
            )
            mkt_rows.append(
                json.dumps(
                    {
                        "received_at_ms": ts_ms + 25,
                        "raw": {
                            "event_type": "book",
                            "asset_id": dn_tok,
                            "bids": [{"price": f"{max(0.01, 1.0 - cur_ask_up - 0.01):.2f}", "size": "60"}],
                            "asks": [{"price": f"{max(0.02, 1.0 - cur_bid_up):.2f}", "size": "70"}],
                        },
                    }
                )
            )

    with tarfile.open(dest, "w:gz") as tar:
        for fname, lines in [
            ("metadata.json", meta),
            ("resolution.json", res),
            ("chainlink.jsonl", "\n".join(cl_rows)),
            ("binance.jsonl", "\n".join(bn_rows)),
            ("market.jsonl", "\n".join(mkt_rows)),
        ]:
            raw = lines.encode("utf-8")
            ti = tarfile.TarInfo(name=f"{ws}/{fname}")
            ti.size = len(raw)
            tar.addfile(ti, io.BytesIO(raw))
    return dest


def test_stage_selection_and_notebook_09_json():
    assert HighWRBenchmarkConfig(run_id="x").raw_prefix == "raw/"
    assert HighWRBenchmarkConfig(run_id="x").precompute_workers == 1
    stage_a = build_stage_a_candidates()
    assert len(stage_a) == 33  # 3 anchors + 10 models x 3 exits
    chosen = select_top_stage_a_models(
        [
            {"model_id": "M08_087_095", "full_trades": 300, "full_wr_pct": 95.2, "full_pf": 1.94, "bot6_w35_wealth_usd": 30.0},
            {"model_id": "M46_M08_Refined88", "full_trades": 270, "full_wr_pct": 97.4, "full_pf": 2.6, "bot6_w35_wealth_usd": 38.0},
            {"model_id": "M43_WideVolTrend86", "full_trades": 410, "full_wr_pct": 96.1, "full_pf": 2.4, "bot6_w35_wealth_usd": 45.0},
        ],
        incumbent_trades=300,
        top_k=6,
    )
    assert "M08_087_095" in chosen
    assert "M46_M08_Refined88" in chosen
    assert "M43_WideVolTrend86" in chosen
    stage_b = build_stage_b_candidates(chosen)
    assert any(c.is_incumbent for c in stage_b)
    assert len(stage_b) >= 40

    nb_path = Path("kaggle/notebooks/09_high_wr_volume_upgrade.ipynb")
    assert nb_path.exists()
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    src = "\n".join("".join(c.get("source", [])) for c in nb["cells"])
    assert "HighWRUpgradeBenchmarkRunner" in src
    assert 'CONSOLE_LOG_INTERVAL_SEC = float(os.getenv("POLYBOT_CONSOLE_LOG_INTERVAL_SEC", "45.0"))' in src

    for req_file in (
        "m08_forensic_losses.csv",
        "high_wr_stage_a_models.csv",
        "high_wr_stage_b_matrix.csv",
        "high_wr_leaderboard_tier_a.csv",
        "high_wr_leaderboard_tier_b.csv",
        "high_wr_mc_summary.csv",
        "PAPER2_SHADOW_RECOMMENDATION.md",
    ):
        assert req_file in LIGHT_ARTIFACTS


def test_high_wr_benchmark_e2e_dry_parquet_run(tmp_path: Path):
    # Check minimal Parquet runner wiring via mocked ETL parquet cache (if tars parse cleanly)
    raw_dir = tmp_path / "raw"
    cache_dir = tmp_path / "cache"
    for i in range(18):
        ws = 1798000000 + i * 300
        win = "Up" if i % 6 != 0 else "Down"
        shift = 70.0 if win == "Up" else 70.0  # create an intentional upset loss at i % 6 == 0!
        _write_synth_tar(raw_dir / f"w_{i}.tar.gz", ws=ws, shift_usd=shift, winner=win, ask_up=0.90)

    etl_res = run_streaming_etl(
        output_dir=cache_dir,
        local_tar_paths=sorted(raw_dir.glob("*.tar.gz")),
        batch_size=18,
        sample_interval_ms=2000,
        resume=False,
    )
    assert etl_res.windows_processed == 18

    cfg = HighWRBenchmarkConfig(
        run_id="test_high_wr_e2e",
        mode="parquet_only",
        cache_dir=cache_dir,
        working_dir=tmp_path / "work",
        export_root=tmp_path / "exports",
        precompute_workers=1,
        replay_workers=1,
        warmup_windows=2,
        stage_b_top_models=2,
        top_fast_mc_candidates=3,
        top_full_mc_candidates=2,
        n_mc_fast_paths=20,
        n_mc_full_paths=30,
        log_interval_sec=0.2,
        console_log_interval_sec=60.0,
    )
    res = HighWRUpgradeBenchmarkRunner(cfg).run()
    assert res.total_windows == 18
    assert res.incumbent_full_trades >= 2
    assert any(r["split"] == "DEV" for r in res.forensic_rows)
    assert len(res.stage_a_rows) == 33
    assert len(res.stage_b_rows) > 10

    # Verify SessionRunner actually executes R62_TwapGuardedR46Exit post-entry exits (not silently ignored as Hold)
    from polybot.research.engine import SessionRunner
    from polybot.research.ingestion import parse_tar_gz_stream
    rev_tar = _write_synth_tar(
        tmp_path / "raw_rev" / "w_rev.tar.gz",
        ws=1798090000,
        shift_usd=70.0,
        winner="Down",
        ask_up=0.90,
        late_flip_usd=-120.0,
    )
    pw_rev = parse_tar_gz_stream(rev_tar, sample_interval_ms=1000)
    cfg_r62 = compose_configuration(
        "M08_087_095",
        ("R62_TwapGuardedR46Exit",),
        ("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"),
        rule_param_overrides={"R62": {"trailing_drop": 0.25, "min_exit_edge": 0.02, "max_exit_prob": 0.55, "persist_sec": 1.0}},
    )
    rep_sr = SessionRunner(cfg_r62, initial_equity_usd=100.0, flat_benchmark_stake_usd=2.0).run([pw_rev], capture_resume_state=False)
    assert rep_sr.total_trades == 1
    assert rep_sr.trades[0].status == "CLOSED_EARLY"
    assert rep_sr.trades[0].exit_rule_id == "R62_TwapGuardedR46Exit"
    exp_dir = tmp_path / "exports" / "test_high_wr_e2e"
    assert (exp_dir / "PAPER2_SHADOW_RECOMMENDATION.md").exists()
    assert (exp_dir / "high_wr_leaderboard_tier_a.csv").exists()
    assert (exp_dir / "high_wr_leaderboard_tier_b.csv").exists()
    assert (exp_dir / "m08_forensic_losses.csv").exists()

    # Execute Notebook 09's exact final print cell against `res` to guarantee zero KeyError / column typos
    nb_path = Path("kaggle/notebooks/09_high_wr_volume_upgrade.ipynb")
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    print_cell_src = "".join(nb["cells"][-1]["source"])
    exec(print_cell_src, {"result": res, "__name__": "__main__"})
