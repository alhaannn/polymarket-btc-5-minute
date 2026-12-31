"""
Secure AWS S3 Client for Kaggle Research Ingestion & Result Transfer.

Authenticates strictly via environment variables or Kaggle Secrets:
- AWS_ACCESS_KEY_ID
- AWS_SECRET_ACCESS_KEY
- AWS_SESSION_TOKEN (optional, for temporary STS credentials)
- S3_ARCHIVE_BUCKET (default: alphora-polymarket-btc-archive)
- AWS_REGION (default: eu-west-1)

Never logs, prints, or serializes secret values.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("polybot.research.ingestion.s3")

DEFAULT_S3_BUCKET = "alphora-polymarket-btc-archive"
DEFAULT_AWS_REGION = "eu-west-1"
_HEX_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_TAR_ARCHIVE_RE = re.compile(r"(\d+)\.tar\.gz$")


@dataclass(frozen=True)
class S3ResearchConfig:
    bucket: str = DEFAULT_S3_BUCKET
    region: str = DEFAULT_AWS_REGION
    raw_prefix: str = "raw/"
    research_prefix: str = "research/runs/"
    aws_access_key_id: Optional[str] = None
    aws_secret_access_key: Optional[str] = None
    aws_session_token: Optional[str] = None

    def __repr__(self) -> str:
        """Redact sensitive credential fields in repr/tracebacks."""
        ak_state = "<SET>" if self.aws_access_key_id else "<UNSET>"
        sk_state = "<SET>" if self.aws_secret_access_key else "<UNSET>"
        st_state = "<SET>" if self.aws_session_token else "<UNSET>"
        return (
            f"S3ResearchConfig(bucket={self.bucket!r}, region={self.region!r}, "
            f"raw_prefix={self.raw_prefix!r}, research_prefix={self.research_prefix!r}, "
            f"aws_access_key_id={ak_state}, aws_secret_access_key={sk_state}, "
            f"aws_session_token={st_state})"
        )


@dataclass(frozen=True)
class S3ArchiveObject:
    key: str
    filename: str
    window_start: int
    size_bytes: int
    etag: str


@dataclass(frozen=True)
class DownloadResult:
    key: str
    local_path: Path
    status: str  # "DOWNLOADED" | "RESUMED" | "SKIPPED_CACHED" | "FAILED_INTEGRITY" | "FAILED_ERROR"
    bytes_transferred: int
    total_size_bytes: int
    md5_hex: str
    error: str = ""


def _read_kaggle_secret(secret_name: str) -> Optional[str]:
    """Read secret from Kaggle UserSecretsClient if running inside Kaggle runtime."""
    try:
        from kaggle_secrets import UserSecretsClient  # type: ignore
    except ImportError:
        return None
    try:
        val = UserSecretsClient().get_secret(secret_name)
        return str(val).strip() if val else None
    except Exception:
        return None


def resolve_s3_config(
    bucket: Optional[str] = None,
    region: Optional[str] = None,
    raw_prefix: str = "raw/",
    research_prefix: str = "research/runs/",
    use_kaggle_secrets: bool = True,
) -> S3ResearchConfig:
    """Resolve AWS credentials and S3 bucket parameters from env vars or Kaggle Secrets."""
    def _lookup(env_name: str, default: Optional[str] = None) -> Optional[str]:
        val = os.getenv(env_name, "").strip()
        if val:
            return val
        if use_kaggle_secrets:
            k_val = _read_kaggle_secret(env_name)
            if k_val:
                return k_val
        return default

    resolved_bucket = (bucket or _lookup("S3_ARCHIVE_BUCKET", DEFAULT_S3_BUCKET) or DEFAULT_S3_BUCKET).strip()
    resolved_region = (region or _lookup("AWS_REGION", DEFAULT_AWS_REGION) or DEFAULT_AWS_REGION).strip()
    return S3ResearchConfig(
        bucket=resolved_bucket,
        region=resolved_region,
        raw_prefix=raw_prefix,
        research_prefix=research_prefix,
        aws_access_key_id=_lookup("AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=_lookup("AWS_SECRET_ACCESS_KEY"),
        aws_session_token=_lookup("AWS_SESSION_TOKEN"),
    )


def create_s3_client(config: S3ResearchConfig) -> Any:
    """Create a configured boto3 S3 client without logging secrets."""
    import boto3
    from botocore.config import Config

    cfg = Config(region_name=config.region, max_pool_connections=24, retries={"max_attempts": 4, "mode": "standard"})
    kwargs: Dict[str, Any] = {"region_name": config.region, "config": cfg}
    if config.aws_access_key_id and config.aws_secret_access_key:
        kwargs["aws_access_key_id"] = config.aws_access_key_id
        kwargs["aws_secret_access_key"] = config.aws_secret_access_key
        if config.aws_session_token:
            kwargs["aws_session_token"] = config.aws_session_token
    return boto3.client("s3", **kwargs)


def compute_file_md5(path: Path) -> Tuple[int, str]:
    """Compute exact byte count and hex MD5 digest cleanly via streaming chunks."""
    hasher = hashlib.md5()
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            size += len(chunk)
            hasher.update(chunk)
    return size, hasher.hexdigest()


def verify_file_integrity(
    path: Path,
    expected_size: int,
    expected_etag: str,
) -> Tuple[bool, str, str]:
    """
    Validate file size and MD5 hex against S3 ETag (single-part ETag == 32-char MD5).
    Returns (ok, error_msg, computed_md5_hex).
    """
    if not path.exists():
        return False, "file missing", ""
    actual_size, md5_hex = compute_file_md5(path)
    if expected_size > 0 and actual_size != expected_size:
        return False, f"size mismatch (local={actual_size}, expected={expected_size})", md5_hex
    clean_etag = str(expected_etag or "").strip('"').strip()
    if clean_etag and _HEX_MD5_RE.match(clean_etag) and md5_hex.lower() != clean_etag.lower():
        return False, f"md5 mismatch (local={md5_hex}, etag={clean_etag})", md5_hex
    return True, "", md5_hex


def list_s3_objects(s3_client: Any, bucket: str, prefix: str) -> List[Dict[str, Any]]:
    """Paginate S3 object listings cleanly using list_objects_v2."""
    items: List[Dict[str, Any]] = []
    if hasattr(s3_client, "get_paginator"):
        paginator = s3_client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []) or []:
                items.append(dict(obj))
    else:
        resp = s3_client.list_objects_v2(Bucket=bucket, Prefix=prefix)
        for obj in resp.get("Contents", []) or []:
            items.append(dict(obj))
    return items


def list_raw_archives(
    s3_client: Any,
    bucket: str,
    prefix: str = "raw/",
) -> List[S3ArchiveObject]:
    """Discover chronological <window_start>.tar.gz archives stored under S3 prefix."""
    archives: List[S3ArchiveObject] = []
    for obj in list_s3_objects(s3_client, bucket, prefix):
        key = str(obj.get("Key", ""))
        m = _TAR_ARCHIVE_RE.search(key.split("/")[-1])
        if not m:
            continue
        archives.append(
            S3ArchiveObject(
                key=key,
                filename=key.split("/")[-1],
                window_start=int(m.group(1)),
                size_bytes=int(obj.get("Size", 0)),
                etag=str(obj.get("ETag", "")).strip('"'),
            )
        )
    archives.sort(key=lambda a: a.window_start)
    return archives


def _read_body_chunks(body: Any, chunk_size: int = 262144) -> bytes:
    """Safely drain either botocore StreamingBody or file-like/bytes objects."""
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    if hasattr(body, "iter_chunks"):
        return b"".join(body.iter_chunks(chunk_size=chunk_size))
    return body.read()


def download_verified_object(
    s3_client: Any,
    bucket: str,
    key: str,
    dest_path: Path,
    expected_size: Optional[int] = None,
    expected_etag: str = "",
    max_attempts: int = 3,
    chunk_size: int = 262144,
) -> DownloadResult:
    """
    Download an S3 object with resumable `.part` transfer, size + MD5 ETag verification,
    and atomic move into `dest_path`.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if expected_size is None or not expected_etag:
        try:
            head = s3_client.head_object(Bucket=bucket, Key=key)
            if expected_size is None:
                expected_size = int(head.get("ContentLength", 0))
            if not expected_etag:
                expected_etag = str(head.get("ETag", "")).strip('"')
        except Exception as exc:
            return DownloadResult(
                key=key,
                local_path=dest_path,
                status="FAILED_ERROR",
                bytes_transferred=0,
                total_size_bytes=0,
                md5_hex="",
                error=f"head_object failed: {exc}",
            )

    exp_size = int(expected_size or 0)
    if dest_path.exists():
        ok, _, md5_hex = verify_file_integrity(dest_path, exp_size, expected_etag)
        if ok:
            return DownloadResult(
                key=key,
                local_path=dest_path,
                status="SKIPPED_CACHED",
                bytes_transferred=0,
                total_size_bytes=dest_path.stat().st_size,
                md5_hex=md5_hex,
            )

    part_path = Path(f"{dest_path}.part")
    bytes_transferred = 0
    resumed = False
    last_err = ""

    for attempt in range(1, max_attempts + 1):
        try:
            existing_part_size = part_path.stat().st_size if part_path.exists() else 0
            if exp_size > 0 and 0 < existing_part_size < exp_size:
                get_kwargs: Dict[str, Any] = {
                    "Bucket": bucket,
                    "Key": key,
                    "Range": f"bytes={existing_part_size}-",
                }
                mode = "ab"
                resumed = True
            else:
                if part_path.exists():
                    part_path.unlink()
                get_kwargs = {"Bucket": bucket, "Key": key}
                mode = "wb"
                resumed = False

            resp = s3_client.get_object(**get_kwargs)
            body = resp["Body"]
            with part_path.open(mode) as fh:
                if hasattr(body, "iter_chunks"):
                    for chunk in body.iter_chunks(chunk_size=chunk_size):
                        fh.write(chunk)
                        bytes_transferred += len(chunk)
                else:
                    data = _read_body_chunks(body, chunk_size=chunk_size)
                    fh.write(data)
                    bytes_transferred += len(data)

            ok, err, md5_hex = verify_file_integrity(part_path, exp_size, expected_etag)
            if ok:
                os.replace(part_path, dest_path)
                return DownloadResult(
                    key=key,
                    local_path=dest_path,
                    status="RESUMED" if resumed else "DOWNLOADED",
                    bytes_transferred=bytes_transferred,
                    total_size_bytes=dest_path.stat().st_size,
                    md5_hex=md5_hex,
                )

            last_err = err
            log.warning("Integrity check failed on attempt %d/%d for %s: %s", attempt, max_attempts, key, err)
            if part_path.exists():
                part_path.unlink()
        except Exception as exc:
            last_err = str(exc)
            log.warning("Download error on attempt %d/%d for %s: %s", attempt, max_attempts, key, exc)

    status = "FAILED_INTEGRITY" if ("mismatch" in last_err) else "FAILED_ERROR"
    return DownloadResult(
        key=key,
        local_path=dest_path,
        status=status,
        bytes_transferred=bytes_transferred,
        total_size_bytes=exp_size,
        md5_hex="",
        error=last_err,
    )
