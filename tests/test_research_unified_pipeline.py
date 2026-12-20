"""
Verification Tests for Unified Research Pipeline (`polybot/research/pipeline/`)
& Parallel Chunked Feature Precomputation:
- Parallel chunked `precompute_window_feature_panels(..., warmup_windows=20)` parity vs sequential
- `ExperimentLedger.restore_from_s3` + preserving prior `kaggle_run_phase2` Stage A/B1 checkpoints
- `mode="resume_and_complete"` step-checkpointed Stage B2/B3 + Stage C/D + MC + Committee + S3 export
- `mode="weekend_incremental"` copying read-only cache, appending ONLY new S3 `.tar.gz` archives, & running end-to-end
- Valid nbformat 4 JSON and required defaults in `kaggle/notebooks/05_unified_research_pipeline.ipynb`
"""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from polybot.research import compose_configuration
from polybot.research.checkpoint import ExperimentLedger
from polybot.research.engine import SessionRunner, run_configurations_parallel
from polybot.research.features import precompute_window_feature_panels
from polybot.research.ingestion import load_windows_from_parquet_cache, parse_tar_gz_stream, run_streaming_etl
from polybot.research.pipeline import PipelineProgressTracker, UnifiedPipelineConfig, UnifiedResearchPipeline
from polybot.research.search import generate_stage_a_candidates, generate_stage_b1_pairs
from polybot.research.validation import run_monte_carlo_stress


def _write_synthetic_window_tar(
    tmp_dir: Path,
    ws: int,
    spot_shift: float = 65.0,
    winner: str = "Up",
    ask_up: float = 0.89,
    bid_up: float = 0.87,
) -> Path:
    k = 80000.0
    up_tok, dn_tok = "tok_up", "tok_dn"
    meta = json.dumps(
        {"slug": f"btc-updown-5m-{ws}", "window_start": ws, "window_end": ws + 300, "tokens": {"Up": up_tok, "Down": dn_tok}, "K": k}
    )
    res = json.dumps(
        {"slug": f"btc-updown-5m-{ws}", "winner": winner, "priceToBeat": k, "finalPrice": k + spot_shift}
    )
    cl_rows, bn_rows, mkt_rows = [], [], []
    for dt in range(210, 275, 2):
        ts_ms = (ws + dt) * 1000
        jitter = 0.5 if (dt % 4 == 0) else -0.5
        px = k + spot_shift + jitter
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink_twap", "price": k + spot_shift * 0.8}))
        bn_rows.append(
            json.dumps({"timestamp_ms": ts_ms, "price": px, "qty": 1.0, "buy_qty": 0.7, "sell_qty": 0.3, "n": 4})
        )
        mkt_rows.append(
            json.dumps(
                {
                    "received_at_ms": ts_ms,
                    "raw": {
                        "event_type": "book",
                        "asset_id": up_tok,
                        "bids": [{"price": f"{bid_up:.2f}", "size": "100"}],
                        "asks": [{"price": f"{ask_up:.2f}", "size": "100"}],
                    },
                }
            )
        )
        mkt_rows.append(
            json.dumps(
                {
                    "received_at_ms": ts_ms,
                    "raw": {
                        "event_type": "book",
                        "asset_id": dn_tok,
                        "bids": [{"price": f"{max(0.01, 1.0 - ask_up):.2f}", "size": "100"}],
                        "asks": [{"price": f"{min(0.99, 1.0 - bid_up):.2f}", "size": "100"}],
                    },
                }
            )
        )
    p = tmp_dir / f"{ws}.tar.gz"
    with tarfile.open(p, "w:gz") as tar:
        for fn, s in [
            ("metadata.json", meta),
            ("resolution.json", res),
            ("chainlink.jsonl", "\n".join(cl_rows)),
            ("binance.jsonl", "\n".join(bn_rows)),
            ("market.jsonl", "\n".join(mkt_rows)),
        ]:
            b = s.encode("utf-8")
            ti = tarfile.TarInfo(name=f"{ws}/{fn}")
            ti.size = len(b)
            tar.addfile(ti, io.BytesIO(b))
    return p


