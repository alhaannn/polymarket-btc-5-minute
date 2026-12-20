"""
Verification tests for Phase 1 Quantitative Research Universe Expansion:
30 Models x 50 Rules x 10 Compounding Strategies, Compatibility Matrix,
Unlimited Multi-Rule Composition, and Non-Multiplicative Dual Compounding.
"""
from __future__ import annotations

import pytest

from polybot.research import (
    COMPOUNDING_REGISTRY,
    MODEL_REGISTRY,
    RULE_CATEGORIES,
    RULE_REGISTRY,
    CompoundingState,
    compose_compounding_stake,
    compose_configuration,
    get_compounding,
    get_model,
    get_rule,
    list_compounding,
    list_models,
    list_rules,
    validate_configuration,
)


def test_exact_universe_counts_and_uniqueness():
    all_models = list_models()
    all_rules = list_rules()
    all_comp = list_compounding()

    assert len(all_models) == 36
    assert len(MODEL_REGISTRY) == 36
    assert len({m.model_id for m in all_models}) == 36
    assert len({m.short_code for m in all_models}) == 36
    active_models = list_models(active_only=True)
    assert len(active_models) == 15
    for mid in ("M10_Z16", "M09_088_094", "M32_KalmanTight235", "M33_TWAPBridgeTight240", "M34_KalmanStudentT", "M35_LateZ16TWAP", "M36_HawkesTight230"):
        assert get_model(mid).active_for_search is True
    assert get_model("M13_BnLead").active_for_search is False
    assert get_model("M31_M09_M10_Confluence").active_for_search is False

    assert len(all_rules) == 53
    assert len(RULE_REGISTRY) == 53
    assert len({r.rule_id for r in all_rules}) == 53
    assert len({r.short_code for r in all_rules}) == 53

    assert len(all_comp) == 11
    assert len(COMPOUNDING_REGISTRY) == 11
    assert len({c.compounding_id for c in all_comp}) == 11
    assert len({c.short_code for c in all_comp}) == 11


def test_existing_components_preserved_and_legacy_aliases_work():
    existing_models = list_models(existing_only=True)
    new_models = list_models(existing_only=False)
    assert len(existing_models) == 15
    assert len(new_models) == 21

    legacy_model_ids = [
        "M1_B0", "M2_B9", "M3_B11", "M4_Wide180", "M5_180_245",
        "M6_200_255", "M7_E35_Z13", "M8_087_095", "M9_088_094", "M10_Z16",
        "M11_E45_Z11", "M12_240_280", "M13_BnLead", "M14_PlattWF", "M15_EarlyExit",
    ]
    for idx, lid in enumerate(legacy_model_ids, start=1):
        by_legacy = get_model(lid)
        by_short = get_model(f"M{idx:02d}")
        assert by_legacy == by_short
        assert by_legacy.is_existing is True

    # Spot-check production baseline M13_BnLead & M1_B0 exact bounds
    m1 = get_model("M1_B0")
    assert (m1.entry_start_sec, m1.entry_end_sec, m1.price_min, m1.price_max) == (220.0, 285.0, 0.85, 0.96)
    m13 = get_model("M13_BnLead")
    assert m13.prefer_binance_spot is True
    assert m13.min_edge == 0.025 and m13.z_min == 1.2

    existing_rules = list_rules(existing_only=True)
    new_rules = list_rules(existing_only=False)
    assert len(existing_rules) == 15
    assert len(new_rules) == 38

    legacy_rule_ids = [
        "R1_End245", "R2_FlowGtNeg5", "R3_FlowGt0", "R4_Floor087", "R5_RegimeWF",
        "R6_Skip20_22", "R7_TwapLead", "R8_VolNormLead", "R9_Drift020", "R10_VolSpk20",
        "R11_SprdDepth", "R12_Start225", "R13_Cap094", "R14_Maker", "R15_Retry3s",
    ]
    for idx, rid in enumerate(legacy_rule_ids, start=1):
        assert get_rule(rid) == get_rule(f"R{idx:02d}")
        assert get_rule(rid).is_existing is True

    existing_comp = list_compounding(existing_only=True)
    new_comp = list_compounding(existing_only=False)
    assert len(existing_comp) == 5
    assert len(new_comp) == 6

    for idx, cid in enumerate(["C1_Flat1", "C2_Smooth10", "C3_EdgeKelly", "C4_Vault", "C5_VolAdapt"], start=1):
        assert get_compounding(cid) == get_compounding(f"C{idx:02d}")
        assert get_compounding(cid).is_existing is True


def test_all_50_rules_have_complete_13_field_specs_and_category_coverage():
    observed_categories = {r.category for r in list_rules()}
    assert observed_categories == set(RULE_CATEGORIES)
    assert len(RULE_CATEGORIES) == 12

    for r in list_rules():
        assert r.rule_id
        assert r.name
        assert r.category in RULE_CATEGORIES
        assert r.math_logic
        assert len(r.required_inputs) >= 1
        assert r.entry_conditions
        assert r.exit_conditions
        assert r.expected_contribution
        assert r.potential_weaknesses
        assert r.model_compatibility
        assert r.rule_compatibility
        assert r.potential_conflicts
        assert r.computational_complexity


