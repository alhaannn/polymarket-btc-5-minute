"""
6-Model Head-to-Head Tournament: Deployed EC2 Incumbents (`paper`, `paper1`, `paper2`)
raw & `+4`-rule enhanced vs. Cached `M09` Challengers (`kaggle_run_phase2_final`).

Strict small-account bankroll contract:
- Starts at `$10.00` initial equity
- Bets `$1.00` base stake and CONTINUES taking `$1.00` base bets whenever equity < `$10.00`
  (as long as equity >= `$1.00`)
- Scales via compounding (`C04_Vault`, `C04+C10`, `C04+C08`, `C02_Smooth10`, etc.) when equity >= `$10.00`
"""
from __future__ import annotations

import csv
import dataclasses
import datetime
import io
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from polybot.research.checkpoint import ExperimentLedger, export_run_bundle
from polybot.research.checkpoint.exporter import _format_validation_report_md
from polybot.research.compatibility import validate_configuration
from polybot.research.composer import ResearchConfiguration, compose_configuration
from polybot.research.engine import (
    SimPosition,
    SimulationReport,
    clear_worker_panels,
    run_configurations_parallel,
    trim_process_heap,
)
from polybot.research.features import PrecomputedWindowPanel, precompute_window_feature_panels, strip_raw_ticks
from polybot.research.ingestion import load_windows_from_parquet_cache, resolve_s3_config, create_s3_client
from polybot.research.rules import list_rules
from polybot.research.search import (
    ExperimentTrialTracker,
    SearchCandidateResult,
    beam_search_stage_b2,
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


@dataclass(frozen=True)
class IncumbentSpec:
    """Faithful specification of one production EC2 paper bot extracted from `.env.paper*` + `polybot/strategy.py`."""

    slot_name: str  # "paper" | "paper1" | "paper2"
    variant_code: str  # "CFG_0934" | "CFG_0932" | "CFG_0935"
    label: str
    model_id: str
    baseline_rules: Tuple[str, ...]
    deployed_compounding: str
    params_summary: Dict[str, Any] = field(default_factory=dict)


# Extracted faithfully from EC2 `.env.paper`, `.env.paper1`, `.env.paper2`, `polybot/strategy.py`,
# and `polybot/capital/manager.py` (no credentials or API keys included):
# - Shared EdgeStrategy signal core (`M13_BnLead`):
#     ENTRY_START_SEC=220.0, ENTRY_END_SEC=285.0, PRICE_MIN=0.85, PRICE_MAX=0.96,
#     MIN_EDGE=0.025, Z_MIN=1.2, PREFER_BINANCE_SPOT=true, USE_TWAP_MODEL=true,
#     PLATT_A=0.8727, PLATT_B=0.0, EARLY_EXIT=false, LATENCY_MS=400,
#     SPREAD_MAX=0.05, VOL_SPIKE_RATIO_MAX=2.5, USE_5M_CRYPTO_FEE=true.
# - Shared baseline entry rule (`R07_TwapLead`):
#     REQUIRE_TWAP_LEAD=true (blocks entries when 60s Chainlink TWAP disagrees with direction).
# - Bot-specific sizing differences:
#     paper  (CFG_0934): SIZING_MODE=vault_10   -> C04_Vault (10% active, $5 milestone Vault sweep)
#     paper1 (CFG_0932): SIZING_MODE=smooth_10  -> C02_Smooth10 (10% smoothed equity, $1 floor)
#     paper2 (CFG_0935): SIZING_MODE=vol_adapt  -> C05_VolAdapt (EWMA vol-regime adapted sizing)
EC2_INCUMBENT_SPECS: Tuple[IncumbentSpec, ...] = (
    IncumbentSpec(
        slot_name="paper",
        variant_code="CFG_0934",
        label="EC2 paper (CFG_0934 · M13+R7 · C04 Vault)",
        model_id="M13_BnLead",
        baseline_rules=("R07_TwapLead",),
        deployed_compounding="C04_Vault",
        params_summary={
            "entry_window": "220-285s",
            "price_band": "0.85-0.96",
            "min_edge": 0.025,
            "z_min": 1.2,
            "prefer_binance_spot": True,
            "platt_a": 0.8727,
            "early_exit": False,
            "latency_ms": 400,
            "sizing_mode": "vault_10",
            "vault_milestone_usd": 5.0,
        },
    ),
    IncumbentSpec(
        slot_name="paper1",
        variant_code="CFG_0932",
        label="EC2 paper1 (CFG_0932 · M13+R7 · C02 Smooth10)",
        model_id="M13_BnLead",
        baseline_rules=("R07_TwapLead",),
        deployed_compounding="C02_Smooth10",
        params_summary={
            "entry_window": "220-285s",
            "price_band": "0.85-0.96",
            "min_edge": 0.025,
            "z_min": 1.2,
            "prefer_binance_spot": True,
            "platt_a": 0.8727,
            "early_exit": False,
            "latency_ms": 400,
            "sizing_mode": "smooth_10",
        },
    ),
    IncumbentSpec(
        slot_name="paper2",
        variant_code="CFG_0935",
        label="EC2 paper2 (CFG_0935 · M13+R7 · C05 VolAdapt)",
        model_id="M13_BnLead",
        baseline_rules=("R07_TwapLead",),
        deployed_compounding="C05_VolAdapt",
        params_summary={
            "entry_window": "220-285s",
            "price_band": "0.85-0.96",
            "min_edge": 0.025,
            "z_min": 1.2,
            "prefer_binance_spot": True,
            "platt_a": 0.8727,
            "early_exit": False,
            "latency_ms": 400,
            "sizing_mode": "vol_adapt",
        },
    ),
)

# Top 3 cached challengers from `kaggle_run_phase2_final` (rule discovery skipped cleanly)
CACHED_CHALLENGER_TRIPLES: Tuple[Tuple[str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    ("M09_088_094", ("R07_TwapLead", "R46_TrailingProbStop"), ("C04_Vault", "C10_DailyRiskCapOverlay")),
    ("M09_088_094", ("R07_TwapLead", "R46_TrailingProbStop"), ("C04_Vault",)),
    ("M09_088_094", ("R07_TwapLead", "R46_TrailingProbStop"), ("C04_Vault", "C08_EquityEMAOverlay")),
)

TOURNAMENT_COMPOUNDING_MODES: Tuple[Tuple[str, ...], ...] = (
    ("C01_Flat1",),
    ("C04_Vault",),
    ("C04_Vault", "C10_DailyRiskCapOverlay"),
    ("C04_Vault", "C08_EquityEMAOverlay"),
    ("C02_Smooth10",),
)

UPGRADE_AUDIT_RULE_SETS: Tuple[Tuple[str, ...], ...] = (
    ("R07_TwapLead", "R46_TrailingProbStop"),
    ("R07_TwapLead", "R46_TrailingProbStop", "R51_SpotCrossHardStop"),
    ("R07_TwapLead", "R46_TrailingProbStop", "R53_TightChopGuard"),
    ("R07_TwapLead", "R46_TrailingProbStop", "R51_SpotCrossHardStop", "R53_TightChopGuard"),
    ("R07_TwapLead", "R51_SpotCrossHardStop", "R53_TightChopGuard"),
    ("R07_TwapLead", "R14_Maker", "R46_TrailingProbStop", "R51_SpotCrossHardStop"),
    ("R07_TwapLead", "R14_Maker", "R46_TrailingProbStop", "R51_SpotCrossHardStop", "R53_TightChopGuard"),
)

UPGRADE_COMPOUNDING_MODES: Tuple[Tuple[str, ...], ...] = (
    ("C01_Flat1",),
    ("C04_Vault",),
    ("C04_Vault", "C10_DailyRiskCapOverlay"),
    ("C02_Smooth10",),
    ("C03_EdgeKelly",),
    ("C11_RegimeFilteredKelly",),
)


@dataclass
class IncumbentEnhancementResult:
    slot_name: str
    variant_code: str
    raw_config: ResearchConfiguration
    raw_dev_score: float
    raw_dev_pnl: float
    enhanced_config: ResearchConfiguration
    enhanced_rules: Tuple[str, ...]
    enhanced_dev_score: float
    enhanced_dev_pnl: float


@dataclass
class IncumbentBenchmarkConfig:
    run_id: str = "upgrade_audit_w1"
    challenger_run_id: str = "kaggle_run_phase2_final"
    cache_dir: Optional[Path] = None
    working_dir: Path = Path("/kaggle/working")
    checkpoint_dir: Optional[Path] = None
    export_root: Optional[Path] = None
    git_commit_sha: str = "unknown"

    max_workers: Optional[int] = None
    precompute_workers: int = 4
    replay_workers: int = 2
    warmup_windows: int = 20
    train_ratio: float = 0.45
    val_ratio: float = 0.25

    beam_width: int = 5
    max_incumbent_rules: int = 4
    expansion_steps: int = 2
    sub_batch_size: int = 12
    rule_pool_limit: int = 60
    b3_max_generations: int = 2
    b3_mutations: int = 4

    initial_equity_usd: float = 10.0
    base_stake_usd: float = 1.0
    sub_initial_base_bet: bool = True
    include_upgrade_audit: bool = True
    n_mc_simulations: int = 10_000
    mc_backend: str = "auto"
    allow_partial_fills: bool = False
    min_days_for_final_tier: float = 14.0
    checkpoints_prefix: str = "research/checkpoints"
    runs_prefix: str = "research/runs"


@dataclass
class IncumbentBenchmarkResult:
    run_id: str
    challenger_run_id: str
    dataset_manifest_sha256: str
    total_windows: int
    dev_windows: int
    oos_windows: int
    enhancements: List[IncumbentEnhancementResult]
    challenger_configs: List[ResearchConfiguration]
    committee_outcome: CommitteeOutcome
    head_to_head_rows: List[Dict[str, Any]]
    export_summary: Dict[str, Any]


def _pf_from_pnls(pnls: Sequence[float]) -> float:
    gp = sum(p for p in pnls if p > 0)
    gl = abs(sum(p for p in pnls if p < 0))
    if gl > 1e-9:
        return round(gp / gl, 3)
    return 99.0 if gp > 0 else 0.0


def _avg_trade_roi(trades: Sequence[SimPosition]) -> float:
    rois = [t.pnl_usd / t.cost_usd for t in trades if t.cost_usd > 1e-9]
    if not rois:
        return 0.0
    return sum(rois) / len(rois)


def compute_candidate_overfit_audit(
    config: ResearchConfiguration,
    dev_trades: Sequence[SimPosition],
    oos_trades: Sequence[SimPosition],
    dev_profit_factor: float,
    oos_profit_factor: float,
    total_days_span: float,
    min_days_for_final_tier: float = 14.0,
    er_chop_threshold: float = 0.30,
    maker_haircut_ratio: float = 0.50,
) -> Dict[str, Any]:
    """
    Compute out-of-sample decay ratios, chop/trend regime profit factors,
    conservative 50% maker winning-fill haircut metrics, and explicit overfit flags.
    """
    if dev_profit_factor > 1e-9:
        pf_retention = oos_profit_factor / dev_profit_factor
    else:
        pf_retention = 1.0 if (oos_profit_factor > 0 and oos_profit_factor >= dev_profit_factor) else 0.0

    dev_roi = _avg_trade_roi(dev_trades)
    oos_roi = _avg_trade_roi(oos_trades)
    if dev_roi > 1e-9:
        roi_retention = oos_roi / dev_roi
    else:
        roi_retention = 0.0

    chop_pnls = [t.pnl_usd for t in oos_trades if float(getattr(t, "entry_er_120s", 0.50)) < er_chop_threshold]
    trend_pnls = [t.pnl_usd for t in oos_trades if float(getattr(t, "entry_er_120s", 0.50)) >= er_chop_threshold]
    oos_chop_pf = _pf_from_pnls(chop_pnls)
    oos_trend_pf = _pf_from_pnls(trend_pnls)

    is_maker = any(r.rule_id == "R14_Maker" for r in config.rules) or any(
        t.order_type == "maker" or t.fill_caveat == "MAKER_QUEUE_ESTIMATED"
        for t in (*dev_trades, *oos_trades)
    )
    maker_haircut_pnl: Optional[float] = None
    maker_haircut_pf: Optional[float] = None
    if is_maker:
        adj_pnls = [
            (t.pnl_usd * maker_haircut_ratio) if (t.order_type == "maker" and t.pnl_usd > 0) else t.pnl_usd
            for t in oos_trades
        ]
        maker_haircut_pnl = round(sum(adj_pnls), 4)
        maker_haircut_pf = _pf_from_pnls(adj_pnls)

    flags: List[str] = []
    if len(oos_trades) < 50:
        flags.append("LOW_SAMPLE_OVERFIT_RISK")
    if pf_retention < 0.70:
        flags.append("OVERFIT_DECAY_WARNING")
    if is_maker:
        flags.append("MAKER_QUEUE_ESTIMATED")
    if total_days_span < min_days_for_final_tier:
        flags.append("NEEDS_14D_CERTIFICATION")

    return {
        "dev_profit_factor": round(float(dev_profit_factor), 3),
        "pf_retention_ratio": round(float(pf_retention), 4),
        "roi_retention_ratio": round(float(roi_retention), 4),
        "oos_chop_pf": oos_chop_pf,
        "oos_trend_pf": oos_trend_pf,
        "is_maker_experimental": bool(is_maker),
        "maker_haircut_50_oos_pnl": maker_haircut_pnl,
        "maker_haircut_50_oos_pf": maker_haircut_pf,
        "overfit_flags": flags,
    }


def _build_upgrade_validation_report_md(
    outcome: CommitteeOutcome,
    run_id: str,
    head_to_head_rows: Sequence[Dict[str, Any]],
) -> str:
    base_md = _format_validation_report_md(outcome, run_id)
    lines = [
        base_md.rstrip(),
        "",
        "## Overfit & Regime Audit Diagnostics (Top 25 Ranked)",
        "| Rank | Config ID | Group Roles | PF Ret | ROI Ret | OOS Chop PF (<0.30) | OOS Trend PF (>=0.30) | Maker 50% Haircut OOS PnL / PF | Overfit Flags |",
        "|---:|---|---|---:|---:|---:|---:|---|---|",
    ]
    for row in list(head_to_head_rows)[:25]:
        mk_pnl = row.get("maker_haircut_50_oos_pnl")
        mk_pf = row.get("maker_haircut_50_oos_pf")
        mk_cell = (
            f"${float(mk_pnl):+.2f} / PF={float(mk_pf):.2f}"
            if (mk_pnl not in ("", None) and mk_pf not in ("", None))
            else "N/A (Taker)"
        )
        lines.append(
            f"| {row['rank']} | `{row['config_id']}` | `{row['group_roles']}` | "
            f"{float(row['pf_retention_ratio']):.2f}x | {float(row['roi_retention_ratio']):.2f}x | "
            f"{float(row['oos_chop_pf']):.2f} | {float(row['oos_trend_pf']):.2f} | "
            f"{mk_cell} | `{row['overfit_flags'] or 'NONE'}` |"
        )
    return "\n".join(lines) + "\n"


def load_cached_challengers(
    challenger_run_id: str = "kaggle_run_phase2_final",
    local_results_root: Optional[Path] = None,
    s3_client: Optional[Any] = None,
    bucket: Optional[str] = None,
    runs_prefix: str = "research/runs",
) -> List[ResearchConfiguration]:
    """
    Resolve top 3 cached `M09` winners from local/S3 `committee_selection.json` when available,
    falling back deterministically to `CACHED_CHALLENGER_TRIPLES` (skipping Stage A/B search).
    """
    selection_data: Optional[Dict[str, Any]] = None
    if local_results_root is not None:
        sel_file = Path(local_results_root) / challenger_run_id / "committee_selection.json"
        if sel_file.exists():
            try:
                selection_data = json.loads(sel_file.read_text(encoding="utf-8"))
            except Exception:
                selection_data = None

    if selection_data is None and s3_client is not None and bucket:
        key = f"{runs_prefix.strip('/')}/{challenger_run_id}/committee_selection.json"
        try:
            body = s3_client.get_object(Bucket=bucket, Key=key)["Body"]
            raw = body if isinstance(body, (bytes, bytearray)) else body.read()
            selection_data = json.loads(raw.decode("utf-8"))
        except Exception:
            selection_data = None

    configs: List[ResearchConfiguration] = []
    seen_ids: Set[str] = set()
    if selection_data and isinstance(selection_data.get("top_3"), list):
        for rec in selection_data["top_3"][:3]:
            try:
                cfg = compose_configuration(
                    rec["model_id"],
                    list(rec.get("rule_ids") or ()),
                    list(rec.get("compounding_ids") or ()),
                )
                if cfg.config_id not in seen_ids:
                    seen_ids.add(cfg.config_id)
                    configs.append(cfg)
            except Exception:
                continue

    if len(configs) < 3:
        for mid, rids, cids in CACHED_CHALLENGER_TRIPLES:
            cfg = compose_configuration(mid, list(rids), list(cids))
            if cfg.config_id not in seen_ids:
                seen_ids.add(cfg.config_id)
                configs.append(cfg)

    return configs[:3]


def discover_incumbent_enhancements(
    batch_evaluator_fn: Callable[[Sequence[ResearchConfiguration], str], List[SearchCandidateResult]],
    rule_pool: Optional[Sequence[str]] = None,
    incumbents: Sequence[IncumbentSpec] = EC2_INCUMBENT_SPECS,
    beam_width: int = 5,
    max_rules: int = 4,
    expansion_steps: int = 2,
    b3_max_generations: int = 2,
    b3_mutations: int = 4,
    tracker: Optional[ExperimentTrialTracker] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> List[IncumbentEnhancementResult]:
    """
    Evaluate each deployed EC2 paper model (`paper`, `paper1`, `paper2`) as-deployed and
    run bounded Stage B rule discovery + Leave-One-Out pruning (`max_rules=4`) to find
    and attach up to 4 suitable compatible rules per incumbent.
    """
    pool = list(rule_pool) if rule_pool is not None else [r.rule_id for r in list_rules()]
    results: List[IncumbentEnhancementResult] = []

    for spec in incumbents:
        comp = [spec.deployed_compounding]
        raw_cfg = compose_configuration(spec.model_id, list(spec.baseline_rules), comp)
        raw_res = batch_evaluator_fn([raw_cfg], f"INC_RAW_{spec.slot_name.upper()}")[0]

        # Seed Stage B from both baseline R07 and valid 2-rule starting pairs for diversity
        seeds: List[List[str]] = [list(spec.baseline_rules)]
        for cand_r in pool[: min(8, len(pool))]:
            pair = list(dict.fromkeys([*spec.baseline_rules, cand_r]))
            if len(pair) <= max_rules and validate_configuration(spec.model_id, pair, comp).is_valid:
                seeds.append(pair)

        if log_fn:
            log_fn(
                f"      Incumbent '{spec.slot_name}' ({spec.variant_code}): raw score={raw_res.score:.2f}; "
                f"running bounded Stage B2/B3 (beam={beam_width}, steps={expansion_steps}, target_rules={max_rules})..."
            )

        beam = beam_search_stage_b2(
            model_id=spec.model_id,
            seed_rule_sets=seeds,
            rule_pool=pool,
            compounding_ids=comp,
            evaluator_fn=lambda c: batch_evaluator_fn([c], f"INC_B2_{spec.slot_name.upper()}")[0],
            beam_width=beam_width,
            expansion_steps=expansion_steps,
            tracker=tracker,
            batch_evaluator_fn=lambda cfgs: batch_evaluator_fn(cfgs, f"INC_B2_{spec.slot_name.upper()}"),
            max_rules=max_rules,
        )
        seed_b3 = [r.rule_id for r in beam[0].config.rules] if beam else list(spec.baseline_rules)
        best_b3 = greedy_and_evolutionary_stage_b3(
            model_id=spec.model_id,
            seed_rules=seed_b3,
            rule_pool=pool,
            compounding_ids=comp,
            evaluator_fn=lambda c: batch_evaluator_fn([c], f"INC_B3_{spec.slot_name.upper()}")[0],
            max_generations=b3_max_generations,
            enable_evolution_mutations=b3_mutations,
            tracker=tracker,
            batch_evaluator_fn=lambda cfgs: batch_evaluator_fn(cfgs, f"INC_B3_{spec.slot_name.upper()}"),
            max_rules=max_rules,
        )

        # Ensure exact `max_rules` (4) compatible rules attached when LOO converged with fewer than 4
        chosen_rules = [r.rule_id for r in best_b3.config.rules][:max_rules]
        cur_best_res = best_b3
        while len(chosen_rules) < max_rules:
            cands: List[ResearchConfiguration] = []
            for r_id in pool:
                if r_id in chosen_rules:
                    continue
                cand_rules = chosen_rules + [r_id]
                if validate_configuration(spec.model_id, cand_rules, comp).is_valid:
                    cands.append(compose_configuration(spec.model_id, cand_rules, comp))
            if not cands:
                break
            evaled = batch_evaluator_fn(cands, f"INC_TOP4_{spec.slot_name.upper()}")
            best_ext = max(evaled, key=lambda x: x.score)
            chosen_rules = [r.rule_id for r in best_ext.config.rules][:max_rules]
            cur_best_res = best_ext

        if log_fn:
            log_fn(
                f"      Incumbent '{spec.slot_name}' +4 rules: {chosen_rules} "
                f"(score={cur_best_res.score:.2f}, dev_pnl=${cur_best_res.net_pnl_usd:+.2f})"
            )

        results.append(
            IncumbentEnhancementResult(
                slot_name=spec.slot_name,
                variant_code=spec.variant_code,
                raw_config=raw_cfg,
                raw_dev_score=raw_res.score,
                raw_dev_pnl=raw_res.net_pnl_usd,
                enhanced_config=cur_best_res.config,
                enhanced_rules=tuple(chosen_rules),
                enhanced_dev_score=cur_best_res.score,
                enhanced_dev_pnl=cur_best_res.net_pnl_usd,
            )
        )

    return results


class IncumbentBenchmarkRunner:
    """Runs the 6-family EC2 Incumbent vs Cached M09 Challenger Tournament under `$10/$1` sizing."""

    def __init__(
        self,
        config: IncumbentBenchmarkConfig,
        s3_client: Optional[Any] = None,
        bucket: Optional[str] = None,
    ):
        self.cfg = config
        if s3_client is not None and bucket:
            self.s3 = s3_client
            self.bucket = bucket
        else:
            s3_cfg = resolve_s3_config(use_kaggle_secrets=True)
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

    def run(self) -> IncumbentBenchmarkResult:
        if self.cfg.cache_dir is None:
            raise ValueError("cache_dir is required for IncumbentBenchmarkRunner.")
        manifest, all_windows = load_windows_from_parquet_cache(Path(self.cfg.cache_dir))
        manifest_sha = str(manifest.get("dataset_manifest_sha256", ""))
        split = split_chronological(all_windows, train_ratio=self.cfg.train_ratio, val_ratio=self.cfg.val_ratio)
        dev_windows = split.train_windows + split.val_windows
        val_start_ws = split.val_windows[0].manifest.window_start
        self._log(
            f"[1/6] Dataset loaded: total={len(all_windows)}, dev={len(dev_windows)}, oos={len(split.oos_windows)}"
        )

        ckpt_dir = Path(self.cfg.checkpoint_dir or (Path(self.cfg.working_dir) / "checkpoints" / self.cfg.run_id))
        ckpt_dir.mkdir(parents=True, exist_ok=True)
        ledger = ExperimentLedger(
            ckpt_dir,
            run_id=self.cfg.run_id,
            dataset_manifest_sha256=manifest_sha,
            git_commit_sha=self.cfg.git_commit_sha,
            flush_every=1,
        )
        ledger.import_jsonl_fallback()
        if self.s3 is not None and self.bucket:
            tmp_restore = ckpt_dir / f"_tmp_restore_{self.cfg.run_id}"
            try:
                rest = ExperimentLedger.restore_from_s3(
                    tmp_restore, self.cfg.run_id, self.s3, self.bucket, prefix=self.cfg.checkpoints_prefix
                )
                if rest["restored"]:
                    merged = ledger.merge_from_checkpoint_dir(tmp_restore)
                    self._log(f"[2/6] Merged prior tournament checkpoint '{self.cfg.run_id}': rows={merged}")
            finally:
                shutil.rmtree(tmp_restore, ignore_errors=True)
        ledger.recover_stale_runs()
        dev_cache = ledger.fetch_dev_metrics_cache(dataset_manifest_sha256=manifest_sha)

        tracker = ExperimentTrialTracker()
        pre_workers = self.cfg.max_workers if self.cfg.max_workers is not None else self.cfg.precompute_workers
        replay_workers = self.cfg.max_workers if self.cfg.max_workers is not None else self.cfg.replay_workers

        try:
            # Step 3: Precompute ONLY Dev panels & free earlier raw ticks
            self._log(f"[3/6] Precomputing Dev panels ONLY ({len(dev_windows)}w, precompute_workers={pre_workers})...")
            dev_panels = precompute_window_feature_panels(
                dev_windows,
                default_stake_usd=self.cfg.base_stake_usd,
                max_workers=pre_workers,
                warmup_windows=self.cfg.warmup_windows,
            )
            warmup_tail_n = max(0, min(self.cfg.warmup_windows, len(dev_windows)))
            dev_head = dev_windows[: len(dev_windows) - warmup_tail_n] if warmup_tail_n > 0 else dev_windows
            strip_raw_ticks(dev_head)
            trim_process_heap()

            def _sync_ckpt() -> None:
                ledger.flush()
                if self.s3 is not None and self.bucket:
                    ledger.sync_to_s3(self.s3, self.bucket, prefix=self.cfg.checkpoints_prefix)

            def eval_batch(cfgs: Sequence[ResearchConfiguration], stage_tag: str) -> List[SearchCandidateResult]:
                if not cfgs:
                    return []
                out_summaries: Dict[str, Dict[str, Any]] = {}
                pending_cfgs: List[ResearchConfiguration] = []
                pending_exp_ids: Dict[str, str] = {}
                seen_pending: Set[str] = set()

                for cfg in cfgs:
                    key = (cfg.config_id, stage_tag)
                    if key in dev_cache:
                        dm = dev_cache[key]["dev_metrics"]
                        out_summaries[cfg.config_id] = {
                            "score": float(dm.get("score", -99.0)),
                            "net_pnl": float(dm.get("net_pnl", 0.0)),
                            "trades": int(dm.get("trades", 0)),
                        }
                        continue
                    exp_id = ledger.register_experiment(cfg, stage=stage_tag)
                    if cfg.config_id not in seen_pending:
                        ledger.mark_running(exp_id)
                        pending_cfgs.append(cfg)
                        pending_exp_ids[cfg.config_id] = exp_id
                        seen_pending.add(cfg.config_id)

                if pending_cfgs:
                    chunk_sz = max(1, int(self.cfg.sub_batch_size))
                    for b_start in range(0, len(pending_cfgs), chunk_sz):
                        sub_cfgs = pending_cfgs[b_start : b_start + chunk_sz]
                        self._log(
                            f"      Tournament Stage B `{stage_tag}` sub-batch "
                            f"{b_start + 1}-{b_start + len(sub_cfgs)}/{len(pending_cfgs)}..."
                        )
                        reports = run_configurations_parallel(
                            sub_cfgs,
                            dev_windows,
                            precomputed_panels=dev_panels,
                            max_workers=replay_workers,
                            initial_equity_usd=self.cfg.initial_equity_usd,
                            base_stake_usd=self.cfg.base_stake_usd,
                            sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                            allow_partial_fills=self.cfg.allow_partial_fills,
                            slim_reports=True,
                            val_start_ws=val_start_ws,
                        )
                        for cfg in sub_cfgs:
                            rep = reports[cfg.config_id]
                            val_pnl = rep.val_pnl_usd
                            score = (
                                (rep.net_pnl_usd / max(rep.max_drawdown_usd, 1.0)) + (0.25 * val_pnl)
                                if rep.total_trades >= 15
                                else -50.0
                            )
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

            # Step 4: Discover +4 rules on paper, paper1, paper2; reuse cached M09 challengers directly
            self._log("[4/6] Evaluating EC2 incumbents (paper, paper1, paper2) & discovering +4 rules...")
            rule_pool = [r.rule_id for r in list_rules()][: self.cfg.rule_pool_limit]
            enhancements = discover_incumbent_enhancements(
                batch_evaluator_fn=eval_batch,
                rule_pool=rule_pool,
                incumbents=EC2_INCUMBENT_SPECS,
                beam_width=self.cfg.beam_width,
                max_rules=self.cfg.max_incumbent_rules,
                expansion_steps=self.cfg.expansion_steps,
                b3_max_generations=self.cfg.b3_max_generations,
                b3_mutations=self.cfg.b3_mutations,
                tracker=tracker,
                log_fn=self._log,
            )

            challenger_cfgs = load_cached_challengers(
                challenger_run_id=self.cfg.challenger_run_id,
                s3_client=self.s3,
                bucket=self.bucket,
                runs_prefix=self.cfg.runs_prefix,
            )
            self._log(f"[4/6] Loaded {len(challenger_cfgs)} cached M09 challengers (skipped Stage A/B).")

            # Build deduplicated Stage C/D tournament config list & role tags
            tournament_cfgs: List[ResearchConfiguration] = []
            role_tags: Dict[str, List[str]] = {}
            seen_cids: Set[str] = set()

            def _add_cfg(cfg: ResearchConfiguration, tag: str) -> None:
                role_tags.setdefault(cfg.config_id, []).append(tag)
                if cfg.config_id not in seen_cids:
                    seen_cids.add(cfg.config_id)
                    tournament_cfgs.append(cfg)

            for spec, enh in zip(EC2_INCUMBENT_SPECS, enhancements):
                _add_cfg(enh.raw_config, f"{spec.slot_name}_deployed_raw")
                _add_cfg(enh.enhanced_config, f"{spec.slot_name}_plus4_native")
                for cids in TOURNAMENT_COMPOUNDING_MODES:
                    for tag_suffix, rids in (
                        (f"{spec.slot_name}_raw", list(spec.baseline_rules)),
                        (f"{spec.slot_name}_plus4", list(enh.enhanced_rules)),
                    ):
                        if validate_configuration(spec.model_id, rids, list(cids)).is_valid:
                            _add_cfg(compose_configuration(spec.model_id, rids, list(cids)), tag_suffix)

            for c_cfg in challenger_cfgs:
                _add_cfg(c_cfg, "challenger_m09_cached")
            for cids in TOURNAMENT_COMPOUNDING_MODES:
                rids = list(CACHED_CHALLENGER_TRIPLES[0][1])
                if validate_configuration("M09_088_094", rids, list(cids)).is_valid:
                    _add_cfg(compose_configuration("M09_088_094", rids, list(cids)), "challenger_m09_suite")

            if self.cfg.include_upgrade_audit:
                for upg_model, base_tag in (("M31_M09_M10_Confluence", "upgrade_m31"), ("M09_088_094", "upgrade_m09")):
                    for rids in UPGRADE_AUDIT_RULE_SETS:
                        is_maker_set = "R14_Maker" in rids
                        for cids in UPGRADE_COMPOUNDING_MODES:
                            if validate_configuration(upg_model, list(rids), list(cids)).is_valid:
                                cfg_u = compose_configuration(upg_model, list(rids), list(cids))
                                _add_cfg(cfg_u, base_tag)
                                if is_maker_set:
                                    _add_cfg(cfg_u, "maker_experimental")

            # Step 5: Phase-Separated Dev -> Free/Trim -> OOS Stitch -> 10k MC ($10 initial / $1 sub-$10 floor)
            self._log(
                f"[5/6] Phase 5A (Dev pass): evaluating {len(tournament_cfgs)} tournament configs "
                f"(initial=${self.cfg.initial_equity_usd:.2f}, base_bet=${self.cfg.base_stake_usd:.2f}, sub_initial_base_bet={self.cfg.sub_initial_base_bet})..."
            )
            dev_reps = run_configurations_parallel(
                tournament_cfgs,
                dev_windows,
                precomputed_panels=dev_panels,
                max_workers=replay_workers,
                initial_equity_usd=self.cfg.initial_equity_usd,
                base_stake_usd=self.cfg.base_stake_usd,
                sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                allow_partial_fills=self.cfg.allow_partial_fills,
                capture_resume_states=True,
            )
            resume_states = {cid: rep.resume_state for cid, rep in dev_reps.items() if rep.resume_state is not None}
            del dev_reps, dev_panels
            clear_worker_panels()
            trim_process_heap()

            self._log(f"[5/6] Precomputing OOS panels ({len(split.oos_windows)}w + {warmup_tail_n}w warmup)...")
            oos_eligible = [
                pw
                for pw in split.oos_windows
                if pw.columns and pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
            ]
            tail_warm = list(dev_windows[-warmup_tail_n:]) if warmup_tail_n > 0 else []
            oos_with_tail = precompute_window_feature_panels(
                tail_warm + oos_eligible,
                default_stake_usd=self.cfg.base_stake_usd,
                max_workers=pre_workers,
                warmup_windows=self.cfg.warmup_windows,
            )
            oos_map = {p.manifest.window_start: p for p in oos_with_tail}
            oos_panels = tuple(oos_map[pw.manifest.window_start] for pw in oos_eligible if pw.manifest.window_start in oos_map)
            del oos_with_tail, oos_map, tail_warm
            strip_raw_ticks(all_windows)
            trim_process_heap()

            self._log(f"[5/6] Phase 5B (OOS stitch + {self.cfg.n_mc_simulations}-path MC): oos_panels={len(oos_panels)}w...")
            full_reports = run_configurations_parallel(
                tournament_cfgs,
                split.oos_windows,
                precomputed_panels=oos_panels,
                max_workers=replay_workers,
                initial_equity_usd=self.cfg.initial_equity_usd,
                base_stake_usd=self.cfg.base_stake_usd,
                sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                allow_partial_fills=self.cfg.allow_partial_fills,
                resume_states=resume_states,
            )
            del resume_states, oos_panels
            clear_worker_panels()
            trim_process_heap()

            committee_candidates: List[CommitteeCandidate] = []
            mc_rows: List[Dict[str, Any]] = []
            curve_rows: List[Dict[str, Any]] = []
            full_report_meta: Dict[str, Dict[str, Any]] = {}

            for idx, cfg in enumerate(tournament_cfgs, start=1):
                rep = full_reports[cfg.config_id]
                oos_rep: OOSValidationReport = evaluate_oos_validation(
                    cfg,
                    split=split,
                    initial_equity_usd=self.cfg.initial_equity_usd,
                    n_trials=max(1, tracker.n_trials) + idx,
                    allow_partial_fills=self.cfg.allow_partial_fills,
                    min_days_for_final_tier=self.cfg.min_days_for_final_tier,
                    full_report=rep,
                    base_stake_usd=self.cfg.base_stake_usd,
                    sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                )
                mc_rep = run_monte_carlo_stress(
                    cfg.config_id,
                    rep.trades,
                    n_simulations=self.cfg.n_mc_simulations,
                    backend=self.cfg.mc_backend,
                    chunk_size=1000,
                    sub_initial_base_bet=self.cfg.sub_initial_base_bet,
                    base_stake_usd=self.cfg.base_stake_usd,
                )
                committee_candidates.append(CommitteeCandidate(config=cfg, oos=oos_rep, mc=mc_rep))
                dev_t = [t for t in rep.trades if t.window_start < split.oos_start_window_start]
                oos_t = [t for t in rep.trades if t.window_start >= split.oos_start_window_start]
                audit = compute_candidate_overfit_audit(
                    config=cfg,
                    dev_trades=dev_t,
                    oos_trades=oos_t,
                    dev_profit_factor=oos_rep.dev_metrics.profit_factor,
                    oos_profit_factor=oos_rep.oos_metrics.profit_factor,
                    total_days_span=split.total_days_span,
                    min_days_for_final_tier=self.cfg.min_days_for_final_tier,
                )
                full_report_meta[cfg.config_id] = {
                    "final_equity_usd": rep.final_equity_usd,
                    "vault_equity_usd": rep.vault_equity_usd,
                    "max_dd_pct": rep.max_drawdown_pct,
                    "dev_net_pnl": oos_rep.dev_metrics.net_pnl_usd,
                    "dev_wr": oos_rep.dev_metrics.win_rate_pct,
                    "oos_trades": oos_rep.oos_metrics.trades,
                    "mc_median_10": mc_rep.baseline_10.median_terminal_equity_usd,
                    "mc_p05_10": mc_rep.baseline_10.p05_terminal_equity_usd,
                    "mc_p95_dd_10": mc_rep.baseline_10.p95_max_drawdown_pct,
                    "mc_ruin_10": mc_rep.baseline_10.ruin_prob_pct,
                    **audit,
                }
                val_status = "VERIFIED" if (oos_rep.passed and mc_rep.mc_gate_passed) else "FAILED_GATE"
                final_status = "COMPLETED" if val_status == "VERIFIED" else "REJECTED_GATE"
                exp_id = ledger.register_experiment(cfg, stage="TOURNAMENT_FINAL")
                ledger.mark_running(exp_id)
                ledger.record_completion(
                    exp_id,
                    dev_metrics=dataclasses.asdict(oos_rep.dev_metrics),
                    oos_metrics=dataclasses.asdict(oos_rep.oos_metrics),
                    mc_metrics={
                        "backend_used": mc_rep.backend_used,
                        "baseline_10": dataclasses.asdict(mc_rep.baseline_10),
                        "baseline_20": dataclasses.asdict(mc_rep.baseline_20),
                        "mc_gate_passed": mc_rep.mc_gate_passed,
                    },
                    validation_status=val_status,
                    final_status=final_status,
                    force_flush=True,
                )
                mc_rows.append(
                    {
                        "config_id": cfg.config_id,
                        "roles": "+".join(role_tags.get(cfg.config_id, [])),
                        "mc_gate_passed": mc_rep.mc_gate_passed,
                        "seed10_median_usd": mc_rep.baseline_10.median_terminal_equity_usd,
                        "seed10_p05_usd": mc_rep.baseline_10.p05_terminal_equity_usd,
                        "seed10_p95_dd_pct": mc_rep.baseline_10.p95_max_drawdown_pct,
                        "seed10_ruin_pct": mc_rep.baseline_10.ruin_prob_pct,
                        "seed20_median_usd": mc_rep.baseline_20.median_terminal_equity_usd,
                        "seed20_p05_usd": mc_rep.baseline_20.p05_terminal_equity_usd,
                    }
                )
                for step_idx, eq_val in enumerate(rep.equity_curve):
                    curve_rows.append({"config_id": cfg.config_id, "step": step_idx, "equity_10_usd": eq_val})
                if idx % 20 == 0:
                    _sync_ckpt()

            _sync_ckpt()
            del full_reports
            trim_process_heap()

            # Step 6: Committee Funnel + Head-to-Head Comparison Exports
            self._log(f"[6/6] Running Committee Funnel across {len(committee_candidates)} tournament candidates...")
            outcome = run_committee_funnel(committee_candidates)

            all_scored = {r.config_id: r for r in (outcome.top_10 + outcome.eliminated)}
            head_to_head_rows: List[Dict[str, Any]] = []
            for rank_idx, rec in enumerate(sorted(all_scored.values(), key=lambda x: x.total_score, reverse=True), start=1):
                meta = full_report_meta.get(rec.config_id, {})
                head_to_head_rows.append(
                    {
                        "rank": rank_idx,
                        "config_id": rec.config_id,
                        "group_roles": ";".join(role_tags.get(rec.config_id, [])),
                        "model_id": rec.model_id,
                        "rule_ids": "+".join(rec.rule_ids),
                        "compounding_ids": "+".join(rec.compounding_ids),
                        "status": rec.status,
                        "score": rec.total_score,
                        "final_equity_10_usd": meta.get("final_equity_usd", 0.0),
                        "vault_equity_usd": meta.get("vault_equity_usd", 0.0),
                        "dev_net_pnl_usd": meta.get("dev_net_pnl", 0.0),
                        "dev_profit_factor": meta.get("dev_profit_factor", 0.0),
                        "oos_net_pnl_usd": rec.oos_net_pnl_usd,
                        "oos_trades": meta.get("oos_trades", 0),
                        "oos_win_rate_pct": rec.oos_win_rate_pct,
                        "oos_profit_factor": rec.oos_profit_factor,
                        "pf_retention_ratio": meta.get("pf_retention_ratio", 0.0),
                        "roi_retention_ratio": meta.get("roi_retention_ratio", 0.0),
                        "oos_chop_pf": meta.get("oos_chop_pf", 0.0),
                        "oos_trend_pf": meta.get("oos_trend_pf", 0.0),
                        "maker_haircut_50_oos_pnl": (
                            meta["maker_haircut_50_oos_pnl"]
                            if meta.get("maker_haircut_50_oos_pnl") is not None
                            else ""
                        ),
                        "maker_haircut_50_oos_pf": (
                            meta["maker_haircut_50_oos_pf"]
                            if meta.get("maker_haircut_50_oos_pf") is not None
                            else ""
                        ),
                        "overfit_flags": ";".join(meta.get("overfit_flags", [])),
                        "max_dd_pct": meta.get("max_dd_pct", 0.0),
                        "mc10_median_usd": meta.get("mc_median_10", 0.0),
                        "mc10_p05_usd": meta.get("mc_p05_10", 0.0),
                        "mc10_p95_dd_pct": meta.get("mc_p95_dd_10", 0.0),
                        "mc10_ruin_pct": meta.get("mc_ruin_10", 0.0),
                        "mc20_p05_usd": rec.mc_p05_equity_20,
                        "mc20_p95_dd_pct": rec.mc_p95_max_dd_pct,
                    }
                )

            csv_buf = io.StringIO()
            if head_to_head_rows:
                writer = csv.DictWriter(csv_buf, fieldnames=list(head_to_head_rows[0].keys()))
                writer.writeheader()
                writer.writerows(head_to_head_rows)

            comp_payload = {
                "run_id": self.cfg.run_id,
                "challenger_run_id": self.cfg.challenger_run_id,
                "bankroll_contract": {
                    "initial_equity_usd": self.cfg.initial_equity_usd,
                    "base_stake_usd": self.cfg.base_stake_usd,
                    "sub_initial_base_bet": self.cfg.sub_initial_base_bet,
                },
                "incumbents_enhanced": [
                    {
                        "slot_name": e.slot_name,
                        "variant_code": e.variant_code,
                        "raw_config_id": e.raw_config.config_id,
                        "raw_dev_score": e.raw_dev_score,
                        "raw_dev_pnl": e.raw_dev_pnl,
                        "enhanced_config_id": e.enhanced_config.config_id,
                        "enhanced_rules": list(e.enhanced_rules),
                        "enhanced_dev_score": e.enhanced_dev_score,
                        "enhanced_dev_pnl": e.enhanced_dev_pnl,
                    }
                    for e in enhancements
                ],
                "cached_challengers": [c.config_id for c in challenger_cfgs],
                "verdict": outcome.decision_status,
                "summary_note": outcome.summary_note,
                "head_to_head_top20": head_to_head_rows[:20],
            }

            validation_report_md = _build_upgrade_validation_report_md(
                outcome=outcome,
                run_id=self.cfg.run_id,
                head_to_head_rows=head_to_head_rows,
            )
            export_root = Path(self.cfg.export_root or (Path(self.cfg.working_dir) / "exports"))
            export_summary = export_run_bundle(
                output_dir=export_root,
                run_id=self.cfg.run_id,
                dataset_manifest=manifest,
                outcome=outcome,
                experiments=ledger.fetch_all_records(all_runs=True),
                mc_rows=mc_rows,
                curve_rows=curve_rows,
                git_commit_sha=self.cfg.git_commit_sha,
                extra_meta={
                    "pipeline_mode": "incumbent_vs_challengers_tournament",
                    "challenger_run_id": self.cfg.challenger_run_id,
                    "initial_equity_usd": self.cfg.initial_equity_usd,
                    "base_stake_usd": self.cfg.base_stake_usd,
                    "sub_initial_base_bet": self.cfg.sub_initial_base_bet,
                    "include_upgrade_audit": self.cfg.include_upgrade_audit,
                },
                s3_client=self.s3,
                bucket=self.bucket if self.s3 is not None else None,
                research_prefix=self.cfg.runs_prefix,
                extra_text_files={
                    "validation_report.md": validation_report_md,
                    "head_to_head_table.csv": csv_buf.getvalue(),
                    "head_to_head_comparison.json": json.dumps(comp_payload, indent=2),
                },
            )
            self._log(
                f"[6/6] Tournament Complete! Verdict={outcome.decision_status} | "
                f"Artifacts={export_summary['artifact_count']} | Uploaded={len(export_summary['uploaded_keys'])}"
            )
            return IncumbentBenchmarkResult(
                run_id=self.cfg.run_id,
                challenger_run_id=self.cfg.challenger_run_id,
                dataset_manifest_sha256=manifest_sha,
                total_windows=len(all_windows),
                dev_windows=len(dev_windows),
                oos_windows=len(split.oos_windows),
                enhancements=enhancements,
                challenger_configs=challenger_cfgs,
                committee_outcome=outcome,
                head_to_head_rows=head_to_head_rows,
                export_summary=export_summary,
            )
        finally:
            ledger.close()
