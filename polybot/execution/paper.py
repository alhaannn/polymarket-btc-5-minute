"""
Realistic paper execution engine with latency simulation, taker/maker order types,
slippage checks, and fee deduction.
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Dict, List, Optional, Tuple

from polybot.config import StrategyConfig
from polybot.execution.base import ExecutionEngine, Fill, Order, Position
from polybot.execution.fees import calculate_fee, FeeSchedule
from polybot.feeds.clob_ws import TokenOrderBook

log = logging.getLogger("polybot.execution.paper")


from polybot.execution.ledger import TradeLedger


class PaperExecutionEngine(ExecutionEngine):
    """
    Simulates realistic order execution:
    - 400ms latency buffer (fills against book at t_decision + latency)
    - Taker order book walking with slippage guard
    - Maker limit order resting with trade-through fills and timeout cancellations
    - Complete portfolio position and PnL accounting
    - Persistent SQLite TradeLedger integration
    """

    def __init__(self, config: Optional[StrategyConfig] = None, ledger: Optional[TradeLedger] = None):
        self.config = config or StrategyConfig()
        self.fee_schedule = FeeSchedule(
            taker_rate=self.config.taker_fee_rate,
            maker_rate=self.config.maker_fee_rate,
        )
        self.ledger = ledger or TradeLedger()

        self.pending_orders: List[Order] = []
        self.open_positions: Dict[str, Position] = {}  # slug -> latest Position (backwards-compatible)
        self.open_positions_list: List[Position] = []
        self.settled_positions: List[Position] = []
        self.all_fills: List[Fill] = []
        self.on_order_rejected: Optional[Any] = None

    def submit_order(self, order: Order) -> Order:
        """Enqueue order into the pending execution queue."""
        order.status = "PENDING"
        self.pending_orders.append(order)
        return order

    def cancel_order(self, order_id: str) -> bool:
        for o in self.pending_orders:
            if o.order_id == order_id:
                o.status = "CANCELLED"
                self.pending_orders.remove(o)
                log.info("Cancelled pending order %s", order_id)
                return True
        return False

    def cancel_pending_orders(self) -> int:
        """Cancels all unfilled pending orders upon shutdown while preserving open positions."""
        cancelled = 0
        for o in list(self.pending_orders):
            o.status = "CANCELLED"
            self.pending_orders.remove(o)
            cancelled += 1
        if cancelled > 0:
            log.info("Cancelled %d unfilled pending orders on shutdown", cancelled)
        return cancelled

    def process_pending_orders(
        self,
        current_ts: float,
        books: Dict[str, TokenOrderBook],
    ) -> List[Fill]:
        """
        Process pending orders against current books after simulated latency.
        Called on every tick.
        """
        new_fills: List[Fill] = []

        for order in list(self.pending_orders):
            # Check latency: order must wait latency_ms before filling
            delay_sec = order.latency_ms / 1000.0
            if current_ts < order.created_at_ts + delay_sec:
                continue  # still in transit

            book = books.get(order.side)
            if not book:
                for k, b in books.items():
                    if k.lower() == order.side.lower() or getattr(b, "side", "").lower() == order.side.lower():
                        book = b
                        break

            if not book:
                continue

            opp_side = "Down" if order.side.lower() == "up" else "Up"
            opp_book = books.get(opp_side)
            if not opp_book:
                for k, b in books.items():
                    if k.lower() == opp_side.lower() or getattr(b, "side", "").lower() == opp_side.lower():
                        opp_book = b
                        break

            if order.order_type == "taker":
                fill = self._execute_taker(order, current_ts, book, opp_book=opp_book)
                if fill:
                    new_fills.append(fill)
                elif order.status == "REJECTED":
                    if getattr(self, "on_order_rejected", None):
                        try:
                            self.on_order_rejected(order, getattr(order, "reject_reason", "fill rejected"))
                        except Exception as e:
                            log.error("Error in on_order_rejected callback: %s", e)
                self.pending_orders.remove(order)

            elif order.order_type == "maker":
                fill, should_remove = self._evaluate_maker(order, current_ts, book)
                if fill:
                    new_fills.append(fill)
                if should_remove:
                    self.pending_orders.remove(order)

        return new_fills

    def _execute_taker(
        self,
        order: Order,
        current_ts: float,
        book: TokenOrderBook,
        opp_book: Optional[TokenOrderBook] = None,
    ) -> Optional[Fill]:
        """Execute market/taker order walking the book."""
        if order.action == "BUY":
            opp_bids = opp_book.get_sorted_bids() if opp_book else None
            sim = book.simulate_buy(order.usd_amount, opposing_bids=opp_bids)
            if sim is None:
                order.status = "REJECTED"
                order.reject_reason = f"insufficient depth for {order.slug} {order.side}"
                log.warning("Taker BUY rejected for %s %s: insufficient depth", order.slug, order.side)
                return None

            avg_price, shares, spent = sim
            best_ask = book.best_ask() or avg_price
            slippage = (avg_price - best_ask) / best_ask if best_ask > 0 else 0.0
            strat_name = getattr(self.config, "strategy_name", "")
            ref_price = (
                order.trigger_prob
                if (strat_name == "edge" and order.trigger_prob > 0)
                else order.price
            )
            latency_slippage = (avg_price - ref_price) / ref_price if ref_price > 0 else 0.0
            max_slip = float(self.config.max_slippage)

            if slippage > max_slip or latency_slippage > max_slip:
                worst_slip = max(slippage, latency_slippage)
                order.status = "REJECTED"
                order.reject_reason = (
                    f"slippage {worst_slip * 100.0:.2f}% > max {max_slip * 100.0:.2f}% "
                    f"(ref={ref_price:.3f}->fill={avg_price:.3f})"
                )
                log.warning(
                    "Taker BUY rejected: %s", order.reject_reason
                )
                return None

            drop_limit = float(getattr(self.config, "reject_adverse_price_drop", 0.0) or 0.0)
            if drop_limit > 0 and order.trigger_prob > 0 and (order.trigger_prob - avg_price) > drop_limit + 1e-6:
                order.status = "REJECTED"
                order.reject_reason = (
                    f"adverse drop: fill {avg_price:.3f} < trigger {order.trigger_prob:.3f} - {drop_limit:.3f}"
                )
                log.warning("Taker BUY rejected: %s", order.reject_reason)
                return None

            # Hard Price Ceiling enforcement at fill time (Option B safeguard for reversal strategy)
            if strat_name == "reversal":
                if order.signal_type == "REVERSAL":
                    price_ceil = getattr(self.config, "reversal_price_ceiling", 0.930)
                else:
                    price_ceil = getattr(self.config, "price_ceiling", 0.910)
                if avg_price > price_ceil + 1e-5:
                    order.status = "REJECTED"
                    order.reject_reason = f"fill price {avg_price:.3f} exceeds price ceiling {price_ceil:.3f}"
                    log.warning(
                        "Taker BUY rejected: %s fill price %.3f exceeds price ceiling %.3f (post-latency slip)",
                        order.signal_type, avg_price, price_ceil
                    )
                    return None

            fee = calculate_fee(
                avg_price,
                shares,
                "taker",
                self.fee_schedule,
                is_5m_crypto=bool(getattr(self.config, "use_5m_crypto_fee", False)),
            )

            # Enforce price_min, price_max, and optional minimum net edge after simulated latency for Edge strategy
            if strat_name == "edge":
                p_min = float(getattr(self.config, "price_min", 0.0) or 0.0)
                if p_min > 0 and avg_price < p_min - 1e-5:
                    order.status = "REJECTED"
                    order.reject_reason = f"post-latency fill {avg_price:.3f} < price_min {p_min:.3f}"
                    log.warning("Taker BUY rejected: %s", order.reject_reason)
                    return None
                p_max = float(getattr(self.config, "price_max", 1.0) or 1.0)
                if avg_price > p_max + 1e-5:
                    order.status = "REJECTED"
                    order.reject_reason = f"post-latency fill {avg_price:.3f} > price_max {p_max:.3f}"
                    log.warning("Taker BUY rejected: %s", order.reject_reason)
                    return None
                if bool(getattr(self.config, "enforce_post_latency_edge", True)) and order.model_prob > 0:
                    fee_per_share = (fee / shares) if shares > 0 else 0.0
                    post_edge = order.model_prob - avg_price - fee_per_share
                    req_edge = order.min_edge if order.min_edge > 0 else float(getattr(self.config, "min_edge", 0.0) or 0.0)
                    if post_edge < req_edge - 1e-6:
                        order.status = "REJECTED"
                        order.reject_reason = (
                            f"post-latency edge {post_edge * 100.0:.2f}% < min {req_edge * 100.0:.2f}% "
                            f"(P_cal={order.model_prob:.3f}, fill={avg_price:.3f})"
                        )
                        log.warning("Taker BUY rejected: %s", order.reject_reason)
                        return None
            fill = Fill(
                fill_id=str(uuid.uuid4())[:8],
                order_id=order.order_id,
                slug=order.slug,
                side=order.side,
                action="BUY",
                price=avg_price,
                shares=shares,
                cost_usd=spent,
                fee_usd=fee,
                filled_at_ts=current_ts,
                signal_type=order.signal_type,
                linked_order_id=order.linked_order_id,
                trigger_prob=order.trigger_prob,
                counterpart_prob=order.counterpart_prob,
                data_receipt_ts=order.data_receipt_ts,
            )
            order.status = "FILLED"
            self._record_fill(fill, order)
            log.info(
                "TAKER FILLED BUY %s %s @ %.3f x %.2f shares (cost=$%.2f, fee=$%.3f, lat=%dms)",
                order.slug, order.side, avg_price, shares, spent, fee, order.latency_ms
            )
            return fill

        elif order.action == "SELL":
            # Early exit sell: guard strictly against phantom/unfilled SELLs
            open_pos = self.open_positions.get(order.slug)
            if not open_pos or open_pos.status != "OPEN" or open_pos.side != order.side:
                order.status = "REJECTED"
                order.reject_reason = "no_open_position"
                log.warning(
                    "Taker SELL rejected: no open %s position for %s",
                    order.side, order.slug,
                )
                return None

            sim = book.simulate_sell(order.shares)
            if sim is None:
                order.status = "REJECTED"
                order.reject_reason = "insufficient bid depth"
                log.warning("Taker SELL rejected: insufficient bid depth")
                return None

            avg_price, shares, received = sim
            fee = calculate_fee(
                avg_price,
                shares,
                "taker",
                self.fee_schedule,
                is_5m_crypto=bool(getattr(self.config, "use_5m_crypto_fee", False)),
            )
            fill = Fill(
                fill_id=str(uuid.uuid4())[:8],
                order_id=order.order_id,
                slug=order.slug,
                side=order.side,
                action="SELL",
                price=avg_price,
                shares=shares,
                cost_usd=received,
                fee_usd=fee,
                filled_at_ts=current_ts,
                signal_type=order.signal_type,
                linked_order_id=order.linked_order_id,
                trigger_prob=order.trigger_prob,
                counterpart_prob=order.counterpart_prob,
                data_receipt_ts=order.data_receipt_ts,
            )
            order.status = "FILLED"
            self._record_fill(fill, order)
            log.info(
                "TAKER FILLED SELL %s %s @ %.3f x %.2f shares (rec=$%.2f, fee=$%.3f)",
                order.slug, order.side, avg_price, shares, received, fee
            )
            return fill

        return None

    def is_retryable_entry_miss(self, order: Order, reason: str) -> bool:
        """True ONLY for transient zero-fill INITIAL BUY misses (matching Live's retry policy)."""
        if order.action != "BUY" or order.signal_type != "INITIAL":
            return False
        if order.slug in self.open_positions:
            return False
        if any(f.slug == order.slug and f.action == "BUY" for f in self.all_fills):
            return False
        low = (reason or "").lower()
        # Never unlatch on downward crashes (< price_min or > adverse drop limit)
        if ("adverse drop" in low) or ("< price_min" in low):
            return False
        return any(tok in low for tok in ("slippage", "> price_max", "insufficient depth", "post-latency edge"))

    def _evaluate_maker(
        self,
        order: Order,
        current_ts: float,
        book: TokenOrderBook,
    ) -> Tuple[Optional[Fill], bool]:
        """
        Evaluates resting maker limit order.
        Fills only if market trades through our price (best ask <= our limit price for BUY).
        Cancels after timeout.
        """
        elapsed = current_ts - order.created_at_ts
        if elapsed > self.config.maker_timeout_sec:
            order.status = "CANCELLED"
            log.info("Maker order %s timed out after %.1fs", order.order_id, elapsed)
            return None, True

        # For a BUY maker order resting at limit price:
        # Fills if current best ask <= order.price (sellers sold down into our bid)
        best_ask = book.best_ask()
        if best_ask is not None and best_ask <= order.price:
            shares = order.usd_amount / order.price
            spent = order.usd_amount
            fee = calculate_fee(order.price, shares, "maker", self.fee_schedule)
            fill = Fill(
                fill_id=str(uuid.uuid4())[:8],
                order_id=order.order_id,
                slug=order.slug,
                side=order.side,
                action="BUY",
                price=order.price,
                shares=shares,
                cost_usd=spent,
                fee_usd=fee,
                filled_at_ts=current_ts,
                signal_type=order.signal_type,
                linked_order_id=order.linked_order_id,
                trigger_prob=order.trigger_prob,
                counterpart_prob=order.counterpart_prob,
                data_receipt_ts=order.data_receipt_ts,
            )
            order.status = "FILLED"
            self._record_fill(fill, order)
            log.info(
                "MAKER FILLED BUY %s %s @ %.3f x %.2f shares (fee=$%.3f)",
                order.slug, order.side, order.price, shares, fee
            )
            return fill, True

        return None, False

    def _record_fill(self, fill: Fill, order: Optional[Order] = None) -> None:
        self.all_fills.append(fill)

        if fill.action == "BUY":
            pos_id = str(uuid.uuid4())[:8]
            pos = Position(
                slug=fill.slug,
                side=fill.side,
                shares=fill.shares,
                avg_entry_price=fill.price,
                total_cost_usd=fill.cost_usd,
                total_fees_usd=fill.fee_usd,
                opened_at_ts=fill.filled_at_ts,
                status="OPEN",
                position_id=pos_id,
                order_id=fill.order_id,
                signal_type=fill.signal_type,
                linked_order_id=fill.linked_order_id,
                trigger_prob=fill.trigger_prob,
                counterpart_prob=fill.counterpart_prob,
                data_receipt_ts=fill.data_receipt_ts,
            )
            self.open_positions[fill.slug] = pos
            self.open_positions_list.append(pos)

            try:
                lat = (fill.filled_at_ts - order.created_at_ts) * 1000.0 if order else 0.0
                receipt_ts = order.data_receipt_ts if order and order.data_receipt_ts > 0 else fill.filled_at_ts
                self.ledger.record_trade(
                    order_id=fill.order_id,
                    slug=fill.slug,
                    side=fill.side,
                    action=fill.action,
                    order_type="taker" if (order and order.order_type == "taker") else "maker",
                    signal_type=fill.signal_type,
                    stake_usd=fill.cost_usd,
                    shares=fill.shares,
                    avg_price=fill.price,
                    fee_usd=fill.fee_usd,
                    exec_ts=fill.filled_at_ts,
                    linked_order_id=fill.linked_order_id,
                    trigger_prob=fill.trigger_prob,
                    counterpart_prob=fill.counterpart_prob,
                    data_receipt_ts=receipt_ts,
                    signal_detection_ts=order.created_at_ts if order else fill.filled_at_ts,
                    latency_ms=lat,
                    status="OPEN",
                )
            except Exception as e:
                log.warning("Ledger recording failed: %s", e)

        elif fill.action == "SELL":
            pos = self.open_positions.pop(fill.slug, None)
            if pos:
                if pos in self.open_positions_list:
                    self.open_positions_list.remove(pos)
                pos.status = "CLOSED_EARLY"
                pos.settled_at_ts = fill.filled_at_ts
                pos.payout_usd = fill.cost_usd
                pos.total_fees_usd += fill.fee_usd
                pos.realized_pnl_usd = pos.payout_usd - pos.total_cost_usd - pos.total_fees_usd
                self.settled_positions.append(pos)
                try:
                    self.ledger.settle_order(
                        order_id=pos.order_id,
                        winner="EXIT_EARLY",
                        payout_usd=pos.payout_usd,
                        pnl_usd=pos.realized_pnl_usd,
                        settled_at_ts=fill.filled_at_ts,
                    )
                except Exception as e:
                    log.warning("Ledger settle_order for early exit failed: %s", e)

    def settle_window_all(self, slug: str, winner: str, settle_ts: float) -> List[Position]:
        """Settle all open position(s) for a window slug upon market resolution."""
        positions_to_settle = [p for p in self.open_positions_list if p.slug == slug and p.status == "OPEN"]

        if not positions_to_settle and slug in self.open_positions:
            pos = self.open_positions.get(slug)
            if pos and pos.status == "OPEN":
                positions_to_settle.append(pos)

        if not positions_to_settle:
            return []

        try:
            self.ledger.settle_slug(slug, winner, settle_ts)
        except Exception as e:
            log.warning("Ledger settlement failed for %s: %s", slug, e)

        settled_list = []
        for pos in positions_to_settle:
            is_win = (winner == pos.side)
            payout = pos.shares if is_win else 0.0
            pnl = payout - pos.total_cost_usd - pos.total_fees_usd

            pos.status = "SETTLED"
            pos.settled_at_ts = settle_ts
            pos.settle_winner = winner
            pos.payout_usd = round(payout, 4)
            pos.realized_pnl_usd = round(pnl, 4)

            self.settled_positions.append(pos)
            if pos in self.open_positions_list:
                self.open_positions_list.remove(pos)

            log.info(
                "SETTLED %s position=%s (%s) winner=%s payout=$%.2f PnL=$%+.2f",
                slug, pos.side, pos.signal_type, winner, payout, pnl
            )
            settled_list.append(pos)

        self.open_positions.pop(slug, None)
        return settled_list

    def settle_window(self, slug: str, winner: str, settle_ts: float) -> Optional[Position]:
        """Settle open position(s) upon market resolution, returning the primary/last settled position."""
        settled = self.settle_window_all(slug, winner, settle_ts)
        return settled[-1] if settled else None

    def get_open_exposure(self) -> float:
        """Returns total USD cost of all currently open positions."""
        return sum(p.total_cost_usd for p in self.open_positions_list if p.status == "OPEN")

    def get_total_realized_pnl(self) -> float:
        return sum(p.realized_pnl_usd for p in self.settled_positions)
