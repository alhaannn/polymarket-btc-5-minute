# Kaggle Quantitative Research Runtime

This directory orchestrates the **off-laptop Kaggle research pipeline** defined in `../KAGGLE_RESEARCH_ARCHITECTURE.md`.

## Prerequisites (Configure in Kaggle Add-ons -> Secrets)
Set these Secrets in every Kaggle Notebook (never paste keys inside cells or commit secrets to Git):
- `AWS_ACCESS_KEY_ID` — Least-privilege IAM key for S3 (`raw/*` & `status/*` read, `research/*` read/write).
- `AWS_SECRET_ACCESS_KEY` — Paired IAM secret key.
- `AWS_SESSION_TOKEN` — *(Optional)* STS temporary session token.
- `S3_ARCHIVE_BUCKET` — Default `alphora-polymarket-btc-archive` (overridable cleanly on bucket migration).
- `AWS_REGION` — Default `eu-west-1`.

## Notebook Execution Order
1. **`notebooks/00_s3_etl_to_parquet.ipynb`** *(Phase 2A)*:
   - Authenticates via Kaggle Secrets (`polybot.research.ingestion.resolve_s3_config()`).
   - Lists `raw/<window_start>.tar.gz` archives on S3.
   - Streams `B = 100` windows per batch into `/kaggle/tmp/raw_batch`, verifies size + MD5 `ETag`, writes flat `float32`/`int64` Apache Parquet shards to `/kaggle/working/parquet_cache/shards/`, logs corrupt archives to `quarantine_log.jsonl`, writes `dataset_manifest.json` with `dataset_manifest_sha256`, and unlinks temporary `.tar.gz` files after every batch.
2. *(Upcoming Phases 2B–2D)*: Notebooks `01`–`04` for Engine Parity, Stage A–B Multi-Rule Search, Stage C–D Compounding + 10k Monte Carlo, and Top 10 -> 5 -> 3 -> 1 Committee Export.

## Syncing Results Back Locally
On the local machine (default `--light` mode downloads `< 5 MB` summary reports only, protecting your 512 GB SSD):
```bash
python scripts/fetch_kaggle_results.py --run-id <run_id>
```
Pass `--full` ONLY when full `.parquet` / `.jsonl` trade-by-trade dumps are explicitly required.
