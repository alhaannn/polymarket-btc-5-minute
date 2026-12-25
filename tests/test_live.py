import pytest
from pathlib import Path
from polybot.config import LiveConfig, PolybotConfig
from polybot.execution.base import Order
from polybot.execution.ledger import TradeLedger
from polybot.execution.live import LiveExecutionEngine


class MockClobClient:
    """Mock py-clob-client for offline testing without network access."""

    def __init__(self, positions=None):
        self._positions = positions or {}
        self.orders = []

    def get_positions(self):
        return self._positions

    def create_and_post_order(self, token_id, price=None, side=None, size=None, order_type=None):
        if isinstance(token_id, object) and hasattr(token_id, "token_id"):
            args = token_id
            self.orders.append({"token_id": args.token_id, "price": args.price, "side": args.side, "size": args.size})
        else:
            self.orders.append({"token_id": token_id, "price": price, "side": side, "size": size})
        return {"status": "FILLED", "order_id": "mock-ord-123", "orderID": "mock-ord-123"}

    def create_and_post_market_order(self, order_args, order_type=None):
        self.orders.append({
            "token_id": order_args.token_id,
            "price": order_args.price,
            "side": order_args.side,
            "amount": order_args.amount,
            "order_type": order_type,
        })
        taking_amt = str(round(order_args.amount / (order_args.price or 1.0), 4)) if order_args.side == "BUY" else str(order_args.amount)
        making_amt = str(order_args.amount) if order_args.side == "BUY" else str(round(order_args.amount * (order_args.price or 1.0), 2))
        return {
            "status": "matched",
            "order_id": "mock-ord-123",
            "orderID": "mock-ord-123",
            "takingAmount": taking_amt,
            "makingAmount": making_amt,
            "success": True,
        }

    def cancel(self, order_id):
        return True

    def redeem(self, condition_id):
        return True


def test_live_gate_rejection_without_credentials():
    cfg = PolybotConfig()
    cfg.live.is_live_requested = False
    cfg.live.live_confirm_token = ""

    # Must raise PermissionError
    with pytest.raises(PermissionError) as exc_info:
        LiveExecutionEngine(cfg)
    assert "ACCESS DENIED" in str(exc_info.value)


def test_live_gate_rejection_flag_only():
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "WRONG_TOKEN"

    with pytest.raises(PermissionError):
        LiveExecutionEngine(cfg)


def test_live_authorized_and_reconciliation_pass(tmp_path: Path):
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"

    mock_client = MockClobClient(positions={"token-1": 10.0})
    ledger_file = tmp_path / "ledger.json"

    # Engine startup without ledger file (clean state)
    engine = LiveExecutionEngine(cfg, clob_client=mock_client, ledger_path=ledger_file)
    assert engine.live_config.is_live_authorized()


def test_live_reconciliation_fails_closed_on_mismatch(tmp_path: Path):
    import json
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"

    ledger_file = tmp_path / "ledger.json"
    with open(ledger_file, "w") as f:
        json.dump({"token_balances": {"token-1": 50.0}}, f)

    # Server only has 10.0, ledger expects 50.0 -> must fail closed
    mock_client = MockClobClient(positions={"token-1": 10.0})
    with pytest.raises(RuntimeError) as exc:
        LiveExecutionEngine(cfg, clob_client=mock_client, ledger_path=ledger_file)
    assert "MISMATCH" in str(exc.value)


def test_micro_live_stake_cap_enforcement(tmp_path: Path):
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.live.micro_stake_cap_usd = 1.0

    mock_client = MockClobClient()
    test_ledger = TradeLedger(tmp_path / "test_micro.db")
    engine = LiveExecutionEngine(cfg, clob_client=mock_client, ledger=test_ledger)

    # Proposed order is $5.00 -> should be clamped to $1.00
    order = Order(
        order_id="ord-micro",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.90,
        usd_amount=5.0,
        shares=0.0,
        created_at_ts=1000.0,
    )
    res_order = engine.submit_order(order)
    # Clamped to $1.00 cap, then adjusted by floor ceiling to meet Polymarket >= $1.00 requirement
    assert 1.00 <= res_order.usd_amount <= 1.02
    assert res_order.status == "FILLED"


def test_live_reversal_stake_cap_allows_up_to_75(tmp_path: Path):
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.live.micro_stake_cap_usd = 75.0
    cfg.strategy.max_slippage = 0.0

    mock_client = MockClobClient()
    test_ledger = TradeLedger(tmp_path / "test_rev.db")
    engine = LiveExecutionEngine(cfg, clob_client=mock_client, ledger=test_ledger)

    order = Order(
        order_id="ord-rev",
        slug="btc-updown-5m-1000",
        side="Down",
        action="BUY",
        order_type="taker",
        price=0.90,
        usd_amount=75.0,
        shares=0.0,
        created_at_ts=1000.0,
    )
    res_order = engine.submit_order(order)
    assert res_order.usd_amount == 75.0
    assert res_order.status == "FILLED"


def test_live_cancel_order_supports_both_api_methods(tmp_path: Path):
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"

    # Client with cancel_order (V2)
    class V2Client:
        def __init__(self):
            self.cancelled = []
        def cancel_order(self, oid):
            self.cancelled.append(oid)
            return True

    engine_v2 = LiveExecutionEngine(cfg, clob_client=V2Client(), ledger=TradeLedger(tmp_path / "test_v2.db"))
    assert engine_v2.cancel_order("ord-123") is True
    assert engine_v2.clob_client.cancelled == ["ord-123"]


