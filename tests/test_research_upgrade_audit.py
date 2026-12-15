"""
Verification Tests for Research Upgrades & Overfit Audits:
- `M31_M09_M10_Confluence`: Chainlink M09 [0.88, 0.94] + dual-Z confluence (z_cl >= 1.3 & z_bn >= 1.6)
- `R51_SpotCrossHardStop`: >= $12 adverse cross OR >= 1.5s / 6 consecutive ticks AND best_bid >= 0.45
- `R53_TightChopGuard`: ER_120s >= 0.35 + spread stability guard
- `C11_RegimeFilteredKelly`: ER + inverse EWMA vol scaled Kelly with $10 seed / $1 sub-$10 floor
- Overfit & regime diagnostics (`pf_retention_ratio`, `roi_retention_ratio`, `oos_chop_pf`,
  `oos_trend_pf`, `maker_haircut_50_oos_*`, and `overfit_flags`) in Notebook 06 runner.
"""
from __future__ import annotations

import csv
import datetime
import io
import json
import math
import tarfile
from pathlib import Path
from typing import Dict

import pytest

from polybot.research import (
    CompoundingState,
    compose_compounding_stake,
    compose_configuration,
    validate_configuration,
)
from polybot.research.engine import SessionRunner, SimPosition
from polybot.research.engine.rule_evaluator import MultiRuleEvaluator, evaluate_post_entry_exits
from polybot.research.features import FeatureSnapshot, SessionContext
from polybot.research.ingestion import parse_tar_gz_stream, run_streaming_etl
from polybot.research.pipeline.incumbent_benchmark import (
    IncumbentBenchmarkConfig,
    IncumbentBenchmarkRunner,
    compute_candidate_overfit_audit,
)
from polybot.research.predictors import create_predictor


