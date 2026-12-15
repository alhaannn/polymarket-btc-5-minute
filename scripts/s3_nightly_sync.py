"""
EC2 -> AWS S3 Nightly Archive Sync, Bit-for-Bit Verification, SQLite Backup, and Telegram Digest.

Designed to run independently of the live trading/recorder processes (or via cron at 00:00 IST / 18:30 UTC):
1. Checks every completed .tar.gz window archive (>120s old) locally for gzip + tar integrity.
2. Verifies local MD5 + byte size against S3 ETag + ContentLength (uploads with ContentMD5 if missing/changed).
3. Takes crash-safe SQLite .backup snapshots of paper/live ledgers, verifies PRAGMA integrity_check, and uploads to S3.
4. Writes per-day S3 ledger status into data/s3_sync_status.json for the /recorder/ dashboard UI.
5. Sends a formatted Telegram HTML report (daily B0/B9/B11 performance + S3 verification + weekly Day-7 reminder)
   and immediately sends a critical Telegram alert if any file is corrupt or fails verification.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import html
import json
import logging
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows local test fallback
    fcntl = None  # type: ignore[assignment]

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from polybot.s3_billing import (  # noqa: E402
    DEFAULT_AWS_REGION,
    DEFAULT_S3_BUCKET,
    estimate_s3_monthly_bill,
    summarize_s3_objects,
)

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
log = logging.getLogger("polybot.s3_sync")

BOT_LEDGERS: List[Tuple[str, str]] = [
    ("B0 (paper)", "paper_ledger.db"),
    ("B9 (paper1)", "paper1_ledger.db"),
    ("B11 (paper2)", "paper2_ledger.db"),
    ("LIVE", "live_ledger.db"),
]

SLOT_ENV_MAP: Dict[str, str] = {
    "B0 (paper)": ".env.paper",
    "B9 (paper1)": ".env.paper1",
    "B11 (paper2)": ".env.paper2",
}


def resolve_paper_slot_meta(
    data_dir: Path,
    default_short: str,
    full_key: str,
    rep: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """Returns (compact_label_3_to_6_chars, sizing_note) from the slot's .env.paper* or capital_state."""
    env_name = SLOT_ENV_MAP.get(full_key)
    sizing_mode = ""
    risk_overlay = ""
    strategy_variant = ""
    trailing_stop = False
    if env_name:
        env_path = Path(data_dir).parent / env_name
        if env_path.exists():
            for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = raw.strip()
                if s.startswith("SIZING_MODE="):
                    sizing_mode = s.split("=", 1)[1].strip().strip('"').strip("'").lower()
                elif s.startswith("RISK_OVERLAY="):
                    risk_overlay = s.split("=", 1)[1].strip().strip('"').strip("'").lower()
                elif s.startswith("STRATEGY_VARIANT="):
                    strategy_variant = s.split("=", 1)[1].strip().strip('"').strip("'").upper()
                elif s.startswith("TRAILING_PROB_STOP="):
                    trailing_stop = s.split("=", 1)[1].strip().strip('"').strip("'").lower() in ("1", "true", "yes")
    if not sizing_mode and rep and full_key == "B0 (paper)" and ((rep.get("vault_next_ms") or 0) > 0 or (rep.get("vault_usd") or 0) > 0):
        sizing_mode = "vault_10"

    is_m09 = trailing_stop or strategy_variant.startswith("M09")
    if sizing_mode == "vault_10":
        r = rep or {}
        if is_m09:
            if risk_overlay in ("c10", "c10_daily_cap", "daily_risk_cap", "c10_dailyriskcapoverlay"):
                tag = "M09·C4+10"
                ov_note = " · C10 DailyCap 12%"
            elif risk_overlay in ("c08", "c08_equity_ema", "equity_ema", "c08_equityemaoverlay"):
                tag = "M09·C4+08"
                ov_note = " · C08 EMA20"
            else:
                tag = "M09·C4"
                ov_note = ""
            return tag, f"Active ${r.get('active_usd', r.get('equity_usd', 0.0)):.2f} · Vault ${r.get('vault_usd', 0.0):.2f} · Next Sweep ${r.get('vault_next_ms', 0.0):.2f}{ov_note}"
        return "M13·C4", f"Active ${r.get('active_usd', r.get('equity_usd', 0.0)):.2f} · Vault ${r.get('vault_usd', 0.0):.2f} · Next Sweep ${r.get('vault_next_ms', 0.0):.2f}"
    if sizing_mode == "smooth_10":
        return ("M09·C2" if is_m09 else "M13·C2"), "C2 Smooth 10% Active ($1 Min · $25 Cap)"
    if sizing_mode == "vol_adapt":
        return ("M09·C5" if is_m09 else "M13·C5"), "C5 Vol-Adapt 12/9/5% ($1 Min · $25 Cap)"
    return default_short.strip(), ""


