"""
Compatibility Matrix & Multi-Rule/Compounding Validation Engine.

Enforces technical compatibility across:
- 1 Model (M01-M30)
- N Rules (0..50, no artificial upper cap like 5 rules)
- 1 or 2 Compounding Strategies (C01-C10, non-multiplicative composition)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from polybot.research.compounding import CompoundingSpec, get_compounding
from polybot.research.models import ModelSpec, get_model
from polybot.research.rules import RuleSpec, get_rule


@dataclass(frozen=True)
class CompatibilityReport:
    is_valid: bool
    errors: Tuple[str, ...] = ()
    warnings: Tuple[str, ...] = ()


def check_model_rule_compatibility(model: ModelSpec, rule: RuleSpec) -> Tuple[bool, Optional[str], Optional[str]]:
    """
    Returns (is_compatible, error_msg, warning_msg).
    Errors reject invalid structural combinations; warnings flag narrow/redundant overlaps.
    """
    mid = model.model_id
    rid = rule.rule_id

    if mid in rule.incompatible_model_ids:
        return (
            False,
            f"Rule {rid} is incompatible with model {mid}: {rule.model_compatibility}",
            None,
        )

    # Dynamic entry-window collapse checks
    eff_start = max(model.entry_start_sec, float(rule.parameters.get("entry_start_sec", model.entry_start_sec)))
    eff_end = min(model.entry_end_sec, float(rule.parameters.get("entry_end_sec", model.entry_end_sec)))
    if eff_end <= eff_start:
        return (
            False,
            f"Rule {rid} collapses model {mid} entry window to empty interval [{eff_start}, {eff_end}].",
            None,
        )

    # Redundancy / nuance warnings
    if rid == "R48_ConfidenceTierMultiplier":
        pass  # checked against compounding
    if rid == "R01_End245" and mid == "M05_180_245":
        return True, None, f"Rule {rid} is redundant with {mid} (already ends at 245s)."
    if rid == "R04_Floor087" and model.price_min >= 0.87:
        return True, None, f"Rule {rid} is redundant on {mid} (model price_min={model.price_min:.2f} >= 0.87)."
    if rid == "R13_Cap094" and model.price_max <= 0.94:
        return True, None, f"Rule {rid} is redundant on {mid} (model price_max={model.price_max:.2f} <= 0.94)."
    if rid == "R12_Start225" and model.entry_start_sec >= 225.0:
        return True, None, f"Rule {rid} is redundant on {mid} (model entry_start={model.entry_start_sec:.0f}s >= 225s)."

    return True, None, None


def check_rule_pair_compatibility(r1: RuleSpec, r2: RuleSpec) -> Tuple[bool, Optional[str]]:
    """Checks mutual exclusion groups and explicit asymmetric conflict declarations."""
    if r1.rule_id == r2.rule_id:
        return False, f"Duplicate rule selected: {r1.rule_id}."

    if r1.exclusive_group and r1.exclusive_group == r2.exclusive_group:
        return (
            False,
            f"Rules {r1.rule_id} and {r2.rule_id} belong to mutually exclusive group '{r1.exclusive_group}'.",
        )

    if r2.rule_id in r1.conflicts_with or r1.rule_id in r2.conflicts_with:
        return False, f"Rules {r1.rule_id} and {r2.rule_id} have an explicit technical conflict."

    return True, None


def check_compounding_compatibility(
    comp_specs: Sequence[CompoundingSpec],
) -> Tuple[bool, List[str], List[str]]:
    """
    Validates 1 or 2 compounding strategies:
    - Exactly 1 base sizer ('base_sizer' or 'base_sizer_with_ratchet')
    - At most 1 'risk_overlay'
    - Never two primary base sizers (prevents blind size multiplication / ambiguous sizing)
    """
    errors: List[str] = []
    warnings: List[str] = []

    if not comp_specs or len(comp_specs) > 2:
        errors.append(f"Configuration must contain 1 or 2 compounding strategies, got {len(comp_specs)}.")
        return False, errors, warnings

    seen: Set[str] = set()
    for c in comp_specs:
        if c.compounding_id in seen:
            errors.append(f"Duplicate compounding strategy selected: {c.compounding_id}.")
        seen.add(c.compounding_id)

    bases = [c for c in comp_specs if c.role != "risk_overlay"]
    overlays = [c for c in comp_specs if c.role == "risk_overlay"]

    if len(bases) == 0:
        errors.append(
            f"At least 1 primary base_sizer is required; cannot run standalone risk_overlay {[o.compounding_id for o in overlays]}."
        )
    elif len(bases) > 1:
        errors.append(
            f"Incompatible dual base_sizers {[b.compounding_id for b in bases]}: "
            "pair one base_sizer with at most one non-multiplicative risk_overlay (C08/C10)."
        )

    if len(overlays) > 1:
        errors.append(
            f"Conflicting dual risk overlays {[o.compounding_id for o in overlays]}: maximum 1 risk_overlay supported."
        )

    if len(bases) == 1 and len(overlays) == 1:
        b, o = bases[0], overlays[0]
        if "risk_overlay" not in b.compatible_partner_roles:
            errors.append(
                f"{b.compounding_id} cannot pair with {o.compounding_id}: fixed $1.00 floor leaves no room for non-blocking risk downscaling."
            )

    return len(errors) == 0, errors, warnings


def validate_configuration(
    model_id: str,
    rule_ids: Sequence[str],
    compounding_ids: Sequence[str],
) -> CompatibilityReport:
    """Full structural and technical validation for (1 Model + K Rules + 1-2 Compounding)."""
    errors: List[str] = []
    warnings: List[str] = []

    try:
        model = get_model(model_id)
    except KeyError as exc:
        return CompatibilityReport(is_valid=False, errors=(str(exc),))

    rules: List[RuleSpec] = []
    for rid in rule_ids:
        try:
            rules.append(get_rule(rid))
        except KeyError as exc:
            errors.append(str(exc))

    comp_specs: List[CompoundingSpec] = []
    for cid in compounding_ids:
        try:
            comp_specs.append(get_compounding(cid))
        except KeyError as exc:
            errors.append(str(exc))

    if errors:
        return CompatibilityReport(is_valid=False, errors=tuple(errors))

    # Model-rule checks
    for r in rules:
        ok, err, warn = check_model_rule_compatibility(model, r)
        if not ok and err:
            errors.append(err)
        if warn:
            warnings.append(warn)

    # Rule-rule pairwise conflict checks & dependency checks
    resolved_rule_ids = {r.rule_id for r in rules}
    for i in range(len(rules)):
        for req in rules[i].requires_rules:
            if req not in resolved_rule_ids:
                errors.append(f"Rule {rules[i].rule_id} requires missing rule {req}.")
        for j in range(i + 1, len(rules)):
            ok, err = check_rule_pair_compatibility(rules[i], rules[j])
            if not ok and err:
                errors.append(err)

    # Compounding & rule-compounding interaction checks
    comp_ok, comp_errs, comp_warns = check_compounding_compatibility(comp_specs)
    errors.extend(comp_errs)
    warnings.extend(comp_warns)

    comp_ids_set = {c.compounding_id for c in comp_specs}
    if "R48_ConfidenceTierMultiplier" in resolved_rule_ids and "C03_EdgeKelly" in comp_ids_set:
        warnings.append(
            "R48_ConfidenceTierMultiplier paired with C03_EdgeKelly double-weights signal edge; keep sizing clamp active."
        )

    return CompatibilityReport(
        is_valid=len(errors) == 0,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )
