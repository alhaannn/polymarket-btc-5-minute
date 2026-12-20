"""
Compatibility-Gated Stage A-D Configuration Search & Multiple-Testing Controls.

Implements:
- Stage A: Individual baselines (30 models, 50 single-rule ablations atop anchors,
           and all 22 valid solo + non-multiplicative overlay compounding settings)
- Stage B: Correlation-screened 2-rule pairs (B1), Beam Search width=15 3-rule+
           expansion (B2), and Unbounded Forward Selection + Evolutionary Mutation
           with mandatory Leave-One-Out (LOO) Rule Ablation Pruning (B3, no 5-rule cap)
- Stage C & D: Full compounding + small-seed ($10/$20) / $1 flat evaluation manifests
- Deflated Sharpe Ratio (DSR) & ExperimentTrialTracker against selection bias
"""
from __future__ import annotations

import itertools
import math
import random
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from polybot.research import (
    ResearchConfiguration,
    compose_configuration,
    list_compounding,
    list_models,
    list_rules,
    validate_configuration,
)
from polybot.model import standard_normal_cdf


@dataclass
class SearchCandidateResult:
    config: ResearchConfiguration
    score: float
    net_pnl_usd: float = 0.0
    trades: int = 0
    stage: str = "A"
    metadata: Dict[str, float] = field(default_factory=dict)


class ExperimentTrialTracker:
    """Tracks distinct hypotheses evaluated on dev folds for DSR multiple-testing adjustment."""

    def __init__(self) -> None:
        self.seen_config_ids: Set[str] = set()
        self.sharpe_observations: List[float] = []

    def record_trial(self, config_id: str, observed_sharpe: float) -> None:
        self.seen_config_ids.add(config_id)
        if math.isfinite(observed_sharpe):
            self.sharpe_observations.append(float(observed_sharpe))

    @property
    def n_trials(self) -> int:
        return max(1, len(self.seen_config_ids))


def compute_deflated_sharpe_ratio(
    observed_sharpe: float,
    n_obs: int,
    n_trials: int,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    var_sharpe_across_trials: float = 0.25,
) -> float:
    """
    Bailey & Lopez de Prado Deflated Sharpe Ratio (probability in [0, 1] that
    observed Sharpe exceeds the expected maximum spurious Sharpe across `n_trials`).
    """
    if n_obs < 4 or not math.isfinite(observed_sharpe):
        return 0.0
    m = max(1, int(n_trials))
    if m == 1:
        sr_bench = 0.0
    else:
        euler_gamma = 0.5772156649
        # Approximate inverse normal of (1 - 1/M) and (1 - 1/(M*e))
        z1 = _inv_norm_cdf(1.0 - 1.0 / m)
        z2 = _inv_norm_cdf(1.0 - 1.0 / (m * math.e))
        sr_max_std = (1.0 - euler_gamma) * z1 + euler_gamma * z2
        sr_bench = math.sqrt(max(var_sharpe_across_trials, 1e-6)) * sr_max_std

    denom_sq = 1.0 - skewness * observed_sharpe + ((kurtosis - 1.0) / 4.0) * (observed_sharpe ** 2)
    sr_std = math.sqrt(max(denom_sq, 1e-6) / max(n_obs - 1, 1))
    z_dsr = (observed_sharpe - sr_bench) / max(sr_std, 1e-9)
    return float(standard_normal_cdf(z_dsr))


def _inv_norm_cdf(p: float) -> float:
    """Beasley-Springer-Moro inverse standard normal approximation."""
    from scipy.stats import norm  # type: ignore

    p_c = max(1e-12, min(1.0 - 1e-12, float(p)))
    return float(norm.ppf(p_c))


def valid_compounding_sets() -> List[Tuple[str, ...]]:
    """
    Enumerate every valid solo `base_sizer` and `(base_sizer + risk_overlay)` pair
    permitted by `compatibility.py` (8 solo + 14 dual = 22 settings).
    """
    all_c = list_compounding()
    bases = [c.compounding_id for c in all_c if c.role != "risk_overlay"]
    overlays = [c.compounding_id for c in all_c if c.role == "risk_overlay"]
    valid: List[Tuple[str, ...]] = []
    for b in bases:
        if validate_configuration("M01_B0", [], [b]).is_valid:
            valid.append((b,))
        for o in overlays:
            if validate_configuration("M01_B0", [], [b, o]).is_valid:
                valid.append((b, o))
    return valid