def load_env_file(env_path: Path) -> None:
    """Loads simple KEY=VALUE lines from an env file without overwriting existing env vars."""
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def verify_local_tar_gz(path: Path) -> Tuple[bool, str, int, str, str]:
    """
    Verifies local .tar.gz readability and computes byte size, hex MD5, and base64 MD5.
    Returns (ok, error_msg, size_bytes, md5_hex, md5_b64).
    """
    hasher = hashlib.md5()
    size_bytes = 0
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(262144)
                if not chunk:
                    break
                size_bytes += len(chunk)
                hasher.update(chunk)
        if size_bytes == 0:
            return False, "empty 0-byte archive", 0, "", ""
        with tarfile.open(path, "r:gz") as tar:
            members = tar.getmembers()
            if not members:
                return False, "tar archive contains 0 members", size_bytes, "", ""
            for m in members:
                if m.isfile():
                    fobj = tar.extractfile(m)
                    if fobj is None:
                        return False, f"unreadable member {m.name}", size_bytes, "", ""
                    while fobj.read(131072):
                        pass
    except Exception as exc:
        return False, f"corrupt tar.gz: {exc}", size_bytes, "", ""

    digest = hasher.digest()
    return True, "", size_bytes, digest.hex(), base64.b64encode(digest).decode("ascii")


def hash_file(path: Path) -> Tuple[int, str, str]:
    """Returns (size_bytes, md5_hex, md5_b64) for any regular file."""
    hasher = hashlib.md5()
    size_bytes = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            size_bytes += len(chunk)
            hasher.update(chunk)
    digest = hasher.digest()
    return size_bytes, digest.hex(), base64.b64encode(digest).decode("ascii")


def create_s3_client(region: str) -> Any:
    """Builds a boto3 S3 client using the instance IAM role or environment credentials."""
    import boto3
    from botocore.config import Config

    cfg = Config(region_name=region, retries={"max_attempts": 4, "mode": "standard"})
    return boto3.client("s3", region_name=region, config=cfg)


def list_s3_prefix(s3_client: Any, bucket: str, prefix: str) -> Dict[str, Tuple[int, str]]:
    """Lists existing S3 objects under prefix -> {key: (size_bytes, etag_clean)}."""
    existing: Dict[str, Tuple[int, str]] = {}
    paginator = s3_client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []) or []:
            key = obj["Key"]
            size = int(obj.get("Size", 0))
            etag = str(obj.get("ETag", "")).strip('"')
            existing[key] = (size, etag)
    return existing


def upload_and_verify_object(
    s3_client: Any,
    bucket: str,
    key: str,
    local_path: Path,
    size_bytes: int,
    md5_hex: str,
    md5_b64: str,
    max_attempts: int = 3,
) -> Tuple[bool, str]:
    """
    Uploads file as a single-part PUT with ContentMD5 and immediately verifies S3 head_object
    matches ContentLength and ETag == md5_hex.
    """
    last_err = ""
    for attempt in range(1, max_attempts + 1):
        try:
            with local_path.open("rb") as fh:
                s3_client.put_object(
                    Bucket=bucket,
                    Key=key,
                    Body=fh,
                    ContentMD5=md5_b64,
                )
            head = s3_client.head_object(Bucket=bucket, Key=key)
            s3_size = int(head.get("ContentLength", -1))
            s3_etag = str(head.get("ETag", "")).strip('"')
            if s3_size == size_bytes and s3_etag == md5_hex:
                return True, ""
            last_err = f"checksum/size mismatch after upload (local={size_bytes}/{md5_hex}, s3={s3_size}/{s3_etag})"
        except Exception as exc:
            last_err = str(exc)
        if attempt < max_attempts:
            time.sleep(min(4.0, 0.5 * (2 ** (attempt - 1))))
    return False, last_err


