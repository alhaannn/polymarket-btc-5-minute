"""
Core Capital Management & Compounding Engine.
Implements canonical allocation rules:
- $11 starting capital
- 1:10 initial vs reversal sizing ratio
- $44 milestone 50/50 split
- Post-milestone 50/50 profit compounding / active-only loss deduction
- Option B next-day 50% protected reserve activation
- Strict invariant validation and exact-once idempotency
"""
from __future__ import annotations

import datetime
import decimal
import logging
import math
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from polybot.capital.ledger import CapitalLedger
from polybot.capital.models import CapitalState, CapitalTransaction, TransactionType
from polybot.tz import ist_today_str, ist_time_str

log = logging.getLogger("polybot.capital.manager")


def round_half_up_to_whole_dollar(val: float | decimal.Decimal) -> int:
    """Deterministic rounding: exact half-dollar ties round upward."""
    d = decimal.Decimal(str(val))
    return int(d.quantize(decimal.Decimal("1"), rounding=decimal.ROUND_HALF_UP))


def normalize_risk_overlay(raw: Optional[str]) -> str:
    """Normalize opt-in C08/C10 risk overlay identifier safely."""
    val = (raw or "none").strip().lower()
    if val in ("c10", "c10_daily_cap", "c10_dailyriskcapoverlay", "daily_risk_cap"):
        return "c10_daily_cap"
    if val in ("c08", "c08_equity_ema", "c08_equityemaoverlay", "equity_ema"):
        return "c08_equity_ema"
    return "none"


