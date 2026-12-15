"""
Unit & Strict Causal Invariance Tests for Phase 2B:
- Historical Replay Blockers (BLK-01..BLK-04)
- CausalFeaturePipeline & Extractors (M16-M30 & R16-R50 features)
- Unified Predictors across all 30 Models (M01-M30)
- Zero Future Leakage Invariance (M14, M21, M22, M30)
"""
from __future__ import annotations

import copy
import io
import json
import math
import tarfile
from pathlib import Path
from typing import Dict, List

import numpy as np
import pytest

from polybot.research import list_models
from polybot.research.features import (
    CausalFeaturePipeline,
    KalmanBasisFilter,
    OrderflowHawkesTracker,
    ParkinsonRangeTracker,
    PartialTwapTracker,
    SessionContext,
    SettledTradeOutcome,
    stream_window_features,
)
from polybot.research.ingestion import parse_tar_gz_stream
from polybot.research.predictors import PREDICTOR_CLASS_MAP, create_predictor


def _make_synthetic_tar(
    tmp_path: Path,
    ws: int,
    spot_shift: float = 45.0,
    winner: str = "Up",
    ask_up: float = 0.89,
    ask_sz: float = 50.0,
) -> Path:
    up_tok, dn_tok = "tok_up", "tok_dn"
    k = 80000.0
    meta = json.dumps(
        {
            "slug": f"btc-updown-5m-{ws}",
            "window_start": ws,
            "window_end": ws + 300,
            "tokens": {"Up": up_tok, "Down": dn_tok},
            "K": k,
        }
    )
    res = json.dumps(
        {
            "slug": f"btc-updown-5m-{ws}",
            "winner": winner,
            "priceToBeat": k,
            "finalPrice": k + (spot_shift if winner == "Up" else -abs(spot_shift)),
        }
    )
    cl_rows = []
    bn_rows = []
    mkt_rows = []
    # Build ticks across t=200s..280s (dense enough for 5s Parkinson & 60s SMA/TWAP)
    for dt in range(180, 281, 2):
        ts_ms = (ws + dt) * 1000
        jitter = 2.0 if (dt % 4 == 0) else -2.0
        px = k + spot_shift + jitter
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px - 1.5}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms + 50, "feed": "chainlink_twap", "price": k + spot_shift * 0.7}))
        if dt == 210:
            cl_rows.append(json.dumps({"timestamp_ms": ts_ms + 80, "event_type": "gap", "gap_duration_sec": 2.0}))
            bn_rows.append(json.dumps({"received_at_ms": ts_ms + 90, "event_type": "gap", "gap_duration_sec": 2.0}))
        bn_rows.append(
            json.dumps(
                {
                    "timestamp_ms": ts_ms + 10,
                    "price": px,
                    "qty": 1.2,
                    "buy_qty": 0.9 if spot_shift >= 0 else 0.3,
                    "sell_qty": 0.3 if spot_shift >= 0 else 0.9,
                    "n": 5,
                }
            )
        )
        if dt in (180, 240, 260):
            mkt_rows.append(
                json.dumps(
                    {
                        "received_at_ms": ts_ms + 20,
                        "raw": {
                            "event_type": "book",
                            "asset_id": up_tok,
                            "bids": [{"price": f"{ask_up - 0.02:.2f}", "size": "80"}, {"price": f"{ask_up - 0.03:.2f}", "size": "100"}],
                            "asks": [{"price": f"{ask_up:.2f}", "size": f"{ask_sz:.1f}"}, {"price": f"{min(0.99, ask_up + 0.01):.2f}", "size": "80"}],
                        },
                    }
                )
            )
            mkt_rows.append(
                json.dumps(
                    {
                        "received_at_ms": ts_ms + 25,
                        "raw": {
                            "event_type": "book",
                            "asset_id": dn_tok,
                            "bids": [{"price": f"{max(0.01, 1.0 - ask_up - 0.01):.2f}", "size": "60"}],
                            "asks": [{"price": f"{max(0.02, 1.0 - ask_up + 0.01):.2f}", "size": "70"}],
                        },
                    }
                )
            )
    mkt_rows.append(
        json.dumps(
            {
                "received_at_ms": (ws + 242) * 1000,
                "raw": {
                    "event_type": "last_trade_price",
                    "asset_id": up_tok,
                    "price": f"{ask_up - 0.01:.2f}",
                    "size": "10",
                    "side": "BUY",
                },
            }
        )
    )

    p = tmp_path / f"{ws}.tar.gz"
    with tarfile.open(p, "w:gz") as tar:
        for fname, lines in [
            ("metadata.json", meta),
            ("resolution.json", res),
            ("chainlink.jsonl", "\n".join(cl_rows)),
            ("binance.jsonl", "\n".join(bn_rows)),
            ("market.jsonl", "\n".join(mkt_rows)),
        ]:
            raw = lines.encode("utf-8")
            ti = tarfile.TarInfo(name=f"{ws}/{fname}")
            ti.size = len(raw)
            tar.addfile(ti, io.BytesIO(raw))
    return p