def backup_and_verify_sqlite(src_db: Path, dst_db: Path) -> Tuple[bool, str]:
    """Creates a crash-safe SQLite backup copy and validates PRAGMA integrity_check."""
    if not src_db.exists():
        return False, f"missing DB {src_db}"
    try:
        src_conn = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True, timeout=15.0)
        dst_conn = sqlite3.connect(str(dst_db), timeout=15.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        chk_conn = sqlite3.connect(str(dst_db), timeout=10.0)
        try:
            row = chk_conn.execute("PRAGMA integrity_check").fetchone()
            res = str(row[0]).strip().lower() if row else ""
            if res != "ok":
                return False, f"PRAGMA integrity_check returned '{res}'"
        finally:
            chk_conn.close()
        return True, ""
    except Exception as exc:
        return False, f"sqlite backup error: {exc}"


def _calc_trade_stats(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Computes N, W, L, WR%, PnL, ROI%, MaxDD for a list of settled trade dicts."""
    n = len(rows)
    if n == 0:
        return {"n": 0, "w": 0, "l": 0, "wr": 0.0, "pnl": 0.0, "staked": 0.0, "roi": 0.0, "dd": 0.0}
    w = sum(1 for r in rows if (r.get("pnl_usd") or 0.0) > 0)
    l = n - w
    pnl = sum(float(r.get("pnl_usd") or 0.0) for r in rows)
    staked = sum(float(r.get("stake_usd") or 0.0) for r in rows)
    roi = (pnl / staked * 100.0) if staked > 0 else 0.0
    eq = pk = dd = 0.0
    for r in rows:
        eq += float(r.get("pnl_usd") or 0.0)
        pk = max(pk, eq)
        dd = max(dd, pk - eq)
    return {"n": n, "w": w, "l": l, "wr": w / n * 100.0, "pnl": pnl, "staked": staked, "roi": roi, "dd": dd}


def query_bot_snapshot(db_path: Path, day_start_ts: float, day_end_ts: float) -> Optional[Dict[str, Any]]:
    """Reads live equity, cumulative session stats, and target IST day breakdown from a SQLite backup."""
    if not db_path.exists():
        return None
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        equity_usd: Optional[float] = None
        active_usd: Optional[float] = None
        vault_usd: float = 0.0
        vault_next_ms: float = 0.0
        try:
            cs = conn.execute("SELECT * FROM capital_state LIMIT 1").fetchone()
            if cs:
                ckeys = cs.keys()
                if "total_equity_cents" in ckeys and cs["total_equity_cents"] is not None:
                    equity_usd = float(cs["total_equity_cents"]) / 100.0
                if "active_capital_cents" in ckeys and cs["active_capital_cents"] is not None:
                    active_usd = float(cs["active_capital_cents"]) / 100.0
                if "protected_capital_cents" in ckeys and cs["protected_capital_cents"] is not None:
                    vault_usd = float(cs["protected_capital_cents"]) / 100.0
                if "vault_next_milestone_cents" in ckeys and cs["vault_next_milestone_cents"] is not None:
                    vault_next_ms = float(cs["vault_next_milestone_cents"]) / 100.0
        except sqlite3.Error:
            cs = None

        reset_ts: float = 0.0
        try:
            r = conn.execute(
                """
                SELECT MAX(created_at_ts) FROM capital_transactions
                WHERE idempotency_key LIKE 'equity-reset-%'
                   OR idempotency_key LIKE 'init-fresh-%'
                """
            ).fetchone()
            if r and r[0] is not None:
                reset_ts = float(r[0])
        except sqlite3.Error:
            reset_ts = 0.0

        try:
            settled = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT slug, exec_ts, stake_usd, pnl_usd
                    FROM paper_trades
                    WHERE exec_ts >= ? AND status = 'SETTLED' AND pnl_usd IS NOT NULL
                    ORDER BY exec_ts ASC
                    """,
                    (reset_ts,),
                ).fetchall()
            ]
        except sqlite3.Error:
            settled = []
    finally:
        conn.close()

    cum_st = _calc_trade_stats(settled)
    if equity_usd is None:
        equity_usd = 50.0 + cum_st["pnl"]

    day_rows = [r for r in settled if day_start_ts <= float(r["exec_ts"]) < day_end_ts]
    day_st = _calc_trade_stats(day_rows)

    early_rows, late_rows = [], []
    for r in day_rows:
        try:
            off = float(r["exec_ts"]) - int(str(r["slug"]).split("-")[-1])
        except Exception:
            off = 0.0
        if off <= 245.0:
            early_rows.append(r)
        else:
            late_rows.append(r)

    return {
        "equity_usd": round(equity_usd, 2),
        "active_usd": round(active_usd if active_usd is not None else equity_usd, 2),
        "vault_usd": round(vault_usd, 2),
        "vault_next_ms": round(vault_next_ms, 2),
        "cum": cum_st,
        "day": day_st,
        "early": _calc_trade_stats(early_rows),
        "late": _calc_trade_stats(late_rows),
    }


def resolve_report_ist_date(now_ts: float, override_date: Optional[str] = None) -> Tuple[str, bool]:
    """
    Determines which IST calendar date to report on in the performance digest.
    Between 00:00 and 00:30 IST (the scheduled midnight cron), summarizes the full closed day just ended.
    Returns (yyyy_mm_dd, is_closed_full_day).
    """
    if override_date:
        return override_date, True
    dt = datetime.datetime.fromtimestamp(now_ts, tz=IST)
    if dt.hour == 0 and dt.minute < 30:
        prev = (dt - datetime.timedelta(days=1)).date()
        return prev.isoformat(), True
    return dt.date().isoformat(), False