def test_live_marketable_buy_strict_dollar_floor_precision(tmp_path: Path):
    """
    Polymarket CLOB enforces that market buy orders specify maker amount (USDC)
    with a maximum accuracy of 2 decimals ($1.00 USD minimum floor)
    and taker amount (shares) up to 4 decimals.
    """
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.strategy.max_slippage = 0.0

    for price in [0.890, 0.900, 0.910, 0.920]:
        mock_client = MockClobClient()
        engine = LiveExecutionEngine(cfg, clob_client=mock_client, ledger=TradeLedger(tmp_path / f"test_{int(price*1000)}.db"))
        unrounded_shares = 1.0 / price
        order = Order(
            order_id=f"ord-{int(price*1000)}",
            slug="btc-updown-5m-1000",
            side="Up",
            action="BUY",
            order_type="taker",
            price=price,
            usd_amount=1.0,
            shares=unrounded_shares,
            created_at_ts=1000.0,
        )
        res_order = engine.submit_order(order)
        # Order shares must be accurate within 4 decimals (Polymarket taker spec)
        assert round(res_order.shares, 4) == res_order.shares
        # Maker cash amount must be at least $1.00 and have at most 2 decimals
        assert res_order.usd_amount >= 1.00
        assert round(res_order.usd_amount, 2) == res_order.usd_amount
        # Notional value must be strictly >= $1.00 USD
        notional = round(res_order.shares * price, 4)
        assert notional >= 0.9999, f"Order at {price} had sub-dollar notional {notional} < $1.00"


    # Client with cancel (V1 legacy)
    class V1Client:
        def __init__(self):
            self.cancelled = []
        def cancel(self, oid):
            self.cancelled.append(oid)
            return True

    engine_v1 = LiveExecutionEngine(cfg, clob_client=V1Client(), ledger=TradeLedger(tmp_path / "test_v1.db"))
    assert engine_v1.cancel_order("ord-456") is True
    assert engine_v1.clob_client.cancelled == ["ord-456"]


def test_live_order_minimum_floor_enforcement(tmp_path: Path):
    """Ensure orders with float rounding never fall below Polymarket's $1.00 USD floor."""
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.live.micro_stake_cap_usd = 75.0
    cfg.strategy.max_slippage = 0.0

    mock_client = MockClobClient()
    test_ledger = TradeLedger(tmp_path / "test_floor.db")
    engine = LiveExecutionEngine(cfg, clob_client=mock_client, ledger=test_ledger)

    # Price 0.89: 1.00 / 0.89 = 1.12359.
    # Standard 2-decimal round gives 1.12 -> 1.12 * 0.89 = $0.9968 (rejected by CLOB).
    # Ceiling logic must bump size to 1.13 -> 1.13 * 0.89 = $1.0057 >= $1.00.
    order_89 = Order(
        order_id="ord-floor-89",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.89,
        usd_amount=1.00,
        shares=0.0,
        created_at_ts=1000.0,
    )
    res_89 = engine.submit_order(order_89)
    assert res_89.status == "FILLED"
    assert res_89.shares >= 1.12
    assert res_89.usd_amount == 1.00
    assert round(res_89.shares * res_89.price, 4) >= 0.9999

    # Price 0.90: Market order specifies amount=$1.00, getting >= 1.11 shares
    order_90 = Order(
        order_id="ord-floor-90",
        slug="btc-updown-5m-1000",
        side="Down",
        action="BUY",
        order_type="taker",
        price=0.90,
        usd_amount=1.00,
        shares=0.0,
        created_at_ts=1000.0,
    )
    res_90 = engine.submit_order(order_90)
    assert res_90.status == "FILLED"
    assert res_90.shares >= 1.11
    assert res_90.usd_amount == 1.00
    assert round(res_90.shares * res_90.price, 4) >= 0.9999


def test_clob_v2_order_builder_truncation_guard():
    """Verify that the float epsilon prevents py_clob_client_v2 IEEE-754 floor truncation."""
    try:
        from py_clob_client_v2.order_builder.builder import ROUNDING_CONFIG, OrderBuilder
    except ImportError:
        return

    b = OrderBuilder.__new__(OrderBuilder)
    # Price 0.89: 1.13 shares should produce makerAmount >= $1.0057 (1005700) and not 0.9968 (996800)
    side, maker_amt, taker_amt = b.get_order_amounts("BUY", 1.13 + 1e-6, 0.89, ROUNDING_CONFIG["0.01"])
    assert maker_amt >= 1_000_000, f"maker_amt {maker_amt} fell below $1.00 minimum!"
    assert taker_amt == 1_130_000, f"taker_amt {taker_amt} truncated below 1.13 shares!"


def test_live_exact_5m_crypto_and_standard_fee_calculation(tmp_path: Path):
    """Verify LiveExecutionEngine passes (price, shares, order_type, schedule, is_5m_crypto) accurately."""
    from polybot.execution.fees import calculate_polymarket_5m_crypto_fee

    # 1. Exact 5-minute crypto taker fee: shares * 0.07 * p * (1 - p)
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.strategy.use_5m_crypto_fee = True
    cfg.strategy.max_slippage = 0.0

    ledger_5m = TradeLedger(tmp_path / "test_fee_5m.db")
    engine_5m = LiveExecutionEngine(cfg, clob_client=MockClobClient(), ledger=ledger_5m)
    order_5m = Order(
        order_id="ord-fee-5m",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.90,
        usd_amount=2.00,
        shares=0.0,
        created_at_ts=1000.0,
    )
    res_5m = engine_5m.submit_order(order_5m)
    assert res_5m.status == "FILLED"
    expected_5m_fee = calculate_polymarket_5m_crypto_fee(res_5m.shares, 0.90)
    assert abs(engine_5m.all_fills[-1].fee_usd - expected_5m_fee) < 1e-7
    assert ledger_5m.get_recent_trades(limit=1)[0]["fee_usd"] == pytest.approx(expected_5m_fee, abs=1e-7)

    # 2. Standard fallback fee when use_5m_crypto_fee=False (notional * taker_rate)
    cfg_std = PolybotConfig()
    cfg_std.live.is_live_requested = True
    cfg_std.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg_std.strategy.use_5m_crypto_fee = False
    cfg_std.strategy.taker_fee_rate = 0.001
    cfg_std.strategy.max_slippage = 0.0

    ledger_std = TradeLedger(tmp_path / "test_fee_std.db")
    engine_std = LiveExecutionEngine(cfg_std, clob_client=MockClobClient(), ledger=ledger_std)
    order_std = Order(
        order_id="ord-fee-std",
        slug="btc-updown-5m-1000",
        side="Down",
        action="BUY",
        order_type="taker",
        price=0.80,
        usd_amount=4.00,
        shares=0.0,
        created_at_ts=1000.0,
    )
    res_std = engine_std.submit_order(order_std)
    assert res_std.status == "FILLED"
    expected_std_fee = round(res_std.shares * 0.80 * 0.001, 6)
    assert engine_std.all_fills[-1].fee_usd == pytest.approx(expected_std_fee, abs=1e-6)