def generate_stage_a_candidates(
    anchor_models: Sequence[str] = ("M01_B0", "M13_BnLead", "M23_KalmanBasisLead"),
    baseline_compounding: str = "C01_Flat1",
    active_only: bool = False,
) -> Dict[str, List[ResearchConfiguration]]:
    """
    Generate Stage A profiling suites:
    - models_solo: registered models (or 15 active curated models when `active_only=True`) with [] rules + baseline compounding
    - rules_single_ablation: all valid (anchor_model + [single_rule] + baseline_compounding)
    - compounding_suite: all valid solo & dual compounding strategies atop anchors[0]
    """
    models_solo = [
        compose_configuration(m.model_id, [], [baseline_compounding])
        for m in list_models(active_only=active_only)
    ]

    all_rules = list_rules()
    rules_ablation: List[ResearchConfiguration] = []
    for mid in anchor_models:
        for r in all_rules:
            rep = validate_configuration(mid, [r.rule_id], [baseline_compounding])
            if rep.is_valid:
                rules_ablation.append(compose_configuration(mid, [r.rule_id], [baseline_compounding]))

    top_anchor = anchor_models[0]
    comp_suite = [
        compose_configuration(top_anchor, [], list(cset))
        for cset in valid_compounding_sets()
    ]

    return {
        "models_solo": models_solo,
        "rules_single_ablation": rules_ablation,
        "compounding_suite": comp_suite,
    }


def generate_stage_b1_pairs(
    model_id: str,
    candidate_rule_ids: Sequence[str],
    compounding_ids: Sequence[str] = ("C01_Flat1",),
    correlation_matrix: Optional[Dict[Tuple[str, str], float]] = None,
    max_abs_corr: float = 0.90,
) -> List[ResearchConfiguration]:
    """
    Generate all valid compatible 2-rule pairs for `model_id`, pruning pairs whose
    historical gate-pass correlation exceeds `max_abs_corr`.
    """
    configs: List[ResearchConfiguration] = []
    unique_rules = sorted(set(candidate_rule_ids))
    for r1, r2 in itertools.combinations(unique_rules, 2):
        if correlation_matrix is not None:
            corr = correlation_matrix.get((r1, r2), correlation_matrix.get((r2, r1), 0.0))
            if abs(corr) > max_abs_corr:
                continue
        rep = validate_configuration(model_id, [r1, r2], compounding_ids)
        if rep.is_valid:
            configs.append(compose_configuration(model_id, [r1, r2], compounding_ids))
    return configs