class _MockS3:
    def __init__(self):
        self.objects: Dict[str, bytes] = {}
        self.get_keys: List[str] = []

    def put_object(self, Bucket: str, Key: str, Body: bytes, **kwargs: Any) -> None:
        self.objects[Key] = bytes(Body)

    def list_objects_v2(self, Bucket: str, Prefix: str = "") -> Dict[str, Any]:
        return {
            "Contents": [
                {"Key": k, "Size": len(v), "ETag": f'"{hashlib.md5(v).hexdigest()}"'}
                for k, v in sorted(self.objects.items())
                if k.startswith(Prefix)
            ]
        }

    def head_object(self, Bucket: str, Key: str) -> Dict[str, Any]:
        v = self.objects[Key]
        return {"ContentLength": len(v), "ETag": f'"{hashlib.md5(v).hexdigest()}"'}

    def get_object(self, Bucket: str, Key: str, **kwargs: Any) -> Dict[str, Any]:
        self.get_keys.append(Key)
        data = self.objects[Key]

        class _Body:
            def read(self_inner) -> bytes:
                return data

        return {"Body": _Body()}


def test_parallel_chunked_precompute_warmup_parity(tmp_path: Path):
    base_ws = 1797200000
    parsed = []
    for i in range(44):
        shift = 65.0 + (i % 5) * 4.0
        p = _write_synthetic_window_tar(tmp_path, base_ws + i * 300, spot_shift=shift, winner="Up")
        parsed.append(parse_tar_gz_stream(p, sample_interval_ms=1000))

    seq_panels = precompute_window_feature_panels(parsed, default_stake_usd=2.0, max_workers=1)
    par_panels = precompute_window_feature_panels(parsed, default_stake_usd=2.0, max_workers=2, warmup_windows=20)

    assert len(seq_panels) == len(par_panels) == 44
    for sp, pp in zip(seq_panels, par_panels):
        assert sp.manifest.window_start == pp.manifest.window_start
        assert len(sp.snapshots) == len(pp.snapshots)
        assert sp.snapshots[-1].vol_30s == pytest.approx(pp.snapshots[-1].vol_30s, rel=1e-6, abs=1e-8)
        assert sp.snapshots[-1].vol_180s == pytest.approx(pp.snapshots[-1].vol_180s, rel=1e-5, abs=1e-8)
        assert sp.snapshots[-1].kalman_cl_latent == pytest.approx(pp.snapshots[-1].kalman_cl_latent, rel=1e-6, abs=1e-4)

    cfg = compose_configuration("M13_BnLead", ["R07_TwapLead", "R11_SprdDepth"], ["C04_Vault"])
    rep_seq = SessionRunner(cfg, initial_equity_usd=20.0).run(parsed, precomputed_panels=seq_panels)
    rep_par = SessionRunner(cfg, initial_equity_usd=20.0).run(parsed, precomputed_panels=par_panels)
    assert rep_seq.total_trades == rep_par.total_trades
    assert rep_seq.net_pnl_usd == rep_par.net_pnl_usd
    assert rep_seq.final_equity_usd == rep_par.final_equity_usd


