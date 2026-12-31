"""
Configuration management for polybot.
Supports dataclasses, YAML configuration files, and environment variable overrides.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

try:
    from dotenv import load_dotenv
    load_dotenv(override=True)
except ImportError:
    pass

try:
    import yaml
except ImportError:
    yaml = None


def _get_env_val(key: str, default: Any, val_type: type) -> Any:
    """Read an environment variable with type coercion."""
    val = os.getenv(key)
    if val is None:
        return default
    if val_type is bool:
        return val.strip().lower() in ("1", "true", "yes", "y", "t")
    try:
        return val_type(val)
    except (ValueError, TypeError):
        return default


def _get_opt_float(key: str) -> Optional[float]:
    """Read an optional float environment variable, returning None if unset or blank."""
    val = os.getenv(key)
    if val is None or not val.strip():
        return None
    try:
        return float(val.strip())
    except (ValueError, TypeError):
        return None


@dataclass
class FeedsConfig:
    rtds_ws_url: str = "wss://ws-live-v2.polymarket.com/ws"
    binance_ws_url: str = "wss://stream.binance.com:9443/ws/btcusdt@trade"
    clob_ws_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    clob_rest_url: str = "https://clob.polymarket.com"
    gamma_rest_url: str = "https://gamma-api.polymarket.com"
    max_feed_staleness_sec: float = 3.0
    max_divergence_pct: float = 0.005  # 0.5% max divergence between Chainlink and Binance
    ws_reconnect_initial_delay: float = 1.0
    ws_reconnect_max_delay: float = 30.0
    rtds_ping_interval_sec: float = 5.0

    @classmethod
    def from_env(cls) -> FeedsConfig:
        return cls(
            rtds_ws_url=os.getenv("RTDS_WS_URL", "wss://ws-live-v2.polymarket.com/ws"),
            binance_ws_url=os.getenv("BINANCE_WS_URL", "wss://stream.binance.com:9443/ws/btcusdt@trade"),
            clob_ws_url=os.getenv("CLOB_WS_URL", "wss://ws-subscriptions-clob.polymarket.com/ws/market"),
            clob_rest_url=os.getenv("CLOB_REST_URL", "https://clob.polymarket.com"),
            gamma_rest_url=os.getenv("GAMMA_REST_URL", "https://gamma-api.polymarket.com"),
            max_feed_staleness_sec=_get_env_val("MAX_FEED_STALENESS_SEC", 3.0, float),
            max_divergence_pct=_get_env_val("MAX_DIVERGENCE_PCT", 0.005, float),
            ws_reconnect_initial_delay=_get_env_val("WS_RECONNECT_INITIAL_DELAY", 1.0, float),
            ws_reconnect_max_delay=_get_env_val("WS_RECONNECT_MAX_DELAY", 30.0, float),
            rtds_ping_interval_sec=_get_env_val("RTDS_PING_INTERVAL_SEC", 5.0, float),
        )


@dataclass
class RecorderConfig:
    data_dir: Path = Path("data")
    raw_dir: Path = Path("data/raw")
    compress_old_windows: bool = True
    manifest_file: Path = Path("data/raw/manifest.json")
    max_uncompressed_windows: int = 6
    compact_recording: bool = True
    binance_sample_ms: int = 100
    max_duration_hours: float = 0.0  # <= 0 means run indefinitely until stopped
    min_free_disk_gb: float = 1.5

    @classmethod
    def from_env(cls) -> RecorderConfig:
        base_dir = Path(os.getenv("DATA_DIR", "data"))
        raw_dir = Path(os.getenv("RAW_DATA_DIR", str(base_dir / "raw")))
        return cls(
            data_dir=base_dir,
            raw_dir=raw_dir,
            compress_old_windows=_get_env_val("COMPRESS_OLD_WINDOWS", True, bool),
            manifest_file=raw_dir / "manifest.json",
            max_uncompressed_windows=_get_env_val("MAX_UNCOMPRESSED_WINDOWS", 6, int),
            compact_recording=_get_env_val("RECORDER_COMPACT", True, bool),
            binance_sample_ms=_get_env_val("RECORDER_BINANCE_SAMPLE_MS", 100, int),
            max_duration_hours=_get_env_val("RECORDER_MAX_HOURS", 0.0, float),
            min_free_disk_gb=_get_env_val("RECORDER_MIN_FREE_DISK_GB", 1.5, float),
        )


@dataclass
class StrategyConfig:
    strategy_name: str = "edge"  # "edge" or "legacy"
    stake_usd: float = 5.0
    price_min: float = 0.85
    price_max: float = 0.985
    legacy_price_min: float = 0.93
    legacy_price_max: float = 0.96
    entry_start_sec: float = 120.0
    entry_end_sec: float = 285.0
    min_edge: float = 0.02
    z_min: float = 1.0
    min_lead_usd: float = 5.0
    adverse_drift_max_pct: float = 0.50
    vol_spike_ratio_max: float = 2.5
    spread_max: float = 0.05
    early_exit: bool = False
    exit_p: float = 0.30
    latency_ms: int = 400
    order_style: str = "taker"  # "taker" or "maker"
    maker_timeout_sec: float = 10.0
    max_slippage: float = 0.015

    # Fees
    taker_fee_rate: float = 0.001
    maker_fee_rate: float = 0.000
    use_5m_crypto_fee: bool = False

    # Monitored assets
    monitored_assets: List[str] = field(default_factory=lambda: ["btc"])

    # New 5-minute Reversal Strategy (NEW_STRATEGY.md)
    initial_stake_usd: float = 1.0
    reversal_stake_usd: float = 10.0
    initial_prob_min: float = 0.89
    initial_prob_max: float = 0.91
    max_initial_counterpart_prob: Optional[float] = None
    reversal_prob_min: float = 0.85
    reversal_prob_max: float = 0.90
    max_reversal_stages: int = 2
    reversal_stage2_prob_min: float = 0.65
    reversal_stage2_prob_max: float = 0.85
    reversal_spot_lead_usd: float = 15.0
    reversal_persistence_sec: float = 1.5
    ladder_max_window_risk_usd: float = 10.0
    recovery_stage2_max_time_sec: float = 280.0
    reversal_multiplier: float = 10.0
    reversal_window_start_sec: float = 180.0
    initial_snipe_end_sec: float = 210.0
    reversal_window_end_sec: float = 300.0
    max_initial_orders_per_window: int = 1
    max_reversal_orders_per_initial: int = 1
    reporting_timezone: str = "local"
    prime_hours_only: bool = False
    enable_reversals: bool = True
    price_ceiling: float = 0.910
    reversal_price_ceiling: float = 0.930
    reversal_debounce_sec: float = 0.0
    early_exit: bool = False
    exit_p: float = 0.35
    recovery_flip_mode: str = "fixed"
    recovery_max_time_sec: float = 280.0
    recovery_max_balance_pct: float = 0.80
    recovery_stop_loss_p: float = 0.50

    # Initial recovery sizing (sequential Initial-Only step-up, e.g. 1x -> 4x for up to N wins)
    initial_recovery_multiplier: float = 1.0
    initial_recovery_max_wins: int = 2
    stop_on_recovery_loss: bool = False
    initial_loss_cooldown_sec: float = 0.0
    recovery_loss_cooldown_sec: float = 0.0

    # High-Equity Orderbook Safeguards (Century Tier >$100 Total Equity / >$50 Active)
    enable_high_equity_transition: bool = True
    century_active_threshold_usd: float = 50.0
    max_initial_stake_usd: float = 20.0
    max_reversal_stake_usd: float = 75.0
    high_equity_reversal_multiplier: float = 4.0
    high_equity_initial_ratio: float = 0.08

    # Edge / TWAP Calibration & Anti-Adverse-Selection Parameters
    use_twap_model: bool = False
    prefer_binance_spot: bool = False
    require_twap_lead: bool = False
    platt_a: float = 1.0
    platt_b: float = 0.0
    twap_window_sec: float = 60.0
    reject_adverse_price_drop: float = 0.0
    trailing_prob_stop: bool = False
    trailing_prob_drop: float = 0.28
    trailing_prob_min_rem_sec: float = 20.0
    trailing_prob_min_exit_edge: float = 0.05
    trailing_prob_max_exit_prob: Optional[float] = None
    trailing_prob_persist_sec: float = 0.0
    stop_loss_bid_max: Optional[float] = None
    stop_loss_bid_min: float = 0.05
    stop_loss_bid_persist_sec: float = 2.0
    stop_loss_require_adverse_spot: bool = False
    max_vwap_z: Optional[float] = None
    min_er_120s: float = 0.0
    r55_adaptive_er: bool = False
    r55_unlock_elapsed_sec: float = 255.0
    r55_min_twap_alpha: float = 0.25
    r55_relaxed_er: float = 0.13
    r55_min_twap_lead_usd: float = 10.0
    min_vr_q4: float = 0.0
    r62_twap_guard: bool = False
    r62_guard_min_alpha: float = 0.20
    r62_guard_twap_z: float = 0.40
    enforce_post_latency_edge: bool = True
    entry_retry_max_attempts: int = 1
    entry_retry_cooldown_sec: float = 2.0
    require_ofi_align: bool = False
    enable_r48_conf_tier: bool = False
    enable_r50_wr_throttle: bool = False
    r48_max_stake_usd: float = 25.0
    enable_r66_deep_book: bool = False
    r66_max_spread: float = 0.02
    r66_min_top2_usd: float = 25.0
    r66_min_obi_top3: float = 0.42
    enable_r65_basis_block: bool = False
    r65_close_lead_usd: float = 15.0
    edge_predictor_mode: str = "brownian"  # "brownian", "m38_strict_consensus", "m49_dual_band"
    m49_early_price_min: float = 0.90
    m49_early_z_min: float = 1.55
    m49_unlock_elapsed: float = 255.0
    m49_unlock_alpha: float = 0.25
    m49_unlock_twap_z: float = 0.70
    strategy_variant: str = ""
    bot_label: str = ""

    @classmethod
    def from_env(cls) -> StrategyConfig:
        return cls(
            strategy_name=os.getenv("STRATEGY", "edge"),
            stake_usd=_get_env_val("STAKE_USD", 5.0, float),
            price_min=_get_env_val("PRICE_MIN", 0.85, float),
            price_max=_get_env_val("PRICE_MAX", 0.985, float),
            legacy_price_min=_get_env_val("LEGACY_PRICE_MIN", 0.93, float),
            legacy_price_max=_get_env_val("LEGACY_PRICE_MAX", 0.96, float),
            entry_start_sec=_get_env_val("ENTRY_START_SEC", 120.0, float),
            entry_end_sec=_get_env_val("ENTRY_END_SEC", 285.0, float),
            min_edge=_get_env_val("MIN_EDGE", 0.02, float),
            z_min=_get_env_val("Z_MIN", 1.0, float),
            min_lead_usd=_get_env_val("MIN_LEAD_USD", 5.0, float),
            adverse_drift_max_pct=_get_env_val("ADVERSE_DRIFT_MAX_PCT", 0.50, float),
            vol_spike_ratio_max=_get_env_val("VOL_SPIKE_RATIO_MAX", 2.5, float),
            spread_max=_get_env_val("SPREAD_MAX", 0.05, float),
            early_exit=_get_env_val("EARLY_EXIT", True, bool),
            exit_p=_get_env_val("EXIT_P", 0.35, float),
            latency_ms=_get_env_val("LATENCY_MS", 400, int),
            order_style=os.getenv("ORDER_STYLE", "taker"),
            maker_timeout_sec=_get_env_val("MAKER_TIMEOUT_SEC", 10.0, float),
            max_slippage=_get_env_val("MAX_SLIPPAGE", 0.015, float),
            taker_fee_rate=_get_env_val("TAKER_FEE_RATE", 0.001, float),
            maker_fee_rate=_get_env_val("MAKER_FEE_RATE", 0.000, float),
            use_5m_crypto_fee=_get_env_val("USE_5M_CRYPTO_FEE", False, bool),
            monitored_assets=[a.strip().lower() for a in os.getenv("MONITORED_ASSETS", "btc").split(",") if a.strip()] or ["btc"],
            initial_stake_usd=_get_env_val("INITIAL_STAKE_USD", 1.0, float),
            reversal_stake_usd=_get_env_val("REVERSAL_STAKE_USD", 10.0, float),
            initial_prob_min=_get_env_val("INITIAL_PROB_MIN", 0.89, float),
            initial_prob_max=_get_env_val("INITIAL_PROB_MAX", 0.91, float),
            max_initial_counterpart_prob=_get_opt_float("MAX_INITIAL_COUNTERPART_PROB"),
            reversal_prob_min=_get_env_val("REVERSAL_PROB_MIN", 0.65 if os.getenv("RECOVERY_FLIP_MODE", "fixed") == "precision" else 0.85, float),
            reversal_prob_max=_get_env_val("REVERSAL_PROB_MAX", 0.85 if os.getenv("RECOVERY_FLIP_MODE", "fixed") == "precision" else 0.95, float),
            max_reversal_stages=_get_env_val("MAX_REVERSAL_STAGES", 2, int),
            reversal_stage2_prob_min=_get_env_val("REVERSAL_STAGE2_PROB_MIN", 0.65, float),
            reversal_stage2_prob_max=_get_env_val("REVERSAL_STAGE2_PROB_MAX", 0.85, float),
            reversal_spot_lead_usd=_get_env_val("REVERSAL_SPOT_LEAD_USD", 15.0, float),
            reversal_persistence_sec=_get_env_val("REVERSAL_PERSISTENCE_SEC", 1.5, float),
            ladder_max_window_risk_usd=_get_env_val("LADDER_MAX_WINDOW_RISK_USD", 10.0, float),
            recovery_stage2_max_time_sec=_get_env_val("RECOVERY_STAGE2_MAX_TIME_SEC", 280.0, float),
            reversal_multiplier=_get_env_val("REVERSAL_MULTIPLIER", 10.0, float),
            reversal_window_start_sec=_get_env_val("REVERSAL_WINDOW_START_SEC", 180.0, float),
            initial_snipe_end_sec=_get_env_val("INITIAL_SNIPE_END_SEC", 210.0, float),
            reversal_window_end_sec=_get_env_val("REVERSAL_WINDOW_END_SEC", 300.0, float),
            max_initial_orders_per_window=_get_env_val("MAX_INITIAL_ORDERS_PER_WINDOW", 1, int),
            max_reversal_orders_per_initial=_get_env_val("MAX_REVERSAL_ORDERS_PER_INITIAL", 1, int),
            reporting_timezone=os.getenv("REPORTING_TIMEZONE", "local"),
            prime_hours_only=_get_env_val("PRIME_HOURS_ONLY", False, bool),
            enable_reversals=_get_env_val("ENABLE_REVERSALS", True, bool),
            price_ceiling=_get_env_val("PRICE_CEILING", 0.910, float),
            reversal_price_ceiling=_get_env_val("REVERSAL_PRICE_CEILING", 0.930, float),
            reversal_debounce_sec=_get_env_val("REVERSAL_DEBOUNCE_SEC", 0.0, float),
            recovery_flip_mode=os.getenv("RECOVERY_FLIP_MODE", "fixed"),
            recovery_max_time_sec=_get_env_val("RECOVERY_MAX_TIME_SEC", 280.0, float),
            recovery_max_balance_pct=_get_env_val("RECOVERY_MAX_BALANCE_PCT", 0.80, float),
            recovery_stop_loss_p=_get_env_val("RECOVERY_STOP_LOSS_P", 0.50, float),
            initial_recovery_multiplier=_get_env_val("INITIAL_RECOVERY_MULTIPLIER", 1.0, float),
            initial_recovery_max_wins=_get_env_val("INITIAL_RECOVERY_MAX_WINS", 2, int),
            stop_on_recovery_loss=_get_env_val("STOP_ON_RECOVERY_LOSS", False, bool),
            initial_loss_cooldown_sec=_get_env_val("INITIAL_LOSS_COOLDOWN_SEC", 0.0, float),
            recovery_loss_cooldown_sec=_get_env_val("RECOVERY_LOSS_COOLDOWN_SEC", 0.0, float),
            enable_high_equity_transition=_get_env_val("ENABLE_HIGH_EQUITY_TRANSITION", True, bool),
            century_active_threshold_usd=_get_env_val("CENTURY_ACTIVE_THRESHOLD_USD", 50.0, float),
            max_initial_stake_usd=_get_env_val("MAX_INITIAL_STAKE_USD", 20.0, float),
            max_reversal_stake_usd=_get_env_val("MAX_REVERSAL_STAKE_USD", 75.0, float),
            high_equity_reversal_multiplier=_get_env_val("HIGH_EQUITY_REVERSAL_MULTIPLIER", 4.0, float),
            high_equity_initial_ratio=_get_env_val("HIGH_EQUITY_INITIAL_RATIO", 0.08, float),
            use_twap_model=_get_env_val("USE_TWAP_MODEL", False, bool),
            prefer_binance_spot=_get_env_val("PREFER_BINANCE_SPOT", False, bool),
            require_twap_lead=_get_env_val("REQUIRE_TWAP_LEAD", False, bool),
            platt_a=_get_env_val("PLATT_A", 1.0, float),
            platt_b=_get_env_val("PLATT_B", 0.0, float),
            twap_window_sec=_get_env_val("TWAP_WINDOW_SEC", 60.0, float),
            reject_adverse_price_drop=_get_env_val("REJECT_ADVERSE_PRICE_DROP", 0.0, float),
            trailing_prob_stop=_get_env_val("TRAILING_PROB_STOP", False, bool),
            trailing_prob_drop=_get_env_val("TRAILING_PROB_DROP", 0.28, float),
            trailing_prob_min_rem_sec=_get_env_val("TRAILING_PROB_MIN_REM_SEC", 20.0, float),
            trailing_prob_min_exit_edge=_get_env_val("TRAILING_PROB_MIN_EXIT_EDGE", 0.05, float),
            trailing_prob_max_exit_prob=_get_opt_float("TRAILING_PROB_MAX_EXIT_PROB"),
            trailing_prob_persist_sec=_get_env_val("TRAILING_PROB_PERSIST_SEC", 0.0, float),
            stop_loss_bid_max=_get_opt_float("STOP_LOSS_BID_MAX"),
            stop_loss_bid_min=_get_env_val("STOP_LOSS_BID_MIN", 0.05, float),
            stop_loss_bid_persist_sec=_get_env_val("STOP_LOSS_BID_PERSIST_SEC", 2.0, float),
            stop_loss_require_adverse_spot=_get_env_val("STOP_LOSS_REQUIRE_ADVERSE_SPOT", False, bool),
            max_vwap_z=_get_opt_float("MAX_VWAP_Z"),
            min_er_120s=_get_env_val("MIN_ER_120S", 0.0, float),
            r55_adaptive_er=_get_env_val("R55_ADAPTIVE_ER", False, bool),
            r55_unlock_elapsed_sec=_get_env_val("R55_UNLOCK_ELAPSED_SEC", 255.0, float),
            r55_min_twap_alpha=_get_env_val("R55_MIN_TWAP_ALPHA", 0.25, float),
            r55_relaxed_er=_get_env_val("R55_RELAXED_ER", 0.13, float),
            r55_min_twap_lead_usd=_get_env_val("R55_MIN_TWAP_LEAD_USD", 10.0, float),
            min_vr_q4=_get_env_val("MIN_VR_Q4", 0.0, float),
            r62_twap_guard=_get_env_val("R62_TWAP_GUARD", False, bool),
            r62_guard_min_alpha=_get_env_val("R62_GUARD_MIN_ALPHA", 0.20, float),
            r62_guard_twap_z=_get_env_val("R62_GUARD_TWAP_Z", 0.40, float),
            enforce_post_latency_edge=_get_env_val("ENFORCE_POST_LATENCY_EDGE", True, bool),
            entry_retry_max_attempts=_get_env_val("ENTRY_RETRY_MAX_ATTEMPTS", 1, int),
            entry_retry_cooldown_sec=_get_env_val("ENTRY_RETRY_COOLDOWN_SEC", 2.0, float),
            require_ofi_align=_get_env_val("REQUIRE_OFI_ALIGN", False, bool),
            enable_r48_conf_tier=_get_env_val("ENABLE_R48_CONF_TIER", False, bool),
            enable_r50_wr_throttle=_get_env_val("ENABLE_R50_WR_THROTTLE", False, bool),
            r48_max_stake_usd=_get_env_val("R48_MAX_STAKE_USD", 25.0, float),
            enable_r66_deep_book=_get_env_val("ENABLE_R66_DEEP_BOOK", False, bool),
            r66_max_spread=_get_env_val("R66_MAX_SPREAD", 0.02, float),
            r66_min_top2_usd=_get_env_val("R66_MIN_TOP2_USD", 25.0, float),
            r66_min_obi_top3=_get_env_val("R66_MIN_OBI_TOP3", 0.42, float),
            enable_r65_basis_block=_get_env_val("ENABLE_R65_BASIS_BLOCK", False, bool),
            r65_close_lead_usd=_get_env_val("R65_CLOSE_LEAD_USD", 15.0, float),
            edge_predictor_mode=os.getenv("EDGE_PREDICTOR_MODE", "brownian").strip().lower() or "brownian",
            m49_early_price_min=_get_env_val("M49_EARLY_PRICE_MIN", 0.90, float),
            m49_early_z_min=_get_env_val("M49_EARLY_Z_MIN", 1.55, float),
            m49_unlock_elapsed=_get_env_val("M49_UNLOCK_ELAPSED", 255.0, float),
            m49_unlock_alpha=_get_env_val("M49_UNLOCK_ALPHA", 0.25, float),
            m49_unlock_twap_z=_get_env_val("M49_UNLOCK_TWAP_Z", 0.70, float),
            strategy_variant=os.getenv("STRATEGY_VARIANT", ""),
            bot_label=os.getenv("BOT_LABEL", ""),
        )


@dataclass
class RiskConfig:
    daily_loss_limit_usd: float = 25.0
    daily_loss_limit_pct: float = 0.30
    daily_loss_min_usd: float = 6.0
    max_trades_per_day: int = 300
    pause_consecutive_losses: int = 3
    pause_duration_windows: int = 3
    max_open_exposure_usd: float = 100.0
    kill_switch_file: str = "STOP"
    sizing_mode: str = "fixed"  # "fixed", "fractional_kelly", "vault_10"
    kelly_fraction: float = 0.25
    kelly_max_stake_usd: float = 15.0
    vault_stake_pct: float = 0.10
    vault_min_stake_usd: float = 1.0
    vault_max_stake_usd: float = 25.0
    vault_milestone_step_usd: float = 5.0
    vault_skim_fraction: float = 0.0875  # 0.35 * 0.25 at every +$5 milestone above baseline
    risk_overlay: str = "none"  # "none", "c10_daily_cap", "c08_equity_ema"
    c10_daily_loss_pct: float = 0.12
    c10_min_daily_budget_usd: float = 2.00
    c10_floor_small_account_usd: float = 0.0
    c08_ema_trades: int = 20
    c08_min_multiplier: float = 0.50
    disable_daily_shutdown: bool = False
    session_aligned_reset: bool = False
    prime_hours_only: bool = False
    session_max_loss_usd: Optional[float] = None
    session_profit_target_usd: Optional[float] = None
    trailing_arm_usd: Optional[float] = None
    trailing_drop_usd: Optional[float] = None
    sprint_enabled: bool = False
    sprint_id: str = "sprint_10_to_20"
    sprint_active_seed_usd: float = 10.0
    sprint_target_active_usd: float = 20.0
    sprint_roll_fraction: float = 0.985
    sprint_max_stake_usd: float = 20.50
    sprint_max_bullets: int = 2

    @classmethod
    def from_env(cls) -> RiskConfig:
        return cls(
            daily_loss_limit_usd=_get_env_val("DAILY_LOSS_LIMIT_USD", 25.0, float),
            daily_loss_limit_pct=_get_env_val("DAILY_LOSS_LIMIT_PCT", 0.30, float),
            daily_loss_min_usd=_get_env_val("DAILY_LOSS_MIN_USD", 6.0, float),
            max_trades_per_day=_get_env_val("MAX_TRADES_PER_DAY", 300, int),
            pause_consecutive_losses=_get_env_val("PAUSE_CONSECUTIVE_LOSSES", 3, int),
            pause_duration_windows=_get_env_val("PAUSE_DURATION_WINDOWS", 3, int),
            max_open_exposure_usd=_get_env_val("MAX_OPEN_EXPOSURE_USD", 100.0, float),
            kill_switch_file=os.getenv("KILL_SWITCH_FILE", "STOP"),
            sizing_mode=os.getenv("SIZING_MODE", "fixed"),
            kelly_fraction=_get_env_val("KELLY_FRACTION", 0.25, float),
            kelly_max_stake_usd=_get_env_val("KELLY_MAX_STAKE_USD", 15.0, float),
            vault_stake_pct=_get_env_val("VAULT_STAKE_PCT", 0.10, float),
            vault_min_stake_usd=_get_env_val("VAULT_MIN_STAKE_USD", 1.0, float),
            vault_max_stake_usd=_get_env_val("VAULT_MAX_STAKE_USD", 25.0, float),
            vault_milestone_step_usd=_get_env_val("VAULT_MILESTONE_STEP_USD", 5.0, float),
            vault_skim_fraction=_get_env_val("VAULT_SKIM_FRACTION", 0.0875, float),
            risk_overlay=os.getenv("RISK_OVERLAY", "none"),
            c10_daily_loss_pct=_get_env_val("C10_DAILY_LOSS_PCT", 0.12, float),
            c10_min_daily_budget_usd=_get_env_val("C10_MIN_DAILY_BUDGET_USD", 2.00, float),
            c10_floor_small_account_usd=_get_env_val("C10_FLOOR_SMALL_ACCOUNT_USD", 0.0, float),
            c08_ema_trades=_get_env_val("C08_EMA_TRADES", 20, int),
            c08_min_multiplier=_get_env_val("C08_MIN_MULTIPLIER", 0.50, float),
            disable_daily_shutdown=_get_env_val("DISABLE_DAILY_SHUTDOWN", False, bool),
            session_aligned_reset=_get_env_val("SESSION_ALIGNED_RESET", False, bool),
            prime_hours_only=_get_env_val("PRIME_HOURS_ONLY", False, bool),
            session_max_loss_usd=_get_opt_float("SESSION_MAX_LOSS_USD"),
            session_profit_target_usd=_get_opt_float("SESSION_PROFIT_TARGET_USD"),
            trailing_arm_usd=_get_opt_float("TRAILING_ARM_USD"),
            trailing_drop_usd=_get_opt_float("TRAILING_DROP_USD"),
            sprint_enabled=_get_env_val("SPRINT_ENABLED", False, bool),
            sprint_id=os.getenv("SPRINT_ID", "sprint_10_to_20"),
            sprint_active_seed_usd=_get_env_val("SPRINT_ACTIVE_SEED_USD", 10.0, float),
            sprint_target_active_usd=_get_env_val("SPRINT_TARGET_ACTIVE_USD", 20.0, float),
            sprint_roll_fraction=_get_env_val("SPRINT_ROLL_FRACTION", 0.985, float),
            sprint_max_stake_usd=_get_env_val("SPRINT_MAX_STAKE_USD", 20.50, float),
            sprint_max_bullets=_get_env_val("SPRINT_MAX_BULLETS", 2, int),
        )


@dataclass
class LiveConfig:
    is_live_requested: bool = False
    live_confirm_token: str = ""
    private_key: str = ""
    funder_address: str = ""
    signature_type: int = 3
    micro_stake_cap_usd: float = 75.0
    live_pre_submit_adverse_drop: float = 0.025
    live_entry_max_attempts: int = 3
    live_entry_retry_cooldown_sec: float = 2.0
    auto_anchor_target_usd: float = 0.0
    live_cells_enabled: bool = False
    live_cells_profile: str = ""
    live_cell_viewer_id: str = ""
    live_cell_source_db: str = ""
    live_cell_default_paused: bool = True

    @classmethod
    def from_env(cls) -> LiveConfig:
        return cls(
            is_live_requested=os.getenv("EXECUTION_MODE", "").lower() == "live",
            live_confirm_token=os.getenv("LIVE_CONFIRM", ""),
            private_key=os.getenv("POLY_PRIVATE_KEY", ""),
            funder_address=os.getenv("POLY_FUNDER_ADDRESS", ""),
            signature_type=_get_env_val("POLY_SIG_TYPE", 3, int),
            micro_stake_cap_usd=_get_env_val("MICRO_STAKE_CAP_USD", 75.0, float),
            live_pre_submit_adverse_drop=_get_env_val("LIVE_PRE_SUBMIT_ADVERSE_DROP", 0.025, float),
            live_entry_max_attempts=_get_env_val("LIVE_ENTRY_MAX_ATTEMPTS", 3, int),
            live_entry_retry_cooldown_sec=_get_env_val("LIVE_ENTRY_RETRY_COOLDOWN_SEC", 2.0, float),
            auto_anchor_target_usd=_get_env_val("AUTO_ANCHOR_TARGET_USD", 0.0, float),
            live_cells_enabled=_get_env_val("LIVE_CELLS_ENABLED", False, bool),
            live_cells_profile=os.getenv("LIVE_CELLS_PROFILE", "").strip(),
            live_cell_viewer_id=os.getenv("LIVE_CELL_VIEWER_ID", "").strip(),
            live_cell_source_db=os.getenv("LIVE_CELL_SOURCE_DB", "").strip(),
            live_cell_default_paused=_get_env_val("LIVE_CELL_DEFAULT_PAUSED", True, bool),
        )

    def is_live_authorized(self) -> bool:
        """Rule 1: Gated behind both --live CLI flag AND LIVE_CONFIRM=YES_I_UNDERSTAND"""
        return self.is_live_requested and self.live_confirm_token == "YES_I_UNDERSTAND"


@dataclass
class DashboardConfig:
    host: str = "127.0.0.1"
    port: int = 8080
    enabled: bool = True
    auth_enabled: bool = False
    auth_username: str = "admin"
    auth_password_hash: str = ""
    auth_pin_hash: str = ""
    auth_session_secret: str = ""

    @classmethod
    def from_env(cls) -> DashboardConfig:
        return cls(
            host=os.getenv("DASHBOARD_HOST", "127.0.0.1"),
            port=_get_env_val("DASHBOARD_PORT", 8080, int),
            enabled=_get_env_val("DASHBOARD_ENABLED", True, bool),
            auth_enabled=_get_env_val("DASHBOARD_AUTH_ENABLED", False, bool),
            auth_username=os.getenv("DASHBOARD_USERNAME", "admin"),
            auth_password_hash=os.getenv("DASHBOARD_PASSWORD_HASH", os.getenv("DASHBOARD_PASSWORD", "")),
            auth_pin_hash=os.getenv("DASHBOARD_ACTION_PIN_HASH", os.getenv("DASHBOARD_PIN", "")),
            auth_session_secret=os.getenv("DASHBOARD_SESSION_SECRET", ""),
        )


@dataclass
class AutoWithdrawConfig:
    enabled: bool = False
    dry_run: bool = True
    to_address: str = ""
    to_chain_id: str = "56"
    to_token_address: str = "0x55d398326f99059fF775485246999027B3197955"
    skim_pct: float = 0.35
    cell_floor_usd: float = 10.00
    min_withdraw_usd: float = 2.00
    max_daily_usd: float = 250.00
    bridge_url: str = "https://bridge.polymarket.com"
    relayer_url: str = "https://relayer-v2.polymarket.com"

    @classmethod
    def from_env(cls) -> AutoWithdrawConfig:
        return cls(
            enabled=_get_env_val("AUTO_WITHDRAW_ENABLED", False, bool),
            dry_run=_get_env_val("AUTO_WITHDRAW_DRY_RUN", True, bool),
            to_address=os.getenv("AUTO_WITHDRAW_TO_ADDRESS", "").strip(),
            to_chain_id=os.getenv("AUTO_WITHDRAW_CHAIN_ID", "56").strip() or "56",
            to_token_address=os.getenv("AUTO_WITHDRAW_TOKEN_ADDRESS", "0x55d398326f99059fF775485246999027B3197955").strip(),
            skim_pct=_get_env_val("AUTO_WITHDRAW_SKIM_PCT", 0.35, float),
            cell_floor_usd=_get_env_val("AUTO_WITHDRAW_CELL_FLOOR_USD", 10.00, float),
            min_withdraw_usd=_get_env_val("AUTO_WITHDRAW_MIN_USD", 2.00, float),
            max_daily_usd=_get_env_val("AUTO_WITHDRAW_MAX_DAILY_USD", 250.00, float),
            bridge_url=os.getenv("AUTO_WITHDRAW_BRIDGE_URL", "https://bridge.polymarket.com").strip(),
            relayer_url=os.getenv("AUTO_WITHDRAW_RELAYER_URL", "https://relayer-v2.polymarket.com").strip(),
        )


@dataclass
class PolybotConfig:
    feeds: FeedsConfig = field(default_factory=FeedsConfig.from_env)
    recorder: RecorderConfig = field(default_factory=RecorderConfig.from_env)
    strategy: StrategyConfig = field(default_factory=StrategyConfig.from_env)
    risk: RiskConfig = field(default_factory=RiskConfig.from_env)
    live: LiveConfig = field(default_factory=LiveConfig.from_env)
    dashboard: DashboardConfig = field(default_factory=DashboardConfig.from_env)
    withdraw: AutoWithdrawConfig = field(default_factory=AutoWithdrawConfig.from_env)

    @classmethod
    def load(cls, config_path: Optional[str | Path] = None, env_file: Optional[str | Path] = None) -> PolybotConfig:
        """Loads configuration from YAML if exists, layered with env vars."""
        target_env = env_file or os.getenv("ENV_FILE")
        if target_env and Path(target_env).exists():
            try:
                from dotenv import load_dotenv
                load_dotenv(dotenv_path=Path(target_env), override=True)
            except ImportError:
                pass
        cfg = cls()
        if config_path:
            p = Path(config_path)
            if p.exists() and yaml:
                with open(p, "r", encoding="utf-8") as f:
                    raw = yaml.safe_load(f) or {}
                # Update dataclasses with yaml contents if provided
                # Environmental variables will still take precedence if instantiated via from_env
        return cfg
