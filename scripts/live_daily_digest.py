"""
Standalone 00:00 IST Live M09·C4+10 Daily Digest Sender.

Keeps scripts/s3_nightly_sync.py completely unmodified while formatting and sending
an Apple-minimalist HTML Telegram summary for polybot-live (data/live_ledger.db)
matching the Paper Fleet Summary layout under the M09·C4+10 label.
"""
from __future__ import annotations

import argparse
import datetime
import html
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.s3_nightly_sync import (  # noqa: E402
    IST,
    load_env_file,
    query_bot_snapshot,
    resolve_report_ist_date,
    send_telegram_html,
)

log = logging.getLogger("polybot.live_digest")


def _read_env_vars(env_path: Path) -> Dict[str, str]:
    vals: Dict[str, str] = {}
    if not env_path.exists():
        return vals
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def resolve_live_digest_meta(
    env_path: Path,
    control_state_path: Path,
    rep: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Extracts non-secret M09·C4+10 metadata and operational state for Live reporting."""
    cfg = _read_env_vars(env_path)
    seed_usd = float(cfg.get("STARTING_EQUITY_USD") or 10.0)
    c10_pct = float(cfg.get("C10_DAILY_LOSS_PCT") or 0.12)
    c10_floor = float(cfg.get("C10_MIN_DAILY_BUDGET_USD") or 2.05)
    sizing_mode = (cfg.get("SIZING_MODE") or "vault_10").lower()
    risk_overlay = (cfg.get("RISK_OVERLAY") or "c10_daily_cap").lower()
    variant = (cfg.get("STRATEGY_VARIANT") or "M09_R7_R46_C4_C10").upper()
    trailing = (cfg.get("TRAILING_PROB_STOP") or "true").lower() in ("1", "true", "yes")

    paused = (cfg.get("PAUSED") or "false").lower() in ("1", "true", "yes")
    if control_state_path.exists():
        try:
            ctrl = json.loads(control_state_path.read_text(encoding="utf-8"))
            if "paused" in ctrl:
                paused = bool(ctrl["paused"])
        except Exception:
            pass

    model_prefix = variant.split("_")[0] if "_" in variant else variant[:4]
    is_m09 = trailing or variant.startswith("M09")
    if sizing_mode == "vault_10" and is_m09 and "c10" in risk_overlay:
        tag = "M09·C4+10"
    elif sizing_mode == "vault_10" and is_m09:
        tag = "M09·C4"
    elif sizing_mode == "regime_kelly" and "c08" in risk_overlay:
        tag = f"{model_prefix}·C11+C8"
    elif sizing_mode == "inverse_risk" and "c10" in risk_overlay:
        tag = f"{model_prefix}·C7+10"
    else:
        tag = variant[:12] or "LIVE"

    r = rep or {}
    if r.get("anchor_seed_usd"):
        seed_usd = float(r["anchor_seed_usd"])
    active_usd = float(r.get("active_usd", r.get("equity_usd", seed_usd)))
    vault_usd = float(r.get("vault_usd", 0.0))
    next_ms = float(r.get("vault_next_ms", 0.0) or (seed_usd + 5.0))
    return {
        "tag": tag,
        "variant": variant,
        "sizing_mode": sizing_mode,
        "risk_overlay": risk_overlay,
        "micro_cap_usd": float(cfg.get("MICRO_STAKE_CAP_USD") or 15.0),
        "seed_usd": seed_usd,
        "c10_pct": c10_pct,
        "c10_floor": c10_floor,
        "paused": paused,
        "active_usd": active_usd,
        "vault_usd": vault_usd,
        "next_sweep_usd": next_ms,
    }


def query_live_snapshot(
    data_dir: Path,
    rep_start_ts: float,
    rep_end_ts: float,
) -> Optional[Dict[str, Any]]:
    """Queries live_ledger.db safely via query_bot_snapshot and enriches post-reset drawdown."""
    db_path = data_dir / "live_ledger.db"
    if not db_path.exists():
        return None
    rep = query_bot_snapshot(db_path, rep_start_ts, rep_end_ts)
    if not rep:
        return None
    # Query UTC today's C10 loss usage from live_ledger.db for exact digest accuracy
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    utc_mid = now_utc.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=8.0)
    try:
        reset_row = conn.execute(
            "SELECT MAX(created_at_ts) FROM capital_transactions "
            "WHERE idempotency_key LIKE 'equity-reset-%' OR idempotency_key LIKE 'init-fresh-%'"
        ).fetchone()
        reset_ts = float(reset_row[0]) if reset_row and reset_row[0] is not None else 0.0
        since_ts = max(utc_mid, reset_ts)
        pnl_row = conn.execute(
            "SELECT COALESCE(SUM(pnl_usd), 0.0) FROM paper_trades "
            "WHERE status='SETTLED' AND pnl_usd IS NOT NULL AND exec_ts >= ?",
            (since_ts,),
        ).fetchone()
        utc_day_pnl = float(pnl_row[0]) if pnl_row and pnl_row[0] is not None else 0.0
    except sqlite3.Error:
        utc_day_pnl = 0.0
    finally:
        conn.close()
    rep["utc_day_loss_usd"] = max(0.0, -utc_day_pnl)
    try:
        conn_a = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=8.0)
        anc = conn_a.execute(
            "SELECT idempotency_key, total_after_cents FROM capital_transactions "
            "WHERE idempotency_key LIKE 'equity-reset-anchor-%' ORDER BY created_at_ts DESC LIMIT 1"
        ).fetchone()
        conn_a.close()
        if anc:
            suf = str(anc[0] or "").rsplit("-", 1)[-1]
            rep["anchor_seed_usd"] = round(int(suf) / 100.0, 2) if suf.isdigit() else round(float(anc[1]) / 100.0, 2)
    except sqlite3.Error:
        pass
    return rep


def format_live_daily_digest_html(
    rep: Dict[str, Any],
    meta: Dict[str, Any],
    report_date: str,
    is_closed_full_day: bool,
    start_ist_date: str = "2026-12-05",
    now_ts: Optional[float] = None,
) -> str:
    """Formats Apple-style HTML daily digest for Live matching Paper Fleet Summary style."""
    d_start = datetime.date.fromisoformat(start_ist_date)
    d_rep = datetime.date.fromisoformat(report_date)
    day_num = max(1, (d_rep - d_start).days + 1)
    mode_tag = "Day Closed · 00:00 IST" if is_closed_full_day else "Live Preview"
    op_dot = "⏸️" if meta["paused"] else "🟢"
    op_txt = "PAUSED" if meta["paused"] else "WORKING"

    d = rep["day"]
    c = rep["cum"]
    e = rep["early"]
    lt = rep["late"]
    seed_usd = max(0.01, float(meta["seed_usd"]))
    seed_roi_pct = ((rep["equity_usd"] - seed_usd) / seed_usd) * 100.0
    day_seed_roi_pct = (d["pnl"] / seed_usd) * 100.0
    wl = f"{d['w']}/{d['l']} ({d['wr']:.0f}%)" if d["n"] else "0/0 (0.0%)"
    eq_s = f"${rep['equity_usd']:.2f}"
    dp_s = f"{'+' if d['pnl'] >= 0 else '-'}${abs(d['pnl']):.2f}"
    cp_s = f"{'+' if c['pnl'] >= 0 else '-'}${abs(c['pnl']):.2f}"

    tbl = [
        "Bot        Eq($)    Today W/L    Day     Cum",
        "────────────────────────────────────────────────",
        f"{meta['tag']:<9}  {eq_s:<7}  {wl:<11}  {dp_s:<7} {cp_s:<8}",
    ]

    daily_budget = max(meta["c10_floor"], meta["c10_pct"] * max(seed_usd, rep["equity_usd"]))
    utc_loss = float(rep.get("utc_day_loss_usd", 0.0))
    c10_rem = max(0.0, daily_budget - utc_loss)

    cap_line = (
        f"Active ${meta['active_usd']:.2f} · Vault ${meta['vault_usd']:.2f} · Next Sweep ${meta['next_sweep_usd']:.2f} · C10 DailyCap {int(round(meta['c10_pct'] * 100))}% (${meta['c10_floor']:.2f} floor · ${c10_rem:.2f} left)"
        if meta.get("sizing_mode") == "vault_10"
        else f"Active ${meta['active_usd']:.2f} · {meta.get('sizing_mode', 'regime_kelly')} + {meta.get('risk_overlay', 'none')} · Cap ${meta.get('micro_cap_usd', 15.0):.2f}"
    )

    lines = [
        f"<b>Alphora Quant</b> · <i>Day {day_num} Live Digest ({html.escape(meta['tag'])})</i>",
        f"<code>{html.escape(report_date)} · {html.escape(mode_tag)} · {op_dot} {op_txt}</code>",
        "",
        "<blockquote><b>Live Execution Summary</b>\n<pre>" + html.escape("\n".join(tbl)) + "</pre></blockquote>",
        f"<b>{html.escape(meta['tag'])}</b>  ·  ${seed_usd:.0f} Seed ROI <code>{seed_roi_pct:+.2f}%</code> (Day <code>{day_seed_roi_pct:+.2f}%</code>)  ·  DD <code>${c['dd']:.2f}</code>\n"
        f"<code>  t≤245s {e['w']}W/{e['l']}L ({'+' if e['pnl'] >= 0 else '-'}${abs(e['pnl']):.2f})  |  t&gt;245s {lt['w']}W/{lt['l']}L ({'+' if lt['pnl'] >= 0 else '-'}${abs(lt['pnl']):.2f})</code>\n"
        f"<code>  {html.escape(cap_line)}</code>",
    ]
    return "\n".join(lines)


def run_live_digest(
    data_dir: Path = Path("data"),
    env_file: Path = Path(".env"),
    s3_env_file: Path = Path(".env.s3"),
    start_ist_date: str = "2026-12-05",
    report_date_override: Optional[str] = None,
    dry_run: bool = False,
    now_ts: Optional[float] = None,
) -> Tuple[bool, str, str]:
    """Generates and optionally sends the 00:00 IST Live M09·C4+10 daily digest."""
    load_env_file(s3_env_file)
    now = now_ts if now_ts is not None else datetime.datetime.now(datetime.timezone.utc).timestamp()
    report_date, is_closed_full_day = resolve_report_ist_date(now, report_date_override)
    rep_start_dt = datetime.datetime.fromisoformat(f"{report_date}T00:00:00+05:30")
    rep_start_ts = rep_start_dt.timestamp()
    rep_end_ts = (rep_start_dt + datetime.timedelta(days=1)).timestamp()

    rep = query_live_snapshot(data_dir, rep_start_ts, rep_end_ts)
    if rep is None:
        return False, "live_ledger.db not found", ""

    meta = resolve_live_digest_meta(
        env_path=env_file,
        control_state_path=data_dir / "live_control_state.json",
        rep=rep,
    )
    msg_html = format_live_daily_digest_html(
        rep=rep,
        meta=meta,
        report_date=report_date,
        is_closed_full_day=is_closed_full_day,
        start_ist_date=start_ist_date,
        now_ts=now,
    )
    if dry_run:
        return True, "dry-run", msg_html

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    ok, err = send_telegram_html(bot_token, chat_id, msg_html)
    return ok, err, msg_html


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Send 00:00 IST Live M09·C4+10 Telegram digest.")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--s3-env-file", default=".env.s3")
    parser.add_argument("--start-ist-date", default="2026-12-05")
    parser.add_argument("--report-date", default=None)
    parser.add_argument("--dry-run", action="store_true", help="Print rendered HTML digest without sending to Telegram.")
    args = parser.parse_args()

    ok, err, msg_html = run_live_digest(
        data_dir=Path(args.data_dir),
        env_file=Path(args.env_file),
        s3_env_file=Path(args.s3_env_file),
        start_ist_date=args.start_ist_date,
        report_date_override=args.report_date,
        dry_run=bool(args.dry_run),
    )
    if args.dry_run:
        print(msg_html)
        return 0 if ok else 1
    if ok:
        log.info("Live M09·C4+10 daily digest sent successfully.")
        return 0
    log.error("Failed to send live daily digest: %s", err)
    return 2


if __name__ == "__main__":
    sys.exit(main())
