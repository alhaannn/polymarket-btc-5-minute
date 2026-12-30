"""
High-Win-Rate & Volume-Upgrade Quantitative Benchmark (`high_wr_upgrade_benchmark.py`).

Designed for Kaggle Notebook 09 (`09_high_wr_volume_upgrade.ipynb`) across ~6,500+
recorded Polymarket BTC 5m windows:
1. Dismantles noisy legacy models in the search pass and benchmarks 10 purpose-built
   High-WR & Volume-Upgrade models (`M37-M46`) + 8 anti-chop / TWAP-lock / guarded-exit
   rules (`R55-R62`) atop exact cached Parquet features (zero schema rebuild).
2. Stage 0 Forensic M08 Loss Audit (`m08_forensic_losses.csv`) capturing entry microstructure
   features on every `M08_ER20_R46P50` loss vs sample wins to quantify rule separation.
3. Stage A Model Screen (`M08/M05/M10` anchors + `M37-M46` x `{R46P50_1.5s, R62_TwapGuard, Hold}`)
   followed by Stage B Curated Rule Matrix (`top 6 models x 10 rule bundles x 3 exits`).
4. Direct `Bot 6 (33/67, 1L, $10 Seed, $25 Cap, W35 $10 Floor)` and
   `Bot 4 (20/80, 1L, $10 Seed, $25 Cap, W35 $10 Floor)` replay + `10,000`-path block MC.
5. Certifies winners into two clear volume leaderboards vs `M08_ER20_R46P50`:
   - Tier A (`>= 85%` of M08 trades): max WR & lowest ruin / red days.
   - Tier B (`>= 115%` of M08 trades): `>= +15%` higher trade count without chop collapse.
6. Exports lightweight `.csv` / `.md` artifacts including `PAPER2_SHADOW_RECOMMENDATION.md`
   pullable locally via `scripts/fetch_kaggle_results.py --light`.
"""
from __future__ import annotations

import datetime
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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
    create_s3_client,
    list_raw_archives,
    load_windows_from_parquet_cache,
    resolve_s3_config,
    run_streaming_etl,
)
from polybot.research.models import HIGH_WR_MODEL_IDS, get_model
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
from polybot.research.checkpoint import ExperimentLedger, export_run_bundle
from polybot.research.checkpoint.exporter import _format_validation_report_md
from polybot.research.validation import CommitteeCandidate, CommitteeOutcome, run_committee_funnel, split_chronological


W35_LIVE_FLOOR10 = WithdrawalPolicySpec(
    policy_id="W35_From10",
    label="35% Daily Profit Skim (>=$10 Live Parity)",
    start_equity_threshold_usd=10.0,
    reserve_floor_usd=10.0,
    fixed_skim_pct=0.35,
)

W0_COMPOUND100 = WITHDRAWAL_POLICIES[0]

BOT6_SPEC: BotStrategySpec = next(b for b in SIX_BOT_SPECS if b.bot_id == "Bot6_Split33_Ratchet40_1L")
BOT4_SPEC: BotStrategySpec = next(b for b in SIX_BOT_SPECS if b.bot_id == "Bot4_Split20_Ratchet40_1L")


@dataclass(frozen=True)
class CandidateSpec:
    """Declarative specification for one Stage A or Stage B evaluated candidate."""

    candidate_id: str
    stage: str  # "STAGE_A" | "STAGE_B"
    model_id: str
    rule_ids: Tuple[str, ...]
    rule_overrides: Dict[str, Dict[str, Any]]
    exit_tag: str  # "R46P50_15s" | "R62_TwapGuard" | "Hold" | "SpotAdv50" | "R46Pure"
    bundle_tag: str
    is_incumbent: bool = False
    is_anchor: bool = False