def test_unified_pipeline_resume_and_complete_s3_restore_and_export(tmp_path: Path):
    cache_dir = tmp_path / "cache"
    tars_dir = tmp_path / "tars"
    tars_dir.mkdir()
    base_ws = 1797220000
    tars = [_write_synthetic_window_tar(tars_dir, base_ws + i * 300, spot_shift=65.0, winner="Up") for i in range(16)]
    etl = run_streaming_etl(output_dir=cache_dir, local_tar_paths=tars, batch_size=20, sample_interval_ms=1000, output_format="auto")

    # Seed S3 checkpoint for "kaggle_run_phase2" with an older git SHA + completed Stage A models & 2 B1 pairs
    mock_s3 = _MockS3()
    seed_dir = tmp_path / "seed_ckpt"
    seed_ledger = ExperimentLedger(
        seed_dir,
        run_id="kaggle_run_phase2",
        dataset_manifest_sha256=etl.dataset_manifest_sha256,
        git_commit_sha="old_sha_123",
    )
    stage_a = generate_stage_a_candidates()
    for idx, mcfg in enumerate(stage_a["models_solo"]):
        eid = seed_ledger.register_experiment(mcfg, stage="A_MODEL")
        seed_ledger.mark_running(eid)
        # Make M13_BnLead & M01_B0 rank cleanly at top so Stage B exercises real pairs
        sc = 25.0 - idx * 0.5 if mcfg.model.model_id in ("M13_BnLead", "M01_B0") else 1.0
        seed_ledger.record_completion(
            eid,
            dev_metrics={"score": sc, "net_pnl": 5.0, "val_pnl": 2.0, "max_dd": 0.5, "trades": 25, "wr": 92.0},
            validation_status="DEV_ONLY",
            force_flush=True,
        )

    b1_pair = compose_configuration("M13_BnLead", ["R07_TwapLead", "R11_SprdDepth"], ["C01_Flat1"])
    eid_b1 = seed_ledger.register_experiment(b1_pair, stage="B1_PAIR")
    seed_ledger.mark_running(eid_b1)
    seed_ledger.record_completion(
        eid_b1,
        dev_metrics={"score": 30.0, "net_pnl": 6.0, "val_pnl": 2.5, "max_dd": 0.5, "trades": 20, "wr": 95.0},
        validation_status="DEV_ONLY",
        force_flush=True,
    )
    seed_ledger.sync_to_s3(mock_s3, "test-bucket", prefix="research/checkpoints")
    seed_ledger.close()

    work_dir = tmp_path / "working"
    cfg = UnifiedPipelineConfig(
        mode="resume_and_complete",
        checkpoint_run_id="kaggle_run_phase2",
        export_run_id="kaggle_run_phase2_final",
        cache_dir=cache_dir,
        working_dir=work_dir,
        git_commit_sha="new_sha_999",
        max_workers=1,
        warmup_windows=5,
        top_k_models=2,
        beam_width=2,
        max_rule_depth=4,
        expansion_steps=1,
        b1_rule_limit=4,
        b1_pair_limit=3,
        b3_max_generations=1,
        b3_mutations=1,
        n_mc_simulations=100,
    )
    res = UnifiedResearchPipeline(cfg, s3_client=mock_s3, bucket="test-bucket").run()

    assert res.mode == "resume_and_complete"
    assert res.restored_cached_count >= 37  # 36 A_MODEL + 1 B1_PAIR preserved cleanly!
    assert any(k == "research/checkpoints/kaggle_run_phase2/experiment_ledger.db" for k in mock_s3.get_keys)
    # Bounded depth respected
    assert all(len(rids) <= 4 for _, rids, _ in res.signal_sets)
    # New checkpoint synced & all 10 standardized artifacts exported to S3
    assert "research/checkpoints/kaggle_run_phase2_final/experiment_ledger.db" in mock_s3.objects
    assert "research/checkpoints/kaggle_run_phase2_final/results.jsonl" in mock_s3.objects
    exported_files = [
        "FINAL_RECOMMENDATION.md",
        "validation_report.md",
        "leaderboard_summary.csv",
        "committee_selection.json",
        "elimination_log.jsonl",
        "monte_carlo_summary.parquet",
        "equity_drawdown_curves.parquet",
        "experiments.jsonl",
        "dataset_manifest.json",
        "reproducibility_meta.json",
    ]
    for fn in exported_files:
        assert f"research/runs/kaggle_run_phase2_final/{fn}" in mock_s3.objects

    # Verify zero A_MODEL re-execution occurred (A_MODEL rows remain solely the 31 restored old_sha_123 rows)
    check_ledger = ExperimentLedger(
        work_dir / "checkpoints" / "kaggle_run_phase2_final",
        run_id="kaggle_run_phase2_final",
        dataset_manifest_sha256=etl.dataset_manifest_sha256,
        git_commit_sha="new_sha_999",
    )
    a_rows = check_ledger.fetch_all_records(stage="A_MODEL", all_runs=True)
    a_rule_rows = check_ledger.fetch_all_records(stage="A_RULE", all_runs=True)
    check_ledger.close()
    assert len(a_rows) == 36
    assert len(a_rule_rows) > 0
    assert all(r["git_commit_sha"] == "old_sha_123" for r in a_rows)


