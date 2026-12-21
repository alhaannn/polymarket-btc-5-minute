"""
Tests for Notebook 07 (`07_live_paper_exit_and_er_ablation.ipynb`) and `ExitERBenchmarkRunner`:
- Parameterized `compose_configuration(..., rule_param_overrides=...)` isolation
- `R54` `require_adverse_spot=True` (`SpotAdv + BidStop`) and `R46` `persist_sec` in `SessionRunner`
- `ExitERBenchmarkRunner` end-to-end execution, 4-block ER stability, `exit_er_ablation_table.csv` export
- `scripts/fetch_kaggle_results.py` `LIGHT_ARTIFACTS` includes Notebook 07 CSVs
- Valid nbformat 4 JSON and 45s heartbeat defaults in `07_live_paper_exit_and_er_ablation.ipynb`
"""
from __future__ import annotations

import json
import tarfile
from pathlib import Path
from typing import Any, Dict, List

from polybot.research import compose_configuration, get_rule
from polybot.research.engine import MultiRuleEvaluator, SessionRunner, SimPosition, evaluate_post_entry_exits
from polybot.research.features import FeatureSnapshot
from polybot.research.ingestion import parse_tar_gz_stream, run_streaming_etl
from polybot.research.pipeline import (
    ER_SWEEP_THRESHOLDS,
    EXIT_VARIANTS,
    BenchmarkEntry,
    ExitERBenchmarkConfig,
    ExitERBenchmarkRunner,
    build_exit_and_er_suite,
)
from scripts.fetch_kaggle_results import LIGHT_ARTIFACTS


def _make_snap(
    ws: int,
    elapsed: float,
    cl_spot: float,
    k: float,
    best_bid: float,
    er_120s: float = 0.50,
) -> FeatureSnapshot:
    return FeatureSnapshot(
        window_start=ws,
        window_end=ws + 300,
        timestamp_ms=int((ws + elapsed) * 1000),
        elapsed_sec=elapsed,
        tau_sec=max(0.0, 300.0 - elapsed),
        strike_price_k=k,
        cl_spot=cl_spot,
        cl_twap_60s=k + 10.0,
        bn_spot=cl_spot,
        kalman_cl_latent=cl_spot,
        kalman_basis=0.0,
        vol_30s=0.0001,
        vol_180s=0.0001,
        vol_ratio=1.0,
        vol_parkinson=0.0001,
        vol_changepoint=0.0001,
        vwap_180s=cl_spot,
        std_180s=5.0,
        sma_60s=cl_spot,
        std_60s=4.0,
        ou_theta=0.0,
        ewma_drift_15s=0.0,
        ema_15s=cl_spot,
        ema_60s=cl_spot,
        macd_hist=0.0,
        kaufman_er_120s=er_120s,
        roc_10s_z=0.5,
        vel_5s=0.0,
        vel_15s=0.0,
        delta_10s=0.0,
        spot_30s_ago=cl_spot,
        variance_ratio_q4=1.0,
        sec_since_last_jump=30.0,
        ofi_5s=1.0,
        ofi_15s=2.0,
        ofi_30s=3.0,
        bn_vol_15s=5.0,
        hawkes_intensity=0.5,
        skew_120s=0.0,
        ex_kurt_120s=0.0,
        twap_locked_alpha=0.0,
        twap_partial_mean=None,
        persistent_up_sec=10.0,
        persistent_down_sec=0.0,
        up_last_trade_price=best_bid,
        down_last_trade_price=1.0 - best_bid,
        max_feed_age_ms=100.0,
        up_book={"best_bid": best_bid, "best_ask": min(0.99, best_bid + 0.01), "spread": 0.01},
        down_book={"best_bid": max(0.01, 0.99 - best_bid), "best_ask": max(0.02, 1.0 - best_bid), "spread": 0.01},
    )


