"""
Polymarket CLOB WebSocket market feed and local L2 order book maintainer.
Reconstructs books from snapshots and deltas, with REST fallback support.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import websockets

from polybot.gamma import PolymarketClient

log = logging.getLogger("polybot.feeds.clob_ws")


class TokenOrderBook:
    """Maintains sorted L2 order book for a single token."""

    def __init__(self, token_id: str):
        self.token_id = token_id
        # price -> size
        self.bids: Dict[float, float] = {}
        self.asks: Dict[float, float] = {}
        self.last_update_ts: float = 0.0
        self._sorted_bids_cache: Optional[List[Tuple[float, float]]] = None
        self._sorted_asks_cache: Optional[List[Tuple[float, float]]] = None
        self._best_bid_cache: Optional[float] = None
        self._best_ask_cache: Optional[float] = None

    def _invalidate_caches(self) -> None:
        self._sorted_bids_cache = None
        self._sorted_asks_cache = None
        self._best_bid_cache = None
        self._best_ask_cache = None

    def apply_snapshot(
        self,
        bids: List[Dict[str, Any]],
        asks: List[Dict[str, Any]],
        ts: Optional[float] = None,
    ) -> None:
        self.bids.clear()
        self.asks.clear()
        for b in bids:
            price = float(b["price"])
            size = float(b["size"])
            if size > 0:
                self.bids[price] = size
        for a in asks:
            price = float(a["price"])
            size = float(a["size"])
            if size > 0:
                self.asks[price] = size
        self._invalidate_caches()
        self.last_update_ts = float(ts) if ts is not None else time.time()

    def apply_delta(
        self,
        price: float,
        size: float,
        side: str,
        ts: Optional[float] = None,
    ) -> None:
        book = self.bids if side.upper() == "BUY" else self.asks
        if size <= 1e-9:
            book.pop(price, None)
        else:
            book[price] = size
        self._invalidate_caches()
        self.last_update_ts = float(ts) if ts is not None else time.time()

    def get_sorted_bids(self) -> List[Tuple[float, float]]:
        """Returns bids sorted highest price first: [(price, size), ...]"""
        if self._sorted_bids_cache is None:
            self._sorted_bids_cache = sorted(self.bids.items(), key=lambda x: x[0], reverse=True)
        return self._sorted_bids_cache

    def get_sorted_asks(self) -> List[Tuple[float, float]]:
        """Returns asks sorted lowest price first: [(price, size), ...]"""
        if self._sorted_asks_cache is None:
            self._sorted_asks_cache = sorted(self.asks.items(), key=lambda x: x[0])
        return self._sorted_asks_cache

    def best_bid(self) -> Optional[float]:
        if not self.bids:
            return None
        if self._best_bid_cache is None:
            self._best_bid_cache = max(self.bids.keys())
        return self._best_bid_cache

    def best_ask(self) -> Optional[float]:
        if not self.asks:
            return None
        if self._best_ask_cache is None:
            self._best_ask_cache = min(self.asks.keys())
        return self._best_ask_cache

    def spread(self) -> Optional[float]:
        bb = self.best_bid()
        ba = self.best_ask()
        if bb is not None and ba is not None:
            return ba - bb
        return None

    def get_r66_metrics(self) -> Dict[str, float]:
        """Return R66/extract_side_book_metrics parity values: spread, top2_ask_usd, obi_top3."""
        bids = [(float(p), float(s)) for p, s in self.get_sorted_bids() if s > 0]
        asks = [(float(p), float(s)) for p, s in self.get_sorted_asks() if s > 0]
        bb = bids[0][0] if bids else float("nan")
        ba = asks[0][0] if asks else float("nan")
        sp = (ba - bb) if (bids and asks) else float("nan")
        top2_ask_usd = sum(p * s for p, s in asks[:2])
        top3_bid_usd = sum(p * s for p, s in bids[:3])
        top3_ask_usd = sum(p * s for p, s in asks[:3])
        denom = top3_bid_usd + top3_ask_usd
        obi_top3 = (top3_bid_usd / denom) if denom > 0.0 else 0.5
        return {
            "best_bid": bb,
            "best_ask": ba,
            "spread": sp,
            "top2_ask_usd": top2_ask_usd,
            "obi_top3": obi_top3,
        }

    def simulate_buy(
        self,
        usd: float,
        opposing_bids: Optional[List[Tuple[float, float]]] = None,
    ) -> Optional[Tuple[float, float, float]]:
        """
        Simulate walking the ask book spending `usd`.
        If direct asks are insufficient, walk complementary synthetic asks derived from opposing bids.
        Returns (avg_fill_price, total_shares, total_spent_usd) or None if depth insufficient.
        """
        asks = list(self.get_sorted_asks())
        if not asks and opposing_bids:
            # Derive synthetic asks from opposing bids: ask = 1.0 - bid
            asks = [(round(1.0 - p, 4), s) for p, s in opposing_bids if round(1.0 - p, 4) > 0]
            asks.sort(key=lambda x: x[0])  # lowest ask first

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
            return None  # book too thin

        avg_price = spent / shares
        return avg_price, shares, spent

    def simulate_sell(self, shares_to_sell: float) -> Optional[Tuple[float, float, float]]:
        """
        Simulate selling `shares_to_sell` to the bids.
        Returns (avg_price, shares_sold, usd_received) or None if depth insufficient.
        """
        bids = self.get_sorted_bids()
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

        avg_price = usd_received / shares_sold
        return avg_price, shares_sold, usd_received


class CLOBOrderBookFeed:
    """Maintains local order books for Up/Down tokens via WebSocket with REST fallback."""

    def __init__(
        self,
        ws_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market",
        rest_client: Optional[PolymarketClient] = None,
        on_raw_message: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.ws_url = ws_url
        self.rest_client = rest_client or PolymarketClient()
        self.on_raw_message = on_raw_message

        self.books: Dict[str, TokenOrderBook] = {}
        self.token_to_side: Dict[str, str] = {}  # token_id -> 'Up' or 'Down'
        self.token_to_meta: Dict[str, Tuple[str, str]] = {}  # token_id -> (asset, side)
        self.asset_tokens: Dict[str, Dict[str, str]] = {}  # asset -> {'Up': tid, 'Down': tid}

        self._subscribed_tokens: List[str] = []
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._ws: Any = None
        self._ws_connected = False

    @property
    def side_books(self) -> Dict[str, TokenOrderBook]:
        """Returns {'Up': book_up, 'Down': book_down} for currently tracked tokens."""
        result = {}
        for tid, side in self.token_to_side.items():
            if tid in self.books:
                result[side] = self.books[tid]
        return result

    def get_effective_ask(self, side: str, asset: Optional[str] = None) -> Optional[float]:
        """
        Returns best ask for side ('Up' or 'Down').
        Supports scoping to a specific asset ('btc', 'eth', etc.).
        If direct ask book is empty, derives implied ask from opposite outcome's best bid:
        ask(Up) = 1.0 - bid(Down).
        """
        book = self.get_asset_book(asset, side) if asset else self.get_book(side)
        if book and book.best_ask() is not None:
            return book.best_ask()
        opp_side = "Down" if side.lower() == "up" else "Up"
        opp_book = self.get_asset_book(asset, opp_side) if asset else self.get_book(opp_side)
        if opp_book and opp_book.best_bid() is not None:
            return round(1.0 - opp_book.best_bid(), 4)
        return None

    def get_effective_bid(self, side: str, asset: Optional[str] = None) -> Optional[float]:
        """
        Returns best bid for side ('Up' or 'Down').
        Supports scoping to a specific asset ('btc', 'eth', etc.).
        If direct bid book is empty, derives implied bid from opposite outcome's best ask:
        bid(Up) = 1.0 - ask(Down).
        """
        book = self.get_asset_book(asset, side) if asset else self.get_book(side)
        if book and book.best_bid() is not None:
            return book.best_bid()
        opp_side = "Down" if side.lower() == "up" else "Up"
        opp_book = self.get_asset_book(asset, opp_side) if asset else self.get_book(opp_side)
        if opp_book and opp_book.best_ask() is not None:
            return round(1.0 - opp_book.best_ask(), 4)
        return None

    def track_multi_tokens(self, multi_tokens_map: Dict[str, Dict[str, str]]) -> None:
        """
        Set tokens to track across multiple 5m assets:
        {'btc': {'Up': tok1, 'Down': tok2}, 'eth': {'Up': tok3, 'Down': tok4}, ...}
        """
        self.asset_tokens = {k.lower().strip(): dict(v) for k, v in multi_tokens_map.items()}
        self.token_to_side.clear()
        self.token_to_meta.clear()
        all_tokens: List[str] = []

        for asset, tmap in self.asset_tokens.items():
            for side, tid in tmap.items():
                self.token_to_side[tid] = side
                self.token_to_meta[tid] = (asset, side)
                all_tokens.append(tid)
                if tid not in self.books:
                    self.books[tid] = TokenOrderBook(tid)

        self._subscribed_tokens = all_tokens

        # Polymarket CLOB WS rejects secondary market subscriptions with 'INVALID OPERATION'.
        # We cleanly close the current socket so _run_loop immediately connects a fresh socket
        # with the newly discovered tokens!
        if self._ws_connected and self._ws:
            try:
                self._is_reconnecting_for_rollover = True
                asyncio.create_task(self._ws.close())
            except Exception as e:
                log.debug("Failed to close socket for token rollover: %s", e)

    def track_tokens(self, tokens_map: Dict[str, str], asset: str = "btc") -> None:
        """Set tokens to track for a single asset (defaults to 'btc' for backward compatibility)."""
        self.track_multi_tokens({asset: tokens_map})

    def get_asset_book(self, asset: str, side: str) -> Optional[TokenOrderBook]:
        """Returns TokenOrderBook for a given asset ('btc', 'eth', etc.) and side ('Up', 'Down')."""
        tmap = self.asset_tokens.get(asset.lower().strip(), {})
        for s, tid in tmap.items():
            if s.lower() == side.lower():
                return self.books.get(tid)
        return None

    def get_asset_side_books(self, asset: str) -> Dict[str, TokenOrderBook]:
        """Returns {'Up': book_up, 'Down': book_down} for a specific asset."""
        tmap = self.asset_tokens.get(asset.lower().strip(), {})
        res: Dict[str, TokenOrderBook] = {}
        for side, tid in tmap.items():
            if tid in self.books:
                res[side] = self.books[tid]
        return res

    def get_book(self, side_or_token: str) -> Optional[TokenOrderBook]:
        if side_or_token in self.books:
            return self.books[side_or_token]
        # Check if passed as "Up" or "Down"
        for tid, side in self.token_to_side.items():
            if side.lower() == side_or_token.lower():
                return self.books[tid]
        return None

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run_loop(self) -> None:
        delay = 1.0
        while self._running:
            if not self._subscribed_tokens:
                await asyncio.sleep(0.5)
                continue

            try:
                log.info("Connecting to CLOB WebSocket at %s...", self.ws_url)
                async with websockets.connect(
                    self.ws_url,
                    max_queue=8192,
                    ping_interval=10,
                    ping_timeout=10,
                    close_timeout=5,
                ) as ws:
                    self._ws = ws
                    self._ws_connected = True
                    log.info("Connected to CLOB WebSocket")
                    delay = 1.0

                    sub_msg = {
                        "assets_ids": self._subscribed_tokens,
                        "type": "market",
                    }
                    await ws.send(json.dumps(sub_msg))

                    async for message in ws:
                        if not self._running:
                            break
                        self._process_message(message)

            except asyncio.CancelledError:
                break
            except Exception as e:
                self._ws_connected = False
                if not self._running:
                    break
                if getattr(self, "_is_reconnecting_for_rollover", False):
                    self._is_reconnecting_for_rollover = False
                    await asyncio.sleep(0.05)
                else:
                    log.warning("CLOB WS error: %s. Reconnecting in %.1fs...", e, delay)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2.0, 30.0)
            finally:
                self._ws_connected = False
                self._ws = None

    def _process_message(self, message: str) -> None:
        try:
            recv_ms = int(time.time() * 1000)
            data = json.loads(message)

            if self.on_raw_message:
                self.on_raw_message({"received_at_ms": recv_ms, "raw": data})

            # Handle initial snapshot (list of book objects)
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict):
                        asset_id = item.get("asset_id")
                        if asset_id and asset_id in self.books:
                            self.books[asset_id].apply_snapshot(item.get("bids", []), item.get("asks", []))
                return

            # Handle dict book snapshots and delta price changes
            if isinstance(data, dict):
                if data.get("event_type") == "book" or ("bids" in data and "asks" in data and data.get("asset_id")):
                    asset_id = data.get("asset_id")
                    if asset_id and asset_id in self.books:
                        self.books[asset_id].apply_snapshot(data.get("bids", []), data.get("asks", []))
                price_changes = data.get("price_changes", [])
                for chg in price_changes:
                    asset_id = chg.get("asset_id")
                    if asset_id and asset_id in self.books:
                        price = float(chg.get("price", 0.0))
                        size = float(chg.get("size", 0.0))
                        side = chg.get("side", "")
                        self.books[asset_id].apply_delta(price, size, side)

        except Exception as e:
            log.debug("Error processing CLOB WS message: %s", e)

    def poll_rest_fallback(self) -> None:
        """Poll order book via REST if WebSocket is disconnected or stale."""
        for tid in self._subscribed_tokens:
            if tid in self.books:
                book = self.rest_client.get_orderbook(tid)
                bids_raw = [{"price": p, "size": s} for p, s in book["bids"]]
                asks_raw = [{"price": p, "size": s} for p, s in book["asks"]]
                self.books[tid].apply_snapshot(bids_raw, asks_raw)