def test_unified_pipeline_weekend_incremental_appends_only_new_windows(tmp_path: Path):
    input_cache = tmp_path / "readonly_input_cache"
    tars_dir = tmp_path / "raw_tars"
    tars_dir.mkdir()
    base_ws = 1797250000
    all_tars = [_write_synthetic_window_tar(tars_dir, base_ws + i * 300, spot_shift=65.0, winner="Up") for i in range(16)]

    # Prior Parquet dataset has first 12 windows
    run_streaming_etl(output_dir=input_cache, local_tar_paths=all_tars[:12], batch_size=20, sample_interval_ms=1000, output_format="auto")

    # Upload all 16 .tar.gz archives to S3 raw/ (simulating accumulated weekend bucket)
    mock_s3 = _MockS3()
    for tp in all_tars:
        mock_s3.put_object("test-bucket", f"raw/20261214/{tp.name}", tp.read_bytes())

    work_dir = tmp_path / "working"
    cfg = UnifiedPipelineConfig(
        mode="weekend_incremental",
        checkpoint_run_id="kaggle_run_weekend_test",
        export_run_id="kaggle_run_weekend_test",
        cache_dir=input_cache,
        working_dir=work_dir,
        git_commit_sha="wknd_sha",
        max_workers=1,
        warmup_windows=4,
        top_k_models=1,
        beam_width=2,
        max_rule_depth=4,
        expansion_steps=1,
        b1_rule_limit=3,
        b1_pair_limit=2,
        b3_max_generations=1,
        b3_mutations=1,
        n_mc_simulations=100,
    )
    res = UnifiedResearchPipeline(cfg, s3_client=mock_s3, bucket="test-bucket").run()

    # Only the 4 brand-new archives were fetched from S3 raw/!
    raw_fetches = [k for k in mock_s3.get_keys if k.startswith("raw/")]
    assert len(raw_fetches) == 4
    assert res.new_etl_windows == 4
    assert res.total_windows == 16

    # Input read-only cache remains at 12 windows while working cache grew to 16
    inp_manifest, _ = load_windows_from_parquet_cache(input_cache)
    wrk_manifest, _ = load_windows_from_parquet_cache(work_dir / "parquet_cache")
    assert inp_manifest["window_count"] == 12
    assert wrk_manifest["window_count"] == 16
    assert "research/runs/kaggle_run_weekend_test/FINAL_RECOMMENDATION.md" in mock_s3.objects


