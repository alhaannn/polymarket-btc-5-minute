"""
Ultra-High-WR (`>= 98.5%`) & Scalable `30k+` Window Research Pipeline (`ultra_wr_benchmark.py`).

Designed for Kaggle Notebook 10 (`10_ultra_wr_fast_benchmark.ipynb`):
1. Preserves automatic `weekend_incremental` AWS S3 archive sync while accelerating S3 `.tar.gz`
   downloads via multi-threaded batch transfers (`download_workers=10`).
2. Fixes Kaggle multi-core `precompute` (`precompute_workers=4`, skipping dead `0-175s` Python L2
   book sorting) and streams Stage A/B evaluation across `1,000`-window chronological chunks
   (`< 3 GB` flat RAM even at `32,800+` windows = 3+ months).
3. Stage 0 exports BOTH `m08_forensic_losses.csv` and `m39_forensic_losses.csv` (diagnosing why
   `/paper2/` `M39__R55_VR__R62_TwapGuard` still suffered rare losses).
4. Evaluates `M47-M52` + repaired `R60`/`M45` + `R63-R68` anti-loss shields directly against
   `M39__R55_VR__R62_TwapGuard` (`/paper2/` champion) & `M08_ER20_R46P50` (Live) across
   `Bot 6 (33/67)`, `Bot 4 (20/80)`, and `Bot 6-Hybrid (40/60)` (`$20` seed, `1L_MidStop`,
   `W35_From20`, `$25` & `$50` caps) with 10,000-path Held-Out OOS + Full-Archive Monte Carlo.
"""
from __future__ import annotations

import math
import pickle
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from polybot.research.checkpoint import ExperimentLedger, export_run_bundle
from polybot.research.checkpoint.exporter import _format_validation_report_md
from polybot.research.compatibility import validate_configuration
from polybot.research.composer import ResearchConfiguration, compose_configuration
from polybot.research.engine import (
    SimPosition,
    clear_worker_panels,
    run_configurations_parallel,
    trim_process_heap,
)
from polybot.research.features import PrecomputedWindowPanel, precompute_window_feature_panels, strip_raw_ticks
from polybot.research.ingestion import (
    ParsedWindowStream,
    create_s3_client,
    list_raw_archives,
    load_windows_from_parquet_cache,
    resolve_s3_config,
    run_streaming_etl,
)
from polybot.research.models import ULTRA_WR_MODEL_IDS, get_model
from polybot.research.pipeline.high_wr_upgrade_benchmark import (
    CandidateSpec,
    _closest_snapshot_for_trade,
    extract_forensic_rows,
)
from polybot.research.pipeline.progress_monitor import PipelineProgressTracker
from polybot.research.pipeline.six_bots_withdrawal_benchmark import (
    SIX_BOT_SPECS,
    WITHDRAWAL_POLICIES,
    BotStrategySpec,
    TradeReturnEvent,
    WithdrawalPolicySpec,
    _build_bot_scored_candidate,
    _events_by_ist_day,
    _rows_to_csv_text,
    extract_trade_events,
    simulate_bot_monte_carlo,
    simulate_bot_on_events,
)
from polybot.research.pipeline.unified_runner import _copy_prior_cache
from polybot.research.validation import CommitteeCandidate, CommitteeOutcome, run_committee_funnel, split_chronological


W35_FROM20_POLICY = next(w for w in WITHDRAWAL_POLICIES if w.policy_id == "W35_From20")
W0_POLICY = WITHDRAWAL_POLICIES[0]

BOT6_SPEC: BotStrategySpec = next(b for b in SIX_BOT_SPECS if b.bot_id == "Bot6_Split33_Ratchet40_1L")
BOT4_SPEC: BotStrategySpec = next(b for b in SIX_BOT_SPECS if b.bot_id == "Bot4_Split20_Ratchet40_1L")
BOT6_HYBRID40_SPEC = BotStrategySpec(
    bot_id="Bot6H_Split40_Ratchet40_1L",
    short_name="Bot 6H · 40/60 Hybrid Ratchet (1.4x, 1L Stop)",
    mode="sprint",
    active_pct=0.40,
    sprint_target_mult=1.40,
    roll_fraction=0.985,
    ema_window=0,
    max_daily_losses=1,
    description="40% Active / 60% Vault proportional split for >= 98.5% WR regimes, +40% ratchet sweep, 1-loss stop until 00:00 IST.",
)


ULTRA_EXIT_CONFIGS: Tuple[Tuple[str, Tuple[str, ...], Dict[str, Dict[str, Any]]], ...] = (
    (
        "R62_TwapGuard",
        ("R62_TwapGuardedR46Exit",),
        {
            "R62": {
                "trailing_drop": 0.28,
                "min_exit_edge": 0.05,
                "max_exit_prob": 0.50,
                "persist_sec": 1.5,
                "guard_twap_z": 0.40,
                "guard_min_alpha": 0.20,
            }
        },
    ),
    (
        "R68_TwapVelGuard",
        ("R68_TwapVelocityGuardExit",),
        {
            "R68": {
                "trailing_drop": 0.28,
                "min_exit_edge": 0.05,
                "max_exit_prob": 0.50,
                "persist_sec": 1.5,
                "guard_twap_z": 0.40,
                "guard_min_alpha": 0.20,
                "collapse_max_bid": 0.45,
                "collapse_vel_15s": -2.5,
                "collapse_delta_10s": -25.0,
            }
        },
    ),
    ("Hold", (), {}),
)


