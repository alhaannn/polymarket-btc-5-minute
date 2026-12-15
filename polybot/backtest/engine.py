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

    def __init__(self, config: Optional[PolybotConfig] = None, eval_interval_sec: float = 0.25):
        self.config = config or PolybotConfig()
        self.execution = PaperExecutionEngine(self.config.strategy, ledger=_NullLedger())
        self.eval_interval_sec = max(0.0, float(eval_interval_sec))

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

            trades = self.run_batch_window(win, [(self, strat)])[0]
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

    @classmethod
    def run_batch_window(
        cls,
        win: WindowData,
        runs: List[Tuple["BacktestEngine", BaseStrategy]],
    ) -> List[List[BacktestTrade]]:
        """Replays one window once across shared feeds/books and steps multiple (engine, strategy) pairs."""
        results: List[List[BacktestTrade]] = [[] for _ in runs]
        if not runs or not win.winner or win.strike_price_K <= 0:
            return results

        base_cfg = runs[0][0].config
        health = FeedHealthTracker(
            max_staleness_sec=base_cfg.feeds.max_feed_staleness_sec,
            max_divergence_pct=base_cfg.feeds.max_divergence_pct,
        )
        books: Dict[str, TokenOrderBook] = {
            "Up": TokenOrderBook(win.tokens.get("Up", "up_token")),
            "Down": TokenOrderBook(win.tokens.get("Down", "down_token")),
        }
        token_to_side = {
            win.tokens.get("Up", "up_token"): "Up",
            win.tokens.get("Down", "down_token"): "Down",
        }

        prev_settled_indices: List[int] = []
        prev_reject_handlers: List[Optional[Any]] = []
        last_signals: List[Optional[Any]] = [None for _ in runs]
        last_eval_ts: List[float] = [-1.0 for _ in runs]
        cur_ts_ref = [float(win.window_start)]
        for eng, strat in runs:
            eng.execution.pending_orders.clear()
            prev_settled_indices.append(len(eng.execution.settled_positions))
            prev_reject_handlers.append(eng.execution.on_order_rejected)

            def _make_reject_cb(s: BaseStrategy):
                def _on_rej(rej_order: Order, _reason: str) -> None:
                    if hasattr(s, "on_order_rejected"):
                        s.on_order_rejected(rej_order.signal_type, cooldown_sec=1.0, current_ts=cur_ts_ref[0])
                    elif hasattr(s, "clear_unfilled_position") and rej_order.action == "BUY":
                        s.clear_unfilled_position()
                return _on_rej

            eng.execution.on_order_rejected = _make_reject_cb(strat)
            strat.reset_window(win.window_start, win.strike_price_K)

        current_btc_price = win.strike_price_K
        hour_of_day = time.gmtime(win.window_start).tm_hour

        try:
            for event in win.events:
                ts = event.timestamp_sec
                cur_ts_ref[0] = ts
                ev_type = event.event_type

                if ev_type == "chainlink":
                    price = float(event.payload.get("price", 0.0))
                    if price > 0:
                        current_btc_price = price
                        health.record_tick("chainlink", price, int(ts * 1000), now_ts=ts)
                elif ev_type == "chainlink_twap":
                    continue
                elif ev_type == "binance":
                    price = float(event.payload.get("price", 0.0))
                    if price > 0:
                        health.record_tick("binance", price, int(ts * 1000), now_ts=ts)
                        if current_btc_price <= 0:
                            current_btc_price = price
                elif ev_type == "market":
                    cls._apply_market_event_static(event.payload.get("raw", {}), books, token_to_side, ts=ts)

                if current_btc_price <= 0:
                    continue

                for idx, (eng, strat) in enumerate(runs):
                    due = (ts - last_eval_ts[idx]) >= eng.eval_interval_sec
                    is_price_trigger = (ev_type == "chainlink") or (
                        ev_type == "binance" and getattr(strat.config, "prefer_binance_spot", False) and due
                    )
                    has_pending = bool(eng.execution.pending_orders)
                    if not (due or is_price_trigger or has_pending):
                        continue
                    last_eval_ts[idx] = ts

                    if has_pending:
                        cls._cancel_stale_maker_orders(eng.execution, strat, current_btc_price, ts, health)
                        eng.execution.process_pending_orders(ts, books)
                        if (
                            isinstance(strat, EdgeStrategy)
                            and strat.has_traded
                            and last_signals[idx] is not None
                            and last_signals[idx].order_type == "maker"
                            and not eng.execution.pending_orders
                            and win.slug not in eng.execution.open_positions
                            and len(eng.execution.settled_positions) == prev_settled_indices[idx]
                        ):
                            # Unfilled maker bid timed out or cancelled before fill -> allow re-quoting
                            strat.has_traded = False
                            strat.active_position = None
                            last_signals[idx] = None

                    if (
                        (not getattr(strat, "has_traded", False))
                        or getattr(strat.config, "early_exit", False)
                        or getattr(strat.config, "trailing_prob_stop", False)
                    ):
                        sig = strat.on_tick(current_btc_price, ts, books, health)
                        if sig:
                            if sig.action == "BUY":
                                last_signals[idx] = sig
                            order = Order(
                                order_id=f"bt-{idx}-{int(ts * 1000)}",
                                slug=win.slug,
                                side=sig.side,
                                action=sig.action,
                                order_type=sig.order_type,
                                price=sig.price,
                                usd_amount=sig.cost_usd if sig.action == "BUY" else eng.config.strategy.stake_usd,
                                shares=sig.shares,
                                created_at_ts=ts,
                                latency_ms=eng.config.strategy.latency_ms,
                                signal_type=sig.signal_type,
                                trigger_prob=sig.trigger_prob,
                                counterpart_prob=sig.counterpart_prob,
                                model_prob=sig.model_prob,
                                min_edge=float(getattr(eng.config.strategy, "min_edge", 0.0) or 0.0),
                            )
                            eng.execution.submit_order(order)

            cur_ts_ref[0] = float(win.window_end)
            for idx, (eng, strat) in enumerate(runs):
                eng.execution.process_pending_orders(win.window_end, books)
                eng.execution.pending_orders.clear()
                eng.execution.settle_window(win.slug, winner=win.winner, settle_ts=win.window_end)

                window_settled = [
                    p for p in eng.execution.settled_positions[prev_settled_indices[idx]:]
                    if p.slug == win.slug
                ]
                settled_pos = window_settled[-1] if window_settled else None
                last_signal = last_signals[idx]
                if settled_pos and last_signal:
                    vol_per_sec = getattr(strat, "ewma_vol", None)
                    vol_val = vol_per_sec.get_short_vol_per_sec() if vol_per_sec else 0.0001
                    vol_regime = "low" if vol_val < 0.0001 else ("medium" if vol_val < 0.0003 else "high")
                    is_win = (settled_pos.realized_pnl_usd > 0) if settled_pos.status == "CLOSED_EARLY" else (win.winner == settled_pos.side)
                    results[idx].append(BacktestTrade(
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
                    ))
        finally:
            for (eng, _), handler in zip(runs, prev_reject_handlers):
                eng.execution.on_order_rejected = handler
        return results

    def _run_window(self, win: WindowData, strat: BaseStrategy) -> List[BacktestTrade]:
        return self.run_batch_window(win, [(self, strat)])[0]

    @staticmethod
    def _apply_market_event_static(
        raw: Any,
        books: Dict[str, TokenOrderBook],
        token_to_side: Dict[str, str],
        ts: Optional[float] = None,
    ) -> None:
        if isinstance(raw, list):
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
            for chg in raw.get("price_changes", []):
                aid = chg.get("asset_id")
                side = token_to_side.get(aid)
                if side and side in books:
                    p = float(chg.get("price", 0.0))
                    s = float(chg.get("size", 0.0))
                    books[side].apply_delta(p, s, chg.get("side", ""), ts=ts)

    def _apply_market_event(
        self,
        raw: Any,
        books: Dict[str, TokenOrderBook],
        token_to_side: Dict[str, str],
        ts: Optional[float] = None,
    ) -> None:
        self._apply_market_event_static(raw, books, token_to_side, ts=ts)