def test_notebook_05_unified_valid_nbformat_and_defaults():
    nb_path = Path(__file__).resolve().parents[1] / "kaggle" / "notebooks" / "05_unified_research_pipeline.ipynb"
    assert nb_path.exists()
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    assert nb.get("nbformat") == 4
    joined = "\n".join("".join(c.get("source", [])) for c in nb.get("cells", []))
    assert 'os.getenv("POLYBOT_RUN_MODE", "weekend_incremental")' in joined
    assert "unified_w2_2766" in joined
    assert "kaggle_run_phase2" in joined
    assert "kaggle_run_weekly_" in joined
    assert 'rglob("polybot")' in joined
    assert 'rglob("dataset_manifest.json")' in joined
    assert "UnifiedResearchPipeline" in joined
    assert UnifiedPipelineConfig().include_incumbents is False
    assert UnifiedPipelineConfig().log_interval_sec == pytest.approx(5.0)
    assert 'os.environ["PYTHONUNBUFFERED"] = "1"' in joined
    assert "line_buffering=True" in joined
    assert "LOG_INTERVAL_SEC" in joined
    assert "log_interval_sec=LOG_INTERVAL_SEC" in joined
    assert "INCLUDE_INCUMBENTS = False" in joined
    assert "SUB_INITIAL_BASE_BET = True" in joined
    assert "BASE_STAKE_USD = 1.0" in joined
    assert "TOP_K_MODELS = 4" in joined
    assert "SEEDS_PER_ANCHOR = 2" in joined
    assert "BEAM_WIDTH = 4" in joined
    assert "MAX_RULE_DEPTH = 6" in joined
    assert "EXPANSION_STEPS = 4" in joined
    assert "SUB_BATCH_SIZE = 12" in joined
    assert UnifiedPipelineConfig().top_k_models == 4
    assert UnifiedPipelineConfig().beam_width == 4
    assert UnifiedPipelineConfig().max_rule_depth == 6
    assert UnifiedPipelineConfig().expansion_steps == 4
    assert UnifiedPipelineConfig().b1_rule_limit == 16
    assert "CONSOLE_LOG_INTERVAL_SEC" in joined
    assert "FORCE_INCLUDE_SPECS" in joined
    assert "R54_PersistedBidStop" in joined
    assert "M32_KalmanTight235" in joined
    assert "M33_TWAPBridgeTight240" in joined
    assert any("R54_PersistedBidStop" in r for _, r in UnifiedPipelineConfig().force_include_specs)
    assert "RESTORE_CHECKPOINT_IDS" in joined
    assert "TARGET_S3_WINDOWS" in joined
    assert "REPLAY_WORKERS" in joined
    assert "PRECOMPUTE_WORKERS" in joined