def test_is_v2_position_id_detection():
    from polybot.execution.live import is_v2_position_id

    # Protocol V2 position ID (BTC 5m market since Dec 2026 -> Exchange V3)
    assert is_v2_position_id("492452507114667143587207746633376863045916881220455978848494250311892860928") is True
    assert is_v2_position_id("0x0116b7deaee0679f2e22bb8aa6d3f99910000000000000000000000000000000") is True
    # Legacy CTF ERC1155 asset_id (Nov 2026 -> Exchange V2)
    assert is_v2_position_id("87408104607256552933190287495459201625399894332482977213431441387952296445949") is False
    # Placeholder/invalid strings
    assert is_v2_position_id("tok-btc-updown-5m-1000-Up") is False
    assert is_v2_position_id("") is False
    assert is_v2_position_id(None) is False


def test_live_v2_position_id_routes_to_exchange_v3(tmp_path: Path):
    """Protocol V2 position IDs must use position_id=... (Exchange V3) in MarketOrderArgs & OrderArgs."""
    try:
        from py_clob_client_v2.client import _resolve_order_routing
    except ImportError:
        pytest.skip("py_clob_client_v2 not installed in local environment")

    v2_pos_id = "492452507114667143587207746633376863045916881220455978848494250311892860928"
    legacy_tok_id = "87408104607256552933190287495459201625399894332482977213431441387952296445949"

    class CapturingClobClient:
        def __init__(self):
            self.market_args = []
            self.limit_args = []

        def get_balance_allowance(self, *args, **kwargs):
            return {"balance": "11000000"}

        def create_and_post_market_order(self, order_args, order_type=None):
            self.market_args.append(order_args)
            return {"orderID": "ord-v3-mkt", "makingAmount": "1.00", "takingAmount": "1.11"}

        def create_and_post_order(self, order_args, order_type=None):
            self.limit_args.append(order_args)
            return {"orderID": "ord-v3-lim", "makingAmount": "1.00", "takingAmount": "1.11"}

    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"

    cap_client = CapturingClobClient()
    engine = LiveExecutionEngine(cfg, clob_client=cap_client, ledger=TradeLedger(tmp_path / "v3.db"))

    # 1. Taker order with Protocol V2 position_id -> version 3
    o_v2 = Order(
        order_id="ord-1", slug="btc-updown-5m-1797450000", side="Up", action="BUY",
        order_type="taker", price=0.90, usd_amount=1.00, shares=1.11,
        created_at_ts=1000.0, token_id=v2_pos_id,
    )
    assert engine.submit_order(o_v2).status == "FILLED"
    assert cap_client.market_args[-1].position_id == v2_pos_id
    assert cap_client.market_args[-1].token_id is None
    assert _resolve_order_routing(cap_client.market_args[-1]) == (v2_pos_id, 3)

    # 2. Taker order with legacy CTF token_id -> keeps version None/2
    o_legacy = Order(
        order_id="ord-2", slug="btc-updown-5m-1794481500", side="Up", action="BUY",
        order_type="taker", price=0.90, usd_amount=1.00, shares=1.11,
        created_at_ts=1001.0, token_id=legacy_tok_id,
    )
    assert engine.submit_order(o_legacy).status == "FILLED"
    assert cap_client.market_args[-1].token_id == legacy_tok_id
    assert cap_client.market_args[-1].position_id is None
    assert _resolve_order_routing(cap_client.market_args[-1]) == (legacy_tok_id, None)

    # 3. Maker limit order with Protocol V2 position_id -> version 3
    o_lim = Order(
        order_id="ord-3", slug="btc-updown-5m-1797450000", side="Up", action="BUY",
        order_type="maker", price=0.90, usd_amount=1.00, shares=1.11,
        created_at_ts=1002.0, token_id=v2_pos_id,
    )
    assert engine.submit_order(o_lim).status == "FILLED"
    assert cap_client.limit_args[-1].position_id == v2_pos_id
    assert cap_client.limit_args[-1].token_id is None
    assert _resolve_order_routing(cap_client.limit_args[-1]) == (v2_pos_id, 3)


def test_live_sell_order_skips_usdc_balance_floor_rejection(tmp_path: Path):
    """Early-exit SELL orders liquidate outcome shares and must not be blocked by low USDC cash."""
    class LowCashClobClient(MockClobClient):
        def get_balance_allowance(self, *args, **kwargs):
            return {"balance": "500000"}  # $0.50 USDC

    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    engine = LiveExecutionEngine(cfg, clob_client=LowCashClobClient(), ledger=TradeLedger(tmp_path / "sell.db"))
    sell_ord = Order(
        order_id="ord-sell-exit", slug="btc-updown-5m-1797450000", side="Up", action="SELL",
        order_type="taker", price=0.75, usd_amount=5.00, shares=6.67,
        created_at_ts=1000.0, token_id="492452507114667143587207746633376863045916881220455978848494250311892860928",
    )
    res = engine.submit_order(sell_ord)
    assert res.status == "FILLED"