ULTRA_RULE_BUNDLES: Tuple[Tuple[str, Tuple[str, ...], Dict[str, Dict[str, Any]]], ...] = (
    ("R55_VR", ("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend"), {}),
    ("R55_VR_Decay", ("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend", "R63_MomentumDecayBlock"), {}),
    ("R55_VR_VolExp", ("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend", "R64_VolExpansionBlock"), {}),
    ("R55_VR_Basis", ("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend", "R65_BasisDivergenceBlock"), {}),
    (
        "R55_VR_Decay_Basis",
        ("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend", "R63_MomentumDecayBlock", "R65_BasisDivergenceBlock"),
        {},
    ),
    (
        "R55_VR_Decay_Vol_Basis",
        (
            "R55_AdaptiveER_TwapLock",
            "R56_VarianceRatioTrend",
            "R63_MomentumDecayBlock",
            "R64_VolExpansionBlock",
            "R65_BasisDivergenceBlock",
        ),
        {},
    ),
    ("R55_VR_BookOBI", ("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend", "R60_BookImbalanceAlign"), {}),
    ("R55_VR_DeepBook", ("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend", "R66_DeepBookSupport"), {}),
    ("R55_VR_Whipsaw", ("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend", "R67_AntiWhipsawShield"), {}),
    (
        "R55_VR_UltraShield",
        (
            "R55_AdaptiveER_TwapLock",
            "R56_VarianceRatioTrend",
            "R63_MomentumDecayBlock",
            "R64_VolExpansionBlock",
            "R65_BasisDivergenceBlock",
            "R60_BookImbalanceAlign",
        ),
        {},
    ),
    (
        "ER20_VR_Per15",
        ("R18_KamaEfficiency", "R56_VarianceRatioTrend", "R57_SidePersistence15s"),
        {"R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20}},
    ),
    (
        "ER20_TripleAgree",
        ("R18_KamaEfficiency", "R59_DualSpotTwapAgree", "R60_BookImbalanceAlign"),
        {"R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20}},
    ),
)


@dataclass
class UltraWRBenchmarkConfig:
    run_id: str
    mode: str = "weekend_incremental"  # "weekend_incremental" | "parquet_only"
    cache_dir: Optional[Path] = None
    working_dir: Path = Path("data/research_ultra_wr")
    working_cache_dir: Optional[Path] = None
    export_root: Optional[Path] = None
    raw_prefix: str = "raw/"
    runs_prefix: str = "research/runs/"
    target_s3_window_count: Optional[int] = None
    etl_batch_size: int = 250
    etl_download_workers: int = 12
    etl_parse_workers: int = 4
    sample_interval_ms: int = 400
    train_ratio: float = 0.50
    val_ratio: float = 0.20  # Dev = 70%, Held-Out OOS = 30%
    warmup_windows: int = 36
    stream_chunk_windows: int = 1200
    l2_start_elapsed_sec: float = 175.0
    snapshot_start_elapsed_sec: float = 215.0
    precompute_workers: int = 4
    replay_workers: int = 4
    flat_extract_stake_usd: float = 2.00
    allow_partial_fills: bool = False
    stage_b_top_models: int = 6
    min_wr_gate_pct: float = 98.50
    min_m39_volume_ratio: float = 0.75
    seed_equity_usd: float = 20.0
    active_cap_usd: float = 25.0
    alt_active_cap_usd: float = 50.0
    top_fast_mc_candidates: int = 24
    top_full_mc_candidates: int = 12
    n_mc_fast_paths: int = 2000
    n_mc_full_paths: int = 10000
    mc_horizon_days: int = 30
    mc_seed: int = 20261231
    log_interval_sec: float = 5.0
    console_log_interval_sec: float = 45.0
    git_commit_sha: str = ""


@dataclass
class UltraWRBenchmarkResult:
    run_id: str
    dataset_manifest_sha256: str
    total_windows: int
    new_etl_windows: int
    dev_windows: int
    oos_windows: int
    m39_baseline_trades: int
    forensic_rows: List[Dict[str, Any]]
    stage_a_rows: List[Dict[str, Any]]
    stage_b_rows: List[Dict[str, Any]]
    leaderboard_rows: List[Dict[str, Any]]
    mc_summary_rows: List[Dict[str, Any]]
    committee_outcome: CommitteeOutcome
    export_summary: Dict[str, Any]


def build_ultra_stage_a_candidates() -> List[CandidateSpec]:
    """Build Stage A anchors (`M08` Live, `M39__R55_VR` `/paper2/`) + `M47-M52` & repaired precision models."""
    cands: List[CandidateSpec] = [
        CandidateSpec(
            candidate_id="M08_ER20_R46P50",
            stage="STAGE_A",
            model_id="M08_087_095",
            rule_ids=("R18_KamaEfficiency", "R46_TrailingProbStop"),
            rule_overrides={
                "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20},
                "R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": 0.50, "persist_sec": 1.5},
            },
            exit_tag="R46P50_15s",
            bundle_tag="ER20_LIVE",
            is_anchor=True,
        ),
        CandidateSpec(
            candidate_id="M39__R55_VR__R62_TwapGuard",
            stage="STAGE_A",
            model_id="M39_HighConv90_96",
            rule_ids=("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend", "R62_TwapGuardedR46Exit"),
            rule_overrides={
                "R62": {
                    "trailing_drop": 0.28,
                    "min_exit_edge": 0.05,
                    "max_exit_prob": 0.50,
                    "persist_sec": 1.5,
                    "guard_twap_z": 0.40,
                    "guard_min_alpha": 0.20,
                }
            },
            exit_tag="R62_TwapGuard",
            bundle_tag="PAPER2_INCUMBENT",
            is_incumbent=True,
            is_anchor=True,
        ),
        CandidateSpec(
            candidate_id="M39__R55_VR__Hold",
            stage="STAGE_A",
            model_id="M39_HighConv90_96",
            rule_ids=("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend"),
            rule_overrides={},
            exit_tag="Hold",
            bundle_tag="PAPER2_HOLD",
            is_anchor=True,
        ),
    ]
    for mid in ULTRA_WR_MODEL_IDS:
        if mid in ("M08_087_095", "M39_HighConv90_96"):
            continue
        short = get_model(mid).short_code
        for exit_tag, ex_rules, ex_ovr in ULTRA_EXIT_CONFIGS:
            rep = validate_configuration(mid, ex_rules, ("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"))
            if not rep.is_valid:
                continue
            cands.append(
                CandidateSpec(
                    candidate_id=f"{short}__Solo__{exit_tag}",
                    stage="STAGE_A",
                    model_id=mid,
                    rule_ids=ex_rules,
                    rule_overrides=ex_ovr,
                    exit_tag=exit_tag,
                    bundle_tag="Solo",
                )
            )
    return cands


def select_top_ultra_models(
    stage_a_rows: Sequence[Dict[str, Any]],
    m39_trades: int,
    top_k: int = 6,
) -> List[str]:
    """Select top Dev Stage-A models prioritizing ultra-high WR + Bot 6 compounding & M49 dynamic profit."""
    best_by_model: Dict[str, Dict[str, Any]] = {}
    for row in stage_a_rows:
        mid = str(row["model_id"])
        if mid == "M08_087_095":
            continue
        prev = best_by_model.get(mid)
        score_cur = (
            int(row.get("full_trades", 0)) >= max(15, int(0.45 * max(1, m39_trades))),
            float(row.get("full_wr_pct", 0.0)),
            float(row.get("bot6_w35_wealth_usd", 0.0)),
            float(row.get("full_pf", 0.0)),
        )
        score_prev = (
            (
                int(prev.get("full_trades", 0)) >= max(15, int(0.45 * max(1, m39_trades))),
                float(prev.get("full_wr_pct", 0.0)),
                float(prev.get("bot6_w35_wealth_usd", 0.0)),
                float(prev.get("full_pf", 0.0)),
            )
            if prev
            else (False, -1.0, -1.0, -1.0)
        )
        if prev is None or score_cur > score_prev:
            best_by_model[mid] = dict(row)

    selected: List[str] = []
    for pinned in ("M39_HighConv90_96", "M49_DualBandAlphaKelly", "M47_TrueTwapBridge90"):
        if pinned in best_by_model and pinned not in selected and len(selected) < top_k:
            selected.append(pinned)

    ranked = sorted(
        [r for m, r in best_by_model.items() if m not in selected],
        key=lambda r: (
            int(r.get("full_trades", 0)) >= max(10, int(0.45 * max(1, m39_trades))),
            float(r.get("full_wr_pct", 0.0)),
            float(r.get("bot6_w35_wealth_usd", 0.0)),
            float(r.get("full_pf", 0.0)),
        ),
        reverse=True,
    )
    for r in ranked:
        mid = str(r["model_id"])
        if mid not in selected and len(selected) < top_k:
            selected.append(mid)
    return selected


def build_ultra_stage_b_candidates(selected_model_ids: Sequence[str]) -> List[CandidateSpec]:
    """Cross selected Stage-A models x 12 ultra-WR / anti-loss rule bundles x `{R62_TwapGuard, R68_TwapVelGuard, Hold}`."""
    cands: List[CandidateSpec] = [
        CandidateSpec(
            candidate_id="M08_ER20_R46P50",
            stage="STAGE_B",
            model_id="M08_087_095",
            rule_ids=("R18_KamaEfficiency", "R46_TrailingProbStop"),
            rule_overrides={
                "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20},
                "R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": 0.50, "persist_sec": 1.5},
            },
            exit_tag="R46P50_15s",
            bundle_tag="ER20_LIVE",
            is_anchor=True,
        ),
        CandidateSpec(
            candidate_id="M39__R55_VR__R62_TwapGuard",
            stage="STAGE_B",
            model_id="M39_HighConv90_96",
            rule_ids=("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend", "R62_TwapGuardedR46Exit"),
            rule_overrides={
                "R62": {
                    "trailing_drop": 0.28,
                    "min_exit_edge": 0.05,
                    "max_exit_prob": 0.50,
                    "persist_sec": 1.5,
                    "guard_twap_z": 0.40,
                    "guard_min_alpha": 0.20,
                }
            },
            exit_tag="R62_TwapGuard",
            bundle_tag="PAPER2_INCUMBENT",
            is_incumbent=True,
            is_anchor=True,
        ),
    ]
    seen_ids = {c.candidate_id for c in cands}

    for mid in selected_model_ids:
        short = get_model(mid).short_code
        for bundle_tag, b_rules, b_ovr in ULTRA_RULE_BUNDLES:
            for exit_tag, ex_rules, ex_ovr in ULTRA_EXIT_CONFIGS:
                cid = f"{short}__{bundle_tag}__{exit_tag}"
                if cid in seen_ids:
                    continue
                rules = tuple(b_rules) + tuple(ex_rules)
                merged_ovr = {**b_ovr, **ex_ovr}
                rep = validate_configuration(mid, rules, ("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"))
                if not rep.is_valid:
                    continue
                seen_ids.add(cid)
                cands.append(
                    CandidateSpec(
                        candidate_id=cid,
                        stage="STAGE_B",
                        model_id=mid,
                        rule_ids=rules,
                        rule_overrides=merged_ovr,
                        exit_tag=exit_tag,
                        bundle_tag=bundle_tag,
                    )
                )
    return cands