def test_unified_pipeline_merges_dual_checkpoints_and_sub_batches(tmp_path: Path):
    cache_dir = tmp_path / "cache"
    tars_dir = tmp_path / "tars"
    tars_dir.mkdir()
    base_ws = 1797280000
    tars = [_write_synthetic_window_tar(tars_dir, base_ws + i * 300, spot_shift=65.0, winner="Up") for i in range(14)]
    etl = run_streaming_etl(output_dir=cache_dir, local_tar_paths=tars, batch_size=20, sample_interval_ms=1000, output_format="auto")

    mock_s3 = _MockS3()
    # Track every S3 checkpoint upload of experiment_ledger.db
    ckpt_uploads: List[str] = []
    orig_put = mock_s3.put_object

    def _spy_put(Bucket: str, Key: str, Body: bytes, **kwargs: Any) -> None:
        if Key.endswith("kaggle_run_phase2_final/experiment_ledger.db"):
            ckpt_uploads.append(Key)
        orig_put(Bucket=Bucket, Key=Key, Body=Body, **kwargs)

    mock_s3.put_object = _spy_put  # type: ignore[method-assign]

    # Seed S3 run 1 (`kaggle_run_phase2`) with M10_Z16 score=9.48 + all 30 Stage A models
    seed1 = ExperimentLedger(tmp_path / "s1", run_id="kaggle_run_phase2", dataset_manifest_sha256=etl.dataset_manifest_sha256, git_commit_sha="sha_1")
    for mcfg in generate_stage_a_candidates()["models_solo"]:
        eid = seed1.register_experiment(mcfg, stage="A_MODEL")
        seed1.mark_running(eid)
        sc = 9.48 if mcfg.model.model_id == "M10_Z16" else (5.0 if mcfg.model.model_id == "M13_BnLead" else 1.0)
        seed1.record_completion(eid, dev_metrics={"score": sc, "net_pnl": 4.0, "val_pnl": 1.5, "max_dd": 0.5, "trades": 20, "wr": 90.0}, force_flush=True)
    seed1.sync_to_s3(mock_s3, "test-bucket", prefix="research/checkpoints")
    seed1.close()

    # Seed S3 run 2 (`kaggle_run_phase2_final`) with a completed B1_PAIR for M10_Z16
    seed2 = ExperimentLedger(tmp_path / "s2", run_id="kaggle_run_phase2_final", dataset_manifest_sha256=etl.dataset_manifest_sha256, git_commit_sha="sha_2")
    pair_m10 = compose_configuration("M10_Z16", ["R07_TwapLead", "R11_SprdDepth"], ["C01_Flat1"])
    eid_p = seed2.register_experiment(pair_m10, stage="B1_PAIR")
    seed2.mark_running(eid_p)
    seed2.record_completion(eid_p, dev_metrics={"score": 14.5, "net_pnl": 5.2, "val_pnl": 2.0, "max_dd": 0.4, "trades": 19, "wr": 94.7}, force_flush=True)
    seed2.sync_to_s3(mock_s3, "test-bucket", prefix="research/checkpoints")
    seed2.close()

    # Clear local uploads counter before pipeline run
    ckpt_uploads.clear()

    work_dir = tmp_path / "work"
    cfg = UnifiedPipelineConfig(
        mode="resume_and_complete",
        checkpoint_run_id="kaggle_run_phase2",
        export_run_id="kaggle_run_phase2_final",
        cache_dir=cache_dir,
        working_dir=work_dir,
        git_commit_sha="sha_3",
        max_workers=1,
        warmup_windows=4,
        top_k_models=2,
        seeds_per_anchor=2,
        beam_width=2,
        max_rule_depth=4,
        expansion_steps=1,
        sub_batch_size=3,
        b1_rule_limit=6,
        b1_pair_limit=7,
        b3_max_generations=1,
        b3_mutations=1,
        n_mc_simulations=100,
    )
    res = UnifiedResearchPipeline(cfg, s3_client=mock_s3, bucket="test-bucket").run()

    # Restored BOTH the 36 A_MODEL rows from kaggle_run_phase2 AND the 1 B1_PAIR row from kaggle_run_phase2_final
    assert res.restored_cached_count >= 36
    assert any(mid == "M10_Z16" for mid, _, _ in res.signal_sets)
    # Small sub_batch_size=3 flushed S3 checkpoints multiple times during Stage B!
    assert len(ckpt_uploads) >= 3


def test_pipeline_progress_tracker_lifecycle_and_thread_cleanup():
    lines: List[str] = []
    before_threads = {t.ident for t in threading.enumerate() if t.name == "PipelineProgressHeartbeat"}

    tracker = PipelineProgressTracker(interval_sec=0.05, sink=lines.append)
    tracker.set_stage("[4/6] Stage A/B Discovery", total=10, unit="configs", substep="B2_BEAM")
    tracker.start()
    try:
        assert tracker.is_running is True
        tracker.record_candidate("M09_088_094__R07", 12.5, increment=True)
        tracker.record_candidate("M10_Z16__R01", 8.2, increment=True)
        time.sleep(0.18)
    finally:
        tracker.stop()

    assert tracker.is_running is False
    after_threads = {t.ident for t in threading.enumerate() if t.name == "PipelineProgressHeartbeat"}
    assert after_threads == before_threads
    assert len(lines) >= 2
    sample = lines[-1]
    assert "UTC" in sample and "IST" in sample
    assert "[4/6] Stage A/B Discovery (B2_BEAM)" in sample
    assert "2/10 configs" in sample
    assert "configs/s" in sample
    assert "ETA " in sample
    assert "best=M09_088_094__R07 (+12.50)" in sample
    assert "RAM=" in sample and "load=" in sample

    # Verify exception inside context manager cleans up background thread without leak
    exc_lines: List[str] = []
    with pytest.raises(RuntimeError, match="boom"):
        with PipelineProgressTracker(interval_sec=0.05, sink=exc_lines.append) as tr_err:
            tr_err.set_stage("[3/6] Dev Precompute", total=5, unit="windows")
            assert tr_err.is_running is True
            raise RuntimeError("boom")

    assert {t.ident for t in threading.enumerate() if t.name == "PipelineProgressHeartbeat"} == before_threads