def test_live_market_order_decimal_quantization_087_to_094(tmp_path: Path):
    """BUY FAK MarketOrderArgs quantizes maker<=2 decimals, taker<=4 decimals, and clamps 0.001 ticks to 0.01."""
    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"

    class InspectingClient(MockClobClient):
        def get_tick_size(self, _tok):
            return "0.001"

    for px in (0.873, 0.880, 0.895, 0.912, 0.940):
        for amt in (1.00, 1.12, 1.25, 1.36):
            client = InspectingClient()
            engine = LiveExecutionEngine(cfg, clob_client=client, ledger=TradeLedger(tmp_path / f"q_{int(px*1000)}_{int(amt*100)}.db"))
            ord_ = Order(
                order_id=f"ord-{int(px*1000)}-{int(amt*100)}",
                slug="btc-updown-5m-1000",
                side="Up",
                action="BUY",
                order_type="taker",
                price=px,
                usd_amount=amt,
                shares=amt / px,
                created_at_ts=1000.0,
            )
            res = engine.submit_order(ord_)
            assert res.status == "FILLED"
            posted = client.orders[-1]
            # Maker USD clamped to <=2 decimals, price aligned to 2 decimals for FAK BUY
            assert round(posted["amount"], 2) == posted["amount"]
            assert round(posted["price"], 2) == posted["price"]
            assert round(res.shares, 4) == res.shares


def test_live_pre_submit_adverse_selection_skip(tmp_path: Path):
    """Skip BUY FAK if refreshed book crashed from $0.88 trigger to $0.18 before submit."""
    from polybot.feeds.clob_ws import TokenOrderBook

    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.strategy.strategy_name = "edge"
    cfg.strategy.price_min = 0.88
    cfg.strategy.price_max = 0.94
    cfg.strategy.reject_adverse_price_drop = 0.005

    client = MockClobClient()
    engine = LiveExecutionEngine(cfg, clob_client=client, ledger=TradeLedger(tmp_path / "skip_adv.db"))
    rejected_msgs = []
    engine.on_order_rejected = lambda _o, msg: rejected_msgs.append(msg)

    book_dn = TokenOrderBook("tok-dn")
    book_dn.apply_snapshot([{"price": "0.17", "size": "100"}], [{"price": "0.18", "size": "100"}], ts=1000.0)
    engine.set_side_books({"Down": book_dn})

    ord_ = Order(
        order_id="ord-crash",
        slug="btc-updown-5m-1797496500",
        side="Down",
        action="BUY",
        order_type="taker",
        price=0.88,
        usd_amount=1.00,
        shares=1.1364,
        created_at_ts=1000.0,
        trigger_prob=0.88,
    )
    res = engine.submit_order(ord_)
    assert res.status == "REJECTED"
    assert "SKIP_ADVERSE_PRE_SUBMIT" in (res.reject_reason or "")
    assert len(client.orders) == 0
    assert rejected_msgs and "SKIP_ADVERSE_PRE_SUBMIT" in rejected_msgs[0]


def test_live_fill_recomputes_actual_price_and_5m_fee_005(tmp_path: Path):
    """Fill response actual making/taking amounts drive order.price and 0.05 5-decimal fee."""
    from polybot.execution.fees import calculate_polymarket_5m_crypto_fee

    class DishonestPriceFillClient(MockClobClient):
        def create_and_post_market_order(self, order_args, order_type=None):
            return {
                "orderID": "ord-actual-px",
                "makingAmount": "1.00",
                "takingAmount": "2.00",  # actual fill @ $0.50 (worst-case 5m fee test)
                "status": "matched",
            }

    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.strategy.use_5m_crypto_fee = True

    engine = LiveExecutionEngine(cfg, clob_client=DishonestPriceFillClient(), ledger=TradeLedger(tmp_path / "actual_px.db"))
    ord_ = Order(
        order_id="ord-actual",
        slug="btc-updown-5m-1797496500",
        side="Down",
        action="BUY",
        order_type="taker",
        price=0.88,
        usd_amount=1.00,
        shares=1.14,
        created_at_ts=1000.0,
    )
    res = engine.submit_order(ord_)
    assert res.status == "FILLED"
    assert res.price == pytest.approx(0.50, abs=1e-6)
    assert res.shares == pytest.approx(2.00, abs=1e-6)
    # Nov 20, 2026 rate: 2.0 shares * 0.05 * 0.50 * 0.50 = $0.02500 (5 decimals)
    expected_fee = calculate_polymarket_5m_crypto_fee(2.00, 0.50)
    assert expected_fee == pytest.approx(0.025, abs=1e-5)
    assert engine.all_fills[-1].fee_usd == pytest.approx(expected_fee, abs=1e-5)


