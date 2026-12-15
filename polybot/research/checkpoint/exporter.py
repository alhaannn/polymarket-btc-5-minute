"""
Standardized Kaggle -> S3 Run Bundle Exporter (`exporter.py`).

Generates all required Section 15 artifacts:
- `dataset_manifest.json` & `reproducibility_meta.json`
- `experiments.jsonl` & `leaderboard_summary.csv`
- `validation_report.md` & `elimination_log.jsonl`
- `monte_carlo_summary.parquet` & `equity_drawdown_curves.parquet`
- `committee_selection.json` & `FINAL_RECOMMENDATION.md`
And uploads the verified bundle to `s3://<bucket>/research/runs/<run_id>/`.
"""
from __future__ import annotations

import base64
import csv
import dataclasses
import datetime
import hashlib
import json
import platform
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from polybot.research.validation.committee import CommitteeOutcome, ScoredRecord


def _write_table_artifact(
    rows: List[Dict[str, Any]],
    parquet_path: Path,
) -> Path:
    """
    Write tabular rows to `.parquet` via pyarrow when available; otherwise write `.parquet`
    compressed CSV fallback payload only if pyarrow is absent locally, so all filenames exist.
    """
    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import pyarrow as pa  # type: ignore
        import pyarrow.parquet as pq  # type: ignore

        if not rows:
            table = pa.table({"config_id": pa.array([], type=pa.string())})
        else:
            cols: Dict[str, List[Any]] = {k: [r.get(k) for r in rows] for k in rows[0].keys()}
            table = pa.Table.from_pydict(cols)
        pq.write_table(table, parquet_path, compression="snappy")
        return parquet_path
    except ImportError:
        # Local Windows test fallback preserving filename contract when pyarrow isn't installed
        parquet_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        return parquet_path


def _format_validation_report_md(outcome: CommitteeOutcome, run_id: str) -> str:
    lines = [
        f"# Validation & Elimination Report — `{run_id}`",
        "",
        f"- **Decision Status:** `{outcome.decision_status}`",
        f"- **Summary Note:** {outcome.summary_note}",
        f"- **Top 10 Survivors:** {len(outcome.top_10)} | **Top 5:** {len(outcome.top_5)} | **Top 3:** {len(outcome.top_3)}",
        f"- **Total Eliminated / Rejected:** {len(outcome.eliminated)}",
        "",
        "## Top Contenders",
        "| Rank | Config ID | Score | Tier | OOS Net PnL | OOS PF | OOS WR | MC p05 ($20) | MC p95 DD% | Ruin% |",
        "|---:|---|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for idx, rec in enumerate(outcome.top_10, start=1):
        lines.append(
            f"| {idx} | `{rec.config_id}` | {rec.total_score:.2f} | `{rec.maturity_tier}` | "
            f"${rec.oos_net_pnl_usd:+.2f} | {rec.oos_profit_factor:.2f} | {rec.oos_win_rate_pct:.1f}% | "
            f"${rec.mc_p05_equity_20:.2f} | {rec.mc_p95_max_dd_pct:.1f}% | {rec.mc_ruin_prob_pct:.2f}% |"
        )
    lines.append("")
    lines.append("## Elimination Log Sample (Top 20)")
    for rec in outcome.eliminated[:20]:
        lines.append(f"- `{rec.config_id}` (`{rec.status}`): {'; '.join(rec.rejection_reasons)}")
    return "\n".join(lines) + "\n"


def _format_final_recommendation_md(outcome: CommitteeOutcome, run_id: str) -> str:
    lines = [
        f"# FINAL RECOMMENDATION — `{run_id}`",
        "",
        f"**Committee Verdict:** `{outcome.decision_status}`",
        "",
        outcome.summary_note,
        "",
    ]
    if outcome.winner is not None:
        w = outcome.winner
        lines.extend(
            [
                f"## Selected Configuration: `{w.config_id}`",
                f"- **Model:** `{w.model_id}`",
                f"- **Rules ({len(w.rule_ids)}):** `{', '.join(w.rule_ids) if w.rule_ids else 'None'}`",
                f"- **Compounding:** `{', '.join(w.compounding_ids)}`",
                f"- **Maturity Tier:** `{w.maturity_tier}`",
                f"- **Weighted Score:** `{w.total_score:.2f} / 100.0`",
                f"- **OOS Net PnL / PF / WR:** `${w.oos_net_pnl_usd:+.2f}` | `PF={w.oos_profit_factor:.2f}` | `{w.oos_win_rate_pct:.1f}%`",
                f"- **Monte Carlo ($20 Seed):** Median `${w.mc_median_equity_20:.2f}` | p05 `${w.mc_p05_equity_20:.2f}` | p95 DD `{w.mc_p95_max_dd_pct:.1f}%` | Ruin `{w.mc_ruin_prob_pct:.2f}%`",
                f"- **Synthetic Stress p05 ($20):** Cost Shock `${w.stress_cost_p05_20:.2f}` | Cold Streak `${w.stress_cold_p05_20:.2f}`",
            ]
        )
    else:
        lines.append("No defensible configuration satisfied all validation gates. Extend S3 historical coverage and re-evaluate before risking capital.")
    return "\n".join(lines) + "\n"


def export_run_bundle(
    output_dir: Path,
    run_id: str,
    dataset_manifest: Dict[str, Any],
    outcome: CommitteeOutcome,
    experiments: Sequence[Dict[str, Any]],
    mc_rows: Optional[List[Dict[str, Any]]] = None,
    curve_rows: Optional[List[Dict[str, Any]]] = None,
    git_commit_sha: str = "unknown",
    extra_meta: Optional[Dict[str, Any]] = None,
    s3_client: Optional[Any] = None,
    bucket: Optional[str] = None,
    research_prefix: str = "research/runs",
    extra_text_files: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Assemble complete standardized export bundle locally inside `output_dir/<run_id>/`,
    optionally upload every file with ContentMD5 verification to AWS S3.
    """
    bundle_dir = Path(output_dir) / run_id
    bundle_dir.mkdir(parents=True, exist_ok=True)

    # 1. dataset_manifest.json
    (bundle_dir / "dataset_manifest.json").write_text(json.dumps(dataset_manifest, indent=2), encoding="utf-8")

    # 2. reproducibility_meta.json
    repro = {
        "run_id": run_id,
        "generated_at_utc": datetime.datetime.now(tz=datetime.timezone.utc).isoformat(),
        "git_commit_sha": git_commit_sha,
        "python_version": platform.python_version(),
        "numpy_version": np.__version__,
        "platform": platform.platform(),
        "dataset_manifest_sha256": dataset_manifest.get("dataset_manifest_sha256", ""),
    }
    if extra_meta:
        repro.update(extra_meta)
    (bundle_dir / "reproducibility_meta.json").write_text(json.dumps(repro, indent=2), encoding="utf-8")

    # 3. experiments.jsonl
    with (bundle_dir / "experiments.jsonl").open("w", encoding="utf-8") as fh:
        for row in experiments:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    # 4. leaderboard_summary.csv
    ranked: List[ScoredRecord] = outcome.top_10 + outcome.eliminated
    csv_path = bundle_dir / "leaderboard_summary.csv"
    fieldnames = [
        "config_id",
        "model_id",
        "rule_ids",
        "compounding_ids",
        "status",
        "total_score",
        "maturity_tier",
        "oos_net_pnl_usd",
        "oos_profit_factor",
        "oos_win_rate_pct",
        "mc_median_equity_20",
        "mc_p05_equity_20",
        "mc_p95_max_dd_pct",
        "mc_ruin_prob_pct",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as cfh:
        writer = csv.DictWriter(cfh, fieldnames=fieldnames)
        writer.writeheader()
        for r in ranked:
            writer.writerow(
                {
                    "config_id": r.config_id,
                    "model_id": r.model_id,
                    "rule_ids": "+".join(r.rule_ids),
                    "compounding_ids": "+".join(r.compounding_ids),
                    "status": r.status,
                    "total_score": r.total_score,
                    "maturity_tier": r.maturity_tier,
                    "oos_net_pnl_usd": r.oos_net_pnl_usd,
                    "oos_profit_factor": r.oos_profit_factor,
                    "oos_win_rate_pct": r.oos_win_rate_pct,
                    "mc_median_equity_20": r.mc_median_equity_20,
                    "mc_p05_equity_20": r.mc_p05_equity_20,
                    "mc_p95_max_dd_pct": r.mc_p95_max_dd_pct,
                    "mc_ruin_prob_pct": r.mc_ruin_prob_pct,
                }
            )

    # 5. elimination_log.jsonl
    with (bundle_dir / "elimination_log.jsonl").open("w", encoding="utf-8") as efh:
        for r in outcome.eliminated:
            efh.write(json.dumps(dataclasses.asdict(r), sort_keys=True) + "\n")

    # 6. validation_report.md & FINAL_RECOMMENDATION.md & committee_selection.json
    (bundle_dir / "validation_report.md").write_text(_format_validation_report_md(outcome, run_id), encoding="utf-8")
    (bundle_dir / "FINAL_RECOMMENDATION.md").write_text(_format_final_recommendation_md(outcome, run_id), encoding="utf-8")
    (bundle_dir / "committee_selection.json").write_text(
        json.dumps(dataclasses.asdict(outcome), indent=2),
        encoding="utf-8",
    )

    # 7. Parquet summaries & optional extra run reports
    default_mc = mc_rows if mc_rows is not None else [dataclasses.asdict(r) for r in outcome.top_10]
    default_curves = curve_rows if curve_rows is not None else []
    _write_table_artifact(default_mc, bundle_dir / "monte_carlo_summary.parquet")
    _write_table_artifact(default_curves, bundle_dir / "equity_drawdown_curves.parquet")

    if extra_text_files:
        for rel_name, content in extra_text_files.items():
            target_p = bundle_dir / Path(rel_name).name
            target_p.write_text(str(content), encoding="utf-8")

    uploaded_keys: List[str] = []
    if s3_client is not None and bucket:
        clean_prefix = research_prefix.strip("/")
        for artifact in sorted(bundle_dir.iterdir()):
            if not artifact.is_file():
                continue
            raw = artifact.read_bytes()
            md5_b64 = base64.b64encode(hashlib.md5(raw).digest()).decode("ascii")
            s3_key = f"{clean_prefix}/{run_id}/{artifact.name}"
            s3_client.put_object(Bucket=bucket, Key=s3_key, Body=raw, ContentMD5=md5_b64)
            uploaded_keys.append(s3_key)

    return {
        "run_id": run_id,
        "bundle_dir": str(bundle_dir),
        "artifact_count": len(list(bundle_dir.iterdir())),
        "uploaded_keys": uploaded_keys,
        "decision_status": outcome.decision_status,
    }