def test_stage_progress_callbacks_monotonic(tmp_path: Path):
    base_ws = 1797290000
    tars_dir = tmp_path / "tars"
    tars_dir.mkdir()
    tars = [_write_synthetic_window_tar(tars_dir, base_ws + i * 300, spot_shift=65.0, winner="Up") for i in range(12)]
    cache_dir = tmp_path / "cache"

    etl_events: List[Tuple[int, int, str]] = []
    run_streaming_etl(
        output_dir=cache_dir,
        local_tar_paths=tars,
        batch_size=6,
        sample_interval_ms=1000,
        output_format="auto",
        progress_callback=lambda d, tot, fn: etl_events.append((d, tot, fn)),
    )
    assert etl_events[0][0] == 0 and etl_events[0][1] == 12
    assert etl_events[-1][0] == 12 and etl_events[-1][1] == 12

    _, windows = load_windows_from_parquet_cache(cache_dir)
    pre_seq: List[Tuple[int, int]] = []
    panels = precompute_window_feature_panels(
        windows,
        max_workers=1,
        progress_callback=lambda d, tot: pre_seq.append((d, tot)),
    )
    assert pre_seq[0] == (0, 12)
    assert pre_seq[-1] == (12, 12)
    assert [d for d, _ in pre_seq] == list(range(13))

    pre_par: List[Tuple[int, int]] = []
    panels_par = precompute_window_feature_panels(
        windows,
        max_workers=2,
        warmup_windows=2,
        progress_callback=lambda d, tot: pre_par.append((d, tot)),
    )
    assert len(panels_par) == 12
    assert pre_par[-1] == (12, 12)

    cfgs = [
        compose_configuration("M09_088_094", ["R07_TwapLead"], ["C01_Flat1"]),
        compose_configuration("M10_Z16", ["R07_TwapLead"], ["C01_Flat1"]),
    ]
    replay_done: List[str] = []
    reps = run_configurations_parallel(
        cfgs,
        windows,
        precomputed_panels=panels,
        max_workers=1,
        progress_callback=lambda cid, _rep: replay_done.append(cid),
    )
    assert len(replay_done) == 2

    mc_events: List[Tuple[int, int]] = []
    run_monte_carlo_stress(
        cfgs[0].config_id,
        reps[cfgs[0].config_id].trades,
        n_simulations=300,
        chunk_size=100,
        backend="cpu",
        progress_callback=lambda d, tot: mc_events.append((d, tot)),
    )
    assert mc_events == [(100, 300), (200, 300), (300, 300)]


