import json
from polybot.feeds.binance import BinanceFeed
from polybot.feeds.clob_ws import CLOBOrderBookFeed
from polybot.feeds.rtds import RTDSFeed


def test_rtds_message_processing():
    ticks = []
    feed = RTDSFeed(on_tick=lambda t: ticks.append(t))

    # Real message recorded from RTDS
    sample_rtds_payload = {
        "connection_id": "test-conn-1",
        "payload": {
            "full_accuracy_value": "80266841765283890000000",
            "symbol": "btc/usd",
            "timestamp": 1793037788000,
            "value": 80266.84176528388,
        },
        "timestamp": 1793037789919,
        "topic": "crypto_prices_chainlink",
    }

    feed._process_message(json.dumps(sample_rtds_payload))
    assert len(ticks) == 1
    t = ticks[0]
    assert t["feed"] == "chainlink"
    assert t["price"] == 80266.84176528388
    assert t["timestamp_ms"] == 1793037788000


def test_binance_message_processing():
    ticks = []
    feed = BinanceFeed(on_tick=lambda t: ticks.append(t))

    sample_binance_payload = {
        "e": "trade",
        "E": 1793037547086,
        "s": "BTCUSDT",
        "p": "80358.10000000",
        "q": "0.002",
        "T": 1793037547474,
    }

    feed._process_message(json.dumps(sample_binance_payload))
    assert len(ticks) == 1
    t = ticks[0]
    assert t["feed"] == "binance"
    assert t["price"] == 80358.10
    assert t["timestamp_ms"] == 1793037547474


def test_clob_ws_message_processing():
    feed = CLOBOrderBookFeed()
    feed.track_tokens({"Up": "token-up-123", "Down": "token-down-456"})

    # Snapshot message
    snapshot = [
        {
            "asset_id": "token-up-123",
            "bids": [{"price": "0.48", "size": "100"}],
            "asks": [{"price": "0.52", "size": "150"}],
        },
        {
            "asset_id": "token-down-456",
            "bids": [{"price": "0.47", "size": "80"}],
            "asks": [{"price": "0.51", "size": "120"}],
        },
    ]
    feed._process_message(json.dumps(snapshot))

    up_book = feed.get_book("Up")
    down_book = feed.get_book("Down")

    assert up_book is not None
    assert up_book.best_bid() == 0.48
    assert up_book.best_ask() == 0.52

    assert down_book is not None
    assert down_book.best_bid() == 0.47
    assert down_book.best_ask() == 0.51

    # Delta message
    delta = {
        "price_changes": [
            {"asset_id": "token-up-123", "price": "0.50", "size": "60", "side": "BUY"}
        ]
    }
    feed._process_message(json.dumps(delta))
    assert up_book.best_bid() == 0.50


def test_polybolt_spot_and_twap_processing():
    spot_ticks = []
    twap_ticks = []
    feed = RTDSFeed(
        ws_url="wss://ws-live-v2.polymarket.com/ws",
        on_tick=lambda t: spot_ticks.append(t),
        on_twap_tick=lambda t: twap_ticks.append(t),
    )

    snapshot_msg = {
        "v": 1,
        "channel": "price.crypto",
        "seq": 1,
        "ts": 1796232773000,
        "snapshot": True,
        "payload": {
            "data": [
                {"full_accuracy_value": "59466.10", "timestamp": 1796232655000, "value": 59466.1},
                {"full_accuracy_value": "59466.45", "timestamp": 1796232656000, "value": 59466.45},
            ]
        },
    }
    delta_spot = {
        "v": 1,
        "channel": "price.crypto",
        "seq": 2,
        "ts": 1796232774000,
        "payload": {
            "full_accuracy_value": "59497.6162",
            "source": "chainlink",
            "symbol": "btcusd",
            "timestamp": 1796232774000,
            "value": 59497.6162,
        },
    }
    delta_twap = {
        "v": 1,
        "channel": "price.crypto.twap",
        "seq": 2,
        "ts": 1796232774000,
        "payload": {
            "full_accuracy_value": "59485.0719",
            "source": "chainlink",
            "symbol": "btcusd",
            "timestamp": 1796232774000,
            "value": 59485.0719,
            "window_seconds": 60,
        },
    }

    feed._process_message(json.dumps(snapshot_msg))
    feed._process_message(json.dumps(delta_spot))
    feed._process_message(json.dumps(delta_twap))

    assert len(spot_ticks) == 2
    assert spot_ticks[0]["price"] == 59466.45
    assert spot_ticks[1]["feed"] == "chainlink"
    assert spot_ticks[1]["price"] == 59497.6162
    assert len(twap_ticks) == 1
    assert twap_ticks[0]["feed"] == "chainlink_twap"
    assert twap_ticks[0]["price"] == 59485.0719


