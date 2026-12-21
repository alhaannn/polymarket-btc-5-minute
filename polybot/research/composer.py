"""
Multi-Rule + Dual-Compounding Configuration Composer.

Supports arbitrary compatible combinations of:
- ONE Model (M01-M30)
- MULTIPLE Rules (unlimited arity: 0, 1, 2, ..., K compatible rules across R01-R50)
- ONE or TWO Compounding Strategies (1 base_sizer + optional 1 risk_overlay from C01-C10)
"""
from __future__ import annotations

import dataclasses
import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from polybot.research.compatibility import CompatibilityReport, validate_configuration
from polybot.research.compounding import CompoundingSpec, CompoundingState, compose_compounding_stake, get_compounding
from polybot.research.models import ModelSpec, get_model
from polybot.research.rules import RuleSpec, get_rule


@dataclass(frozen=True)
class ResearchConfiguration:
    config_id: str
    model: ModelSpec
    rules: Tuple[RuleSpec, ...]
    compounding: Tuple[CompoundingSpec, ...]
    compatibility: CompatibilityReport
    effective_entry_start_sec: float
    effective_entry_end_sec: float
    effective_price_min: float
    effective_price_max: float
    effective_min_edge: float
    effective_z_min: float
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def rule_count(self) -> int:
        return len(self.rules)

    @property
    def compounding_count(self) -> int:
        return len(self.compounding)

    def evaluate_stake(self, state: CompoundingState) -> float:
        """Compute non-multiplicative stake USD using configured 1-or-2 compounding mechanisms."""
        return compose_compounding_stake([c.compounding_id for c in self.compounding], state)

    def to_strategy_overrides(self) -> Dict[str, Any]:
        """
        Compile baseline StrategyConfig-compatible overrides plus explicit multi-rule
        & dual-compounding manifest for research simulation.
        """
        rule_ids = [r.rule_id for r in self.rules]
        return {
            "strategy_variant": self.config_id,
            "entry_start_sec": self.effective_entry_start_sec,
            "entry_end_sec": self.effective_entry_end_sec,
            "price_min": self.effective_price_min,
            "price_max": self.effective_price_max,
            "min_edge": self.effective_min_edge,
            "z_min": self.effective_z_min,
            "prefer_binance_spot": self.model.prefer_binance_spot,
            "platt_a": self.model.platt_a,
            "platt_b": self.model.platt_b,
            "early_exit": self.model.early_exit or any(r.stage == "post_entry_exit" for r in self.rules),
            "require_twap_lead": "R07_TwapLead" in rule_ids,
            "use_maker": "R14_Maker" in rule_ids,
            "research_model_id": self.model.model_id,
            "research_rule_ids": tuple(rule_ids),
            "research_compounding_ids": tuple(c.compounding_id for c in self.compounding),
        }


def build_config_id(
    model: ModelSpec,
    rules: Sequence[RuleSpec],
    compounding: Sequence[CompoundingSpec],
) -> str:
    """Create canonical stable short identifier (readable for small sets, compact hash suffix for huge rule sets)."""
    sorted_rules = sorted(rules, key=lambda r: r.short_code)
    comp_part = "+".join(c.short_code for c in compounding)
    if not sorted_rules:
        rule_part = "R00"
    elif len(sorted_rules) <= 4:
        rule_part = "+".join(r.short_code for r in sorted_rules)
    else:
        digest = hashlib.sha1("+".join(r.short_code for r in sorted_rules).encode("ascii")).hexdigest()[:6]
        rule_part = f"R{len(sorted_rules)}x_{digest}"
    return f"{model.short_code}__{rule_part}__{comp_part}"


def compose_configuration(
    model_id: str,
    rule_ids: Sequence[str],
    compounding_ids: Sequence[str],
    rule_param_overrides: Optional[Mapping[str, Mapping[str, Any]]] = None,
    config_id_suffix: Optional[str] = None,
) -> ResearchConfiguration:
    """
    Validate and assemble a unified research configuration from:
    - 1 model (by canonical ID, short code M01..M30, or legacy ID)
    - N rules (0..50, arbitrary count, no hard max-5 cap)
    - 1 or 2 compounding strategies (1 base_sizer + optional 1 risk_overlay)
    Optional `rule_param_overrides` clones matching `RuleSpec`s with custom parameters
    without mutating the global `RULE_REGISTRY`.
    """
    report = validate_configuration(model_id, rule_ids, compounding_ids)
    if not report.is_valid:
        raise ValueError("Invalid configuration: " + " | ".join(report.errors))

    model = get_model(model_id)
    overrides = dict(rule_param_overrides or {})
    cloned_rules = []
    for rid in rule_ids:
        r = get_rule(rid)
        ovr = overrides.get(r.rule_id) or overrides.get(r.short_code) or overrides.get(rid)
        if ovr:
            merged = dict(r.parameters)
            merged.update(dict(ovr))
            r = dataclasses.replace(r, parameters=merged)
        cloned_rules.append(r)

    # Preserve canonical ascending rule order so permutation duplicates yield identical IDs
    rules = tuple(sorted(cloned_rules, key=lambda r: r.short_code))
    compounding = tuple(get_compounding(cid) for cid in compounding_ids)

    eff_start = model.entry_start_sec
    eff_end = model.entry_end_sec
    eff_pmin = model.price_min
    eff_pmax = model.price_max

    for r in rules:
        if "entry_start_sec" in r.parameters:
            eff_start = max(eff_start, float(r.parameters["entry_start_sec"]))
        if "entry_end_sec" in r.parameters:
            eff_end = min(eff_end, float(r.parameters["entry_end_sec"]))
        if "price_min" in r.parameters:
            eff_pmin = max(eff_pmin, float(r.parameters["price_min"]))
        if "price_max" in r.parameters:
            eff_pmax = min(eff_pmax, float(r.parameters["price_max"]))

    base_cid = build_config_id(model, rules, compounding)
    if config_id_suffix:
        clean_sfx = str(config_id_suffix).strip().strip("_")
        if clean_sfx:
            base_cid = f"{base_cid}__{clean_sfx}"

    return ResearchConfiguration(
        config_id=base_cid,
        model=model,
        rules=rules,
        compounding=compounding,
        compatibility=report,
        effective_entry_start_sec=eff_start,
        effective_entry_end_sec=eff_end,
        effective_price_min=eff_pmin,
        effective_price_max=eff_pmax,
        effective_min_edge=model.min_edge,
        effective_z_min=model.z_min,
        metadata={
            "rule_categories": sorted({r.category for r in rules}),
            "warnings": list(report.warnings),
            "rule_param_overrides": {k: dict(v) for k, v in overrides.items()} if overrides else {},
        },
    )