def send_telegram_html(
    bot_token: str,
    chat_id: str,
    message_html: str,
) -> Tuple[bool, str]:
    """Sends an HTML-formatted message to Telegram Bot API."""
    if not bot_token or not chat_id:
        return False, "missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID"
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": message_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            if body.get("ok"):
                return True, ""
            return False, str(body)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        return False, f"HTTP {exc.code}: {err_body}"
    except Exception as exc:
        return False, str(exc)


def format_daily_telegram_digest(
    status_data: Dict[str, Any],
    bot_reports: Dict[str, Dict[str, Any]],
    report_date: str,
    is_closed_full_day: bool,
    start_ist_date: str,
) -> str:
    """Formats an Apple-minimalist HTML Telegram performance + S3 integrity + weekly digest."""
    d_start = datetime.date.fromisoformat(start_ist_date)
    d_rep = datetime.date.fromisoformat(report_date)
    day_num = max(1, (d_rep - d_start).days + 1)
    mode_tag = "Day Closed · 00:00 IST" if is_closed_full_day else f"Live · {status_data.get('last_run_ist', '')}"

    s3_ok = status_data.get("overall_status") == "VERIFIED"
    status_dot = "🟢" if s3_ok else "🔴"

    lines = [
        f"<b>Alphora Quant</b> · <i>Day {day_num} Digest</i>",
        f"<code>{html.escape(report_date)} · {html.escape(mode_tag)}</code>",
        "",
    ]

    table_lines = [
        "Bot     Eq($)    Today W/L    Day     Cum",
        "─────────────────────────────────────────────",
    ]
    split_notes = []
    data_root = Path(status_data.get("data_dir") or "data")
    for short_name, full_key in [("B0 ", "B0 (paper)"), ("B9 ", "B9 (paper1)"), ("B11", "B11 (paper2)")]:
        rep = bot_reports.get(full_key)
        if not rep:
            continue
        disp_name, mode_note = resolve_paper_slot_meta(data_root, short_name, full_key, rep)
        d = rep["day"]
        c = rep["cum"]
        e = rep["early"]
        lt = rep["late"]
        wl = f"{d['w']}/{d['l']} ({d['wr']:.0f}%)"
        eq_s = f"${rep['equity_usd']:.2f}"
        dp_s = f"{'+' if d['pnl'] >= 0 else '-'}${abs(d['pnl']):.2f}"
        cp_s = f"{'+' if c['pnl'] >= 0 else '-'}${abs(c['pnl']):.2f}"
        table_lines.append(f"{disp_name:<6}  {eq_s:<7}  {wl:<11}  {dp_s:<7} {cp_s:<8}")
        extra_note = f"\n<code>  {html.escape(mode_note)}</code>" if mode_note else ""
        split_notes.append(
            f"<b>{html.escape(disp_name)}</b>  ·  ROI <code>{d['roi']:+.2f}%</code>  ·  DD <code>${d['dd']:.2f}</code>\n"
            f"<code>  t≤245s {e['w']}W/{e['l']}L ({'+' if e['pnl'] >= 0 else '-'}${abs(e['pnl']):.2f})  |  t&gt;245s {lt['w']}W/{lt['l']}L ({'+' if lt['pnl'] >= 0 else '-'}${abs(lt['pnl']):.2f})</code>"
            f"{extra_note}"
        )

    lines.append("<blockquote><b>Paper Fleet Summary</b>\n<pre>" + html.escape("\n".join(table_lines)) + "</pre></blockquote>")
    lines.extend(split_notes)

    days_ok = sum(1 for d in status_data.get("days_history", []) if d.get("day_status") == "COMPLETE")
    days_total = len(status_data.get("days_history", []))
    prune_txt = (
        f"Auto-Prune &gt;{int(status_data.get('prune_hours', 48))}h"
        if status_data.get("prune_enabled")
        else "Held (Keep all through Day 7)"
    )

    s3_bill = status_data.get("s3_bill_estimate") or {}
    est_curr_usd = float(s3_bill.get("current_monthly_usd", 0.0) or 0.0)
    est_proj_usd = float(s3_bill.get("projected_30d_monthly_usd", est_curr_usd) or est_curr_usd)
    s3_obj_count = int(status_data.get("s3_total_objects", status_data.get("verified_total_count", 0)) or 0)
    lines.extend([
        "",
        f"<blockquote>{status_dot} <b>S3 Archive · {html.escape(str(status_data.get('overall_status')))}</b>\n"
        f"New <code>+{status_data.get('uploaded_new_count', 0)}</code>  ·  Verified <code>{status_data.get('verified_total_count', 0)}</code>  ·  Total S3 <code>{status_data.get('s3_total_gb', 0):.2f} GB</code> ({s3_obj_count} objs)\n"
        f"Est. Bill <code>${est_curr_usd:.2f}/mo</code> (30d proj <code>${est_proj_usd:.2f}/mo</code>)\n"
        f"Failed <code>{status_data.get('failed_count', 0)}</code>  ·  Corrupt <code>{status_data.get('corrupt_count', 0)}</code>  ·  DBs <code>{status_data.get('db_ok_count', 0)}/{status_data.get('db_total_count', 0)} ok</code>\n"
        f"Days <code>{days_total} ({days_ok} complete)</code>  ·  EC2 Free <code>{status_data.get('ec2_free_gb', 0):.2f} GB</code>\n"
        f"Prune <code>{prune_txt}</code></blockquote>",
    ])

    if is_closed_full_day and day_num >= 7 and day_num % 7 == 0:
        lines.extend([
            "",
            f"<blockquote><b>📅 Weekly Backtest Reminder · Day {day_num}</b>\n"
            f"<b>{day_num} days</b> (<code>{status_data.get('verified_total_count', 0)}</code> windows · <code>{status_data.get('s3_total_gb', 0):.2f} GB</code>) verified in S3.\n"
            "Ready to run Kaggle Notebook <code>05_unified_research_pipeline.ipynb</code> (<code>weekend_incremental</code>) for <code>M01–M30 × R01–R50 × C01–C10</code> evaluation.</blockquote>",
        ])

    return "\n".join(lines)


