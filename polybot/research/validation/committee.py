"""
Top 10 -> Top 5 -> Top 3 -> Top 1 Quantitative Investment Committee Elimination Funnel.

Applies hard non-compensatory rejection gates FIRST (OOS + MC tail risk + Sample Maturity +
Execution feasibility + Compatibility), then scores survivors via the weighted 0-100 rubric.
Declares `INCONCLUSIVE` honestly when zero configurations qualify or Top contenders tie.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from polybot.research.composer import ResearchConfiguration
from polybot.research.validation.monte_carlo import MonteCarloReport
from polybot.research.validation.oos_validator import OOSValidationReport


@dataclass
class CommitteeCandidate:
    config: ResearchConfiguration
    oos: OOSValidationReport
    mc: MonteCarloReport
    ablation_stability_score: float = 1.0  # 0..1 resilience when rules perturbed/removed
    complexity_penalty: float = 0.0


@dataclass
class ScoredRecord:
    config_id: str
    model_id: str
    rule_ids: Tuple[str, ...]
    compounding_ids: Tuple[str, ...]
    status: str  # "SELECTED" | "STAGE_4_RUNNER_UP" | "ELIMINATED_STAGE_3" | "ELIMINATED_STAGE_2" | "ELIMINATED_STAGE_1" | "REJECTED_HARD_GATE"
    total_score: float
    subscores: Dict[str, float]
    rejection_reasons: Tuple[str, ...]
    maturity_tier: str
    oos_net_pnl_usd: float
    oos_profit_factor: float
    oos_win_rate_pct: float
    mc_median_equity_20: float
    mc_p05_equity_20: float
    mc_p95_max_dd_pct: float
    mc_ruin_prob_pct: float
    stress_cold_p05_20: float
    stress_cost_p05_20: float


@dataclass
class CommitteeOutcome:
    decision_status: str  # "WINNER_SELECTED" | "INCONCLUSIVE"
    winner: Optional[ScoredRecord]
    top_1: Optional[ScoredRecord]
    top_3: List[ScoredRecord]
    top_5: List[ScoredRecord]
    top_10: List[ScoredRecord]
    eliminated: List[ScoredRecord]
    summary_note: str


def _norm_score(val: float, lo: float, hi: float) -> float:
    if hi <= lo:
        return 50.0
    return max(0.0, min(100.0, ((float(val) - lo) / (hi - lo)) * 100.0))


def score_candidate(cand: CommitteeCandidate) -> Tuple[float, Dict[str, float]]:
    """
    Weighted 0-100 Quantitative Rubric (Section 13.1 of KAGGLE_RESEARCH_ARCHITECTURE.md):
      Net Profitability (20%) + Risk-Adjusted (20%) + DD/Preservation (20%) +
      Daily Consistency (15%) + Regime Adaptability (15%) + Execution/OOS (10%)
    """
    oos = cand.oos.oos_metrics
    dev = cand.oos.dev_metrics
    mc = cand.mc.baseline_20

    s_profit = 0.5 * _norm_score(oos.roi_pct, 0.0, 20.0) + 0.5 * _norm_score(oos.profit_factor, 1.0, 4.0)
    s_risk_adj = 0.5 * _norm_score(oos.daily_sharpe, 0.0, 6.0) + 0.5 * _norm_score(oos.calmar_ratio, 0.0, 8.0)
    s_preserve = 0.5 * _norm_score(35.0 - mc.p95_max_drawdown_pct, 0.0, 35.0) + 0.5 * _norm_score(1.0 - mc.ruin_prob_pct, 0.0, 1.0)
    s_consistency = _norm_score(oos.green_day_pct, 30.0, 100.0)

    # Regime balance: penalize concentration when all profit came from 1 UTC window bucket
    reg_vals = list(cand.oos.regime_metrics.values())
    pos_buckets = sum(1 for v in reg_vals if v > 0)
    s_regime = (pos_buckets / max(len(reg_vals), 1)) * 100.0 if reg_vals else 50.0

    s_exec_oos = (
        0.5 * _norm_score(cand.oos.oos_retention_ratio, 0.35, 1.25)
        + 0.3 * _norm_score(1.0 - cand.oos.fill_failure_rate, 0.80, 1.00)
        + 0.2 * _norm_score(cand.ablation_stability_score, 0.5, 1.0)
    )

    total = (
        0.20 * s_profit
        + 0.20 * s_risk_adj
        + 0.20 * s_preserve
        + 0.15 * s_consistency
        + 0.15 * s_regime
        + 0.10 * s_exec_oos
        - max(0.0, cand.complexity_penalty)
    )
    subs = {
        "net_profitability_20": round(s_profit, 2),
        "risk_adjusted_20": round(s_risk_adj, 2),
        "capital_preservation_20": round(s_preserve, 2),
        "daily_consistency_15": round(s_consistency, 2),
        "regime_adaptability_15": round(s_regime, 2),
        "execution_oos_10": round(s_exec_oos, 2),
    }
    return round(max(0.0, min(100.0, total)), 3), subs


def _to_record(cand: CommitteeCandidate, status: str, reasons: Tuple[str, ...]) -> ScoredRecord:
    total, subs = score_candidate(cand)
    return ScoredRecord(
        config_id=cand.config.config_id,
        model_id=cand.config.model.model_id,
        rule_ids=tuple(r.rule_id for r in cand.config.rules),
        compounding_ids=tuple(c.compounding_id for c in cand.config.compounding),
        status=status,
        total_score=total,
        subscores=subs,
        rejection_reasons=reasons,
        maturity_tier=cand.oos.maturity_tier,
        oos_net_pnl_usd=cand.oos.oos_metrics.net_pnl_usd,
        oos_profit_factor=cand.oos.oos_metrics.profit_factor,
        oos_win_rate_pct=cand.oos.oos_metrics.win_rate_pct,
        mc_median_equity_20=cand.mc.baseline_20.median_terminal_equity_usd,
        mc_p05_equity_20=cand.mc.baseline_20.p05_terminal_equity_usd,
        mc_p95_max_dd_pct=cand.mc.baseline_20.p95_max_drawdown_pct,
        mc_ruin_prob_pct=cand.mc.baseline_20.ruin_prob_pct,
        stress_cold_p05_20=cand.mc.stress_cold_streak_20.p05_terminal_equity_usd,
        stress_cost_p05_20=cand.mc.stress_cost_shock_20.p05_terminal_equity_usd,
    )


def run_committee_funnel(
    candidates: Sequence[CommitteeCandidate],
    indistinguishable_score_margin: float = 0.50,
) -> CommitteeOutcome:
    """
    Execute the Top 10 -> Top 5 -> Top 3 -> Top 1 elimination pipeline with hard gates
    enforced before scoring and permanent elimination rationale logging.
    """
    eliminated: List[ScoredRecord] = []
    passing: List[Tuple[CommitteeCandidate, float]] = []

    for cand in candidates:
        gate_reasons: List[str] = []
        if not cand.config.compatibility.is_valid:
            gate_reasons.extend(cand.config.compatibility.errors)
        if not cand.oos.passed:
            gate_reasons.extend(cand.oos.rejection_reasons)
        if not cand.mc.mc_gate_passed:
            gate_reasons.extend(cand.mc.mc_rejection_reasons)

        if gate_reasons:
            eliminated.append(_to_record(cand, "REJECTED_HARD_GATE", tuple(gate_reasons)))
            continue

        total_score, _ = score_candidate(cand)
        passing.append((cand, total_score))

    if not passing:
        return CommitteeOutcome(
            decision_status="INCONCLUSIVE",
            winner=None,
            top_1=None,
            top_3=[],
            top_5=[],
            top_10=[],
            eliminated=eliminated,
            summary_note="Zero candidates survived Mandatory OOS + Monte Carlo hard gates.",
        )

    # Stage 1: Rank -> Top 10
    passing.sort(key=lambda x: x[1], reverse=True)
    top10_cands = passing[:10]
    for cand, _ in passing[10:]:
        eliminated.append(_to_record(cand, "ELIMINATED_STAGE_1", ("Outside Top 10 weighted score cutoff",)))

    # Stage 2 (Top 10 -> Top 5): Stress Cost Shock & Ablation Stability focus
    def _stage2_key(item: Tuple[CommitteeCandidate, float]) -> float:
        c, sc = item
        cost_ok = 5.0 if c.mc.stress_cost_shock_20.p05_terminal_equity_usd >= 14.0 else -15.0
        return sc + cost_ok + 5.0 * c.ablation_stability_score

    top10_sorted = sorted(top10_cands, key=_stage2_key, reverse=True)
    top5_cands = top10_sorted[:5]
    for cand, _ in top10_sorted[5:]:
        eliminated.append(
            _to_record(
                cand,
                "ELIMINATED_STAGE_2",
                (f"Eliminated Top 10->5 under +50% cost shock / ablation stability (cost_p05=${cand.mc.stress_cost_shock_20.p05_terminal_equity_usd:.2f})",),
            )
        )

    # Stage 3 (Top 5 -> Top 3): Cold-streak, WR Haircut, and $10 Seed Resilience
    def _stage3_key(item: Tuple[CommitteeCandidate, float]) -> float:
        c, sc = item
        cold_bonus = 0.5 * (c.mc.stress_cold_streak_20.p05_terminal_equity_usd - 14.0)
        wr_bonus = 0.5 * (c.mc.stress_wr_haircut_20.p05_terminal_equity_usd - 14.0)
        small_seed_penalty = -10.0 if c.mc.baseline_10.ruin_prob_pct > 5.0 else 0.0
        return sc + cold_bonus + wr_bonus + small_seed_penalty

    top5_sorted = sorted(top5_cands, key=_stage3_key, reverse=True)
    top3_cands = top5_sorted[:3]
    for cand, _ in top5_sorted[3:]:
        eliminated.append(
            _to_record(
                cand,
                "ELIMINATED_STAGE_3",
                (f"Eliminated Top 5->3 under cold-streak / -2.5% WR / $10 seed stress (cold_p05=${cand.mc.stress_cold_streak_20.p05_terminal_equity_usd:.2f})",),
            )
        )

    # Stage 4 (Top 3 -> Top 1): Survival + Operational Simplicity tie-breaker
    def _stage4_key(item: Tuple[CommitteeCandidate, float]) -> Tuple[float, float, int]:
        c, sc = item
        # Favor higher MC 5th-pct preservation and fewer fragile rules cleanly on close ties
        return (round(sc, 2), c.mc.baseline_20.p05_terminal_equity_usd, -len(c.config.rules))

    top3_sorted = sorted(top3_cands, key=_stage4_key, reverse=True)
    winner_cand, win_sc = top3_sorted[0]

    # Check statistical / practical ties across Top 2
    inconclusive = False
    summary_note = f"Winner selected cleanly ({winner_cand.config.config_id}, score={win_sc:.2f}, tier={winner_cand.oos.maturity_tier})."
    if len(top3_sorted) >= 2:
        sec_cand, sec_sc = top3_sorted[1]
        score_gap = abs(win_sc - sec_sc)
        same_rules = len(winner_cand.config.rules) == len(sec_cand.config.rules)
        if score_gap < indistinguishable_score_margin and abs(winner_cand.oos.oos_metrics.net_pnl_usd - sec_cand.oos.oos_metrics.net_pnl_usd) < 1.0 and same_rules:
            inconclusive = True
            summary_note = (
                f"INCONCLUSIVE: Top contenders {winner_cand.config.config_id} ({win_sc:.2f}) and "
                f"{sec_cand.config.config_id} ({sec_sc:.2f}) are statistically indistinguishable."
            )

    top1_rec = _to_record(
        winner_cand,
        "STAGE_4_RUNNER_UP" if inconclusive else "SELECTED",
        (summary_note,) if inconclusive else (),
    )
    top3_recs = [top1_rec] + [_to_record(c, "STAGE_4_RUNNER_UP", ()) for c, _ in top3_sorted[1:]]
    top5_recs = top3_recs + [r for r in eliminated if r.status == "ELIMINATED_STAGE_3"]
    top10_recs = top5_recs + [r for r in eliminated if r.status == "ELIMINATED_STAGE_2"]

    return CommitteeOutcome(
        decision_status="INCONCLUSIVE" if inconclusive else "WINNER_SELECTED",
        winner=None if inconclusive else top1_rec,
        top_1=top1_rec,
        top_3=top3_recs,
        top_5=top5_recs,
        top_10=top10_recs,
        eliminated=eliminated,
        summary_note=summary_note,
    )