def test_live_early_exit_fak_retry_ladder_recovers_and_closes_position(tmp_path: Path):
    """When Attempt 0 FAK SELL misses ('no orders found to match'), Attempt 1 (bid-$0.02) fills & closes."""
    from polybot.feeds.clob_ws import TokenOrderBook

    class FlakyExitClobClient(MockClobClient):
        def __init__(self):
            super().__init__()
            self.sell_attempts = []

        def create_and_post_market_order(self, order_args, order_type=None):
            if order_args.side == "BUY":
                return {"orderID": "ord-buy-1", "makingAmount": "1.00", "takingAmount": "5.555556", "status": "matched"}
            self.sell_attempts.append((order_args.price, order_args.amount))
            if len(self.sell_attempts) == 1:
                raise RuntimeError("PolyApiException[status_code=400, error_message={'error': 'no orders found to match with FAK order. FAK orders are partially filled or killed'}]")
            proceeds = round(order_args.amount * order_args.price, 4)
            return {"orderID": "ord-sell-2", "makingAmount": str(order_args.amount), "takingAmount": str(proceeds), "status": "matched"}

    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.strategy.use_5m_crypto_fee = True

    client = FlakyExitClobClient()
    engine = LiveExecutionEngine(cfg, clob_client=client, ledger=TradeLedger(tmp_path / "exit_ladder.db"))

    # 1. Open BUY with 5.555556 actual filled shares
    buy_ord = Order(
        order_id="ord-b1", slug="btc-updown-5m-1797496500", side="Down", action="BUY",
        order_type="taker", price=0.88, usd_amount=1.00, shares=1.14, created_at_ts=1000.0,
    )
    assert engine.submit_order(buy_ord).status == "FILLED"
    assert "btc-updown-5m-1797496500" in engine.open_positions

    # 2. Refresh live best_bid = 0.43; trigger EARLY_EXIT with stale 1.14 shares -> syncs to 5.55 & retries at 0.41
    book_dn = TokenOrderBook("tok-dn")
    book_dn.apply_snapshot([{"price": "0.43", "size": "20"}], [{"price": "0.45", "size": "20"}], ts=1001.0)
    engine.set_side_books({"Down": book_dn})

    sell_ord = Order(
        order_id="ord-s1", slug="btc-updown-5m-1797496500", side="Down", action="SELL",
        order_type="taker", price=0.43, usd_amount=0.49, shares=1.14,
        created_at_ts=1001.0, signal_type="EARLY_EXIT",
    )
    res_sell = engine.submit_order(sell_ord)
    assert res_sell.status == "FILLED"
    assert len(client.sell_attempts) == 2
    assert client.sell_attempts[0] == (0.43, 5.55)
    assert client.sell_attempts[1] == (0.41, 5.55)
    assert "btc-updown-5m-1797496500" not in engine.open_positions
    assert engine.settled_positions[-1].status == "CLOSED_EARLY"


def test_live_usdc_allowance_buffer_clamps_to_usable_balance(tmp_path: Path):
    """If USDC balance is $1.075 (1% buffer -> $1.06), $1.08 order adapts cleanly to $1.06 instead of hitting CLOB 400."""
    class TightBalanceClobClient(MockClobClient):
        def get_balance_allowance(self, *args, **kwargs):
            return {"balance": "1075257"}  # $1.075257 USDC

    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.live.micro_stake_cap_usd = 75.0
    client = TightBalanceClobClient()
    engine = LiveExecutionEngine(cfg, clob_client=client, ledger=TradeLedger(tmp_path / "buf.db"))

    ord_ = Order(
        order_id="ord-buf", slug="btc-updown-5m-1000", side="Up", action="BUY",
        order_type="taker", price=0.90, usd_amount=1.08, shares=1.20, created_at_ts=1000.0,
    )
    res = engine.submit_order(ord_)
    assert res.status == "FILLED"
    assert client.orders[-1]["amount"] == pytest.approx(1.06, abs=1e-6)


def test_clob_v2_fak_buy_builder_dry_run_1usd_and_quantized_precision():
    """Verify py_clob_client_v2 OrderBuilder produces exact <=2 dec maker and <=4 dec taker amounts for FAK BUYs."""
    try:
        from py_clob_client_v2.order_builder.builder import OrderBuilder, ROUNDING_CONFIG
    except ImportError:
        pytest.skip("py_clob_client_v2 not installed")

    builder = OrderBuilder.__new__(OrderBuilder)
    for px in (0.87, 0.88, 0.89, 0.90, 0.91, 0.92, 0.93, 0.94):
        for raw_amt in (1.00, 1.12, 1.25, 1.36):
            q_px, q_usd, q_sh, maker_amt, taker_amt = LiveExecutionEngine._quantize_clob_amounts(
                side_str="BUY", price=px, usd_amount=raw_amt, shares=raw_amt / px, is_taker=True, tick_size="0.001"
            )
            assert round(q_px, 2) == q_px
            assert round(maker_amt, 2) == maker_amt
            assert round(taker_amt, 4) == taker_amt
            _side, raw_maker_units, raw_taker_units = builder.get_market_order_amounts(
                "BUY", maker_amt, q_px, ROUNDING_CONFIG["0.01"]
            )
            assert raw_maker_units >= 1_000_000
            assert raw_maker_units % 10_000 == 0  # <= 2 decimals USDC
            assert raw_taker_units % 100 == 0     # <= 4 decimals shares


def test_live_fak_buy_1c_buffer_clamped_and_quantized(tmp_path: Path):
    """Verify +1c FAK BUY submit_price across 0.88..0.94, capped at price_max and max_slippage."""
    assert LiveExecutionEngine._compute_fak_buy_submit_price(0.88, 0.015, 0.94) == pytest.approx(0.89)
    assert LiveExecutionEngine._compute_fak_buy_submit_price(0.90, 0.015, 0.94) == pytest.approx(0.91)
    assert LiveExecutionEngine._compute_fak_buy_submit_price(0.93, 0.015, 0.94) == pytest.approx(0.94)
    assert LiveExecutionEngine._compute_fak_buy_submit_price(0.94, 0.015, 0.94) == pytest.approx(0.94)

    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.strategy.price_min = 0.88
    cfg.strategy.price_max = 0.94
    cfg.strategy.max_slippage = 0.015

    client = MockClobClient()
    engine = LiveExecutionEngine(cfg, clob_client=client, ledger=TradeLedger(tmp_path / "fak_buf.db"))
    ord_ = Order(
        order_id="ord-fak-93",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        price=0.93,
        usd_amount=1.00,
        shares=0.0,
        created_at_ts=1000.0,
        token_id="tok-up-1",
    )
    res = engine.submit_order(ord_)
    assert res.status == "FILLED"
    assert client.orders[-1]["price"] == pytest.approx(0.94, abs=1e-6)
    assert client.orders[-1]["amount"] == pytest.approx(1.00, abs=1e-6)
    assert round(res.shares, 4) == res.shares