class _MockS3:
    def __init__(self) -> None:
        self.objects: Dict[str, bytes] = {}

    def put_object(self, Bucket: str, Key: str, Body: bytes, **kwargs) -> None:
        self.objects[Key] = bytes(Body)

    def get_object(self, Bucket: str, Key: str) -> Dict[str, object]:
        if Key not in self.objects:
            raise KeyError(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def get_paginator(self, op: str):
        parent = self

        class _Pag:
            def paginate(self, Bucket: str, Prefix: str = ""):
                keys = [k for k in sorted(parent.objects) if k.startswith(Prefix)]
                return [{"Contents": [{"Key": k, "Size": len(parent.objects[k]), "ETag": '"mock"'} for k in keys]}]

        return _Pag()


def _make_snapshot(
    *,
    ws: int = 1797200000,
    elapsed_sec: float = 250.0,
    cl_spot: float = 80045.0,
    cl_twap_60s: float = 80042.0,
    bn_spot: float = 80070.0,
    strike_k: float = 80000.0,
    vol_30s: float = 0.0002,
    up_bid: float = 0.89,
    up_ask: float = 0.90,
    er_120s: float = 0.55,
) -> FeatureSnapshot:
    return FeatureSnapshot(
        window_start=ws,
        window_end=ws + 300,
        timestamp_ms=int((ws + elapsed_sec) * 1000),
        elapsed_sec=elapsed_sec,
        tau_sec=max(0.0, 300.0 - elapsed_sec),
        strike_price_k=strike_k,
        cl_spot=cl_spot,
        cl_twap_60s=cl_twap_60s,
        bn_spot=bn_spot,
        kalman_cl_latent=cl_spot,
        kalman_basis=bn_spot - cl_spot,
        vol_30s=vol_30s,
        vol_180s=vol_30s,
        vol_ratio=1.0,
        vol_parkinson=vol_30s,
        vol_changepoint=0.0,
        vwap_180s=bn_spot,
        std_180s=15.0,
        sma_60s=bn_spot,
        std_60s=15.0,
        ou_theta=0.05,
        ewma_drift_15s=0.5,
        ema_15s=bn_spot,
        ema_60s=bn_spot - 10.0,
        macd_hist=1.0,
        kaufman_er_120s=er_120s,
        roc_10s_z=1.2,
        vel_5s=1.0,
        vel_15s=0.8,
        delta_10s=8.0,
        spot_30s_ago=bn_spot - 10.0,
        variance_ratio_q4=1.1,
        sec_since_last_jump=60.0,
        ofi_5s=2.0,
        ofi_15s=5.0,
        ofi_30s=8.0,
        bn_vol_15s=15.0,
        hawkes_intensity=3.0,
        skew_120s=0.0,
        ex_kurt_120s=0.0,
        twap_locked_alpha=0.2,
        twap_partial_mean=cl_twap_60s,
        persistent_up_sec=10.0,
        persistent_down_sec=0.0,
        up_last_trade_price=up_bid,
        down_last_trade_price=round(1.0 - up_ask, 4),
        max_feed_age_ms=100.0,
        up_book={
            "best_bid": up_bid,
            "best_ask": up_ask,
            "spread": round(up_ask - up_bid, 4),
            "mid": 0.5 * (up_bid + up_ask),
            "microprice": 0.5 * (up_bid + up_ask),
            "obi_top3": 0.25,
            "top2_ask_usd": 120.0,
            "effective_cost_per_share": up_ask,
        },
        down_book={
            "best_bid": round(1.0 - up_ask, 4),
            "best_ask": round(1.0 - up_bid, 4),
            "spread": round(up_ask - up_bid, 4),
            "mid": 1.0 - 0.5 * (up_bid + up_ask),
            "microprice": 1.0 - 0.5 * (up_bid + up_ask),
            "obi_top3": -0.25,
            "top2_ask_usd": 50.0,
            "effective_cost_per_share": round(1.0 - up_bid, 4),
        },
    )


def test_m31_confluence_requires_simultaneous_cl_and_bn_z():
    pred_m31 = create_predictor("M31_M09_M10_Confluence")
    sess = SessionContext(initial_equity_usd=10.0)

    # 1. Both Chainlink (>=1.3) and Binance (>=1.6) strongly confirm Up inside [0.88, 0.94] -> PASS
    snap_ok = _make_snapshot(cl_spot=80140.0, cl_twap_60s=80135.0, bn_spot=80160.0, up_bid=0.89, up_ask=0.90)
    out_ok = pred_m31.predict_side(snap_ok, sess, "Up")
    assert out_ok.passes_model_band is True
    assert out_ok.details["z_cl"] >= 1.30
    assert out_ok.details["z_bn"] >= 1.60

    # 2. Binance lags too weak (z_bn < 1.6) even with strong Chainlink -> REJECTED
    snap_weak_bn = _make_snapshot(cl_spot=80140.0, cl_twap_60s=80135.0, bn_spot=80050.0, up_bid=0.89, up_ask=0.90)
    out_weak_bn = pred_m31.predict_side(snap_weak_bn, sess, "Up")
    assert out_weak_bn.passes_model_band is False
    assert out_weak_bn.details["confluence_ok"] is False

    # 3. Raw Binance spike with weak/neutral Chainlink -> REJECTED
    snap_bn_only = _make_snapshot(cl_spot=80015.0, cl_twap_60s=80010.0, bn_spot=80160.0, up_bid=0.89, up_ask=0.90)
    out_bn_only = pred_m31.predict_side(snap_bn_only, sess, "Up")
    assert out_bn_only.passes_model_band is False

    # 4. Opposite direction disagreement -> REJECTED
    snap_disagree = _make_snapshot(cl_spot=80140.0, cl_twap_60s=80135.0, bn_spot=79850.0, up_bid=0.89, up_ask=0.90)
    out_disagree = pred_m31.predict_side(snap_disagree, sess, "Up")
    assert out_disagree.passes_model_band is False


def test_r51_spot_cross_hard_stop_anti_whipsaw_and_bid_floor(tmp_path: Path):
    # Compatible with R46_TrailingProbStop
    cfg = compose_configuration("M09_088_094", ["R46_TrailingProbStop", "R51_SpotCrossHardStop"], ["C04_Vault"])
    assert cfg.compatibility.is_valid is True

    # 1. Small $4 whipsaw (<$12) for 2 ticks (<6 / <1.5s) with high bid -> MUST NOT exit
    snap_whipsaw = _make_snapshot(bn_spot=79996.0, cl_spot=79996.0, up_bid=0.55, up_ask=0.57)
    dec_whip = evaluate_post_entry_exits(snap_whipsaw, "Up", 0.90, 0.70, 0.92, cfg, adverse_cross_ticks=2, adverse_cross_sec=0.5)
    assert dec_whip.should_exit is False

    # 2. Large $20 cross but dead fire-sale bid (<0.45) -> MUST NOT fire-sale
    snap_empty_bid = _make_snapshot(bn_spot=79980.0, cl_spot=79980.0, up_bid=0.35, up_ask=0.38)
    dec_floor = evaluate_post_entry_exits(snap_empty_bid, "Up", 0.90, 0.60, 0.92, cfg, adverse_cross_ticks=10, adverse_cross_sec=2.5)
    assert dec_floor.should_exit is False

    # 3. True >=$12 cross with bid >= 0.45 -> EXITS immediately via R51
    snap_cross12 = _make_snapshot(bn_spot=79985.0, cl_spot=79985.0, up_bid=0.48, up_ask=0.50)
    dec_cross12 = evaluate_post_entry_exits(snap_cross12, "Up", 0.90, 0.75, 0.92, cfg, adverse_cross_ticks=1, adverse_cross_sec=0.0)
    assert dec_cross12.should_exit is True
    assert dec_cross12.rule_id == "R51_SpotCrossHardStop"

    # 4. Sustained small -$4 cross >= 1.5s / 6 consecutive ticks with bid >= 0.45 -> EXITS via R51
    dec_sustained = evaluate_post_entry_exits(snap_whipsaw, "Up", 0.90, 0.75, 0.92, cfg, adverse_cross_ticks=6, adverse_cross_sec=1.5)
    assert dec_sustained.should_exit is True
    assert dec_sustained.rule_id == "R51_SpotCrossHardStop"

    # 5. End-to-end SessionRunner L2 exit with 400ms latency
    ws = 1797210000
    k = 80000.0
    up_tok, dn_tok = "tok_up", "tok_dn"
    cl_rows, bn_rows, mkt_rows = [], [], []
    for i in range(210, 290):
        ts_ms = (ws + i) * 1000
        # Enter cleanly around t=225..240 with strong bullish momentum, then sharp >=$18 reversal at t>=255
        if i < 255:
            px, bid_u, ask_u = k + 65.0, 0.88, 0.90
        else:
            px, bid_u, ask_u = k - 18.0, 0.49, 0.51
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink_twap", "price": k + (50.0 if i < 255 else -12.0)}))
        bn_rows.append(json.dumps({"timestamp_ms": ts_ms, "price": px, "qty": 1.0, "buy_qty": 0.7, "sell_qty": 0.3, "n": 4}))
        mkt_rows.append(
            json.dumps(
                {
                    "received_at_ms": ts_ms,
                    "raw": {
                        "event_type": "book",
                        "asset_id": up_tok,
                        "bids": [{"price": f"{bid_u:.2f}", "size": "100"}],
                        "asks": [{"price": f"{ask_u:.2f}", "size": "100"}],
                    },
                }
            )
        )
        mkt_rows.append(
            json.dumps(
                {
                    "received_at_ms": ts_ms,
                    "raw": {
                        "event_type": "book",
                        "asset_id": dn_tok,
                        "bids": [{"price": f"{max(0.01, 1.0 - ask_u):.2f}", "size": "100"}],
                        "asks": [{"price": f"{min(0.99, 1.0 - bid_u):.2f}", "size": "100"}],
                    },
                }
            )
        )
    tar_p = tmp_path / f"{ws}.tar.gz"
    with tarfile.open(tar_p, "w:gz") as tar:
        for fn, text in [
            ("metadata.json", json.dumps({"slug": f"btc-updown-5m-{ws}", "window_start": ws, "window_end": ws + 300, "tokens": {"Up": up_tok, "Down": dn_tok}, "K": k})),
            ("resolution.json", json.dumps({"slug": f"btc-updown-5m-{ws}", "winner": "Down", "priceToBeat": k, "finalPrice": k - 20.0})),
            ("chainlink.jsonl", "\n".join(cl_rows)),
            ("binance.jsonl", "\n".join(bn_rows)),
            ("market.jsonl", "\n".join(mkt_rows)),
        ]:
            b = text.encode("utf-8")
            ti = tarfile.TarInfo(name=f"{ws}/{fn}")
            ti.size = len(b)
            tar.addfile(ti, io.BytesIO(b))

    pw = parse_tar_gz_stream(tar_p, sample_interval_ms=1000)
    cfg_r51 = compose_configuration("M09_088_094", ["R51_SpotCrossHardStop"], ["C01_Flat1"])
    rep = SessionRunner(cfg_r51, initial_equity_usd=10.0, base_stake_usd=1.0, sub_initial_base_bet=True).run([pw])
    assert rep.total_trades == 1
    assert rep.trades[0].status == "CLOSED_EARLY"
    assert rep.trades[0].exit_rule_id == "R51_SpotCrossHardStop"
    assert rep.trades[0].pnl_usd > -0.60  # Salvaged ~$0.49 vs -$1.00 full expiry wipeout


def test_r53_tight_chop_guard_and_c11_regime_filtered_kelly():
    cfg_chop = compose_configuration("M31_M09_M10_Confluence", ["R53_TightChopGuard"], ["C11_RegimeFilteredKelly"])
    assert cfg_chop.compatibility.is_valid is True
    ev = MultiRuleEvaluator(cfg_chop)
    sess = SessionContext(initial_equity_usd=10.0)
    pred_fn = create_predictor("M31_M09_M10_Confluence")

    # Choppy ER_120s = 0.25 (< 0.35) -> BLOCKED
    snap_chop = _make_snapshot(cl_spot=80140.0, cl_twap_60s=80135.0, bn_spot=80160.0, er_120s=0.25)
    p_chop = pred_fn.predict_side(snap_chop, sess, "Up")
    assert p_chop.passes_model_band is True
    assert ev.evaluate_tick(snap_chop, p_chop, sess).passed is False

    # Unstable wide spread = 0.06 even with high ER -> BLOCKED
    snap_wide = _make_snapshot(cl_spot=80140.0, cl_twap_60s=80135.0, bn_spot=80160.0, up_bid=0.84, up_ask=0.90, er_120s=0.60)
    p_wide = pred_fn.predict_side(snap_wide, sess, "Up")
    assert ev.evaluate_tick(snap_wide, p_wide, sess).passed is False

    # Clean trend ER = 0.55 and tight spread = 0.01 -> PASSED
    snap_trend = _make_snapshot(cl_spot=80140.0, cl_twap_60s=80135.0, bn_spot=80160.0, up_bid=0.89, up_ask=0.90, er_120s=0.55)
    p_trend = pred_fn.predict_side(snap_trend, sess, "Up")
    assert ev.evaluate_tick(snap_trend, p_trend, sess).passed is True

    # C11 Regime-Filtered Kelly checks
    # Below $10.00 starting equity -> strict $1.00 sub-$10 floor
    s_sub10 = CompoundingState(equity_usd=7.25, peak_equity_usd=10.0, model_prob=0.94, entry_price=0.89, fee_rate=0.002, vol_ratio=0.8, er_120s=0.80)
    assert compose_compounding_stake(["C11_RegimeFilteredKelly"], s_sub10) == 1.00

    # Above $10.00: calm strong trend > turbulent chop, capped <= 0.15 * equity
    s_trend40 = CompoundingState(equity_usd=40.0, peak_equity_usd=40.0, model_prob=0.94, entry_price=0.89, fee_rate=0.002, vol_ratio=0.75, er_120s=0.85)
    s_chop40 = CompoundingState(equity_usd=40.0, peak_equity_usd=40.0, model_prob=0.94, entry_price=0.89, fee_rate=0.002, vol_ratio=1.80, er_120s=0.15)
    stake_trend = compose_compounding_stake(["C11_RegimeFilteredKelly"], s_trend40)
    stake_chop = compose_compounding_stake(["C11_RegimeFilteredKelly"], s_chop40)
    assert 1.00 <= stake_chop < stake_trend <= 6.00  # <= 15% of $40 = $6.00

    # Pairs non-multiplicatively with C10_DailyRiskCapOverlay
    s_capped = CompoundingState(
        equity_usd=40.0,
        peak_equity_usd=40.0,
        day_loss_usd=3.30,
        model_prob=0.94,
        entry_price=0.89,
        fee_rate=0.002,
        vol_ratio=0.75,
        er_120s=0.85,
    )
    assert compose_compounding_stake(["C11_RegimeFilteredKelly", "C10_DailyRiskCapOverlay"], s_capped) <= stake_trend


def test_overfit_audit_diagnostics_and_maker_haircut():
    cfg_maker = compose_configuration("M31_M09_M10_Confluence", ["R07_TwapLead", "R14_Maker"], ["C11_RegimeFilteredKelly"])
    dev_t = [
        SimPosition(
            window_start=1000 + i * 300,
            side="Up",
            order_type="maker",
            entry_price=0.89,
            shares=1.123,
            cost_usd=1.0,
            entry_fee_usd=0.0,
            opened_at_ts=1240.0 + i * 300,
            entry_model_prob=0.92,
            expected_edge=0.03,
            z_score=1.7,
            peak_post_entry_prob=0.92,
            fill_caveat="MAKER_QUEUE_ESTIMATED",
            entry_er_120s=0.50,
            status="SETTLED",
            pnl_usd=0.123 if i < 9 else -1.0,
        )
        for i in range(10)
    ]
    oos_t = [
        SimPosition(
            window_start=10000 + i * 300,
            side="Up",
            order_type="maker",
            entry_price=0.89,
            shares=1.123,
            cost_usd=1.0,
            entry_fee_usd=0.0,
            opened_at_ts=10240.0 + i * 300,
            entry_model_prob=0.92,
            expected_edge=0.03,
            z_score=1.7,
            peak_post_entry_prob=0.92,
            fill_caveat="MAKER_QUEUE_ESTIMATED",
            entry_er_120s=0.20 if i % 2 == 0 else 0.55,
            status="SETTLED",
            pnl_usd=0.10 if i < 6 else -1.0,
        )
        for i in range(8)
    ]
    audit = compute_candidate_overfit_audit(
        config=cfg_maker,
        dev_trades=dev_t,
        oos_trades=oos_t,
        dev_profit_factor=1.50,
        oos_profit_factor=0.30,
        total_days_span=7.0,
        min_days_for_final_tier=14.0,
    )
    assert audit["pf_retention_ratio"] == pytest.approx(0.20, abs=1e-4)
    assert audit["maker_haircut_50_oos_pnl"] == pytest.approx(6 * 0.05 - 2.0, abs=1e-4)
    assert audit["oos_chop_pf"] >= 0.0 and audit["oos_trend_pf"] >= 0.0
    assert set(audit["overfit_flags"]) == {
        "LOW_SAMPLE_OVERFIT_RISK",
        "OVERFIT_DECAY_WARNING",
        "MAKER_QUEUE_ESTIMATED",
        "NEEDS_14D_CERTIFICATION",
    }


def test_notebook_06_upgrade_audit_runner_exports_all_diagnostics(tmp_path: Path):
    mock_s3 = _MockS3()
    tars_dir = tmp_path / "tars"
    tars_dir.mkdir(parents=True, exist_ok=True)
    tar_paths = []
    day0 = int(datetime.datetime(2026, 12, 1, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
    for i in range(12):
        ws = day0 + i * 300
        k = 80000.0
        up_tok, dn_tok = "tok_up", "tok_dn"
        cl_rows, bn_rows, mkt_rows = [], [], []
        for dt in range(210, 275, 2):
            ts_ms = (ws + dt) * 1000
            px = k + 65.0
            cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px}))
            cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink_twap", "price": k + 50.0}))
            bn_rows.append(json.dumps({"timestamp_ms": ts_ms, "price": px, "qty": 1.0, "buy_qty": 0.7, "sell_qty": 0.3, "n": 4}))
            mkt_rows.append(json.dumps({"received_at_ms": ts_ms, "raw": {"event_type": "book", "asset_id": up_tok, "bids": [{"price": "0.88", "size": "100"}], "asks": [{"price": "0.90", "size": "100"}]}}))
            mkt_rows.append(json.dumps({"received_at_ms": ts_ms, "raw": {"event_type": "book", "asset_id": dn_tok, "bids": [{"price": "0.10", "size": "100"}], "asks": [{"price": "0.12", "size": "100"}]}}))
        tar_p = tars_dir / f"btc-updown-5m-{ws}.tar.gz"
        with tarfile.open(tar_p, mode="w:gz") as tar:
            for fn, text in [
                ("metadata.json", json.dumps({"slug": f"btc-updown-5m-{ws}", "window_start": ws, "window_end": ws + 300, "tokens": {"Up": up_tok, "Down": dn_tok}, "K": k})),
                ("resolution.json", json.dumps({"slug": f"btc-updown-5m-{ws}", "winner": "Up", "priceToBeat": k, "finalPrice": k + 65.0})),
                ("chainlink.jsonl", "\n".join(cl_rows)),
                ("binance.jsonl", "\n".join(bn_rows)),
                ("market.jsonl", "\n".join(mkt_rows)),
            ]:
                b = text.encode("utf-8")
                ti = tarfile.TarInfo(name=f"{ws}/{fn}")
                ti.size = len(b)
                tar.addfile(ti, io.BytesIO(b))
        tar_paths.append(tar_p)

    cache_dir = tmp_path / "cache"
    run_streaming_etl(
        output_dir=cache_dir,
        local_tar_paths=tar_paths,
        batch_size=12,
        sample_interval_ms=2000,
        output_format="auto",
    )

    cfg = IncumbentBenchmarkConfig(
        run_id="upgrade_audit_test",
        cache_dir=cache_dir,
        working_dir=tmp_path / "working",
        git_commit_sha="test_sha",
        max_workers=1,
        warmup_windows=2,
        beam_width=1,
        max_incumbent_rules=4,
        expansion_steps=1,
        sub_batch_size=12,
        rule_pool_limit=6,
        b3_max_generations=1,
        b3_mutations=1,
        initial_equity_usd=10.0,
        base_stake_usd=1.0,
        sub_initial_base_bet=True,
        include_upgrade_audit=True,
        n_mc_simulations=50,
    )
    res = IncumbentBenchmarkRunner(cfg, s3_client=mock_s3, bucket="test-bkt").run()
    csv_raw = mock_s3.objects["research/runs/upgrade_audit_test/head_to_head_table.csv"].decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(csv_raw)))
    assert len(rows) > 0
    for col in (
        "pf_retention_ratio",
        "roi_retention_ratio",
        "oos_chop_pf",
        "oos_trend_pf",
        "maker_haircut_50_oos_pnl",
        "maker_haircut_50_oos_pf",
        "overfit_flags",
    ):
        assert col in rows[0]
    assert any("upgrade_m31" in r["group_roles"] for r in rows)
    assert any("maker_experimental" in r["group_roles"] for r in rows)
    val_md = mock_s3.objects["research/runs/upgrade_audit_test/validation_report.md"].decode("utf-8")
    assert "Overfit & Regime Audit Diagnostics" in val_md
