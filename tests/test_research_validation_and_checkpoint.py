"""
Verification Tests for Phase 2D:
- Strict Chronological Split & Two-Tier OOS Validation Gates
- 10,000-Path Dependence-Aware Block-Bootstrap Monte Carlo & Synthetic Stress Overlays
- Top 10 -> 5 -> 3 -> 1 Committee Funnel, Hard Gates & INCONCLUSIVE Handling
- SQLite WAL Crash Recovery, S3 Checkpoint Backup, Standardized Run Export & Parquet Reload
- Valid nbformat JSON across all Kaggle Notebooks (00-04)
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from polybot.research import compose_configuration
from polybot.research.checkpoint import ExperimentLedger, export_run_bundle
from polybot.research.engine import SimPosition
from polybot.research.ingestion import load_windows_from_parquet_cache, run_streaming_etl
from polybot.research.validation import (
    CommitteeCandidate,
    MonteCarloReport,
    OOSValidationReport,
    PartitionMetrics,
    SeedMonteCarloStats,
    evaluate_oos_validation,
    run_committee_funnel,
    run_monte_carlo_stress,
    split_chronological,
)
from scripts.fetch_kaggle_results import fetch_run_artifacts


def _write_synthetic_window_tar(
    tmp_dir: Path, ws: int, spot_shift: float = 65.0, winner: str = "Up", ask_up: float = 0.89, bid_up: float = 0.87
) -> Path:
    import io, tarfile
    k = 80000.0
    up_tok, dn_tok = "tok_up", "tok_dn"
    meta = json.dumps({"slug": f"btc-updown-5m-{ws}", "window_start": ws, "window_end": ws + 300, "tokens": {"Up": up_tok, "Down": dn_tok}, "K": k})
    res = json.dumps({"slug": f"btc-updown-5m-{ws}", "winner": winner, "priceToBeat": k, "finalPrice": k + spot_shift})
    cl_rows, bn_rows, mkt_rows = [], [], []
    for dt in range(180, 286, 2):
        ts_ms = (ws + dt) * 1000
        px = k + spot_shift + (0.4 if dt % 4 == 0 else -0.4)
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink_twap", "price": k + spot_shift * 0.8}))
        bn_rows.append(json.dumps({"timestamp_ms": ts_ms, "price": px, "qty": 1.0, "buy_qty": 0.7, "sell_qty": 0.3, "n": 4}))
        mkt_rows.append(json.dumps({"received_at_ms": ts_ms, "raw": {"event_type": "book", "asset_id": up_tok, "bids": [{"price": f"{bid_up:.2f}", "size": "100"}], "asks": [{"price": f"{ask_up:.2f}", "size": "100"}]}}))
        mkt_rows.append(json.dumps({"received_at_ms": ts_ms, "raw": {"event_type": "book", "asset_id": dn_tok, "bids": [{"price": f"{max(0.01, 1.0 - ask_up):.2f}", "size": "100"}], "asks": [{"price": f"{min(0.99, 1.0 - bid_up):.2f}", "size": "100"}]}}))
    p = tmp_dir / f"{ws}.tar.gz"
    with tarfile.open(p, "w:gz") as tar:
        for fn, s in [("metadata.json", meta), ("resolution.json", res), ("chainlink.jsonl", "\n".join(cl_rows)), ("binance.jsonl", "\n".join(bn_rows)), ("market.jsonl", "\n".join(mkt_rows))]:
            b = s.encode("utf-8")
            ti = tarfile.TarInfo(name=f"{ws}/{fn}")
            ti.size = len(b)
            tar.addfile(ti, io.BytesIO(b))
    return p


class _MockS3:
    def __init__(self):
        self.objects: Dict[str, bytes] = {}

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
        data = self.objects[Key]

        class _B:
            def read(self_inner) -> bytes:
                return data

        return {"Body": _B()}


def _make_sim_trades(n_trades: int = 80, win_rate_every: int = 16, base_ws: int = 1797000000) -> List[SimPosition]:
    out: List[SimPosition] = []
    for i in range(n_trades):
        is_loss = (i % win_rate_every == (win_rate_every - 1))
        pnl = -1.00 if is_loss else 0.115  # ~93.75% WR profitable binary profile ($0.89 ask net)
        out.append(
            SimPosition(
                window_start=base_ws + i * 1800,
                side="Up",
                order_type="taker",
                entry_price=0.89,
                shares=1.1236,
                cost_usd=1.00,
                entry_fee_usd=0.008,
                opened_at_ts=float(base_ws + i * 1800 + 230),
                entry_model_prob=0.93,
                expected_edge=0.03,
                z_score=1.5,
                peak_post_entry_prob=0.95,
                pnl_usd=pnl,
                settled_at_ts=float(base_ws + i * 1800 + 300),
            )
        )
    return out


def test_chronological_split_and_two_tier_oos_gates(tmp_path: Path):
    base_ws = 1797100000
    tar_paths = [
        _write_synthetic_window_tar(tmp_path, base_ws + i * 300, spot_shift=65.0, winner="Up", ask_up=0.89, bid_up=0.87)
        for i in range(70)
    ]
    etl = run_streaming_etl(
        output_dir=tmp_path / "cache",
        local_tar_paths=tar_paths,
        batch_size=35,
        sample_interval_ms=2000,
        cleanup_downloaded_tars=False,
    )
    manifest, reloaded = load_windows_from_parquet_cache(tmp_path / "cache")
    assert len(reloaded) == 70

    # Verify split rejects unsorted assumption cleanly by sorting chronologically
    split = split_chronological(list(reversed(reloaded)), train_ratio=0.45, val_ratio=0.25)
    assert split.train_windows[-1].manifest.window_start < split.val_windows[0].manifest.window_start
    assert split.val_windows[-1].manifest.window_start < split.oos_windows[0].manifest.window_start

    cfg = compose_configuration("M01_B0", ["R01_End245", "R04_Floor087"], ["C01_Flat1"])
    rep_interim = evaluate_oos_validation(cfg, split, initial_equity_usd=20.0, flat_benchmark_stake_usd=1.0, n_trials=12)
    assert rep_interim.maturity_tier == "INTERIM_DISCOVERY_PASS"
    assert rep_interim.passed is True
    assert rep_interim.oos_metrics.trades == len(split.oos_windows)  # 21 OOS trades (>=20 interim cutoff)

    # Same 21 OOS trades fails Final Tier (>=50 OOS trades required once >=14d horizon enforced!)
    rep_final_fail = evaluate_oos_validation(
        cfg, split, initial_equity_usd=20.0, flat_benchmark_stake_usd=1.0, min_days_for_final_tier=0.1
    )
    assert rep_final_fail.maturity_tier == "REJECTED_OOS_GATE"
    assert rep_final_fail.passed is False


def test_10k_block_bootstrap_monte_carlo_seeds_and_stress_overlays():
    good_trades = _make_sim_trades(n_trades=96, win_rate_every=18)
    mc1 = run_monte_carlo_stress("CFG_GOOD", good_trades, n_simulations=10_000, horizon_trades=120, rng_seed=12345, backend="cpu")
    mc2 = run_monte_carlo_stress("CFG_GOOD", good_trades, n_simulations=10_000, horizon_trades=120, rng_seed=12345, backend="cpu")

    assert mc1.baseline_20.n_simulations == 10_000
    assert mc1.baseline_10.n_simulations == 10_000
    assert mc1.baseline_20 == mc2.baseline_20  # Deterministic seed reproducibility
    assert mc1.mc_gate_passed is True
    assert mc1.baseline_20.median_terminal_equity_usd > 20.0
    assert mc1.stress_cost_shock_20.p05_terminal_equity_usd <= mc1.baseline_20.p05_terminal_equity_usd
    assert mc1.stress_cold_streak_20.p05_terminal_equity_usd < mc1.baseline_20.p05_terminal_equity_usd

    # Chunked streaming MC matches single-batch MC statistically while staying low-RAM
    mc_full = run_monte_carlo_stress(
        "CFG_GOOD", good_trades, n_simulations=10_000, horizon_trades=120, rng_seed=12345, backend="cpu", chunk_size=10_000
    )
    assert mc_full.baseline_20.n_simulations == 10_000
    assert abs(mc_full.baseline_20.median_terminal_equity_usd - mc1.baseline_20.median_terminal_equity_usd) < 0.75
    assert mc_full.mc_gate_passed == mc1.mc_gate_passed

    # Bad expectancy sequence must trigger hard MC rejection gate
    bad_trades = _make_sim_trades(n_trades=80, win_rate_every=4)  # 75% WR at 0.89 ask is deeply -EV!
    mc_bad = run_monte_carlo_stress("CFG_BAD", bad_trades, n_simulations=2000, horizon_trades=100, rng_seed=99, backend="cpu")
    assert mc_bad.mc_gate_passed is False
    assert len(mc_bad.mc_rejection_reasons) >= 1


def _synthetic_committee_candidate(
    idx: int,
    oos_pnl: float,
    pf: float,
    mc_p05: float = 21.0,
    mc_dd: float = 12.0,
    ruin: float = 0.0,
    oos_passed: bool = True,
    mc_passed: bool = True,
    n_rules: int = 1,
) -> CommitteeCandidate:
    rule_pool = ["R07_TwapLead", "R11_SprdDepth", "R16_EmaSlopeAlign", "R24_TwapSpotConvergence"][:n_rules]
    cfg = compose_configuration("M13_BnLead", rule_pool, ["C04_Vault"])
    dev_m = PartitionMetrics(100, 93, 7, 93.0, 89.5, 86.0, 96.0, 12.0, 100.0, 12.0, 2.2, 0.12, 3.0, 4.0, 5.0, 2.4, 10.0, 5, 0, 100.0, 0.1)
    oos_m = PartitionMetrics(55, 51, 4, 92.7, 89.5, 82.0, 97.0, oos_pnl, 55.0, oos_pnl / 55.0 * 100.0, pf, oos_pnl / 55.0, 2.5 + idx * 0.1, 3.5, 4.0 + idx * 0.2, 1.5, 6.0, 4, 0, 80.0 + idx, 0.1)
    oos_rep = OOSValidationReport(
        config_id=cfg.config_id,
        maturity_tier="INTERIM_DISCOVERY_PASS" if oos_passed else "REJECTED_OOS_GATE",
        passed=oos_passed,
        rejection_reasons=() if oos_passed else ("OOS Profit Factor < 1.05",),
        total_days_span=7.0,
        dev_metrics=dev_m,
        oos_metrics=oos_m,
        oos_retention_ratio=0.90,
        deflated_sharpe_ratio=0.95,
        fill_failure_rate=0.01,
        has_estimated_maker_fills=False,
        regime_metrics={"session_asia_pnl": 2.0, "session_london_pnl": 4.0, "session_ny_pnl": 2.0},
    )
    b20 = SeedMonteCarloStats(20.0, 10000, 120, 28.0 + idx, mc_p05, 25.0, 31.0, 36.0, 40.0, 5.0, mc_dd, 3.5, ruin, 2, 10.0, 12)
    b10 = SeedMonteCarloStats(10.0, 10000, 120, 14.0, max(5.0, mc_p05 * 0.5), 12.0, 16.0, 20.0, 40.0, 7.0, mc_dd + 3.0, 2.0, ruin, 2, 10.0, 15)
    sc = SeedMonteCarloStats(20.0, 10000, 120, 25.0, mc_p05 - 1.5, 22.0, 28.0, 32.0, 25.0, 6.0, mc_dd + 2.0, 4.0, ruin, 2, 12.0, 14)
    mc_rep = MonteCarloReport(
        config_id=cfg.config_id,
        backend_used="cpu",
        block_size_trades=6,
        baseline_20=b20,
        baseline_10=b10,
        stress_cost_shock_20=sc,
        stress_cold_streak_20=sc,
        stress_wr_haircut_20=sc,
        mc_gate_passed=mc_passed,
        mc_rejection_reasons=() if mc_passed else ("MC 5th-pct < $14",),
    )
    return CommitteeCandidate(config=cfg, oos=oos_rep, mc=mc_rep, ablation_stability_score=0.90)


def test_committee_funnel_top10_5_3_1_and_inconclusive():
    cands = [
        _synthetic_committee_candidate(0, oos_pnl=50.0, pf=3.0, oos_passed=False),  # Hard gate must reject even high PnL!
        _synthetic_committee_candidate(1, oos_pnl=40.0, pf=2.5, mc_passed=False),   # Hard gate must reject bad MC!
    ]
    for i in range(12):
        # Strictly vary scores across 12 valid candidates with different rule counts/PNLs
        cands.append(_synthetic_committee_candidate(i + 2, oos_pnl=4.0 + i * 0.9, pf=1.5 + i * 0.12, mc_p05=18.0 + i * 0.4, n_rules=(i % 4) + 1))

    outcome = run_committee_funnel(cands)
    assert outcome.decision_status == "WINNER_SELECTED"
    assert outcome.winner is not None
    assert len(outcome.top_10) == 10
    assert len(outcome.top_5) == 5
    assert len(outcome.top_3) == 3
    # 2 hard-gate + 2 Stage-1 + 5 Stage-2 + 2 Stage-3 = 11 eliminated
    assert len(outcome.eliminated) == 11
    assert any(r.status == "REJECTED_HARD_GATE" for r in outcome.eliminated)

    # All-failed pool cleanly reports INCONCLUSIVE
    inc = run_committee_funnel(cands[:2])
    assert inc.decision_status == "INCONCLUSIVE"
    assert inc.winner is None


def test_checkpoint_ledger_crash_recovery_and_s3_bundle_export(tmp_path: Path):
    s3 = _MockS3()
    run_id = "run_test_2d"
    manifest_sha = "sha256_test_manifest"

    cfg_done = compose_configuration("M01_B0", ["R01_End245"], ["C01_Flat1"])
    cfg_crash = compose_configuration("M13_BnLead", ["R07_TwapLead"], ["C04_Vault"])

    ledger1 = ExperimentLedger(tmp_path / "ckpt", run_id=run_id, dataset_manifest_sha256=manifest_sha, git_commit_sha="deadbeef")
    exp_done = ledger1.register_experiment(cfg_done, stage="CD_FINAL")
    exp_crash = ledger1.register_experiment(cfg_crash, stage="CD_FINAL")

    ledger1.mark_running(exp_done)
    ledger1.record_completion(exp_done, dev_metrics={"net_pnl": 5.0}, validation_status="VERIFIED", force_flush=True)

    # Simulate crash while cfg_crash was RUNNING 25 minutes ago
    ledger1.mark_running(exp_crash)
    ledger1._conn.execute(
        "UPDATE experiments SET heartbeat_utc = '2020-01-01T00:00:00+00:00' WHERE experiment_id = ?",
        (exp_crash,),
    )
    ledger1.flush()
    ledger1.close()

    # Recover in fresh ledger instance
    ledger2 = ExperimentLedger(tmp_path / "ckpt", run_id=run_id, dataset_manifest_sha256=manifest_sha, git_commit_sha="deadbeef")
    recovered = ledger2.recover_stale_runs(stale_after_sec=900.0)
    assert recovered == 1
    done_keys = ledger2.completed_keys(stage="CD_FINAL")
    assert (cfg_done.config_id, "CD_FINAL") in done_keys
    assert (cfg_crash.config_id, "CD_FINAL") not in done_keys

    sync_res = ledger2.sync_to_s3(s3, bucket="test-bkt")
    assert any("experiment_ledger.db" in k for k in sync_res["uploaded"])

    c1 = _synthetic_committee_candidate(5, oos_pnl=9.0, pf=2.2, n_rules=2)
    outcome = run_committee_funnel([c1])
    exp_res = export_run_bundle(
        output_dir=tmp_path / "exports",
        run_id=run_id,
        dataset_manifest={"dataset_manifest_sha256": manifest_sha, "window_count": 1978},
        outcome=outcome,
        experiments=ledger2.fetch_all_records(),
        git_commit_sha="deadbeef",
        s3_client=s3,
        bucket="test-bkt",
    )
    ledger2.close()

    assert exp_res["decision_status"] == "WINNER_SELECTED"
    assert exp_res["artifact_count"] == 10
    assert len(exp_res["uploaded_keys"]) == 10

    # Verify default --light pull fetches 6 light files only and skips heavy parquet/jsonl!
    light_fetch = fetch_run_artifacts(s3, "test-bkt", run_id, out_dir=tmp_path / "fetched_light", full=False)
    assert light_fetch["downloaded_count"] == 6
    assert light_fetch["skipped_heavy_count"] == 4


def test_kaggle_notebooks_valid_nbformat_json():
    nb_dir = Path("kaggle/notebooks")
    expected = [
        "00_s3_etl_to_parquet.ipynb",
        "01_parity_and_benchmarks.ipynb",
        "02_stage_ab_rule_discovery.ipynb",
        "03_stage_cd_compounding_mc.ipynb",
        "04_committee_selection.ipynb",
    ]
    for fn in expected:
        p = nb_dir / fn
        assert p.exists(), f"Missing notebook {p}"
        data = json.loads(p.read_text(encoding="utf-8"))
        assert data["nbformat"] == 4
        assert len(data["cells"]) >= 3