def test_live_pre_submit_drop_guard_allows_1c_dip_blocks_crash_and_slip(tmp_path: Path):
    """Verify 1c-2c dips inside 0.88-0.94 are allowed while 0.88->0.18 crashes & >price_max are blocked."""
    from polybot.feeds.clob_ws import TokenOrderBook

    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.live.live_pre_submit_adverse_drop = 0.025
    cfg.strategy.strategy_name = "edge"
    cfg.strategy.price_min = 0.88
    cfg.strategy.price_max = 0.94
    cfg.strategy.max_slippage = 0.015

    # 1. Normal 1c dip (0.92 -> 0.91) inside band is allowed and filled
    client_ok = MockClobClient()
    engine_ok = LiveExecutionEngine(cfg, clob_client=client_ok, ledger=TradeLedger(tmp_path / "dip_ok.db"))
    book_ok = TokenOrderBook("tok-up")
    book_ok.apply_snapshot([{"price": "0.89", "size": "50"}], [{"price": "0.91", "size": "50"}])
    engine_ok.set_side_books({"Up": book_ok})
    res_ok = engine_ok.submit_order(Order(
        order_id="ord-dip-ok", slug="btc-updown-5m-1000", side="Up", action="BUY",
        order_type="taker", price=0.92, trigger_prob=0.92, usd_amount=1.0, shares=0.0,
        created_at_ts=1000.0, token_id="tok-up",
    ))
    assert res_ok.status == "FILLED"

    # 2. Flash crash (0.88 -> 0.18) is blocked by SKIP_ADVERSE_PRE_SUBMIT
    client_crash = MockClobClient()
    engine_crash = LiveExecutionEngine(cfg, clob_client=client_crash, ledger=TradeLedger(tmp_path / "crash.db"))
    book_crash = TokenOrderBook("tok-up")
    book_crash.apply_snapshot([{"price": "0.17", "size": "50"}], [{"price": "0.18", "size": "50"}])
    engine_crash.set_side_books({"Up": book_crash})
    res_crash = engine_crash.submit_order(Order(
        order_id="ord-crash", slug="btc-updown-5m-1000", side="Up", action="BUY",
        order_type="taker", price=0.88, trigger_prob=0.88, usd_amount=1.0, shares=0.0,
        created_at_ts=1000.0, token_id="tok-up",
    ))
    assert res_crash.status == "REJECTED"
    assert "SKIP_ADVERSE_PRE_SUBMIT" in res_crash.reject_reason
    assert len(client_crash.orders) == 0

    # 3. Over-band slippage (0.93 -> 0.95 > price_max 0.94) is blocked
    client_slip = MockClobClient()
    engine_slip = LiveExecutionEngine(cfg, clob_client=client_slip, ledger=TradeLedger(tmp_path / "slip.db"))
    book_slip = TokenOrderBook("tok-up")
    book_slip.apply_snapshot([{"price": "0.93", "size": "50"}], [{"price": "0.95", "size": "50"}])
    engine_slip.set_side_books({"Up": book_slip})
    res_slip = engine_slip.submit_order(Order(
        order_id="ord-slip", slug="btc-updown-5m-1000", side="Up", action="BUY",
        order_type="taker", price=0.93, trigger_prob=0.93, usd_amount=1.0, shares=0.0,
        created_at_ts=1000.0, token_id="tok-up",
    ))
    assert res_slip.status == "REJECTED"
    assert "SKIP_ADVERSE_PRE_SUBMIT" in res_slip.reject_reason
    assert len(client_slip.orders) == 0


