"""
Historical event-driven backtesting engine.
Replays recorded ticks through the shared strategy and paper execution modules.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from polybot.backtest.loader import WindowData
from polybot.config import PolybotConfig, StrategyConfig
from polybot.execution.base import Order
from polybot.execution.paper import PaperExecutionEngine
from polybot.feeds.clob_ws import TokenOrderBook
from polybot.feeds.health import FeedHealthTracker
from polybot.strategy import BaseStrategy, EdgeStrategy, LegacyStrategy

log = logging.getLogger("polybot.backtest.engine")


@dataclass
class BacktestTrade:
    slug: str
    side: str
    action: str
    order_type: str
    entry_price: float
    shares: float
    cost_usd: float
    fee_usd: float
    elapsed_sec: float
    model_prob: float
    expected_edge: float
    z_score: float
    vol_regime: str  # "low", "medium", "high"
    hour_of_day: int  # 0 - 23 UTC
    winner: str
    is_win: bool
    payout_usd: float
    pnl_usd: float


class _NullLedger:
    """In-memory no-op ledger so offline backtests never write to data/paper_ledger.db."""

    def record_trade(self, *args: Any, **kwargs: Any) -> None:
        return None

    def settle_order(self, *args: Any, **kwargs: Any) -> None:
        return None

    def settle_slug(self, *args: Any, **kwargs: Any) -> None:
        return None


class BacktestEngine:
    """Replays historical windows using the production strategy and execution engine."""

    def __init__(self, config: Optional[PolybotConfig] = None):
        self.config = config or PolybotConfig()
        self.execution = PaperExecutionEngine(self.config.strategy, ledger=_NullLedger())

    def run(
        self,
        windows: List[WindowData],
        strategy: Optional[BaseStrategy] = None,
    ) -> List[BacktestTrade]:
        """Runs the backtest across all provided historical windows."""
        strat = strategy or (
            LegacyStrategy(self.config.strategy)
            if self.config.strategy.strategy_name == "legacy"
            else EdgeStrategy(self.config.strategy)
        )

        completed_trades: List[BacktestTrade] = []

        for win in windows:
            if not win.winner or win.strike_price_K <= 0:
                continue  # Skip windows without settlement resolution or valid strike K

            trades = self._run_window(win, strat)
            completed_trades.extend(trades)

        return completed_trades

    @staticmethod
    def _cancel_stale_maker_orders(
        execution: PaperExecutionEngine,
        strat: BaseStrategy,
        spot: float,
        ts: float,
        health: FeedHealthTracker,
    ) -> None:
        """Cancels resting maker BUY bids if calibrated fair probability drops below bid + min_edge."""
        if not execution.pending_orders or not isinstance(strat, EdgeStrategy):
            return
        eff_spot, locked_twap = strat._effective_spot_and_twap(spot, ts, health)
        time_left = max(0.0, 300.0 - (ts - strat.window_start))
        vol_per_sec = strat.ewma_vol.get_short_vol_per_sec()
        req_edge = strat.get_dynamic_min_edge(time_left)
        for order in list(execution.pending_orders):
            if order.order_type == "maker" and order.action == "BUY":
                m_out = strat._compute_side_model(eff_spot, time_left, vol_per_sec, order.side, locked_twap)
                if m_out.p_calibrated < order.price + req_edge:
                    execution.cancel_order(order.order_id)

    def _run_window(self, win: WindowData, strat: BaseStrategy) -> List[BacktestTrade]:
        window_trades: List[BacktestTrade] = []
        self.execution.pending_orders.clear()
        prev_settled_idx = len(self.execution.settled_positions)

        # Reset strategy and execution engine for this window
        strat.reset_window(win.window_start, win.strike_price_K)
        health = FeedHealthTracker(
            max_staleness_sec=self.config.feeds.max_feed_staleness_sec,
            max_divergence_pct=self.config.feeds.max_divergence_pct,
        )

        books: Dict[str, TokenOrderBook] = {
            "Up": TokenOrderBook(win.tokens.get("Up", "up_token")),
            "Down": TokenOrderBook(win.tokens.get("Down", "down_token")),
        }
        token_to_side = {
            win.tokens.get("Up", "up_token"): "Up",
            win.tokens.get("Down", "down_token"): "Down",
        }

        current_btc_price = win.strike_price_K
        last_signal = None

        # Determine hour of day (UTC)
        gm_time = time.gmtime(win.window_start)
        hour_of_day = gm_time.tm_hour

        for event in win.events:
            ts = event.timestamp_sec
            eval_tick = False

            if event.event_type == "chainlink":
                price = float(event.payload.get("price", 0.0))
                if price > 0:
                    current_btc_price = price
                    health.record_tick("chainlink", price, int(ts * 1000), now_ts=ts)
                    eval_tick = True

            elif event.event_type == "chainlink_twap":
                pass  # Loaded for empirical calibration; live/TWAP model computes [240..300] running mean from spot

            elif event.event_type == "binance":
                price = float(event.payload.get("price", 0.0))
                if price > 0:
                    health.record_tick("binance", price, int(ts * 1000), now_ts=ts)
                    if getattr(strat.config, "prefer_binance_spot", False):
                        if current_btc_price <= 0:
                            current_btc_price = price
                        eval_tick = True

            elif event.event_type == "market":
                self._apply_market_event(event.payload.get("raw", {}), books, token_to_side, ts=ts)
                eval_tick = True

            if eval_tick and current_btc_price > 0:
                self._cancel_stale_maker_orders(self.execution, strat, current_btc_price, ts, health)

            # Process pending simulated orders (fills after latency_ms)
            self.execution.process_pending_orders(ts, books)

            # Evaluate strategy on price/book ticks
            if eval_tick and current_btc_price > 0 and (not getattr(strat, "has_traded", False) or getattr(strat.config, "early_exit", False)):
                sig = strat.on_tick(current_btc_price, ts, books, health)
                if sig:
                    if sig.action == "BUY":
                        last_signal = sig
                    order = Order(
                        order_id=f"bt-{int(ts * 1000)}",
                        slug=win.slug,
                        side=sig.side,
                        action=sig.action,
                        order_type=sig.order_type,
                        price=sig.price,
                        usd_amount=sig.cost_usd if sig.action == "BUY" else self.config.strategy.stake_usd,
                        shares=sig.shares,
                        created_at_ts=ts,
                        latency_ms=self.config.strategy.latency_ms,
                        signal_type=sig.signal_type,
                        trigger_prob=sig.trigger_prob,
                        counterpart_prob=sig.counterpart_prob,
                    )
                    self.execution.submit_order(order)

        # Process any remaining orders up to window end and clear any unfilled maker remnants
        self.execution.process_pending_orders(win.window_end, books)
        self.execution.pending_orders.clear()

        # Settle positions for this window (covers both held positions and early exits)
        self.execution.settle_window(win.slug, winner=win.winner, settle_ts=win.window_end)
        window_settled = [
            p for p in self.execution.settled_positions[prev_settled_idx:]
            if p.slug == win.slug
        ]
        settled_pos = window_settled[-1] if window_settled else None
        if settled_pos and last_signal:
            # Classify volatility regime
            vol_per_sec = getattr(strat, "ewma_vol", None)
            vol_val = vol_per_sec.get_short_vol_per_sec() if vol_per_sec else 0.0001
            if vol_val < 0.0001:
                vol_regime = "low"
            elif vol_val < 0.0003:
                vol_regime = "medium"
            else:
                vol_regime = "high"

            is_win = (settled_pos.realized_pnl_usd > 0) if settled_pos.status == "CLOSED_EARLY" else (win.winner == settled_pos.side)
            bt_trade = BacktestTrade(
                slug=win.slug,
                side=settled_pos.side,
                action="BUY",
                order_type=last_signal.order_type,
                entry_price=settled_pos.avg_entry_price,
                shares=settled_pos.shares,
                cost_usd=settled_pos.total_cost_usd,
                fee_usd=settled_pos.total_fees_usd,
                elapsed_sec=last_signal.elapsed_sec,
                model_prob=last_signal.model_prob,
                expected_edge=last_signal.expected_edge,
                z_score=getattr(last_signal, "z_score", 0.0),
                vol_regime=vol_regime,
                hour_of_day=hour_of_day,
                winner=win.winner,
                is_win=is_win,
                payout_usd=settled_pos.payout_usd,
                pnl_usd=settled_pos.realized_pnl_usd,
            )
            window_trades.append(bt_trade)

        return window_trades

    def _apply_market_event(
        self,
        raw: Any,
        books: Dict[str, TokenOrderBook],
        token_to_side: Dict[str, str],
        ts: Optional[float] = None,
    ) -> None:
        if isinstance(raw, list):
            # Snapshot
            for item in raw:
                if isinstance(item, dict):
                    aid = item.get("asset_id")
                    side = token_to_side.get(aid)
                    if side and side in books:
                        books[side].apply_snapshot(item.get("bids", []), item.get("asks", []), ts=ts)
        elif isinstance(raw, dict):
            if raw.get("event_type") == "book" or ("bids" in raw and "asks" in raw and raw.get("asset_id")):
                aid = raw.get("asset_id")
                side = token_to_side.get(aid)
                if side and side in books:
                    books[side].apply_snapshot(raw.get("bids", []), raw.get("asks", []), ts=ts)
            # Delta
            for chg in raw.get("price_changes", []):
                aid = chg.get("asset_id")
                side = token_to_side.get(aid)
                if side and side in books:
                    p = float(chg.get("price", 0.0))
                    s = float(chg.get("size", 0.0))
                    books[side].apply_delta(p, s, chg.get("side", ""), ts=ts)