def format_failure_alert_html(status_data: Dict[str, Any]) -> str:
    """Formats an urgent Apple-clean Telegram HTML alert listing exact failed or corrupt objects."""
    failed = status_data.get("failed_files", [])
    corrupt = status_data.get("corrupt_files", [])
    db_errs = status_data.get("db_errors", [])
    lines = [
        "🔴 <b>CRITICAL ALERT · S3 Backup Integrity Failure</b>",
        f"<code>{html.escape(str(status_data.get('last_run_ist', '')))} · s3://{html.escape(str(status_data.get('bucket')))}</code>",
        "",
        f"<blockquote>Failed Uploads: <b>{len(failed)}</b>  ·  Corrupt Local: <b>{len(corrupt)}</b>  ·  DB Errors: <b>{len(db_errs)}</b></blockquote>",
    ]
    samples = []
    for item in corrupt[:5]:
        samples.append(f"CORRUPT  {item.get('file')}: {item.get('error')}")
    for item in failed[:5]:
        samples.append(f"FAILED   {item.get('file')}: {item.get('error')}")
    for item in db_errs[:4]:
        samples.append(f"DB_ERR   {item.get('db')}: {item.get('error')}")
    if samples:
        lines.append("<pre>" + html.escape("\n".join(samples)) + "</pre>")
    return "\n".join(lines)


@contextmanager
def acquire_sync_lock(lock_path: Path = Path("/tmp/polybot_s3_sync.lock")) -> Iterator[None]:
    """Serializes S3 sync execution across nightly cron and /sync_now on POSIX hosts."""
    if fcntl is None:
        yield
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("w", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def run_sync(
    bucket: str,
    region: str,
    data_dir: Path,
    raw_dir: Path,
    status_file: Path,
    start_ist_date: str = "2026-12-05",
    prune_enabled: bool = False,
    prune_hours: float = 48.0,
    min_age_sec: float = 120.0,
    report_date_override: Optional[str] = None,
    send_telegram: bool = True,
    s3_client: Optional[Any] = None,
    telegram_sender: Optional[Callable[[str, str, str], Tuple[bool, str]]] = None,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """Executes one complete local integrity check -> S3 sync -> DB snapshot -> report cycle."""
    now = now_ts if now_ts is not None else time.time()
    now_ist = datetime.datetime.fromtimestamp(now, tz=IST)
    run_ist_str = now_ist.strftime("%Y-%m-%d %H:%M:%S IST")
    today_ist = now_ist.date().isoformat()
    report_date, is_closed_full_day = resolve_report_ist_date(now, report_date_override)

    client = s3_client or create_s3_client(region)
    tg_send = telegram_sender or send_telegram_html

    prev_verified: Dict[str, Dict[str, Any]] = {}
    if status_file.exists():
        try:
            prev_json = json.loads(status_file.read_text(encoding="utf-8"))
            prev_verified = dict(prev_json.get("verified_cache", {}) or {})
        except Exception:
            prev_verified = {}

    s3_raw_index = list_s3_prefix(client, bucket, "raw/")
    s3_db_index = list_s3_prefix(client, bucket, "dbs/")

    tar_files = sorted(
        p for p in raw_dir.glob("*.tar.gz")
        if p.is_file() and (now - p.stat().st_mtime) >= min_age_sec and p.stem.replace(".tar", "").isdigit()
    )

    corrupt_files: List[Dict[str, str]] = []
    failed_files: List[Dict[str, str]] = []
    verified_cache: Dict[str, Dict[str, Any]] = dict(prev_verified)
    uploaded_new = 0
    already_verified = 0

    day_map: Dict[str, Dict[str, Any]] = {}
    start_date_obj = datetime.date.fromisoformat(start_ist_date)

    def _day_bucket(w_ts: int) -> Dict[str, Any]:
        d_str = datetime.datetime.fromtimestamp(w_ts, tz=IST).date().isoformat()
        if d_str not in day_map:
            d_num = (datetime.date.fromisoformat(d_str) - start_date_obj).days + 1
            day_map[d_str] = {
                "ist_date": d_str,
                "day_number": d_num,
                "local_windows": 0,
                "s3_verified_windows": 0,
                "failed_count": 0,
                "corrupt_count": 0,
                "size_bytes": 0,
            }
        return day_map[d_str]

    # Seed any already-pruned S3 historical archives into day_map so pruned days remain visible!
    for key, (s3_size, s3_etag) in s3_raw_index.items():
        fname = key.split("/")[-1]
        if not fname.endswith(".tar.gz"):
            continue
        stem = fname[:-7]
        if not stem.isdigit():
            continue
        w_ts = int(stem)
        local_p = raw_dir / fname
        if not local_p.exists():
            dbkt = _day_bucket(w_ts)
            dbkt["s3_verified_windows"] += 1
            dbkt["size_bytes"] += s3_size

    for p in tar_files:
        w_ts = int(p.name[:-7])
        dbkt = _day_bucket(w_ts)
        dbkt["local_windows"] += 1
        st = p.stat()
        mtime_ns = int(st.st_mtime_ns)
        size_disk = int(st.st_size)

        cached = verified_cache.get(p.name)
        if cached and cached.get("mtime_ns") == mtime_ns and cached.get("size") == size_disk:
            md5_hex = str(cached["md5_hex"])
            md5_b64 = str(cached["md5_b64"])
            tar_ok = True
            tar_err = ""
        else:
            tar_ok, tar_err, size_disk, md5_hex, md5_b64 = verify_local_tar_gz(p)
            if tar_ok:
                verified_cache[p.name] = {
                    "mtime_ns": mtime_ns,
                    "size": size_disk,
                    "md5_hex": md5_hex,
                    "md5_b64": md5_b64,
                }

        if not tar_ok:
            corrupt_files.append({"file": p.name, "error": tar_err})
            dbkt["corrupt_count"] += 1
            continue

        s3_key = f"raw/{p.name}"
        s3_entry = s3_raw_index.get(s3_key)
        if s3_entry and s3_entry[0] == size_disk and s3_entry[1] == md5_hex:
            already_verified += 1
            dbkt["s3_verified_windows"] += 1
            dbkt["size_bytes"] += size_disk
            continue

        ok, err = upload_and_verify_object(client, bucket, s3_key, p, size_disk, md5_hex, md5_b64)
        if ok:
            uploaded_new += 1
            s3_raw_index[s3_key] = (size_disk, md5_hex)
            dbkt["s3_verified_windows"] += 1
            dbkt["size_bytes"] += size_disk
        else:
            failed_files.append({"file": p.name, "error": err})
            dbkt["failed_count"] += 1

    # Upload manifest.json if present
    manifest_path = raw_dir / "manifest.json"
    if manifest_path.exists():
        m_size, m_hex, m_b64 = hash_file(manifest_path)
        m_entry = s3_raw_index.get("raw/manifest.json")
        if not (m_entry and m_entry[0] == m_size and m_entry[1] == m_hex):
            m_ok, m_err = upload_and_verify_object(client, bucket, "raw/manifest.json", manifest_path, m_size, m_hex, m_b64)
            if not m_ok:
                failed_files.append({"file": "manifest.json", "error": m_err})

    # Crash-safe SQLite backups + query daily performance from those verified backups
    rep_start_dt = datetime.datetime.fromisoformat(f"{report_date}T00:00:00+05:30")
    rep_start_ts = rep_start_dt.timestamp()
    rep_end_ts = (rep_start_dt + datetime.timedelta(days=1)).timestamp()

    db_ok_count = 0
    db_total_count = 0
    db_errors: List[Dict[str, str]] = []
    bot_reports: Dict[str, Dict[str, Any]] = {}

    with tempfile.TemporaryDirectory(prefix="polybot_s3_dbs_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        for label, db_name in BOT_LEDGERS:
            src_db = data_dir / db_name
            if not src_db.exists():
                continue
            db_total_count += 1
            dst_db = tmp_path / db_name
            b_ok, b_err = backup_and_verify_sqlite(src_db, dst_db)
            if not b_ok:
                db_errors.append({"db": db_name, "error": b_err})
                continue

            if label.startswith("B"):
                rep = query_bot_snapshot(dst_db, rep_start_ts, rep_end_ts)
                if rep is not None:
                    bot_reports[label] = rep

            d_size, d_hex, d_b64 = hash_file(dst_db)
            db_key = f"dbs/{today_ist}/{db_name}"
            u_ok, u_err = upload_and_verify_object(client, bucket, db_key, dst_db, d_size, d_hex, d_b64)
            if u_ok:
                db_ok_count += 1
                s3_db_index[db_key] = (d_size, d_hex)
            else:
                db_errors.append({"db": db_name, "error": u_err})

    # Safe local prune (>prune_hours old) ONLY if enabled AND 0 errors this run AND head_object re-verifies MD5+Size
    pruned_count = 0
    if prune_enabled and not failed_files and not corrupt_files and not db_errors:
        cutoff_ts = now - (prune_hours * 3600.0)
        for p in tar_files:
            if p.stat().st_mtime >= cutoff_ts:
                continue
            cached = verified_cache.get(p.name)
            if not cached:
                continue
            try:
                head = client.head_object(Bucket=bucket, Key=f"raw/{p.name}")
                if int(head.get("ContentLength", -1)) == cached["size"] and str(head.get("ETag", "")).strip('"') == cached["md5_hex"]:
                    p.unlink()
                    pruned_count += 1
            except Exception as exc:
                log.warning("Skipped prune for %s (head verification failed: %s)", p.name, exc)

    # Mark DB backup status per day based on S3 dbs/<ist_date>/ prefix
    db_days_present = {k.split("/")[1] for k in s3_db_index.keys() if k.count("/") >= 2}
    days_history: List[Dict[str, Any]] = []
    for d_str in sorted(day_map.keys()):
        bkt = day_map[d_str]
        if bkt["failed_count"] > 0 or bkt["corrupt_count"] > 0:
            d_status = "FAILED"
        elif d_str == today_ist and not is_closed_full_day:
            d_status = "IN_PROGRESS"
        elif bkt["s3_verified_windows"] > 0:
            d_status = "COMPLETE"
        else:
            d_status = "PENDING"
        days_history.append({
            "ist_date": d_str,
            "day_number": bkt["day_number"],
            "local_windows": bkt["local_windows"],
            "s3_verified_windows": bkt["s3_verified_windows"],
            "failed_count": bkt["failed_count"],
            "corrupt_count": bkt["corrupt_count"],
            "size_mb": round(bkt["size_bytes"] / (1024 * 1024), 2),
            "db_backed_up": (d_str in db_days_present) or (d_str == today_ist and db_ok_count > 0),
            "day_status": d_status,
        })

    if corrupt_files:
        overall_status = "CORRUPT"
    elif failed_files or db_errors:
        overall_status = "FAILED"
    else:
        overall_status = "VERIFIED"

    s3_research_index = list_s3_prefix(client, bucket, "research/")
    s3_status_index = list_s3_prefix(client, bucket, "status/")
    s3_all_index = {
        **s3_research_index,
        **s3_status_index,
        **s3_db_index,
        **s3_raw_index,
    }
    s3_summary = summarize_s3_objects(s3_all_index)
    raw_bytes_total = int(s3_summary["prefixes"]["raw"]["bytes"])
    verified_total_count = sum(1 for k in s3_raw_index.keys() if k.endswith(".tar.gz"))
    s3_bill_estimate = estimate_s3_monthly_bill(
        total_bytes=int(s3_summary["s3_total_bytes"]),
        total_objects=int(s3_summary["s3_total_objects"]),
        raw_bytes=raw_bytes_total,
        days_observed=len(days_history),
        region=region,
    )
    disk_usage = shutil.disk_usage(str(data_dir if data_dir.exists() else Path(".")))
    ec2_free_gb = round(disk_usage.free / (1024 ** 3), 2)

    status_payload: Dict[str, Any] = {
        "overall_status": overall_status,
        "last_run_ts": now,
        "last_run_ist": run_ist_str,
        "report_date_ist": report_date,
        "bucket": bucket,
        "region": region,
        "uploaded_new_count": uploaded_new,
        "already_verified_count": already_verified,
        "verified_total_count": verified_total_count,
        "failed_count": len(failed_files),
        "corrupt_count": len(corrupt_files),
        "db_ok_count": db_ok_count,
        "db_total_count": db_total_count,
        "db_error_count": len(db_errors),
        "s3_total_bytes": int(s3_summary["s3_total_bytes"]),
        "s3_total_gb": float(s3_summary["s3_total_gb"]),
        "s3_raw_gb": float(s3_summary["s3_raw_gb"]),
        "s3_dbs_mb": float(s3_summary["s3_dbs_mb"]),
        "s3_research_mb": float(s3_summary["s3_research_mb"]),
        "s3_status_mb": float(s3_summary["s3_status_mb"]),
        "s3_total_objects": int(s3_summary["s3_total_objects"]),
        "s3_prefixes": s3_summary["prefixes"],
        "s3_bill_estimate": s3_bill_estimate,
        "ec2_free_gb": ec2_free_gb,
        "prune_enabled": prune_enabled,
        "prune_hours": prune_hours,
        "pruned_count": pruned_count,
        "days_recorded": len(days_history),
        "days_complete": sum(1 for d in days_history if d["day_status"] == "COMPLETE"),
        "days_failed": sum(1 for d in days_history if d["day_status"] == "FAILED"),
        "days_history": days_history,
        "failed_files": failed_files,
        "corrupt_files": corrupt_files,
        "db_errors": db_errors,
        "telegram_sent": False,
        "telegram_error": "",
    }

    if send_telegram:
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        digest_html = format_daily_telegram_digest(status_payload, bot_reports, report_date, is_closed_full_day, start_ist_date)
        tg_ok, tg_err = tg_send(bot_token, chat_id, digest_html)
        status_payload["telegram_sent"] = tg_ok
        status_payload["telegram_error"] = tg_err
        if overall_status != "VERIFIED":
            alert_html = format_failure_alert_html(status_payload)
            tg_send(bot_token, chat_id, alert_html)

    # Persist lightweight UI copy + S3 latest_sync.json (strip verified_cache before uploading small status JSON)
    status_for_s3 = dict(status_payload)
    try:
        s3_bytes = json.dumps(status_for_s3, indent=2).encode("utf-8")
        client.put_object(
            Bucket=bucket,
            Key="status/latest_sync.json",
            Body=s3_bytes,
            ContentType="application/json",
        )
    except Exception as exc:
        log.warning("Failed to upload status/latest_sync.json: %s", exc)

    status_to_write = dict(status_payload)
    status_to_write["verified_cache"] = verified_cache
    status_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_status = status_file.with_suffix(".tmp")
    tmp_status.write_text(json.dumps(status_to_write, indent=2), encoding="utf-8")
    tmp_status.replace(status_file)

    return status_payload


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Sync Polymarket recorder archives & DB backups to AWS S3 with integrity verification.")
    parser.add_argument("--env-file", default=".env.s3")
    parser.add_argument("--bucket", default=None)
    parser.add_argument("--region", default=None)
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--raw-dir", default="data/raw")
    parser.add_argument("--status-file", default="data/s3_sync_status.json")
    parser.add_argument("--start-ist-date", default="2026-12-05")
    parser.add_argument("--enable-prune", action="store_true", help="Delete local .tar.gz files older than --prune-hours ONLY after S3 verification passes.")
    parser.add_argument("--prune-hours", type=float, default=48.0)
    parser.add_argument("--report-date", default=None, help="Override YYYY-MM-DD IST date for the Telegram performance summary.")
    parser.add_argument("--no-telegram", action="store_true")
    args = parser.parse_args()

    load_env_file(Path(args.env_file))
    bucket = args.bucket or os.getenv("S3_ARCHIVE_BUCKET", "alphora-polymarket-btc-archive")
    region = args.region or os.getenv("AWS_REGION", "eu-west-1")

    with acquire_sync_lock():
        res = run_sync(
            bucket=bucket,
            region=region,
            data_dir=Path(args.data_dir),
            raw_dir=Path(args.raw_dir),
            status_file=Path(args.status_file),
            start_ist_date=args.start_ist_date,
            prune_enabled=bool(args.enable_prune),
            prune_hours=float(args.prune_hours),
            report_date_override=args.report_date,
            send_telegram=not args.no_telegram,
        )
    log.info(
        "S3 sync finished: status=%s uploaded=%d verified_total=%d failed=%d corrupt=%d db_ok=%d/%d telegram=%s",
        res["overall_status"],
        res["uploaded_new_count"],
        res["verified_total_count"],
        res["failed_count"],
        res["corrupt_count"],
        res["db_ok_count"],
        res["db_total_count"],
        res["telegram_sent"],
    )
    return 0 if res["overall_status"] == "VERIFIED" else 2


if __name__ == "__main__":
    sys.exit(main())
