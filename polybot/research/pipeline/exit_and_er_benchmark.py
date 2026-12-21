"""
Live & Paper Fleet Exit + Long-Term Kaufman `ER_120s` Benchmark (`exit_and_er_benchmark.py`).

Reuses Notebook 05's incremental S3 Parquet sync, phase-separated low-RAM panel lifecycle,
`45s` console heartbeat (`PipelineProgressTracker`), `$10/$20` + `$1` sub-`$10` floor simulator,
`10,000`-path chunked Monte Carlo stress testing, and S3 bundle export to answer:
1. Track 1 — Exit Rule Shootout across Live (`M08`) and all 3 Paper models (`M05+R31`, `M10+R5x`,
   `M10+R01+R04`) plus `M09+R07` across 12 `Hold / BidStop / SpotAdv / R46` variations.
2. Track 2 — Long-Term `KAUFMAN_ER_120S` Chop-Guard Audit (`0.00..0.35`) + `R01`/`R07` combos
   across full 16+ day `Dev + Held-Out OOS` + 4 rolling chronological sub-periods.
3. Track 3 — Final Compounded Live Promotion Comparison & S3 Export (`exit_er_ablation_table.csv`
   and `er_block_stability.csv` downloadable via `scripts/fetch_kaggle_results.py --light`).
"""
from __future__ import annotations

import csv
import dataclasses
import datetime
import io
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from polybot.research.checkpoint import ExperimentLedger, export_run_bundle
from polybot.research.checkpoint.exporter import _format_validation_report_md
from polybot.research.composer import ResearchConfiguration, compose_configuration
from polybot.research.engine import (
    SimPosition,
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
from polybot.research.pipeline.unified_runner import _copy_prior_cache
from polybot.research.validation import (
    CommitteeCandidate,
    CommitteeOutcome,
    OOSValidationReport,
    evaluate_oos_validation,
    run_committee_funnel,
    run_monte_carlo_stress,
    split_chronological,
)


@dataclass(frozen=True)
class FleetSignalTemplate:
    slot_key: str
    label: str
    model_id: str
    base_rules: Tuple[str, ...]
    compounding_ids: Tuple[str, ...]


FLEET_TEMPLATES: Tuple[FleetSignalTemplate, ...] = (
    FleetSignalTemplate(
        slot_key="Live_M08",
        label="Live · M08 (220-285s, 0.87-0.95, C11+C08)",
        model_id="M08_087_095",
        base_rules=(),
        compounding_ids=("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"),
    ),
    FleetSignalTemplate(
        slot_key="Paper_M05",
        label="Paper · M05+R31 (180-245s, 0.85-0.96, C11+C08)",
        model_id="M05_180_245",
        base_rules=("R31_OFIAlignment",),
        compounding_ids=("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"),
    ),
    FleetSignalTemplate(
        slot_key="Paper1_M10R5x",
        label="Paper1 · M10+R5x (220-245s, 0.87-0.95, C07+C10)",
        model_id="M10_Z16",
        base_rules=("R01_End245", "R04_Floor087", "R48_ConfidenceTierMultiplier", "R50_RollingWinRateThrottle"),
        compounding_ids=("C07_InverseRiskBudget", "C10_DailyRiskCapOverlay"),
    ),
    FleetSignalTemplate(
        slot_key="Paper2_M10",
        label="Paper2 · M10+R01+R04 (220-245s, 0.87-0.95, C11+C10)",
        model_id="M10_Z16",
        base_rules=("R01_End245", "R04_Floor087"),
        compounding_ids=("C11_RegimeFilteredKelly", "C10_DailyRiskCapOverlay"),
    ),
    FleetSignalTemplate(
        slot_key="Ctrl_M09R07",
        label="Ctrl · M09+R07 (220-285s, 0.88-0.94, C04+C08)",
        model_id="M09_088_094",
        base_rules=("R07_TwapLead",),
        compounding_ids=("C04_Vault", "C08_EquityEMAOverlay"),
    ),
)


@dataclass(frozen=True)
class ExitVariantSpec:
    tag: str
    rule_ids: Tuple[str, ...]
    overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)


