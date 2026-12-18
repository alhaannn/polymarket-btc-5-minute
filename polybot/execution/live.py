"""
Strictly gated live execution module for Polymarket CLOB.
Enforces double-gate authorization, micro-live capital limits,
position reconciliation on startup (fail-closed), partial fill tracking, and on-chain order dispatch.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_DOWN
import inspect
import json
import logging
import math
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from polybot.config import LiveConfig, PolybotConfig
from polybot.execution.base import ExecutionEngine, Fill, Order, Position
from polybot.execution.fees import calculate_fee, FeeSchedule
from polybot.execution.ledger import TradeLedger

log = logging.getLogger("polybot.execution.live")

_UINT256_MAX = (1 << 256) - 1
_V2_RESERVED_BITS_MASK = ((1 << 64) - 1) << 40


def is_v2_position_id(asset_id: Any) -> bool:
    """Return True when asset_id lies in Polymarket's Protocol V2 position-ID namespace (Exchange V3)."""
    if asset_id is None:
        return False
    raw = str(asset_id).strip()
    if not raw:
        return False
    try:
        low = raw.lower()
        if low.startswith("0x"):
            val = int(raw, 16)
        elif low.startswith("0b"):
            val = int(raw, 2)
        elif low.startswith("0o"):
            val = int(raw, 8)
        elif raw.isdigit():
            val = int(raw, 10)
        else:
            return False
    except ValueError:
        return False
    return 0 <= val <= _UINT256_MAX and (val & _V2_RESERVED_BITS_MASK) == 0


def _asset_order_kwargs(args_cls: Any, asset_id: str) -> Dict[str, str]:
    """Select `position_id` (Exchange V3) for Protocol V2 assets when supported, else `token_id`."""
    if is_v2_position_id(asset_id):
        try:
            params = inspect.signature(args_cls.__init__).parameters
            if "position_id" in params:
                return {"position_id": asset_id}
        except (TypeError, ValueError):
            pass
    return {"token_id": asset_id}


def create_clob_client(config: Optional[PolybotConfig] = None) -> Any:
    """
    Initializes and authenticates the py-clob-client with level 2 credentials.
    Supports py-clob-client-v2 (CLOB API v2 / CTF Exchange v2) with fallback to legacy v1.
    """
    cfg = config or PolybotConfig.load()
    pk = os.getenv("POLY_PRIVATE_KEY")
    if not pk:
        raise ValueError("POLY_PRIVATE_KEY is required for live CLOB execution.")

    funder = os.getenv("POLY_FUNDER_ADDRESS")
    sig_type = int(os.getenv("POLY_SIG_TYPE", "3"))
    host = os.getenv("CLOB_REST_URL", "https://clob.polymarket.com")
    chain_id = int(os.getenv("CHAIN_ID", "137"))

    try:
        from py_clob_client_v2.client import ClobClient
        client = ClobClient(
            host=host,
            key=pk,
            chain_id=chain_id,
            signature_type=sig_type,
            funder=funder,
        )
        try:
            creds = client.derive_api_key()
        except Exception:
            creds = client.create_or_derive_api_key()
        client.set_api_creds(creds)
        log.info("Live py-clob-client-v2 initialized and authenticated (sig_type=%d, funder=%s)", sig_type, funder)
        return client
    except ImportError:
        from py_clob_client.client import ClobClient
        client = ClobClient(
            host=host,
            key=pk,
            chain_id=chain_id,
            signature_type=sig_type,
            funder=funder,
        )
        creds = client.create_or_derive_api_creds()
        client.set_api_creds(creds)
        log.info("Live py-clob-client (v1 legacy) initialized and authenticated")
        return client