def _summarize_ultra_signal(
    spec: CandidateSpec,
    cfg: ResearchConfiguration,
    full_events: Sequence[TradeReturnEvent],
    oos_events: Sequence[TradeReturnEvent],
    flat2_net_usd: float,
    seed_usd: float,
    cap_usd: float,
    alt_cap_usd: float,
) -> Tuple[Dict[str, Any], CommitteeCandidate]:
    def _signal_stats(evs: Sequence[TradeReturnEvent]) -> Tuple[int, float, float, int]:
        n = len(evs)
        if n == 0:
            return 0, 0.0, 0.0, 0
        wins = sum(1 for e in evs if e.is_win)
        gp = sum(e.roi for e in evs if e.roi > 0.0)
        gl = sum(-e.roi for e in evs if e.roi < 0.0)
        exits = sum(1 for e in evs if e.exit_rule_id not in ("SETTLE", "Settlement"))
        pf = round(gp / gl, 2) if gl > 1e-9 else (99.0 if gp > 0 else 0.0)
        return n, round(wins / n * 100.0, 2), pf, exits

    n_full, wr_full, pf_full, exits_full = _signal_stats(full_events)
    n_oos, wr_oos, pf_oos, exits_oos = _signal_stats(oos_events)

    b6_w35 = simulate_bot_on_events(full_events, BOT6_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W35_FROM20_POLICY)
    b6_w35_c50 = simulate_bot_on_events(full_events, BOT6_SPEC, initial_seed_usd=seed_usd, active_cap_usd=alt_cap_usd, withdrawal_policy=W35_FROM20_POLICY)
    b6_w0 = simulate_bot_on_events(full_events, BOT6_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W0_POLICY)
    b4_w35 = simulate_bot_on_events(full_events, BOT4_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W35_FROM20_POLICY)
    b6h_w35 = simulate_bot_on_events(full_events, BOT6_HYBRID40_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W35_FROM20_POLICY)
    b6_w35_oos = simulate_bot_on_events(oos_events, BOT6_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W35_FROM20_POLICY)

    row: Dict[str, Any] = {
        "candidate_id": spec.candidate_id,
        "stage": spec.stage,
        "model_id": spec.model_id,
        "model_short": get_model(spec.model_id).short_code,
        "bundle_tag": spec.bundle_tag,
        "exit_tag": spec.exit_tag,
        "is_incumbent": spec.is_incumbent,
        "is_anchor": spec.is_anchor,
        "full_trades": n_full,
        "oos_trades": n_oos,
        "vol_ratio_vs_m39_pct": 0.0,
        "full_wr_pct": wr_full,
        "oos_wr_pct": wr_oos,
        "full_pf": pf_full,
        "oos_pf": pf_oos,
        "early_exits_full": exits_full,
        "early_exits_oos": exits_oos,
        "flat2_full_net_usd": round(float(flat2_net_usd), 2),
        # Bot 6 (33/67, 1L_MidStop, $20 seed, W35)
        "bot6_green_days": b6_w35.green_days,
        "bot6_red_days": b6_w35.red_days,
        "bot6_w35_end_eq_usd": b6_w35.final_equity_usd,
        "bot6_w35_withdrawn_usd": b6_w35.total_withdrawn_usd,
        "bot6_w35_wealth_usd": b6_w35.total_wealth_usd,
        "bot6_w35_dd_pct": b6_w35.max_drawdown_pct,
        "bot6_c50_w35_wealth_usd": b6_w35_c50.total_wealth_usd,
        "bot6_w0_end_eq_usd": b6_w0.final_equity_usd,
        "bot6_oos_w35_wealth_usd": b6_w35_oos.total_wealth_usd,
        # Bot 4 (20/80) & Bot 6-Hybrid (40/60)
        "bot4_green_days": b4_w35.green_days,
        "bot4_red_days": b4_w35.red_days,
        "bot4_w35_wealth_usd": b4_w35.total_wealth_usd,
        "bot4_w35_dd_pct": b4_w35.max_drawdown_pct,
        "bot6h_w35_wealth_usd": b6h_w35.total_wealth_usd,
        "bot6h_w35_dd_pct": b6h_w35.max_drawdown_pct,
        # Populated during MC stage for top shortlist
        "mc30_paths": 0,
        "mc30_b6_med_wealth_usd": b6_w35.total_wealth_usd,
        "mc30_b6_p05_wealth_usd": b6_w35.total_wealth_usd,
        "mc30_b6_p95_dd_pct": b6_w35.max_drawdown_pct,
        "mc30_b6_ruin_pct": 0.0,
        "mc30_b4_med_wealth_usd": b4_w35.total_wealth_usd,
        "mc30_b4_ruin_pct": 0.0,
        "mc30_b6h_med_wealth_usd": b6h_w35.total_wealth_usd,
        "mc30_b6h_ruin_pct": 0.0,
    }
    total_days_b6 = max(1, b6_w35.green_days + b6_w35.red_days)
    mc_stub = {
        "n_paths": 0,
        "median_final_eq_usd": b6_w35.final_equity_usd,
        "median_withdrawn_usd": b6_w35.total_withdrawn_usd,
        "median_wealth_usd": b6_w35.total_wealth_usd,
        "p05_wealth_usd": b6_w35.total_wealth_usd,
        "p95_final_eq_usd": b6_w35.final_equity_usd,
        "p95_dd_pct": b6_w35.max_drawdown_pct,
        "ruin_prob_pct": 0.0,
        "green_day_rate_pct": round(b6_w35.green_days / total_days_b6 * 100.0, 2),
    }
    cand = _build_bot_scored_candidate(
        {
            "combo_id": spec.candidate_id,
            "bot_id": BOT6_SPEC.bot_id,
            "loss_rule": "1L_MidStop",
            "active_cap_usd": cap_usd,
            "seed_usd": seed_usd,
            "withdrawal_policy": W35_FROM20_POLICY.policy_id,
            "full_trades": n_full,
            "full_wr_pct": wr_full,
            "full_dd_pct": b6_w35.max_drawdown_pct,
            "full_end_eq_usd": b6_w35.final_equity_usd,
            "full_total_wealth_usd": b6_w35.total_wealth_usd,
            "oos_trades": n_oos,
            "oos_dd_pct": b6_w35_oos.max_drawdown_pct,
            "oos_total_wealth_usd": b6_w35_oos.total_wealth_usd,
        },
        mc_stub,
        b6_w35,
        b6_w35_oos,
        total_days_span=max(1.0, float(b6_w35.green_days + b6_w35.red_days)),
        sig_cfg=cfg,
    )
    return row, cand