def beam_search_stage_b2(
    model_id: str,
    seed_rule_sets: Sequence[Sequence[str]],
    rule_pool: Sequence[str],
    compounding_ids: Sequence[str],
    evaluator_fn: Callable[[ResearchConfiguration], SearchCandidateResult],
    beam_width: int = 15,
    expansion_steps: int = 2,
    min_delta_score: float = 1e-4,
    tracker: Optional[ExperimentTrialTracker] = None,
    batch_evaluator_fn: Optional[Callable[[Sequence[ResearchConfiguration]], Sequence[SearchCandidateResult]]] = None,
    max_rules: Optional[int] = None,
) -> List[SearchCandidateResult]:
    """
    Compatibility-filtered Beam Search expanding multi-rule sets (`B2`: 2->3->k rules)
    with optional `max_rules` depth bound (unbounded when `max_rules=None`).
    """
    beam: Dict[str, SearchCandidateResult] = {}
    seed_cfgs: List[ResearchConfiguration] = []
    for seed in seed_rule_sets:
        if max_rules is not None and len(set(seed)) > max_rules:
            continue
        if validate_configuration(model_id, seed, compounding_ids).is_valid:
            seed_cfgs.append(compose_configuration(model_id, seed, compounding_ids))

    seed_results = batch_evaluator_fn(seed_cfgs) if (batch_evaluator_fn is not None and seed_cfgs) else [evaluator_fn(c) for c in seed_cfgs]
    for cfg, res in zip(seed_cfgs, seed_results):
        res.stage = "B2_SEED"
        beam[cfg.config_id] = res
        if tracker:
            tracker.record_trial(cfg.config_id, res.score)

    ordered_beam = sorted(beam.values(), key=lambda x: x.score, reverse=True)[:beam_width]

    for step in range(expansion_steps):
        next_pool: Dict[str, SearchCandidateResult] = {r.config.config_id: r for r in ordered_beam}
        step_candidates: List[Tuple[ResearchConfiguration, float]] = []
        seen_step: Set[str] = set()
        for parent in ordered_beam:
            parent_ids = {r.rule_id for r in parent.config.rules}
            if max_rules is not None and len(parent_ids) >= max_rules:
                continue
            for cand_r in rule_pool:
                if cand_r in parent_ids:
                    continue
                new_rules = sorted(parent_ids | {cand_r})
                if max_rules is not None and len(new_rules) > max_rules:
                    continue
                if not validate_configuration(model_id, new_rules, compounding_ids).is_valid:
                    continue
                cfg = compose_configuration(model_id, new_rules, compounding_ids)
                if cfg.config_id in next_pool or cfg.config_id in seen_step:
                    continue
                seen_step.add(cfg.config_id)
                step_candidates.append((cfg, parent.score))

        step_cfgs = [c for c, _ in step_candidates]
        step_results = batch_evaluator_fn(step_cfgs) if (batch_evaluator_fn is not None and step_cfgs) else [evaluator_fn(c) for c in step_cfgs]
        for (cfg, parent_score), res in zip(step_candidates, step_results):
            res.stage = f"B2_STEP_{step + 1}"
            if tracker:
                tracker.record_trial(cfg.config_id, res.score)
            if res.score >= parent_score + min_delta_score:
                next_pool[cfg.config_id] = res
        ordered_beam = sorted(next_pool.values(), key=lambda x: x.score, reverse=True)[:beam_width]

    return ordered_beam


def leave_one_out_ablation_prune(
    candidate: SearchCandidateResult,
    compounding_ids: Sequence[str],
    evaluator_fn: Callable[[ResearchConfiguration], SearchCandidateResult],
    tolerance: float = 1e-4,
    tracker: Optional[ExperimentTrialTracker] = None,
    batch_evaluator_fn: Optional[Callable[[Sequence[ResearchConfiguration]], Sequence[SearchCandidateResult]]] = None,
) -> SearchCandidateResult:
    """
    Mandatory Leave-One-Out (`LOO`) rule ablation: iteratively drops any redundant rule
    whose removal leaves validation score >= (current_score - tolerance).
    """
    current = candidate
    model_id = current.config.model.model_id

    improved = True
    while improved and len(current.config.rules) >= 2:
        improved = False
        rids = [r.rule_id for r in current.config.rules]
        sub_cfgs: List[ResearchConfiguration] = []
        for idx in range(len(rids)):
            sub_rules = rids[:idx] + rids[idx + 1 :]
            if validate_configuration(model_id, sub_rules, compounding_ids).is_valid:
                sub_cfgs.append(compose_configuration(model_id, sub_rules, compounding_ids))

        sub_results = batch_evaluator_fn(sub_cfgs) if (batch_evaluator_fn is not None and sub_cfgs) else [evaluator_fn(c) for c in sub_cfgs]
        best_pruned: Optional[SearchCandidateResult] = None
        for cfg, res in zip(sub_cfgs, sub_results):
            res.stage = "B3_LOO_PRUNE"
            if tracker:
                tracker.record_trial(cfg.config_id, res.score)
            if res.score >= current.score - tolerance:
                if best_pruned is None or res.score > best_pruned.score:
                    best_pruned = res
        if best_pruned is not None:
            current = best_pruned
            improved = True

    return current