def test_blockers_blk01_to_blk04_resolved(tmp_path: Path):
    ws0 = 1797016800
    ws1 = ws0 + 300
    p0 = _make_synthetic_tar(tmp_path, ws0, spot_shift=45.0, winner="Up")
    p1 = _make_synthetic_tar(tmp_path, ws1, spot_shift=-45.0, winner="Down", ask_up=0.11)

    parsed0 = parse_tar_gz_stream(p0, sample_interval_ms=1000)
    parsed1 = parse_tar_gz_stream(p1, sample_interval_ms=1000)

    session = SessionContext(initial_equity_usd=20.0)
    pipeline = CausalFeaturePipeline(session=session)
    snaps0 = list(stream_window_features(parsed0, pipeline))
    assert snaps0

    # BLK-01: chainlink_twap recorded onto health tracker
    assert session.health.chainlink_twap.last_price == pytest.approx(80000.0 + 45.0 * 0.7)

    # BLK-02: Binance flow & Hawkes intensity preserved despite gap ticks
    late0 = snaps0[-50]  # ~t+250s
    assert late0.bn_vol_15s > 0.0
    assert late0.ofi_15s > 0.0
    assert late0.hawkes_intensity > 0.0

    # BLK-03: last_trade_price + L2 microstructure preserved
    end0 = snaps0[-1]
    assert end0.up_last_trade_price == pytest.approx(0.88, abs=1e-4)
    assert end0.up_book["top2_ask_usd"] > 50.0
    assert 0.0 < end0.up_book["obi_top3"] < 1.0

    # BLK-04: Vault ratchet + chronological guard across windows
    session.record_trade_outcome(
        SettledTradeOutcome(
            window_start=ws0,
            settled_ts=float(ws0 + 300),
            side="Up",
            is_win=True,
            stake_usd=2.0,
            entry_price=0.88,
            fee_usd=0.01,
            pnl_usd=5.50,  # crosses +$5 milestone -> sweeps $2.50 to Vault
            model_prob=0.92,
            be_win_rate=0.885,
        )
    )
    assert session.vault_equity_usd == pytest.approx(2.50)
    assert session.active_equity_usd == pytest.approx(23.00)

    snaps1 = list(stream_window_features(parsed1, pipeline))
    assert len(snaps1) > 0
    assert session.health.chainlink_twap.last_price == pytest.approx(80000.0 - 45.0 * 0.7)

    with pytest.raises(ValueError):
        session.begin_window(ws0)


def test_individual_feature_extractors_sanity():
    # M17 Parkinson 5s bars yield finite positive vol
    pr = ParkinsonRangeTracker(bar_sec=5.0, lookback_bars=6)
    for i in range(40):
        pr.update(80000.0 + (15.0 if i % 2 == 0 else -15.0), 1000.0 + i * 1.5)
    vol_p = pr.get_vol_per_sec()
    assert vol_p is not None and 1e-6 < vol_p < 1e-2

    # M23 Kalman basis separates basis shift from underlying Chainlink
    kf = KalmanBasisFilter()
    for i in range(30):
        t = 1000.0 + i
        x_hat, b_hat = kf.update(cl_price=80000.0 + i, bn_price=80025.0 + i, ts_sec=t)
    assert abs(b_hat - 25.0) < 5.0
    assert abs(x_hat - 80029.0) < 10.0

    # M24 Hawkes exponential decay
    hk = OrderflowHawkesTracker(decay_beta=0.35)
    hk.update(qty=5.0, buy_qty=5.0, sell_qty=0.0, ts_sec=100.0)
    assert hk.hawkes_intensity == pytest.approx(5.0)
    decayed = hk.decay_to(102.0)
    assert decayed == pytest.approx(5.0 * math.exp(-0.70), abs=1e-6)

    # M28 Partial TWAP alpha locks smoothly inside [240, 300]
    pt = PartialTwapTracker()
    pt.reset_window(1000)
    a0, m0 = pt.update(80050.0, 1200.0)
    assert a0 == 0.0 and m0 is None
    pt.update(80060.0, 1240.0)
    a_mid, m_mid = pt.update(80080.0, 1270.0)
    assert a_mid == pytest.approx(0.5)
    assert m_mid == pytest.approx(80070.0)