def _format_paper2_upgrade_audit_md(
    run_id: str,
    total_windows: int,
    dev_windows: int,
    oos_windows: int,
    inc_m39_row: Dict[str, Any],
    live_m08_row: Dict[str, Any],
    leaderboard_rows: Sequence[Dict[str, Any]],
    m39_loss_count: int,
    min_wr_gate_pct: float,
) -> str:
    lines = [
        f"# Notebook 10 Ultra-WR & Fast-Scale Audit (`{run_id}`)",
        "",
        f"- **Archive Scope:** `{total_windows}` total BTC 5m windows (`Dev = {dev_windows}w`, `Held-Out OOS = {oos_windows}w`)",
        f"- **Live Incumbent (`M08_ER20_R46P50`):** `{live_m08_row.get('full_trades', 0)}` trades | WR `{live_m08_row.get('full_wr_pct', 0.0):.2f}%` (OOS `{live_m08_row.get('oos_wr_pct', 0.0):.2f}%`) | Bot 6 MC Med `${live_m08_row.get('mc30_b6_med_wealth_usd', 0.0):.2f}` | Ruin `{live_m08_row.get('mc30_b6_ruin_pct', 0.0):.2f}%`",
        f"- **`/paper2/` Champion (`M39__R55_VR__R62_TwapGuard`):** `{inc_m39_row.get('full_trades', 0)}` trades | WR `{inc_m39_row.get('full_wr_pct', 0.0):.2f}%` (OOS `{inc_m39_row.get('oos_wr_pct', 0.0):.2f}%`) | `{m39_loss_count}` historical losses | Bot 6 W35 `${inc_m39_row.get('bot6_w35_wealth_usd', 0.0):.2f}` (`{inc_m39_row.get('bot6_green_days', 0)}G:{inc_m39_row.get('bot6_red_days', 0)}R`) | Bot 6 MC Med `${inc_m39_row.get('mc30_b6_med_wealth_usd', 0.0):.2f}` (`{inc_m39_row.get('mc30_b6_ruin_pct', 0.0):.2f}%` ruin)",
        "",
        f"## Top Ultra-WR Leaderboard (Target WR >= `{min_wr_gate_pct:.2f}%`, `$20` Seed Bot 6/4 `W35`)",
        "",
        "| Rank | Candidate | Model | Trades (vs M39) | Full WR | OOS WR | OOS PF | Bot6 G:R | Bot6 W35 | Bot6 c50 | Bot4 W35 | Bot6H W35 | MC30 B6 Med | MC30 Ruin |",
        "|---:|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|",
    ]
    for i, r in enumerate(leaderboard_rows[:15], 1):
        lines.append(
            f"| {i} | `{r['candidate_id']}` | `{r['model_short']}` | {r['full_trades']} ({r['vol_ratio_vs_m39_pct']:.1f}%) | "
            f"**{r['full_wr_pct']:.2f}%** | {r['oos_wr_pct']:.2f}% | {r['oos_pf']:.2f} | "
            f"{r['bot6_green_days']}G:{r['bot6_red_days']}R | ${r['bot6_w35_wealth_usd']:.2f} | ${r['bot6_c50_w35_wealth_usd']:.2f} | "
            f"${r['bot4_w35_wealth_usd']:.2f} | ${r['bot6h_w35_wealth_usd']:.2f} | ${r['mc30_b6_med_wealth_usd']:.2f} | {r['mc30_b6_ruin_pct']:.2f}% |"
        )
    return "\n".join(lines) + "\n"


def _compute_chunk_ranges(n: int, chunk_size: int) -> List[Tuple[int, int]]:
    step = max(1, int(chunk_size))
    return [(pos, min(n, pos + step)) for pos in range(0, n, step)]