def greedy_and_evolutionary_stage_b3(
    model_id: str,
    seed_rules: Sequence[str],
    rule_pool: Sequence[str],
    compounding_ids: Sequence[str],
    evaluator_fn: Callable[[ResearchConfiguration], SearchCandidateResult],
    max_generations: int = 8,
    min_delta_score: float = 1e-4,
    enable_evolution_mutations: int = 12,
    rng_seed: int = 42,
    tracker: Optional[ExperimentTrialTracker] = None,
    batch_evaluator_fn: Optional[Callable[[Sequence[ResearchConfiguration]], Sequence[SearchCandidateResult]]] = None,
    max_rules: Optional[int] = None,
) -> SearchCandidateResult:
    """
    Stage B3 forward selection + optional single-rule swap/add mutations
    (bounded only if `max_rules` is specified), followed by mandatory Leave-One-Out rule pruning.
    """
    current_rules = sorted(set(seed_rules))
    if max_rules is not None and len(current_rules) > max_rules:
        current_rules = current_rules[:max_rules]
    cfg0 = compose_configuration(model_id, current_rules, compounding_ids)
    best = evaluator_fn(cfg0)
    best.stage = "B3_INIT"
    if tracker:
        tracker.record_trial(cfg0.config_id, best.score)

    evaluated_ids: Set[str] = {cfg0.config_id}

    # Greedy forward additions while validation score improves
    for gen in range(max_generations):
        cur_set = {r.rule_id for r in best.config.rules}
        if max_rules is not None and len(cur_set) >= max_rules:
            break
        gen_cfgs: List[ResearchConfiguration] = []
        for cand_r in rule_pool:
            if cand_r in cur_set:
                continue
            trial_rules = sorted(cur_set | {cand_r})
            if max_rules is not None and len(trial_rules) > max_rules:
                continue
            if not validate_configuration(model_id, trial_rules, compounding_ids).is_valid:
                continue
            cfg = compose_configuration(model_id, trial_rules, compounding_ids)
            if cfg.config_id in evaluated_ids:
                continue
            evaluated_ids.add(cfg.config_id)
            gen_cfgs.append(cfg)

        gen_results = batch_evaluator_fn(gen_cfgs) if (batch_evaluator_fn is not None and gen_cfgs) else [evaluator_fn(c) for c in gen_cfgs]
        gen_best: Optional[SearchCandidateResult] = None
        for res in gen_results:
            res.stage = f"B3_FWD_{gen + 1}"
            if tracker:
                tracker.record_trial(res.config.config_id, res.score)
            if res.score >= best.score + min_delta_score and (gen_best is None or res.score > gen_best.score):
                gen_best = res
        if gen_best is None:
            break
        best = gen_best

    # Seeded evolutionary 1-rule swap/add mutations to escape greedy local optima
    rng = random.Random(rng_seed)
    pool_list = list(rule_pool)
    for m_idx in range(enable_evolution_mutations):
        cur_list = [r.rule_id for r in best.config.rules]
        if not cur_list or not pool_list:
            break
        cand_r = rng.choice(pool_list)
        if cand_r in cur_list:
            continue
        drop_idx = rng.randrange(len(cur_list))
        mut_rules = sorted(cur_list[:drop_idx] + cur_list[drop_idx + 1 :] + [cand_r])
        if not validate_configuration(model_id, mut_rules, compounding_ids).is_valid:
            continue
        cfg = compose_configuration(model_id, mut_rules, compounding_ids)
        if cfg.config_id in evaluated_ids:
            continue
        evaluated_ids.add(cfg.config_id)
        res = evaluator_fn(cfg)
        res.stage = f"B3_MUT_{m_idx + 1}"
        if tracker:
            tracker.record_trial(cfg.config_id, res.score)
        if res.score >= best.score + min_delta_score:
            best = res

    # Mandatory Leave-One-Out pruning to remove zero-value or redundant rules
    return leave_one_out_ablation_prune(
        best,
        compounding_ids=compounding_ids,
        evaluator_fn=evaluator_fn,
        tolerance=min_delta_score,
        tracker=tracker,
        batch_evaluator_fn=batch_evaluator_fn,
    )


def generate_stage_cd_configs(
    signal_sets: Sequence[Tuple[str, Sequence[str]]],
    compounding_sets: Optional[Sequence[Sequence[str]]] = None,
) -> List[ResearchConfiguration]:
    """
    Generate Stage C/D full configurations combining surviving `(model_id, rule_ids)`
    with every valid solo and non-multiplicative dual-compounding mechanism (`22` default).
    """
    csets = list(compounding_sets) if compounding_sets is not None else valid_compounding_sets()
    configs: List[ResearchConfiguration] = []
    seen: Set[str] = set()
    for model_id, rule_ids in signal_sets:
        for cset in csets:
            if not validate_configuration(model_id, rule_ids, cset).is_valid:
                continue
            cfg = compose_configuration(model_id, rule_ids, cset)
            if cfg.config_id not in seen:
                seen.add(cfg.config_id)
                configs.append(cfg)
    return configs
