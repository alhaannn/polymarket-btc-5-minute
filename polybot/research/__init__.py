"""
Polymarket Quantitative Research Universe Package (30 Models x 50 Rules x 10 Compounding).
"""
from polybot.research.compatibility import (
    CompatibilityReport,
    check_compounding_compatibility,
    check_model_rule_compatibility,
    check_rule_pair_compatibility,
    validate_configuration,
)
from polybot.research.composer import ResearchConfiguration, build_config_id, compose_configuration
from polybot.research.compounding import (
    COMPOUNDING_ALIASES,
    COMPOUNDING_REGISTRY,
    CompoundingSpec,
    CompoundingState,
    apply_risk_overlay,
    compose_compounding_stake,
    compute_base_stake,
    get_compounding,
    list_compounding,
)
from polybot.research.models import (
    MODEL_ALIASES,
    MODEL_REGISTRY,
    ModelSpec,
    get_model,
    list_models,
)
from polybot.research.rules import (
    RULE_ALIASES,
    RULE_CATEGORIES,
    RULE_REGISTRY,
    RuleSpec,
    get_rule,
    list_rules,
)

__all__ = [
    "MODEL_REGISTRY",
    "MODEL_ALIASES",
    "ModelSpec",
    "get_model",
    "list_models",
    "RULE_REGISTRY",
    "RULE_ALIASES",
    "RULE_CATEGORIES",
    "RuleSpec",
    "get_rule",
    "list_rules",
    "COMPOUNDING_REGISTRY",
    "COMPOUNDING_ALIASES",
    "CompoundingSpec",
    "CompoundingState",
    "get_compounding",
    "list_compounding",
    "compute_base_stake",
    "apply_risk_overlay",
    "compose_compounding_stake",
    "CompatibilityReport",
    "check_model_rule_compatibility",
    "check_rule_pair_compatibility",
    "check_compounding_compatibility",
    "validate_configuration",
    "ResearchConfiguration",
    "build_config_id",
    "compose_configuration",
]