def test_compose_rule_param_overrides_isolated():
    orig_r54 = dict(get_rule("R54").parameters)
    orig_r18 = dict(get_rule("R18").parameters)

    cfg = compose_configuration(
        model_id="M08_087_095",
        rule_ids=("R18_KamaEfficiency", "R54_PersistedBidStop"),
        compounding_ids=("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"),
        rule_param_overrides={
            "R18": {"min_efficiency_ratio": 0.20},
            "R54": {"max_bid": 0.50, "persist_sec": 1.5, "require_adverse_spot": True},
        },
        config_id_suffix="M08_ER20_SpotAdv50",
    )
    assert cfg.config_id.endswith("__M08_ER20_SpotAdv50")
    by_id = {r.rule_id: r.parameters for r in cfg.rules}
    assert by_id["R18_KamaEfficiency"]["min_efficiency_ratio"] == 0.20
    assert by_id["R54_PersistedBidStop"]["max_bid"] == 0.50
    assert by_id["R54_PersistedBidStop"]["persist_sec"] == 1.5
    assert by_id["R54_PersistedBidStop"]["require_adverse_spot"] is True
    # Global registry must remain untouched
    assert dict(get_rule("R54").parameters) == orig_r54
    assert dict(get_rule("R18").parameters) == orig_r18


def test_r54_adverse_spot_and_r46_persist_evaluators():
    ws, k = 1797800000, 80000.0
    cfg_spot = compose_configuration(
        model_id="M08_087_095",
        rule_ids=("R54_PersistedBidStop",),
        compounding_ids=("C01_Flat1",),
        rule_param_overrides={"R54": {"max_bid": 0.50, "min_bid": 0.05, "persist_sec": 1.5, "require_adverse_spot": True}},
        config_id_suffix="SpotAdv50",
    )
    ev_spot = MultiRuleEvaluator(cfg_spot)
    assert ev_spot.r54_req_adv_spot is True

    # Spot still ahead (k+5 > k) even though bid <= 0.50 & bid_stop_sec=2.0 -> BLOCKED
    snap_ok_spot = _make_snap(ws, 250.0, k + 5.0, k, best_bid=0.45)
    dec_blocked = evaluate_post_entry_exits(snap_ok_spot, "Up", 0.89, 0.48, 0.94, cfg_spot, bid_stop_sec=2.0)
    assert not dec_blocked.should_exit

    # Spot crosses adversely (k-2 <= k) AND bid_stop_sec >= 1.5 -> TRIGGERS
    snap_adv_spot = _make_snap(ws, 252.0, k - 2.0, k, best_bid=0.45)
    dec_trigger = evaluate_post_entry_exits(snap_adv_spot, "Up", 0.89, 0.42, 0.94, cfg_spot, bid_stop_sec=1.6)
    assert dec_trigger.should_exit and dec_trigger.rule_id == "R54_PersistedBidStop"

    # R46 with persist_sec=1.5 blocks 0.8s duration and triggers at 1.6s
    cfg_r46 = compose_configuration(
        model_id="M08_087_095",
        rule_ids=("R46_TrailingProbStop",),
        compounding_ids=("C01_Flat1",),
        rule_param_overrides={"R46": {"max_exit_prob": 0.55, "persist_sec": 1.5}},
        config_id_suffix="R46_P55_15s",
    )
    ev_r46 = MultiRuleEvaluator(cfg_r46)
    assert ev_r46.r46_params is not None and ev_r46.r46_params[4] == 1.5
    snap_r46 = _make_snap(ws, 255.0, k - 3.0, k, best_bid=0.52)
    assert not evaluate_post_entry_exits(snap_r46, "Up", 0.89, 0.44, 0.94, cfg_r46, r46_persist_sec=0.8).should_exit
    assert evaluate_post_entry_exits(snap_r46, "Up", 0.89, 0.44, 0.94, cfg_r46, r46_persist_sec=1.6).should_exit