def test_weekend_incremental_restores_across_midnight_rollover_and_forces_baselines(tmp_path: Path):
    cache_dir = tmp_path / "readonly_cache"
    tars_dir = tmp_path / "raw_tars"
    tars_dir.mkdir()
    base_ws = 1797300000
    tars = [_write_synthetic_window_tar(tars_dir, base_ws + i * 300, spot_shift=65.0, winner="Up") for i in range(12)]
    etl = run_streaming_etl(output_dir=cache_dir, local_tar_paths=tars, batch_size=20, sample_interval_ms=1000, output_format="auto")

    mock_s3 = _MockS3()
    for tp in tars:
        mock_s3.put_object("test-bucket", f"raw/20261216/{tp.name}", tp.read_bytes())

    # Prior run uploaded Stage A checkpoints under yesterday's date `kaggle_run_weekly_20261216`
    seed = ExperimentLedger(
        tmp_path / "seed_prev",
        run_id="kaggle_run_weekly_20261216",
        dataset_manifest_sha256=etl.dataset_manifest_sha256,
        git_commit_sha="prev_day_sha",
    )
    for idx, mcfg in enumerate(generate_stage_a_candidates()["models_solo"]):
        eid = seed.register_experiment(mcfg, stage="A_MODEL")
        seed.mark_running(eid)
        sc = 15.0 if mcfg.model.model_id == "M10_Z16" else (10.0 - idx * 0.1)
        seed.record_completion(eid, dev_metrics={"score": sc, "net_pnl": 4.0, "val_pnl": 1.5, "max_dd": 0.5, "trades": 20, "wr": 90.0}, force_flush=True)
    seed.sync_to_s3(mock_s3, "test-bucket", prefix="research/checkpoints")
    seed.close()

    # Rollover past UTC midnight (`export_run_id = kaggle_run_weekly_20261217`) while keeping `checkpoint_run_id = unified_w2_test`
    work_dir = tmp_path / "work"
    cfg = UnifiedPipelineConfig(
        mode="weekend_incremental",
        checkpoint_run_id="unified_w2_test",
        export_run_id="kaggle_run_weekly_20261217",
        cache_dir=cache_dir,
        working_dir=work_dir,
        git_commit_sha="new_day_sha",
        max_workers=1,
        warmup_windows=3,
        top_k_models=1,
        seeds_per_anchor=1,
        beam_width=2,
        max_rule_depth=4,
        expansion_steps=1,
        b1_rule_limit=4,
        b1_pair_limit=2,
        b3_max_generations=1,
        b3_mutations=1,
        n_mc_simulations=100,
    )
    res = UnifiedResearchPipeline(cfg, s3_client=mock_s3, bucket="test-bucket").run()

    # 1. Restored all 36 A_MODEL checkpoints automatically from `kaggle_run_weekly_20261216` across UTC rollover
    assert res.restored_cached_count >= 36
    assert any(k == "research/checkpoints/kaggle_run_weekly_20261216/experiment_ledger.db" for k in mock_s3.get_keys)
    # 2. Ongoing checkpoints in weekend_incremental sync under `checkpoint_run_id` (`unified_w2_test`)
    assert "research/checkpoints/unified_w2_test/experiment_ledger.db" in mock_s3.objects
    assert "research/runs/kaggle_run_weekly_20261217/FINAL_RECOMMENDATION.md" in mock_s3.objects
    # 3. Forced head-to-head contenders (M08__R46, M09__R22+R46, M09__R07+R46) appear in surviving signal sets
    sig_ids = {mid for mid, _, _ in res.signal_sets}
    assert "M08_087_095" in sig_ids
    assert "M09_088_094" in sig_ids
    assert "M31_M09_M10_Confluence" not in sig_ids


def test_progress_monitor_writes_live_log_and_handles_flush_error(tmp_path: Path, monkeypatch):
    import sys

    log_path = tmp_path / "live_progress.log"

    class _FlakyStdout:
        def __init__(self):
            self.writes: List[str] = []

        def write(self, s: str) -> int:
            self.writes.append(s)
            return len(s)

        def flush(self) -> None:
            raise TimeoutError("IOStream.flush timed out")

    flaky = _FlakyStdout()
    monkeypatch.setattr(sys, "stdout", flaky)

    tr = PipelineProgressTracker(interval_sec=0.04, console_interval_sec=0.35, log_file=log_path)
    tr.set_stage("[4/6] Stage A/B Discovery", total=10, unit="configs", substep="B2_BEAM")
    tr.start()
    try:
        time.sleep(0.20)
    finally:
        tr.stop()

    assert log_path.exists()
    log_lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    # File log received 40ms cadence beats while throttled stdout received fewer lines and survived flush TimeoutError
    assert len(log_lines) >= 3
    assert 1 <= len(flaky.writes) < len(log_lines)