EXIT_CONFIGS: Tuple[Tuple[str, Tuple[str, ...], Dict[str, Dict[str, Any]]], ...] = (
    (
        "R46P50_15s",
        ("R46_TrailingProbStop",),
        {"R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "max_exit_prob": 0.50, "persist_sec": 1.5}},
    ),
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
    ("Hold", (), {}),
)

CURATED_RULE_BUNDLES: Tuple[Tuple[str, Tuple[str, ...], Dict[str, Dict[str, Any]]], ...] = (
    ("ER20", ("R18_KamaEfficiency",), {"R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20}}),
    ("R55_AdapER", ("R55_AdaptiveER_TwapLock",), {}),
    ("R55_VR", ("R55_AdaptiveER_TwapLock", "R56_VarianceRatioTrend"), {}),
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
    (
        "R55_Jump_TwapStr",
        ("R55_AdaptiveER_TwapLock", "R58_JumpCooldown20s", "R61_TwapLeadStrength"),
        {},
    ),
    (
        "ER15_VR_Per15_Jump",
        ("R18_KamaEfficiency", "R56_VarianceRatioTrend", "R57_SidePersistence15s", "R58_JumpCooldown20s"),
        {"R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.15}},
    ),
    (
        "ER20_FullShield",
        (
            "R18_KamaEfficiency",
            "R56_VarianceRatioTrend",
            "R57_SidePersistence15s",
            "R58_JumpCooldown20s",
            "R60_BookImbalanceAlign",
        ),
        {"R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20}},
    ),
    (
        "NoChop_VR_Per15_Book",
        ("R56_VarianceRatioTrend", "R57_SidePersistence15s", "R60_BookImbalanceAlign", "R31_OFIAlignment"),
        {},
    ),
    (
        "ER20_OFI_Overext",
        ("R18_KamaEfficiency", "R22_ZScoreOverextCap", "R31_OFIAlignment"),
        {"R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.20}},
    ),
)


@dataclass
class HighWRBenchmarkConfig:
    run_id: str
    mode: str = "weekend_incremental"  # "weekend_incremental" | "parquet_only"
    cache_dir: Optional[Path] = None
    working_dir: Path = Path("data/research_high_wr")
    working_cache_dir: Optional[Path] = None
    export_root: Optional[Path] = None
    raw_prefix: str = "raw/"
    runs_prefix: str = "research/runs/"
    target_s3_window_count: Optional[int] = None
    etl_batch_size: int = 250
    sample_interval_ms: int = 400
    train_ratio: float = 0.50
    val_ratio: float = 0.20  # Dev = 70%, Held-Out OOS = 30%
    warmup_windows: int = 36
    precompute_workers: int = 1
    replay_workers: int = 1
    flat_extract_stake_usd: float = 2.00
    allow_partial_fills: bool = False
    stage_b_top_models: int = 6
    tier_a_min_volume_ratio: float = 0.85  # <= 15% fewer trades than M08_ER20_R46P50
    tier_b_min_volume_ratio: float = 1.15  # >= +15% more trades than M08_ER20_R46P50
    seed_equity_usd: float = 10.0
    active_cap_usd: float = 25.0
    top_fast_mc_candidates: int = 28
    top_full_mc_candidates: int = 12
    n_mc_fast_paths: int = 2000
    n_mc_full_paths: int = 10000
    mc_horizon_days: int = 30
    mc_seed: int = 20261230
    log_interval_sec: float = 5.0
    console_log_interval_sec: float = 45.0
    git_commit_sha: str = ""


@dataclass
class HighWRBenchmarkResult:
    run_id: str
    dataset_manifest_sha256: str
    total_windows: int
    new_etl_windows: int
    dev_windows: int
    oos_windows: int
    incumbent_full_trades: int
    forensic_rows: List[Dict[str, Any]]
    stage_a_rows: List[Dict[str, Any]]
    stage_b_rows: List[Dict[str, Any]]
    tier_a_rows: List[Dict[str, Any]]
    tier_b_rows: List[Dict[str, Any]]
    mc_summary_rows: List[Dict[str, Any]]
    committee_outcome: CommitteeOutcome
    export_summary: Dict[str, Any]


def build_stage_a_candidates() -> List[CandidateSpec]:
    """Build Stage A anchors (`M08/M05/M10`) + all 10 new `M37-M46` models."""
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
            bundle_tag="ER20_INCUMBENT",
            is_incumbent=True,
            is_anchor=True,
        ),
        CandidateSpec(
            candidate_id="M05_R31_ER15_SpotAdv50",
            stage="STAGE_A",
            model_id="M05_180_245",
            rule_ids=("R31_OFIAlignment", "R18_KamaEfficiency", "R54_PersistedBidStop"),
            rule_overrides={
                "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.15},
                "R54": {"max_bid": 0.50, "min_bid": 0.05, "persist_sec": 1.5, "require_adverse_spot": True},
            },
            exit_tag="SpotAdv50",
            bundle_tag="PAPER2_ANCHOR",
            is_anchor=True,
        ),
        CandidateSpec(
            candidate_id="M10_R5x_R46Pure",
            stage="STAGE_A",
            model_id="M10_Z16",
            rule_ids=("R01_End245", "R11_SprdDepth", "R46_TrailingProbStop"),
            rule_overrides={"R46": {"trailing_drop": 0.28, "min_exit_edge": 0.05, "persist_sec": 0.0}},
            exit_tag="R46Pure",
            bundle_tag="M10_ANCHOR",
            is_anchor=True,
        ),
    ]
    for mid in HIGH_WR_MODEL_IDS:
        if mid in ("M08_087_095", "M05_180_245", "M10_Z16"):
            continue
        short = get_model(mid).short_code
        for exit_tag, ex_rules, ex_ovr in EXIT_CONFIGS:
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


def select_top_stage_a_models(
    stage_a_rows: Sequence[Dict[str, Any]],
    incumbent_trades: int,
    top_k: int = 6,
    tier_a_ratio: float = 0.85,
    tier_b_ratio: float = 1.15,
) -> List[str]:
    """
    Pick up to `top_k` diverse `model_id`s for Stage B covering BOTH:
    - Tier A (`>= 85%` of M08 trades, max WR + PF)
    - Tier B (`>= 115%` of M08 trades, highest WR among high-volume models)
    while retaining `M08_087_095` as an anchor for direct `R55-R62` upgrades.
    """
    best_by_model: Dict[str, Dict[str, Any]] = {}
    for row in stage_a_rows:
        mid = str(row["model_id"])
        if mid in ("M05_180_245", "M10_Z16"):
            continue
        prev = best_by_model.get(mid)
        score_cur = (float(row.get("full_wr_pct", 0.0)), float(row.get("full_pf", 0.0)), int(row.get("full_trades", 0)))
        score_prev = (
            (float(prev.get("full_wr_pct", 0.0)), float(prev.get("full_pf", 0.0)), int(prev.get("full_trades", 0)))
            if prev
            else (-1.0, -1.0, -1)
        )
        if prev is None or score_cur > score_prev:
            best_by_model[mid] = dict(row)

    selected: List[str] = ["M08_087_095"] if "M08_087_095" in best_by_model else []
    min_a = math.floor(float(tier_a_ratio) * max(1, incumbent_trades))
    min_b = math.ceil(float(tier_b_ratio) * max(1, incumbent_trades))

    rows_non_inc = [r for m, r in best_by_model.items() if m not in selected]
    tier_a_pool = sorted(
        [r for r in rows_non_inc if int(r.get("full_trades", 0)) >= min_a],
        key=lambda r: (float(r.get("full_wr_pct", 0.0)), float(r.get("bot6_w35_wealth_usd", 0.0)), float(r.get("full_pf", 0.0))),
        reverse=True,
    )
    tier_b_pool = sorted(
        [r for r in rows_non_inc if int(r.get("full_trades", 0)) >= min_b],
        key=lambda r: (float(r.get("full_wr_pct", 0.0)), float(r.get("bot6_w35_wealth_usd", 0.0)), int(r.get("full_trades", 0))),
        reverse=True,
    )

    for pool in (tier_a_pool[:3], tier_b_pool[:3]):
        for r in pool:
            mid = str(r["model_id"])
            if mid not in selected and len(selected) < top_k:
                selected.append(mid)

    if len(selected) < top_k:
        fallback = sorted(
            rows_non_inc,
            key=lambda r: (
                int(r.get("full_trades", 0)) > 0,
                float(r.get("full_wr_pct", 0.0)),
                int(r.get("full_trades", 0)),
                float(r.get("full_pf", 0.0)),
            ),
            reverse=True,
        )
        for r in fallback:
            mid = str(r["model_id"])
            if mid not in selected and len(selected) < top_k:
                selected.append(mid)

    return selected


def build_stage_b_candidates(selected_model_ids: Sequence[str]) -> List[CandidateSpec]:
    """Cross selected Stage-A models x curated anti-chop rule bundles x `{R46P50, R62_TwapGuard, Hold}`."""
    cands: List[CandidateSpec] = [
        # Always include exact live incumbent + Paper2 anchor in Stage B for apples-to-apples MC comparison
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
            bundle_tag="ER20",
            is_incumbent=True,
            is_anchor=True,
        ),
        CandidateSpec(
            candidate_id="M05_R31_ER15_SpotAdv50",
            stage="STAGE_B",
            model_id="M05_180_245",
            rule_ids=("R31_OFIAlignment", "R18_KamaEfficiency", "R54_PersistedBidStop"),
            rule_overrides={
                "R18": {"lookback_sec": 120, "min_efficiency_ratio": 0.15},
                "R54": {"max_bid": 0.50, "min_bid": 0.05, "persist_sec": 1.5, "require_adverse_spot": True},
            },
            exit_tag="SpotAdv50",
            bundle_tag="PAPER2_ANCHOR",
            is_anchor=True,
        ),
    ]
    seen_ids = {c.candidate_id for c in cands}

    for mid in selected_model_ids:
        short = get_model(mid).short_code
        for bundle_tag, b_rules, b_ovr in CURATED_RULE_BUNDLES:
            for exit_tag, ex_rules, ex_ovr in EXIT_CONFIGS:
                cid = f"{short}__{bundle_tag}__{exit_tag}"
                if mid == "M08_087_095" and bundle_tag == "ER20" and exit_tag == "R46P50_15s":
                    continue
                rules = tuple(b_rules) + tuple(ex_rules)
                merged_ovr = {**b_ovr, **ex_ovr}
                rep = validate_configuration(mid, rules, ("C11_RegimeFilteredKelly", "C08_EquityEMAOverlay"))
                if not rep.is_valid or cid in seen_ids:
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


def _closest_snapshot_for_trade(
    panel: PrecomputedWindowPanel,
    target_ts: float,
) -> Optional[Any]:
    snaps = panel.snapshots
    if not snaps:
        return None
    best = snaps[0]
    best_diff = abs((float(best.timestamp_ms) / 1000.0) - float(target_ts))
    for s in snaps[1:]:
        d = abs((float(s.timestamp_ms) / 1000.0) - float(target_ts))
        if d < best_diff:
            best = s
            best_diff = d
    return best


def extract_forensic_rows(
    trades: Sequence[SimPosition],
    panels_by_ws: Dict[int, PrecomputedWindowPanel],
    split_tag_by_ws: Dict[int, str],
    win_sample_limit: int = 25,
) -> List[Dict[str, Any]]:
    """
    Dump entry microstructure features for EVERY `M08_ER20_R46P50` loss plus a sample
    of `M08` wins so Notebook 09 quantifies exactly which causal rule fixes each loss.
    """
    rows: List[Dict[str, Any]] = []
    wins_added = 0
    for pos in sorted(trades, key=lambda t: (t.window_start, t.opened_at_ts)):
        is_win = float(pos.pnl_usd) > 0.0
        if is_win and wins_added >= win_sample_limit:
            continue
        panel = panels_by_ws.get(int(pos.window_start))
        if panel is None:
            continue
        snap = _closest_snapshot_for_trade(panel, pos.opened_at_ts)
        if snap is None:
            continue
        if is_win:
            wins_added += 1
        sign = 1.0 if pos.side == "Up" else -1.0
        k = float(snap.strike_price_k)
        sb = snap.side_book(pos.side)
        pers_sec = float(snap.persistent_up_sec if pos.side == "Up" else snap.persistent_down_sec)
        twap_p = snap.twap_partial_mean
        twap_lead_usd = ((float(twap_p) - k) * sign) if (twap_p is not None and math.isfinite(twap_p)) else math.nan
        spot_lead_usd = ((float(snap.cl_spot) - k) * sign) if math.isfinite(snap.cl_spot) else math.nan
        twap60_lead_usd = ((float(snap.cl_twap_60s) - k) * sign) if math.isfinite(snap.cl_twap_60s) else math.nan
        kal_lead_usd = ((float(snap.kalman_cl_latent) - k) * sign) if math.isfinite(snap.kalman_cl_latent) else math.nan

        rows.append(
            {
                "window_start": int(pos.window_start),
                "split": split_tag_by_ws.get(int(pos.window_start), "UNKNOWN"),
                "ist_day": datetime.datetime.fromtimestamp(int(pos.window_start) + 19800, tz=datetime.timezone.utc).strftime("%Y-%m-%d"),
                "outcome": "WIN" if is_win else "LOSS",
                "side": pos.side,
                "entry_price": round(float(pos.entry_price), 4),
                "exit_price": round(float(pos.exit_price), 4) if pos.exit_price is not None else "",
                "pnl_usd": round(float(pos.pnl_usd), 4),
                "roi_pct": round((float(pos.pnl_usd) / max(float(pos.cost_usd), 1e-9)) * 100.0, 2),
                "exit_rule_id": pos.exit_rule_id or ("R46_Exit" if pos.status == "CLOSED_EARLY" else "Settlement"),
                "elapsed_sec": round(float(snap.elapsed_sec), 1),
                "tau_sec": round(float(snap.tau_sec), 1),
                "kaufman_er_120s": round(float(snap.kaufman_er_120s), 4),
                "variance_ratio_q4": round(float(snap.variance_ratio_q4), 4),
                "persistent_side_sec": round(pers_sec, 1),
                "sec_since_last_jump": round(float(snap.sec_since_last_jump), 1),
                "twap_locked_alpha": round(float(snap.twap_locked_alpha), 4),
                "twap_partial_lead_usd": round(twap_lead_usd, 2) if math.isfinite(twap_lead_usd) else "",
                "spot_lead_usd": round(spot_lead_usd, 2) if math.isfinite(spot_lead_usd) else "",
                "twap60_lead_usd": round(twap60_lead_usd, 2) if math.isfinite(twap60_lead_usd) else "",
                "kalman_lead_usd": round(kal_lead_usd, 2) if math.isfinite(kal_lead_usd) else "",
                "vol_30s": round(float(snap.vol_30s), 7),
                "vol_changepoint": round(float(snap.vol_changepoint), 7),
                "vol_ratio": round(float(snap.vol_ratio), 3),
                "spread": round(float(sb.get("spread", math.nan)), 4) if math.isfinite(sb.get("spread", math.nan)) else "",
                "imbalance": round(float(sb.get("imbalance", math.nan)), 4) if math.isfinite(sb.get("imbalance", math.nan)) else "",
            }
        )
    return rows


def _summarize_signal_and_bots(
    spec: CandidateSpec,
    cfg: ResearchConfiguration,
    full_events: Sequence[TradeReturnEvent],
    oos_events: Sequence[TradeReturnEvent],
    flat2_net_usd: float,
    seed_usd: float,
    cap_usd: float,
) -> Tuple[Dict[str, Any], CommitteeCandidate]:
    """Compute flat-$2 stats + deterministic Bot 6 & Bot 4 (`1L_MidStop`, `W35_From10` & `W0`) metrics."""
    dev_events = [e for e in full_events if e.split == "DEV"]

    def _flat_stats(evs: Sequence[TradeReturnEvent]) -> Tuple[int, float, float, int]:
        if not evs:
            return 0, 0.0, 0.0, 0
        wins = sum(1 for e in evs if e.is_win)
        gw = sum(e.roi for e in evs if e.is_win)
        gl = sum(-e.roi for e in evs if not e.is_win)
        pf = round(gw / max(1e-6, gl), 2) if gl > 0 else (99.9 if gw > 0 else 0.0)
        exits = sum(1 for e in evs if (not e.is_win) and bool(e.exit_rule_id) and "HOLD" not in e.exit_rule_id.upper())
        return len(evs), round(wins / len(evs) * 100.0, 2), pf, exits

    n_full, wr_full, pf_full, exits_full = _flat_stats(full_events)
    n_dev, wr_dev, pf_dev, _ = _flat_stats(dev_events)
    n_oos, wr_oos, pf_oos, exits_oos = _flat_stats(oos_events)

    b6_w35 = simulate_bot_on_events(
        full_events, bot=BOT6_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W35_LIVE_FLOOR10
    )
    b6_w35_oos = simulate_bot_on_events(
        oos_events, bot=BOT6_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W35_LIVE_FLOOR10
    )
    b6_w0 = simulate_bot_on_events(
        full_events, bot=BOT6_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W0_COMPOUND100
    )
    b4_w35 = simulate_bot_on_events(
        full_events, bot=BOT4_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W35_LIVE_FLOOR10
    )
    b4_w0 = simulate_bot_on_events(
        full_events, bot=BOT4_SPEC, initial_seed_usd=seed_usd, active_cap_usd=cap_usd, withdrawal_policy=W0_COMPOUND100
    )

    row: Dict[str, Any] = {
        "candidate_id": spec.candidate_id,
        "stage": spec.stage,
        "model_id": spec.model_id,
        "bundle_tag": spec.bundle_tag,
        "exit_tag": spec.exit_tag,
        "is_incumbent": bool(spec.is_incumbent),
        "is_anchor": bool(spec.is_anchor),
        "full_trades": n_full,
        "dev_trades": n_dev,
        "oos_trades": n_oos,
        "vol_ratio_vs_m08_pct": 0.0,  # backfilled once incumbent_full_trades is known
        "full_wr_pct": wr_full,
        "dev_wr_pct": wr_dev,
        "oos_wr_pct": wr_oos,
        "full_pf": pf_full,
        "oos_pf": pf_oos,
        "early_exits_full": exits_full,
        "early_exits_oos": exits_oos,
        "flat2_full_net_usd": round(float(flat2_net_usd), 2),
        # Bot 6 (33/67, 1L_MidStop, W35 $10 Floor + W0)
        "bot6_trades_taken": b6_w35.total_trades_taken,
        "bot6_1l_wr_pct": b6_w35.win_rate_pct,
        "bot6_green_days": b6_w35.green_days,
        "bot6_red_days": b6_w35.red_days,
        "bot6_w35_end_eq_usd": b6_w35.final_equity_usd,
        "bot6_w35_withdrawn_usd": b6_w35.total_withdrawn_usd,
        "bot6_w35_wealth_usd": b6_w35.total_wealth_usd,
        "bot6_w35_dd_pct": b6_w35.max_drawdown_pct,
        "bot6_oos_w35_wealth_usd": b6_w35_oos.total_wealth_usd,
        "bot6_w0_end_eq_usd": b6_w0.final_equity_usd,
        # Bot 4 (20/80, 1L_MidStop, W35 $10 Floor + W0)
        "bot4_trades_taken": b4_w35.total_trades_taken,
        "bot4_1l_wr_pct": b4_w35.win_rate_pct,
        "bot4_green_days": b4_w35.green_days,
        "bot4_red_days": b4_w35.red_days,
        "bot4_w35_end_eq_usd": b4_w35.final_equity_usd,
        "bot4_w35_withdrawn_usd": b4_w35.total_withdrawn_usd,
        "bot4_w35_wealth_usd": b4_w35.total_wealth_usd,
        "bot4_w35_dd_pct": b4_w35.max_drawdown_pct,
        "bot4_w0_end_eq_usd": b4_w0.final_equity_usd,
        # MC fields populated cleanly for shortlisted survivors
        "mc30_paths": 0,
        "mc30_b6_med_wealth_usd": b6_w35.total_wealth_usd,
        "mc30_b6_med_withdrawn_usd": b6_w35.total_withdrawn_usd,
        "mc30_b6_p05_wealth_usd": b6_w35.total_wealth_usd,
        "mc30_b6_p95_dd_pct": b6_w35.max_drawdown_pct,
        "mc30_b6_ruin_pct": 0.0,
        "mc30_b4_med_wealth_usd": b4_w35.total_wealth_usd,
        "mc30_b4_p95_dd_pct": b4_w35.max_drawdown_pct,
        "mc30_b4_ruin_pct": 0.0,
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
            "withdrawal_policy": W35_LIVE_FLOOR10.policy_id,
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


def _rank_tier_rows(rows: Sequence[Dict[str, Any]], min_trades: int) -> List[Dict[str, Any]]:
    eligible = [dict(r) for r in rows if int(r.get("full_trades", 0)) >= min_trades]
    eligible.sort(
        key=lambda r: (
            float(r.get("mc30_b6_ruin_pct", 100.0)) <= 1.5,
            float(r.get("oos_pf", 0.0)) >= 1.50,
            float(r.get("full_wr_pct", 0.0)),
            float(r.get("oos_wr_pct", 0.0)),
            float(r.get("mc30_b6_med_wealth_usd", 0.0)),
            float(r.get("bot6_w35_wealth_usd", 0.0)),
        ),
        reverse=True,
    )
    return eligible


def _format_paper2_recommendation_md(
    run_id: str,
    total_windows: int,
    dev_windows: int,
    oos_windows: int,
    incumbent_row: Optional[Dict[str, Any]],
    tier_a_rows: Sequence[Dict[str, Any]],
    tier_b_rows: Sequence[Dict[str, Any]],
    forensic_rows: Sequence[Dict[str, Any]],
) -> str:
    losses = [r for r in forensic_rows if r["outcome"] == "LOSS"]
    wins = [r for r in forensic_rows if r["outcome"] == "WIN"]

    def _pct_blocked(sub: Sequence[Dict[str, Any]], pred_fn) -> str:
        if not sub:
            return "n/a"
        hit = sum(1 for r in sub if pred_fn(r))
        return f"{hit}/{len(sub)} ({hit / len(sub) * 100.0:.1f}%)"

    def _fmt_top(rows: Sequence[Dict[str, Any]], limit: int = 5) -> str:
        if not rows:
            return "_No candidates met this volume threshold._\n"
        lines = [
            "| Candidate | Model | Trades (vs M08) | Full WR | OOS WR | OOS PF | Bot6 G:R | Bot6 W35 Wealth | Bot4 W35 Wealth | MC30 B6 Med | MC30 Ruin |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in rows[:limit]:
            lines.append(
                f"| `{r['candidate_id']}` | `{r['model_id']}` | {r['full_trades']} ({r['vol_ratio_vs_m08_pct']:.1f}%) | "
                f"{r['full_wr_pct']:.2f}% | {r['oos_wr_pct']:.2f}% | {r['oos_pf']:.2f} | "
                f"{r['bot6_green_days']}G:{r['bot6_red_days']}R | ${r['bot6_w35_wealth_usd']:.2f} | "
                f"${r['bot4_w35_wealth_usd']:.2f} | ${r['mc30_b6_med_wealth_usd']:.2f} | {r['mc30_b6_ruin_pct']:.2f}% |"
            )
        return "\n".join(lines) + "\n"

    inc_line = (
        f"- **Live Incumbent (`{incumbent_row['candidate_id']}`):** {incumbent_row['full_trades']} trades | "
        f"`{incumbent_row['full_wr_pct']:.2f}%` Full WR (`{incumbent_row['oos_wr_pct']:.2f}%` OOS) | "
        f"`{incumbent_row['oos_pf']:.2f}` OOS PF | `{incumbent_row['bot6_green_days']}G:{incumbent_row['bot6_red_days']}R` | "
        f"Bot6 W35 `${incumbent_row['bot6_w35_wealth_usd']:.2f}` (MC30 `${incumbent_row['mc30_b6_med_wealth_usd']:.2f}`, "
        f"Ruin `{incumbent_row['mc30_b6_ruin_pct']:.2f}%`)."
        if incumbent_row
        else "- Incumbent row unavailable."
    )

    lines = [
        f"# Notebook 09 High-WR & Volume-Upgrade Recommendation (`{run_id}`)",
        "",
        f"- **Dataset:** `{total_windows}` settled windows (`Dev={dev_windows}`, `OOS={oos_windows}`)",
        inc_line,
        "",
        "## 1. Stage 0 Forensic `M08` Loss Breakdown (`m08_forensic_losses.csv`)",
        f"- Captured `{len(losses)}` losing `M08` entries vs `{len(wins)}` sampled `M08` winning entries:",
        f"  - Blocked by `R56` (`VR_q4 < 0.98`): Losses `{_pct_blocked(losses, lambda r: float(r['variance_ratio_q4']) < 0.98)}` vs Sample Wins `{_pct_blocked(wins, lambda r: float(r['variance_ratio_q4']) < 0.98)}`",
        f"  - Blocked by `R57` (`Persistence < 15s`): Losses `{_pct_blocked(losses, lambda r: float(r['persistent_side_sec']) < 15.0)}` vs Sample Wins `{_pct_blocked(wins, lambda r: float(r['persistent_side_sec']) < 15.0)}`",
        f"  - Blocked by `R58` (`Jump Cooldown < 20s`): Losses `{_pct_blocked(losses, lambda r: float(r['sec_since_last_jump']) < 20.0)}` vs Sample Wins `{_pct_blocked(wins, lambda r: float(r['sec_since_last_jump']) < 20.0)}`",
        f"  - Eligible for `R55` (`elapsed >= 255s`, `alpha >= 0.25`): Captured directly in Stage B.",
        "",
        "## 2. Tier A Leaderboard (`>= 85%` M08 Trades — Max Win Rate & Lowest Red Days)",
        _fmt_top(tier_a_rows, limit=8),
        "## 3. Tier B Leaderboard (`>= 115%` M08 Trades — `+15%+` Higher Volume Without Chop Collapse)",
        _fmt_top(tier_b_rows, limit=8),
        "## 4. Paper2 Shadow Deployment Protocol (Do Not Touch Live Yet)",
        "- Shadow-deploy the top Tier A or Tier B challenger on `/paper2/` (`:8083`, untouched `$10` paper slot) for **48–72 hours** alongside Live `Bot 6 / Bot 4 / Initial M08`.",
        "- Promote to Live only after Paper2 matches expected live WR, OOS slippage, and Bot 6 `W35` wealth trajectory.",
    ]
    return "\n".join(lines) + "\n"


class HighWRUpgradeBenchmarkRunner:
    """End-to-end Notebook 09 runner for High-WR & Volume-Upgrade discovery inside Bot 6 / Bot 4."""

    def __init__(
        self,
        config: HighWRBenchmarkConfig,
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
        progress.set_stage("[1/6] S3 ETL & Parquet Sync", total=0, unit="windows", reset_best=True)
        new_etl_windows = 0
        if self.cfg.mode == "weekend_incremental":
            target_cache = Path(self.cfg.working_cache_dir or (Path(self.cfg.working_dir) / "parquet_cache"))
            if self.cfg.cache_dir is not None and (Path(self.cfg.cache_dir) / "dataset_manifest.json").exists():
                self._log(f"[1/6] Copying prior Parquet cache {self.cfg.cache_dir} -> {target_cache}")
                _copy_prior_cache(Path(self.cfg.cache_dir), target_cache)
            if self.s3 is not None and self.bucket:
                self._log(f"[1/6] Syncing S3 s3://{self.bucket}/{self.cfg.raw_prefix} for new windows...")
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

    def run(self) -> HighWRBenchmarkResult:
        working_dir = Path(self.cfg.working_dir)
        working_dir.mkdir(parents=True, exist_ok=True)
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
            if has_disk_cache:
                strip_raw_ticks(oos_windows)
                trim_process_heap()
            split_tag_by_ws = {int(pw.manifest.window_start): "DEV" for pw in dev_windows}
            for pw in oos_windows:
                split_tag_by_ws[int(pw.manifest.window_start)] = "OOS"
            progress.update(completed=1, total=1, substep="done")
            self._log(f"[2/6] Dataset Split: total={len(all_windows)}w -> Dev={len(dev_windows)}w, OOS={len(oos_windows)}w")

            # Stage 3: Single-pass Dev Precompute -> Stage A Screen -> Dev-only Top-6 Selection -> Stage B Dev Replay
            stage_a_cands = build_stage_a_candidates()
            cfgs_a = [self._compose_candidate_cfg(c) for c in stage_a_cands]
            spec_a_by_cid = {cfg.config_id: spec for cfg, spec in zip(cfgs_a, stage_a_cands)}
            cfg_a_by_cid = {cfg.config_id: cfg for cfg in cfgs_a}

            progress.set_stage("[3/6] Stage A & M08 Forensics · Dev Precompute", total=len(dev_windows), unit="windows", reset_best=True)
            dev_panels = precompute_window_feature_panels(
                dev_windows,
                default_stake_usd=self.cfg.flat_extract_stake_usd,
                max_workers=self.cfg.precompute_workers,
                warmup_windows=self.cfg.warmup_windows,
                progress_callback=lambda done, tot: progress.update(completed=done, total=tot),
            )
            dev_panels_by_ws = {int(p.manifest.window_start): p for p in dev_panels}
            tail_n = min(len(dev_windows), int(self.cfg.warmup_windows))
            tail_ws = [pw.manifest.window_start for pw in dev_windows[-tail_n:]] if tail_n > 0 else []
            oos_elig_ws = [
                pw.manifest.window_start
                for pw in oos_windows
                if pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
            ]
            if has_disk_cache:
                strip_raw_ticks(dev_windows)
                trim_process_heap()

            progress.set_substep("[3/6] Stage A · Dev L2 Replay", total=len(cfgs_a), completed=0, unit="cands")
            dev_reps_a = run_configurations_parallel(
                cfgs_a,
                dev_windows,
                precomputed_panels=dev_panels,
                max_workers=self.cfg.replay_workers,
                initial_equity_usd=100.0,
                flat_benchmark_stake_usd=self.cfg.flat_extract_stake_usd,
                allow_partial_fills=self.cfg.allow_partial_fills,
                slim_reports=False,
                capture_resume_states=True,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )

            forensic_rows: List[Dict[str, Any]] = []
            stage_a_dev_rows: List[Dict[str, Any]] = []
            for cid, rep in dev_reps_a.items():
                spec = spec_a_by_cid[cid]
                rep_tr = rep.trades if rep.trades else (rep.resume_state.trades if rep.resume_state is not None else [])
                if spec.candidate_id == "M08_ER20_R46P50":
                    forensic_rows.extend(
                        extract_forensic_rows(rep_tr, dev_panels_by_ws, split_tag_by_ws, win_sample_limit=15)
                    )
                dev_evs = extract_trade_events(rep_tr, split_tag="DEV")
                row_d, _ = _summarize_signal_and_bots(
                    spec=spec,
                    cfg=cfg_a_by_cid[cid],
                    full_events=dev_evs,
                    oos_events=(),
                    flat2_net_usd=rep.net_pnl_usd,
                    seed_usd=self.cfg.seed_equity_usd,
                    cap_usd=self.cfg.active_cap_usd,
                )
                stage_a_dev_rows.append(row_d)

            inc_dev = next((r for r in stage_a_dev_rows if r["candidate_id"] == "M08_ER20_R46P50"), None)
            inc_dev_trades = max(1, int(inc_dev["full_trades"])) if inc_dev else 1
            top_models = select_top_stage_a_models(
                stage_a_dev_rows,
                incumbent_trades=inc_dev_trades,
                top_k=self.cfg.stage_b_top_models,
                tier_a_ratio=self.cfg.tier_a_min_volume_ratio,
                tier_b_ratio=self.cfg.tier_b_min_volume_ratio,
            )
            self._log(f"[3/6] Stage A Dev screen complete (M08 Dev trades={inc_dev_trades}). Top models for Stage B: {top_models}")

            # Stage 4: Stage B Dev Replay reusing the exact same `dev_panels` already in RAM!
            stage_b_cands = build_stage_b_candidates(top_models)
            cfgs_b_all = [self._compose_candidate_cfg(c) for c in stage_b_cands]
            cfgs_b_new = [cfg for cfg in cfgs_b_all if cfg.config_id not in dev_reps_a]
            progress.set_stage("[4/6] Stage B · Dev L2 Replay (Reusing Panels)", total=len(cfgs_b_new), unit="cands", reset_best=True)
            dev_reps_b_new = (
                run_configurations_parallel(
                    cfgs_b_new,
                    dev_windows,
                    precomputed_panels=dev_panels,
                    max_workers=self.cfg.replay_workers,
                    initial_equity_usd=100.0,
                    flat_benchmark_stake_usd=self.cfg.flat_extract_stake_usd,
                    allow_partial_fills=self.cfg.allow_partial_fills,
                    slim_reports=False,
                    capture_resume_states=True,
                    progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
                )
                if cfgs_b_new
                else {}
            )

            dev_reps_all = {**dev_reps_a, **dev_reps_b_new}
            dev_resume_all = {cid: rep.resume_state for cid, rep in dev_reps_all.items() if rep.resume_state is not None}
            dev_trades_all = {
                cid: extract_trade_events(
                    rep.trades if rep.trades else (rep.resume_state.trades if rep.resume_state is not None else []),
                    split_tag="DEV",
                )
                for cid, rep in dev_reps_all.items()
            }

            dev_panels_by_ws.clear()
            del dev_panels, dev_reps_a, dev_reps_b_new, dev_reps_all
            clear_worker_panels()
            trim_process_heap()

            # Stage 4B: Single-pass OOS Precompute -> Union (Stage A + Stage B) OOS L2 Replay
            if has_disk_cache:
                _, disk_windows = load_windows_from_parquet_cache(active_cache)
                by_ws = {pw.manifest.window_start: pw for pw in disk_windows}
                tail_warm = [by_ws[ws] for ws in tail_ws if ws in by_ws and by_ws[ws].columns]
                oos_eligible = [by_ws[ws] for ws in oos_elig_ws if ws in by_ws and by_ws[ws].columns]
                del disk_windows, by_ws
            else:
                tail_warm = [pw for pw in dev_windows[-tail_n:] if pw.columns] if tail_n > 0 else []
                oos_eligible = [
                    pw
                    for pw in oos_windows
                    if pw.columns and pw.manifest.rows_emitted > 0 and pw.manifest.strike_price_k > 0 and pw.manifest.winner in ("Up", "Down")
                ]

            progress.set_substep("[4/6] Stage A+B · OOS Precompute", total=len(tail_warm) + len(oos_eligible), completed=0, unit="windows")
            oos_with_tail = precompute_window_feature_panels(
                tail_warm + oos_eligible,
                default_stake_usd=self.cfg.flat_extract_stake_usd,
                max_workers=self.cfg.precompute_workers,
                warmup_windows=self.cfg.warmup_windows,
                progress_callback=lambda done, tot: progress.update(completed=done, total=tot),
            )
            oos_panel_map = {p.manifest.window_start: p for p in oos_with_tail}
            oos_panels = tuple(oos_panel_map[pw.manifest.window_start] for pw in oos_eligible if pw.manifest.window_start in oos_panel_map)
            if has_disk_cache:
                strip_raw_ticks(tail_warm + oos_eligible)
                strip_raw_ticks(all_windows)
            del oos_with_tail, tail_warm, oos_eligible
            trim_process_heap()

            unique_cfg_map: Dict[str, ResearchConfiguration] = {}
            for cfg in cfgs_a + cfgs_b_all:
                unique_cfg_map[cfg.config_id] = cfg
            unique_cfgs = list(unique_cfg_map.values())

            progress.set_substep("[4/6] Stage A+B · OOS L2 Replay", total=len(unique_cfgs), completed=0, unit="cands")
            full_reps_all = run_configurations_parallel(
                unique_cfgs,
                oos_windows,
                precomputed_panels=oos_panels,
                max_workers=self.cfg.replay_workers,
                initial_equity_usd=100.0,
                flat_benchmark_stake_usd=self.cfg.flat_extract_stake_usd,
                allow_partial_fills=self.cfg.allow_partial_fills,
                slim_reports=False,
                resume_states=dev_resume_all,
                progress_callback=lambda cid, rep: progress.record_candidate(cid, rep.net_pnl_usd, increment=True),
            )

            m08_cid = next((cfg.config_id for cfg, spec in zip(cfgs_a, stage_a_cands) if spec.candidate_id == "M08_ER20_R46P50"), None)
            if m08_cid and m08_cid in full_reps_all:
                oos_only_trades = [t for t in full_reps_all[m08_cid].trades if split_tag_by_ws.get(int(t.window_start)) == "OOS"]
                forensic_rows.extend(
                    extract_forensic_rows(oos_only_trades, {int(k): v for k, v in oos_panel_map.items()}, split_tag_by_ws, win_sample_limit=10)
                )

            oos_panel_map.clear()
            del dev_resume_all, oos_panels
            clear_worker_panels()
            trim_process_heap()

            oos_start_ws = min((pw.manifest.window_start for pw in oos_windows), default=0)

            def _collect_group(
                cands_seq: Sequence[CandidateSpec],
                cfgs_seq: Sequence[ResearchConfiguration],
            ) -> Tuple[List[Dict[str, Any]], List[CommitteeCandidate], Dict[str, Tuple[List[TradeReturnEvent], List[TradeReturnEvent], ResearchConfiguration]]]:
                g_rows: List[Dict[str, Any]] = []
                g_cc: List[CommitteeCandidate] = []
                g_streams: Dict[str, Tuple[List[TradeReturnEvent], List[TradeReturnEvent], ResearchConfiguration]] = {}
                for spec, cfg in zip(cands_seq, cfgs_seq):
                    cid = cfg.config_id
                    full_rep = full_reps_all[cid]
                    all_evs: List[TradeReturnEvent] = []
                    oos_evs: List[TradeReturnEvent] = []
                    for pos in sorted(full_rep.trades, key=lambda t: (t.window_start, t.opened_at_ts)):
                        tag = "OOS" if (oos_start_ws > 0 and int(pos.window_start) >= int(oos_start_ws)) else "DEV"
                        evs = extract_trade_events([pos], split_tag=tag)
                        all_evs.extend(evs)
                        if tag == "OOS":
                            oos_evs.extend(evs)
                    if not all_evs and cid in dev_trades_all:
                        all_evs = list(dev_trades_all[cid])
                    row, cc = _summarize_signal_and_bots(
                        spec=spec,
                        cfg=cfg,
                        full_events=all_evs,
                        oos_events=oos_evs,
                        flat2_net_usd=full_rep.net_pnl_usd,
                        seed_usd=self.cfg.seed_equity_usd,
                        cap_usd=self.cfg.active_cap_usd,
                    )
                    g_rows.append(row)
                    g_cc.append(cc)
                    g_streams[spec.candidate_id] = (all_evs, oos_evs, cfg)
                return g_rows, g_cc, g_streams

            stage_a_rows, _, _ = _collect_group(stage_a_cands, cfgs_a)
            stage_b_rows, committee_cands, streams_by_id = _collect_group(stage_b_cands, cfgs_b_all)
            del full_reps_all, dev_trades_all

            inc_full = next((r for r in stage_a_rows if r["candidate_id"] == "M08_ER20_R46P50"), None)
            inc_trades = max(1, int(inc_full["full_trades"])) if inc_full else 1
            for r in stage_a_rows + stage_b_rows:
                r["vol_ratio_vs_m08_pct"] = round(int(r["full_trades"]) / inc_trades * 100.0, 2)

            # Stage 5: Bot 6 & Bot 4 Block-Bootstrap MC on shortlisted survivors + anchors
            sorted_for_mc = sorted(
                stage_b_rows,
                key=lambda r: (float(r["full_wr_pct"]), float(r["bot6_w35_wealth_usd"]), int(r["full_trades"])),
                reverse=True,
            )
            shortlist_ids: List[str] = []
            for r in sorted_for_mc:
                if r["candidate_id"] not in shortlist_ids and len(shortlist_ids) < self.cfg.top_fast_mc_candidates:
                    shortlist_ids.append(r["candidate_id"])
            for anchor_id in ("M08_ER20_R46P50", "M05_R31_ER15_SpotAdv50"):
                if anchor_id in streams_by_id and anchor_id not in shortlist_ids:
                    shortlist_ids.append(anchor_id)

            min_a = math.floor(self.cfg.tier_a_min_volume_ratio * inc_trades)
            min_b = math.ceil(self.cfg.tier_b_min_volume_ratio * inc_trades)
            # Pick top Tier A & Tier B for full 10k MC
            full_mc_ids = {"M08_ER20_R46P50", "M05_R31_ER15_SpotAdv50"}
            for r in [x for x in sorted_for_mc if int(x["full_trades"]) >= min_a][:5]:
                full_mc_ids.add(r["candidate_id"])
            for r in [x for x in sorted_for_mc if int(x["full_trades"]) >= min_b][:5]:
                full_mc_ids.add(r["candidate_id"])

            progress.set_stage("[5/6] Bot6 & Bot4 W35 Monte Carlo", total=len(shortlist_ids), unit="cands", reset_best=True)
            row_by_cid = {r["candidate_id"]: r for r in stage_b_rows}
            mc_summary_rows: List[Dict[str, Any]] = []
            for idx, cid in enumerate(shortlist_ids):
                all_evs, oos_evs, _ = streams_by_id[cid]
                mc_events = oos_evs if len(_events_by_ist_day(oos_evs)) >= 3 else all_evs
                n_paths = self.cfg.n_mc_full_paths if cid in full_mc_ids else self.cfg.n_mc_fast_paths
                mc_b6 = simulate_bot_monte_carlo(
                    events=mc_events,
                    bot=BOT6_SPEC,
                    initial_seed_usd=self.cfg.seed_equity_usd,
                    active_cap_usd=self.cfg.active_cap_usd,
                    withdrawal_policy=W35_LIVE_FLOOR10,
                    horizon_days=self.cfg.mc_horizon_days,
                    n_paths=n_paths,
                    seed=self.cfg.mc_seed + idx,
                )
                mc_b4 = simulate_bot_monte_carlo(
                    events=mc_events,
                    bot=BOT4_SPEC,
                    initial_seed_usd=self.cfg.seed_equity_usd,
                    active_cap_usd=self.cfg.active_cap_usd,
                    withdrawal_policy=W35_LIVE_FLOOR10,
                    horizon_days=self.cfg.mc_horizon_days,
                    n_paths=n_paths,
                    seed=self.cfg.mc_seed + 1000 + idx,
                )
                r = row_by_cid[cid]
                r["mc30_paths"] = int(n_paths)
                r["mc30_b6_med_wealth_usd"] = mc_b6["median_wealth_usd"]
                r["mc30_b6_med_withdrawn_usd"] = mc_b6["median_withdrawn_usd"]
                r["mc30_b6_p05_wealth_usd"] = mc_b6["p05_wealth_usd"]
                r["mc30_b6_p95_dd_pct"] = mc_b6["p95_dd_pct"]
                r["mc30_b6_ruin_pct"] = mc_b6["ruin_prob_pct"]
                r["mc30_b4_med_wealth_usd"] = mc_b4["median_wealth_usd"]
                r["mc30_b4_p95_dd_pct"] = mc_b4["p95_dd_pct"]
                r["mc30_b4_ruin_pct"] = mc_b4["ruin_prob_pct"]
                mc_summary_rows.append({"candidate_id": cid, "bot": "Bot6_W35", **mc_b6})
                mc_summary_rows.append({"candidate_id": cid, "bot": "Bot4_W35", **mc_b4})
                progress.record_candidate(cid, r["mc30_b6_med_wealth_usd"], increment=True)

            # Stage 6: Rank Tier A & Tier B + Committee + S3 Export
            progress.set_stage("[6/6] Ranking & S3 Export", total=1, unit="bundle", reset_best=False)
            tier_a_rows = _rank_tier_rows(stage_b_rows, min_trades=min_a)
            tier_b_rows = _rank_tier_rows(stage_b_rows, min_trades=min_b)
            incumbent_stage_b = row_by_cid.get("M08_ER20_R46P50") or inc_a

            outcome = run_committee_funnel(committee_cands)
            rec_md = _format_paper2_recommendation_md(
                run_id=self.cfg.run_id,
                total_windows=len(all_windows),
                dev_windows=len(dev_windows),
                oos_windows=len(oos_windows),
                incumbent_row=incumbent_stage_b,
                tier_a_rows=tier_a_rows,
                tier_b_rows=tier_b_rows,
                forensic_rows=forensic_rows,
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
                    "m08_forensic_losses.csv": _rows_to_csv_text(forensic_rows),
                    "high_wr_stage_a_models.csv": _rows_to_csv_text(stage_a_rows),
                    "high_wr_stage_b_matrix.csv": _rows_to_csv_text(stage_b_rows),
                    "high_wr_leaderboard_tier_a.csv": _rows_to_csv_text(tier_a_rows),
                    "high_wr_leaderboard_tier_b.csv": _rows_to_csv_text(tier_b_rows),
                    "high_wr_mc_summary.csv": _rows_to_csv_text(mc_summary_rows),
                    "PAPER2_SHADOW_RECOMMENDATION.md": rec_md,
                    "validation_report.md": _format_validation_report_md(outcome, self.cfg.run_id),
                },
            )
            ledger.close()
            progress.update(completed=1, total=1, substep="done")

            return HighWRBenchmarkResult(
                run_id=self.cfg.run_id,
                dataset_manifest_sha256=sha256,
                total_windows=len(all_windows),
                new_etl_windows=new_etl_windows,
                dev_windows=len(dev_windows),
                oos_windows=len(oos_windows),
                incumbent_full_trades=inc_trades,
                forensic_rows=forensic_rows,
                stage_a_rows=stage_a_rows,
                stage_b_rows=stage_b_rows,
                tier_a_rows=tier_a_rows,
                tier_b_rows=tier_b_rows,
                mc_summary_rows=mc_summary_rows,
                committee_outcome=outcome,
                export_summary=export_summary,
            )
        finally:
            progress.stop()