def _write_synthetic_window_tar(tmp_dir: Path, ws: int, winner: str = "Up", reverse_late: bool = False) -> Path:
    k = 80000.0
    up_tok, dn_tok = "tok_up", "tok_dn"
    meta = {"slug": f"btc-updown-5m-{ws}", "window_start": ws, "window_end": ws + 300, "tokens": {"Up": up_tok, "Down": dn_tok}, "K": k}
    res = {"slug": f"btc-updown-5m-{ws}", "winner": winner, "priceToBeat": k, "finalPrice": k - 10.0 if reverse_late else k + 65.0}
    cl_rows, bn_rows, mkt_rows = [], [], []
    for dt in range(180, 275, 2):
        ts_ms = (ws + dt) * 1000
        if reverse_late and dt >= 245:
            px = k - 12.0
            bid_u, ask_u = 0.44, 0.46
        else:
            px = k + 65.0 + (0.4 if dt % 4 == 0 else -0.4)
            bid_u, ask_u = 0.88, 0.90
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink_twap", "price": k + 35.0}))
        bn_rows.append(json.dumps({"timestamp_ms": ts_ms, "price": px, "qty": 1.0, "buy_qty": 0.8, "sell_qty": 0.2, "n": 3}))
        mkt_rows.append(json.dumps({"received_at_ms": ts_ms, "raw": {"event_type": "book", "asset_id": up_tok, "bids": [{"price": f"{bid_u:.2f}", "size": "100"}], "asks": [{"price": f"{ask_u:.2f}", "size": "100"}]}}))
        mkt_rows.append(json.dumps({"received_at_ms": ts_ms, "raw": {"event_type": "book", "asset_id": dn_tok, "bids": [{"price": f"{max(0.01, 1.0-ask_u):.2f}", "size": "100"}], "asks": [{"price": f"{min(0.99, 1.0-bid_u):.2f}", "size": "100"}]}}))

    out_tar = tmp_dir / f"{ws}.tar.gz"
    import io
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


def test_suite_builder_and_smoke_runner(tmp_path: Path):
    full_suite = build_exit_and_er_suite()
    assert len(full_suite) >= 80
    assert any(e.exit_tag == "SpotAdv50_15s" and e.slot_key == "Live_M08" for e in full_suite)
    assert any(e.track == "ER_AUDIT" and e.er_threshold == 0.20 for e in full_suite)

    tars_dir = tmp_path / "tars"
    tars_dir.mkdir(parents=True)
    base_ws = 1797800000
    tars = [_write_synthetic_window_tar(tars_dir, base_ws + i * 300, winner=("Down" if i % 5 == 4 else "Up"), reverse_late=(i % 5 == 4)) for i in range(10)]
    cache_dir = tmp_path / "parquet_cache"
    run_streaming_etl(output_dir=cache_dir, local_tar_paths=tars, batch_size=5, sample_interval_ms=250)

    # Subset 4 representative entries for ultra-fast end-to-end pipeline verification
    mini_entries: List[BenchmarkEntry] = [
        e for e in full_suite if e.extra_label in ("ER00", "ER20") or e.exit_tag in ("Hold", "Bid30_2s")
    ][:4]
    cfg = ExitERBenchmarkConfig(
        mode="parquet_only",
        run_id="smoke_exit_er",
        cache_dir=cache_dir,
        working_dir=tmp_path / "work",
        precompute_workers=1,
        replay_workers=1,
        warmup_windows=2,
        sub_batch_size=2,
        n_mc_simulations=50,
        mc_backend="numpy",
        log_interval_sec=5.0,
        console_log_interval_sec=45.0,
    )
    res = ExitERBenchmarkRunner(cfg).run(entries=mini_entries)
    assert res.total_windows == 10
    assert res.dev_evaluated_count == len(mini_entries)
    assert res.oos_evaluated_count == len(mini_entries)
    bundle = Path(res.export_summary["bundle_dir"])
    assert (bundle / "exit_er_ablation_table.csv").exists()
    assert (bundle / "er_block_stability.csv").exists()
    assert "exit_er_ablation_table.csv" in LIGHT_ARTIFACTS
    assert "er_block_stability.csv" in LIGHT_ARTIFACTS


def test_notebook_07_valid_json_and_45s_heartbeat():
    assert ExitERBenchmarkConfig().replay_workers == 1
    assert ExitERBenchmarkConfig().top_oos_shortlist == 16
    nb_path = Path("kaggle/notebooks/07_live_paper_exit_and_er_ablation.ipynb")
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    full_src = "\n".join("".join(c["source"]) for c in nb["cells"])
    assert 'CONSOLE_LOG_INTERVAL_SEC = float(os.getenv("POLYBOT_CONSOLE_LOG_INTERVAL_SEC", "45.0"))' in full_src
    assert 'REPLAY_WORKERS = int(os.getenv("POLYBOT_REPLAY_WORKERS", "1"))' in full_src
    assert 'ExitERBenchmarkRunner' in full_src
    assert 'dataset_manifest.json' in full_src