def test_live_entry_retry_on_fak_miss_and_pre_submit_skip(tmp_path: Path):
    """Verify live entry retry clears active_position with 2s cooldown for FAK miss/pre-submit skip, capped at 3 attempts."""
    from polybot.config import StrategyConfig
    from polybot.execution.base import Position
    from polybot.feeds.clob_ws import TokenOrderBook
    from polybot.feeds.health import FeedHealthTracker
    from polybot.strategy import EdgeStrategy

    cfg = PolybotConfig()
    cfg.live.is_live_requested = True
    cfg.live.live_confirm_token = "YES_I_UNDERSTAND"
    cfg.live.live_entry_max_attempts = 3
    cfg.live.live_entry_retry_cooldown_sec = 2.0
    engine = LiveExecutionEngine(cfg, clob_client=MockClobClient(), ledger=TradeLedger(tmp_path / "retry.db"))

    ord_init = Order(
        order_id="ord-init", slug="btc-updown-5m-1000", side="Up", action="BUY",
        order_type="taker", price=0.91, usd_amount=1.0, shares=1.0989,
        created_at_ts=1240.0, signal_type="INITIAL",
    )
    assert engine.is_retryable_live_entry_miss(ord_init, "no orders found to match with FAK order") is True
    assert engine.is_retryable_live_entry_miss(ord_init, "SKIP_ADVERSE_PRE_SUBMIT: live ask 0.950 > price_max 0.940") is True
    assert engine.is_retryable_live_entry_miss(ord_init, "SKIP_ADVERSE_PRE_SUBMIT: slippage 4.44% > max 1.50%") is True
    # Downward crashes (< price_min or > drop_limit) must latch shut and NEVER retry
    assert engine.is_retryable_live_entry_miss(ord_init, "SKIP_ADVERSE_PRE_SUBMIT: live ask 0.831 < price_min 0.880") is False
    assert engine.is_retryable_live_entry_miss(ord_init, "SKIP_ADVERSE_PRE_SUBMIT: live ask 0.890 dropped >0.025 below signal 0.934") is False
    assert engine.is_retryable_live_entry_miss(ord_init, "invalid amounts") is False
    assert engine.is_retryable_live_entry_miss(ord_init, "Insufficient wallet balance") is False

    # Warm balance cache avoids blocking REST call within 10s
    import time as _t
    engine._cached_balance = 11.04
    engine._last_balance_ts = _t.time() - 2.0
    assert engine.get_wallet_balance(max_age_sec=10.0) == pytest.approx(11.04)

    # Never retry if position already exists for this slug
    engine.open_positions["btc-updown-5m-1000"] = Position(
        slug="btc-updown-5m-1000", side="Up", shares=1.1, avg_entry_price=0.91,
        total_cost_usd=1.0, total_fees_usd=0.01, opened_at_ts=1240.0,
    )
    assert engine.is_retryable_live_entry_miss(ord_init, "no orders found to match with FAK order") is False

    # Strategy retry mechanics: 2.0s cooldown + max_attempts=3
    scfg = StrategyConfig(
        entry_start_sec=220.0, entry_end_sec=285.0, price_min=0.88, price_max=0.94,
        min_edge=0.01, z_min=0.5, min_lead_usd=5.0, use_twap_model=False, require_twap_lead=False,
        stake_usd=1.0,
    )
    strat = EdgeStrategy(scfg)
    strat.configure_entry_retries(max_attempts=3, retry_cooldown_sec=2.0)
    strat.reset_window(window_start=1000, strike_price_K=80000.0)
    for i in range(15):
        strat.ewma_vol.update(80000.0 + i * 2, 1000.0 + i)

    health = FeedHealthTracker()
    health.record_tick("chainlink", 80200.0, 1245000)

    b_up = TokenOrderBook("tok-up")
    b_down = TokenOrderBook("tok-down")
    b_up.apply_snapshot([{"price": "0.89", "size": "100"}], [{"price": "0.91", "size": "100"}])
    b_down.apply_snapshot([{"price": "0.07", "size": "100"}], [{"price": "0.09", "size": "100"}])
    books = {"Up": b_up, "Down": b_down}

    # Attempt 1 at t=1240
    sig1 = strat.on_tick(current_price=80200.0, timestamp_sec=1240.0, books=books, health=health)
    assert sig1 is not None and sig1.action == "BUY"
    assert strat.on_live_entry_retry_eligible("no orders found to match", current_ts=1240.0) is True
    assert strat.active_position is None and strat.has_traded is False

    # Inside 2.0s cooldown -> blocked
    assert strat.on_tick(current_price=80200.0, timestamp_sec=1241.5, books=books, health=health) is None

    # Attempt 2 at t=1242.5 -> allowed
    health.record_tick("chainlink", 80200.0, 1242500)
    sig2 = strat.on_tick(current_price=80200.0, timestamp_sec=1242.5, books=books, health=health)
    assert sig2 is not None and sig2.action == "BUY"
    assert strat.on_live_entry_retry_eligible("SKIP_ADVERSE_PRE_SUBMIT", current_ts=1242.5) is True

    # Attempt 3 at t=1245.0 -> allowed
    health.record_tick("chainlink", 80200.0, 1245000)
    sig3 = strat.on_tick(current_price=80200.0, timestamp_sec=1245.0, books=books, health=health)
    assert sig3 is not None and sig3.action == "BUY"

    # Attempt 4 exhausted -> returns False and stays latched
    assert strat.on_live_entry_retry_eligible("no orders found to match", current_ts=1245.0) is False
    assert strat.has_traded is True
    assert strat.on_tick(current_price=80200.0, timestamp_sec=1250.0, books=books, health=health) is None


def test_recover_open_trades_on_startup_settles_past_and_hydrates_active(tmp_path: Path):
    """Startup recovery settles expired OPEN DB trades and restores active-window OPEN trades."""
    import asyncio
    from polybot.capital import CapitalManager
    from polybot.config import StrategyConfig
    from polybot.execution.paper import PaperExecutionEngine
    from polybot.main import _recover_open_trades_on_startup
    from polybot.risk import RiskManager

    class _StubGamma:
        def get_winner(self, slug: str):
            return "Up" if slug.endswith("1000") else None

    # 1. Paper mode: closed OPEN trade settles both ledger and CapitalManager; active stays open
    paper_db = tmp_path / "paper_rec.db"
    ledger = TradeLedger(paper_db)
    cap_mgr = CapitalManager(db_path=paper_db, starting_equity_usd=10.0, sizing_mode="regime_kelly")
    engine = PaperExecutionEngine(StrategyConfig(), ledger=ledger)
    risk = RiskManager(PolybotConfig().risk)

    ledger.record_trade(
        order_id="ord-past",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        signal_type="INITIAL",
        stake_usd=1.00,
        shares=1.10,
        avg_price=0.909,
        fee_usd=0.01,
        exec_ts=1250.0,
        window_start=1000,
        window_end=1300,
        status="OPEN",
    )
    ledger.record_trade(
        order_id="ord-active",
        slug="btc-updown-5m-2000",
        side="Down",
        action="BUY",
        order_type="taker",
        signal_type="INITIAL",
        stake_usd=1.00,
        shares=1.12,
        avg_price=0.893,
        fee_usd=0.01,
        exec_ts=2250.0,
        window_start=2000,
        window_end=2300,
        status="OPEN",
    )

    hydrated, latest_closed = asyncio.run(
        _recover_open_trades_on_startup(
            ledger=ledger,
            engine=engine,
            capital_mgr=cap_mgr,
            risk=risk,
            client=_StubGamma(),
            is_live=False,
            demo=False,
            now_ts=2260.0,
        )
    )
    assert len(hydrated) == 1
    assert hydrated[0]["slug"] == "btc-updown-5m-2000"
    assert "btc-updown-5m-2000" in engine.open_positions
    assert engine.get_open_exposure() == pytest.approx(1.00, abs=1e-6)
    assert len(ledger.get_open_trades()) == 1
    assert cap_mgr.state.total_equity == pytest.approx(10.09, abs=1e-6)
    assert latest_closed == pytest.approx(1300.0, abs=1e-6)

    # 2. Live mode: past OPEN trade settles in ledger WITHOUT double-adding to CapitalManager
    live_db = tmp_path / "live_rec.db"
    live_ledger = TradeLedger(live_db)
    live_cap = CapitalManager(db_path=live_db, starting_equity_usd=10.72, sizing_mode="regime_kelly")
    live_ledger.record_trade(
        order_id="live-past",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        signal_type="INITIAL",
        stake_usd=1.00,
        shares=1.10,
        avg_price=0.909,
        fee_usd=0.01,
        exec_ts=1250.0,
        window_start=1000,
        window_end=1300,
        status="OPEN",
    )
    live_hydrated, live_closed_ts = asyncio.run(
        _recover_open_trades_on_startup(
            ledger=live_ledger,
            engine=PaperExecutionEngine(StrategyConfig(), ledger=live_ledger),
            capital_mgr=live_cap,
            risk=RiskManager(PolybotConfig().risk),
            client=_StubGamma(),
            is_live=True,
            demo=False,
            now_ts=1320.0,
        )
    )
    assert live_hydrated == []
    assert len(live_ledger.get_open_trades()) == 0
    assert live_cap.state.total_equity == pytest.approx(10.72, abs=1e-6)
    assert live_closed_ts == pytest.approx(1300.0, abs=1e-6)


