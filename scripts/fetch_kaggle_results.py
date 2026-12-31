"""
Pull verified Kaggle research results from AWS S3 (`research/runs/<run_id>/`)
into local `data/research_results/<run_id>/`.

Defaults strictly to `--light` mode (< 5 MB per run) so heavy `.parquet` and raw
`.jsonl` dumps never bloat the local SSD unless `--full` is explicitly specified.
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from polybot.research.ingestion.s3_client import (  # noqa: E402
    create_s3_client,
    download_verified_object,
    list_s3_objects,
    resolve_s3_config,
)

log = logging.getLogger("polybot.fetch_kaggle_results")

LIGHT_ARTIFACTS = frozenset(
    {
        "FINAL_RECOMMENDATION.md",
        "validation_report.md",
        "leaderboard_summary.csv",
        "committee_selection.json",
        "dataset_manifest.json",
        "reproducibility_meta.json",
        "head_to_head_table.csv",
        "head_to_head_comparison.json",
        "exit_er_ablation_table.csv",
        "er_block_stability.csv",
        "six_bots_signal_baselines.csv",
        "six_bots_full_matrix.csv",
        "six_bots_mc_summary.csv",
        "six_bots_withdrawal_schedule.csv",
        "m08_forensic_losses.csv",
        "high_wr_stage_a_models.csv",
        "high_wr_stage_b_matrix.csv",
        "high_wr_leaderboard_tier_a.csv",
        "high_wr_leaderboard_tier_b.csv",
        "high_wr_mc_summary.csv",
        "PAPER2_SHADOW_RECOMMENDATION.md",
        "m39_forensic_losses.csv",
        "ultra_wr_stage_a.csv",
        "ultra_wr_stage_b.csv",
        "ultra_wr_leaderboard.csv",
        "ultra_wr_mc_summary.csv",
        "PAPER2_UPGRADE_AUDIT.md",
    }
)


def fetch_run_artifacts(
    s3_client: object,
    bucket: str,
    run_id: str,
    out_dir: Path = Path("data/research_results"),
    research_prefix: str = "research/runs",
    full: bool = False,
) -> Dict[str, object]:
    """
    Download artifacts for `run_id` from S3 into `<out_dir>/<run_id>/`.
    In default `--light` mode (`full=False`), only LIGHT_ARTIFACTS are retrieved.
    """
    clean_prefix = research_prefix.strip("/")
    run_prefix = f"{clean_prefix}/{run_id}/"
    objects = list_s3_objects(s3_client, bucket, run_prefix)

    target_root = Path(out_dir) / run_id
    target_root.mkdir(parents=True, exist_ok=True)

    downloaded: List[str] = []
    skipped_cached: List[str] = []
    skipped_heavy: List[str] = []
    failed: List[Dict[str, str]] = []
    total_bytes = 0

    for obj in objects:
        key = str(obj.get("Key", ""))
        if not key or key.endswith("/"):
            continue
        rel = key[len(run_prefix) :] if key.startswith(run_prefix) else Path(key).name
        basename = Path(rel).name
        if not full and basename not in LIGHT_ARTIFACTS:
            skipped_heavy.append(rel)
            continue

        dest = target_root / rel
        res = download_verified_object(
            s3_client=s3_client,
            bucket=bucket,
            key=key,
            dest_path=dest,
            expected_size=int(obj.get("Size", 0)),
            expected_etag=str(obj.get("ETag", "")).strip('"'),
        )
        if res.status in ("DOWNLOADED", "RESUMED"):
            downloaded.append(rel)
            total_bytes += res.total_size_bytes
        elif res.status == "SKIPPED_CACHED":
            skipped_cached.append(rel)
            total_bytes += res.total_size_bytes
        else:
            failed.append({"key": key, "status": res.status, "error": res.error})

    return {
        "run_id": run_id,
        "mode": "full" if full else "light",
        "dest_dir": str(target_root),
        "downloaded_count": len(downloaded),
        "skipped_cached_count": len(skipped_cached),
        "skipped_heavy_count": len(skipped_heavy),
        "failed_count": len(failed),
        "total_bytes": total_bytes,
        "downloaded": downloaded,
        "skipped_heavy": skipped_heavy,
        "failed": failed,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(
        description="Fetch verified Kaggle research artifacts from AWS S3 (--light default protects local disk)."
    )
    parser.add_argument("--run-id", required=True, help="Research run identifier under research/runs/<run_id>/")
    parser.add_argument("--bucket", default=None, help="Override S3 bucket (defaults to env S3_ARCHIVE_BUCKET)")
    parser.add_argument("--region", default=None, help="Override AWS region (defaults to env AWS_REGION)")
    parser.add_argument("--prefix", default="research/runs", help="S3 research runs prefix")
    parser.add_argument("--out-dir", default="data/research_results", help="Local destination root directory")
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument(
        "--light",
        dest="full",
        action="store_false",
        help="Default mode (<5 MB): download summaries/manifests only, skip heavy parquet/jsonl files.",
    )
    mode_grp.add_argument(
        "--full",
        dest="full",
        action="store_true",
        help="Opt-in full mode: also download heavy parquet & raw experiment jsonl artifacts.",
    )
    parser.set_defaults(full=False)
    args = parser.parse_args(argv)

    cfg = resolve_s3_config(bucket=args.bucket, region=args.region, use_kaggle_secrets=False)
    client = create_s3_client(cfg)
    summary = fetch_run_artifacts(
        s3_client=client,
        bucket=cfg.bucket,
        run_id=args.run_id,
        out_dir=Path(args.out_dir),
        research_prefix=args.prefix,
        full=bool(args.full),
    )
    print(
        f"[{summary['mode'].upper()}] run_id={summary['run_id']} dest={summary['dest_dir']} "
        f"downloaded={summary['downloaded_count']} cached={summary['skipped_cached_count']} "
        f"skipped_heavy={summary['skipped_heavy_count']} failed={summary['failed_count']} "
        f"bytes={summary['total_bytes']}"
    )
    return 0 if summary["failed_count"] == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