EXIT_VARIANTS: Tuple[ExitVariantSpec, ...] = (
    ExitVariantSpec("Hold", (), {}),
    ExitVariantSpec("Bid30_2s", ("R54_PersistedBidStop",), {"R54": {"max_bid": 0.30, "min_bid": 0.05, "persist_sec": 2.0, "require_adverse_spot": False}}),
    ExitVariantSpec("Bid45_2s", ("R54_PersistedBidStop",), {"R54": {"max_bid": 0.45, "min_bid": 0.05, "persist_sec": 2.0, "require_adverse_spot": False}}),
    ExitVariantSpec("Bid50_2s", ("R54_PersistedBidStop",), {"R54": {"max_bid": 0.50, "min_bid": 0.05, "persist_sec": 2.0, "require_adverse_spot": False}}),
    ExitVariantSpec("Bid55_2s", ("R54_PersistedBidStop",), {"R54": {"max_bid": 0.55, "min_bid": 0.05, "persist_sec": 2.0, "require_adverse_spot": False}}),
    ExitVariantSpec("SpotAdv45_15s", ("R54_PersistedBidStop",), {"R54": {"max_bid": 0.45, "min_bid": 0.05, "persist_sec": 1.5, "require_adverse_spot": True}}),
    ExitVariantSpec("SpotAdv50_15s", ("R54_PersistedBidStop",), {"R54": {"max_bid": 0.50, "min_bid": 0.05, "persist_sec": 1.5, "require_adverse_spot": True}}),
    ExitVariantSpec("SpotAdv55_15s", ("R54_PersistedBidStop",), {"R54": {"max_bid": 0.55, "min_bid": 0.05, "persist_sec": 1.5, "require_adverse_spot": True}}),
    ExitVariantSpec("R46_Pure_0s", ("R46_TrailingProbStop",), {"R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": None, "persist_sec": 0.0}}),
    ExitVariantSpec("R46_P50_15s", ("R46_TrailingProbStop",), {"R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": 0.50, "persist_sec": 1.5}}),
    ExitVariantSpec("R46_P55_15s", ("R46_TrailingProbStop",), {"R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": 0.55, "persist_sec": 1.5}}),
    ExitVariantSpec("R46_P55_20s", ("R46_TrailingProbStop",), {"R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": 0.55, "persist_sec": 2.0}}),
)

ER_SWEEP_THRESHOLDS: Tuple[float, ...] = (0.00, 0.12, 0.15, 0.18, 0.20, 0.25, 0.35)


@dataclass
class BenchmarkEntry:
    config: ResearchConfiguration
    track: str  # "EXIT_SHOOTOUT" | "ER_AUDIT"
    slot_key: str
    exit_tag: str
    er_threshold: float
    extra_label: str = ""


def build_exit_and_er_suite(
    exit_variants: Sequence[ExitVariantSpec] = EXIT_VARIANTS,
    er_thresholds: Sequence[float] = ER_SWEEP_THRESHOLDS,
) -> List[BenchmarkEntry]:
    """Assemble the complete deterministic Track 1 + Track 2 configuration suite."""
    entries: List[BenchmarkEntry] = []
    seen_ids: set[str] = set()

    def _add(
        model_id: str,
        rules: Sequence[str],
        comp: Sequence[str],
        overrides: Dict[str, Dict[str, Any]],
        suffix: str,
        track: str,
        slot_key: str,
        exit_tag: str,
        er_val: float,
        extra_label: str = "",
    ) -> None:
        cfg = compose_configuration(
            model_id=model_id,
            rule_ids=tuple(rules),
            compounding_ids=tuple(comp),
            rule_param_overrides=overrides,
            config_id_suffix=suffix,
        )
        if cfg.config_id in seen_ids:
            return
        seen_ids.add(cfg.config_id)
        entries.append(
            BenchmarkEntry(
                config=cfg,
                track=track,
                slot_key=slot_key,
                exit_tag=exit_tag,
                er_threshold=er_val,
                extra_label=extra_label,
            )
        )

    # Track 1: Fleet Exit Shootout (5 models x 12 exit rules)
    for tmpl in FLEET_TEMPLATES:
        for ex in exit_variants:
            rules = tuple(tmpl.base_rules) + tuple(ex.rule_ids)
            suffix = f"{tmpl.slot_key}_{ex.tag}"
            _add(
                tmpl.model_id,
                rules,
                tmpl.compounding_ids,
                ex.overrides,
                suffix,
                track="EXIT_SHOOTOUT",
                slot_key=tmpl.slot_key,
                exit_tag=ex.tag,
                er_val=0.0,
            )

    # Track 2: Long-Term Kaufman ER_120s Audit
    spot50 = next((e for e in exit_variants if e.tag == "SpotAdv50_15s"), exit_variants[0])
    bid30 = next((e for e in exit_variants if e.tag == "Bid30_2s"), exit_variants[0])
    r46_50 = next((e for e in exit_variants if e.tag == "R46_P50_15s"), exit_variants[0])

    # 2A. M08 across ER thresholds with SpotAdv50_15s
    m08_tmpl = FLEET_TEMPLATES[0]
    for er_v in er_thresholds:
        er_rules = ("R18_KamaEfficiency",) if er_v > 0.0 else ()
        ovr = dict(spot50.overrides)
        if er_v > 0.0:
            ovr["R18"] = {"lookback_sec": 120, "min_efficiency_ratio": float(er_v)}
        er_tag = f"ER{int(round(er_v * 100)):02d}"
        _add(
            m08_tmpl.model_id,
            er_rules + tuple(spot50.rule_ids),
            m08_tmpl.compounding_ids,
            ovr,
            f"M08_{er_tag}_SpotAdv50",
            track="ER_AUDIT",
            slot_key="Live_M08",
            exit_tag=spot50.tag,
            er_val=float(er_v),
            extra_label=er_tag,
        )

    # 2B. Cross-check ER=0.15 & 0.20 on M08 with Bid30 & R46_P50 + M08+R01+R07 combos
    for exit_spec in (bid30, r46_50):
        for er_v in (0.15, 0.20):
            ovr = dict(exit_spec.overrides)
            ovr["R18"] = {"lookback_sec": 120, "min_efficiency_ratio": float(er_v)}
            er_tag = f"ER{int(round(er_v * 100)):02d}"
            _add(
                m08_tmpl.model_id,
                ("R18_KamaEfficiency",) + tuple(exit_spec.rule_ids),
                m08_tmpl.compounding_ids,
                ovr,
                f"M08_{er_tag}_{exit_spec.tag}",
                track="ER_AUDIT",
                slot_key="Live_M08",
                exit_tag=exit_spec.tag,
                er_val=float(er_v),
                extra_label=er_tag,
            )

    for combo_tag, extra_r in (
        ("M08_R01", ("R01_End245",)),
        ("M08_R07", ("R07_TwapLead",)),
        ("M08_R01_R07", ("R01_End245", "R07_TwapLead")),
    ):
        for er_v in (0.00, 0.15, 0.20):
            er_rules = ("R18_KamaEfficiency",) if er_v > 0.0 else ()
            ovr = dict(spot50.overrides)
            if er_v > 0.0:
                ovr["R18"] = {"lookback_sec": 120, "min_efficiency_ratio": float(er_v)}
            er_tag = f"ER{int(round(er_v * 100)):02d}"
            _add(
                m08_tmpl.model_id,
                extra_r + er_rules + tuple(spot50.rule_ids),
                m08_tmpl.compounding_ids,
                ovr,
                f"{combo_tag}_{er_tag}_SpotAdv50",
                track="ER_AUDIT",
                slot_key=combo_tag,
                exit_tag=spot50.tag,
                er_val=float(er_v),
                extra_label=f"{combo_tag}+{er_tag}",
            )

    # 2C. Check ER=0.15 & 0.20 on Paper (M05+R31) and Paper1 (M10+R5x)
    for tmpl in (FLEET_TEMPLATES[1], FLEET_TEMPLATES[2]):
        for er_v in (0.15, 0.20):
            ovr = dict(spot50.overrides)
            ovr["R18"] = {"lookback_sec": 120, "min_efficiency_ratio": float(er_v)}
            er_tag = f"ER{int(round(er_v * 100)):02d}"
            _add(
                tmpl.model_id,
                tuple(tmpl.base_rules) + ("R18_KamaEfficiency",) + tuple(spot50.rule_ids),
                tmpl.compounding_ids,
                ovr,
                f"{tmpl.slot_key}_{er_tag}_SpotAdv50",
                track="ER_AUDIT",
                slot_key=tmpl.slot_key,
                exit_tag=spot50.tag,
                er_val=float(er_v),
                extra_label=er_tag,
            )

    return entries


