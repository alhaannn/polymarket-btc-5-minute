"""
AWS S3 bucket footprint & cost estimation utilities shared by nightly sync and recorder dashboard.
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

DEFAULT_S3_BUCKET = "alphora-polymarket-btc-archive"
DEFAULT_AWS_REGION = "eu-west-1"

# AWS S3 Standard pricing in eu-west-1 (Ireland)
S3_STANDARD_GB_MONTH_USD = 0.023
S3_PUT_LIST_PER_1K_USD = 0.005
S3_GET_PER_1K_USD = 0.0004
S3_EGRESS_FREE_TIER_GB = 100.0
S3_EGRESS_OVERAGE_PER_GB_USD = 0.09

# Estimated steady-state monthly request volume for 5m recorder + nightly sync
DEFAULT_MONTHLY_PUT_LIST_REQUESTS = 9000
DEFAULT_MONTHLY_GET_REQUESTS = 2000


def summarize_s3_objects(
    objects: Mapping[str, Tuple[int, str]] | Iterable[Tuple[str, int]],
) -> Dict[str, Any]:
    """
    Aggregates total bytes and object counts across ALL bucket prefixes (`raw/`, `dbs/`,
    `research/`, `status/`, `other/`).
    """
    if isinstance(objects, Mapping):
        items = ((str(k), int(v[0])) for k, v in objects.items())
    else:
        items = ((str(k), int(sz)) for k, sz in objects)

    buckets: Dict[str, Dict[str, int]] = {
        "raw": {"bytes": 0, "objects": 0},
        "dbs": {"bytes": 0, "objects": 0},
        "research": {"bytes": 0, "objects": 0},
        "status": {"bytes": 0, "objects": 0},
        "other": {"bytes": 0, "objects": 0},
    }
    total_bytes = 0
    total_objects = 0

    for key, size_bytes in items:
        sz = max(0, int(size_bytes))
        total_bytes += sz
        total_objects += 1
        if key.startswith("raw/"):
            grp = "raw"
        elif key.startswith("dbs/"):
            grp = "dbs"
        elif key.startswith("research/"):
            grp = "research"
        elif key.startswith("status/"):
            grp = "status"
        else:
            grp = "other"
        buckets[grp]["bytes"] += sz
        buckets[grp]["objects"] += 1

    gb_div = 1024 ** 3
    mb_div = 1024 ** 2

    return {
        "s3_total_bytes": total_bytes,
        "s3_total_gb": round(total_bytes / gb_div, 3),
        "s3_raw_gb": round(buckets["raw"]["bytes"] / gb_div, 3),
        "s3_dbs_mb": round(buckets["dbs"]["bytes"] / mb_div, 2),
        "s3_research_mb": round(buckets["research"]["bytes"] / mb_div, 2),
        "s3_status_mb": round(buckets["status"]["bytes"] / mb_div, 2),
        "s3_other_mb": round(buckets["other"]["bytes"] / mb_div, 2),
        "s3_total_objects": total_objects,
        "prefixes": buckets,
    }


def estimate_s3_monthly_bill(
    total_bytes: int,
    total_objects: int = 0,
    raw_bytes: Optional[int] = None,
    days_observed: int = 0,
    daily_growth_gb: Optional[float] = None,
    monthly_put_list_requests: Optional[int] = None,
    monthly_get_requests: int = DEFAULT_MONTHLY_GET_REQUESTS,
    monthly_egress_gb: float = 0.0,
    region: str = DEFAULT_AWS_REGION,
) -> Dict[str, Any]:
    """
    Estimates AWS S3 Standard monthly cost (USD) for the live bucket footprint plus
    a 30-day forward growth projection based on observed raw archive growth rate.
    """
    gb_div = 1024 ** 3
    current_gb = max(0.0, float(total_bytes)) / gb_div

    if daily_growth_gb is not None:
        inferred_growth_gb = max(0.0, float(daily_growth_gb))
    elif days_observed > 0 and (raw_bytes or total_bytes) > 0:
        basis_bytes = raw_bytes if (raw_bytes is not None and raw_bytes > 0) else total_bytes
        inferred_growth_gb = (float(basis_bytes) / gb_div) / float(days_observed)
    else:
        inferred_growth_gb = 0.0

    projected_30d_gb = current_gb + (30.0 * inferred_growth_gb)

    if monthly_put_list_requests is None:
        put_list_req = DEFAULT_MONTHLY_PUT_LIST_REQUESTS if total_objects > 0 else 0
    else:
        put_list_req = max(0, int(monthly_put_list_requests))

    get_req = max(0, int(monthly_get_requests)) if total_objects > 0 else 0

    storage_usd = current_gb * S3_STANDARD_GB_MONTH_USD
    projected_storage_usd = projected_30d_gb * S3_STANDARD_GB_MONTH_USD
    requests_usd = (
        (put_list_req / 1000.0) * S3_PUT_LIST_PER_1K_USD
        + (get_req / 1000.0) * S3_GET_PER_1K_USD
    )
    billable_egress_gb = max(0.0, float(monthly_egress_gb) - S3_EGRESS_FREE_TIER_GB)
    egress_usd = billable_egress_gb * S3_EGRESS_OVERAGE_PER_GB_USD

    current_monthly_usd = storage_usd + requests_usd + egress_usd
    projected_30d_monthly_usd = projected_storage_usd + requests_usd + egress_usd

    return {
        "region": region,
        "storage_rate_per_gb_usd": S3_STANDARD_GB_MONTH_USD,
        "current_gb": round(current_gb, 3),
        "daily_growth_gb": round(inferred_growth_gb, 3),
        "projected_30d_gb": round(projected_30d_gb, 3),
        "storage_usd": round(storage_usd, 3),
        "requests_usd": round(requests_usd, 3),
        "egress_usd": round(egress_usd, 3),
        "current_monthly_usd": round(current_monthly_usd, 3),
        "projected_30d_monthly_usd": round(projected_30d_monthly_usd, 3),
        "pricing_basis": (
            f"AWS S3 Standard {region} (${S3_STANDARD_GB_MONTH_USD:.3f}/GB-mo + "
            "PUT/LIST/GET; intra-region EC2/100GB free-tier egress)"
        ),
    }


def scan_s3_bucket_usage(
    bucket: Optional[str] = None,
    region: Optional[str] = None,
    s3_client: Optional[Any] = None,
    days_observed: int = 0,
) -> Dict[str, Any]:
    """
    Lists ALL objects across the entire S3 bucket (all prefixes) and returns
    usage metrics plus AWS S3 monthly bill estimation.
    """
    target_bucket = bucket or os.getenv("S3_ARCHIVE_BUCKET", DEFAULT_S3_BUCKET)
    target_region = region or os.getenv("AWS_REGION", DEFAULT_AWS_REGION)

    client = s3_client
    if client is None:
        import boto3
        from botocore.config import Config

        cfg = Config(
            region_name=target_region,
            connect_timeout=2,
            read_timeout=5,
            retries={"max_attempts": 1},
        )
        client = boto3.client("s3", region_name=target_region, config=cfg)

    all_objects: Dict[str, Tuple[int, str]] = {}
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=target_bucket, Prefix=""):
        for obj in page.get("Contents", []) or []:
            key = str(obj["Key"])
            size = int(obj.get("Size", 0))
            etag = str(obj.get("ETag", "")).strip('"')
            all_objects[key] = (size, etag)

    summary = summarize_s3_objects(all_objects)
    raw_bytes = int(summary["prefixes"]["raw"]["bytes"])
    bill = estimate_s3_monthly_bill(
        total_bytes=int(summary["s3_total_bytes"]),
        total_objects=int(summary["s3_total_objects"]),
        raw_bytes=raw_bytes,
        days_observed=days_observed,
        region=target_region,
    )

    return {
        "bucket": target_bucket,
        "region": target_region,
        "fetched_at_ts": time.time(),
        **summary,
        "s3_bill_estimate": bill,
    }