def test_polybolt_provider_selection_and_pyth_twap_synthesis():
    spot_ticks = []
    twap_ticks = []

    # Without CHAINLINK_API_KEY, default auto selects Pyth and synthesizes 60s rolling TWAP
    feed_pyth = RTDSFeed(
        ws_url="wss://ws-live-v2.polymarket.com/ws",
        on_tick=lambda t: spot_ticks.append(t),
        on_twap_tick=lambda t: twap_ticks.append(t),
        chainlink_api_key="",
        price_provider="auto",
    )
    assert feed_pyth._build_polybolt_auth_payload(("k", "s", "p")).get("chainlink_api_key") is None
    prov, synth, subs = feed_pyth._select_initial_subscriptions()
    assert prov == "pyth" and synth is True
    assert subs == [{"channel": "price.crypto", "filter": {"symbol": "btcusd", "provider": "pyth"}}]

    # When subscribed acknowledgement confirms pyth, snapshot + delta compute rolling 60s TWAP
    feed_pyth._process_message(json.dumps({"op": "subscribed", "channel": "price.crypto", "rid": "sub-prices-1", "provider": "pyth"}))
    feed_pyth._process_message(json.dumps({
        "v": 1, "channel": "price.crypto", "seq": 1, "ts": 1797919900000, "snapshot": True,
        "payload": {"data": [
            {"full_accuracy_value": "44700.0", "timestamp": 1797919840000, "value": 44700.0},
            {"full_accuracy_value": "44720.0", "timestamp": 1797919900000, "value": 44720.0},
        ]},
    }))
    assert len(spot_ticks) == 1 and spot_ticks[0]["price"] == 44720.0
    assert len(twap_ticks) == 1 and twap_ticks[0]["price"] == 44710.0

    feed_pyth._process_message(json.dumps({
        "v": 1, "channel": "price.crypto", "seq": 2, "ts": 1797919901000,
        "payload": {"symbol": "btcusd", "source": "pyth", "timestamp": 1797919901000, "value": 44740.0},
    }))
    assert spot_ticks[-1]["price"] == 44740.0
    assert twap_ticks[-1]["price"] == 44730.0
    twap_lookup = feed_pyth.get_twap_at_timestamp(1797919900.0, max_skew_sec=1.0)
    assert twap_lookup is not None and twap_lookup[0] == 44710.0

    # With CHAINLINK_API_KEY configured, auth frame sends chainlink_api_key & subscribes to Chainlink spot+twap
    feed_cl = RTDSFeed(
        ws_url="wss://ws-live-v2.polymarket.com/ws",
        chainlink_api_key="cl-user-key-123",
        price_provider="auto",
    )
    auth_frame = feed_cl._build_polybolt_auth_payload(("k", "s", "p"))
    assert auth_frame["chainlink_api_key"] == "cl-user-key-123"
    prov_cl, synth_cl, subs_cl = feed_cl._select_initial_subscriptions()
    assert prov_cl == "chainlink" and synth_cl is False
    assert subs_cl[0]["filter"]["provider"] == "chainlink"
    assert subs_cl[1]["channel"] == "price.crypto.twap"

