"""
Dynamic Trade-Sizing Engine for 5-minute Reversal Strategy (Roadmap Phase 3).
Derives exact whole-dollar order budgets from Active Capital:
- Initial budget = round_half_up(Active / 11)
- Reversal budget = round_half_up((Active * 10) / 11)
Validates execution safety: free active funds, open collateral, fees, and minimum order bounds.
Protected capital is strictly isolated and can never fund orders.
"""
from __future__ import annotations

import decimal
import logging
import math
from dataclasses import dataclass
from typing import Optional, Tuple

log = logging.getLogger("polybot.capital.sizing")


def round_half_up_to_whole_dollar(val: float | decimal.Decimal) -> int:
    """
    Deterministic decimal rounding:
    Rounds to nearest whole dollar; exact half-dollar ties (.50) round upward.
    """
    if isinstance(val, (int, float)):
        # Convert float to string first to avoid binary float precision quirks
        d = decimal.Decimal(str(round(val, 6)))
    else:
        d = val
    return int(d.quantize(decimal.Decimal("1"), rounding=decimal.ROUND_HALF_UP))


@dataclass
class BudgetValidationResult:
    allowed: bool
    approved_budget_usd: float
    calculated_budget_usd: float
    free_active_usd: float
    fee_estimate_usd: float
    reason: str


