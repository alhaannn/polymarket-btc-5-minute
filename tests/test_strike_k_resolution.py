import json
from types import SimpleNamespace

from polybot.feeds.rtds import RTDSFeed
from polybot.gamma import PolymarketClient
from polybot.main import resolve_btc_strike_k


def test_rtds_twap_history_snapshot_and_lookup():
    rtds = RTDSFeed()
    ws = 1796726100

    # Snapshot with multiple historical TWAP ticks across window_start
    snap_msg = json.dumps({
        "channel": "price.crypto.twap",
        "snapshot": True,
        "payload": {
            "data": [
                {"timestamp": (ws - 2) * 1000, "full_accuracy_value": 47509.10},
                {"timestamp": ws * 1000, "full_accuracy_value": 47511.95},
                {"timestamp": (ws + 2) * 1000, "full_accuracy_value": 47515.40},
            ]
        },
    })
    rtds._process_message(snap_msg)

    exact = rtds.get_twap_at_timestamp(ws, max_skew_sec=0.5)
    assert exact is not None
    px, skew = exact
    assert px == 47511.95
    assert skew == 0.0

    # Window far in the future has no matching sample within 5s
    assert rtds.get_twap_at_timestamp(ws + 600, max_skew_sec=5.0) is None


def test_resolve_btc_strike_k_upgrade_hierarchy():
    ws = 1796726100
    rtds = RTDSFeed()
    health = SimpleNamespace(chainlink=SimpleNamespace(last_price=47498.69))

    # 1. Before TWAP arrives: falls back temporarily to spot (rank 0)
    k0, rank0, src0 = resolve_btc_strike_k(ws, None, rtds, health, None, -1)
    assert k0 == 47498.69 and rank0 == 0 and src0 == "spot_fallback"

    # 2. Near-window TWAP arrives at t-1.0s (rank 1 upgrades spot fallback)
    rtds._record_twap_sample((ws - 1) * 1000, 47510.80)
    k1, rank1, src1 = resolve_btc_strike_k(ws, None, rtds, health, k0, rank0)
    assert k1 == 47510.80 and rank1 == 1 and src1.startswith("cl_twap_")

    # 3. Exact t=0s TWAP arrives (rank 2 upgrades rank 1)
    rtds._record_twap_sample(ws * 1000, 47511.95)
    k2, rank2, src2 = resolve_btc_strike_k(ws, None, rtds, health, k1, rank1)
    assert k2 == 47511.95 and rank2 == 2 and src2 == "cl_twap_0s"

    # 4. Subsequent spot tick never downgrades rank 2
    health.chainlink.last_price = 47450.00
    k2b, rank2b, src2b = resolve_btc_strike_k(ws, None, rtds, health, k2, rank2)
    assert k2b == 47511.95 and rank2b == 2 and src2b == "keep"

    # 5. Gamma priceToBeat overrides all (rank 3)
    k3, rank3, src3 = resolve_btc_strike_k(ws, {"price_to_beat": 47512.01}, rtds, health, k2b, rank2b)
    assert k3 == 47512.01 and rank3 == 3 and src3 == "gamma_ptb"


def test_gamma_get_market_extracts_price_to_beat(monkeypatch):
    client = PolymarketClient()
    monkeypatch.setattr(
        client,
        "get_event",
        lambda slug: {
            "eventMetadata": {"priceToBeat": "47511.95"},
            "markets": [{"outcomes": '["Up", "Down"]', "clobTokenIds": '["u1", "d1"]', "conditionId": "c1"}],
        },
    )
    info = client.get_market(1796726100, asset="btc")
    assert info is not None
    assert info["price_to_beat"] == 47511.95
    assert info["tokens"] == {"Up": "u1", "Down": "d1"}
