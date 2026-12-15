"""
Verification Tests for:
- EC2 paper (`CFG_0934`), paper1 (`CFG_0932`), paper2 (`CFG_0935`) IncumbentSpec mapping
- `$10.00` starting equity + `$1.00` sub-`$10` base-bet floor (`enforce_sub_initial_base_bet`, SessionRunner, MC)
- 6-model Head-to-Head Tournament (`IncumbentBenchmarkRunner`): `+4`-rule discovery on paper/paper1/paper2
  while loading 3 cached `M09` winners without re-searching Stage A/B, plus `head_to_head_table.csv` S3 export
- Valid nbformat 4 & zero-edit defaults in `06_paper_vs_challengers_benchmark.ipynb` and `05_unified_research_pipeline.ipynb`
"""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any, Dict, List

import pytest

from polybot.research import compose_configuration
from polybot.research.engine import SessionRunner, enforce_sub_initial_base_bet
from polybot.research.features import precompute_window_feature_panels
from polybot.research.ingestion import parse_tar_gz_stream, run_streaming_etl
from polybot.research.pipeline import (
    CACHED_CHALLENGER_TRIPLES,
    EC2_INCUMBENT_SPECS,
    IncumbentBenchmarkConfig,
    IncumbentBenchmarkRunner,
    load_cached_challengers,
)
from polybot.research.validation import run_monte_carlo_stress


def _write_window_tar(
    tmp_dir: Path,
    ws: int,
    spot_shift: float = 65.0,
    winner: str = "Up",
    ask_up: float = 0.89,
    bid_up: float = 0.87,
) -> Path:
    k = 80000.0
    up_tok, dn_tok = "tok_up", "tok_dn"
    meta = json.dumps(
        {"slug": f"btc-updown-5m-{ws}", "window_start": ws, "window_end": ws + 300, "tokens": {"Up": up_tok, "Down": dn_tok}, "K": k}
    )
    res = json.dumps(
        {"slug": f"btc-updown-5m-{ws}", "winner": winner, "priceToBeat": k, "finalPrice": k + spot_shift}
    )
    cl_rows, bn_rows, mkt_rows = [], [], []
    for dt in range(215, 275, 2):
        ts_ms = (ws + dt) * 1000
        px = k + spot_shift + (0.4 if dt % 4 == 0 else -0.4)
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink", "price": px}))
        cl_rows.append(json.dumps({"timestamp_ms": ts_ms, "feed": "chainlink_twap", "price": k + spot_shift * 0.85}))
        bn_rows.append(json.dumps({"timestamp_ms": ts_ms, "price": px, "qty": 1.0, "buy_qty": 0.7, "sell_qty": 0.3, "n": 4}))
        mkt_rows.append(
            json.dumps(
                {
                    "received_at_ms": ts_ms,
                    "raw": {
                        "event_type": "book",
                        "asset_id": up_tok,
                        "bids": [{"price": f"{bid_up:.2f}", "size": "100"}],
                        "asks": [{"price": f"{ask_up:.2f}", "size": "100"}],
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
                        "bids": [{"price": f"{max(0.01, 1.0 - ask_up):.2f}", "size": "100"}],
                        "asks": [{"price": f"{min(0.99, 1.0 - bid_up):.2f}", "size": "100"}],
                    },
                }
            )
        )
    p = tmp_dir / f"{ws}.tar.gz"
    with tarfile.open(p, "w:gz") as tar:
        for fn, s in [
            ("metadata.json", meta),
            ("resolution.json", res),
            ("chainlink.jsonl", "\n".join(cl_rows)),
            ("binance.jsonl", "\n".join(bn_rows)),
            ("market.jsonl", "\n".join(mkt_rows)),
        ]:
            b = s.encode("utf-8")
            ti = tarfile.TarInfo(name=f"{ws}/{fn}")
            ti.size = len(b)
            tar.addfile(ti, io.BytesIO(b))
    return p


class _TournamentMockS3:
    def __init__(self):
        self.objects: Dict[str, bytes] = {}
        self.get_keys: List[str] = []

    def put_object(self, Bucket: str, Key: str, Body: bytes, **kwargs: Any) -> None:
        self.objects[Key] = bytes(Body)

    def get_object(self, Bucket: str, Key: str, **kwargs: Any) -> Dict[str, Any]:
        self.get_keys.append(Key)
        data = self.objects[Key]

        class _Body:
            def read(self_inner) -> bytes:
                return data

        return {"Body": _Body()}


