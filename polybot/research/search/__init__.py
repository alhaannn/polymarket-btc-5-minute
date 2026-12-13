"""
Compatibility-Gated Stage A-D Discovery Search & Selection-Bias Controls.
"""
from polybot.research.search.generators import (
    ExperimentTrialTracker,
    SearchCandidateResult,
    beam_search_stage_b2,
    compute_deflated_sharpe_ratio,
    generate_stage_a_candidates,
    generate_stage_b1_pairs,
    generate_stage_cd_configs,
    greedy_and_evolutionary_stage_b3,
    leave_one_out_ablation_prune,
    valid_compounding_sets,
)

__all__ = [
    "SearchCandidateResult",
    "ExperimentTrialTracker",
    "compute_deflated_sharpe_ratio",
    "valid_compounding_sets",
    "generate_stage_a_candidates",
    "generate_stage_b1_pairs",
    "beam_search_stage_b2",
    "leave_one_out_ablation_prune",
    "greedy_and_evolutionary_stage_b3",
    "generate_stage_cd_configs",
]
