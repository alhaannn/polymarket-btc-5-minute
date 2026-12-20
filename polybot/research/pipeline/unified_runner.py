"""
Single Consolidated Research Pipeline Orchestrator (`unified_runner.py`).

Supports two clean execution modes:
1. `mode="resume_and_complete"`: Restores prior SQLite/JSONL checkpoints from S3
   (`research/checkpoints/<checkpoint_run_id>/`), skips completed Stage A & B1 trials,
   executes bounded step-checkpointed Stage B2/B3 (flushing SQLite & S3 on every beam
   depth/batch), and completes Stage C/D + OOS + 10k MC + Committee Funnel + S3 export.
2. `mode="weekend_incremental"`: Copies prior attached Parquet cache (`shards/` +
   `dataset_manifest.json`) to working storage, runs `run_streaming_etl(..., resume=True)`
   to fetch & append only new `.tar.gz` archives from S3 `raw/`, runs a fast bounded
   Stage A/B screen, and completes Stage C/D + OOS + 10k MC + Committee Funnel + S3 export.
"""
from __future__ import annotations

import dataclasses
import datetime
import gc
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from polybot.research.checkpoint import ExperimentLedger, export_run_bundle
from polybot.research.compatibility import validate_configuration
from polybot.research.composer import ResearchConfiguration, compose_configuration
from polybot.research.engine import (
    SimulationReport,
    clear_worker_panels,
    run_configurations_parallel,
    trim_process_heap,
)
from polybot.research.features import PrecomputedWindowPanel, precompute_window_feature_panels, strip_raw_ticks
from polybot.research.ingestion import (
    create_s3_client,
    list_raw_archives,
    load_windows_from_parquet_cache,
    resolve_s3_config,
    run_streaming_etl,
)
from polybot.research.pipeline.progress_monitor import PipelineProgressTracker
from polybot.research.rules import list_rules
from polybot.research.search import (
    ExperimentTrialTracker,
    SearchCandidateResult,
    beam_search_stage_b2,
    generate_stage_a_candidates,
    generate_stage_b1_pairs,
    generate_stage_cd_configs,
    greedy_and_evolutionary_stage_b3,
)
from polybot.research.validation import (
    CommitteeCandidate,
    CommitteeOutcome,
    OOSValidationReport,
    evaluate_oos_validation,
    run_committee_funnel,
    run_monte_carlo_stress,
    split_chronological,
)


@dataclass
class UnifiedPipelineConfig:
    mode: str = "resume_and_complete"  # "resume_and_complete" | "weekend_incremental"
    checkpoint_run_id: str = "kaggle_run_phase2"
    export_run_id: str = "kaggle_run_phase2_final"
    cache_dir: Optional[Path] = None
    working_dir: Path = Path("/kaggle/working")
    checkpoint_dir: Optional[Path] = None
    working_cache_dir: Optional[Path] = None
    export_root: Optional[Path] = None
    git_commit_sha: str = "unknown"

    max_workers: Optional[int] = None  # Legacy override; if set applies to both precompute & replay
    precompute_workers: int = 4
    replay_workers: int = 2
    warmup_windows: int = 20
    train_ratio: float = 0.45
    val_ratio: float = 0.25

    top_k_models: int = 4
    seeds_per_anchor: int = 2
    beam_width: int = 4
    max_rule_depth: int = 6
    expansion_steps: int = 4
    sub_batch_size: int = 12
    b1_rule_limit: int = 16
    b1_pair_limit: int = 30
    b3_max_generations: int = 1
    b3_mutations: int = 3

    n_mc_simulations: int = 10_000
    mc_backend: str = "auto"

    sample_interval_ms: int = 250
    etl_batch_size: int = 100
    log_interval_sec: float = 5.0
    console_log_interval_sec: float = 45.0
    restore_checkpoint_run_ids: Tuple[str, ...] = ()
    force_include_specs: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
        ("M08_087_095", ("R46_TrailingProbStop",)),
        ("M09_088_094", ("R22_ZScoreOverextCap", "R46_TrailingProbStop")),
        ("M09_088_094", ("R07_TwapLead", "R46_TrailingProbStop")),
        ("M08_087_095", ("R54_PersistedBidStop",)),
        ("M09_088_094", ("R22_ZScoreOverextCap", "R54_PersistedBidStop")),
        ("M09_088_094", ("R07_TwapLead", "R54_PersistedBidStop")),
        ("M10_Z16", ("R54_PersistedBidStop",)),
        ("M32_KalmanTight235", ("R54_PersistedBidStop",)),
        ("M33_TWAPBridgeTight240", ("R54_PersistedBidStop",)),
    )
    target_s3_window_count: Optional[int] = None
    initial_equity_usd: float = 20.0
    small_seed_equity_usd: float = 10.0
    base_stake_usd: float = 1.0
    sub_initial_base_bet: bool = True
    flat_benchmark_stake_usd: float = 1.0
    include_incumbents: bool = False
    allow_partial_fills: bool = False
    min_days_for_final_tier: float = 14.0
    raw_prefix: str = "raw/"
    checkpoints_prefix: str = "research/checkpoints"
    runs_prefix: str = "research/runs"


@dataclass
class UnifiedPipelineResult:
    mode: str
    checkpoint_run_id: str
    export_run_id: str
    dataset_manifest_sha256: str
    total_windows: int
    dev_windows: int
    oos_windows: int
    restored_cached_count: int
    newly_evaluated_stage_ab: int
    signal_sets: List[Tuple[str, List[str], float]]
    stage_cd_count: int
    committee_outcome: CommitteeOutcome
    export_summary: Dict[str, Any]
    new_etl_windows: int = 0
    flat_benchmarks: Dict[str, Dict[str, Any]] = field(default_factory=dict)