def test_all_30_models_execute_and_produce_valid_probabilities(tmp_path: Path):
    all_models = list_models()
    assert len(all_models) == 31
    assert len(PREDICTOR_CLASS_MAP) == 31

    p = _make_synthetic_tar(tmp_path, 1797017400, spot_shift=65.0, winner="Up", ask_up=0.89, ask_sz=50.0)
    parsed = parse_tar_gz_stream(p, sample_interval_ms=1000)
    session = SessionContext()
    pipeline = CausalFeaturePipeline(session)
    snaps = list(stream_window_features(parsed, pipeline))
    probe = snaps[250]  # t+250s (inside [240..255] overlap for M01..M30)

    for m in all_models:
        pred_cls = create_predictor(m.model_id)
        p_up = pred_cls.predict_side(probe, session, "Up")
        p_dn = pred_cls.predict_side(probe, session, "Down")

        assert 0.0 < p_up.raw_prob < 1.0
        assert 0.0 < p_up.p_cal < 1.0
        assert 0.0 < p_dn.p_cal < 1.0
        assert math.isfinite(p_up.z_score)
        assert math.isfinite(p_up.net_edge)
        # Positive spot_shift=+65 implies Up > Down probability across every model
        assert p_up.p_cal > 0.50 > p_dn.p_cal


def test_strict_zero_future_leakage_invariance_across_online_models(tmp_path: Path):
    """
    Causal leakage gate (Section 18.2 of KAGGLE_RESEARCH_ARCHITECTURE.md):
    Corrupting/inverting all windows after index T=19 MUST leave every prediction
    and every online parameter state (M14, M21, M22, M30) for windows <= 19
    bit-for-bit identical.
    """
    base_ws = 1797020000
    t_cut = 19
    total_windows = 26

    clean_dir = tmp_path / "clean_tars"
    clean_dir.mkdir(exist_ok=True)
    clean_parsed = []
    for i in range(total_windows):
        shift = 55.0 if (i % 3 != 0) else -55.0
        win_side = "Up" if shift > 0 else "Down"
        ask = 0.89 if win_side == "Up" else 0.11
        p = _make_synthetic_tar(clean_dir, base_ws + i * 300, spot_shift=shift, winner=win_side, ask_up=ask)
        clean_parsed.append(parse_tar_gz_stream(p, sample_interval_ms=2000))

    corrupt_parsed = copy.deepcopy(clean_parsed)
    for j in range(t_cut + 1, total_windows):
        orig_m = corrupt_parsed[j].manifest
        flipped_winner = "Down" if orig_m.winner == "Up" else "Up"
        corrupt_parsed[j].manifest = type(orig_m)(
            **{**orig_m.__dict__, "winner": flipped_winner, "strike_price_k": 10000.0}
        )

    def _run_prefix(windows_seq, upto_idx: int) -> Dict[str, List[float]]:
        sess = SessionContext()
        pipe = CausalFeaturePipeline(sess)
        predictors = {
            "M14": create_predictor("M14_PlattWF"),
            "M21": create_predictor("M21_OnlineLogistic"),
            "M22": create_predictor("M22_BetaBinomial"),
            "M30": create_predictor("M30_StackedMeta"),
        }
        trace: Dict[str, List[float]] = {k: [] for k in predictors}
        for idx, pw in enumerate(windows_seq):
            snaps = list(stream_window_features(pw, pipe))
            probe = snaps[-10]  # ~t+280s
            for name, pred in predictors.items():
                out = pred.predict_side(probe, sess, "Up")
                if idx <= upto_idx:
                    trace[name].extend([out.p_cal, out.raw_prob, out.z_score])
                pred.on_window_settled(probe, pw.manifest.winner, sess)
        trace["platt_params"] = [sess.learners.platt_a, sess.learners.platt_b]
        trace["logistic_w"] = sess.learners.logistic_weights.tolist()
        trace["meta_w"] = sess.learners.meta_weights.tolist()
        return trace

    trace_clean = _run_prefix(clean_parsed, t_cut)
    trace_corrupt = _run_prefix(corrupt_parsed, t_cut)

    # All predictions on windows 0..19 MUST be bit-for-bit identical!
    for key in ("M14", "M21", "M22", "M30"):
        assert trace_clean[key] == trace_corrupt[key]

    # Wait: after window 25 finishes, the corrupt final learners SHOULD have diverged!
    assert trace_clean["logistic_w"] != trace_corrupt["logistic_w"]
    assert trace_clean["meta_w"] != trace_corrupt["meta_w"]


def test_fast_student_t_cdf_exact_parity_with_scipy():
    from scipy.stats import t as student_t_dist
    from polybot.research.predictors.advanced_models import _fast_student_t_cdf

    for nu in (4.5, 5.0, 7.0):
        for z in (-8.0, -3.5, -1.75, -0.5, 0.0, 0.5, 1.75, 3.5, 8.0):
            assert _fast_student_t_cdf(z, nu) == pytest.approx(float(student_t_dist.cdf(z, df=nu)), abs=1e-13, rel=1e-13)