class CapitalManager:
    """Authoritative capital management engine governing equity, reserves, and sizing."""

    def __init__(
        self,
        ledger: Optional[CapitalLedger] = None,
        db_path: Path | str = Path("data/paper_ledger.db"),
        starting_equity_usd: float = 11.0,
        sizing_mode: Optional[str] = None,
        enable_high_equity_transition: Optional[bool] = None,
        century_active_threshold_usd: Optional[float] = None,
        max_initial_stake_usd: Optional[float] = None,
        max_reversal_stake_usd: Optional[float] = None,
        high_equity_reversal_multiplier: Optional[float] = None,
        high_equity_initial_ratio: Optional[float] = None,
        disable_daily_shutdown: Optional[bool] = None,
        enable_milestone_split: Optional[bool] = None,
        vault_stake_pct: Optional[float] = None,
        vault_min_stake_usd: Optional[float] = None,
        vault_max_stake_usd: Optional[float] = None,
        vault_milestone_step_usd: Optional[float] = None,
        vault_skim_fraction: Optional[float] = None,
        risk_overlay: Optional[str] = None,
        c10_daily_loss_pct: Optional[float] = None,
        c10_min_daily_budget_usd: Optional[float] = None,
        c10_floor_small_account_usd: Optional[float] = None,
        c08_ema_trades: Optional[int] = None,
        c08_min_multiplier: Optional[float] = None,
        sprint_enabled: Optional[bool] = None,
        sprint_id: Optional[str] = None,
        sprint_active_seed_usd: Optional[float] = None,
        sprint_target_active_usd: Optional[float] = None,
        sprint_roll_fraction: Optional[float] = None,
        sprint_max_stake_usd: Optional[float] = None,
        sprint_max_bullets: Optional[int] = None,
    ):
        self.disable_daily_shutdown = (
            disable_daily_shutdown if disable_daily_shutdown is not None
            else (os.getenv("DISABLE_DAILY_SHUTDOWN", "false").lower() in ("true", "1", "yes"))
        )
        self.enable_milestone_split = (
            enable_milestone_split if enable_milestone_split is not None
            else not (os.getenv("DISABLE_MILESTONE_SPLIT", "false").lower() in ("true", "1", "yes"))
        )
        self.sizing_mode = sizing_mode or os.getenv("SIZING_MODE", "canonical")
        self.vault_stake_pct = float(
            vault_stake_pct if vault_stake_pct is not None else os.getenv("VAULT_STAKE_PCT", "0.10")
        )
        self.vault_min_stake_usd = float(
            vault_min_stake_usd if vault_min_stake_usd is not None else os.getenv("VAULT_MIN_STAKE_USD", "1.0")
        )
        self.vault_max_stake_usd = float(
            vault_max_stake_usd if vault_max_stake_usd is not None else os.getenv("VAULT_MAX_STAKE_USD", "25.0")
        )
        self.vault_milestone_step_cents = max(
            100,
            int(round(float(vault_milestone_step_usd if vault_milestone_step_usd is not None else os.getenv("VAULT_MILESTONE_STEP_USD", "5.0")) * 100)),
        )
        self.vault_skim_fraction = float(
            vault_skim_fraction if vault_skim_fraction is not None else os.getenv("VAULT_SKIM_FRACTION", "0.0875")
        )
        self.risk_overlay = normalize_risk_overlay(
            risk_overlay if risk_overlay is not None else os.getenv("RISK_OVERLAY", "none")
        )
        self.c10_daily_loss_pct = float(
            c10_daily_loss_pct if c10_daily_loss_pct is not None else os.getenv("C10_DAILY_LOSS_PCT", "0.12")
        )
        self.c10_min_daily_budget_usd = float(
            c10_min_daily_budget_usd if c10_min_daily_budget_usd is not None else os.getenv("C10_MIN_DAILY_BUDGET_USD", "2.00")
        )
        self.c10_floor_small_account_usd = float(
            c10_floor_small_account_usd
            if c10_floor_small_account_usd is not None
            else os.getenv("C10_FLOOR_SMALL_ACCOUNT_USD", "0.0")
        )
        self.c08_ema_trades = max(
            1,
            int(c08_ema_trades if c08_ema_trades is not None else os.getenv("C08_EMA_TRADES", "20")),
        )
        self.c08_min_multiplier = float(
            c08_min_multiplier if c08_min_multiplier is not None else os.getenv("C08_MIN_MULTIPLIER", "0.50")
        )
        self.sprint_enabled = bool(
            sprint_enabled if sprint_enabled is not None
            else (os.getenv("SPRINT_ENABLED", "false").lower() in ("true", "1", "yes"))
        )
        self.sprint_id = str(sprint_id if sprint_id is not None else os.getenv("SPRINT_ID", "sprint_10_to_20")).strip() or "sprint_10_to_20"
        self.sprint_active_seed_usd = float(
            sprint_active_seed_usd if sprint_active_seed_usd is not None else os.getenv("SPRINT_ACTIVE_SEED_USD", "10.0")
        )
        self.sprint_target_active_usd = float(
            sprint_target_active_usd if sprint_target_active_usd is not None else os.getenv("SPRINT_TARGET_ACTIVE_USD", "20.0")
        )
        self.sprint_roll_fraction = max(
            0.10,
            min(0.999, float(sprint_roll_fraction if sprint_roll_fraction is not None else os.getenv("SPRINT_ROLL_FRACTION", "0.985"))),
        )
        self.sprint_max_stake_usd = float(
            sprint_max_stake_usd if sprint_max_stake_usd is not None else os.getenv("SPRINT_MAX_STAKE_USD", "20.50")
        )
        self.sprint_max_bullets = max(
            1,
            int(sprint_max_bullets if sprint_max_bullets is not None else os.getenv("SPRINT_MAX_BULLETS", "2")),
        )
        self.enable_high_equity_transition = (
            enable_high_equity_transition if enable_high_equity_transition is not None
            else (self.sizing_mode in ("dynamic", "high_equity"))
        )
        self.century_active_threshold_usd = century_active_threshold_usd
        self.max_initial_stake_usd = max_initial_stake_usd
        self.max_reversal_stake_usd = max_reversal_stake_usd
        self.high_equity_reversal_multiplier = high_equity_reversal_multiplier
        self.high_equity_initial_ratio = high_equity_initial_ratio
        self.ledger = ledger or CapitalLedger(db_path)
        self.state = self.ledger.get_state()
        if self.state is None:
            self._initialize_starting_capital(starting_equity_usd)
        else:
            if self.sizing_mode == "vault_10" and self.state.vault_next_milestone_cents <= 0:
                base_c = int(round(starting_equity_usd * 100))
                self.state.vault_baseline_cents = base_c
                self.state.vault_next_milestone_cents = max(self.state.active_capital_cents, base_c) + self.vault_milestone_step_cents
                self.ledger.save_state(self.state)
            self.verify_invariants()

    def reset(self, starting_equity_usd: float = 11.0) -> None:
        """Resets the ledger and state cleanly to fresh starting equity."""
        from polybot.tz import ist_today_str
        self.ledger.reset_ledger(starting_equity_usd=starting_equity_usd, trading_day=ist_today_str())
        self.state = self.ledger.get_state()
        if self.state is not None and self.sizing_mode == "vault_10":
            cents = int(round(starting_equity_usd * 100))
            self.state.vault_baseline_cents = cents
            self.state.vault_next_milestone_cents = cents + self.vault_milestone_step_cents
            self.ledger.save_state(self.state)
        log.info("[CAPITAL_RESET] CapitalManager state reset to $%.2f starting equity", starting_equity_usd)

    def reset_equity_preserve_history(self, starting_equity_usd: float = 20.0) -> CapitalState:
        """
        Resets spendable total/active equity to starting_equity_usd without deleting
        historical paper_trades or capital_transactions rows, and clears lockouts.
        """
        from polybot.tz import ist_today_str
        now_ts = time.time()
        today = ist_today_str(now_ts)
        new_cents = max(0, int(round(starting_equity_usd * 100)))

        active_before = self.state.active_capital_cents
        prot_before = self.state.protected_capital_cents
        tot_before = self.state.total_equity_cents

        self.state.total_equity_cents = new_cents
        self.state.active_capital_cents = new_cents
        self.state.protected_capital_cents = 0
        self.state.active_shortfall_cents = 0
        self.state.milestone_44_activated = False
        self.state.daily_shutdown_status = False
        self.state.daily_shutdown_reason = ""
        self.state.daily_shutdown_trading_day = ""
        self.state.daily_failed_initial_count = 0
        self.state.daily_failed_reversal_count = 0
        self.state.daily_failure_trading_day = today
        self.state.next_day_activation_eligible = False
        self.state.shutdown_until_ts = None
        self.state.reconciliation_blocked = False
        self.state.last_reconciliation_diff_cents = 0
        self.state.last_reconciliation_status = "OK"
        self.state.vault_baseline_cents = new_cents
        self.state.vault_next_milestone_cents = new_cents + self.vault_milestone_step_cents

        tx = CapitalTransaction(
            tx_id=f"tx-eqrst-{int(now_ts * 1000)}-{uuid.uuid4().hex[:4]}",
            event_type=TransactionType.RECONCILIATION_ADJUSTMENT,
            amount_cents=new_cents - tot_before,
            active_before_cents=active_before,
            active_after_cents=new_cents,
            protected_before_cents=prot_before,
            protected_after_cents=0,
            total_before_cents=tot_before,
            total_after_cents=new_cents,
            fee_cents=0,
            trading_day=today,
            reason=f"Non-destructive equity reset to ${starting_equity_usd:.2f} (history preserved)",
            idempotency_key=f"equity-reset-{int(now_ts * 1000)}-{uuid.uuid4().hex[:4]}",
        )
        self.verify_invariants()
        self.ledger.save_state_and_transaction(self.state, tx)
        log.info(
            "[EQUITY_RESET_KEEP_HISTORY] Equity reset $%.2f -> $%.2f (Active=$%.2f, Prot=$0.00, history intact)",
            tot_before / 100.0, self.state.total_equity, self.state.active_capital,
        )
        return self.state

    def ensure_equity_milestone_anchor(
        self,
        target_usd: float,
        current_ts: Optional[float] = None,
    ) -> Optional[Tuple[float, float]]:
        """
        Once total_equity reaches `target_usd`, writes a one-time non-destructive baseline
        transaction so Performance Ledger, C08 EMA, and ROI% measure cleanly from `target_usd`.
        Returns `(anchor_ts, target_usd)` when newly activated, else None.
        """
        if target_usd is None or float(target_usd) <= 0.0:
            return None
        target_cents = int(round(float(target_usd) * 100))
        if self.state.total_equity_cents < target_cents:
            return None

        idem_key = f"equity-reset-anchor-{target_cents}"
        if hasattr(self.ledger, "has_transaction_idempotency_key") and self.ledger.has_transaction_idempotency_key(idem_key):
            return None

        from polybot.tz import ist_today_str
        now_ts = float(current_ts) if current_ts is not None else time.time()
        today = ist_today_str(now_ts)
        tot_cents = self.state.total_equity_cents
        act_cents = self.state.active_capital_cents
        prot_cents = self.state.protected_capital_cents
        self.state.vault_baseline_cents = tot_cents
        self.state.vault_next_milestone_cents = tot_cents + self.vault_milestone_step_cents

        tx = CapitalTransaction(
            tx_id=f"tx-anchor-{int(now_ts * 1000)}-{uuid.uuid4().hex[:4]}",
            event_type=TransactionType.RECONCILIATION_ADJUSTMENT,
            amount_cents=0,
            active_before_cents=act_cents,
            active_after_cents=act_cents,
            protected_before_cents=prot_cents,
            protected_after_cents=prot_cents,
            total_before_cents=tot_cents,
            total_after_cents=tot_cents,
            fee_cents=0,
            trading_day=today,
            reason=(
                f"Auto-anchored stats baseline at ${target_usd:.2f} target "
                f"(crossed @ ${self.state.total_equity:.2f})"
            ),
            idempotency_key=idem_key,
        )
        self.verify_invariants()
        self.ledger.save_state_and_transaction(self.state, tx)
        anchor_ts = self.ledger.get_latest_equity_reset_ts() or now_ts
        log.info(
            "[EQUITY_ANCHOR_ACTIVATED] Baseline anchored at $%.2f (wallet=$%.2f, ts=%.3f)",
            float(target_usd), self.state.total_equity, anchor_ts,
        )
        return float(anchor_ts), round(float(target_usd), 2)

    def sync_live_wallet_balance(self, live_balance_usd: float, auto_rebalance: bool = True) -> bool:
        """
        Synchronizes CapitalManager state with the real-time live wallet balance from Polymarket CLOB.
        Dynamically scales active capital and total equity to reflect external deposits/withdrawals.
        If auto_rebalance is True (default) and balance >= $44.00, rebalances 50/50 into Active and Protected Vault.
        If balance < $44.00, 100% is assigned to Active capital ($0 Protected).
        Returns True if the balance changed.
        """
        new_total_cents = max(0, int(round(live_balance_usd * 100)))
        if self.state.total_equity_cents == new_total_cents:
            return False

        old_total = self.state.total_equity
        old_active = self.state.active_capital
        old_prot = self.state.protected_capital
        active_before = self.state.active_capital_cents
        prot_before = self.state.protected_capital_cents
        tot_before = self.state.total_equity_cents

        if auto_rebalance:
            if self.sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
                new_prot_cents = min(new_total_cents, prot_before) if (self.sizing_mode == "vault_10" or self.is_sprint_active()) else 0
                new_active_cents = new_total_cents - new_prot_cents
                if self.sizing_mode == "vault_10" and new_total_cents > 0 and (
                    tot_before == 0 or (self.state.realized_profit_cents == 0 and self.state.realized_loss_cents == 0 and prot_before == 0)
                ):
                    self.state.vault_baseline_cents = new_total_cents
                    self.state.vault_next_milestone_cents = new_total_cents + self.vault_milestone_step_cents
            elif self.enable_milestone_split and new_total_cents >= 4400:
                # 50/50 split (odd-cent allocation policy: active gets cents // 2, protected gets remainder)
                new_active_cents = new_total_cents // 2
                new_prot_cents = new_total_cents - new_active_cents
                self.state.milestone_44_activated = True
            else:
                new_active_cents = new_total_cents
                new_prot_cents = 0
                self.state.milestone_44_activated = False
        else:
            diff_cents = new_total_cents - tot_before
            new_active_cents = max(0, active_before + diff_cents)
            new_prot_cents = prot_before

        self.state.active_capital_cents = new_active_cents
        self.state.protected_capital_cents = new_prot_cents
        self.state.total_equity_cents = new_active_cents + new_prot_cents
        if new_total_cents > 0:
            self.state.active_shortfall_cents = 0
        self.state.updated_at_ts = time.time()

        now_ts = time.time()
        tx = CapitalTransaction(
            tx_id=f"tx-sync-{int(now_ts * 1000)}-{uuid.uuid4().hex[:4]}",
            event_type=TransactionType.RECONCILIATION_ADJUSTMENT,
            amount_cents=new_total_cents - tot_before,
            active_before_cents=active_before,
            active_after_cents=new_active_cents,
            protected_before_cents=prot_before,
            protected_after_cents=new_prot_cents,
            total_before_cents=tot_before,
            total_after_cents=self.state.total_equity_cents,
            fee_cents=0,
            trading_day=ist_today_str(now_ts),
            reason=(
                f"Live wallet sync & rebalance: Total ${old_total:.2f} -> ${live_balance_usd:.2f} "
                f"(Active ${self.state.active_capital:.2f}, Protected ${self.state.protected_capital:.2f})"
            ),
            idempotency_key=f"sync-{int(now_ts * 1000)}",
        )
        self.ledger.save_state_and_transaction(self.state, tx)
        self.verify_invariants()

        initial_b, rev_b = self.get_trade_budgets()
        log.info(
            "[LIVE_WALLET_SYNC] Real-time live balance updated: Total $%.2f -> $%.2f | "
            "Active: $%.2f -> $%.2f, Protected: $%.2f -> $%.2f | Budgets: Initial=$%d, Reversal=$%d",
            old_total, self.state.total_equity,
            old_active, self.state.active_capital,
            old_prot, self.state.protected_capital,
            initial_b, rev_b,
        )
        return True

    def _initialize_starting_capital(self, starting_equity_usd: float) -> None:
        """Initializes canonical starting capital ($11.00 default = 1100 cents)."""
        from polybot.tz import ist_today_str
        cents = int(round(starting_equity_usd * 100))
        today = ist_today_str()
        self.state = CapitalState(
            total_equity_cents=cents,
            active_capital_cents=cents,
            protected_capital_cents=0,
            realized_profit_cents=0,
            realized_loss_cents=0,
            active_shortfall_cents=0,
            milestone_44_activated=False,
            daily_shutdown_status=False,
            daily_shutdown_reason="",
            daily_shutdown_trading_day="",
            daily_failed_initial_count=0,
            daily_failed_reversal_count=0,
            daily_failure_trading_day=today,
            next_day_activation_eligible=False,
            vault_baseline_cents=cents,
            vault_next_milestone_cents=cents + self.vault_milestone_step_cents,
            updated_at_ts=time.time(),
        )
        tx = CapitalTransaction(
            tx_id=f"tx-init-{int(time.time() * 1000)}",
            event_type=TransactionType.INITIAL_CAPITAL,
            amount_cents=cents,
            active_before_cents=0,
            active_after_cents=cents,
            protected_before_cents=0,
            protected_after_cents=0,
            total_before_cents=0,
            total_after_cents=cents,
            fee_cents=0,
            trading_day=today,
            reason=f"Canonical starting capital initialized at ${starting_equity_usd:.2f}",
            idempotency_key="initial-capital-deposit",
        )
        self.ledger.save_state_and_transaction(self.state, tx)
        log.info("[CAPITAL_INITIALIZED] tx_id=%s Initialized starting capital: Active=$%.2f, Protected=$0.00, Total=$%.2f",
                 tx.tx_id, self.state.active_capital, self.state.total_equity)

    def check_day_rollover(
        self,
        current_trading_day: Optional[str] = None,
        current_ts: Optional[float] = None,
    ) -> None:
        """
        Evaluates day boundary and rolls over daily failure counters.
        If a 12-hour cooling shutdown has elapsed, clears the shutdown and resumes live trading.
        If a new trading day begins outside an active cooling period, counters reset to 0.
        """
        now = current_ts if current_ts is not None else time.time()
        today = current_trading_day or ist_today_str(now)

        # 1. Check if 12-hour shutdown cooldown has completed
        if self.state.daily_shutdown_status and self.state.shutdown_until_ts is not None:
            if now >= self.state.shutdown_until_ts:
                log.info(
                    "[SHUTDOWN_COOLDOWN_COMPLETE] 12-hour cooling halt elapsed at %s (until was %s). "
                    "Resuming trading for day %s.",
                    ist_time_str(now), ist_time_str(self.state.shutdown_until_ts), today,
                )
                self.state.daily_shutdown_status = False
                self.state.daily_shutdown_reason = ""
                self.state.shutdown_until_ts = None
                self.state.daily_failed_reversal_count = 0
                self.state.daily_failure_trading_day = today

        # 2. Check standard day rollover if not actively cooling down
        if self.state.daily_failure_trading_day != today and not self.state.daily_shutdown_status:
            log.info("Day rollover detected: %s -> %s. Resetting daily failure counters.",
                     self.state.daily_failure_trading_day, today)
            self.state.daily_failed_initial_count = 0
            self.state.daily_failed_reversal_count = 0
            self.state.daily_failure_trading_day = today

    def is_daily_shutdown_active(
        self,
        current_trading_day: Optional[str] = None,
        current_ts: Optional[float] = None,
    ) -> bool:
        """
        Returns True if the 12-hour reversal loss cooling halt is currently active.
        Automatically clears and resumes trading once 12 hours have passed.
        If disabled via configuration, always returns False and clears active shutdown status.
        """
        if getattr(self, "disable_daily_shutdown", False) or os.getenv("DISABLE_DAILY_SHUTDOWN", "false").lower() in ("true", "1", "yes"):
            if self.state and self.state.daily_shutdown_status:
                self.state.daily_shutdown_status = False
                self.state.daily_shutdown_reason = ""
                self.state.shutdown_until_ts = None
                self.state.daily_failed_reversal_count = 0
            return False

        self.check_day_rollover(current_trading_day, current_ts)
        now = current_ts if current_ts is not None else time.time()

        if self.state.daily_shutdown_status:
            if self.state.shutdown_until_ts is not None:
                return now < self.state.shutdown_until_ts
            today = current_trading_day or ist_today_str(now)
            return self.state.daily_shutdown_trading_day == today

        return False

    def reset_daily_shutdown(self) -> None:
        """
        Manually clears daily shutdown / 12-hour cooling halt,
        clearing shutdown flags, failure counts, and any active shortfall.
        Persists the cleared state to ledger.
        """
        self.state.daily_shutdown_status = False
        self.state.daily_shutdown_reason = ""
        self.state.shutdown_until_ts = None
        self.state.daily_failed_reversal_count = 0
        self.state.daily_failed_initial_count = 0
        self.state.active_shortfall_cents = 0
        self.state.reconciliation_blocked = False
        self.state.updated_at_ts = time.time()
        self.ledger.save_state(self.state)
        log.info("[DAILY_SHUTDOWN_RESET] Daily shutdown and cooling halt manually cleared. Trading unhalted.")

    def is_trading_blocked(self, current_trading_day: Optional[str] = None) -> Tuple[bool, str]:
        """
        Returns whether new trading is currently blocked due to:
        - Daily shutdown active
        - Reconciliation mismatch detected
        - Active shortfall present
        - Depleted active capital
        """
        if self.is_daily_shutdown_active(current_trading_day):
            return True, f"Daily shutdown active: {self.state.daily_shutdown_reason}"
        if self.state.reconciliation_blocked:
            return True, f"Reconciliation discrepancy active (diff: ${self.state.last_reconciliation_diff_cents/100:.2f})"
        if self.state.active_shortfall_cents > 0:
            return True, f"Active shortfall present: ${self.state.active_shortfall:.2f}"
        if self.state.active_capital_cents <= 0:
            return True, "Active capital is depleted ($0.00)"
        return False, ""

    def verify_invariants(self) -> Tuple[bool, List[str]]:
        """
        Validates all canonical capital invariants:
        1. Active capital >= 0
        2. Protected capital >= 0
        3. Active shortfall >= 0
        4. Total equity == Active + Protected
        5. Milestone consistency (Protected == 0 before $44 milestone)
        """
        violations = []
        if self.state.active_capital_cents < 0:
            violations.append(f"Invariant 1 violated: Active capital is negative ({self.state.active_capital_cents}c)")
        if self.state.protected_capital_cents < 0:
            violations.append(f"Invariant 2 violated: Protected capital is negative ({self.state.protected_capital_cents}c)")
        if self.state.active_shortfall_cents < 0:
            violations.append(f"Invariant 3 violated: Active shortfall is negative ({self.state.active_shortfall_cents}c)")
        if self.state.total_equity_cents != (self.state.active_capital_cents + self.state.protected_capital_cents):
            violations.append(
                f"Invariant 4 violated: Total equity ({self.state.total_equity_cents}c) != "
                f"Active ({self.state.active_capital_cents}c) + Protected ({self.state.protected_capital_cents}c)"
            )
        if self.sizing_mode not in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk") and not self.state.milestone_44_activated and self.state.protected_capital_cents > 0:
            violations.append("Protected capital > 0 before $44 milestone activation")

        if violations:
            log.error("CAPITAL INVARIANT VIOLATION: %s", violations)
            raise ValueError(f"Capital invariant violated: {violations}")

        return True, violations

    def get_vault_stake_usd(self, active_capital_usd: Optional[float] = None) -> float:
        """
        C4_Vault / C2_Smooth10 Sizing:
        stake = min(active, vault_max_stake_usd ($25), max(vault_min_stake_usd ($1), round(active * 0.10, 2))).
        Returns 0.0 if active < vault_min_stake_usd.
        """
        active = self.state.active_capital if active_capital_usd is None else float(active_capital_usd)
        if active + 1e-9 < self.vault_min_stake_usd:
            return 0.0
        raw = round(active * self.vault_stake_pct, 2)
        return round(min(active, self.vault_max_stake_usd, max(self.vault_min_stake_usd, raw)), 2)

    def get_vol_adapt_stake_usd(
        self,
        vol_regime: str = "low",
        active_capital_usd: Optional[float] = None,
    ) -> float:
        """
        C5_VolAdapt Sizing:
        Scales trade fraction by live EWMA volatility regime: 12% low, 9% medium, 5% high.
        """
        active = self.state.active_capital if active_capital_usd is None else float(active_capital_usd)
        if active + 1e-9 < self.vault_min_stake_usd:
            return 0.0
        vr = (vol_regime or "low").lower()
        pct = 0.12 if vr == "low" else (0.09 if vr == "medium" else 0.05)
        raw = round(active * pct, 2)
        return round(min(active, self.vault_max_stake_usd, max(self.vault_min_stake_usd, raw)), 2)

    def get_regime_kelly_stake_usd(
        self,
        er_120s: float = 1.0,
        vol_ratio: float = 1.0,
        model_prob: float = 0.95,
        entry_price: float = 0.90,
        active_capital_usd: Optional[float] = None,
    ) -> float:
        """
        C11_RegimeFilteredKelly Sizing ($10.00 Seed / $1.00 Sub-$10 Floor):
        - If active < $1.00: $0.00
        - If active < $10.00: $1.00 base floor
        - Otherwise: quarter-Kelly capped at 15%, scaled by Kaufman ER_120s and inverse vol_ratio.
        """
        active = self.state.active_capital if active_capital_usd is None else float(active_capital_usd)
        if active + 1e-9 < self.vault_min_stake_usd:
            return 0.0
        if active < 10.0:
            return float(self.vault_min_stake_usd)

        from polybot.execution.fees import POLYMARKET_5M_CRYPTO_FEE_COEFF
        px = max(0.01, min(0.99, float(entry_price)))
        fee_rate = POLYMARKET_5M_CRYPTO_FEE_COEFF * (1.0 - px)
        c_eff = max(0.01, min(0.99, px * (1.0 + fee_rate)))
        b = (1.0 - c_eff) / c_eff
        p = max(0.0, min(1.0, float(model_prob)))
        full_kelly = max(0.0, (p * (b + 1.0) - 1.0) / b) if b > 0 else 0.0
        kelly_frac = min(0.25 * full_kelly, 0.15)
        er_val = max(0.0, min(1.0, float(er_120s)))
        er_scale = max(0.35, min(1.25, 0.35 + 0.90 * er_val))
        vol_scale = max(0.50, min(1.50, 1.0 / max(float(vol_ratio), 0.50)))
        eff_frac = min(0.15, kelly_frac * er_scale * vol_scale)
        raw = round(eff_frac * active, 2)
        return round(min(active, self.vault_max_stake_usd, max(self.vault_min_stake_usd, raw)), 2)

    def get_inverse_risk_stake_usd(
        self,
        model_prob: float = 0.95,
        active_capital_usd: Optional[float] = None,
    ) -> float:
        """
        C07_InverseRiskBudget Sizing:
        Sizes stake inversely to tail loss probability: raw = (0.01 * active) / max(0.04, 1 - p),
        capped at min(vault_max_stake_usd ($25), max($1, 0.15 * active)) with $1.00 floor.
        """
        active = self.state.active_capital if active_capital_usd is None else float(active_capital_usd)
        if active + 1e-9 < self.vault_min_stake_usd:
            return 0.0
        p = max(0.0, min(0.99, float(model_prob)))
        loss_prob = max(0.04, 1.0 - p)
        raw = round((0.01 * active) / loss_prob, 2)
        cap = min(self.vault_max_stake_usd, max(self.vault_min_stake_usd, 0.15 * active))
        return round(min(active, cap, max(self.vault_min_stake_usd, raw)), 2)

    def get_c10_daily_remaining_budget_usd(self, current_ts: Optional[float] = None) -> float:
        """Compute remaining UTC daily loss budget for C10_DailyRiskCapOverlay."""
        return float(self.get_c10_status(current_ts=current_ts)["remaining_budget_usd"])

    def get_c10_status(self, current_ts: Optional[float] = None) -> Dict[str, Any]:
        """Return structured UTC C10 daily risk cap status for dashboard/Telegram telemetry."""
        now = time.time() if current_ts is None else float(current_ts)
        utc_mid = datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        ).timestamp()
        reset_ts = self.ledger.get_latest_equity_reset_ts() or 0.0
        since_ts = max(utc_mid, reset_ts)
        day_pnl_usd = self.ledger.get_net_pnl_cents_since(since_ts) / 100.0
        day_loss_usd = max(0.0, -day_pnl_usd)

        baseline, series = self.ledger.get_settled_equity_series_after_reset(limit=250)
        peak_eq = max([self.state.total_equity] + ([baseline] if baseline is not None else []) + series)
        daily_budget = max(self.c10_min_daily_budget_usd, self.c10_daily_loss_pct * peak_eq)
        rem_budget = round(max(0.0, daily_budget - day_loss_usd), 4)
        floor_active = (
            self.c10_floor_small_account_usd > 0.0
            and self.state.total_equity < self.c10_floor_small_account_usd
            and self.state.active_capital + 1e-9 >= self.vault_min_stake_usd
        )
        daily_paused = (
            self.risk_overlay == "c10_daily_cap"
            and (rem_budget + 1e-9 < self.vault_min_stake_usd)
            and not floor_active
        )
        return {
            "active": self.risk_overlay == "c10_daily_cap",
            "daily_loss_pct": self.c10_daily_loss_pct,
            "min_daily_budget_usd": self.c10_min_daily_budget_usd,
            "daily_budget_usd": round(daily_budget, 2),
            "day_loss_usd": round(day_loss_usd, 2),
            "remaining_budget_usd": round(rem_budget, 2),
            "daily_paused": daily_paused,
            "small_account_floor_active": floor_active,
        }

    def get_c08_ema_equity_usd(self) -> float:
        """Compute 20-trade EMA total equity curve after the latest reset for C08_EquityEMAOverlay."""
        baseline, series = self.ledger.get_settled_equity_series_after_reset(limit=250)
        ema = baseline if baseline is not None else self.state.total_equity
        alpha = 2.0 / (self.c08_ema_trades + 1.0)
        for eq_pt in series:
            ema = alpha * eq_pt + (1.0 - alpha) * ema
        return float(ema)

    def apply_risk_overlay_to_stake(
        self,
        base_stake_usd: float,
        current_ts: Optional[float] = None,
    ) -> float:
        """
        Apply non-expansive C10_DailyRiskCapOverlay or C08_EquityEMAOverlay to `base_stake_usd`.
        Returns <= base_stake_usd cleanly; returns 0.0 if C10 remaining daily budget < min stake.
        """
        if base_stake_usd < self.vault_min_stake_usd:
            return 0.0
        if self.risk_overlay == "none":
            return round(base_stake_usd, 2)

        if self.risk_overlay == "c10_daily_cap":
            rem_budget = self.get_c10_daily_remaining_budget_usd(current_ts=current_ts)
            if rem_budget + 1e-9 < self.vault_min_stake_usd:
                if (
                    self.c10_floor_small_account_usd > 0.0
                    and self.state.total_equity < self.c10_floor_small_account_usd
                    and self.state.active_capital + 1e-9 >= self.vault_min_stake_usd
                ):
                    return round(min(base_stake_usd, self.vault_min_stake_usd), 2)
                return 0.0
            return round(max(self.vault_min_stake_usd, min(base_stake_usd, rem_budget)), 2)

        if self.risk_overlay == "c08_equity_ema":
            ema_eq = self.get_c08_ema_equity_usd()
            cur_eq = self.state.total_equity
            if cur_eq >= ema_eq or ema_eq <= 0.0:
                mult = 1.0
            else:
                ratio = cur_eq / ema_eq
                mult = max(self.c08_min_multiplier, min(1.0, 0.50 + 0.50 * (ratio - 0.85) / 0.15))
            return round(max(self.vault_min_stake_usd, min(base_stake_usd, base_stake_usd * mult)), 2)

        return round(base_stake_usd, 2)

    def _sprint_keys(self, sprint_id: Optional[str] = None) -> Tuple[str, str, str, str]:
        sid = str(sprint_id or self.sprint_id or "sprint_10_to_20")
        return (
            f"sprint-bullet1-{sid}",
            f"sprint-bullet2-{sid}",
            f"sprint-complete-{sid}",
            f"sprint-exhausted-{sid}",
        )

    def get_sprint_status(self, sprint_id: Optional[str] = None) -> Dict[str, Any]:
        """Return persistent lifecycle status for the 2-bullet compounding sprint."""
        b1_k, b2_k, done_k, exh_k = self._sprint_keys(sprint_id)
        has_key = getattr(self.ledger, "has_transaction_idempotency_key", lambda _k: False)
        has_b1 = bool(has_key(b1_k))
        has_b2 = bool(has_key(b2_k))
        completed = bool(has_key(done_k))
        exhausted = bool(has_key(exh_k))
        active = bool(self.sprint_enabled and has_b1 and not completed and not exhausted)
        bullet = 2 if has_b2 else (1 if has_b1 else 0)
        return {
            "enabled": bool(self.sprint_enabled),
            "sprint_id": str(sprint_id or self.sprint_id),
            "active": active,
            "bullet": bullet,
            "max_bullets": int(self.sprint_max_bullets),
            "completed": completed,
            "exhausted": exhausted,
            "active_seed_usd": float(self.sprint_active_seed_usd),
            "target_active_usd": float(self.sprint_target_active_usd),
            "roll_fraction": float(self.sprint_roll_fraction),
        }

    def is_sprint_active(self, sprint_id: Optional[str] = None) -> bool:
        """True only while Sprint is enabled, started, and neither completed nor exhausted."""
        if not self.sprint_enabled:
            return False
        return bool(self.get_sprint_status(sprint_id=sprint_id)["active"])

    def ensure_sprint_initialized(self, current_ts: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """
        Split total equity cleanly into Bullet 1 (`Active = $10.00`, `Protected = remainder`) once
        per `sprint_id`. Safe across restarts and skips if already completed or exhausted.
        """
        if not self.sprint_enabled:
            return None
        b1_k, _b2_k, done_k, exh_k = self._sprint_keys()
        if (
            self.ledger.has_transaction_idempotency_key(b1_k)
            or self.ledger.has_transaction_idempotency_key(done_k)
            or self.ledger.has_transaction_idempotency_key(exh_k)
        ):
            return None

        min_cents = max(100, int(round(self.vault_min_stake_usd * 100)))
        if self.state.total_equity_cents < min_cents:
            return None

        from polybot.tz import ist_today_str
        now_ts = float(current_ts) if current_ts is not None else time.time()
        seed_cents = min(self.state.total_equity_cents, max(min_cents, int(round(self.sprint_active_seed_usd * 100))))
        prot_cents = self.state.total_equity_cents - seed_cents

        active_before = self.state.active_capital_cents
        prot_before = self.state.protected_capital_cents
        tot_before = self.state.total_equity_cents

        self.state.active_capital_cents = seed_cents
        self.state.protected_capital_cents = prot_cents
        self.state.active_shortfall_cents = 0
        self.state.updated_at_ts = now_ts

        tx = CapitalTransaction(
            tx_id=f"tx-spr1-{int(now_ts * 1000)}-{uuid.uuid4().hex[:4]}",
            event_type=TransactionType.RECONCILIATION_ADJUSTMENT,
            amount_cents=0,
            active_before_cents=active_before,
            active_after_cents=seed_cents,
            protected_before_cents=prot_before,
            protected_after_cents=prot_cents,
            total_before_cents=tot_before,
            total_after_cents=self.state.total_equity_cents,
            fee_cents=0,
            trading_day=ist_today_str(now_ts),
            reason=(
                f"Sprint {self.sprint_id} Bullet 1 started: Active=${seed_cents / 100:.2f} -> "
                f"Target ${self.sprint_target_active_usd:.2f} (Protected=${prot_cents / 100:.2f})"
            ),
            idempotency_key=b1_k,
        )
        self.verify_invariants()
        self.ledger.save_state_and_transaction(self.state, tx)
        log.info(
            "[SPRINT_BULLET_1_STARTED] id=%s Active=$%.2f Protected=$%.2f Target=$%.2f",
            self.sprint_id, self.state.active_capital, self.state.protected_capital, self.sprint_target_active_usd,
        )
        return {
            "event": "bullet1_started",
            "bullet": 1,
            "active_usd": self.state.active_capital,
            "protected_usd": self.state.protected_capital,
            "total_usd": self.state.total_equity,
            "target_usd": self.sprint_target_active_usd,
            "ts": now_ts,
        }

    def evaluate_sprint_after_settlement(
        self,
        net_pnl_usd: float,
        current_ts: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Evaluate Sprint state transitions after a settlement or early exit:
        - If Active >= target_active_usd: complete Sprint, merge reserve, revert to standard C11+C08.
        - If net_pnl_usd < 0 (or Active < min_stake) on Bullet 1 with Reserve: activate Bullet 2.
        - If already on Bullet 2 and loss/depletion occurs: exhaust Sprint, release any remainder, revert to C11+C08.
        """
        if not self.is_sprint_active():
            return None

        from polybot.tz import ist_today_str
        now_ts = float(current_ts) if current_ts is not None else time.time()
        _b1_k, b2_k, done_k, exh_k = self._sprint_keys()
        has_b2 = self.ledger.has_transaction_idempotency_key(b2_k)
        target_cents = int(round(self.sprint_target_active_usd * 100))
        seed_cents = max(100, int(round(self.sprint_active_seed_usd * 100)))
        min_cents = max(100, int(round(self.vault_min_stake_usd * 100)))

        active_before = self.state.active_capital_cents
        prot_before = self.state.protected_capital_cents
        tot_before = self.state.total_equity_cents

        # 1. Target reached -> complete Sprint cleanly and revert to C11+C08
        if active_before >= target_cents:
            new_active = tot_before
            self.state.active_capital_cents = new_active
            self.state.protected_capital_cents = 0
            self.state.active_shortfall_cents = 0
            self.state.updated_at_ts = now_ts
            tx = CapitalTransaction(
                tx_id=f"tx-sprok-{int(now_ts * 1000)}-{uuid.uuid4().hex[:4]}",
                event_type=TransactionType.RECONCILIATION_ADJUSTMENT,
                amount_cents=0,
                active_before_cents=active_before,
                active_after_cents=new_active,
                protected_before_cents=prot_before,
                protected_after_cents=0,
                total_before_cents=tot_before,
                total_after_cents=self.state.total_equity_cents,
                fee_cents=0,
                trading_day=ist_today_str(now_ts),
                reason=(
                    f"Sprint {self.sprint_id} COMPLETED! Active ${active_before / 100:.2f} >= "
                    f"${self.sprint_target_active_usd:.2f}; merged Total=${tot_before / 100:.2f} & reverted to C11+C08"
                ),
                idempotency_key=done_k,
            )
            self.verify_invariants()
            self.ledger.save_state_and_transaction(self.state, tx)
            log.info("[SPRINT_COMPLETED] id=%s Total=$%.2f -> Reverted to C11+C08", self.sprint_id, self.state.total_equity)
            return {
                "event": "sprint_completed",
                "bullet": 2 if has_b2 else 1,
                "active_usd": self.state.active_capital,
                "protected_usd": 0.0,
                "total_usd": self.state.total_equity,
                "target_usd": self.sprint_target_active_usd,
                "ts": now_ts,
            }

        # 2. Loss or sub-minimum active capital -> either trigger Bullet 2 OR exhaust Sprint
        if float(net_pnl_usd) < 0.0 or active_before < min_cents:
            if (not has_b2) and self.sprint_max_bullets >= 2 and prot_before > 0:
                if active_before >= seed_cents:
                    return None
                new_active = min(tot_before, seed_cents)
                new_prot = tot_before - new_active
                released = new_active - active_before
                self.state.active_capital_cents = new_active
                self.state.protected_capital_cents = new_prot
                self.state.active_shortfall_cents = 0
                self.state.updated_at_ts = now_ts
                tx = CapitalTransaction(
                    tx_id=f"tx-spr2-{int(now_ts * 1000)}-{uuid.uuid4().hex[:4]}",
                    event_type=TransactionType.RESERVE_RELEASE_OPTION_B,
                    amount_cents=0,
                    active_before_cents=active_before,
                    active_after_cents=new_active,
                    protected_before_cents=prot_before,
                    protected_after_cents=new_prot,
                    total_before_cents=tot_before,
                    total_after_cents=self.state.total_equity_cents,
                    fee_cents=0,
                    trading_day=ist_today_str(now_ts),
                    reason=(
                        f"Sprint {self.sprint_id} Bullet 1 loss (${net_pnl_usd:+.2f}) -> Bullet 2 activated: "
                        f"released ${released / 100:.2f} -> Active=${new_active / 100:.2f}, Prot=${new_prot / 100:.2f}"
                    ),
                    idempotency_key=b2_k,
                )
                self.verify_invariants()
                self.ledger.save_state_and_transaction(self.state, tx)
                log.warning(
                    "[SPRINT_BULLET_2_ACTIVATED] id=%s Active=$%.2f Protected=$%.2f -> Recovery sprint armed",
                    self.sprint_id, self.state.active_capital, self.state.protected_capital,
                )
                return {
                    "event": "bullet2_started",
                    "bullet": 2,
                    "active_usd": self.state.active_capital,
                    "protected_usd": self.state.protected_capital,
                    "total_usd": self.state.total_equity,
                    "target_usd": self.sprint_target_active_usd,
                    "ts": now_ts,
                }

            if active_before < min_cents or float(net_pnl_usd) < 0.0:
                if has_b2 and active_before >= seed_cents:
                    return None
                new_active = tot_before
                self.state.active_capital_cents = new_active
                self.state.protected_capital_cents = 0
                self.state.active_shortfall_cents = 0
                self.state.updated_at_ts = now_ts
                tx = CapitalTransaction(
                    tx_id=f"tx-sprexh-{int(now_ts * 1000)}-{uuid.uuid4().hex[:4]}",
                    event_type=TransactionType.RECONCILIATION_ADJUSTMENT,
                    amount_cents=0,
                    active_before_cents=active_before,
                    active_after_cents=new_active,
                    protected_before_cents=prot_before,
                    protected_after_cents=0,
                    total_before_cents=tot_before,
                    total_after_cents=self.state.total_equity_cents,
                    fee_cents=0,
                    trading_day=ist_today_str(now_ts),
                    reason=(
                        f"Sprint {self.sprint_id} EXHAUSTED after loss (${net_pnl_usd:+.2f}); "
                        f"released remainder Active=${new_active / 100:.2f} -> Reverted to C11+C08"
                    ),
                    idempotency_key=exh_k,
                )
                self.verify_invariants()
                self.ledger.save_state_and_transaction(self.state, tx)
                log.warning(
                    "[SPRINT_EXHAUSTED] id=%s Active=$%.2f -> Reverted to standard C11+C08",
                    self.sprint_id, self.state.active_capital,
                )
                return {
                    "event": "sprint_exhausted",
                    "bullet": 2 if has_b2 else 1,
                    "active_usd": self.state.active_capital,
                    "protected_usd": 0.0,
                    "total_usd": self.state.total_equity,
                    "target_usd": self.sprint_target_active_usd,
                    "ts": now_ts,
                }
        return None

    def get_dynamic_edge_stake_usd(
        self,
        vol_regime: str = "low",
        active_capital_usd: Optional[float] = None,
        current_ts: Optional[float] = None,
        er_120s: float = 1.0,
        vol_ratio: float = 1.0,
        model_prob: float = 0.95,
        entry_price: float = 0.90,
    ) -> float:
        """Dispatches dynamic Edge stake sizing across Sprint Roll, C4, C2, C5, C7, and C11 + overlay."""
        if self.is_sprint_active():
            active = self.state.active_capital if active_capital_usd is None else float(active_capital_usd)
            if active + 1e-9 < self.vault_min_stake_usd:
                return 0.0
            import math
            raw_roll = math.floor(active * self.sprint_roll_fraction * 100.0) / 100.0
            stake = min(active, self.sprint_max_stake_usd, raw_roll)
            if stake + 1e-9 < self.vault_min_stake_usd:
                return 0.0
            return round(max(self.vault_min_stake_usd, stake), 2)
        if self.sizing_mode == "vol_adapt":
            base_stake = self.get_vol_adapt_stake_usd(vol_regime=vol_regime, active_capital_usd=active_capital_usd)
        elif self.sizing_mode == "regime_kelly":
            base_stake = self.get_regime_kelly_stake_usd(
                er_120s=er_120s,
                vol_ratio=vol_ratio,
                model_prob=model_prob,
                entry_price=entry_price,
                active_capital_usd=active_capital_usd,
            )
        elif self.sizing_mode == "inverse_risk":
            base_stake = self.get_inverse_risk_stake_usd(
                model_prob=model_prob,
                active_capital_usd=active_capital_usd,
            )
        else:
            base_stake = self.get_vault_stake_usd(active_capital_usd=active_capital_usd)
        return self.apply_risk_overlay_to_stake(base_stake, current_ts=current_ts)

    def _process_vault_settlement(
        self,
        settlement_id: str,
        net_pnl_usd: float,
        net_pnl_cents: int,
        fee_cents: int,
        day_key: str,
    ) -> CapitalState:
        """C4_Vault accounting: profits grow Active until milestone sweep locks skim_fraction into Vault."""
        active_before = self.state.active_capital_cents
        protected_before = self.state.protected_capital_cents
        total_before = self.state.total_equity_cents
        tx_list: List[CapitalTransaction] = []

        if net_pnl_cents >= 0:
            self.state.realized_profit_cents += net_pnl_cents
            if self.state.active_shortfall_cents > 0:
                offset = min(net_pnl_cents, self.state.active_shortfall_cents)
                self.state.active_shortfall_cents -= offset
                rem_profit = net_pnl_cents - offset
            else:
                rem_profit = net_pnl_cents

            self.state.active_capital_cents += rem_profit
            self.state.total_equity_cents = self.state.active_capital_cents + self.state.protected_capital_cents
            tx_list.append(CapitalTransaction(
                tx_id=f"tx-pnl-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
                event_type=TransactionType.PROFIT_ALLOCATION,
                amount_cents=net_pnl_cents,
                active_before_cents=active_before,
                active_after_cents=self.state.active_capital_cents,
                protected_before_cents=protected_before,
                protected_after_cents=self.state.protected_capital_cents,
                total_before_cents=total_before,
                total_after_cents=self.state.total_equity_cents,
                fee_cents=fee_cents,
                settlement_id=settlement_id,
                trading_day=day_key,
                reason=f"C4 Vault active profit +${net_pnl_usd:.2f} -> Active ${self.state.active_capital:.2f}",
                idempotency_key=f"settle-{settlement_id}",
            ))

            baseline_c = self.state.vault_baseline_cents
            next_ms_c = self.state.vault_next_milestone_cents
            if next_ms_c <= 0:
                next_ms_c = baseline_c + self.vault_milestone_step_cents
                self.state.vault_next_milestone_cents = next_ms_c

            if self.sizing_mode == "vault_10" and self.state.active_capital_cents >= next_ms_c:
                gain_above_base = max(0, self.state.active_capital_cents - baseline_c)
                skim_cents = min(gain_above_base, int(round(gain_above_base * self.vault_skim_fraction)))
                v_act_before = self.state.active_capital_cents
                v_prot_before = self.state.protected_capital_cents
                v_tot_before = self.state.total_equity_cents
                if skim_cents > 0:
                    self.state.active_capital_cents -= skim_cents
                    self.state.protected_capital_cents += skim_cents
                    self.state.total_equity_cents = self.state.active_capital_cents + self.state.protected_capital_cents
                self.state.vault_next_milestone_cents = self.state.active_capital_cents + self.vault_milestone_step_cents
                if skim_cents > 0:
                    tx_list.append(CapitalTransaction(
                        tx_id=f"tx-vault-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
                        event_type=TransactionType.VAULT_SWEEP,
                        amount_cents=skim_cents,
                        active_before_cents=v_act_before,
                        active_after_cents=self.state.active_capital_cents,
                        protected_before_cents=v_prot_before,
                        protected_after_cents=self.state.protected_capital_cents,
                        total_before_cents=v_tot_before,
                        total_after_cents=self.state.total_equity_cents,
                        fee_cents=0,
                        settlement_id=settlement_id,
                        trading_day=day_key,
                        reason=(
                            f"C4 Vault sweep (+${self.vault_milestone_step_cents / 100:.2f} milestone): "
                            f"locked ${skim_cents / 100:.2f} into isolated Vault (next @ ${self.state.vault_next_milestone_cents / 100:.2f})"
                        ),
                        idempotency_key=f"vault-sweep-{settlement_id}",
                    ))
                    log.info(
                        "[C4_VAULT_SWEEP] Locked $%.2f into Vault | Active=$%.2f Vault=$%.2f NextMs=$%.2f",
                        skim_cents / 100.0, self.state.active_capital, self.state.protected_capital,
                        self.state.vault_next_milestone_cents / 100.0,
                    )
        else:
            self.state.realized_loss_cents += abs(net_pnl_cents)
            new_active = active_before + net_pnl_cents
            if new_active < 0:
                self.state.active_shortfall_cents += abs(new_active)
                self.state.active_capital_cents = 0
            else:
                self.state.active_capital_cents = new_active
            self.state.total_equity_cents = self.state.active_capital_cents + self.state.protected_capital_cents
            tx_list.append(CapitalTransaction(
                tx_id=f"tx-loss-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
                event_type=TransactionType.LOSS_DEDUCTION,
                amount_cents=net_pnl_cents,
                active_before_cents=active_before,
                active_after_cents=self.state.active_capital_cents,
                protected_before_cents=protected_before,
                protected_after_cents=self.state.protected_capital_cents,
                total_before_cents=total_before,
                total_after_cents=self.state.total_equity_cents,
                fee_cents=fee_cents,
                settlement_id=settlement_id,
                trading_day=day_key,
                reason=f"C4 Vault active-only loss -${abs(net_pnl_usd):.2f} (Vault ${self.state.protected_capital:.2f} untouched)",
                idempotency_key=f"settle-{settlement_id}",
            ))

        self.state.last_processed_settlement_id = settlement_id
        self.verify_invariants()
        settlement_record = {
            "settlement_id": settlement_id,
            "net_pnl_cents": net_pnl_cents,
            "fee_cents": fee_cents,
        }
        for tx in tx_list:
            self.ledger.save_state_and_transaction(self.state, tx, processed_settlement=settlement_record)
        return self.state

    def get_trade_budgets(self, current_trading_day: Optional[str] = None) -> Tuple[int | float, int]:
        """
        Calculates whole-dollar order budgets based on current active capital:
        - Initial budget = round(Active / 11)
        - Reversal budget = round((Active * 10) / 11)
        If an active shortfall exists, daily shutdown is active, or reconciliation discrepancy
        is detected, returns 0, 0 (trading halted).
        """
        blocked, reason = self.is_trading_blocked(current_trading_day)
        if blocked:
            log.warning("Trade budgets set to $0: %s", reason)
            return 0, 0

        if self.sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
            return round(self.get_dynamic_edge_stake_usd(), 2), 0

        active_usd = self.state.active_capital
        from polybot.capital.sizing import DynamicTradeBudgetCalculator
        calc_kwargs = {
            "sizing_mode": self.sizing_mode,
            "enable_high_equity_transition": self.enable_high_equity_transition,
        }
        if self.century_active_threshold_usd is not None:
            calc_kwargs["century_active_threshold_usd"] = self.century_active_threshold_usd
        if self.max_initial_stake_usd is not None:
            calc_kwargs["max_initial_stake_usd"] = self.max_initial_stake_usd
        if self.max_reversal_stake_usd is not None:
            calc_kwargs["max_reversal_stake_usd"] = self.max_reversal_stake_usd
        if self.high_equity_reversal_multiplier is not None:
            calc_kwargs["high_equity_reversal_multiplier"] = self.high_equity_reversal_multiplier
        if self.high_equity_initial_ratio is not None:
            calc_kwargs["high_equity_initial_ratio"] = self.high_equity_initial_ratio
        calc = DynamicTradeBudgetCalculator(**calc_kwargs)
        initial_budget = calc.calculate_initial_budget(active_usd)
        reversal_budget = calc.calculate_reversal_budget(active_usd)

        log.debug("[TRADE_BUDGET_CALCULATED] Initial=$%d, Reversal=$%d (Active=$%.2f)",
                  initial_budget, reversal_budget, active_usd)
        return initial_budget, reversal_budget

    def process_settlement(
        self,
        settlement_id: str,
        net_pnl_usd: float,
        fee_usd: float = 0.0,
        trading_day: Optional[str] = None,
        signal_type: Optional[str] = None,
    ) -> CapitalState:
        """
        Applies settlement net P&L to capital pools according to canonical rules.
        Idempotent: Duplicate calls for the same settlement_id are safely ignored.

        Odd-Cent Allocation Policy:
        When splitting an odd number of cents, `cents // 2` is assigned to Active
        and `cents - (cents // 2)` to Protected.

        Active Shortfall Handling:
        If a realized loss exceeds active capital, active capital is floored at 0,
        the shortfall is recorded in `active_shortfall_cents`, and protected capital
        is strictly untouched.

        Phase 5 Daily Shutdown:
        If a trade fails (net_pnl_cents < 0) and both failed_initial_count >= 1
        and failed_reversal_count >= 1 on the same trading day, triggers the existing
        conjunctive shutdown rule.
        """
        # 1. Idempotency check
        if self.ledger.is_settlement_processed(settlement_id):
            log.warning("Settlement %s already processed. Skipping duplicate.", settlement_id)
            return self.state

        day_key = trading_day or ist_today_str()
        self.check_day_rollover(day_key)
        net_pnl_cents = int(round(net_pnl_usd * 100))
        fee_cents = int(round(fee_usd * 100))

        if self.sizing_mode in ("vault_10", "smooth_10", "vol_adapt", "regime_kelly", "inverse_risk"):
            return self._process_vault_settlement(settlement_id, net_pnl_usd, net_pnl_cents, fee_cents, day_key)

        active_before = self.state.active_capital_cents
        protected_before = self.state.protected_capital_cents
        total_before = self.state.total_equity_cents

        tx_list: List[CapitalTransaction] = []

        if not self.state.milestone_44_activated:
            # --- PRE-MILESTONE ACCOUNTING ---
            if net_pnl_cents >= 0:
                self.state.realized_profit_cents += net_pnl_cents

                # Recover any active shortfall first
                if self.state.active_shortfall_cents > 0:
                    offset = min(net_pnl_cents, self.state.active_shortfall_cents)
                    self.state.active_shortfall_cents -= offset
                    remaining_profit = net_pnl_cents - offset
                    log.info("Settlement %s: Recovered %sc of active shortfall. Remaining shortfall: %sc",
                             settlement_id, offset, self.state.active_shortfall_cents)
                else:
                    remaining_profit = net_pnl_cents

                self.state.active_capital_cents += remaining_profit
                self.state.total_equity_cents = self.state.active_capital_cents + self.state.protected_capital_cents

                tx_pnl = CapitalTransaction(
                    tx_id=f"tx-pnl-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
                    event_type=TransactionType.PRE_MILESTONE_PNL,
                    amount_cents=net_pnl_cents,
                    active_before_cents=active_before,
                    active_after_cents=self.state.active_capital_cents,
                    protected_before_cents=protected_before,
                    protected_after_cents=protected_before,
                    total_before_cents=total_before,
                    total_after_cents=self.state.total_equity_cents,
                    fee_cents=fee_cents,
                    settlement_id=settlement_id,
                    trading_day=day_key,
                    reason=f"Pre-milestone settlement profit: +${net_pnl_usd:.2f}",
                    idempotency_key=f"settle-{settlement_id}",
                )
                tx_list.append(tx_pnl)

                # Check for $44 Milestone Trigger ($44.00 = 4400 cents)
                if self.enable_milestone_split and self.state.total_equity_cents >= 4400:
                    mid_active_before = self.state.active_capital_cents
                    mid_prot_before = self.state.protected_capital_cents
                    mid_tot_before = self.state.total_equity_cents

                    # 50/50 split of eligible equity (odd-cent policy: protected gets remainder)
                    split_active = mid_tot_before // 2
                    split_protected = mid_tot_before - split_active

                    self.state.active_capital_cents = split_active
                    self.state.protected_capital_cents = split_protected
                    self.state.milestone_44_activated = True

                    tx_milestone = CapitalTransaction(
                        tx_id=f"tx-ms44-{int(time.time() * 1000)}",
                        event_type=TransactionType.MILESTONE_44_ACTIVATION,
                        amount_cents=mid_tot_before,
                        active_before_cents=mid_active_before,
                        active_after_cents=split_active,
                        protected_before_cents=mid_prot_before,
                        protected_after_cents=split_protected,
                        total_before_cents=mid_tot_before,
                        total_after_cents=mid_tot_before,
                        fee_cents=0,
                        settlement_id=settlement_id,
                        trading_day=day_key,
                        reason=f"Reached $44 milestone: Split ${mid_tot_before/100:.2f} into Active=${split_active/100:.2f}, Protected=${split_protected/100:.2f}",
                        idempotency_key=f"milestone-44-{settlement_id}",
                    )
                    tx_list.append(tx_milestone)
                    log.info("[MILESTONE_44_ACTIVATED] tx_id=%s 🎉 $44 MILESTONE ACTIVATED! Active=$%.2f, Protected=$%.2f, Total=$%.2f",
                             tx_milestone.tx_id, self.state.active_capital, self.state.protected_capital, self.state.total_equity)

            else:
                # Pre-milestone loss
                self.state.realized_loss_cents += abs(net_pnl_cents)
                new_active = active_before + net_pnl_cents
                if new_active < 0:
                    shortfall = abs(new_active)
                    self.state.active_shortfall_cents += shortfall
                    self.state.active_capital_cents = 0
                    self.state.total_equity_cents = 0
                    log.critical("ACCOUNTING SHORTFALL: Pre-milestone loss %sc exceeds active capital %sc! Shortfall is %sc.",
                                 abs(net_pnl_cents), active_before, self.state.active_shortfall_cents)
                else:
                    self.state.active_capital_cents = new_active
                    self.state.total_equity_cents = new_active

                tx_loss = CapitalTransaction(
                    tx_id=f"tx-pnl-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
                    event_type=TransactionType.PRE_MILESTONE_PNL,
                    amount_cents=net_pnl_cents,
                    active_before_cents=active_before,
                    active_after_cents=self.state.active_capital_cents,
                    protected_before_cents=protected_before,
                    protected_after_cents=protected_before,
                    total_before_cents=total_before,
                    total_after_cents=self.state.total_equity_cents,
                    fee_cents=fee_cents,
                    settlement_id=settlement_id,
                    trading_day=day_key,
                    reason=f"Pre-milestone settlement loss: -${abs(net_pnl_usd):.2f}",
                    idempotency_key=f"settle-{settlement_id}",
                )
                tx_list.append(tx_loss)

        else:
            # --- POST-MILESTONE ACCOUNTING ---
            if net_pnl_cents >= 0:
                self.state.realized_profit_cents += net_pnl_cents

                # Recover any active shortfall first before compounding
                if self.state.active_shortfall_cents > 0:
                    offset = min(net_pnl_cents, self.state.active_shortfall_cents)
                    self.state.active_shortfall_cents -= offset
                    rem_profit = net_pnl_cents - offset

                    tx_rec = CapitalTransaction(
                        tx_id=f"tx-rec-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
                        event_type=TransactionType.SHORTFALL_RECOVERY,
                        amount_cents=offset,
                        active_before_cents=active_before,
                        active_after_cents=active_before,
                        protected_before_cents=protected_before,
                        protected_after_cents=protected_before,
                        total_before_cents=total_before,
                        total_after_cents=total_before,
                        fee_cents=0,
                        settlement_id=settlement_id,
                        trading_day=day_key,
                        reason=f"Shortfall recovery: ${offset/100:.2f} profit absorbed existing active deficit",
                        idempotency_key=f"shortfall-recovery-{settlement_id}",
                    )
                    tx_list.append(tx_rec)
                    log.info("Settlement %s: Recovered %sc of active shortfall. Remaining shortfall: %sc",
                             settlement_id, offset, self.state.active_shortfall_cents)
                else:
                    rem_profit = net_pnl_cents

                # 50% Active / 50% Protected allocation on remaining profit
                active_share = rem_profit // 2
                protected_share = rem_profit - active_share

                self.state.active_capital_cents += active_share
                self.state.protected_capital_cents += protected_share
                self.state.total_equity_cents = self.state.active_capital_cents + self.state.protected_capital_cents

                tx_profit = CapitalTransaction(
                    tx_id=f"tx-prof-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
                    event_type=TransactionType.PROFIT_ALLOCATION,
                    amount_cents=net_pnl_cents,
                    active_before_cents=active_before,
                    active_after_cents=self.state.active_capital_cents,
                    protected_before_cents=protected_before,
                    protected_after_cents=self.state.protected_capital_cents,
                    total_before_cents=total_before,
                    total_after_cents=self.state.total_equity_cents,
                    fee_cents=fee_cents,
                    settlement_id=settlement_id,
                    trading_day=day_key,
                    reason=f"Post-milestone profit +${net_pnl_usd:.2f}: +${active_share/100:.2f} active, +${protected_share/100:.2f} protected",
                    idempotency_key=f"settle-{settlement_id}",
                )
                tx_list.append(tx_profit)
                log.info("[PROFIT_ALLOCATED] tx_id=%s Settlement=%s Profit=+$%.2f | Active=$%.2f, Protected=$%.2f, Total=$%.2f",
                         tx_profit.tx_id, settlement_id, net_pnl_usd, self.state.active_capital, self.state.protected_capital, self.state.total_equity)

            else:
                # Realized losses deduct from active capital ONLY
                self.state.realized_loss_cents += abs(net_pnl_cents)
                new_active = active_before + net_pnl_cents

                if new_active < 0:
                    shortfall = abs(new_active)
                    self.state.active_shortfall_cents += shortfall
                    self.state.active_capital_cents = 0
                    self.state.total_equity_cents = self.state.protected_capital_cents
                    log.critical(
                        "ACCOUNTING SHORTFALL: Post-milestone loss %sc exceeds active capital %sc by %sc! "
                        "Total shortfall is %sc. Protected capital ($%.2f) remains isolated. Trading halted.",
                        abs(net_pnl_cents), active_before, shortfall,
                        self.state.active_shortfall_cents, self.state.protected_capital
                    )
                else:
                    self.state.active_capital_cents = new_active
                    self.state.total_equity_cents = self.state.active_capital_cents + self.state.protected_capital_cents

                tx_loss = CapitalTransaction(
                    tx_id=f"tx-loss-{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
                    event_type=TransactionType.LOSS_DEDUCTION,
                    amount_cents=net_pnl_cents,
                    active_before_cents=active_before,
                    active_after_cents=self.state.active_capital_cents,
                    protected_before_cents=protected_before,
                    protected_after_cents=protected_before,
                    total_before_cents=total_before,
                    total_after_cents=self.state.total_equity_cents,
                    fee_cents=fee_cents,
                    settlement_id=settlement_id,
                    trading_day=day_key,
                    reason=f"Post-milestone loss -${abs(net_pnl_usd):.2f}: deducted from active only",
                    idempotency_key=f"settle-{settlement_id}",
                )
                tx_list.append(tx_loss)
                log.info("[LOSS_DEDUCTED] tx_id=%s Settlement=%s Loss=-$%.2f | Active=$%.2f, Protected=$%.2f, Total=$%.2f",
                         tx_loss.tx_id, settlement_id, abs(net_pnl_usd), self.state.active_capital, self.state.protected_capital, self.state.total_equity)

        # Daily Failure Tracking & Reversal Loss Circuit Breaker
        if net_pnl_cents < 0 and signal_type:
            sig_upper = signal_type.upper()
            if sig_upper == "INITIAL":
                # Initial trade losses do NOT trigger shutdown
                self.state.daily_failed_initial_count += 1
                log.info("Recorded failed INITIAL trade #%d for day %s (initial losses do not trigger shutdown)",
                         self.state.daily_failed_initial_count, day_key)
            elif sig_upper == "REVERSAL":
                self.state.daily_failed_reversal_count += 1
                log.warning("Recorded failed REVERSAL trade #%d for day %s",
                            self.state.daily_failed_reversal_count, day_key)

                # Single reversal loss trips 12-hour shutdown (Rev: 0/1 -> 1/1)
                if self.state.daily_failed_reversal_count >= 1 and not self.state.daily_shutdown_status:
                    now = time.time()
                    shutdown_until = now + (12 * 3600.0)  # Exactly 12 hours
                    shutdown_reason = (
                        f"Reversal loss circuit breaker tripped on {day_key}: "
                        f"Reversal trade failed. Trading halted for 12 hours until "
                        f"{ist_time_str(shutdown_until)} IST."
                    )
                    self.record_daily_shutdown_qualifying_event(
                        trading_day=day_key,
                        failed_initial_count=self.state.daily_failed_initial_count,
                        failed_reversal_count=self.state.daily_failed_reversal_count,
                        shutdown_until_ts=shutdown_until,
                        reason=shutdown_reason,
                    )

        self.state.last_processed_settlement_id = settlement_id
        self.verify_invariants()

        # Atomically save all changes to SQLite
        settlement_record = {
            "settlement_id": settlement_id,
            "net_pnl_cents": net_pnl_cents,
            "fee_cents": fee_cents,
        }
        for tx in tx_list:
            self.ledger.save_state_and_transaction(self.state, tx, processed_settlement=settlement_record)

        return self.state

    def record_daily_shutdown_qualifying_event(
        self,
        trading_day: str,
        failed_initial_count: int,
        failed_reversal_count: int,
        shutdown_until_ts: Optional[float] = None,
        reason: str = "Reversal loss circuit breaker: 12-hour trading halt active",
    ) -> Optional[str]:
        """
        Records the reversal loss circuit breaker firing.
        Persists qualification for Option B next-day protected reserve activation.
        """
        if getattr(self, "disable_daily_shutdown", False) or os.getenv("DISABLE_DAILY_SHUTDOWN", "false").lower() in ("true", "1", "yes"):
            log.info("[DAILY_SHUTDOWN_DISABLED] 12-hour cooling halt skipped (daily shutdown disabled via configuration).")
            return None

        event_id = f"shutdown-{trading_day}"
        self.state.daily_shutdown_status = True
        self.state.daily_shutdown_reason = reason
        self.state.daily_shutdown_trading_day = trading_day
        self.state.shutdown_until_ts = shutdown_until_ts if shutdown_until_ts is not None else (time.time() + 12 * 3600.0)
        self.state.next_day_activation_eligible = True

        shutdown_record = {
            "event_id": event_id,
            "trading_day": trading_day,
            "failed_initial_count": failed_initial_count,
            "failed_reversal_count": failed_reversal_count,
            "activated": False,
        }

        tx = CapitalTransaction(
            tx_id=f"tx-shut-{int(time.time() * 1000)}",
            event_type=TransactionType.INITIAL_CAPITAL,  # Audit transaction
            amount_cents=0,
            active_before_cents=self.state.active_capital_cents,
            active_after_cents=self.state.active_capital_cents,
            protected_before_cents=self.state.protected_capital_cents,
            protected_after_cents=self.state.protected_capital_cents,
            total_before_cents=self.state.total_equity_cents,
            total_after_cents=self.state.total_equity_cents,
            fee_cents=0,
            trading_day=trading_day,
            reason=f"DAILY SHUTDOWN: {reason}. Eligible for next-day 50% reserve activation.",
            idempotency_key=f"shutdown-event-{trading_day}",
        )
        self.ledger.save_state_and_transaction(self.state, tx, shutdown_event=shutdown_record)
        log.warning("[DAILY_SHUTDOWN_TRIGGERED] event_id=%s for %s: %s", event_id, trading_day, reason)
        log.info("[NEXT_DAY_ACTIVATION_ELIGIBLE] event_id=%s Marked eligible for Option B reserve activation", event_id)
        return event_id

    def check_and_activate_next_day_reserve(
        self,
        current_trading_day: Optional[str] = None,
    ) -> Tuple[bool, float, str]:
        """
        Option B Next-Day Reserve Release (Roadmap Phase 6):
        If a prior day triggered the daily shutdown, releases 50% of current protected capital
        and ADDS it to existing active capital. Total equity remains identical.
        Returns: (activated: bool, released_usd: float, message: str)
        """
        today = current_trading_day or ist_today_str()
        self.check_day_rollover(today)

        unactivated_event = self.ledger.get_unactivated_shutdown_event()
        if not unactivated_event:
            self.state.next_day_activation_eligible = False
            return False, 0.0, "No qualifying shutdown event eligible for reserve release"

        shutdown_day = unactivated_event["trading_day"]
        event_id = unactivated_event["event_id"]

        now = time.time()
        cooldown_done = (self.state.shutdown_until_ts is not None and now >= self.state.shutdown_until_ts) or (not self.state.daily_shutdown_status and self.state.daily_failure_trading_day != shutdown_day)
        if today <= shutdown_day and not cooldown_done:
            return False, 0.0, f"Cannot activate reserve on or before shutdown day ({shutdown_day})"

        if self.state.protected_capital_cents <= 0:
            self.state.next_day_activation_eligible = False
            self.ledger.mark_shutdown_event_activated(event_id, activated_at_ts=time.time())
            return False, 0.0, "Protected capital is zero; no reserve available to release"

        # Calculate exact 50% release of current protected capital
        protected_before = self.state.protected_capital_cents
        active_before = self.state.active_capital_cents
        total_before = self.state.total_equity_cents

        released_cents = protected_before // 2
        new_protected = protected_before - released_cents
        new_active = active_before + released_cents

        self.state.active_capital_cents = new_active
        self.state.protected_capital_cents = new_protected
        self.state.next_day_activation_eligible = False
        self.state.last_activated_shutdown_event_id = event_id
        self.state.last_activation_trading_day = today
        self.state.daily_shutdown_status = False  # Reset shutdown for new day
        self.state.daily_shutdown_reason = ""

        tx = CapitalTransaction(
            tx_id=f"tx-rel-{int(time.time() * 1000)}",
            event_type=TransactionType.RESERVE_RELEASE_OPTION_B,
            amount_cents=released_cents,
            active_before_cents=active_before,
            active_after_cents=new_active,
            protected_before_cents=protected_before,
            protected_after_cents=new_protected,
            total_before_cents=total_before,
            total_after_cents=total_before,  # Total equity unchanged!
            fee_cents=0,
            trading_day=today,
            reason=f"Option B: Released 50% protected capital (${released_cents/100:.2f}) into active capital for new day {today}",
            idempotency_key=f"reserve-release-{event_id}",
        )

        # Atomic commit: state update + transaction audit + shutdown event marked activated
        self.ledger.save_state_and_transaction(
            self.state,
            tx,
            activate_shutdown_event_id=event_id,
        )
        self.verify_invariants()

        released_usd = round(released_cents / 100.0, 2)
        log.info("[PROTECTED_CAPITAL_RELEASED] tx_id=%s Option B: Released $%.2f. New Active=$%.2f, Remaining Protected=$%.2f",
                 tx.tx_id, released_usd, self.state.active_capital, self.state.protected_capital)

        return True, released_usd, f"Released ${released_usd:.2f} protected capital into active"