class LiveExecutionEngine(ExecutionEngine):
    """
    Live trading execution engine interacting with Polymarket CLOB.
    GATED: Refuses instantiation unless both --live / EXECUTION_MODE=live
    AND environment variable LIVE_CONFIRM=YES_I_UNDERSTAND are provided.
    """

    def __init__(
        self,
        config: Optional[PolybotConfig] = None,
        clob_client: Optional[Any] = None,
        ledger: Optional[TradeLedger] = None,
        ledger_path: Optional[Path] = None,
    ):
        self.config = config or PolybotConfig.load()
        self.live_config = self.config.live

        # Rule 1 Double Gate Verification
        if not self.live_config.is_live_authorized():
            raise PermissionError(
                "LIVE TRADING ACCESS DENIED: Requires BOTH --live flag AND environment variable "
                "LIVE_CONFIRM=YES_I_UNDERSTAND. System will refuse to execute real orders."
            )

        log.warning("LIVE TRADING AUTHORIZED: Gated mode unlocked.")

        # Sizing cap
        cap_val = self.live_config.micro_stake_cap_usd if self.live_config else None
        if cap_val is None:
            cap_val = float(os.getenv("MICRO_STAKE_CAP_USD", "75.0"))
        self.micro_stake_cap_usd = float(cap_val)
        self.live_pre_submit_adverse_drop = float(
            getattr(self.live_config, "live_pre_submit_adverse_drop", 0.025) if self.live_config else 0.025
        )
        log.info(
            "Live trading safety cap: stake hard-capped at $%.2f | pre_submit_drop=%.3f | fak_slip_cap=%.2f%%",
            self.micro_stake_cap_usd,
            self.live_pre_submit_adverse_drop,
            float(getattr(self.config.strategy, "max_slippage", 0.015) or 0.0) * 100.0,
        )

        self.clob_client = clob_client
        self.ledger = ledger or TradeLedger(self.config.recorder.data_dir / "live_ledger.db")
        self.ledger_path = ledger_path

        self.fee_schedule = FeeSchedule(
            taker_rate=self.config.strategy.taker_fee_rate,
            maker_rate=self.config.strategy.maker_fee_rate,
        )

        self.pending_orders: List[Order] = []
        self.open_positions: Dict[str, Position] = {}
        self.open_positions_list: List[Position] = []
        self.settled_positions: List[Position] = []
        self.all_fills: List[Fill] = []
        self.on_order_rejected: Optional[Callable[[Order, str], None]] = None
        self.side_books: Dict[str, Any] = {}
        self._tick_size_cache: Dict[str, str] = {}

        self._cached_balance: float = 0.0
        self._last_balance_ts: float = 0.0

        # Reconcile on startup
        self.reconcile_on_startup()

    def set_side_books(self, side_books: Dict[str, Any]) -> None:
        """Attach live CLOB WebSocket side books for zero-latency pre-submit checks."""
        self.side_books = side_books if side_books is not None else {}

    def _resolve_tick_size(self, order: Order) -> str:
        """Resolve token tick size ('0.01' or '0.001') with safe caching."""
        explicit = getattr(order, "tick_size", None)
        if explicit in ("0.1", "0.01", "0.001", "0.0001"):
            return str(explicit)
        tok = order.token_id or ""
        if tok in self._tick_size_cache:
            return self._tick_size_cache[tok]
        if tok and self.clob_client and hasattr(self.clob_client, "get_tick_size"):
            try:
                ts_val = str(self.clob_client.get_tick_size(tok)).strip()
                if ts_val in ("0.1", "0.01", "0.001", "0.0001"):
                    self._tick_size_cache[tok] = ts_val
                    return ts_val
            except Exception:
                pass
        return "0.01"

    @staticmethod
    def _quantize_clob_amounts(
        side_str: str,
        price: float,
        usd_amount: float,
        shares: float,
        is_taker: bool,
        tick_size: str = "0.01",
    ) -> Tuple[float, float, float, float, float]:
        """
        Quantize CLOB amounts with Decimal ROUND_DOWN so Polymarket precision rules hold:
        - BUY: makerAmount (USDC) <= 2 decimals (>= $1.00 floor), takerAmount (shares) <= 4 decimals.
          For taker FAK/FOK buys, align price to 0.01 tick so shares * price avoids precision mismatches.
        - SELL: makerAmount (shares) <= 2 decimals, takerAmount (proceeds) <= 4 decimals.
        Returns (q_price, q_usd_amount, q_shares, maker_amount, taker_amount).
        """
        tick_dec = Decimal("0.01") if (is_taker and side_str == "BUY") else Decimal(tick_size if tick_size in ("0.1", "0.01", "0.001", "0.0001") else "0.01")
        min_px = tick_dec
        max_px = Decimal("1") - tick_dec
        raw_px = Decimal(str(max(0.0001, min(0.9999, float(price or 0.5)))))
        price_dec = raw_px.quantize(tick_dec, rounding=ROUND_DOWN)
        if price_dec < min_px:
            price_dec = min_px
        elif price_dec > max_px:
            price_dec = max_px

        if side_str == "BUY":
            usd_dec = Decimal(str(max(0.0, float(usd_amount or 0.0)))).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            if usd_dec < Decimal("1.00"):
                usd_dec = Decimal("1.00")
            shares_dec = (usd_dec / price_dec).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
            # Ensure positive shares while keeping maker <= 2 dec and taker <= 4 dec
            maker_amt = float(usd_dec)
            taker_amt = float(shares_dec)
            return float(price_dec), float(usd_dec), float(shares_dec), maker_amt, taker_amt

        shares_dec = Decimal(str(max(0.0, float(shares or 0.0)))).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        proceeds_dec = (shares_dec * price_dec).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
        return float(price_dec), float(proceeds_dec), float(shares_dec), float(shares_dec), float(proceeds_dec)

    @staticmethod
    def _compute_fak_buy_submit_price(signal_price: float, max_slippage: float, price_max: float) -> float:
        """Compute +1c marketable FAK BUY limit cap clamped at price_max and max_slippage."""
        sig_px = Decimal(str(max(0.01, min(0.99, float(signal_price or 0.5)))))
        slip = Decimal(str(max(0.0, float(max_slippage or 0.0))))
        p_max = Decimal(str(max(0.01, min(0.99, float(price_max or 0.99)))))
        buffered = (sig_px * (Decimal("1") + slip)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        submit_px = min(p_max.quantize(Decimal("0.01"), rounding=ROUND_DOWN), buffered)
        submit_px = max(Decimal("0.01"), min(Decimal("0.99"), submit_px))
        return float(submit_px)

    def is_retryable_live_entry_miss(self, order: Order, reason: str) -> bool:
        """True ONLY for transient zero-fill INITIAL BUY misses (FAK no-match or upward ask spike)."""
        if order.action != "BUY" or order.signal_type != "INITIAL":
            return False
        if getattr(order, "partial_filled", False):
            return False
        if order.slug in self.open_positions:
            return False
        if any(f.slug == order.slug and f.action == "BUY" for f in self.all_fills):
            return False
        low = (reason or "").lower()
        if any(blk in low for blk in ("insufficient", "invalid amounts", "balance", "allowance", "signature", "already filled")):
            return False
        if "no orders found to match" in low:
            return True
        if "skip_adverse_pre_submit" in low:
            # Never unlatch on downward crashes (< price_min or > drop_limit): latch shut like paper2
            if ("< price_min" in low) or ("dropped >" in low):
                return False
            return ("> price_max" in low) or ("slippage" in low)
        return False

    def _get_live_best_quote(self, order: Order, quote_kind: str = "ask") -> Optional[float]:
        """Fetch latest live best ask or bid from local WS side_books or REST fallback."""
        book = None
        if self.side_books:
            book = self.side_books.get(order.side)
            if book is None:
                for k, b in self.side_books.items():
                    if k.lower() == (order.side or "").lower():
                        book = b
                        break
        if book is not None:
            try:
                val = book.best_ask() if quote_kind == "ask" else book.best_bid()
                if val is not None and float(val) > 0:
                    return float(val)
            except Exception:
                pass

        if order.token_id and self.clob_client and hasattr(self.clob_client, "get_order_book"):
            try:
                ob = self.clob_client.get_order_book(order.token_id)
                levels = getattr(ob, "asks" if quote_kind == "ask" else "bids", None)
                if levels is None and isinstance(ob, dict):
                    levels = ob.get("asks" if quote_kind == "ask" else "bids")
                prices: List[float] = []
                for lvl in levels or []:
                    px = getattr(lvl, "price", None) if not isinstance(lvl, dict) else lvl.get("price")
                    sz = getattr(lvl, "size", None) if not isinstance(lvl, dict) else lvl.get("size")
                    if px is not None and (sz is None or float(sz) > 0):
                        p = float(px)
                        if p > 0:
                            prices.append(p)
                if prices:
                    return min(prices) if quote_kind == "ask" else max(prices)
            except Exception as e:
                log.debug("REST order book refresh warning for %s: %s", order.token_id, e)
        return None

    def get_wallet_balance(self, force_refresh: bool = False, max_age_sec: float = 0.5) -> float:
        """Queries Polymarket CLOB for current available collateral balance in USD.
        Uses cached balance when within max_age_sec to avoid pre-submit REST latency.
        """
        now = time.time()
        if not force_refresh and self._last_balance_ts > 0 and (now - self._last_balance_ts < max_age_sec):
            return self._cached_balance

        if not self.clob_client:
            return self._cached_balance

        try:
            bal_usd = 0.0
            if hasattr(self.clob_client, "get_balance_allowance"):
                try:
                    from py_clob_client_v2.clob_types import AssetType, BalanceAllowanceParams
                except ImportError:
                    from py_clob_client.clob_types import AssetType, BalanceAllowanceParams
                params = BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
                bal_data = self.clob_client.get_balance_allowance(params)
                if isinstance(bal_data, dict):
                    raw_bal = float(bal_data.get("balance", "0"))
                    bal_usd = raw_bal / 1e6

            # Fallback to on-chain Polygon check if CLOB reports 0.0 and funder address is configured
            if bal_usd <= 0.0:
                funder = os.getenv("POLY_FUNDER_ADDRESS")
                if funder:
                    on_chain = self._fetch_on_chain_balance(funder)
                    if on_chain > bal_usd:
                        bal_usd = on_chain

            self._cached_balance = bal_usd
            self._last_balance_ts = now
            return bal_usd
        except Exception as e:
            log.warning("Failed to fetch wallet collateral balance: %s", e)
            return self._cached_balance

    def _fetch_on_chain_balance(self, address: str) -> float:
        """Fallback check for on-chain USDC / USDC.e balance on Polygon."""
        try:
            import urllib.request
            import json
            rpc_url = os.getenv("POLYGON_RPC_URL", "https://polygon-bor-rpc.publicnode.com")
            clean_addr = address.lower().replace("0x", "")
            pad_addr = "000000000000000000000000" + clean_addr
            payload = json.dumps({
                "jsonrpc": "2.0",
                "method": "eth_call",
                "params": [
                    {"to": "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174", "data": f"0x70a08231{pad_addr}"},
                    "latest"
                ],
                "id": 1
            }).encode("utf-8")
            req = urllib.request.Request(rpc_url, data=payload, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                val_hex = res.get("result", "0x0")
                return int(val_hex, 16) / 1e6
        except Exception:
            return 0.0

    def reconcile_on_startup(self) -> None:
        """
        Reconciles open positions and checks wallet balance on startup.
        """
        log.info("Performing live startup position and balance reconciliation...")
        if self.ledger_path and Path(self.ledger_path).exists():
            try:
                import json
                with open(self.ledger_path, "r") as f:
                    data = json.load(f)
                expected_positions = data.get("token_balances", {})
                if self.clob_client and hasattr(self.clob_client, "get_positions"):
                    server_positions = self.clob_client.get_positions() or {}
                    for token, exp_qty in expected_positions.items():
                        srv_qty = server_positions.get(token, 0.0)
                        if abs(exp_qty - srv_qty) > 1e-4:
                            raise RuntimeError(
                                f"POSITION RECONCILIATION MISMATCH for token {token}: "
                                f"Ledger={exp_qty}, Server={srv_qty}. Failing closed."
                            )
            except RuntimeError:
                raise
            except Exception as e:
                log.warning("Startup ledger reconciliation warning: %s", e)

        if self.clob_client:
            try:
                bal = self.get_wallet_balance(force_refresh=True)
                log.info("Startup live wallet balance verified: $%.2f USDC", bal)
            except Exception as e:
                log.warning("Startup live reconciliation warning: %s", e)

    def submit_order(self, order: Order) -> Order:
        """
        Submits real order to Polymarket CLOB.
        """
        if order.usd_amount > self.micro_stake_cap_usd:
            log.warning(
                "Micro-live cap clamped order amount from $%.2f to $%.2f",
                order.usd_amount, self.micro_stake_cap_usd
            )
            order.usd_amount = self.micro_stake_cap_usd

        if not self.clob_client:
            order.status = "REJECTED"
            msg = "Live order submission failed: CLOB client not connected"
            log.error(msg)
            if self.on_order_rejected:
                self.on_order_rejected(order, msg)
            return order

        if not order.token_id:
            if hasattr(self.clob_client, "create_and_post_order"):
                order.token_id = f"tok-{order.slug}-{order.side}"
            else:
                order.status = "REJECTED"
                msg = f"Live order submission failed: Missing token_id for slug {order.slug} side {order.side}"
                log.error(msg)
                if self.on_order_rejected:
                    self.on_order_rejected(order, msg)
                return order

        # Determine order side and share sizing
        try:
            from py_clob_client_v2.order_builder.constants import BUY, SELL
        except ImportError:
            from py_clob_client.order_builder.constants import BUY, SELL

        import math
        side_str = BUY if order.action == "BUY" else SELL
        is_taker = getattr(order, "order_type", "taker") == "taker"
        tick_size = self._resolve_tick_size(order)

        # Pre-submit fresh-book adverse-selection & floor check for BUY orders
        strat_cfg = self.config.strategy
        price_min = float(getattr(strat_cfg, "price_min", 0.0) or 0.0)
        price_max = float(getattr(strat_cfg, "price_max", 1.0) or 1.0)
        max_slip = float(getattr(strat_cfg, "max_slippage", 0.0) or 0.0)
        if side_str == BUY:
            live_ask = self._get_live_best_quote(order, "ask")
            if live_ask is not None and live_ask > 0:
                drop_limit = float(
                    getattr(self, "live_pre_submit_adverse_drop", 0.025)
                    if getattr(self, "live_pre_submit_adverse_drop", None) is not None
                    else float(getattr(strat_cfg, "reject_adverse_price_drop", 0.025) or 0.025)
                )
                ref_px = (
                    float(order.trigger_prob)
                    if float(getattr(order, "trigger_prob", 0.0) or 0.0) > 0
                    else float(order.price)
                )
                skip_reason: Optional[str] = None
                if getattr(strat_cfg, "strategy_name", "") == "edge" and price_min > 0 and live_ask < price_min - 1e-6:
                    skip_reason = (
                        f"SKIP_ADVERSE_PRE_SUBMIT: live ask {live_ask:.3f} < price_min {price_min:.3f} "
                        f"(signal {ref_px:.3f})"
                    )
                elif drop_limit > 0 and ref_px > 0 and (ref_px - live_ask) > drop_limit + 1e-6:
                    skip_reason = (
                        f"SKIP_ADVERSE_PRE_SUBMIT: live ask {live_ask:.3f} dropped "
                        f">{drop_limit:.3f} below signal {ref_px:.3f}"
                    )
                elif getattr(strat_cfg, "strategy_name", "") == "edge" and price_max < 1.0 and live_ask > price_max + 1e-6:
                    skip_reason = (
                        f"SKIP_ADVERSE_PRE_SUBMIT: live ask {live_ask:.3f} > price_max {price_max:.3f}"
                    )
                elif max_slip > 0 and ref_px > 0 and ((live_ask - ref_px) / ref_px) > max_slip + 1e-6:
                    skip_reason = (
                        f"SKIP_ADVERSE_PRE_SUBMIT: slippage {((live_ask - ref_px) / ref_px) * 100:.2f}% "
                        f"> max {max_slip * 100:.2f}% (signal {ref_px:.3f} -> ask {live_ask:.3f})"
                    )
                if skip_reason is not None:
                    order.status = "REJECTED"
                    order.reject_reason = skip_reason
                    log.warning("[%s] %s %s", "SKIP_ADVERSE_PRE_SUBMIT", order.slug, skip_reason)
                    if self.on_order_rejected:
                        self.on_order_rejected(order, skip_reason)
                    return order

        # For SELL / EARLY_EXIT orders, align requested shares with exact recorded filled shares
        if side_str == SELL:
            open_pos = self.open_positions.get(order.slug)
            if open_pos and open_pos.shares > 0:
                if order.signal_type == "EARLY_EXIT" or order.shares <= 0 or order.shares > open_pos.shares + 1e-4:
                    order.shares = open_pos.shares

        # Pre-execution wallet balance & 1% allowance buffer check (BUY only; reuse 10s background cache to avoid +150ms pre-submit stall)
        if side_str == BUY:
            try:
                avail_bal = self.get_wallet_balance(max_age_sec=10.0)
                if avail_bal > 0:
                    usable_bal = math.floor(avail_bal * 0.99 * 100.0) / 100.0
                    if usable_bal < 1.00:
                        order.status = "REJECTED"
                        msg = (
                            f"Insufficient wallet balance after 1% buffer: Available ${avail_bal:.2f} "
                            f"(usable ${usable_bal:.2f}) < Min $1.00"
                        )
                        order.reject_reason = msg
                        log.error("[INSUFFICIENT_FUNDS] %s", msg)
                        if self.on_order_rejected:
                            self.on_order_rejected(order, msg)
                        return order
                    if order.usd_amount > usable_bal:
                        log.info(
                            "[BALANCE_BUFFER_CLAMP] Adjusting BUY usd_amount $%.2f -> $%.2f (wallet=$%.2f)",
                            order.usd_amount, usable_bal, avail_bal,
                        )
                        order.usd_amount = usable_bal
            except Exception as e:
                log.warning("Pre-order balance check warning: %s", e)

        # Apply +1c marketable FAK BUY buffer clamped at price_max and max_slippage, then quantize
        signal_price = float(order.price)
        effective_submit_price = (
            self._compute_fak_buy_submit_price(signal_price, max_slip, price_max)
            if (is_taker and side_str == BUY)
            else signal_price
        )
        q_price, q_usd, q_shares, maker_amt, taker_amt = self._quantize_clob_amounts(
            side_str=side_str,
            price=effective_submit_price,
            usd_amount=order.usd_amount,
            shares=order.shares,
            is_taker=is_taker,
            tick_size=tick_size,
        )
        order.price = q_price
        order.usd_amount = q_usd
        order.shares = q_shares
        log.debug(
            "[LIVE_PRE_SUBMIT_PAYLOAD] side=%s signal_price=%.4f submit_price=%.4f maker_amount=%.4f taker_amount=%.4f usd_amount=%.2f shares=%.4f tick=%s",
            side_str, signal_price, q_price, maker_amt, taker_amt, order.usd_amount, order.shares, tick_size,
        )

        try:
            try:
                from py_clob_client_v2.clob_types import MarketOrderArgs, OrderArgs, OrderType
            except ImportError:
                try:
                    from py_clob_client.clob_types import MarketOrderArgs, OrderArgs, OrderType
                except ImportError:
                    from py_clob_client.clob_types import OrderArgs, OrderType
                    MarketOrderArgs = None

            resp = None

            # 1. Preferred path: use native MarketOrderArgs with FAK for taker orders.
            if is_taker and MarketOrderArgs is not None and hasattr(self.clob_client, "create_and_post_market_order"):
                asset_kwargs = _asset_order_kwargs(MarketOrderArgs, order.token_id)
                mkt_post_kwargs: Dict[str, Any] = {"order_type": OrderType.FAK}
                try:
                    if "options" in inspect.signature(self.clob_client.create_and_post_market_order).parameters:
                        from py_clob_client_v2.clob_types import PartialCreateOrderOptions
                        mkt_post_kwargs["options"] = PartialCreateOrderOptions(tick_size="0.01")
                except Exception:
                    pass

                if side_str == BUY:
                    market_args = MarketOrderArgs(
                        **asset_kwargs,
                        amount=maker_amt,
                        side=side_str,
                        price=q_price,
                        order_type=OrderType.FAK,
                    )
                    log.info(
                        "[LIVE_MARKET_ORDER_POSTING] Submitting FAK market order: side=%s asset_mode=%s token=%s signal_price=%.2f submit_price=%.2f amount=%.2f (USD)",
                        side_str, next(iter(asset_kwargs)), order.token_id, signal_price, q_price, maker_amt,
                    )
                    resp = self.clob_client.create_and_post_market_order(market_args, **mkt_post_kwargs)
                else:
                    # 2-step aggressive FAK SELL ladder (Initial -> bid-$0.02 -> bid-$0.05) for EARLY_EXIT
                    panic_floor = max(0.01, float(os.getenv("EARLY_EXIT_PANIC_FLOOR_USD", "0.01")))
                    step_offsets = (0.00, 0.02, 0.05)
                    rem_shares = q_shares
                    cum_shares = 0.0
                    cum_proceeds = 0.0
                    last_order_id: Optional[str] = None
                    last_err: Optional[Exception] = None
                    t_ladder_start = time.time()

                    for step_idx, offset in enumerate(step_offsets):
                        if rem_shares < 0.01:
                            break
                        if step_idx == 0:
                            step_px = q_price
                        else:
                            refreshed_bid = self._get_live_best_quote(order, "bid")
                            base_bid = refreshed_bid if refreshed_bid is not None else q_price
                            raw_step = Decimal(str(base_bid)) - Decimal(str(offset))
                            step_px = max(
                                panic_floor,
                                float(raw_step.quantize(Decimal("0.01"), rounding=ROUND_DOWN)),
                            )
                            step_px = min(0.99, step_px)

                        step_shares = float(Decimal(str(rem_shares)).quantize(Decimal("0.01"), rounding=ROUND_DOWN))
                        if step_shares < 0.01:
                            break

                        market_args = MarketOrderArgs(
                            **asset_kwargs,
                            amount=step_shares,
                            side=side_str,
                            price=step_px,
                            order_type=OrderType.FAK,
                        )
                        log.info(
                            "[EARLY_EXIT_LADDER] attempt=%d/%d side=%s token=%s target_price=%.2f rem_shares=%.2f",
                            step_idx, len(step_offsets) - 1, side_str, order.token_id, step_px, step_shares,
                        )
                        try:
                            step_resp = self.clob_client.create_and_post_market_order(market_args, **mkt_post_kwargs)
                            log.info("[LIVE_ORDER_RESPONSE] %s", step_resp)
                        except Exception as exc:
                            err_low = str(exc).lower()
                            is_fak_miss = ("no orders found to match" in err_low) or ("fak" in err_low)
                            lat_ms = (time.time() - t_ladder_start) * 1000.0
                            log.warning(
                                "[EARLY_EXIT_LADDER] attempt=%d miss/error target_price=%.2f rem_shares=%.2f latency_ms=%.1f err=%s",
                                step_idx, step_px, step_shares, lat_ms, exc,
                            )
                            last_err = exc
                            if is_fak_miss and step_idx < len(step_offsets) - 1:
                                continue
                            if cum_shares > 0:
                                break
                            raise

                        step_oid = step_resp.get("orderID") or step_resp.get("order_id") if isinstance(step_resp, dict) else None
                        step_err = (step_resp.get("errorMsg") or step_resp.get("error")) if isinstance(step_resp, dict) else None
                        if not step_oid and step_err:
                            err_low = str(step_err).lower()
                            is_fak_miss = ("no orders found to match" in err_low) or ("fak" in err_low)
                            last_err = RuntimeError(f"CLOB order rejected: {step_err}")
                            if is_fak_miss and step_idx < len(step_offsets) - 1:
                                continue
                            if cum_shares > 0:
                                break
                            raise last_err

                        if step_oid:
                            last_order_id = step_oid
                        t_amt = float(step_resp.get("takingAmount") or step_resp.get("taking_amount") or 0.0) if isinstance(step_resp, dict) else 0.0
                        m_amt = float(step_resp.get("makingAmount") or step_resp.get("making_amount") or 0.0) if isinstance(step_resp, dict) else 0.0
                        filled_sh = m_amt if m_amt > 0 else step_shares
                        filled_usd = t_amt if t_amt > 0 else round(filled_sh * step_px, 4)

                        cum_shares += filled_sh
                        cum_proceeds += filled_usd
                        rem_shares = max(0.0, float(Decimal(str(max(0.0, rem_shares - filled_sh))).quantize(Decimal("0.01"), rounding=ROUND_DOWN)))
                        lat_ms = (time.time() - t_ladder_start) * 1000.0
                        log.info(
                            "[EARLY_EXIT_LADDER] attempt=%d FILLED target_price=%.2f filled_shares=%.4f proceeds=$%.4f rem_shares=%.2f latency_ms=%.1f",
                            step_idx, step_px, filled_sh, filled_usd, rem_shares, lat_ms,
                        )
                        if rem_shares < 0.01:
                            break

                    if cum_shares <= 0:
                        raise last_err or RuntimeError("CLOB order rejected: EARLY_EXIT FAK sell unfilled across all ladder attempts")

                    resp = {
                        "orderID": last_order_id or f"live-{int(time.time() * 1000)}",
                        "makingAmount": str(round(cum_shares, 6)),
                        "takingAmount": str(round(cum_proceeds, 6)),
                        "status": "matched",
                    }

            # 2. Limit order path (GTC maker or fallback when client lacks create_and_post_market_order)
            if resp is None:
                clob_size = round(order.shares, 2) + 1e-6
                limit_asset_kwargs = _asset_order_kwargs(OrderArgs, order.token_id)
                order_args = OrderArgs(
                    price=q_price,
                    size=clob_size,
                    side=side_str,
                    **limit_asset_kwargs,
                )
                log.info(
                    "[LIVE_LIMIT_ORDER_POSTING] Submitting order: side=%s asset_mode=%s token=%s price=%.3f size=%.2f ($%.2f)",
                    side_str, next(iter(limit_asset_kwargs)), order.token_id, q_price, order.shares, order.usd_amount
                )
                clob_order_type = OrderType.GTC
                try:
                    resp = self.clob_client.create_and_post_order(order_args, order_type=clob_order_type)
                except TypeError:
                    try:
                        resp = self.clob_client.create_and_post_order(order_args)
                    except TypeError:
                        resp = self.clob_client.create_and_post_order(
                            token_id=order.token_id,
                            price=q_price,
                            side=side_str,
                            size=order.shares,
                            order_type=order.order_type,
                        )

            if not (is_taker and side_str == SELL and MarketOrderArgs is not None and hasattr(self.clob_client, "create_and_post_market_order")):
                log.info("[LIVE_ORDER_RESPONSE] %s", resp)

            order_id = resp.get("orderID") or resp.get("order_id") if isinstance(resp, dict) else None
            if not order_id and isinstance(resp, dict):
                err = resp.get("errorMsg") or resp.get("error")
                if err:
                    raise RuntimeError(f"CLOB order rejected: {err}")

            order.order_id = order_id or f"live-{int(time.time() * 1000)}"
            order.status = "FILLED"

            # Recompute exact fill shares, USD proceeds/cost, and actual execution price before fee calculation
            if isinstance(resp, dict):
                taking_amt = float(resp.get("takingAmount") or resp.get("taking_amount") or 0.0)
                making_amt = float(resp.get("makingAmount") or resp.get("making_amount") or 0.0)
                if side_str == BUY:
                    if taking_amt > 0:
                        order.shares = taking_amt
                    if making_amt > 0:
                        order.usd_amount = making_amt
                    if taking_amt > 0 and making_amt > 0:
                        order.price = round(making_amt / taking_amt, 6)
                elif side_str == SELL:
                    if making_amt > 0:
                        order.shares = making_amt
                    if taking_amt > 0:
                        order.usd_amount = taking_amt
                    if making_amt > 0 and taking_amt > 0:
                        order.price = round(taking_amt / making_amt, 6)

            fee_usd = calculate_fee(
                order.price,
                order.shares,
                getattr(order, "order_type", "taker"),
                self.fee_schedule,
                is_5m_crypto=bool(getattr(self.config.strategy, "use_5m_crypto_fee", False)),
            )
            now_ts = time.time()
            fill = Fill(
                fill_id=str(uuid.uuid4())[:8],
                order_id=order.order_id,
                slug=order.slug,
                side=order.side,
                action=order.action,
                price=order.price,
                shares=order.shares,
                cost_usd=order.usd_amount,
                fee_usd=fee_usd,
                filled_at_ts=now_ts,
                signal_type=order.signal_type,
                linked_order_id=order.linked_order_id,
                trigger_prob=order.trigger_prob,
                counterpart_prob=order.counterpart_prob,
                data_receipt_ts=order.data_receipt_ts,
                token_id=order.token_id,
            )

            self._record_fill(fill, order)
            return order

        except Exception as e:
            order.status = "REJECTED"
            msg = f"Live order execution error: {e}"
            log.error(msg)
            if self.on_order_rejected:
                self.on_order_rejected(order, msg)
            return order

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
                token_id=fill.token_id,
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
                    order_type="taker",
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
                log.warning("Live ledger recording failed: %s", e)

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
                    log.warning("Live ledger settle_order for early exit failed: %s", e)

    def cancel_order(self, order_id: str) -> bool:
        if not self.clob_client:
            return False
        try:
            if hasattr(self.clob_client, "cancel_order"):
                res = self.clob_client.cancel_order(order_id)
            else:
                res = self.clob_client.cancel(order_id)
            log.info("Cancelled live order %s: %s", order_id, res)
            return bool(res)
        except Exception as e:
            log.error("Failed to cancel live order %s: %s", order_id, e)
            return False

    def cancel_pending_orders(self) -> int:
        if not self.clob_client:
            return 0
        try:
            self.clob_client.cancel_all()
            log.info("Cancelled all open live orders on CLOB")
            return 1
        except Exception as e:
            log.warning("cancel_all warning: %s", e)
            return 0

    def process_pending_orders(self, now_ts: float, side_books: Any) -> List[Fill]:
        # Live orders are posted synchronously to CLOB, fills are immediate on taker match
        return []

    def settle_window_all(self, slug: str, winner: str, settle_ts: float) -> List[Position]:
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
            log.warning("Live ledger settlement failed for %s: %s", slug, e)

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
                "[LIVE_SETTLED] %s position=%s (%s) winner=%s payout=$%.2f PnL=$%+.2f",
                slug, pos.side, pos.signal_type, winner, payout, pnl
            )
            settled_list.append(pos)

        self.open_positions.pop(slug, None)
        return settled_list

    def settle_window(self, slug: str, winner: str, settle_ts: float) -> Optional[Position]:
        settled = self.settle_window_all(slug, winner, settle_ts)
        return settled[-1] if settled else None

    def get_open_exposure(self) -> float:
        return sum(p.total_cost_usd for p in self.open_positions_list if p.status == "OPEN")

    def get_total_realized_pnl(self) -> float:
        return sum(p.realized_pnl_usd for p in self.settled_positions)