def _compute_trade_diagnostics(
    trades: Sequence[SimPosition],
    winner_map: Dict[int, str],
) -> Dict[str, Any]:
    """Compute TS/FA/HL counts, Profit Factor, AvgWin, AvgLoss directly from settled SimPositions."""
    ts = fa = hl = wins = losses = 0
    gp = gl = 0.0
    for tr in trades:
        won_at_settle = tr.side == winner_map.get(tr.window_start, "")
        if tr.status == "CLOSED_EARLY":
            if won_at_settle:
                fa += 1
            else:
                ts += 1
        else:
            if not won_at_settle:
                hl += 1
        if tr.pnl_usd > 0:
            wins += 1
            gp += float(tr.pnl_usd)
        else:
            losses += 1
            gl += abs(float(tr.pnl_usd))
    pf = (gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
    avg_w = (gp / wins) if wins > 0 else 0.0
    avg_l = (-gl / losses) if losses > 0 else 0.0
    return {
        "true_saves": ts,
        "false_alarms": fa,
        "hold_losses": hl,
        "profit_factor": round(pf, 3),
        "avg_win_usd": round(avg_w, 4),
        "avg_loss_usd": round(avg_l, 4),
    }


def _compute_block_stability(
    trades: Sequence[SimPosition],
    ordered_windows: Sequence[int],
    n_blocks: int = 4,
) -> List[Dict[str, Any]]:
    """Evaluate chronological block stability (splitting full window span into `n_blocks` contiguous quarters)."""
    if not ordered_windows:
        return []
    n_w = len(ordered_windows)
    blk_size = max(1, math.ceil(n_w / max(1, n_blocks)))
    rows: List[Dict[str, Any]] = []
    for b_idx in range(n_blocks):
        lo = b_idx * blk_size
        hi = min(n_w, (b_idx + 1) * blk_size)
        if lo >= n_w:
            break
        ws_set = set(ordered_windows[lo:hi])
        b_trades = [t for t in trades if t.window_start in ws_set]
        wins = sum(1 for t in b_trades if t.pnl_usd > 0)
        losses = len(b_trades) - wins
        gp = sum(t.pnl_usd for t in b_trades if t.pnl_usd > 0)
        gl = sum(abs(t.pnl_usd) for t in b_trades if t.pnl_usd <= 0)
        net = gp - gl
        pf = (gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
        rows.append(
            {
                "block_index": b_idx + 1,
                "block_windows": len(ws_set),
                "start_ws": ordered_windows[lo],
                "end_ws": ordered_windows[hi - 1],
                "trades": len(b_trades),
                "wins": wins,
                "losses": losses,
                "win_rate_pct": round((wins / len(b_trades) * 100.0) if b_trades else 0.0, 2),
                "net_pnl_usd": round(net, 4),
                "profit_factor": round(pf, 3),
            }
        )
    return rows


@dataclass
class ExitERBenchmarkConfig:
    mode: str = "weekend_incremental"  # "weekend_incremental" | "parquet_only"
    run_id: str = "kaggle_exit_er_benchmark"
    cache_dir: Optional[Path] = None
    working_dir: Path = Path("/kaggle/working")
    working_cache_dir: Optional[Path] = None
    export_root: Optional[Path] = None
    git_commit_sha: str = "unknown"

    precompute_workers: int = 4
    replay_workers: int = 1
    warmup_windows: int = 20
    sub_batch_size: int = 12
    train_ratio: float = 0.45
    val_ratio: float = 0.25

    initial_equity_usd: float = 20.0
    small_seed_equity_usd: float = 10.0
    base_stake_usd: float = 1.0
    sub_initial_base_bet: bool = True
    flat_benchmark_stake_usd: float = 1.0
    allow_partial_fills: bool = False
    min_days_for_final_tier: float = 14.0

    n_mc_simulations: int = 10_000
    mc_backend: str = "auto"
    n_stability_blocks: int = 4
    top_oos_shortlist: int = 16

    sample_interval_ms: int = 250
    etl_batch_size: int = 100
    target_s3_window_count: Optional[int] = None
    log_interval_sec: float = 5.0
    console_log_interval_sec: float = 45.0
    raw_prefix: str = "raw/"
    checkpoints_prefix: str = "research/checkpoints"
    runs_prefix: str = "research/runs"


@dataclass
class ExitERBenchmarkResult:
    run_id: str
    dataset_manifest_sha256: str
    total_windows: int
    new_etl_windows: int
    dev_windows: int
    oos_windows: int
    dev_evaluated_count: int
    oos_evaluated_count: int
    ablation_rows: List[Dict[str, Any]]
    er_stability_rows: List[Dict[str, Any]]
    committee_outcome: CommitteeOutcome
    export_summary: Dict[str, Any]


class ExitERBenchmarkRunner:
    """Runs Track 1-3 Fleet Exit & Kaufman ER_120s benchmark with 45s heartbeats and low-RAM phasing."""

    def __init__(
        self,
        config: ExitERBenchmarkConfig,
        s3_client: Optional[Any] = None,
        bucket: Optional[str] = None,
    ):
        self.cfg = config
        if self.cfg.mode not in ("weekend_incremental", "parquet_only"):
            raise ValueError(f"Unsupported benchmark mode: {self.cfg.mode!r}")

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

    def _prepare_dataset(self, progress: PipelineProgressTracker) -> Tuple[Path, Dict[str, Any], List[Any], int]:
        progress.set_stage("[1/6] S3 ETL", total=0, unit="windows", reset_best=True)
        new_etl_windows = 0

        if self.cfg.mode == "weekend_incremental":
            target_cache = Path(self.cfg.working_cache_dir or (Path(self.cfg.working_dir) / "parquet_cache"))
            if self.cfg.cache_dir is not None and (Path(self.cfg.cache_dir) / "dataset_manifest.json").exists():
                self._log(f"[1/6] Copying prior Parquet cache {self.cfg.cache_dir} -> {target_cache}")
                _copy_prior_cache(Path(self.cfg.cache_dir), target_cache)
            if self.s3 is not None and self.bucket:
                self._log(f"[1/6] Checking S3 s3://{self.bucket}/{self.cfg.raw_prefix} for newly recorded windows...")
                archives = list_raw_archives(self.s3, self.bucket, prefix=self.cfg.raw_prefix)
                if self.cfg.target_s3_window_count is not None and int(self.cfg.target_s3_window_count) > 0:
                    archives = archives[: int(self.cfg.target_s3_window_count)]
                if archives:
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
                        progress_callback=lambda done, tot, fn: progress.update(completed=done, total=tot, substep=fn or "s3"),
                    )
                    new_etl_windows = etl_res.windows_processed
                    self._log(
                        f"      ETL complete: new_windows={etl_res.windows_processed}, "
                        f"quarantined={etl_res.windows_quarantined}, new_shards={etl_res.shards_written}"
                    )
            active_cache = target_cache
        else:
            if self.cfg.cache_dir is None:
                raise ValueError("cache_dir is required when mode='parquet_only'")
            active_cache = Path(self.cfg.cache_dir)
            progress.update(completed=1, total=1, substep="parquet_cache")

        manifest, all_windows = load_windows_from_parquet_cache(active_cache)
        return active_cache, manifest, all_windows, new_etl_windows

    def _run_chunked_dev(
        self,
        configs: Sequence[ResearchConfiguration],
        dev_windows: Sequence[Any],
        dev_panels: Sequence[PrecomputedWindowPanel],
        progress: PipelineProgressTracker,
        substep: str,
        initial_equity_usd: float,
        base_stake_usd: float,
        sub_initial_base_bet: bool,
        flat_benchmark_stake_usd: Optional[float] = None,
        capture_resume_states: bool = False,
    ) -> Dict[str, SimulationReport]:
        out: Dict[str, SimulationReport] = {}
        chunk_sz = max(1, int(self.cfg.sub_batch_size))
        total = len(configs)
        progress.set_substep(substep, total=total, completed=0, unit="configs")

        for start in range(0, total, chunk_sz):
            batch = configs[start : start + chunk_sz]
            reps = run_configurations_parallel(
                batch,
                dev_windows,
                precomputed_panels=dev_panels,
                max_workers=self.cfg.replay_workers,
                initial_equity_usd=initial_equity_usd,
                base_stake_usd=base_stake_usd,
                sub_initial_base_bet=sub_initial_base_bet,
                flat_benchmark_stake_usd=flat_benchmark_stake_usd,
                allow_partial_fills=self.cfg.allow_partial_fills,
                slim_reports=not capture_resume_states,
                capture_resume_states=capture_resume_states,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )
            out.update(reps)
            trim_process_heap()
        return out

    def run(
        self,
        entries: Optional[Sequence[BenchmarkEntry]] = None,
    ) -> ExitERBenchmarkResult:
        working_dir = Path(self.cfg.working_dir)
        working_dir.mkdir(parents=True, exist_ok=True)
        suite = list(entries) if entries is not None else build_exit_and_er_suite()

        progress = PipelineProgressTracker(
            interval_sec=self.cfg.log_interval_sec,
            console_interval_sec=self.cfg.console_log_interval_sec,
            log_file=working_dir / "live_progress.log",
        )
        progress.start()
        try:
            active_cache, manifest, all_windows, new_etl_windows = self._prepare_dataset(progress)
            sha256 = str(manifest.get("dataset_manifest_sha256", ""))
            has_disk_cache = (active_cache / "dataset_manifest.json").exists()

            progress.set_stage("[2/6] Chronological Split", total=1, unit="split", reset_best=True)
            split = split_chronological(all_windows, train_ratio=self.cfg.train_ratio, val_ratio=self.cfg.val_ratio)
            dev_windows = list(split.train_windows) + list(split.val_windows)
            oos_windows = list(split.oos_windows)
            ordered_all_ws = [w.manifest.window_start for w in (dev_windows + oos_windows) if w.manifest.winner in ("Up", "Down")]
            winner_map = {w.manifest.window_start: str(w.manifest.winner) for w in (dev_windows + oos_windows) if w.manifest.winner in ("Up", "Down")}
            if has_disk_cache:
                # Free OOS raw arrays during Stage 3-4 so Dev Precompute + Replay stay low-RAM (~10 GB)
                strip_raw_ticks(oos_windows)
                trim_process_heap()
            progress.update(completed=1, total=1, substep="done")
            self._log(f"[2/6] Dataset Split: total={len(all_windows)}w -> Dev={len(dev_windows)}w, OOS={len(oos_windows)}w")

            # Stage 3: Precompute Dev panels ONLY
            progress.set_stage("[3/6] Dev Precompute", total=len(dev_windows), unit="windows", reset_best=True)
            dev_panels = precompute_window_feature_panels(
                dev_windows,
                default_stake_usd=2.0,
                max_workers=self.cfg.precompute_workers,
                warmup_windows=self.cfg.warmup_windows,
                progress_callback=lambda done, tot: progress.update(completed=done, total=tot),
            )
            strip_raw_ticks(dev_windows)
            trim_process_heap()

            # Stage 4: Evaluate ALL Track 1 + Track 2 configurations on Dev ($10 seed, capturing resume_10)
            progress.set_stage("[4/6] Dev Fleet Exit + ER Sweep", total=len(suite), unit="configs", reset_best=True)
            all_cfgs = [e.config for e in suite]
            dev_comp_reports = self._run_chunked_dev(
                all_cfgs,
                dev_windows,
                dev_panels,
                progress,
                substep="Dev Exit+ER ($10)",
                initial_equity_usd=self.cfg.small_seed_equity_usd,
                base_stake_usd=self.cfg.base_stake_usd,
                sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                capture_resume_states=True,
            )

            # Shortlist top exit candidates + ALL ER audit configs for full OOS stitch + 10k MC
            by_cid = {e.config.config_id: e for e in suite}
            shortlist_ids: set[str] = set()
            for e in suite:
                if e.track == "ER_AUDIT" or e.exit_tag in ("Hold", "Bid30_2s", "SpotAdv50_15s", "R46_Pure_0s", "R46_P50_15s"):
                    shortlist_ids.add(e.config.config_id)
            ranked_dev = sorted(
                dev_comp_reports.values(),
                key=lambda r: (r.net_pnl_usd / max(1.0, r.max_drawdown_usd), r.net_pnl_usd),
                reverse=True,
            )
            for rep in ranked_dev[: max(1, int(self.cfg.top_oos_shortlist))]:
                shortlist_ids.add(rep.config_id)
            shortlist_entries = [e for e in suite if e.config.config_id in shortlist_ids]
            shortlist_cfgs = [e.config for e in shortlist_entries]

            resume_10 = {
                cid: rep.resume_state
                for cid, rep in dev_comp_reports.items()
                if cid in shortlist_ids and rep.resume_state is not None
            }
            for rep in dev_comp_reports.values():
                rep.resume_state = None

            self._log(
                f"[4/6] Shortlisted {len(shortlist_cfgs)}/{len(suite)} configs for full OOS stitch, "
                f"$1 flat benchmark, 4-block ER stability & {self.cfg.n_mc_simulations}-path MC."
            )

            # Stage 5A: Capture resume states at end of Dev for $1 flat & $20 seed ($10 already captured in Stage 4)
            progress.set_stage("[5/6] OOS + 10k MC + ER Stability", total=len(shortlist_cfgs) * 2, unit="configs", reset_best=True)
            flat_dev = self._run_chunked_dev(
                shortlist_cfgs,
                dev_windows,
                dev_panels,
                progress,
                substep="Dev $1 Flat Resume",
                initial_equity_usd=self.cfg.initial_equity_usd,
                base_stake_usd=self.cfg.flat_benchmark_stake_usd,
                sub_initial_base_bet=False,
                flat_benchmark_stake_usd=self.cfg.flat_benchmark_stake_usd,
                capture_resume_states=True,
            )
            flat_resume = {cid: rep.resume_state for cid, rep in flat_dev.items() if rep.resume_state is not None}
            del flat_dev

            dev_20 = self._run_chunked_dev(
                shortlist_cfgs,
                dev_windows,
                dev_panels,
                progress,
                substep="Dev $20 Resume",
                initial_equity_usd=self.cfg.initial_equity_usd,
                base_stake_usd=self.cfg.base_stake_usd,
                sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                capture_resume_states=True,
            )
            resume_20 = {cid: rep.resume_state for cid, rep in dev_20.items() if rep.resume_state is not None}
            del dev_20, dev_panels
            clear_worker_panels()
            trim_process_heap()

            # Stage 5B: Precompute OOS panels cleanly (reloading fresh OOS columns from disk if stripped earlier)
            tail_n = min(len(dev_windows), int(self.cfg.warmup_windows))
            tail_ws = [pw.manifest.window_start for pw in dev_windows[-tail_n:]] if tail_n > 0 else []
            oos_elig_ws = [
                pw.manifest.window_start
                for pw in oos_windows
                if pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
            ]
            if has_disk_cache:
                _, disk_windows = load_windows_from_parquet_cache(active_cache)
                by_ws = {pw.manifest.window_start: pw for pw in disk_windows}
                tail_warm = [by_ws[ws] for ws in tail_ws if ws in by_ws and by_ws[ws].columns]
                oos_eligible = [by_ws[ws] for ws in oos_elig_ws if ws in by_ws and by_ws[ws].columns]
                del disk_windows, by_ws
            else:
                tail_warm = [pw for pw in dev_windows[-tail_n:] if pw.columns] if tail_n > 0 else []
                oos_eligible = [
                    pw for pw in oos_windows
                    if pw.columns and pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
                ]

            progress.set_substep("OOS Precompute", total=len(tail_warm) + len(oos_eligible), completed=0, unit="windows")
            oos_with_tail = precompute_window_feature_panels(
                tail_warm + oos_eligible,
                default_stake_usd=2.0,
                max_workers=self.cfg.precompute_workers,
                warmup_windows=self.cfg.warmup_windows,
                progress_callback=lambda done, tot: progress.update(completed=done, total=tot),
            )
            oos_panel_map = {p.manifest.window_start: p for p in oos_with_tail}
            oos_panels = tuple(oos_panel_map[pw.manifest.window_start] for pw in oos_eligible if pw.manifest.window_start in oos_panel_map)
            strip_raw_ticks(tail_warm + oos_eligible)
            del oos_with_tail, oos_panel_map, tail_warm, oos_eligible
            strip_raw_ticks(all_windows)
            trim_process_heap()

            progress.set_substep("OOS Replay ($1/$10/$20)", total=len(shortlist_cfgs) * 3, completed=0, unit="configs")
            flat_full = run_configurations_parallel(
                shortlist_cfgs,
                oos_windows,
                precomputed_panels=oos_panels,
                max_workers=self.cfg.replay_workers,
                initial_equity_usd=self.cfg.initial_equity_usd,
                flat_benchmark_stake_usd=self.cfg.flat_benchmark_stake_usd,
                allow_partial_fills=self.cfg.allow_partial_fills,
                resume_states=flat_resume,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )
            del flat_resume
            trim_process_heap()

            full_20 = run_configurations_parallel(
                shortlist_cfgs,
                oos_windows,
                precomputed_panels=oos_panels,
                max_workers=self.cfg.replay_workers,
                initial_equity_usd=self.cfg.initial_equity_usd,
                base_stake_usd=self.cfg.base_stake_usd,
                sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                allow_partial_fills=self.cfg.allow_partial_fills,
                resume_states=resume_20,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )
            del resume_20
            trim_process_heap()

            full_10 = run_configurations_parallel(
                shortlist_cfgs,
                oos_windows,
                precomputed_panels=oos_panels,
                max_workers=self.cfg.replay_workers,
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

            # Stage 5C: OOS Validation, 10k MC, TS/FA/HL diagnostics & 4-Block ER Stability
            ckpt_dir = working_dir / "checkpoints" / self.cfg.run_id
            ledger = ExperimentLedger(
                ckpt_dir,
                run_id=self.cfg.run_id,
                dataset_manifest_sha256=sha256,
                git_commit_sha=self.cfg.git_commit_sha,
            )
            committee_candidates: List[CommitteeCandidate] = []
            mc_rows: List[Dict[str, Any]] = []
            ablation_rows: List[Dict[str, Any]] = []
            er_stability_rows: List[Dict[str, Any]] = []

            total_mc_paths = len(shortlist_cfgs) * int(self.cfg.n_mc_simulations)
            progress.set_substep("10k MC + Block Stability", total=total_mc_paths, completed=0, unit="paths")

            for idx, entry in enumerate(shortlist_entries, start=1):
                cfg = entry.config
                cid = cfg.config_id
                rep20 = full_20[cid]
                rep10 = full_10[cid]
                rep_flat = flat_full[cid]
                rep_dev10 = dev_comp_reports[cid]

                oos_rep: OOSValidationReport = evaluate_oos_validation(
                    cfg,
                    split=split,
                    initial_equity_usd=self.cfg.initial_equity_usd,
                    n_trials=len(suite),
                    allow_partial_fills=self.cfg.allow_partial_fills,
                    min_days_for_final_tier=self.cfg.min_days_for_final_tier,
                    full_report=rep20,
                )
                mc_base_done = (idx - 1) * int(self.cfg.n_mc_simulations)
                mc_rep = run_monte_carlo_stress(
                    cid,
                    rep20.trades,
                    n_simulations=self.cfg.n_mc_simulations,
                    backend=self.cfg.mc_backend,
                    sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                    base_stake_usd=self.cfg.base_stake_usd,
                    progress_callback=lambda chunk_done, _n_sim, base=mc_base_done: progress.update(completed=base + chunk_done),
                )
                committee_candidates.append(CommitteeCandidate(config=cfg, oos=oos_rep, mc=mc_rep))

                exp_id = ledger.register_experiment(cfg, stage="EXIT_ER_FINAL")
                ledger.mark_running(exp_id)
                ledger.record_completion(
                    exp_id,
                    dev_metrics={
                        **dataclasses.asdict(oos_rep.dev_metrics),
                        "seed_10_dev_net_usd": rep_dev10.net_pnl_usd,
                        "seed_10_full_net_usd": rep10.net_pnl_usd,
                        "seed_10_final_equity_usd": rep10.final_equity_usd,
                    },
                    oos_metrics=dataclasses.asdict(oos_rep.oos_metrics),
                    mc_metrics={
                        "backend_used": mc_rep.backend_used,
                        "baseline_20": dataclasses.asdict(mc_rep.baseline_20),
                        "baseline_10": dataclasses.asdict(mc_rep.baseline_10),
                        "mc_gate_passed": mc_rep.mc_gate_passed,
                    },
                    validation_status="VERIFIED" if (oos_rep.passed and mc_rep.mc_gate_passed) else "FAILED_GATE",
                    final_status="COMPLETED" if (oos_rep.passed and mc_rep.mc_gate_passed) else "REJECTED_GATE",
                    force_flush=True,
                )

                diag_flat = _compute_trade_diagnostics(rep_flat.trades, winner_map)
                ablation_rows.append(
                    {
                        "config_id": cid,
                        "track": entry.track,
                        "slot_key": entry.slot_key,
                        "model_id": cfg.model.model_id,
                        "exit_tag": entry.exit_tag,
                        "er_threshold": entry.er_threshold,
                        "compounding": "+".join(c.short_code for c in cfg.compounding),
                        "dev10_net_usd": round(rep_dev10.net_pnl_usd, 2),
                        "dev10_trades": rep_dev10.total_trades,
                        "dev10_wr_pct": rep_dev10.win_rate_pct,
                        "dev10_dd_pct": rep_dev10.max_drawdown_pct,
                        "oos_net_usd": oos_rep.oos_metrics.net_pnl_usd,
                        "oos_trades": oos_rep.oos_metrics.trades,
                        "oos_wr_pct": oos_rep.oos_metrics.win_rate_pct,
                        "oos_pf": oos_rep.oos_metrics.profit_factor,
                        "oos_green_days": oos_rep.oos_metrics.green_days,
                        "oos_red_days": oos_rep.oos_metrics.red_days,
                        "full_flat1_trades": rep_flat.total_trades,
                        "full_flat1_wr_pct": rep_flat.win_rate_pct,
                        "full_flat1_net_usd": rep_flat.net_pnl_usd,
                        "full_flat1_pf": diag_flat["profit_factor"],
                        "full_flat1_dd_usd": rep_flat.max_drawdown_usd,
                        "full_flat1_ts": diag_flat["true_saves"],
                        "full_flat1_fa": diag_flat["false_alarms"],
                        "full_flat1_hl": diag_flat["hold_losses"],
                        "full_flat1_avg_w": diag_flat["avg_win_usd"],
                        "full_flat1_avg_l": diag_flat["avg_loss_usd"],
                        "full_10_final_eq": rep10.final_equity_usd,
                        "full_10_net_usd": rep10.net_pnl_usd,
                        "mc10_median_usd": mc_rep.baseline_10.median_terminal_equity_usd,
                        "mc10_p05_usd": mc_rep.baseline_10.p05_terminal_equity_usd,
                        "mc10_p95_dd_pct": mc_rep.baseline_10.p95_max_drawdown_pct,
                        "mc10_ruin_pct": mc_rep.baseline_10.ruin_prob_pct,
                        "mc20_median_usd": mc_rep.baseline_20.median_terminal_equity_usd,
                        "mc20_p95_dd_pct": mc_rep.baseline_20.p95_max_drawdown_pct,
                        "gate_passed": bool(oos_rep.passed and mc_rep.mc_gate_passed),
                    }
                )
                mc_rows.append(
                    {
                        "config_id": cid,
                        "backend_used": mc_rep.backend_used,
                        "mc_gate_passed": mc_rep.mc_gate_passed,
                        "seed10_median_usd": mc_rep.baseline_10.median_terminal_equity_usd,
                        "seed10_p05_usd": mc_rep.baseline_10.p05_terminal_equity_usd,
                        "seed10_p95_dd_pct": mc_rep.baseline_10.p95_max_drawdown_pct,
                        "seed10_ruin_pct": mc_rep.baseline_10.ruin_prob_pct,
                        "seed20_median_usd": mc_rep.baseline_20.median_terminal_equity_usd,
                        "seed20_p05_usd": mc_rep.baseline_20.p05_terminal_equity_usd,
                        "seed20_p95_dd_pct": mc_rep.baseline_20.p95_max_drawdown_pct,
                        "seed20_ruin_pct": mc_rep.baseline_20.ruin_prob_pct,
                    }
                )

                if entry.track == "ER_AUDIT":
                    for blk in _compute_block_stability(rep_flat.trades, ordered_all_ws, n_blocks=self.cfg.n_stability_blocks):
                        er_stability_rows.append(
                            {
                                "config_id": cid,
                                "slot_key": entry.slot_key,
                                "exit_tag": entry.exit_tag,
                                "er_threshold": entry.er_threshold,
                                **blk,
                            }
                        )

            # Stage 6: Committee Funnel + Export CSVs & Bundle
            progress.set_stage("[6/6] Committee & Export", total=1, unit="bundle", reset_best=False)
            outcome = run_committee_funnel(committee_candidates)
            score_by_cid = {r.config_id: r.total_score for r in (outcome.top_10 + outcome.eliminated)}
            for row in ablation_rows:
                row["committee_score"] = round(float(score_by_cid.get(row["config_id"], 0.0)), 2)
            ablation_rows.sort(key=lambda r: (r["committee_score"], r["full_flat1_net_usd"]), reverse=True)

            ablation_csv = _rows_to_csv_text(ablation_rows)
            er_blk_csv = _rows_to_csv_text(er_stability_rows)

            export_root = Path(self.cfg.export_root or (working_dir / "exports"))
            experiments_all = ledger.fetch_all_records(all_runs=True)
            export_summary = export_run_bundle(
                output_dir=export_root,
                run_id=self.cfg.run_id,
                dataset_manifest=manifest,
                outcome=outcome,
                experiments=experiments_all,
                mc_rows=mc_rows,
                git_commit_sha=self.cfg.git_commit_sha,
                s3_client=self.s3,
                bucket=self.bucket,
                research_prefix=self.cfg.runs_prefix,
                extra_text_files={
                    "exit_er_ablation_table.csv": ablation_csv,
                    "er_block_stability.csv": er_blk_csv,
                    "validation_report.md": _format_validation_report_md(outcome, self.cfg.run_id),
                },
            )
            ledger.close()
            progress.update(completed=1, total=1, substep="done")

            return ExitERBenchmarkResult(
                run_id=self.cfg.run_id,
                dataset_manifest_sha256=sha256,
                total_windows=len(all_windows),
                new_etl_windows=new_etl_windows,
                dev_windows=len(dev_windows),
                oos_windows=len(oos_windows),
                dev_evaluated_count=len(dev_comp_reports),
                oos_evaluated_count=len(shortlist_entries),
                ablation_rows=ablation_rows,
                er_stability_rows=er_stability_rows,
                committee_outcome=outcome,
                export_summary=export_summary,
            )
        finally:
            progress.stop()


def _rows_to_csv_text(rows: Sequence[Dict[str, Any]]) -> str:
    if not rows:
        return ""
    buf = io.StringIO()
    fields = list(rows[0].keys())
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return buf.getvalue()