def test_auto_anchor_baseline_20_idempotent_and_performance_reset(tmp_path: Path):
    """Auto-anchor activates once at >=$20.00, resets session metrics, and persists across restarts."""
    from polybot.capital import CapitalManager
    from polybot.dashboard.state import DashboardState
    from polybot.main import _maybe_activate_equity_anchor
    from polybot.risk import RiskManager

    db_path = tmp_path / "anchor_live.db"
    ledger = TradeLedger(db_path)
    cap_mgr = CapitalManager(
        db_path=db_path,
        starting_equity_usd=19.64,
        sizing_mode="regime_kelly",
        risk_overlay="c08_equity_ema",
        vault_max_stake_usd=25.0,
    )
    risk = RiskManager(PolybotConfig().risk)
    dash_state = DashboardState()
    dash_state.starting_equity_usd = 19.64

    class _StubTG:
        def __init__(self):
            self.alerts = []

        def send_live_anchor_alert(self, target_usd, actual_equity_usd, label="LIVE"):
            self.alerts.append((target_usd, actual_equity_usd, label))
            return True

    tg = _StubTG()

    # Historical trade at $19.64 -> below $20.00 anchor must NOT fire
    ledger.record_trade(
        order_id="hist-1",
        slug="btc-updown-5m-1000",
        side="Up",
        action="BUY",
        order_type="taker",
        signal_type="INITIAL",
        stake_usd=2.00,
        shares=2.20,
        avg_price=0.909,
        fee_usd=0.01,
        exec_ts=1200.0,
        window_start=1000,
        window_end=1300,
        status="OPEN",
    )
    ledger.settle_order("hist-1", "Up", 2.20, 0.19, 1305.0)
    assert _maybe_activate_equity_anchor(
        is_live=True,
        auto_anchor_target_usd=20.0,
        capital_mgr=cap_mgr,
        ledger=ledger,
        risk=risk,
        dash_state=dash_state,
        tg_alerter=tg,
        live_tg_label="M08·C11+C8",
        current_ts=1305.0,
    ) is None
    assert cap_mgr.ledger.get_latest_anchor_seed_usd() is None
    assert tg.alerts == []

    # Advance equity past $20.00 -> anchor activates once cleanly
    cap_mgr.process_settlement("s-win-1", net_pnl_usd=0.45, fee_usd=0.01, trading_day="2026-12-25")
    assert cap_mgr.state.total_equity == pytest.approx(20.09, abs=1e-6)
    seed_out = _maybe_activate_equity_anchor(
        is_live=True,
        auto_anchor_target_usd=20.0,
        capital_mgr=cap_mgr,
        ledger=ledger,
        risk=risk,
        dash_state=dash_state,
        tg_alerter=tg,
        live_tg_label="M08·C11+C8",
        current_ts=1400.0,
    )
    assert seed_out == pytest.approx(20.0, abs=1e-6)
    assert dash_state.starting_equity_usd == pytest.approx(20.0, abs=1e-6)
    assert cap_mgr.ledger.get_latest_anchor_seed_usd() == pytest.approx(20.0, abs=1e-6)
    assert cap_mgr.state.total_equity == pytest.approx(20.09, abs=1e-6)
    assert len(tg.alerts) == 1 and tg.alerts[0][:2] == (20.0, pytest.approx(20.09, abs=1e-2))

    # Performance ledger starts clean (0 pre-anchor trades)
    perf = ledger.get_performance_summary(min_ts=dash_state.session_baseline_ts)
    assert perf["lifetime"]["total_trades"] == 0
    assert perf["all_time_trades_count"] == 1

    # Repeated invocation / restart is strictly idempotent
    assert _maybe_activate_equity_anchor(
        is_live=True,
        auto_anchor_target_usd=20.0,
        capital_mgr=cap_mgr,
        ledger=ledger,
        risk=risk,
        dash_state=dash_state,
        tg_alerter=tg,
        live_tg_label="M08·C11+C8",
        current_ts=1500.0,
    ) is None
    assert len(tg.alerts) == 1