def test_multi_rule_composition_has_no_arbitrary_max_five_limit():
    # Compose a realistic 8-rule configuration (exceeding 5 rules!)
    eight_rules = [
        "R07_TwapLead",
        "R11_SprdDepth",
        "R16_EmaSlopeAlign",
        "R19_RocSurgeGuard",
        "R24_TwapSpotConvergence",
        "R35_DualFeedAgree",
        "R38_ConsecLossCooldown",
        "R45_ProfitLockTakeProfit",
    ]
    cfg = compose_configuration("M23_KalmanBasisLead", eight_rules, ["C04_Vault", "C10_DailyRiskCapOverlay"])
    assert cfg.rule_count == 8
    assert cfg.compounding_count == 2
    assert cfg.compatibility.is_valid is True
    overrides = cfg.to_strategy_overrides()
    assert len(overrides["research_rule_ids"]) == 8
    assert overrides["early_exit"] is True  # enabled automatically by R45 post_entry_exit rule


def test_compatibility_rejects_invalid_and_conflicting_combinations():
    # 1. Rule-rule exclusive group conflict (R02 vs R03 signed flow)
    r_flow = validate_configuration("M01_B0", ["R02_FlowGtNeg5", "R03_FlowGt0"], ["C02_Smooth10"])
    assert not r_flow.is_valid
    assert any("exclusive group" in err for err in r_flow.errors)

    # 2. Rule-rule explicit conflict (R01 End245 vs R42 TighterLateWindow >=260s)
    r_win = validate_configuration("M01_B0", ["R01_End245", "R42_TighterLateWindow"], ["C02_Smooth10"])
    assert not r_win.is_valid

    # 3. Rule-rule stop conflict (R44 vs R46)
    r_stop = validate_configuration("M13_BnLead", ["R44_DynamicProbStop", "R46_TrailingProbStop"], ["C04_Vault"])
    assert not r_stop.is_valid

    # 4. Model-rule structural incompatibility (M12 240-280 vs R01 End245, M18 OU vs R32 TrendGate, M29 vs R14 Maker)
    assert not validate_configuration("M12_240_280", ["R01_End245"], ["C01_Flat1"]).is_valid
    assert not validate_configuration("M18_OUMeanRev", ["R32_TrendChopGate"], ["C02_Smooth10"]).is_valid
    assert not validate_configuration("M29_NetUtilitySpread", ["R14_Maker"], ["C02_Smooth10"]).is_valid
    assert not validate_configuration("M15_EarlyExit", ["R44_DynamicProbStop"], ["C02_Smooth10"]).is_valid


def test_compounding_compatibility_and_non_multiplicative_behavior():
    # Reject dual base sizers (e.g. C02 + C03), dual overlays, standalone overlay, or C01 + overlay
    assert not validate_configuration("M01_B0", [], ["C02_Smooth10", "C03_EdgeKelly"]).is_valid
    assert not validate_configuration("M01_B0", [], ["C08_EquityEMAOverlay"]).is_valid
    assert not validate_configuration("M01_B0", [], ["C02_Smooth10", "C08_EquityEMAOverlay", "C10_DailyRiskCapOverlay"]).is_valid
    assert not validate_configuration("M01_B0", [], ["C01_Flat1", "C08_EquityEMAOverlay"]).is_valid

    # Valid single & dual combinations
    assert validate_configuration("M01_B0", [], ["C04_Vault"]).is_valid
    assert validate_configuration("M01_B0", [], ["C04_Vault", "C08_EquityEMAOverlay"]).is_valid
    assert validate_configuration("M01_B0", [], ["C06_CPPDDThrottled", "C10_DailyRiskCapOverlay"]).is_valid

    # Verify mathematically that adding C08/C10 risk_overlay NEVER multiplies or increases stake
    state_drawdown = CompoundingState(
        equity_usd=90.0,
        peak_equity_usd=100.0,
        active_equity_usd=90.0,
        ema_equity_usd=100.0,
        day_loss_usd=8.0,
        model_prob=0.92,
        entry_price=0.89,
    )
    base_c2 = compose_compounding_stake(["C02_Smooth10"], state_drawdown)
    paired_c2_c8 = compose_compounding_stake(["C02_Smooth10", "C08_EquityEMAOverlay"], state_drawdown)
    paired_c2_c10 = compose_compounding_stake(["C02_Smooth10", "C10_DailyRiskCapOverlay"], state_drawdown)

    assert base_c2 == 9.00
    assert 1.00 <= paired_c2_c8 < base_c2  # Downscaled smoothly when equity < EMA_20
    assert paired_c2_c10 == 4.00  # Remaining daily cap = max($2, 0.12*100) - $8 = $4.00 < $9.00

    # Verify C09 Fixed Ratio step scaling on small $20 capital
    s_start = CompoundingState(equity_usd=20.0, peak_equity_usd=20.0, net_profit_usd=0.0)
    s_up4 = CompoundingState(equity_usd=24.0, peak_equity_usd=24.0, net_profit_usd=4.0)
    assert compose_compounding_stake(["C09_FixedRatioDelta"], s_start) == 1.00
    assert compose_compounding_stake(["C09_FixedRatioDelta"], s_up4) == 2.00

    with pytest.raises(ValueError):
        compose_compounding_stake(["C02_Smooth10", "C05_VolAdapt"], state_drawdown)