class UltraWRBenchmarkRunner:
    """Chunked, multi-core, low-RAM Kaggle Notebook 10 orchestrator."""

    def __init__(
        self,
        cfg: UltraWRBenchmarkConfig,
        s3_client: Optional[Any] = None,
        bucket: Optional[str] = None,
    ):
        self.cfg = cfg
        if s3_client is not None and bucket:
            self.s3 = s3_client
            self.bucket = bucket
        else:
            s3_cfg = resolve_s3_config(
                raw_prefix=self.cfg.raw_prefix,
                research_prefix=self.cfg.runs_prefix,
                use_kaggle_secrets=True,
            )
            self.bucket = bucket or s3_cfg.bucket
            if s3_client is not None:
                self.s3 = s3_client
            elif s3_cfg.aws_access_key_id and s3_cfg.aws_secret_access_key:
                self.s3 = create_s3_client(s3_cfg)
            else:
                self.s3 = None

    def _log(self, msg: str) -> None:
        print(msg, flush=True)

    def _prepare_dataset(self, progress: PipelineProgressTracker) -> Tuple[Path, Dict[str, Any], List[ParsedWindowStream], int]:
        progress.set_stage("[1/6] S3 ETL & Parquet Sync", total=0, unit="windows", reset_best=True)
        new_etl_windows = 0
        if self.cfg.mode == "weekend_incremental":
            target_cache = Path(self.cfg.working_cache_dir or (Path(self.cfg.working_dir) / "parquet_cache"))
            target_cache.mkdir(parents=True, exist_ok=True)
            if self.cfg.cache_dir is not None and (Path(self.cfg.cache_dir) / "dataset_manifest.json").exists():
                self._log(f"[1/6] Copying prior Parquet cache {self.cfg.cache_dir} -> {target_cache}")
                _copy_prior_cache(Path(self.cfg.cache_dir), target_cache)
            if self.s3 is not None and self.bucket:
                self._log(f"[1/6] Parallel S3 sync s3://{self.bucket}/{self.cfg.raw_prefix} (workers={self.cfg.etl_download_workers})...")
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
                        download_workers=self.cfg.etl_download_workers,
                        parse_workers=self.cfg.etl_parse_workers,
                        progress_callback=lambda done, tot, fn: progress.update(completed=done, total=tot, substep=fn or "s3"),
                    )
                    new_etl_windows = etl_res.windows_processed
            active_cache = target_cache
        else:
            if self.cfg.cache_dir is None:
                raise ValueError("cache_dir is required when mode='parquet_only'")
            active_cache = Path(self.cfg.cache_dir)
            progress.update(completed=1, total=1, substep="parquet_cache")

        manifest, all_windows = load_windows_from_parquet_cache(active_cache)
        return active_cache, manifest, all_windows, new_etl_windows

    @staticmethod
    def _compose_candidate_cfg(spec: CandidateSpec) -> ResearchConfiguration:
        return compose_configuration(
            model_id=spec.model_id,
            rule_ids=spec.rule_ids,
            compounding_ids=("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"),
            rule_param_overrides=spec.rule_overrides,
            config_id_suffix=spec.candidate_id,
        )

    def _run_configs_on_windows_chunked(
        self,
        cfgs: Sequence[ResearchConfiguration],
        windows: Sequence[ParsedWindowStream],
        progress: PipelineProgressTracker,
        panel_cache_dir: Optional[Path] = None,
        initial_resume_states: Optional[Dict[str, Any]] = None,
        capture_resume_states: bool = True,
        warmup_prefix_windows: Sequence[ParsedWindowStream] = (),
        forensic_cids: Sequence[str] = (),
        forensic_out: Optional[List[Dict[str, Any]]] = None,
        split_tag_by_ws: Optional[Dict[int, str]] = None,
        win_sample_limit: int = 12,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """
        Evaluate `cfgs` over `windows` in bounded `stream_chunk_windows` slices (`< 3 GB` RAM),
        reusing cached chunk panels on disk when `len(chunks) > 1` so Stage B & OOS avoid duplicate work.
        """
        eligible = [
            pw
            for pw in windows
            if pw.columns and pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
        ]
        if not eligible or not cfgs:
            return {}, dict(initial_resume_states or {})

        chunk_size = max(4, int(self.cfg.stream_chunk_windows))
        ranges = _compute_chunk_ranges(len(eligible), chunk_size)
        warmup = max(0, int(self.cfg.warmup_windows))
        prefix_elig = [
            pw
            for pw in warmup_prefix_windows
            if pw.columns and pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
        ]
        resume_map: Dict[str, Any] = dict(initial_resume_states or {})
        trades_by_cid: Dict[str, List[SimPosition]] = {c.config_id: [] for c in cfgs}
        net_pnl_by_cid: Dict[str, float] = {c.config_id: 0.0 for c in cfgs}
        win_sampled_cids: set[str] = set()

        use_disk_panel_cache = panel_cache_dir is not None and len(ranges) > 1
        if use_disk_panel_cache and panel_cache_dir is not None:
            panel_cache_dir.mkdir(parents=True, exist_ok=True)

        for c_idx, (start_i, end_i) in enumerate(ranges):
            cache_file = (panel_cache_dir / f"chunk_{c_idx:04d}.pkl") if use_disk_panel_cache and panel_cache_dir else None
            if cache_file is not None and cache_file.exists():
                with cache_file.open("rb") as fh:
                    chunk_panels = pickle.load(fh)
            else:
                warm_start = max(0, start_i - warmup)
                warm_part = list(eligible[warm_start:start_i])
                need_prefix = max(0, warmup - len(warm_part))
                if need_prefix > 0 and prefix_elig:
                    warm_part = list(prefix_elig[-need_prefix:]) + warm_part
                sub_slice = warm_part + list(eligible[start_i:end_i])
                skip_n = len(warm_part)
                min_model_start = min((float(c.effective_entry_start_sec) for c in cfgs), default=220.0)
                eff_snap_cut = min(float(self.cfg.snapshot_start_elapsed_sec), max(0.0, min_model_start - 5.0))
                computed = precompute_window_feature_panels(
                    sub_slice,
                    default_stake_usd=self.cfg.flat_extract_stake_usd,
                    max_workers=self.cfg.precompute_workers,
                    warmup_windows=self.cfg.warmup_windows,
                    l2_start_elapsed_sec=self.cfg.l2_start_elapsed_sec,
                    snapshot_start_elapsed_sec=eff_snap_cut,
                    progress_callback=lambda done, tot: progress.update(
                        completed=min(len(eligible), start_i + max(0, done - skip_n)),
                        total=len(eligible),
                    ),
                )
                target_ws = {int(pw.manifest.window_start) for pw in eligible[start_i:end_i]}
                chunk_panels = tuple(p for p in computed if int(p.manifest.window_start) in target_ws)
                del computed
                if cache_file is not None:
                    with cache_file.open("wb") as fh:
                        pickle.dump(chunk_panels, fh, protocol=pickle.HIGHEST_PROTOCOL)

            chunk_windows = eligible[start_i:end_i]
            reps = run_configurations_parallel(
                cfgs,
                chunk_windows,
                precomputed_panels=chunk_panels,
                max_workers=self.cfg.replay_workers,
                initial_equity_usd=100.0,
                flat_benchmark_stake_usd=self.cfg.flat_extract_stake_usd,
                allow_partial_fills=self.cfg.allow_partial_fills,
                slim_reports=False,
                resume_states=resume_map if resume_map else None,
                capture_resume_states=True,
                progress_callback=lambda cid, rep: progress.record_candidate(
                    cid,
                    rep.net_pnl_usd,
                    increment=(c_idx == len(ranges) - 1),
                ),
            )

            panels_by_ws = {int(p.manifest.window_start): p for p in chunk_panels} if forensic_cids else {}
            for cid, rep in reps.items():
                if rep.resume_state is not None:
                    resume_map[cid] = rep.resume_state
                    all_tr_so_far = list(rep.resume_state.trades or [])
                else:
                    all_tr_so_far = list(rep.trades or [])
                trades_by_cid[cid] = all_tr_so_far
                net_pnl_by_cid[cid] = float(rep.net_pnl_usd)
                if forensic_out is not None and cid in forensic_cids and split_tag_by_ws is not None and panels_by_ws:
                    chunk_tr = [t for t in all_tr_so_far if int(t.window_start) in panels_by_ws]
                    if chunk_tr:
                        limit_wins = 0 if cid in win_sampled_cids else win_sample_limit
                        forensic_out.extend(
                            extract_forensic_rows(chunk_tr, panels_by_ws, split_tag_by_ws, win_sample_limit=limit_wins)
                        )
                        if any(t.pnl_usd > 0 for t in chunk_tr):
                            win_sampled_cids.add(cid)

            panels_by_ws.clear()
            del chunk_panels, reps
            clear_worker_panels()
            trim_process_heap()

        summary_reports: Dict[str, Any] = {}
        for cid in trades_by_cid:
            tr_sorted = sorted(trades_by_cid[cid], key=lambda t: (t.window_start, t.opened_at_ts))
            net_sum = round(sum(float(t.pnl_usd) for t in tr_sorted), 4)
            summary_reports[cid] = {
                "trades": tr_sorted,
                "net_pnl_usd": net_sum,
                "resume_state": resume_map.get(cid),
            }
        return summary_reports, (resume_map if capture_resume_states else {})

    def run(self) -> UltraWRBenchmarkResult:
        working_dir = Path(self.cfg.working_dir)
        working_dir.mkdir(parents=True, exist_ok=True)
        panel_cache_dev = working_dir / "_panel_cache_dev"
        panel_cache_oos = working_dir / "_panel_cache_oos"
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
            tail_n = min(len(dev_windows), int(self.cfg.warmup_windows))
            tail_ws = [pw.manifest.window_start for pw in dev_windows[-tail_n:]] if tail_n > 0 else []
            split_tag_by_ws = {int(pw.manifest.window_start): "DEV" for pw in dev_windows}
            for pw in oos_windows:
                split_tag_by_ws[int(pw.manifest.window_start)] = "OOS"
            progress.update(completed=1, total=1, substep="done")
            self._log(f"[2/6] Dataset Split: total={len(all_windows)}w -> Dev={len(dev_windows)}w, OOS={len(oos_windows)}w")

            # Stage 3: Chunked Dev Screen (Stage A + M08/M39 Forensic Losses)
            stage_a_cands = build_ultra_stage_a_candidates()
            cfgs_a = [self._compose_candidate_cfg(c) for c in stage_a_cands]
            spec_a_by_cid = {cfg.config_id: spec for cfg, spec in zip(cfgs_a, stage_a_cands)}
            cfg_a_by_cid = {cfg.config_id: cfg for cfg in cfgs_a}

            m08_cid = next((cfg.config_id for cfg, spec in zip(cfgs_a, stage_a_cands) if spec.candidate_id == "M08_ER20_R46P50"), "")
            m39_cid = next((cfg.config_id for cfg, spec in zip(cfgs_a, stage_a_cands) if spec.candidate_id == "M39__R55_VR__R62_TwapGuard"), "")
            forensic_m08: List[Dict[str, Any]] = []
            forensic_m39: List[Dict[str, Any]] = []

            progress.set_stage("[3/6] Stage A & M08 Forensics · Chunked Dev", total=len(cfgs_a), unit="cands", reset_best=True)
            dev_reps_a, dev_resume_a = self._run_configs_on_windows_chunked(
                cfgs_a,
                dev_windows,
                progress=progress,
                panel_cache_dir=panel_cache_dev,
                forensic_cids=[x for x in (m08_cid,) if x],
                forensic_out=forensic_m08,
                split_tag_by_ws=split_tag_by_ws,
                win_sample_limit=15,
            )

            stage_a_dev_rows: List[Dict[str, Any]] = []
            for cid, rep in dev_reps_a.items():
                spec = spec_a_by_cid[cid]
                dev_evs = extract_trade_events(rep["trades"], split_tag="DEV")
                row_d, _ = _summarize_ultra_signal(
                    spec=spec,
                    cfg=cfg_a_by_cid[cid],
                    full_events=dev_evs,
                    oos_events=(),
                    flat2_net_usd=rep["net_pnl_usd"],
                    seed_usd=self.cfg.seed_equity_usd,
                    cap_usd=self.cfg.active_cap_usd,
                    alt_cap_usd=self.cfg.alt_active_cap_usd,
                )
                stage_a_dev_rows.append(row_d)

            m39_dev = next((r for r in stage_a_dev_rows if r["candidate_id"] == "M39__R55_VR__R62_TwapGuard"), None)
            m39_dev_trades = max(1, int(m39_dev["full_trades"])) if m39_dev else 1
            top_models = select_top_ultra_models(stage_a_dev_rows, m39_trades=m39_dev_trades, top_k=self.cfg.stage_b_top_models)
            self._log(f"[3/6] Stage A Dev screen complete (M39 Dev trades={m39_dev_trades}). Top Stage-B models: {top_models}")

            # Stage 4: Stage B Dev Replay (reusing chunked panels!)
            stage_b_cands = build_ultra_stage_b_candidates(top_models)
            cfgs_b_all = [self._compose_candidate_cfg(c) for c in stage_b_cands]
            cfgs_b_new = [cfg for cfg in cfgs_b_all if cfg.config_id not in dev_reps_a]
            progress.set_stage("[4/6] Stage B · Chunked Dev L2 Replay", total=len(cfgs_b_new), unit="cands", reset_best=True)
            dev_reps_b_new, dev_resume_b_new = self._run_configs_on_windows_chunked(
                cfgs_b_new,
                dev_windows,
                progress=progress,
                panel_cache_dir=panel_cache_dev,
            )

            dev_reps_all = {**dev_reps_a, **dev_reps_b_new}
            dev_resume_all = {**dev_resume_a, **dev_resume_b_new}
            shutil.rmtree(panel_cache_dev, ignore_errors=True)
            if has_disk_cache:
                strip_raw_ticks(dev_windows)
            trim_process_heap()

            # Stage 4B: Chunked OOS Precompute + Replay (resuming Dev state seamlessly!)
            unique_cfg_map: Dict[str, ResearchConfiguration] = {cfg.config_id: cfg for cfg in cfgs_a + cfgs_b_all}
            unique_cfgs = list(unique_cfg_map.values())
            oos_eligible_input = (
                (load_windows_from_parquet_cache(active_cache)[1] if has_disk_cache else list(all_windows))
            )
            by_ws_all = {int(pw.manifest.window_start): pw for pw in oos_eligible_input}
            oos_ws_set = [int(pw.manifest.window_start) for pw in oos_windows]
            tail_plus_oos = [by_ws_all[ws] for ws in tail_ws + oos_ws_set if ws in by_ws_all and by_ws_all[ws].columns]
            # Wait: we only execute replay on oos_windows while passing tail_warm to warmup precompute
            tail_warm_slice = [by_ws_all[ws] for ws in tail_ws if ws in by_ws_all and by_ws_all[ws].columns]
            oos_slice = [by_ws_all[ws] for ws in oos_ws_set if ws in by_ws_all and by_ws_all[ws].columns]
            del oos_eligible_input, by_ws_all, tail_plus_oos

            progress.set_substep("[4/6] Stage A+B · Chunked OOS Precompute & Replay", total=len(unique_cfgs), completed=0, unit="cands")
            oos_reps_all: Dict[str, Any] = {}
            if oos_slice:
                oos_reps_all, _ = self._run_configs_on_windows_chunked(
                    unique_cfgs,
                    oos_slice,
                    progress=progress,
                    panel_cache_dir=panel_cache_oos,
                    initial_resume_states=dev_resume_all,
                    capture_resume_states=False,
                    warmup_prefix_windows=tail_warm_slice,
                    forensic_cids=[x for x in (m08_cid, m39_cid) if x],
                    forensic_out=forensic_m39,
                    split_tag_by_ws=split_tag_by_ws,
                    win_sample_limit=15,
                )
            if has_disk_cache:
                strip_raw_ticks(all_windows)
                strip_raw_ticks(tail_warm_slice + oos_slice)
            shutil.rmtree(panel_cache_oos, ignore_errors=True)
            del dev_resume_all, tail_warm_slice, oos_slice

            oos_start_ws = min((int(pw.manifest.window_start) for pw in oos_windows), default=0)

            def _collect_group(
                cands_seq: Sequence[CandidateSpec],
                cfgs_seq: Sequence[ResearchConfiguration],
            ) -> Tuple[List[Dict[str, Any]], List[CommitteeCandidate], Dict[str, Tuple[List[TradeReturnEvent], List[TradeReturnEvent], ResearchConfiguration]]]:
                g_rows: List[Dict[str, Any]] = []
                g_cc: List[CommitteeCandidate] = []
                g_streams: Dict[str, Tuple[List[TradeReturnEvent], List[TradeReturnEvent], ResearchConfiguration]] = {}
                for spec, cfg in zip(cands_seq, cfgs_seq):
                    cid = cfg.config_id
                    if cid in oos_reps_all and oos_reps_all[cid]["trades"]:
                        combined_tr = list(oos_reps_all[cid]["trades"])
                        flat_net = float(oos_reps_all[cid]["net_pnl_usd"])
                    else:
                        combined_tr = list(dev_reps_all.get(cid, {}).get("trades", []))
                        flat_net = float(dev_reps_all.get(cid, {}).get("net_pnl_usd", 0.0))
                    all_evs: List[TradeReturnEvent] = []
                    oos_evs: List[TradeReturnEvent] = []
                    for pos in sorted(combined_tr, key=lambda t: (t.window_start, t.opened_at_ts)):
                        tag = "OOS" if (oos_start_ws > 0 and int(pos.window_start) >= int(oos_start_ws)) else "DEV"
                        evs = extract_trade_events([pos], split_tag=tag)
                        all_evs.extend(evs)
                        if tag == "OOS":
                            oos_evs.extend(evs)
                    row, cc = _summarize_ultra_signal(
                        spec=spec,
                        cfg=cfg,
                        full_events=all_evs,
                        oos_events=oos_evs,
                        flat2_net_usd=flat_net,
                        seed_usd=self.cfg.seed_equity_usd,
                        cap_usd=self.cfg.active_cap_usd,
                        alt_cap_usd=self.cfg.alt_active_cap_usd,
                    )
                    g_rows.append(row)
                    g_cc.append(cc)
                    g_streams[spec.candidate_id] = (all_evs, oos_evs, cfg)
                return g_rows, g_cc, g_streams

            stage_a_rows, _, _ = _collect_group(stage_a_cands, cfgs_a)
            stage_b_rows, committee_cands, streams_by_id = _collect_group(stage_b_cands, cfgs_b_all)
            del dev_reps_all, oos_reps_all

            m39_full = next((r for r in stage_b_rows if r["candidate_id"] == "M39__R55_VR__R62_TwapGuard"), None)
            m39_trades = max(1, int(m39_full["full_trades"])) if m39_full else 1
            for r in stage_a_rows + stage_b_rows:
                r["vol_ratio_vs_m39_pct"] = round(int(r["full_trades"]) / m39_trades * 100.0, 2)

            # Stage 5: Bot 6 (33/67), Bot 4 (20/80) & Bot 6-Hybrid (40/60) Block-Bootstrap MC
            min_vol_trades = math.floor(self.cfg.min_m39_volume_ratio * m39_trades)
            sorted_for_mc = sorted(
                stage_b_rows,
                key=lambda r: (
                    int(r["full_trades"]) >= min_vol_trades,
                    float(r["full_wr_pct"]),
                    float(r["bot6_w35_wealth_usd"]),
                    float(r["oos_wr_pct"]),
                ),
                reverse=True,
            )
            shortlist_ids: List[str] = []
            for r in sorted_for_mc:
                if r["candidate_id"] not in shortlist_ids and len(shortlist_ids) < self.cfg.top_fast_mc_candidates:
                    shortlist_ids.append(r["candidate_id"])
            for anchor_id in ("M39__R55_VR__R62_TwapGuard", "M08_ER20_R46P50"):
                if anchor_id in streams_by_id and anchor_id not in shortlist_ids:
                    shortlist_ids.append(anchor_id)

            full_mc_ids = {"M39__R55_VR__R62_TwapGuard", "M08_ER20_R46P50"}
            for r in sorted_for_mc[: self.cfg.top_full_mc_candidates]:
                full_mc_ids.add(r["candidate_id"])

            progress.set_stage("[5/6] Bot6/Bot4/Bot6H W35 10k MC", total=len(shortlist_ids), unit="cands", reset_best=True)
            row_by_cid = {r["candidate_id"]: r for r in stage_b_rows}
            mc_summary_rows: List[Dict[str, Any]] = []
            for idx, cid in enumerate(shortlist_ids):
                all_evs, oos_evs, cfg = streams_by_id[cid]
                mc_events = oos_evs if len(_events_by_ist_day(oos_evs)) >= 5 else all_evs
                n_paths = self.cfg.n_mc_full_paths if cid in full_mc_ids else self.cfg.n_mc_fast_paths
                mc_b6 = simulate_bot_monte_carlo(
                    events=mc_events,
                    bot=BOT6_SPEC,
                    initial_seed_usd=self.cfg.seed_equity_usd,
                    active_cap_usd=self.cfg.active_cap_usd,
                    withdrawal_policy=W35_FROM20_POLICY,
                    horizon_days=self.cfg.mc_horizon_days,
                    n_paths=n_paths,
                    seed=self.cfg.mc_seed + idx,
                )
                mc_b4 = simulate_bot_monte_carlo(
                    events=mc_events,
                    bot=BOT4_SPEC,
                    initial_seed_usd=self.cfg.seed_equity_usd,
                    active_cap_usd=self.cfg.active_cap_usd,
                    withdrawal_policy=W35_FROM20_POLICY,
                    horizon_days=self.cfg.mc_horizon_days,
                    n_paths=n_paths,
                    seed=self.cfg.mc_seed + 1000 + idx,
                )
                mc_b6h = simulate_bot_monte_carlo(
                    events=mc_events,
                    bot=BOT6_HYBRID40_SPEC,
                    initial_seed_usd=self.cfg.seed_equity_usd,
                    active_cap_usd=self.cfg.active_cap_usd,
                    withdrawal_policy=W35_FROM20_POLICY,
                    horizon_days=self.cfg.mc_horizon_days,
                    n_paths=n_paths,
                    seed=self.cfg.mc_seed + 2000 + idx,
                )
                mc_full_b6 = simulate_bot_monte_carlo(
                    events=all_evs,
                    bot=BOT6_SPEC,
                    initial_seed_usd=self.cfg.seed_equity_usd,
                    active_cap_usd=self.cfg.active_cap_usd,
                    withdrawal_policy=W35_FROM20_POLICY,
                    horizon_days=self.cfg.mc_horizon_days,
                    n_paths=min(n_paths, 4000),
                    seed=self.cfg.mc_seed + 3000 + idx,
                )
                base_r = row_by_cid.get(cid)
                if base_r is not None:
                    base_r["mc30_paths"] = n_paths
                    base_r["mc30_b6_med_wealth_usd"] = mc_b6["median_wealth_usd"]
                    base_r["mc30_b6_p05_wealth_usd"] = mc_b6["p05_wealth_usd"]
                    base_r["mc30_b6_p95_dd_pct"] = mc_b6["p95_dd_pct"]
                    base_r["mc30_b6_ruin_pct"] = mc_b6["ruin_prob_pct"]
                    base_r["mc30_b4_med_wealth_usd"] = mc_b4["median_wealth_usd"]
                    base_r["mc30_b4_ruin_pct"] = mc_b4["ruin_prob_pct"]
                    base_r["mc30_b6h_med_wealth_usd"] = mc_b6h["median_wealth_usd"]
                    base_r["mc30_b6h_ruin_pct"] = mc_b6h["ruin_prob_pct"]

                mc_summary_rows.append(
                    {
                        "candidate_id": cid,
                        "model_id": cfg.model.model_id,
                        "n_paths": n_paths,
                        "full_wr_pct": base_r["full_wr_pct"] if base_r else 0.0,
                        "oos_wr_pct": base_r["oos_wr_pct"] if base_r else 0.0,
                        "oos_b6_med_wealth_usd": mc_b6["median_wealth_usd"],
                        "oos_b6_ruin_pct": mc_b6["ruin_prob_pct"],
                        "full_b6_med_wealth_usd": mc_full_b6["median_wealth_usd"],
                        "full_b6_ruin_pct": mc_full_b6["ruin_prob_pct"],
                        "oos_b4_med_wealth_usd": mc_b4["median_wealth_usd"],
                        "oos_b4_ruin_pct": mc_b4["ruin_prob_pct"],
                        "oos_b6h_med_wealth_usd": mc_b6h["median_wealth_usd"],
                        "oos_b6h_ruin_pct": mc_b6h["ruin_prob_pct"],
                        "mc_gate_passed": (
                            float(base_r["full_wr_pct"]) >= self.cfg.min_wr_gate_pct
                            and mc_b6["ruin_prob_pct"] <= 0.05
                            and mc_b4["ruin_prob_pct"] <= 0.01
                        )
                        if base_r
                        else False,
                    }
                )
                progress.record_candidate(cid, float(mc_b6["median_wealth_usd"]), increment=True)

            # Stage 6: Ranking & S3 Export
            progress.set_stage("[6/6] Ranking & S3 Export", total=1, unit="bundle", reset_best=False)
            leaderboard_rows = sorted(
                stage_b_rows,
                key=lambda r: (
                    int(r["full_trades"]) >= min_vol_trades and float(r["full_wr_pct"]) >= self.cfg.min_wr_gate_pct,
                    int(r["full_trades"]) >= min_vol_trades,
                    float(r["full_wr_pct"]),
                    float(r["mc30_b6_med_wealth_usd"]),
                    -float(r["mc30_b6_ruin_pct"]),
                ),
                reverse=True,
            )

            outcome = run_committee_funnel(committee_cands)
            inc_m39 = row_by_cid.get("M39__R55_VR__R62_TwapGuard", {})
            live_m08 = row_by_cid.get("M08_ER20_R46P50", {})
            m39_losses_only = [r for r in forensic_m39 if r.get("outcome") == "LOSS"]
            rec_md = _format_paper2_upgrade_audit_md(
                run_id=self.cfg.run_id,
                total_windows=len(all_windows),
                dev_windows=len(dev_windows),
                oos_windows=len(oos_windows),
                inc_m39_row=inc_m39,
                live_m08_row=live_m08,
                leaderboard_rows=leaderboard_rows,
                m39_loss_count=len(m39_losses_only),
                min_wr_gate_pct=self.cfg.min_wr_gate_pct,
            )

            export_root = Path(self.cfg.export_root or (working_dir / "exports"))
            ckpt_dir = working_dir / "checkpoints" / self.cfg.run_id
            ledger = ExperimentLedger(
                ckpt_dir,
                run_id=self.cfg.run_id,
                dataset_manifest_sha256=sha256,
                git_commit_sha=self.cfg.git_commit_sha,
            )
            experiments_all = ledger.fetch_all_records(all_runs=True)
            export_summary = export_run_bundle(
                output_dir=export_root,
                run_id=self.cfg.run_id,
                dataset_manifest=manifest,
                outcome=outcome,
                experiments=experiments_all,
                mc_rows=mc_summary_rows[:250],
                git_commit_sha=self.cfg.git_commit_sha,
                s3_client=self.s3,
                bucket=self.bucket,
                research_prefix=self.cfg.runs_prefix,
                extra_text_files={
                    "m08_forensic_losses.csv": _rows_to_csv_text(forensic_m08),
                    "m39_forensic_losses.csv": _rows_to_csv_text(forensic_m39),
                    "ultra_wr_stage_a.csv": _rows_to_csv_text(stage_a_rows),
                    "ultra_wr_stage_b.csv": _rows_to_csv_text(stage_b_rows),
                    "ultra_wr_leaderboard.csv": _rows_to_csv_text(leaderboard_rows),
                    "ultra_wr_mc_summary.csv": _rows_to_csv_text(mc_summary_rows),
                    "PAPER2_UPGRADE_AUDIT.md": rec_md,
                    "validation_report.md": _format_validation_report_md(outcome, self.cfg.run_id),
                },
            )
            ledger.close()
            progress.update(completed=1, total=1, substep="done")

            return UltraWRBenchmarkResult(
                run_id=self.cfg.run_id,
                dataset_manifest_sha256=sha256,
                total_windows=len(all_windows),
                new_etl_windows=new_etl_windows,
                dev_windows=len(dev_windows),
                oos_windows=len(oos_windows),
                m39_baseline_trades=m39_trades,
                forensic_rows=forensic_m39 + forensic_m08,
                stage_a_rows=stage_a_rows,
                stage_b_rows=stage_b_rows,
                leaderboard_rows=leaderboard_rows,
                mc_summary_rows=mc_summary_rows,
                committee_outcome=outcome,
                export_summary=export_summary,
            )
        finally:
            progress.stop()
