"""
Phase 2A Ingestion Package (`S3 -> Streaming In-Memory Tar -> Flat Parquet/NPZ Cache`).
"""
from polybot.research.ingestion.archive_reader import (
    FLAT_ROW_COLUMNS,
    L2_BOOK_COLUMNS,
    TOP_LEVELS,
    ParsedWindowStream,
    WindowManifestRecord,
    parse_tar_gz_stream,
)
from polybot.research.ingestion.parquet_etl import (
    ETLResult,
    build_pyarrow_schema,
    load_windows_from_parquet_cache,
    run_streaming_etl,
    write_flat_shard,
)
from polybot.research.ingestion.s3_client import (
    DEFAULT_AWS_REGION,
    DEFAULT_S3_BUCKET,
    DownloadResult,
    S3ArchiveObject,
    S3ResearchConfig,
    compute_file_md5,
    create_s3_client,
    download_verified_object,
    list_raw_archives,
    list_s3_objects,
    resolve_s3_config,
    verify_file_integrity,
)

__all__ = [
    "DEFAULT_S3_BUCKET",
    "DEFAULT_AWS_REGION",
    "S3ResearchConfig",
    "S3ArchiveObject",
    "DownloadResult",
    "resolve_s3_config",
    "create_s3_client",
    "compute_file_md5",
    "verify_file_integrity",
    "list_s3_objects",
    "list_raw_archives",
    "download_verified_object",
    "TOP_LEVELS",
    "L2_BOOK_COLUMNS",
    "FLAT_ROW_COLUMNS",
    "WindowManifestRecord",
    "ParsedWindowStream",
    "parse_tar_gz_stream",
    "ETLResult",
    "build_pyarrow_schema",
    "write_flat_shard",
    "load_windows_from_parquet_cache",
    "run_streaming_etl",
]