def _copy_prior_cache(src_cache: Path, dst_cache: Path) -> None:
    """Copy read-only `/kaggle/input` Parquet cache (`shards/` + manifest) into writable working storage."""
    src_cache = Path(src_cache)
    dst_cache = Path(dst_cache)
    if src_cache.resolve() == dst_cache.resolve():
        return
    dst_cache.mkdir(parents=True, exist_ok=True)
    shards_dst = dst_cache / "shards"
    shards_dst.mkdir(parents=True, exist_ok=True)

    shards_src = src_cache / "shards"
    if shards_src.exists():
        for shard_file in sorted(shards_src.iterdir()):
            if shard_file.is_file():
                target_f = shards_dst / shard_file.name
                if not target_f.exists():
                    shutil.copy2(shard_file, target_f)

    for fname in ("dataset_manifest.json", "quarantine_log.jsonl"):
        src_f = src_cache / fname
        dst_f = dst_cache / fname
        if src_f.exists() and not dst_f.exists():
            shutil.copy2(src_f, dst_f)


class UnifiedResearchPipeline:
    """Single end-to-end research pipeline uniting ETL/restore, Stage A-D search, OOS, 10k MC, and Committee export."""

    def __init__(
        self,
        config: UnifiedPipelineConfig,
        s3_client: Optional[Any] = None,
        bucket: Optional[str] = None,
    ):
        self.cfg = config
        if self.cfg.mode not in ("resume_and_complete", "weekend_incremental"):
            raise ValueError(f"Unsupported pipeline mode: {self.cfg.mode!r}")

        if s3_client is not None and bucket:
            self.s3 = s3_client
            self.bucket = bucket
        else:
            s3_cfg = resolve_s3_config(raw_prefix=self.cfg.raw_prefix, use_kaggle_secrets=True)
            self.bucket = bucket or s3_cfg.bucket
            if s3_client is not None:
                self.s3 = s3_client
            elif s3_cfg.aws_access_key_id and s3_cfg.aws_secret_access_key:
                self.s3 = create_s3_client(s3_cfg)
            else:
                self.s3 = None

    def _log(self, msg: str) -> None:
        ts = datetime.datetime.now(tz=datetime.timezone.utc).strftime("%H:%M:%S")
        print(f"[{ts} UTC] {msg}", flush=True)

    def _prepare_dataset(
        self,
        progress: Optional[PipelineProgressTracker] = None,
    ) -> Tuple[Path, Dict[str, Any], List[Any], int]:
        """Prepare writable Parquet cache (for incremental weekend ETL if configured) and load windows."""
        new_etl_windows = 0
        if progress is not None:
            progress.set_stage("[1/6] S3 ETL", total=0, unit="windows", reset_best=True)

        if self.cfg.mode == "weekend_incremental":
            target_cache = Path(self.cfg.working_cache_dir or (Path(self.cfg.working_dir) / "parquet_cache"))
            if self.cfg.cache_dir is not None and (Path(self.cfg.cache_dir) / "dataset_manifest.json").exists():
                self._log(f"[1/6] Copying prior cache from {self.cfg.cache_dir} -> {target_cache}")
                _copy_prior_cache(Path(self.cfg.cache_dir), target_cache)
            if self.s3 is not None and self.bucket:
                self._log(f"[1/6] Checking S3 s3://{self.bucket}/{self.cfg.raw_prefix} for new .tar.gz windows...")
                archives = list_raw_archives(self.s3, self.bucket, prefix=self.cfg.raw_prefix)
                if self.cfg.target_s3_window_count is not None and int(self.cfg.target_s3_window_count) > 0:
                    archives = archives[: int(self.cfg.target_s3_window_count)]
                    self._log(f"[1/6] Capping S3 archive scan to {len(archives)} windows (target_s3_window_count).")
                if archives:
                    if progress is not None:
                        progress.set_total(len(archives))
                    etl_res = run_streaming_etl(
                        output_dir=target_cache,
                        s3_client=self.s3,
                        bucket=self.bucket,
                        s3_archives=archives,
                        batch_size=self.cfg.etl_batch_size,
                        sample_interval_ms=self.cfg.sample_interval_ms,
                        cleanup_downloaded_tars=True,
                        resume=True,
                        progress_callback=(
                            (lambda done, tot, fn: progress.update(completed=done, total=tot, substep=fn or "s3"))
                            if progress is not None
                            else None
                        ),
                    )
                    new_etl_windows = etl_res.windows_processed
                    self._log(
                        f"      ETL complete: new_windows={etl_res.windows_processed}, "
                        f"quarantined={etl_res.windows_quarantined}, new_shards={etl_res.shards_written}"
                    )
            active_cache = target_cache
        else:
            if self.cfg.cache_dir is None:
                raise ValueError("cache_dir is required for mode='resume_and_complete'.")
            active_cache = Path(self.cfg.cache_dir)
            self._log(f"[1/6] Using attached Parquet cache: {active_cache}")
            if progress is not None:
                progress.update(completed=1, total=1, substep="parquet_cache")

        manifest, all_windows = load_windows_from_parquet_cache(active_cache)
        return active_cache, manifest, all_windows, new_etl_windows

    def _active_checkpoint_run_id(self) -> str:
        if self.cfg.mode == "weekend_incremental" and self.cfg.checkpoint_run_id:
            return self.cfg.checkpoint_run_id
        return self.cfg.export_run_id

    def _restore_candidate_run_ids(self) -> List[str]:
        candidates: List[str] = [
            self.cfg.checkpoint_run_id,
            self.cfg.export_run_id,
            *list(self.cfg.restore_checkpoint_run_ids),
        ]
        # Guard against UTC midnight rollovers of `kaggle_run_weekly_YYYYMMDD`
        prefix = "kaggle_run_weekly_"
        if self.cfg.export_run_id.startswith(prefix) and len(self.cfg.export_run_id) == len(prefix) + 8:
            date_part = self.cfg.export_run_id[len(prefix) :]
            try:
                dt = datetime.datetime.strptime(date_part, "%Y%m%d").date()
                prev_dt = (dt - datetime.timedelta(days=1)).strftime("%Y%m%d")
                candidates.append(f"{prefix}{prev_dt}")
            except ValueError:
                pass
        deduped: List[str] = []
        for rid in candidates:
            if rid and rid not in deduped:
                deduped.append(rid)
        return deduped

    def _restore_and_open_ledger(self, manifest_sha: str) -> Tuple[ExperimentLedger, Dict[Tuple[str, str], Dict[str, Any]]]:
        active_ckpt_id = self._active_checkpoint_run_id()
        ckpt_dir = Path(self.cfg.checkpoint_dir or (Path(self.cfg.working_dir) / "checkpoints" / active_ckpt_id))
        ckpt_dir.mkdir(parents=True, exist_ok=True)

        ledger = ExperimentLedger(
            ckpt_dir,
            run_id=active_ckpt_id,
            dataset_manifest_sha256=manifest_sha,
            git_commit_sha=self.cfg.git_commit_sha,
            flush_every=1,
        )
        imported = ledger.import_jsonl_fallback()

        merged_total = 0
        if self.s3 is not None and self.bucket:
            restore_ids = self._restore_candidate_run_ids()
            for rid in restore_ids:
                tmp_restore = ckpt_dir / f"_tmp_restore_{rid}"
                try:
                    rest = ExperimentLedger.restore_from_s3(
                        tmp_restore, rid, self.s3, self.bucket, prefix=self.cfg.checkpoints_prefix
                    )
                    if rest["restored"]:
                        m_cnt = ledger.merge_from_checkpoint_dir(tmp_restore)
                        merged_total += m_cnt
                        self._log(
                            f"[2/6] Merged checkpoint '{rid}' from S3: "
                            f"downloaded={rest['downloaded']}, merged_rows={m_cnt}"
                        )
                    else:
                        self._log(f"[2/6] No prior S3 checkpoint for '{rid}' (missing={rest['missing']})")
                finally:
                    shutil.rmtree(tmp_restore, ignore_errors=True)

        stale = ledger.recover_stale_runs()
        cached = ledger.fetch_dev_metrics_cache(dataset_manifest_sha256=manifest_sha)
        self._log(
            f"[2/6] Ledger ready ({ckpt_dir}): imported_jsonl={imported}, merged_s3={merged_total}, "
            f"recovered_stale={stale}, cached_dev_experiments={len(cached)}"
        )
        return ledger, cached

    def run(self) -> UnifiedPipelineResult:
        progress = PipelineProgressTracker(
            interval_sec=self.cfg.log_interval_sec,
            console_interval_sec=self.cfg.console_log_interval_sec,
            log_file=Path(self.cfg.working_dir) / "live_progress.log",
        )
        progress.start()
        ledger: Optional[ExperimentLedger] = None
        try:
            _, manifest, all_windows, new_etl_windows = self._prepare_dataset(progress=progress)
            manifest_sha = str(manifest.get("dataset_manifest_sha256", ""))
            progress.set_stage("[2/6] Chronological Split", total=2, unit="steps", reset_best=False)
            split = split_chronological(all_windows, train_ratio=self.cfg.train_ratio, val_ratio=self.cfg.val_ratio)
            dev_windows = split.train_windows + split.val_windows
            val_start_ws = split.val_windows[0].manifest.window_start
            progress.update(completed=1, substep=f"{len(dev_windows)} dev / {len(split.oos_windows)} oos")
            self._log(
                f"[1/6] Dataset loaded: total={len(all_windows)}, valid_split={len(dev_windows)+len(split.oos_windows)} "
                f"(train={len(split.train_windows)}, val={len(split.val_windows)}, oos={len(split.oos_windows)})"
            )

            ledger, dev_cache = self._restore_and_open_ledger(manifest_sha)
            progress.update(completed=2, substep=f"cached={len(dev_cache)}")
            restored_cached_count = len(dev_cache)
            tracker = ExperimentTrialTracker()
            newly_evaluated_stage_ab = 0

            pre_workers = self.cfg.max_workers if self.cfg.max_workers is not None else self.cfg.precompute_workers
            replay_workers = self.cfg.max_workers if self.cfg.max_workers is not None else self.cfg.replay_workers

            # Step 3: Phase-Separated Dev Feature Precomputation ONLY (free head raw arrays before Stage A/B!)
            dev_eligible_count = sum(
                1
                for pw in dev_windows
                if pw.columns and pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
            )
            progress.set_stage("[3/6] Dev Precompute", total=dev_eligible_count, unit="windows", reset_best=False)
            self._log(
                f"[3/6] Precomputing Dev feature panels ONLY ({len(dev_windows)} windows, "
                f"precompute_workers={pre_workers}, replay_workers={replay_workers}, warmup={self.cfg.warmup_windows})..."
            )
            dev_panels = precompute_window_feature_panels(
                dev_windows,
                default_stake_usd=2.0,
                max_workers=pre_workers,
                warmup_windows=self.cfg.warmup_windows,
                progress_callback=lambda done, tot: progress.update(completed=done, total=tot),
            )
            warmup_tail_n = max(0, min(self.cfg.warmup_windows, len(dev_windows)))
            dev_head_to_strip = dev_windows[: len(dev_windows) - warmup_tail_n] if warmup_tail_n > 0 else dev_windows
            cleared_dev = strip_raw_ticks(dev_head_to_strip)
            trim_process_heap()
            self._log(
                f"[3/6] Dev panels ready (dev={len(dev_panels)}); "
                f"stripped raw ticks from {cleared_dev} earlier dev windows (keeping {warmup_tail_n} tail warmup windows)."
            )

            def _score_report(rep: SimulationReport) -> Tuple[float, float]:
                val_pnl = rep.val_pnl_usd if not rep.trades else sum(t.pnl_usd for t in rep.trades if t.window_start >= val_start_ws)
                score = (
                    (rep.net_pnl_usd / max(rep.max_drawdown_usd, 1.0)) + (0.25 * val_pnl)
                    if rep.total_trades >= 15
                    else -50.0
                )
                return score, val_pnl

            active_ckpt_id = self._active_checkpoint_run_id()

            def _sync_ckpt() -> None:
                ledger.flush()
                if self.s3 is not None and self.bucket:
                    ledger.sync_to_s3(
                        self.s3,
                        self.bucket,
                        prefix=self.cfg.checkpoints_prefix,
                        remote_run_id=active_ckpt_id,
                    )

            def eval_batch(
                cfgs: Sequence[ResearchConfiguration],
                stage_tag: str,
                record_trials: bool = True,
                use_flat: bool = True,
            ) -> List[SearchCandidateResult]:
                nonlocal newly_evaluated_stage_ab
                if not cfgs:
                    return []

                out_summaries: Dict[str, Dict[str, Any]] = {}
                pending_cfgs: List[ResearchConfiguration] = []
                pending_exp_ids: Dict[str, str] = {}
                seen_pending: Set[str] = set()
                progress.set_substep(stage_tag, total=len(cfgs), completed=0)

                for cfg in cfgs:
                    key = (cfg.config_id, stage_tag)
                    if key in dev_cache:
                        dm = dev_cache[key]["dev_metrics"]
                        sc_val = float(dm.get("score", -99.0))
                        out_summaries[cfg.config_id] = {
                            "score": sc_val,
                            "net_pnl": float(dm.get("net_pnl", 0.0)),
                            "trades": int(dm.get("trades", 0)),
                        }
                        if record_trials:
                            tracker.record_trial(cfg.config_id, sc_val)
                        progress.record_candidate(cfg.config_id, sc_val, increment=True)
                        continue

                    exp_id = ledger.register_experiment(cfg, stage=stage_tag)
                    if cfg.config_id not in seen_pending:
                        ledger.mark_running(exp_id)
                        pending_cfgs.append(cfg)
                        pending_exp_ids[cfg.config_id] = exp_id
                        seen_pending.add(cfg.config_id)

                if pending_cfgs:
                    chunk_sz = max(1, int(self.cfg.sub_batch_size))
                    total_pending = len(pending_cfgs)
                    for b_start in range(0, total_pending, chunk_sz):
                        sub_cfgs = pending_cfgs[b_start : b_start + chunk_sz]
                        self._log(
                            f"      Evaluating batch stage={stage_tag} "
                            f"sub-batch {b_start + 1}-{b_start + len(sub_cfgs)}/{total_pending} "
                            f"({len(out_summaries)} already cached)..."
                        )
                        reports = run_configurations_parallel(
                            sub_cfgs,
                            dev_windows,
                            precomputed_panels=dev_panels,
                            max_workers=replay_workers,
                            initial_equity_usd=(self.cfg.initial_equity_usd if use_flat else self.cfg.small_seed_equity_usd),
                            flat_benchmark_stake_usd=(self.cfg.flat_benchmark_stake_usd if use_flat else None),
                            base_stake_usd=self.cfg.base_stake_usd,
                            sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                            allow_partial_fills=self.cfg.allow_partial_fills,
                            slim_reports=True,
                            val_start_ws=val_start_ws,
                            progress_callback=lambda cid, rep: progress.record_candidate(
                                cid, _score_report(rep)[0], increment=True
                            ),
                        )
                        for cfg in sub_cfgs:
                            rep = reports[cfg.config_id]
                            score, val_pnl = _score_report(rep)
                            dm = {
                                "score": round(score, 4),
                                "net_pnl": rep.net_pnl_usd,
                                "val_pnl": round(val_pnl, 4),
                                "max_dd": rep.max_drawdown_usd,
                                "trades": rep.total_trades,
                                "wr": rep.win_rate_pct,
                            }
                            ledger.record_completion(
                                pending_exp_ids[cfg.config_id],
                                dev_metrics=dm,
                                validation_status="DEV_ONLY",
                                force_flush=True,
                            )
                            dev_cache[(cfg.config_id, stage_tag)] = {
                                "config_id": cfg.config_id,
                                "model_id": cfg.model.model_id,
                                "rule_ids": [r.rule_id for r in cfg.rules],
                                "compounding_ids": [c.compounding_id for c in cfg.compounding],
                                "stage": stage_tag,
                                "dev_metrics": dm,
                            }
                            out_summaries[cfg.config_id] = {
                                "score": score,
                                "net_pnl": rep.net_pnl_usd,
                                "trades": rep.total_trades,
                            }
                            newly_evaluated_stage_ab += 1
                            if record_trials:
                                tracker.record_trial(cfg.config_id, score)
                        del reports
                        _sync_ckpt()
                        trim_process_heap()

                return [
                    SearchCandidateResult(
                        config=c,
                        score=float(out_summaries[c.config_id]["score"]),
                        net_pnl_usd=float(out_summaries[c.config_id]["net_pnl"]),
                        trades=int(out_summaries[c.config_id]["trades"]),
                        stage=stage_tag,
                    )
                    for c in cfgs
                ]

            # Step 4: Stage A (15 Active Models + Single-Rule Screen) & Curated 6-Rule Stage B1/B2/B3
            progress.set_stage("[4/6] Stage A/B Discovery", total=0, unit="configs", substep="A_MODEL", reset_best=True)
            self._log(f"[4/6] Running Stage A (15 active models + A_RULE screen) & Deep Stage B (top_k={self.cfg.top_k_models}, B={self.cfg.beam_width}, max_k={self.cfg.max_rule_depth}, steps={self.cfg.expansion_steps})...")
            stage_a = generate_stage_a_candidates(anchor_models=("M01_B0", "M13_BnLead", "M23_KalmanBasisLead"), active_only=True)
            model_results = sorted(eval_batch(stage_a["models_solo"], "A_MODEL"), key=lambda x: x.score, reverse=True)
            top_anchors = [r.config.model.model_id for r in model_results[: self.cfg.top_k_models]]
            self._log(
                f"      Top {len(top_anchors)} anchors: "
                + ", ".join(f"{r.config.model.model_id}({r.score:.2f}, {r.trades}t)" for r in model_results[: self.cfg.top_k_models])
            )

            # Screen all rules individually once atop top anchor to form a curated rule pool (saving >50% B2/B3 beam fan-out)
            rule_anchor = top_anchors[0] if top_anchors else "M09_088_094"
            all_rule_ids = [r.rule_id for r in list_rules()]
            pinned_core_rules = (
                "R07_TwapLead",
                "R22_ZScoreOverextCap",
                "R41_SlippageBufferGate",
                "R46_TrailingProbStop",
                "R53_TightChopGuard",
                "R54_PersistedBidStop",
            )
            rule_screen_cfgs = [
                compose_configuration(rule_anchor, [rid], ["C01_Flat1"])
                for rid in all_rule_ids
                if validate_configuration(rule_anchor, [rid], ["C01_Flat1"]).is_valid
            ]
            rule_screen_results = sorted(eval_batch(rule_screen_cfgs, "A_RULE"), key=lambda x: x.score, reverse=True)
            r_limit = max(1, int(self.cfg.b1_rule_limit))
            curated_pool: List[str] = [rid for rid in pinned_core_rules if rid in all_rule_ids]
            for res in rule_screen_results:
                rid = res.config.rules[0].rule_id
                if rid not in curated_pool:
                    curated_pool.append(rid)
                if len(curated_pool) >= r_limit:
                    break
            for rid in all_rule_ids:
                if rid not in curated_pool:
                    curated_pool.append(rid)
                if len(curated_pool) >= r_limit:
                    break
            rule_pool = curated_pool[:r_limit]
            self._log(f"      Curated {len(rule_pool)}-rule pool (anchor={rule_anchor}): {rule_pool}")

            is_fast_weekend = self.cfg.mode == "weekend_incremental"
            p_limit = max(1, int(self.cfg.b1_pair_limit))
            b_steps = max(1, int(self.cfg.expansion_steps))
            b3_gens = max(1, int(self.cfg.b3_max_generations))
            rank_idx = {rid: idx for idx, rid in enumerate(rule_pool)}

            survivors_signal_sets: List[Tuple[str, List[str], float]] = []
            seen_signal_keys: Set[Tuple[str, Tuple[str, ...]]] = set()

            for mid in top_anchors:
                all_pairs = generate_stage_b1_pairs(mid, rule_pool, ["C01_Flat1"])
                all_pairs.sort(key=lambda c: sum(rank_idx.get(r.rule_id, 999) for r in c.rules))
                pairs = all_pairs[:p_limit]
                b1_eval = eval_batch(pairs, "B1_PAIR")

                # Include any additional restored B1_PAIR scores for `mid` from S3 checkpoint
                restored_b1: Dict[str, SearchCandidateResult] = {r.config.config_id: r for r in b1_eval}
                for (cid, stg), entry in dev_cache.items():
                    if stg == "B1_PAIR" and entry["model_id"] == mid and cid not in restored_b1:
                        try:
                            rcfg = compose_configuration(mid, entry["rule_ids"], entry["compounding_ids"])
                            dm = entry["dev_metrics"]
                            restored_b1[cid] = SearchCandidateResult(
                                config=rcfg,
                                score=float(dm.get("score", -99.0)),
                                net_pnl_usd=float(dm.get("net_pnl", 0.0)),
                                trades=int(dm.get("trades", 0)),
                                stage="B1_PAIR",
                            )
                        except Exception:
                            continue

                b1_sorted = sorted(restored_b1.values(), key=lambda x: x.score, reverse=True)
                seeds = [[r.rule_id for r in b.config.rules] for b in b1_sorted[: max(1, self.cfg.seeds_per_anchor)]]
                if not seeds:
                    seeds = [["R07_TwapLead", "R11_SprdDepth"]]

                self._log(
                    f"      Stage B2/B3 for {mid} (seeds={len(seeds)}, beam_width={self.cfg.beam_width}, "
                    f"max_k={self.cfg.max_rule_depth}, steps={b_steps})..."
                )
                beam = beam_search_stage_b2(
                    mid,
                    seeds,
                    rule_pool,
                    ["C01_Flat1"],
                    lambda c: eval_batch([c], "B2_BEAM", record_trials=False)[0],
                    beam_width=self.cfg.beam_width,
                    expansion_steps=b_steps,
                    tracker=tracker,
                    batch_evaluator_fn=lambda cfgs: eval_batch(cfgs, "B2_BEAM", record_trials=False),
                    max_rules=self.cfg.max_rule_depth,
                )
                seed_b3 = [r.rule_id for r in beam[0].config.rules] if beam else seeds[0]
                best_b3 = greedy_and_evolutionary_stage_b3(
                    mid,
                    seed_b3,
                    rule_pool,
                    ["C01_Flat1"],
                    lambda c: eval_batch([c], "B3_GREEDY_LOO", record_trials=False)[0],
                    max_generations=b3_gens,
                    enable_evolution_mutations=self.cfg.b3_mutations,
                    tracker=tracker,
                    batch_evaluator_fn=lambda cfgs: eval_batch(cfgs, "B3_GREEDY_LOO", record_trials=False),
                    max_rules=self.cfg.max_rule_depth,
                )
                r_list = [r.rule_id for r in best_b3.config.rules]
                sig_key = (mid, tuple(r_list))
                if sig_key not in seen_signal_keys:
                    seen_signal_keys.add(sig_key)
                    survivors_signal_sets.append((mid, r_list, best_b3.score))
                    self._log(f"      Anchor {mid} survivor: rules={r_list} (score={best_b3.score:.2f}, trades={best_b3.trades})")

                shortlist_file = ledger.ledger_dir / "stage_b_shortlist.json"
                shortlist_file.write_text(
                    json.dumps(
                        {"run_id": self.cfg.export_run_id, "n_trials": tracker.n_trials, "signal_sets": survivors_signal_sets},
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                _sync_ckpt()
                trim_process_heap()

            # Weekly incumbent auto-inclusion: add EC2 paper, paper1, paper2 (raw + best 4 rules)
            if is_fast_weekend and self.cfg.include_incumbents:
                from polybot.research.pipeline.incumbent_benchmark import (
                    EC2_INCUMBENT_SPECS,
                    discover_incumbent_enhancements,
                )

                self._log("[4/6] Auto-including EC2 incumbents (paper, paper1, paper2 raw & +4 rules) for weekly funnel...")
                inc_enh = discover_incumbent_enhancements(
                    batch_evaluator_fn=lambda cfgs, stg: eval_batch(cfgs, stg, record_trials=False, use_flat=False),
                    rule_pool=rule_pool,
                    incumbents=EC2_INCUMBENT_SPECS,
                    beam_width=min(self.cfg.beam_width, 4),
                    max_rules=4,
                    expansion_steps=min(b_steps, 2),
                    b3_max_generations=1,
                    b3_mutations=min(self.cfg.b3_mutations, 3),
                    tracker=tracker,
                    log_fn=self._log,
                )
                for enh in inc_enh:
                    for mid_i, rids_i, sc_i in (
                        (enh.raw_config.model.model_id, [r.rule_id for r in enh.raw_config.rules], enh.raw_dev_score),
                        (enh.enhanced_config.model.model_id, list(enh.enhanced_rules), enh.enhanced_dev_score),
                    ):
                        sk = (mid_i, tuple(rids_i))
                        if sk not in seen_signal_keys:
                            seen_signal_keys.add(sk)
                            survivors_signal_sets.append((mid_i, rids_i, sc_i))

            # Forced baseline benchmarks (always evaluated head-to-head in Stage 5 OOS & Committee Funnel)
            forced_keys: Set[Tuple[str, Tuple[str, ...]]] = set()
            if self.cfg.force_include_specs:
                force_cfgs: List[ResearchConfiguration] = []
                for f_mid, f_rules in self.cfg.force_include_specs:
                    if not validate_configuration(f_mid, f_rules, ["C01_Flat1"]).is_valid:
                        continue
                    f_cfg = compose_configuration(f_mid, f_rules, ["C01_Flat1"])
                    f_rids = [r.rule_id for r in f_cfg.rules]
                    f_key = (f_cfg.model.model_id, tuple(f_rids))
                    forced_keys.add(f_key)
                    if f_key not in seen_signal_keys:
                        force_cfgs.append(f_cfg)
                if force_cfgs:
                    self._log(
                        "[4/6] Evaluating forced head-to-head baseline specs: "
                        + ", ".join(c.config_id for c in force_cfgs)
                    )
                    for fres in eval_batch(force_cfgs, "FORCE_BASE", record_trials=False):
                        f_rids = [r.rule_id for r in fres.config.rules]
                        f_key = (fres.config.model.model_id, tuple(f_rids))
                        if f_key not in seen_signal_keys:
                            seen_signal_keys.add(f_key)
                            survivors_signal_sets.append((fres.config.model.model_id, f_rids, fres.score))
                    _sync_ckpt()

            # Step 5: Phase-Separated Stage C/D (Dev pass -> Free dev_panels + malloc_trim -> OOS pass + stitch -> 10k MC)
            forced_list = [s for s in survivors_signal_sets if (s[0], tuple(s[1])) in forced_keys]
            discovered_list = [
                s for s in sorted(survivors_signal_sets, key=lambda x: x[2], reverse=True)
                if (s[0], tuple(s[1])) not in forced_keys
            ]
            selected_sets = (forced_list + discovered_list)[:25]
            top_signal_sets = [
                (item[0], item[1])
                for item in sorted(selected_sets, key=lambda x: x[2], reverse=True)
            ]
            cd_configs = generate_stage_cd_configs(top_signal_sets)
            flat_cfgs = [compose_configuration(mid, rids, ["C01_Flat1"]) for mid, rids in top_signal_sets]
            total_5_cfgs = len(flat_cfgs) + 2 * len(cd_configs)
            progress.set_stage(
                "[5/6] Stage C/D + OOS Precompute + 10k MC",
                total=total_5_cfgs,
                unit="configs",
                substep="Dev Capture",
                reset_best=True,
            )
            self._log(
                f"[5/6] Phase 5A (Dev state capture): evaluating {len(cd_configs)} Stage C/D configs across Dev ({len(dev_windows)}w)..."
            )

            dev_flat = run_configurations_parallel(
                flat_cfgs,
                dev_windows,
                precomputed_panels=dev_panels,
                max_workers=replay_workers,
                initial_equity_usd=self.cfg.initial_equity_usd,
                flat_benchmark_stake_usd=self.cfg.flat_benchmark_stake_usd,
                allow_partial_fills=self.cfg.allow_partial_fills,
                capture_resume_states=True,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )
            flat_resume = {cid: rep.resume_state for cid, rep in dev_flat.items() if rep.resume_state is not None}
            del dev_flat

            dev_20 = run_configurations_parallel(
                cd_configs,
                dev_windows,
                precomputed_panels=dev_panels,
                max_workers=replay_workers,
                initial_equity_usd=self.cfg.initial_equity_usd,
                base_stake_usd=self.cfg.base_stake_usd,
                sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                allow_partial_fills=self.cfg.allow_partial_fills,
                capture_resume_states=True,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )
            resume_20 = {cid: rep.resume_state for cid, rep in dev_20.items() if rep.resume_state is not None}
            del dev_20

            dev_10 = run_configurations_parallel(
                cd_configs,
                dev_windows,
                precomputed_panels=dev_panels,
                max_workers=replay_workers,
                initial_equity_usd=self.cfg.small_seed_equity_usd,
                base_stake_usd=self.cfg.base_stake_usd,
                sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                allow_partial_fills=self.cfg.allow_partial_fills,
                capture_resume_states=True,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )
            resume_10 = {cid: rep.resume_state for cid, rep in dev_10.items() if rep.resume_state is not None}
            del dev_10

            # Release dev_panels + worker globals & trim OS heap BEFORE precomputing OOS panels!
            del dev_panels
            clear_worker_panels()
            trim_process_heap()

            self._log(
                f"[5/6] Dev panels released & heap trimmed; precomputing OOS panels ({len(split.oos_windows)}w + {warmup_tail_n}w warmup)..."
            )
            oos_eligible = [
                pw
                for pw in split.oos_windows
                if pw.columns and pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
            ]
            tail_warm = list(dev_windows[-warmup_tail_n:]) if warmup_tail_n > 0 else []
            progress.set_substep("OOS Precompute", total=len(tail_warm) + len(oos_eligible), completed=0, unit="windows")
            oos_with_tail = precompute_window_feature_panels(
                tail_warm + oos_eligible,
                default_stake_usd=2.0,
                max_workers=pre_workers,
                warmup_windows=self.cfg.warmup_windows,
                progress_callback=lambda done, tot: progress.update(completed=done, total=tot),
            )
            oos_panel_map = {p.manifest.window_start: p for p in oos_with_tail}
            oos_panels = tuple(oos_panel_map[pw.manifest.window_start] for pw in oos_eligible if pw.manifest.window_start in oos_panel_map)
            del oos_with_tail, oos_panel_map, tail_warm
            cleared_all = strip_raw_ticks(all_windows)
            trim_process_heap()

            progress.set_substep("OOS Replay", total=total_5_cfgs, completed=0, unit="configs")
            self._log(
                f"[5/6] Phase 5B (OOS stitch + {self.cfg.n_mc_simulations}-path MC): "
                f"oos_panels={len(oos_panels)}w (stripped remaining raw ticks={cleared_all}, replay_workers={replay_workers})..."
            )

            flat_reports = run_configurations_parallel(
                flat_cfgs,
                split.oos_windows,
                precomputed_panels=oos_panels,
                max_workers=replay_workers,
                initial_equity_usd=self.cfg.initial_equity_usd,
                flat_benchmark_stake_usd=self.cfg.flat_benchmark_stake_usd,
                allow_partial_fills=self.cfg.allow_partial_fills,
                resume_states=flat_resume,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )
            flat_benchmarks = {
                cid: {
                    "net_pnl_usd": rep.net_pnl_usd,
                    "roi_pct": rep.roi_pct,
                    "trades": rep.total_trades,
                    "win_rate_pct": rep.win_rate_pct,
                    "max_drawdown_usd": rep.max_drawdown_usd,
                }
                for cid, rep in flat_reports.items()
            }
            del flat_resume, flat_reports

            full_reports_20 = run_configurations_parallel(
                cd_configs,
                split.oos_windows,
                precomputed_panels=oos_panels,
                max_workers=replay_workers,
                initial_equity_usd=self.cfg.initial_equity_usd,
                base_stake_usd=self.cfg.base_stake_usd,
                sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                allow_partial_fills=self.cfg.allow_partial_fills,
                resume_states=resume_20,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )
            del resume_20
            trim_process_heap()

            full_reports_10 = run_configurations_parallel(
                cd_configs,
                split.oos_windows,
                precomputed_panels=oos_panels,
                max_workers=replay_workers,
                initial_equity_usd=self.cfg.small_seed_equity_usd,
                base_stake_usd=self.cfg.base_stake_usd,
                sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                allow_partial_fills=self.cfg.allow_partial_fills,
                resume_states=resume_10,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )
            del resume_10, oos_panels
            clear_worker_panels()
            trim_process_heap()

            committee_candidates: List[CommitteeCandidate] = []
            mc_rows: List[Dict[str, Any]] = []
            curve_rows: List[Dict[str, Any]] = []

            total_mc_paths = len(cd_configs) * int(self.cfg.n_mc_simulations)
            progress.set_substep("10k MC + OOS Gate", total=total_mc_paths, completed=0, unit="paths")

            for idx, cfg in enumerate(cd_configs, start=1):
                rep20 = full_reports_20[cfg.config_id]
                rep10 = full_reports_10[cfg.config_id]
                oos_rep: OOSValidationReport = evaluate_oos_validation(
                    cfg,
                    split=split,
                    initial_equity_usd=self.cfg.initial_equity_usd,
                    n_trials=tracker.n_trials + idx,
                    allow_partial_fills=self.cfg.allow_partial_fills,
                    min_days_for_final_tier=self.cfg.min_days_for_final_tier,
                    full_report=rep20,
                )
                mc_base_done = (idx - 1) * int(self.cfg.n_mc_simulations)
                mc_rep = run_monte_carlo_stress(
                    cfg.config_id,
                    rep20.trades,
                    n_simulations=self.cfg.n_mc_simulations,
                    backend=self.cfg.mc_backend,
                    sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                    base_stake_usd=self.cfg.base_stake_usd,
                    progress_callback=lambda chunk_done, _n_sim, base=mc_base_done: progress.update(completed=base + chunk_done),
                )
                progress.record_candidate(cfg.config_id, oos_rep.oos_metrics.net_pnl_usd, increment=False)

                val_status = "VERIFIED" if (oos_rep.passed and mc_rep.mc_gate_passed) else "FAILED_GATE"
                final_status = "COMPLETED" if val_status == "VERIFIED" else "REJECTED_GATE"

                exp_id = ledger.register_experiment(cfg, stage="CD_FINAL")
                ledger.mark_running(exp_id)
                ledger.record_completion(
                    exp_id,
                    dev_metrics={
                        **dataclasses.asdict(oos_rep.dev_metrics),
                        "seed_10_final_equity_usd": rep10.final_equity_usd,
                        "seed_10_net_pnl_usd": rep10.net_pnl_usd,
                    },
                    oos_metrics=dataclasses.asdict(oos_rep.oos_metrics),
                    mc_metrics={
                        "backend_used": mc_rep.backend_used,
                        "baseline_20": dataclasses.asdict(mc_rep.baseline_20),
                        "baseline_10": dataclasses.asdict(mc_rep.baseline_10),
                        "mc_gate_passed": mc_rep.mc_gate_passed,
                    },
                    validation_status=val_status,
                    final_status=final_status,
                    force_flush=True,
                )
                committee_candidates.append(CommitteeCandidate(config=cfg, oos=oos_rep, mc=mc_rep))
                mc_rows.append(
                    {
                        "config_id": cfg.config_id,
                        "backend_used": mc_rep.backend_used,
                        "mc_gate_passed": mc_rep.mc_gate_passed,
                        "seed20_median_usd": mc_rep.baseline_20.median_terminal_equity_usd,
                        "seed20_p05_usd": mc_rep.baseline_20.p05_terminal_equity_usd,
                        "seed20_p95_dd_pct": mc_rep.baseline_20.p95_max_drawdown_pct,
                        "seed20_ruin_pct": mc_rep.baseline_20.ruin_prob_pct,
                        "seed10_median_usd": mc_rep.baseline_10.median_terminal_equity_usd,
                        "seed10_p05_usd": mc_rep.baseline_10.p05_terminal_equity_usd,
                        "seed10_ruin_pct": mc_rep.baseline_10.ruin_prob_pct,
                        "stress_cost_p05_20": mc_rep.stress_cost_shock_20.p05_terminal_equity_usd,
                        "stress_cold_p05_20": mc_rep.stress_cold_streak_20.p05_terminal_equity_usd,
                        "stress_wr_p05_20": mc_rep.stress_wr_haircut_20.p05_terminal_equity_usd,
                    }
                )
                for step_idx, eq_val in enumerate(rep20.equity_curve):
                    curve_rows.append(
                        {
                            "config_id": cfg.config_id,
                            "step": step_idx,
                            "equity_20_usd": eq_val,
                        }
                    )

                if idx % 20 == 0:
                    self._log(f"      Stage C/D progress: {idx}/{len(cd_configs)} (MC backend={mc_rep.backend_used})")
                    _sync_ckpt()

            _sync_ckpt()
            del full_reports_20, full_reports_10
            trim_process_heap()

            # Step 6: Top 10 -> Top 5 -> Top 3 -> Top 1 Committee Funnel & S3 Run Bundle Export
            progress.set_stage("[6/6] Committee Funnel + S3 Export", total=2, unit="steps", reset_best=False)
            self._log(f"[6/6] Running Top 10 -> 5 -> 3 -> 1 Committee Funnel ({len(committee_candidates)} candidates)...")
            outcome = run_committee_funnel(committee_candidates)
            progress.update(
                completed=1,
                best_config_id=(outcome.winner.config_id if outcome.winner else None),
                best_score=(outcome.winner.total_score if outcome.winner else None),
            )
            export_root = Path(self.cfg.export_root or (Path(self.cfg.working_dir) / "exports"))
            experiments_all = ledger.fetch_all_records(all_runs=True)

            export_summary = export_run_bundle(
                output_dir=export_root,
                run_id=self.cfg.export_run_id,
                dataset_manifest=manifest,
                outcome=outcome,
                experiments=experiments_all,
                mc_rows=mc_rows,
                curve_rows=curve_rows,
                git_commit_sha=self.cfg.git_commit_sha,
                extra_meta={
                    "pipeline_mode": self.cfg.mode,
                    "checkpoint_run_id": self.cfg.checkpoint_run_id,
                    "total_trials": tracker.n_trials,
                    "new_etl_windows": new_etl_windows,
                    "flat_benchmarks": flat_benchmarks,
                    "log_interval_sec": self.cfg.log_interval_sec,
                },
                s3_client=self.s3,
                bucket=self.bucket if self.s3 is not None else None,
                research_prefix=self.cfg.runs_prefix,
            )
            progress.update(completed=2)
            self._log(
                f"[6/6] Done! Verdict={outcome.decision_status} | "
                f"Winner={outcome.winner.config_id if outcome.winner else 'NONE'} | "
                f"Artifacts={export_summary['artifact_count']} | Uploaded={len(export_summary['uploaded_keys'])}"
            )
            return UnifiedPipelineResult(
                mode=self.cfg.mode,
                checkpoint_run_id=self.cfg.checkpoint_run_id,
                export_run_id=self.cfg.export_run_id,
                dataset_manifest_sha256=manifest_sha,
                total_windows=len(all_windows),
                dev_windows=len(dev_windows),
                oos_windows=len(split.oos_windows),
                restored_cached_count=restored_cached_count,
                newly_evaluated_stage_ab=newly_evaluated_stage_ab,
                signal_sets=survivors_signal_sets,
                stage_cd_count=len(cd_configs),
                committee_outcome=outcome,
                export_summary=export_summary,
                new_etl_windows=new_etl_windows,
                flat_benchmarks=flat_benchmarks,
            )
        finally:
            progress.stop()
            if ledger is not None:
                ledger.close()


def run_unified_pipeline(
    config: UnifiedPipelineConfig,
    s3_client: Optional[Any] = None,
    bucket: Optional[str] = None,
) -> UnifiedPipelineResult:
    """Convenience functional entry point for `UnifiedResearchPipeline`."""
    return UnifiedResearchPipeline(config=config, s3_client=s3_client, bucket=bucket).run()
