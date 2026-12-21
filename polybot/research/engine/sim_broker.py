"""
Realistic Polymarket CLOB Simulation Broker (`SimBroker`).

Models:
- `latency_ms` queue delay (default 400.0ms)
- L2 Top-5 ask/bid walking via `TokenOrderBook` (all-or-nothing parity OR partial-fill mode)
- Polymarket `$1.00` minimum BUY order floor & `$0.01` maker tick rounding
- Dynamic 5m crypto taker fee (`0.07 * p * (1 - p)` formula via `calculate_polymarket_5m_crypto_fee`)
- Conservative `R14_Maker` trade-through check explicitly tagged `MAKER_QUEUE_ESTIMATED`
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from polybot.execution.fees import calculate_polymarket_5m_crypto_fee
from polybot.feeds.clob_ws import TokenOrderBook


@dataclass
class SimOrder:
    order_id: str
    window_start: int
    side: str  # "Up" | "Down"
    action: str  # "BUY" | "SELL"
    order_type: str  # "taker" | "maker"
    price: float
    usd_amount: float
    shares: float
    created_at_ts: float
    latency_ms: float = 400.0
    model_prob: float = 0.0
    expected_edge: float = 0.0
    z_score: float = 0.0
    entry_er_120s: float = 0.50
    status: str = "PENDING"
    reject_reason: str = ""


@dataclass
class SimPosition:
    window_start: int
    side: str
    order_type: str
    entry_price: float
    shares: float
    cost_usd: float
    entry_fee_usd: float
    opened_at_ts: float
    entry_model_prob: float
    expected_edge: float
    z_score: float
    peak_post_entry_prob: float
    fill_caveat: str = ""
    slippage_cents: float = 0.0
    status: str = "OPEN"  # "OPEN" | "CLOSED_EARLY" | "SETTLED"
    exit_price: Optional[float] = None
    exit_fee_usd: float = 0.0
    payout_usd: float = 0.0
    pnl_usd: float = 0.0
    settled_at_ts: float = 0.0
    exit_rule_id: str = ""
    entry_er_120s: float = 0.50
    adverse_cross_ticks: int = 0
    adverse_cross_start_ts: Optional[float] = None
    bid_stop_start_ts: Optional[float] = None
    r46_persist_start_ts: Optional[float] = None


def enforce_sub_initial_base_bet(
    equity_usd: float,
    initial_equity_usd: float,
    candidate_stake_usd: float,
    base_stake_usd: float = 1.00,
    min_order_usd: float = 1.00,
    sub_initial_base_bet: bool = True,
) -> float:
    """
    Small-account ($10) sizing guard: continues taking `base_stake_usd` ($1.00) base
    bets whenever equity drops below `initial_equity_usd` ($10.00) while remaining >= $1.00,
    and respects compounding sizing once equity scales >= `initial_equity_usd`.
    """
    eq = float(equity_usd)
    floor = max(float(min_order_usd), float(base_stake_usd))
    if eq + 1e-9 < floor:
        return 0.0
    if sub_initial_base_bet and (eq + 1e-9) < float(initial_equity_usd):
        return round(min(eq, float(base_stake_usd)), 2)
    if float(candidate_stake_usd) <= 0.0:
        return 0.0
    return round(min(eq, max(floor, float(candidate_stake_usd))), 2)


def _simulate_buy_tuples(
    asks: Sequence[Tuple[float, float]],
    usd: float,
    opposing_bids: Optional[Sequence[Tuple[float, float]]] = None,
) -> Optional[Tuple[float, float, float]]:
    """Zero-allocation equivalent of `TokenOrderBook.simulate_buy` over sorted tuple ladders."""
    if not asks and opposing_bids:
        asks = sorted(
            [(round(1.0 - p, 4), s) for p, s in opposing_bids if round(1.0 - p, 4) > 0],
            key=lambda x: x[0],
        )
    if not asks or usd <= 0:
        return None
    remaining = usd
    shares = 0.0
    spent = 0.0
    for price, size in asks:
        if price <= 0:
            continue
        level_usd = price * size
        take_usd = min(remaining, level_usd)
        shares += take_usd / price
        spent += take_usd
        remaining -= take_usd
        if remaining <= 1e-9:
            break
    if remaining > 1e-6 or shares <= 0:
        return None
    return spent / shares, shares, spent


def _partial_walk_asks_tuples(
    asks: Sequence[Tuple[float, float]],
    target_usd: float,
    opposing_bids: Optional[Sequence[Tuple[float, float]]],
    min_order_usd: float = 1.00,
) -> Optional[Tuple[float, float, float]]:
    """Walk sorted ask tuples allowing partial fills down to `min_order_usd`."""
    if not asks and opposing_bids:
        asks = sorted(
            [(round(1.0 - p, 4), s) for p, s in opposing_bids if round(1.0 - p, 4) > 0],
            key=lambda x: x[0],
        )
    if not asks or target_usd < min_order_usd:
        return None
    rem = float(target_usd)
    shares = 0.0
    spent = 0.0
    for p, s in asks:
        if p <= 0 or s <= 0:
            continue
        take_usd = min(rem, p * s)
        shares += take_usd / p
        spent += take_usd
        rem -= take_usd
        if rem <= 1e-9:
            break
    if spent < min_order_usd or shares <= 0:
        return None
    return spent / shares, shares, spent


def _simulate_sell_tuples(
    bids: Sequence[Tuple[float, float]],
    shares_to_sell: float,
) -> Optional[Tuple[float, float, float]]:
    """Zero-allocation equivalent of `TokenOrderBook.simulate_sell` over sorted bid tuples."""
    if not bids or shares_to_sell <= 0:
        return None
    remaining_shares = shares_to_sell
    usd_received = 0.0
    shares_sold = 0.0
    for price, size in bids:
        take_shares = min(remaining_shares, size)
        usd_received += take_shares * price
        shares_sold += take_shares
        remaining_shares -= take_shares
        if remaining_shares <= 1e-9:
            break
    if remaining_shares > 1e-6 or shares_sold <= 0:
        return None
    return usd_received / shares_sold, shares_sold, usd_received


def _partial_walk_asks(
    book: TokenOrderBook,
    target_usd: float,
    opp_book: Optional[TokenOrderBook],
    min_order_usd: float = 1.00,
) -> Optional[Tuple[float, float, float]]:
    """Walk ask levels allowing partial fills down to `min_order_usd` if full depth is unavailable."""
    asks = list(book.get_sorted_asks())
    if not asks and opp_book is not None:
        asks = [(round(1.0 - p, 4), s) for p, s in opp_book.get_sorted_bids() if round(1.0 - p, 4) > 0]
        asks.sort(key=lambda x: x[0])
    if not asks or target_usd < min_order_usd:
        return None
    rem = float(target_usd)
    shares = 0.0
    spent = 0.0
    for p, s in asks:
        if p <= 0 or s <= 0:
            continue
        take_usd = min(rem, p * s)
        shares += take_usd / p
        spent += take_usd
        rem -= take_usd
        if rem <= 1e-9:
            break
    if spent < min_order_usd or shares <= 0:
        return None
    return spent / shares, shares, spent


class SimBroker:
    """Realistic tick-level order matching & binary settlement broker for research runs."""

    def __init__(
        self,
        latency_ms: float = 400.0,
        max_slippage: float = 0.035,
        maker_timeout_sec: float = 6.0,
        min_order_usd: float = 1.00,
        allow_partial_fills: bool = False,
        use_5m_crypto_fee: bool = True,
    ):
        self.latency_ms = float(latency_ms)
        self.max_slippage = float(max_slippage)
        self.maker_timeout_sec = float(maker_timeout_sec)
        self.min_order_usd = float(min_order_usd)
        self.allow_partial_fills = bool(allow_partial_fills)
        self.use_5m_crypto_fee = bool(use_5m_crypto_fee)

        self.pending_orders: List[SimOrder] = []
        self.open_position: Optional[SimPosition] = None
        self.rejected_count: int = 0
        self.rejection_reasons: Dict[str, int] = {}
        self.last_rejection_ts: float = -1e12

    def reset_window(self) -> None:
        self.pending_orders.clear()
        self.open_position = None
        self.last_rejection_ts = -1e12

    def submit_order(self, order: SimOrder) -> None:
        order.status = "PENDING"
        self.pending_orders.append(order)

    def _record_rejection(self, order: SimOrder, reason: str, current_ts: float) -> None:
        order.status = "REJECTED"
        order.reject_reason = reason
        self.rejected_count += 1
        self.rejection_reasons[reason] = self.rejection_reasons.get(reason, 0) + 1
        self.last_rejection_ts = current_ts

    def process_pending(
        self,
        current_ts: float,
        books: Dict[str, TokenOrderBook],
        last_trade_prices: Optional[Dict[str, float]] = None,
    ) -> Optional[SimPosition]:
        """Process queued orders respecting 400ms latency delay & book liquidity."""
        filled_pos: Optional[SimPosition] = None

        for order in list(self.pending_orders):
            if current_ts < order.created_at_ts + (order.latency_ms / 1000.0):
                continue

            book = books.get(order.side)
            opp_side = "Down" if order.side == "Up" else "Up"
            opp_book = books.get(opp_side)
            if not book:
                continue

            if order.action == "BUY":
                if order.usd_amount < self.min_order_usd:
                    self._record_rejection(order, "below_min_order_usd", current_ts)
                    self.pending_orders.remove(order)
                    continue

                if order.order_type == "taker":
                    opp_bids = opp_book.get_sorted_bids() if opp_book else None
                    sim = (
                        _partial_walk_asks(book, order.usd_amount, opp_book, self.min_order_usd)
                        if self.allow_partial_fills
                        else book.simulate_buy(order.usd_amount, opposing_bids=opp_bids)
                    )
                    if sim is None:
                        self._record_rejection(order, "insufficient_depth", current_ts)
                        self.pending_orders.remove(order)
                        continue

                    avg_price, shares, spent = sim
                    best_ask = book.best_ask() or avg_price
                    slip_ratio = (avg_price - best_ask) / best_ask if best_ask > 0 else 0.0
                    if slip_ratio > self.max_slippage:
                        self._record_rejection(order, "slippage_exceeded", current_ts)
                        self.pending_orders.remove(order)
                        continue

                    fee = calculate_polymarket_5m_crypto_fee(shares, avg_price) if self.use_5m_crypto_fee else 0.0
                    order.status = "FILLED"
                    self.open_position = SimPosition(
                        window_start=order.window_start,
                        side=order.side,
                        order_type="taker",
                        entry_price=avg_price,
                        shares=shares,
                        cost_usd=spent,
                        entry_fee_usd=fee,
                        opened_at_ts=current_ts,
                        entry_model_prob=order.model_prob,
                        expected_edge=order.expected_edge,
                        z_score=order.z_score,
                        peak_post_entry_prob=order.model_prob,
                        slippage_cents=(avg_price - order.price) * 100.0,
                        entry_er_120s=order.entry_er_120s,
                    )
                    filled_pos = self.open_position
                    self.pending_orders.remove(order)

                elif order.order_type == "maker":
                    elapsed_pending = current_ts - order.created_at_ts
                    if elapsed_pending > self.maker_timeout_sec:
                        order.status = "CANCELLED"
                        self.pending_orders.remove(order)
                        continue

                    ba = book.best_ask()
                    ltp = (last_trade_prices or {}).get(order.side, math.nan)
                    crossed_ask = ba is not None and ba <= order.price
                    traded_through = math.isfinite(ltp) and ltp > 0 and ltp <= round(order.price - 0.01, 2)
                    if crossed_ask or traded_through:
                        fill_px = round(order.price, 2)
                        shares = order.usd_amount / fill_px
                        order.status = "FILLED"
                        self.open_position = SimPosition(
                            window_start=order.window_start,
                            side=order.side,
                            order_type="maker",
                            entry_price=fill_px,
                            shares=shares,
                            cost_usd=order.usd_amount,
                            entry_fee_usd=0.0,
                            opened_at_ts=current_ts,
                            entry_model_prob=order.model_prob,
                            expected_edge=order.expected_edge,
                            z_score=order.z_score,
                            peak_post_entry_prob=order.model_prob,
                            fill_caveat="MAKER_QUEUE_ESTIMATED",
                            entry_er_120s=order.entry_er_120s,
                        )
                        filled_pos = self.open_position
                        self.pending_orders.remove(order)

            elif order.action == "SELL" and self.open_position and self.open_position.status == "OPEN":
                sim = book.simulate_sell(self.open_position.shares)
                if sim is None:
                    self._record_rejection(order, "insufficient_bid_depth_exit", current_ts)
                    self.pending_orders.remove(order)
                    continue
                avg_exit, _, received = sim
                exit_fee = calculate_polymarket_5m_crypto_fee(self.open_position.shares, avg_exit) if self.use_5m_crypto_fee else 0.0
                pos = self.open_position
                pos.status = "CLOSED_EARLY"
                pos.exit_price = avg_exit
                pos.exit_fee_usd = exit_fee
                pos.payout_usd = round(received, 4)
                pos.pnl_usd = round(received - pos.cost_usd - pos.entry_fee_usd - exit_fee, 4)
                pos.settled_at_ts = current_ts
                order.status = "FILLED"
                self.pending_orders.remove(order)
                filled_pos = pos

        return filled_pos

    def has_ready_pending(self, current_ts: float) -> bool:
        """Fast check avoiding orderbook extraction while orders sit inside the 400ms latency window."""
        for order in self.pending_orders:
            if current_ts >= order.created_at_ts + (order.latency_ms / 1000.0):
                return True
        return False

    def process_pending_tuples(
        self,
        current_ts: float,
        up_bids: Sequence[Tuple[float, float]],
        up_asks: Sequence[Tuple[float, float]],
        down_bids: Sequence[Tuple[float, float]],
        down_asks: Sequence[Tuple[float, float]],
        up_ltp: float = math.nan,
        down_ltp: float = math.nan,
    ) -> Optional[SimPosition]:
        """Zero-allocation equivalent of `process_pending()` using pre-sorted price-size tuple ladders."""
        filled_pos: Optional[SimPosition] = None

        for order in list(self.pending_orders):
            if current_ts < order.created_at_ts + (order.latency_ms / 1000.0):
                continue

            if order.side == "Up":
                side_bids, side_asks = up_bids, up_asks
                opp_bids = down_bids
                ltp = up_ltp
            elif order.side == "Down":
                side_bids, side_asks = down_bids, down_asks
                opp_bids = up_bids
                ltp = down_ltp
            else:
                continue

            if order.action == "BUY":
                if order.usd_amount < self.min_order_usd:
                    self._record_rejection(order, "below_min_order_usd", current_ts)
                    self.pending_orders.remove(order)
                    continue

                if order.order_type == "taker":
                    sim = (
                        _partial_walk_asks_tuples(side_asks, order.usd_amount, opp_bids, self.min_order_usd)
                        if self.allow_partial_fills
                        else _simulate_buy_tuples(side_asks, order.usd_amount, opposing_bids=opp_bids)
                    )
                    if sim is None:
                        self._record_rejection(order, "insufficient_depth", current_ts)
                        self.pending_orders.remove(order)
                        continue

                    avg_price, shares, spent = sim
                    best_ask = side_asks[0][0] if side_asks else avg_price
                    slip_ratio = (avg_price - best_ask) / best_ask if best_ask > 0 else 0.0
                    if slip_ratio > self.max_slippage:
                        self._record_rejection(order, "slippage_exceeded", current_ts)
                        self.pending_orders.remove(order)
                        continue

                    fee = calculate_polymarket_5m_crypto_fee(shares, avg_price) if self.use_5m_crypto_fee else 0.0
                    order.status = "FILLED"
                    self.open_position = SimPosition(
                        window_start=order.window_start,
                        side=order.side,
                        order_type="taker",
                        entry_price=avg_price,
                        shares=shares,
                        cost_usd=spent,
                        entry_fee_usd=fee,
                        opened_at_ts=current_ts,
                        entry_model_prob=order.model_prob,
                        expected_edge=order.expected_edge,
                        z_score=order.z_score,
                        peak_post_entry_prob=order.model_prob,
                        slippage_cents=(avg_price - order.price) * 100.0,
                        entry_er_120s=order.entry_er_120s,
                    )
                    filled_pos = self.open_position
                    self.pending_orders.remove(order)

                elif order.order_type == "maker":
                    elapsed_pending = current_ts - order.created_at_ts
                    if elapsed_pending > self.maker_timeout_sec:
                        order.status = "CANCELLED"
                        self.pending_orders.remove(order)
                        continue

                    ba = side_asks[0][0] if side_asks else None
                    crossed_ask = ba is not None and ba <= order.price
                    traded_through = math.isfinite(ltp) and ltp > 0 and ltp <= round(order.price - 0.01, 2)
                    if crossed_ask or traded_through:
                        fill_px = round(order.price, 2)
                        shares = order.usd_amount / fill_px
                        order.status = "FILLED"
                        self.open_position = SimPosition(
                            window_start=order.window_start,
                            side=order.side,
                            order_type="maker",
                            entry_price=fill_px,
                            shares=shares,
                            cost_usd=order.usd_amount,
                            entry_fee_usd=0.0,
                            opened_at_ts=current_ts,
                            entry_model_prob=order.model_prob,
                            expected_edge=order.expected_edge,
                            z_score=order.z_score,
                            peak_post_entry_prob=order.model_prob,
                            fill_caveat="MAKER_QUEUE_ESTIMATED",
                            entry_er_120s=order.entry_er_120s,
                        )
                        filled_pos = self.open_position
                        self.pending_orders.remove(order)

            elif order.action == "SELL" and self.open_position and self.open_position.status == "OPEN":
                sim = _simulate_sell_tuples(side_bids, self.open_position.shares)
                if sim is None:
                    self._record_rejection(order, "insufficient_bid_depth_exit", current_ts)
                    self.pending_orders.remove(order)
                    continue
                avg_exit, _, received = sim
                exit_fee = calculate_polymarket_5m_crypto_fee(self.open_position.shares, avg_exit) if self.use_5m_crypto_fee else 0.0
                pos = self.open_position
                pos.status = "CLOSED_EARLY"
                pos.exit_price = avg_exit
                pos.exit_fee_usd = exit_fee
                pos.payout_usd = round(received, 4)
                pos.pnl_usd = round(received - pos.cost_usd - pos.entry_fee_usd - exit_fee, 4)
                pos.settled_at_ts = current_ts
                order.status = "FILLED"
                self.pending_orders.remove(order)
                filled_pos = pos

        return filled_pos

    def settle_open_position(self, winner: str, settle_ts: float) -> Optional[SimPosition]:
        """Resolve any open binary position against official winner."""
        pos = self.open_position
        if pos is None or pos.status != "OPEN":
            return None
        is_win = (winner == pos.side)
        payout = pos.shares if is_win else 0.0
        pnl = payout - pos.cost_usd - pos.entry_fee_usd
        pos.status = "SETTLED"
        pos.payout_usd = round(payout, 4)
        pos.pnl_usd = round(pnl, 4)
        pos.settled_at_ts = settle_ts
        return pos