class DynamicTradeBudgetCalculator:
    """
    Calculates and validates dynamic order budgets from active capital.
    Strictly isolates protected capital.
    """

    def __init__(
        self,
        min_order_usd: float = 1.0,
        taker_fee_rate: float = 0.001,
        sizing_mode: str = "canonical",
        enable_high_equity_transition: bool = False,
        century_active_threshold_usd: float = 50.0,
        max_initial_stake_usd: float = 20.0,
        max_reversal_stake_usd: float = 75.0,
        high_equity_reversal_multiplier: float = 4.0,
        high_equity_initial_ratio: float = 0.08,
    ):
        self.min_order_usd = min_order_usd
        self.taker_fee_rate = taker_fee_rate
        self.sizing_mode = sizing_mode
        self.enable_high_equity_transition = (
            enable_high_equity_transition or sizing_mode in ("dynamic", "high_equity")
        )
        self.century_active_threshold_usd = century_active_threshold_usd
        self.max_initial_stake_usd = max_initial_stake_usd
        self.max_reversal_stake_usd = max_reversal_stake_usd
        self.high_equity_reversal_multiplier = high_equity_reversal_multiplier
        self.high_equity_initial_ratio = high_equity_initial_ratio

    def calculate_initial_budget(self, active_capital_usd: float) -> int:
        """Derives whole-dollar Initial order budget."""
        if active_capital_usd <= 0:
            return 0
        if self.sizing_mode == "tiered":
            if active_capital_usd < 15.0:
                return 2  # Boosted early compounding on $11 balance
            elif active_capital_usd < 25.0:
                return 3
            elif active_capital_usd < 35.0:
                return 4
            elif active_capital_usd < 50.0:
                return 5
            else:
                return min(8, max(1, int(round(active_capital_usd * 0.15))))
        elif self.enable_high_equity_transition and active_capital_usd > self.century_active_threshold_usd:
            raw = active_capital_usd * self.high_equity_initial_ratio
            rounded = round_half_up_to_whole_dollar(raw)
            return max(1, min(int(self.max_initial_stake_usd), rounded))
        elif self.sizing_mode == "dynamic":
            raw = active_capital_usd / 11.0
            return max(1, round_half_up_to_whole_dollar(raw)) if active_capital_usd >= self.min_order_usd else round_half_up_to_whole_dollar(raw)
        else:
            raw = active_capital_usd / 11.0
            return round_half_up_to_whole_dollar(raw)

    def calculate_reversal_budget(self, active_capital_usd: float, max_balance_pct: float = 0.80) -> int:
        """Derives whole-dollar Reversal order budget."""
        if active_capital_usd <= 0:
            return 0
        if self.sizing_mode == "tiered":
            init_b = self.calculate_initial_budget(active_capital_usd)
            cap = int(math.floor(active_capital_usd * max_balance_pct))
            return max(int(round(init_b * 1.5)), min(25, cap))
        elif self.enable_high_equity_transition and active_capital_usd > self.century_active_threshold_usd:
            init_b = self.calculate_initial_budget(active_capital_usd)
            raw = init_b * self.high_equity_reversal_multiplier
            rounded = round_half_up_to_whole_dollar(raw)
            balance_cap = int(math.floor(active_capital_usd * max_balance_pct))
            effective_cap = min(int(self.max_reversal_stake_usd), balance_cap)
            return max(init_b, min(effective_cap, rounded))
        elif self.sizing_mode == "dynamic":
            raw = (active_capital_usd * 10.0) / 11.0
            return max(1, round_half_up_to_whole_dollar(raw)) if active_capital_usd >= self.min_order_usd else round_half_up_to_whole_dollar(raw)
        else:
            raw = (active_capital_usd * 10.0) / 11.0
            return round_half_up_to_whole_dollar(raw)

    def get_budgets(self, active_capital_usd: float) -> Tuple[int, int]:
        """Returns (initial_budget, reversal_budget) in whole dollars."""
        if active_capital_usd < 0:
            raise ValueError(f"Active capital cannot be negative: ${active_capital_usd:.2f}")
        return (
            self.calculate_initial_budget(active_capital_usd),
            self.calculate_reversal_budget(active_capital_usd),
        )

    def get_executable_reversal_budget(
        self,
        active_capital_usd: float,
        open_exposure_usd: float = 0.0,
    ) -> int:
        """
        Derives executable whole-dollar reversal budget fitting within free active funds.
        Prevents budget collisions when initial order is open and fees apply.
        """
        if active_capital_usd <= 0:
            return 0
        canonical_rev = self.calculate_reversal_budget(active_capital_usd)
        free_active = max(0.0, active_capital_usd - open_exposure_usd)
        max_affordable = math.floor(free_active + 1e-4)
        return int(max(0, min(canonical_rev, max_affordable)))

    def validate_order_budget(
        self,
        signal_type: str,
        active_capital_usd: float,
        open_exposure_usd: float = 0.0,
        override_budget_usd: Optional[float] = None,
        allow_adaptive_clamping: bool = False,
    ) -> BudgetValidationResult:
        """
        Validates whether a proposed order can be safely funded by active capital.
        - Computes free active funds after subtracting open exposure.
        - Validates against minimum order size and fee requirements.
        - Supports adaptive whole-dollar clamping to prevent order rejections when
          available funds are slightly below the canonical budget (e.g. due to fees or rounding).
        - Ensures protected capital is completely untouched.
        """
        if active_capital_usd < 0:
            raise ValueError(f"Active capital cannot be negative: ${active_capital_usd:.2f}")

        # 1. Determine free active capital (cannot spend collateral committed to open positions)
        free_active = max(0.0, round(active_capital_usd - open_exposure_usd, 4))

        # 2. Derive budget based on signal type
        sig_upper = signal_type.upper()
        preserve_cents = sig_upper in ("REVERSAL_1", "REVERSAL_2") or self.sizing_mode != "canonical"
        if override_budget_usd is not None and override_budget_usd > 0:
            if preserve_cents:
                calc_budget = round(float(override_budget_usd), 2)
            else:
                calc_budget = float(round_half_up_to_whole_dollar(override_budget_usd))
        elif sig_upper == "INITIAL":
            calc_budget = float(self.calculate_initial_budget(active_capital_usd))
        elif sig_upper in ("REVERSAL", "REVERSAL_1", "REVERSAL_2"):
            calc_budget = float(self.calculate_reversal_budget(active_capital_usd))
        else:
            return BudgetValidationResult(
                allowed=False,
                approved_budget_usd=0.0,
                calculated_budget_usd=0.0,
                free_active_usd=free_active,
                fee_estimate_usd=0.0,
                reason=f"Unknown signal type: '{signal_type}'. Must be 'INITIAL', 'REVERSAL', 'REVERSAL_1', or 'REVERSAL_2'.",
            )

        fee_est = round(calc_budget * self.taker_fee_rate, 4)
        total_required = round(calc_budget + fee_est, 4)

        # 3. Check active capital availability
        if active_capital_usd <= 0.0:
            return BudgetValidationResult(
                allowed=False,
                approved_budget_usd=0.0,
                calculated_budget_usd=calc_budget,
                free_active_usd=free_active,
                fee_estimate_usd=fee_est,
                reason="Active capital is zero or depleted. Order blocked.",
            )

        # 4. Check minimum order constraint
        if calc_budget < self.min_order_usd:
            return BudgetValidationResult(
                allowed=False,
                approved_budget_usd=0.0,
                calculated_budget_usd=calc_budget,
                free_active_usd=free_active,
                fee_estimate_usd=fee_est,
                reason=f"Calculated budget ${calc_budget:.2f} is below minimum allowed order ${self.min_order_usd:.2f}.",
            )

        # 5. Check free active funds sufficiency
        if total_required > free_active + 1e-4:
            # If adaptive clamping is enabled, attempt to downsize budget to available free funds
            if allow_adaptive_clamping:
                if preserve_cents:
                    max_affordable = math.floor(((free_active + 1e-4) / (1.0 + self.taker_fee_rate)) * 100) / 100.0
                else:
                    max_affordable = float(math.floor((free_active + 1e-4) / (1.0 + self.taker_fee_rate)))
                if max_affordable >= self.min_order_usd:
                    approved_budget = float(max_affordable)
                    clamped_fee = round(approved_budget * self.taker_fee_rate, 4)
                    log.info(
                        "[BUDGET_ADAPTED] %s order budget clamped to affordable free active funds: "
                        "approved=$%.2f (calc=$%.2f, fee=$%.3f, free_active=$%.2f)",
                        signal_type, approved_budget, calc_budget, clamped_fee, free_active,
                    )
                    return BudgetValidationResult(
                        allowed=True,
                        approved_budget_usd=approved_budget,
                        calculated_budget_usd=calc_budget,
                        free_active_usd=free_active,
                        fee_estimate_usd=clamped_fee,
                        reason=(
                            f"Clamped to available free active balance: ${approved_budget:.2f} "
                            f"(originally ${calc_budget:.2f})."
                        ),
                    )

            return BudgetValidationResult(
                allowed=False,
                approved_budget_usd=0.0,
                calculated_budget_usd=calc_budget,
                free_active_usd=free_active,
                fee_estimate_usd=fee_est,
                reason=(
                    f"Insufficient free active funds: ${free_active:.2f} free < "
                    f"${total_required:.2f} required (${calc_budget:.2f} + ${fee_est:.3f} fee). "
                    f"Open exposure: ${open_exposure_usd:.2f}."
                ),
            )

        log.debug(
            "Budget validated for %s: approved=$%.2f (calc=$%.2f, fee=$%.3f, free=$%.2f)",
            signal_type, calc_budget, calc_budget, fee_est, free_active
        )
        return BudgetValidationResult(
            allowed=True,
            approved_budget_usd=calc_budget,
            calculated_budget_usd=calc_budget,
            free_active_usd=free_active,
            fee_estimate_usd=fee_est,
            reason="OK",
        )
