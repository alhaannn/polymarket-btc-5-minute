"""
Tests for Notebook 10 (`10_ultra_wr_fast_benchmark.ipynb`), repaired `R60`/`M45` `obi_top3`,
`M47-M52` predictors, `R63-R68` anti-loss/exit rules, multi-core & `175s` L2-skip
`precompute` parity, parallel S3 ETL parity, and chunked `UltraWRBenchmarkRunner`.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import tarfile
import threading
from pathlib import Path
from typing import Any, Dict

import pytest

from polybot.research.composer import compose_configuration
from polybot.research.engine.rule_evaluator import MultiRuleEvaluator, evaluate_post_entry_exits
from polybot.research.features import precompute_window_feature_panels
from polybot.research.features.extractors import BookMetrics
from polybot.research.features.pipeline import FeatureSnapshot
from polybot.research.features.session import SessionContext
from polybot.research.ingestion import list_raw_archives, load_windows_from_parquet_cache, run_streaming_etl
from polybot.research.models import ULTRA_WR_MODEL_IDS
from polybot.research.pipeline import (
    UltraWRBenchmarkConfig,
    UltraWRBenchmarkRunner,
    build_ultra_stage_a_candidates,
    build_ultra_stage_b_candidates,
    select_top_ultra_models,
)
from polybot.research.predictors import create_predictor
from polybot.research.predictors.base import ModelPrediction
from scripts.fetch_kaggle_results import LIGHT_ARTIFACTS


class _FakeBody:
    def __init__(self, data: bytes):
        self._data = data

    def iter_chunks(self, chunk_size: int = 262144):
        yield self._data

    def read(self) -> bytes:
        return self._data


class _FakeS3Client:
    def __init__(self, objects: Dict[str, bytes]):
        self.objects = dict(objects)
        self.put_calls: list[str] = []

    def _etag(self, key: str) -> str:
        return hashlib.md5(self.objects[key]).hexdigest()

    def list_objects_v2(self, Bucket: str, Prefix: str = "") -> Dict[str, Any]:
        return {
            "Contents": [
                {"Key": k, "Size": len(v), "ETag": f'"{self._etag(k)}"'}
                for k, v in sorted(self.objects.items())
                if k.startswith(Prefix)
            ]
        }

    def head_object(self, Bucket: str, Key: str) -> Dict[str, Any]:
        data = self.objects[Key]
        return {"ContentLength": len(data), "ETag": f'"{self._etag(Key)}"'}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None) -> Dict[str, Any]:
        data = self.objects[Key]
        if Range and Range.startswith("bytes="):
            offset = int(Range[len("bytes=") :].split("-", 1)[0] or 0)
            data = data[offset:]
        return {"Body": _FakeBody(data)}

    def put_object(self, Bucket: str, Key: str, Body: bytes, **kwargs: Any) -> Dict[str, Any]:
        self.objects[Key] = Body if isinstance(Body, (bytes, bytearray)) else bytes(Body)
        self.put_calls.append(Key)
        return {"ETag": f'"{self._etag(Key)}"'}


def _write_synth_tar(dest: Path, ws: int, shift_usd: float = 70.0, winner: str = "Up", ask_up: float = 0.91) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    k = 80000.0
    up_tok, dn_tok = f"up-{ws}", f"dn-{ws}"
    meta = json.dumps({"slug": f"btc-updown-5m-{ws}", "window_start": ws, "window_end": ws + 300, "K": k, "tokens": {"Up": up_tok, "Down": dn_tok}})
    res = json.dumps({"window_start": ws, "winner": winner, "priceToBeat": k, "finalPrice": k + shift_usd})
    cl_rows, bn_rows, mkt_rows = [], [], []
    for dt in range(0, 298, 2):
        ts_ms = (ws + dt) * 1000
        # Positively autocorrelated smooth drift from k+0.25*shift -> k+shift (gives VR_q4 >= 1.1 & ER ~ 1.0)
        frac = dt / 296.0
        px = k + shift_usd * (0.25 + 0.75 * (frac ** 1.35))
        twap_px = k + shift_usd * max(0.25, 0.25 + 0.75 * (max(0.0, (dt - 30) / 296.0) ** 1.35))
        bid_up = round(ask_up - 0.01, 2)
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px - 1.0}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms + 50, "feed": "chainlink_twap", "price": twap_px}))
        bn_rows.append(json.dumps({"timestamp_ms": ts_ms + 10, "price": px, "qty": 1.2, "buy_qty": 0.9, "sell_qty": 0.3, "n": 4}))
        if dt in (120, 160, 180, 220, 232, 244, 252, 260, 276, 284):
            mkt_rows.append(json.dumps({"received_at_ms": ts_ms + 20, "raw": {"event_type": "book", "asset_id": up_tok, "bids": [{"price": f"{bid_up:.2f}", "size": "80"}], "asks": [{"price": f"{ask_up:.2f}", "size": "80"}]}}))
            mkt_rows.append(json.dumps({"received_at_ms": ts_ms + 25, "raw": {"event_type": "book", "asset_id": dn_tok, "bids": [{"price": f"{max(0.01, 1.0 - ask_up - 0.01):.2f}", "size": "60"}], "asks": [{"price": f"{max(0.02, 1.0 - bid_up):.2f}", "size": "70"}]}}))
    with tarfile.open(dest, "w:gz") as tar:
        for fname, lines in [("metadata.json", meta), ("resolution.json", res), ("chainlink.jsonl", "\n".join(cl_rows)), ("binance.jsonl", "\n".join(bn_rows)), ("market.jsonl", "\n".join(mkt_rows))]:
            raw = lines.encode("utf-8")
            ti = tarfile.TarInfo(name=f"{ws}/{fname}")
            ti.size = len(raw)
            tar.addfile(ti, io.BytesIO(raw))
    return dest


def _make_ultra_snap(**overrides) -> FeatureSnapshot:
    up_book = overrides.pop(
        "up_book",
        BookMetrics(
            best_bid=0.90,
            best_ask=0.91,
            best_ask_usd=40.0,
            spread=0.01,
            mid=0.905,
            half_spread=0.005,
            microprice=0.906,
            obi_top3=0.58,
            top2_ask_usd=85.0,
            vwap_ask=0.91,
            effective_cost_per_share=0.914,
        ),
    )
    down_book = overrides.pop(
        "down_book",
        BookMetrics(
            best_bid=0.08,
            best_ask=0.09,
            best_ask_usd=40.0,
            spread=0.01,
            mid=0.085,
            half_spread=0.005,
            microprice=0.084,
            obi_top3=0.35,
            top2_ask_usd=80.0,
            vwap_ask=0.09,
            effective_cost_per_share=0.094,
        ),
    )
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
        kalman_cl_latent=80056.0,
        kalman_basis=2.0,
        vol_30s=0.00016,
        vol_180s=0.00016,
        vol_ratio=1.0,
        vol_parkinson=0.00016,
        vol_changepoint=0.00016,
        vwap_180s=80035.0,
        std_180s=25.0,
        sma_60s=80040.0,
        std_60s=20.0,
        ou_theta=0.05,
        ewma_drift_15s=0.2,
        ema_15s=80055.0,
        ema_60s=80040.0,
        macd_hist=5.0,
        kaufman_er_120s=0.25,
        roc_10s_z=0.5,
        vel_5s=1.0,
        vel_15s=1.2,
        delta_10s=8.0,
        spot_30s_ago=80040.0,
        variance_ratio_q4=1.12,
        sec_since_last_jump=45.0,
        ofi_5s=2.0,
        ofi_15s=3.0,
        ofi_30s=4.0,
        bn_vol_15s=5.0,
        hawkes_intensity=2.0,
        skew_120s=0.0,
        ex_kurt_120s=0.5,
        twap_locked_alpha=0.333,
        twap_partial_mean=80060.0,
        persistent_up_sec=35.0,
        persistent_down_sec=0.0,
        up_last_trade_price=0.91,
        down_last_trade_price=0.09,
        max_feed_age_ms=200.0,
        up_book=up_book,
        down_book=down_book,
    )
    base.update(overrides)
    return FeatureSnapshot(**base)


def _pred_up(snap: FeatureSnapshot, p_cal: float = 0.96, edge: float = 0.04, z: float = 1.8) -> ModelPrediction:
    return ModelPrediction(
        model_id="M47_TrueTwapBridge90",
        side="Up",
        raw_prob=p_cal,
        p_cal=p_cal,
        z_score=z,
        ask_price=snap.up_book.get("best_ask", 0.91),
        net_edge=edge,
        passes_model_band=True,
    )


def test_r60_and_m45_obi_top3_repair():
    snap_ok = _make_ultra_snap()
    ev = MultiRuleEvaluator(compose_configuration("M47_TrueTwapBridge90", ("R60_BookImbalanceAlign",), ("C11_RegimeFilteredKelly",)))
    assert ev.evaluate_tick(snap_ok, _pred_up(snap_ok), SessionContext()).passed is True

    bad_book = BookMetrics(best_bid=0.90, best_ask=0.91, spread=0.01, obi_top3=0.30, top2_ask_usd=60.0)
    snap_bad = _make_ultra_snap(up_book=bad_book)
    assert ev.evaluate_tick(snap_bad, _pred_up(snap_bad), SessionContext()).passed is False

    m45 = create_predictor("M45_MicroBook88")
    p_ok = m45.predict_side(snap_ok, SessionContext(), "Up")
    p_bad = m45.predict_side(snap_bad, SessionContext(), "Up")
    assert p_ok.p_cal > p_bad.p_cal


def test_m47_to_m52_models_and_m49_dual_band_unlock():
    sess = SessionContext()
    snap = _make_ultra_snap()
    for mid in ULTRA_WR_MODEL_IDS:
        pred = create_predictor(mid)
        res = pred.predict_side(snap, sess, "Up")
        assert 0.5 < res.p_cal < 1.0

    # M49 rejects [0.88] early (< 255s), unlocks when alpha>=0.25, twap_z>=0.70, ER>=0.20, VR>=1.00, vel_15s>=0
    m49 = create_predictor("M49_DualBandAlphaKelly")
    low_ask_book = BookMetrics(best_bid=0.87, best_ask=0.88, spread=0.01, obi_top3=0.60, top2_ask_usd=60.0)
    snap_early = _make_ultra_snap(elapsed_sec=235.0, tau_sec=65.0, twap_locked_alpha=0.0, twap_partial_mean=None, up_book=low_ask_book)
    assert m49.predict_side(snap_early, sess, "Up").passes_model_band is False

    snap_locked = _make_ultra_snap(elapsed_sec=265.0, tau_sec=35.0, twap_locked_alpha=0.417, up_book=low_ask_book)
    assert m49.predict_side(snap_locked, sess, "Up").passes_model_band is True

    # M52 causal online update moves high_wr_meta_weights cleanly
    m52 = create_predictor("M52_DynamicStackHighWR")
    m52.on_window_settled(snap, "Up", sess)
    assert sess.learners.high_wr_meta_updates == 1
    assert abs(float(sess.learners.high_wr_meta_weights.sum()) - 1.0) < 1e-6


def test_r63_to_r68_rules_and_exits():
    sess = SessionContext()
    snap = _make_ultra_snap()
    ev = MultiRuleEvaluator(
        compose_configuration(
            "M47_TrueTwapBridge90",
            ("R63_MomentumDecayBlock", "R64_VolExpansionBlock", "R65_BasisDivergenceBlock", "R66_DeepBookSupport", "R67_AntiWhipsawShield"),
            ("C11_RegimeFilteredKelly",),
        )
    )
    assert ev.evaluate_tick(snap, _pred_up(snap), sess).passed is True

    # R63 blocks collapsing velocity + negative signed ROC + negative OFI
    assert ev.evaluate_tick(_make_ultra_snap(vel_5s=-2.5, delta_10s=-12.0, roc_10s_z=0.9, ofi_15s=-0.3), _pred_up(snap), sess).passed is False
    # R64 blocks changepoint vol spike
    assert ev.evaluate_tick(_make_ultra_snap(vol_changepoint=0.00030), _pred_up(snap), sess).passed is False
    # R65 blocks negative Binance basis when Chainlink lead < $15
    assert ev.evaluate_tick(_make_ultra_snap(cl_spot=80008.0, bn_spot=79995.0), _pred_up(snap), sess).passed is False
    # R66 blocks thin book
    thin = BookMetrics(best_bid=0.90, best_ask=0.91, spread=0.01, obi_top3=0.55, top2_ask_usd=10.0)
    assert ev.evaluate_tick(_make_ultra_snap(up_book=thin), _pred_up(snap), sess).passed is False

    # R68 holds when locked TWAP leads strongly, but rescues violent pre-240s collapse
    cfg_r68 = compose_configuration("M47_TrueTwapBridge90", ("R68_TwapVelocityGuardExit",), ("C11_RegimeFilteredKelly",))
    locked_wobble = _make_ultra_snap(
        up_book=BookMetrics(best_bid=0.46, best_ask=0.48, spread=0.02, obi_top3=0.50, top2_ask_usd=50.0)
    )
    assert evaluate_post_entry_exits(locked_wobble, "Up", 0.91, 0.35, 0.96, cfg_r68, r46_persist_sec=2.0).should_exit is False

    flash_crash = _make_ultra_snap(
        elapsed_sec=235.0,
        tau_sec=65.0,
        twap_locked_alpha=0.0,
        twap_partial_mean=None,
        vel_15s=-3.5,
        delta_10s=-32.0,
        up_book=BookMetrics(best_bid=0.40, best_ask=0.42, spread=0.02, obi_top3=0.35, top2_ask_usd=50.0),
    )
    ex = evaluate_post_entry_exits(flash_crash, "Up", 0.91, 0.55, 0.96, cfg_r68, r46_persist_sec=0.0)
    assert ex.should_exit is True
    assert ex.rule_id == "R68_TwapVelocityGuardExit"


def test_precompute_l2_skip_and_parallel_etl_parity(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    objs = {}
    for i in range(10):
        ws = 1798100000 + i * 300
        tp = _write_synth_tar(raw_dir / f"{ws}.tar.gz", ws=ws, shift_usd=70.0, winner="Up", ask_up=0.90)
        objs[f"raw/{ws}.tar.gz"] = tp.read_bytes()

    s3 = _FakeS3Client(objs)

    archives = list_raw_archives(s3, "test-bucket", "raw/")
    c1 = tmp_path / "c1"
    c2 = tmp_path / "c2"
    r1 = run_streaming_etl(c1, s3_client=s3, bucket="test-bucket", s3_archives=archives, batch_size=4, sample_interval_ms=2000, download_workers=1, parse_workers=1)
    r2 = run_streaming_etl(c2, s3_client=s3, bucket="test-bucket", s3_archives=archives, batch_size=4, sample_interval_ms=2000, download_workers=4, parse_workers=2)
    assert r1.windows_processed == r2.windows_processed == 10

    _, w1 = load_windows_from_parquet_cache(c1)
    _, w2 = load_windows_from_parquet_cache(c2)
    assert [x.manifest.window_start for x in w1] == [x.manifest.window_start for x in w2]

    # Even with a background thread active (mimicking ProgressMonitor), precompute produces identical 180s+ snapshots with l2_start_elapsed_sec=175
    bg_flag = threading.Event()
    t = threading.Thread(target=lambda: bg_flag.wait(0.2), daemon=True)
    t.start()
    try:
        p_full = precompute_window_feature_panels(w1, max_workers=1, warmup_windows=2, l2_start_elapsed_sec=0.0)
        p_fast = precompute_window_feature_panels(w1, max_workers=2, warmup_windows=2, l2_start_elapsed_sec=175.0)
    finally:
        bg_flag.set()

    assert len(p_full) == len(p_fast)
    late_full = [s for s in p_full[-1].snapshots if s.elapsed_sec >= 180.0]
    late_fast = [s for s in p_fast[-1].snapshots if s.elapsed_sec >= 180.0]
    assert len(late_full) == len(late_fast) > 0
    for sf, sl in zip(late_full, late_fast):
        assert sf.cl_spot == sl.cl_spot
        assert sf.kaufman_er_120s == sl.kaufman_er_120s
        assert sf.variance_ratio_q4 == sl.variance_ratio_q4
        a_f, a_l = sf.up_book.get("best_ask"), sl.up_book.get("best_ask")
        assert (math.isnan(a_f) and math.isnan(a_l)) or a_f == a_l

    # Verify snapshot_start_elapsed_sec=215.0 produces bit-for-bit identical >=220s snapshots & aligned l2_packed
    p_snap215 = precompute_window_feature_panels(w1, max_workers=1, warmup_windows=2, l2_start_elapsed_sec=175.0, snapshot_start_elapsed_sec=215.0)
    assert len(p_snap215[-1].snapshots) == int(p_snap215[-1].l2_packed.shape[0])
    s220_full = [s for s in p_full[-1].snapshots if s.elapsed_sec >= 220.0]
    s220_fast = [s for s in p_snap215[-1].snapshots if s.elapsed_sec >= 220.0]
    assert len(s220_full) == len(s220_fast) > 0
    for sf, sl in zip(s220_full, s220_fast):
        assert sf.cl_spot == sl.cl_spot
        assert sf.kaufman_er_120s == sl.kaufman_er_120s
        assert sf.variance_ratio_q4 == pytest.approx(sl.variance_ratio_q4, abs=1e-9)
        a_f, a_l = sf.up_book.get("best_ask"), sl.up_book.get("best_ask")
        assert (math.isnan(a_f) and math.isnan(a_l)) or a_f == a_l


def test_notebook10_chunked_parity_and_json_contract(tmp_path: Path):
    nb_path = Path("kaggle/notebooks/10_ultra_wr_fast_benchmark.ipynb")
    assert nb_path.exists()
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    src = "\n".join("".join(c.get("source", [])) for c in nb["cells"])
    assert "UltraWRBenchmarkRunner" in src
    assert 'RUN_MODE = "weekend_incremental"' in src
    for req in ("m39_forensic_losses.csv", "ultra_wr_stage_a.csv", "ultra_wr_stage_b.csv", "ultra_wr_leaderboard.csv", "ultra_wr_mc_summary.csv", "PAPER2_UPGRADE_AUDIT.md"):
        assert req in LIGHT_ARTIFACTS

    raw_dir = tmp_path / "raw"
    cache_dir = tmp_path / "cache"
    for i in range(18):
        ws = 1798200000 + i * 300
        win = "Up" if i % 6 != 0 else "Down"
        _write_synth_tar(raw_dir / f"w_{i}.tar.gz", ws=ws, shift_usd=85.0, winner=win, ask_up=0.91)
    run_streaming_etl(cache_dir, local_tar_paths=sorted(raw_dir.glob("*.tar.gz")), batch_size=18, sample_interval_ms=2000, resume=False)

    assert len(build_ultra_stage_a_candidates()) == 33
    assert len(build_ultra_stage_b_candidates(select_top_ultra_models([], 10, top_k=3))) >= 2

    res = UltraWRBenchmarkRunner(
        UltraWRBenchmarkConfig(
            run_id="test_nb10_e2e",
            mode="parquet_only",
            cache_dir=cache_dir,
            working_dir=tmp_path / "work",
            export_root=tmp_path / "exports",
            precompute_workers=1,
            replay_workers=1,
            etl_parse_workers=1,
            warmup_windows=2,
            stream_chunk_windows=6,
            snapshot_start_elapsed_sec=215.0,
            stage_b_top_models=2,
            top_fast_mc_candidates=3,
            top_full_mc_candidates=2,
            n_mc_fast_paths=20,
            n_mc_full_paths=30,
            log_interval_sec=0.2,
            console_log_interval_sec=60.0,
        )
    ).run()

    res_unchunked = UltraWRBenchmarkRunner(
        UltraWRBenchmarkConfig(
            run_id="test_nb10_e2e_unchunked",
            mode="parquet_only",
            cache_dir=cache_dir,
            working_dir=tmp_path / "work_u",
            export_root=tmp_path / "exports_u",
            precompute_workers=1,
            replay_workers=1,
            etl_parse_workers=1,
            warmup_windows=2,
            stream_chunk_windows=200,
            snapshot_start_elapsed_sec=215.0,
            stage_b_top_models=2,
            top_fast_mc_candidates=3,
            top_full_mc_candidates=2,
            n_mc_fast_paths=20,
            n_mc_full_paths=30,
            log_interval_sec=0.2,
            console_log_interval_sec=60.0,
        )
    ).run()
    assert res.total_windows == 18
    assert res.m39_baseline_trades >= 2
    assert any(r["full_trades"] >= 2 and r["full_wr_pct"] > 0 for r in res.stage_a_rows)
    assert len(res.stage_a_rows) == 33
    assert len(res.leaderboard_rows) > 5
    # Verify chunked streaming (stream_chunk_windows=6) matches single-pass unchunked execution identically
    by_a_chunked = {r["candidate_id"]: (r["full_trades"], r["full_wr_pct"], r["flat2_full_net_usd"]) for r in res.stage_a_rows}
    by_a_unchunk = {r["candidate_id"]: (r["full_trades"], r["full_wr_pct"], r["flat2_full_net_usd"]) for r in res_unchunked.stage_a_rows}
    assert by_a_chunked == by_a_unchunk

    exp_dir = tmp_path / "exports" / "test_nb10_e2e"
    assert (exp_dir / "PAPER2_UPGRADE_AUDIT.md").exists()
    assert (exp_dir / "ultra_wr_leaderboard.csv").exists()

    # Run Notebook 10's final display cell verbatim against `res`
    exec("".join(nb["cells"][-1]["source"]), {"result": res, "__name__": "__main__"})


def test_notebook10_weekend_incremental_s3_flow(tmp_path: Path):
    """Covers `resolve_s3_config(research_prefix=...)`, prior cache copy, S3 delta ETL, and S3 upload."""
    raw_dir = tmp_path / "raw_inc"
    prior_cache = tmp_path / "prior_cache"
    for i in range(10):
        ws = 1798300000 + i * 300
        _write_synth_tar(raw_dir / f"{ws}.tar.gz", ws=ws, shift_usd=70.0, winner="Up", ask_up=0.91)
    run_streaming_etl(prior_cache, local_tar_paths=sorted(raw_dir.glob("*.tar.gz")), batch_size=10, sample_interval_ms=2000, resume=False)

    s3_objs = {}
    for i in range(10, 14):
        ws = 1798300000 + i * 300
        tp = _write_synth_tar(raw_dir / f"{ws}.tar.gz", ws=ws, shift_usd=70.0, winner="Up", ask_up=0.91)
        s3_objs[f"raw/{ws}.tar.gz"] = tp.read_bytes()
    s3 = _FakeS3Client(s3_objs)

    default_runner = UltraWRBenchmarkRunner(UltraWRBenchmarkConfig(run_id="check_s3_cfg", working_dir=tmp_path / "w_cfg"))
    assert default_runner.bucket

    res_inc = UltraWRBenchmarkRunner(
        UltraWRBenchmarkConfig(
            run_id="test_nb10_inc",
            mode="weekend_incremental",
            cache_dir=prior_cache,
            working_dir=tmp_path / "work_inc",
            working_cache_dir=tmp_path / "work_inc" / "parquet_cache",
            export_root=tmp_path / "exports_inc",
            precompute_workers=1,
            replay_workers=1,
            etl_download_workers=4,
            warmup_windows=2,
            stream_chunk_windows=20,
            stage_b_top_models=2,
            top_fast_mc_candidates=3,
            top_full_mc_candidates=2,
            n_mc_fast_paths=20,
            n_mc_full_paths=25,
            log_interval_sec=0.2,
            console_log_interval_sec=60.0,
        ),
        s3_client=s3,
        bucket="test-inc-bucket",
    ).run()
    assert res_inc.total_windows == 14
    assert res_inc.new_etl_windows == 4
    assert len(res_inc.export_summary.get("uploaded_keys", [])) > 0