def test_ec2_incumbent_specs_match_deployed_parameters():
    by_slot = {s.slot_name: s for s in EC2_INCUMBENT_SPECS}
    assert set(by_slot.keys()) == {"paper", "paper1", "paper2"}
    assert by_slot["paper"].variant_code == "CFG_0934"
    assert by_slot["paper"].model_id == "M13_BnLead"
    assert by_slot["paper"].baseline_rules == ("R07_TwapLead",)
    assert by_slot["paper"].deployed_compounding == "C04_Vault"

    assert by_slot["paper1"].variant_code == "CFG_0932"
    assert by_slot["paper1"].deployed_compounding == "C02_Smooth10"

    assert by_slot["paper2"].variant_code == "CFG_0935"
    assert by_slot["paper2"].deployed_compounding == "C05_VolAdapt"


def test_sub_initial_base_bet_floor_below_ten_dollars(tmp_path: Path):
    # Direct sizing guard unit assertions
    assert enforce_sub_initial_base_bet(8.50, 10.0, 0.85, base_stake_usd=1.0, sub_initial_base_bet=True) == 1.00
    assert enforce_sub_initial_base_bet(8.50, 10.0, 0.0, base_stake_usd=1.0, sub_initial_base_bet=True) == 1.00
    assert enforce_sub_initial_base_bet(0.80, 10.0, 1.0, base_stake_usd=1.0, sub_initial_base_bet=True) == 0.00
    assert enforce_sub_initial_base_bet(15.0, 10.0, 1.50, base_stake_usd=1.0, sub_initial_base_bet=True) == 1.50

    # SessionRunner continues placing $1.00 bets after losing below $10.00 starting equity
    base_ws = 1797300000
    parsed = []
    for i in range(4):
        # First window loses -> equity drops to ~$9.00; subsequent windows win!
        win = "Down" if i == 0 else "Up"
        p = _write_window_tar(tmp_path, base_ws + i * 300, spot_shift=65.0, winner=win, ask_up=0.89, bid_up=0.87)
        parsed.append(parse_tar_gz_stream(p, sample_interval_ms=1000))

    panels = precompute_window_feature_panels(parsed, default_stake_usd=1.0, max_workers=1)
    # Use C04_Vault + C10_DailyRiskCapOverlay which might otherwise throttle after a -$1 loss on $10!
    cfg = compose_configuration("M13_BnLead", ["R07_TwapLead"], ["C04_Vault", "C10_DailyRiskCapOverlay"])
    rep = SessionRunner(
        cfg,
        initial_equity_usd=10.0,
        base_stake_usd=1.0,
        sub_initial_base_bet=True,
    ).run(parsed, precomputed_panels=panels)

    assert len(rep.trades) == 4
    assert rep.trades[0].pnl_usd < 0  # Dropped below $10.00!
    assert rep.trades[1].cost_usd == pytest.approx(1.00, abs=0.05)  # Continued taking $1.00 base bet below $10!

    # Monte Carlo $10 seed supports sub_initial_base_bet=True cleanly
    mc = run_monte_carlo_stress(
        cfg.config_id,
        rep.trades,
        n_simulations=500,
        horizon_trades=20,
        backend="cpu",
        chunk_size=250,
        sub_initial_base_bet=True,
        base_stake_usd=1.0,
    )
    assert mc.baseline_10.n_simulations == 500


def test_load_cached_challengers_from_s3_and_fallback():
    mock_s3 = _TournamentMockS3()
    cfgs_fallback = load_cached_challengers("kaggle_run_phase2_final", s3_client=mock_s3, bucket="test-bkt")
    assert len(cfgs_fallback) == 3
    assert [c.config_id for c in cfgs_fallback] == [
        compose_configuration(m, list(r), list(c)).config_id for m, r, c in CACHED_CHALLENGER_TRIPLES
    ]

    payload = {
        "top_3": [
            {"model_id": "M09_088_094", "rule_ids": ["R07_TwapLead", "R46_TrailingProbStop"], "compounding_ids": ["C04_Vault", "C10_DailyRiskCapOverlay"]},
            {"model_id": "M09_088_094", "rule_ids": ["R07_TwapLead", "R46_TrailingProbStop"], "compounding_ids": ["C04_Vault"]},
            {"model_id": "M09_088_094", "rule_ids": ["R07_TwapLead", "R46_TrailingProbStop"], "compounding_ids": ["C04_Vault", "C08_EquityEMAOverlay"]},
        ]
    }
    mock_s3.put_object("test-bkt", "research/runs/kaggle_run_phase2_final/committee_selection.json", json.dumps(payload).encode("utf-8"))
    cfgs_s3 = load_cached_challengers("kaggle_run_phase2_final", s3_client=mock_s3, bucket="test-bkt")
    assert len(cfgs_s3) == 3
    assert cfgs_s3[0].config_id == "M09__R07+R46__C04+C10"


def test_incumbent_benchmark_tournament_end_to_end(tmp_path: Path):
    cache_dir = tmp_path / "cache"
    tars_dir = tmp_path / "tars"
    tars_dir.mkdir()
    base_ws = 1797320000
    tars = [_write_window_tar(tars_dir, base_ws + i * 300, spot_shift=65.0, winner="Up", ask_up=0.89, bid_up=0.87) for i in range(14)]
    run_streaming_etl(output_dir=cache_dir, local_tar_paths=tars, batch_size=20, sample_interval_ms=1000, output_format="auto")

    mock_s3 = _TournamentMockS3()
    cfg = IncumbentBenchmarkConfig(
        run_id="paper_vs_challengers_test",
        challenger_run_id="kaggle_run_phase2_final",
        cache_dir=cache_dir,
        working_dir=tmp_path / "working",
        git_commit_sha="test_sha",
        max_workers=1,
        warmup_windows=3,
        beam_width=2,
        max_incumbent_rules=4,
        expansion_steps=1,
        sub_batch_size=4,
        rule_pool_limit=6,
        b3_max_generations=1,
        b3_mutations=1,
        initial_equity_usd=10.0,
        base_stake_usd=1.0,
        sub_initial_base_bet=True,
        n_mc_simulations=100,
    )
    res = IncumbentBenchmarkRunner(cfg, s3_client=mock_s3, bucket="test-bkt").run()

    assert len(res.enhancements) == 3
    for enh in res.enhancements:
        assert len(enh.enhanced_rules) == 4
    assert len(res.challenger_configs) == 3
    assert len(res.head_to_head_rows) > 0
    assert "research/runs/paper_vs_challengers_test/head_to_head_table.csv" in mock_s3.objects
    assert "research/runs/paper_vs_challengers_test/head_to_head_comparison.json" in mock_s3.objects
    assert "research/runs/paper_vs_challengers_test/FINAL_RECOMMENDATION.md" in mock_s3.objects
    assert "research/checkpoints/paper_vs_challengers_test/experiment_ledger.db" in mock_s3.objects


def test_notebook_06_benchmark_valid_nbformat_and_defaults():
    nb_path = Path(__file__).resolve().parents[1] / "kaggle" / "notebooks" / "06_paper_vs_challengers_benchmark.ipynb"
    assert nb_path.exists()
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    assert nb.get("nbformat") == 4
    joined = "\n".join("".join(c.get("source", [])) for c in nb.get("cells", []))
    assert '"upgrade_audit_w1"' in joined
    assert "POLYBOT_RUN_ID" in joined
    assert "INCLUDE_UPGRADE_AUDIT = True" in joined
    assert '"kaggle_run_phase2_final"' in joined
    assert "INITIAL_EQUITY_USD = 10.0" in joined
    assert "BASE_STAKE_USD = 1.0" in joined
    assert "SUB_INITIAL_BASE_BET = True" in joined
    assert "IncumbentBenchmarkRunner" in joined
    assert "head_to_head_rows" in joined

    from polybot.research.pipeline import UnifiedPipelineConfig

    assert UnifiedPipelineConfig().include_incumbents is False
    nb05_path = Path(__file__).resolve().parents[1] / "kaggle" / "notebooks" / "05_unified_research_pipeline.ipynb"
    nb05 = json.loads(nb05_path.read_text(encoding="utf-8"))
    nb05_joined = "\n".join("".join(c.get("source", [])) for c in nb05.get("cells", []))
    assert "INCLUDE_INCUMBENTS = False" in nb05_joined
    assert "paper1" not in nb05_joined
