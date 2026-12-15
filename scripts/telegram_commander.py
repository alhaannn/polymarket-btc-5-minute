"""
Standalone Whitelisted Telegram Command Bot (`polybot-telegram`) for Alphora Quant Workstation.

Provides Apple-minimalist HTML read-only monitoring, on-demand S3 archive verification,
and log inspection — strictly locked to TELEGRAM_CHAT_ID and excluding trade execution controls.
"""
from __future__ import annotations

import datetime
import html
import http.cookiejar
import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.s3_nightly_sync import (
    BOT_LEDGERS,
    IST,
    acquire_sync_lock,
    load_env_file,
    query_bot_snapshot,
    resolve_paper_slot_meta,
    run_sync,
    send_telegram_html,
)

log = logging.getLogger("polybot.telegram")

TELEGRAM_MENU_COMMANDS = [
    {"command": "status", "description": "System, PM2 fleet, feeds & S3 health"},
    {"command": "pnl", "description": "Today IST & cumulative Live + Paper Fleet PnL"},
    {"command": "losses", "description": "Today losing trades, R46 exits & slippage"},
    {"command": "compare", "description": "Live vs R1+R2+R6 & 1C compounding compare"},
    {"command": "recorder", "description": "24/7 recorder status & live market feeds"},
    {"command": "s3", "description": "Multi-day S3 cloud archive & DB ledger"},
    {"command": "sync_now", "description": "Run immediate S3 upload & MD5 verification"},
    {"command": "logs", "description": "Tail last 15 lines (live/paper/m09/recorder/s3)"},
    {"command": "help", "description": "Show command directory"},
]

LOG_TARGET_MAP = {
    "live": ("polybot-live-out.log", "polybot-live-error.log"),
    "recorder": ("polybot-recorder-out.log", "polybot-recorder-error.log"),
    "paper": ("polybot-paper-out.log", "polybot-paper-error.log"),
    "b0": ("polybot-paper-out.log", "polybot-paper-error.log"),
    "m09": ("polybot-paper-out.log", "polybot-paper-error.log"),
    "m13": ("polybot-paper-out.log", "polybot-paper-error.log"),
    "paper1": ("polybot-paper1-out.log", "polybot-paper1-error.log"),
    "b9": ("polybot-paper1-out.log", "polybot-paper1-error.log"),
    "paper2": ("polybot-paper2-out.log", "polybot-paper2-error.log"),
    "b11": ("polybot-paper2-out.log", "polybot-paper2-error.log"),
    "telegram": ("polybot-telegram-out.log", "polybot-telegram-error.log"),
}


def _now_ist_str(now_ts: Optional[float] = None) -> str:
    ts = now_ts if now_ts is not None else time.time()
    return datetime.datetime.fromtimestamp(ts, tz=IST).strftime("%Y-%m-%d · %H:%M:%S IST")


def _today_ist_bounds(now_ts: Optional[float] = None) -> Tuple[str, float, float]:
    ts = now_ts if now_ts is not None else time.time()
    dt = datetime.datetime.fromtimestamp(ts, tz=IST)
    day_str = dt.date().isoformat()
    start_dt = datetime.datetime.fromisoformat(f"{day_str}T00:00:00+05:30")
    return day_str, start_dt.timestamp(), (start_dt + datetime.timedelta(days=1)).timestamp()


def _fmt_uptime(pm_uptime_ms: Optional[float], now_ms: float) -> str:
    if not pm_uptime_ms:
        return "--"
    sec = max(0.0, (now_ms - float(pm_uptime_ms)) / 1000.0)
    if sec >= 86400:
        return f"{int(sec // 86400)}d {int((sec % 86400) // 3600)}h"
    if sec >= 3600:
        return f"{int(sec // 3600)}h {int((sec % 3600) // 60)}m"
    if sec >= 60:
        return f"{int(sec // 60)}m"
    return f"{int(sec)}s"


def _read_ram_free_mb() -> Optional[float]:
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return None
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                kb = float(line.split()[1])
                return round(kb / 1024.0, 1)
    except Exception:
        return None
    return None


def _get_pm2_processes() -> List[Dict[str, Any]]:
    try:
        res = subprocess.run(["pm2", "jlist"], capture_output=True, text=True, timeout=8)
        if res.returncode != 0 or not res.stdout.strip():
            return []
        raw = json.loads(res.stdout)
        out = []
        now_ms = time.time() * 1000.0
        for item in raw:
            env = item.get("pm2_env", {}) or {}
            mon = item.get("monit", {}) or {}
            out.append({
                "name": str(item.get("name", "?")),
                "status": str(env.get("status", "unknown")).upper(),
                "uptime": _fmt_uptime(env.get("pm_uptime"), now_ms),
                "mem_mb": round(float(mon.get("memory", 0)) / (1024 * 1024), 1),
                "cpu": float(mon.get("cpu", 0.0)),
                "restarts": int(env.get("restart_time", 0)),
            })
        return out
    except Exception:
        return []


def _fetch_auth_json(url_base: str, endpoint: str, user: str, pwd: str) -> Optional[Dict[str, Any]]:
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    try:
        try:
            with opener.open(f"{url_base}{endpoint}", timeout=5) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401 and user and pwd:
                login_req = urllib.request.Request(
                    f"{url_base}/api/auth/login",
                    data=json.dumps({"username": user, "password": pwd}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(login_req, timeout=5):
                    pass
                with opener.open(f"{url_base}{endpoint}", timeout=5) as r2:
                    return json.loads(r2.read().decode("utf-8"))
    except Exception:
        return None
    return None


def fetch_recorder_snapshot(
    base_url: Optional[str] = None,
    username: Optional[str] = None,
    password: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Fetches live recorder snapshot JSON from local :8084 endpoint (authenticating once if required)."""
    url_base = (base_url or os.getenv("RECORDER_DASH_URL", "http://127.0.0.1:8084")).rstrip("/")
    user = username if username is not None else os.getenv("RECORDER_DASH_USER", "")
    pwd = password if password is not None else os.getenv("RECORDER_DASH_PASS", "")
    return _fetch_auth_json(url_base, "/api/recorder/state", user, pwd)


def fetch_paper_state_snapshot(
    base_url: Optional[str] = None,
    username: Optional[str] = None,
    password: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Fetches live paper trading state from local :8081 endpoint as feed fallback when recorder is stopped."""
    url_base = (base_url or os.getenv("PAPER_DASH_URL", "http://127.0.0.1:8081")).rstrip("/")
    user = username if username is not None else os.getenv("PAPER_DASH_USER", os.getenv("RECORDER_DASH_USER", ""))
    pwd = password if password is not None else os.getenv("PAPER_DASH_PASS", os.getenv("RECORDER_DASH_PASS", ""))
    return _fetch_auth_json(url_base, "/api/state", user, pwd)


def _read_s3_status(status_file: Path) -> Optional[Dict[str, Any]]:
    if not status_file.exists():
        return None
    try:
        data = json.loads(status_file.read_text(encoding="utf-8"))
        data.pop("verified_cache", None)
        return data
    except Exception:
        return None


def _ro_sqlite_query(db_path: Path, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    if not db_path.exists():
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=8.0)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _signed_flow_30s(raw_dir: Path, slug_ts: int, side: str, exec_ts: float, cache: Dict[int, float]) -> Optional[float]:
    if slug_ts in cache:
        sign = 1.0 if side.lower() == "up" else -1.0
        return sign * cache[slug_ts]

    sign = 1.0 if side.lower() == "up" else -1.0
    tot = 0.0
    found = False
    arc = raw_dir / f"{slug_ts}.tar.gz"
    if arc.exists():
        try:
            with tarfile.open(arc, "r:gz") as tar:
                for m in tar:
                    if m.name.endswith("binance.jsonl"):
                        fobj = tar.extractfile(m)
                        if fobj:
                            for line in fobj:
                                d = json.loads(line)
                                if "price" in d:
                                    ts = (d.get("timestamp_ms") or d.get("received_at_ms") or 0) / 1000.0
                                    if exec_ts - 30.0 <= ts <= exec_ts:
                                        tot += float(d.get("buy_qty") or 0.0) - float(d.get("sell_qty") or 0.0)
                            found = True
                        break
        except Exception:
            found = False
    else:
        bn_file = raw_dir / str(slug_ts) / "binance.jsonl"
        if bn_file.exists():
            try:
                for line in bn_file.read_text(encoding="utf-8").splitlines():
                    d = json.loads(line)
                    if "price" in d:
                        ts = (d.get("timestamp_ms") or d.get("received_at_ms") or 0) / 1000.0
                        if exec_ts - 30.0 <= ts <= exec_ts:
                            tot += float(d.get("buy_qty") or 0.0) - float(d.get("sell_qty") or 0.0)
                found = True
            except Exception:
                found = False

    if not found:
        return None
    cache[slug_ts] = tot
    return sign * tot


class TelegramCommander:
    """Handles whitelisted Telegram commands with Apple-minimalist HTML responses."""

    def __init__(
        self,
        bot_token: str,
        allowed_chat_id: str,
        data_dir: Path = Path("data"),
        raw_dir: Path = Path("data/raw"),
        status_file: Path = Path("data/s3_sync_status.json"),
        bucket: str = "alphora-polymarket-btc-archive",
        region: str = "eu-west-1",
        start_ist_date: str = "2026-12-05",
        pm2_log_dir: Path = Path("/home/ubuntu/.pm2/logs"),
        s3_log_file: Path = Path("/home/ubuntu/s3_sync.log"),
        pm2_provider: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        recorder_provider: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
        paper_provider: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
        sync_runner: Optional[Callable[..., Dict[str, Any]]] = None,
        telegram_sender: Optional[Callable[[str, str, str], Tuple[bool, str]]] = None,
    ):
        self.bot_token = bot_token.strip()
        self.allowed_chat_id = str(allowed_chat_id).strip()
        self.data_dir = Path(data_dir)
        self.raw_dir = Path(raw_dir)
        self.status_file = Path(status_file)
        self.bucket = bucket
        self.region = region
        self.start_ist_date = start_ist_date
        self.pm2_log_dir = Path(pm2_log_dir)
        self.s3_log_file = Path(s3_log_file)

        self._get_pm2 = pm2_provider or _get_pm2_processes
        self._get_rec = recorder_provider or fetch_recorder_snapshot
        self._get_paper = paper_provider or fetch_paper_state_snapshot
        self._run_sync = sync_runner or run_sync
        self._tg_send = telegram_sender or send_telegram_html
        self._flow_cache: Dict[int, float] = {}

    def is_authorized(self, chat_id: Any) -> bool:
        return bool(self.allowed_chat_id) and str(chat_id).strip() == self.allowed_chat_id

    def handle_text(self, chat_id: Any, text: str, now_ts: Optional[float] = None) -> Optional[str]:
        if not self.is_authorized(chat_id):
            return None
        raw = (text or "").strip()
        if not raw.startswith("/"):
            return None
        parts = raw.split()
        cmd = parts[0].split("@")[0].lower()
        args = parts[1:]

        if cmd in ("/help", "/start"):
            return self.cmd_help()
        if cmd == "/status":
            return self.cmd_status(now_ts=now_ts)
        if cmd in ("/pnl", "/today"):
            return self.cmd_pnl(now_ts=now_ts)
        if cmd == "/losses":
            return self.cmd_losses(now_ts=now_ts)
        if cmd == "/compare":
            return self.cmd_compare(now_ts=now_ts)
        if cmd == "/recorder":
            return self.cmd_recorder(now_ts=now_ts)
        if cmd == "/s3":
            return self.cmd_s3(now_ts=now_ts)
        if cmd == "/sync_now":
            return self.cmd_sync_now(chat_id=str(chat_id))
        if cmd == "/logs":
            svc = args[0].lower() if args else "recorder"
            return self.cmd_logs(svc, now_ts=now_ts)

        return (
            "<b>Alphora Quant</b> · <i>Unknown Command</i>\n\n"
            f"<code>{html.escape(cmd)}</code> is not recognized.\n"
            "Tap /help to view available commands."
        )

    def cmd_help(self) -> str:
        return "\n".join([
            "<b>Alphora Quant</b> · <i>Command Directory</i>",
            "<code>Whitelisted Read-Only Telemetry &amp; Diagnostics</code>",
            "",
            "<blockquote><b>Trading &amp; Strategy</b>\n"
            "<code>/pnl</code>       · Today IST &amp; cumulative M09+R7+R46 PnL\n"
            "<code>/losses</code>    · Today's losing trades, R46 exits &amp; slippage\n"
            "<code>/compare</code>   · Paper live vs R1+R2+R6 &amp; 1C compounding\n"
            "<code>/status</code>    · PM2 fleet, feeds, EC2 disk &amp; S3 health</blockquote>",
            "",
            "<blockquote><b>Recorder &amp; Cloud Archive</b>\n"
            "<code>/recorder</code>  · 24/7 capture, Strike K, Spot &amp; queues\n"
            "<code>/s3</code>        · Multi-day S3 archive &amp; DB ledger\n"
            "<code>/sync_now</code>  · Run immediate S3 upload &amp; MD5 verify\n"
            "<code>/logs</code>      · Tail last 15 lines (<code>live|recorder|paper|m09|s3</code>)</blockquote>",
        ])

    def cmd_status(self, now_ts: Optional[float] = None) -> str:
        procs = self._get_pm2()
        rec = self._get_rec()
        s3 = _read_s3_status(self.status_file)
        disk = shutil.disk_usage(str(self.data_dir if self.data_dir.exists() else Path(".")))
        free_gb = disk.free / (1024 ** 3)
        total_gb = disk.total / (1024 ** 3)
        ram_free = _read_ram_free_mb()

        s3_st = (s3 or {}).get("overall_status", "NOT_RUN")
        s3_dot = "🟢" if s3_st == "VERIFIED" else ("🟡" if s3_st == "NOT_RUN" else "🔴")

        if rec and "feeds" in rec:
            feed_ok = bool(rec.get("feeds", {}).get("overall_healthy"))
            feed_txt = "LIVE (Recorder)" if feed_ok else (rec.get("feeds", {}).get("health_reason") or "DEGRADED")
            feed_dot = "🟢" if feed_ok else "🟡"
        else:
            paper = self._get_paper()
            if paper:
                telem = paper.get("edge_telemetry") or {}
                feed_ok = (paper.get("feed_status") == "CONNECTED") and bool(telem.get("feed_healthy", True))
                stale = paper.get("staleness_sec")
                stale_s = f"{float(stale):.1f}s" if isinstance(stale, (int, float)) and float(stale) < 100 else "--"
                feed_txt = (
                    f"LIVE (Paper · CL+TWAP+BN · {stale_s})"
                    if feed_ok
                    else f"{paper.get('feed_status', 'UNAVAILABLE')} ({telem.get('feed_reason', 'stale')})"
                )
                feed_dot = "🟢" if feed_ok else "🟡"
            else:
                feed_txt = "UNAVAILABLE"
                feed_dot = "🟡"

        lines = [
            "<b>Alphora Quant</b> · <i>System Status</i>",
            f"<code>{_now_ist_str(now_ts)}</code>",
            "",
        ]
        if procs:
            tbl = ["Service             St   Up       RAM"]
            tbl.append("────────────────────────────────────────")
            for p in procs:
                dot = "●" if p["status"] == "ONLINE" else "○"
                tbl.append(f"{p['name']:<18}  {dot}    {p['uptime']:<7}  {p['mem_mb']:>5.0f}MB")
            lines.append("<blockquote><b>PM2 Fleet</b>\n<pre>" + html.escape("\n".join(tbl)) + "</pre></blockquote>")
        else:
            lines.append("<blockquote><b>PM2 Fleet</b>\n<code>PM2 process list unavailable</code></blockquote>")

        ram_str = f"<code>{ram_free:.0f} MB free</code>" if ram_free is not None else "<code>--</code>"
        lines.extend([
            "",
            "<blockquote><b>Infrastructure &amp; Feeds</b>\n"
            f"{feed_dot} Feeds      <code>{html.escape(str(feed_txt))}</code>\n"
            f"{s3_dot} S3 Backup  <code>{html.escape(s3_st)}</code> · <code>{(s3 or {}).get('days_recorded', 0)}d</code> · <code>{(s3 or {}).get('verified_total_count', 0)} files</code>\n"
            f"Disk Free   <code>{free_gb:.2f} / {total_gb:.1f} GB</code>\n"
            f"Memory Free {ram_str}</blockquote>",
        ])
        return "\n".join(lines)

    def cmd_pnl(self, now_ts: Optional[float] = None) -> str:
        day_str, d_start, d_end = _today_ist_bounds(now_ts)
        d_num = max(1, (datetime.date.fromisoformat(day_str) - datetime.date.fromisoformat(self.start_ist_date)).days + 1)

        tbl = [
            "Bot     Eq($)    Today W/L    Day     Cum",
            "─────────────────────────────────────────────",
        ]
        notes = []
        for short_name, full_key in [("B0 ", "B0 (paper)"), ("B9 ", "B9 (paper1)"), ("B11", "B11 (paper2)")]:
            db_name = dict(BOT_LEDGERS)[full_key]
            rep = query_bot_snapshot(self.data_dir / db_name, d_start, d_end)
            if not rep:
                continue
            disp_name, mode_note = resolve_paper_slot_meta(self.data_dir, short_name, full_key, rep)
            d = rep["day"]
            c = rep["cum"]
            e = rep["early"]
            lt = rep["late"]
            wl = f"{d['w']}/{d['l']} ({d['wr']:.0f}%)" if d["n"] else "0/0 (--)"
            eq_s = f"${rep['equity_usd']:.2f}"
            dp_s = f"{'+' if d['pnl'] >= 0 else '-'}${abs(d['pnl']):.2f}"
            cp_s = f"{'+' if c['pnl'] >= 0 else '-'}${abs(c['pnl']):.2f}"
            tbl.append(f"{disp_name:<6}  {eq_s:<7}  {wl:<11}  {dp_s:<7} {cp_s:<8}")
            extra_line = f"\n<code>  {html.escape(mode_note)}</code>" if mode_note else ""
            notes.append(
                f"<b>{html.escape(disp_name)}</b>  ·  ROI <code>{d['roi']:+.2f}%</code>  ·  DD <code>${d['dd']:.2f}</code>\n"
                f"<code>  t≤245s {e['w']}W/{e['l']}L ({'+' if e['pnl'] >= 0 else '-'}${abs(e['pnl']):.2f})  |  t&gt;245s {lt['w']}W/{lt['l']}L ({'+' if lt['pnl'] >= 0 else '-'}${abs(lt['pnl']):.2f})</code>"
                f"{extra_line}"
            )

        live_block = None
        live_db = self.data_dir / "live_ledger.db"
        if live_db.exists():
            live_rep = query_bot_snapshot(live_db, d_start, d_end)
            if live_rep:
                from scripts.live_daily_digest import resolve_live_digest_meta
                lmeta = resolve_live_digest_meta(
                    env_path=self.data_dir.parent / ".env",
                    control_state_path=self.data_dir / "live_control_state.json",
                    rep=live_rep,
                )
                ld = live_rep["day"]
                lc = live_rep["cum"]
                le = live_rep["early"]
                llt = live_rep["late"]
                lseed = max(0.01, float(lmeta["seed_usd"]))
                lroi = ((live_rep["equity_usd"] - lseed) / lseed) * 100.0
                lwl = f"{ld['w']}/{ld['l']} ({ld['wr']:.0f}%)" if ld["n"] else "0/0 (--)"
                leq_s = f"${live_rep['equity_usd']:.2f}"
                ldp_s = f"{'+' if ld['pnl'] >= 0 else '-'}${abs(ld['pnl']):.2f}"
                lcp_s = f"{'+' if lc['pnl'] >= 0 else '-'}${abs(lc['pnl']):.2f}"
                ltbl = [
                    "Bot        Eq($)    Today W/L    Day     Cum",
                    "────────────────────────────────────────────────",
                    f"{lmeta['tag']:<9}  {leq_s:<7}  {lwl:<11}  {ldp_s:<7} {lcp_s:<8}",
                ]
                op_s = "PAUSED" if lmeta["paused"] else "WORKING"
                live_block = (
                    f"<blockquote><b>Live Execution ({html.escape(lmeta['tag'])} · {op_s})</b>\n"
                    f"<pre>{html.escape(chr(10).join(ltbl))}</pre></blockquote>\n"
                    f"<b>{html.escape(lmeta['tag'])}</b>  ·  ${lseed:.0f} Seed ROI <code>{lroi:+.2f}%</code>  ·  DD <code>${lc['dd']:.2f}</code>\n"
                    f"<code>  t≤245s {le['w']}W/{le['l']}L ({'+' if le['pnl'] >= 0 else '-'}${abs(le['pnl']):.2f})  |  t&gt;245s {llt['w']}W/{llt['l']}L ({'+' if llt['pnl'] >= 0 else '-'}${abs(llt['pnl']):.2f})</code>\n"
                    f"<code>  Active ${lmeta['active_usd']:.2f} · Vault ${lmeta['vault_usd']:.2f} · Next Sweep ${lmeta['next_sweep_usd']:.2f} · C10 DailyCap {int(round(lmeta['c10_pct'] * 100))}%</code>"
                )

        lines = [
            f"<b>Alphora Quant</b> · <i>Day {d_num} Performance</i>",
            f"<code>{day_str} · 00:00 IST → Now · {_now_ist_str(now_ts)}</code>",
            "",
        ]
        if live_block:
            lines.extend([live_block, ""])
        lines.append("<blockquote><b>Paper Fleet Live Equity</b>\n<pre>" + html.escape("\n".join(tbl)) + "</pre></blockquote>")
        lines.extend(notes if notes else ["<i>No settled trade databases found yet.</i>"])
        return "\n".join(lines)

    def cmd_losses(self, now_ts: Optional[float] = None) -> str:
        day_str, d_start, d_end = _today_ist_bounds(now_ts)
        lines = [
            "<b>Alphora Quant</b> · <i>Today's Losing Trades</i>",
            f"<code>{day_str} · 00:00 IST → Now</code>",
            "",
        ]
        any_loss = False
        for short_name, full_key in [("LIVE", "LIVE"), ("B0", "B0 (paper)"), ("B9", "B9 (paper1)"), ("B11", "B11 (paper2)")]:
            db_path = self.data_dir / dict(BOT_LEDGERS)[full_key]
            if not db_path.exists():
                continue
            if full_key == "LIVE":
                from scripts.live_daily_digest import resolve_live_digest_meta
                disp_name = resolve_live_digest_meta(
                    self.data_dir.parent / ".env",
                    self.data_dir / "live_control_state.json",
                )["tag"]
            else:
                disp_name, _ = resolve_paper_slot_meta(self.data_dir, short_name, full_key, None)
            rows = _ro_sqlite_query(
                db_path,
                "SELECT slug, side, winner, trigger_prob, avg_price, pnl_usd, exec_ts "
                "FROM paper_trades WHERE exec_ts >= ? AND exec_ts < ? AND status='SETTLED' AND pnl_usd < 0 "
                "AND exec_ts >= COALESCE((SELECT MAX(created_at_ts) FROM capital_transactions WHERE idempotency_key LIKE 'equity-reset-%' OR idempotency_key LIKE 'init-fresh-%'), 0) "
                "ORDER BY exec_ts ASC",
                (d_start, d_end),
            )
            if not rows:
                continue
            any_loss = True
            block = []
            for r in rows[:10]:
                slug_ts = int(str(r["slug"]).split("-")[-1])
                off = float(r["exec_ts"]) - slug_ts
                t_ist = datetime.datetime.fromtimestamp(float(r["exec_ts"]), tz=IST).strftime("%H:%M")
                trig = r.get("trigger_prob")
                slip = (float(r["avg_price"]) - float(trig)) if trig is not None else 0.0
                block.append(
                    f"{t_ist}  {slug_ts}  t+{off:5.1f}s  {r['side']}->{r['winner']}  "
                    f"p={float(r['avg_price']):.2f} ({slip:+.2f})  ${float(r['pnl_usd']):+.2f}"
                )
            lines.append(f"<blockquote><b>{html.escape(disp_name)} · {len(rows)} {'Loss' if len(rows)==1 else 'Losses'}</b>\n<pre>" + html.escape("\n".join(block)) + "</pre></blockquote>")

        if not any_loss:
            lines.append("<blockquote>🟢 <b>Zero Losses Today</b>\nAll three paper bots are undefeated since 00:00 IST.</blockquote>")
        return "\n".join(lines)

    def cmd_compare(self, now_ts: Optional[float] = None) -> str:
        day_str, d_start, d_end = _today_ist_bounds(now_ts)
        db_path = self.data_dir / "paper_ledger.db"
        rows = _ro_sqlite_query(
            db_path,
            "SELECT slug, side, stake_usd, pnl_usd, exec_ts FROM paper_trades "
            "WHERE exec_ts >= ? AND exec_ts < ? AND status='SETTLED' AND pnl_usd IS NOT NULL "
            "ORDER BY exec_ts ASC",
            (d_start, d_end),
        )
        if not rows:
            return f"<b>Alphora Quant</b> · <i>Strategy Compare</i>\n<code>{day_str}</code>\n\n<blockquote><i>No settled B0 trades today yet.</i></blockquote>"

        enriched = []
        for r in rows:
            slug_ts = int(str(r["slug"]).split("-")[-1])
            off = float(r["exec_ts"]) - slug_ts
            hr = datetime.datetime.fromtimestamp(float(r["exec_ts"]), tz=IST).hour
            sf = _signed_flow_30s(self.raw_dir, slug_ts, str(r["side"]), float(r["exec_ts"]), self._flow_cache)
            enriched.append({**r, "off": off, "hr": hr, "sf": sf, "win": float(r["pnl_usd"]) > 0})

        def _flat(items: List[Dict[str, Any]]) -> Tuple[int, int, int, float, float]:
            n = len(items)
            w = sum(1 for x in items if x["win"])
            pnl = sum(float(x["pnl_usd"]) for x in items)
            stk = sum(float(x["stake_usd"]) for x in items)
            roi = (pnl / stk * 100.0) if stk else 0.0
            return n, w, n - w, pnl, roi

        def _comp(items: List[Dict[str, Any]], frac: float, start_eq: float = 5.0) -> Tuple[float, float]:
            eq = pk = start_eq
            dd_pct = 0.0
            for x in items:
                stake = min(eq, max(1.0, round(eq * frac, 2)))
                eq += stake * (float(x["pnl_usd"]) / float(x["stake_usd"]))
                pk = max(pk, eq)
                if pk > 0:
                    dd_pct = max(dd_pct, (pk - eq) / pk * 100.0)
            return eq, dd_pct

        f_base = enriched
        f_r1 = [x for x in enriched if x["off"] <= 245.0]
        f_r12 = [x for x in f_r1 if (x["sf"] is None or x["sf"] > -5.0)]
        f_r126 = [x for x in f_r12 if not (20 <= x["hr"] < 22)]

        tbl = [
            "Rule Set          N (W/L)     PnL     ROI",
            "──────────────────────────────────────────",
        ]
        for lbl, grp in [("B0 Base (Live)", f_base), ("B0 + R1", f_r1), ("B0 + R1 + R2", f_r12), ("B0 + R1+R2+R6", f_r126)]:
            n, w, l, pnl, roi = _flat(grp)
            p_s = f"{'+' if pnl >= 0 else '-'}${abs(pnl):.2f}"
            tbl.append(f"{lbl:<16}  {n:2d} ({w:2d}/{l:<2d})  {p_s:<7} {roi:+5.2f}%")

        eq20, dd20 = _comp(f_r126, 0.20, 5.0)
        eq15, dd15 = _comp(f_r126, 0.15, 5.0)

        return "\n".join([
            "<b>Alphora Quant</b> · <i>Rule &amp; Compounding Compare</i>",
            f"<code>{day_str} · Evaluated on {len(enriched)} live B0 entries</code>",
            "",
            "<blockquote><b>Flat $5 Re-Filter</b>\n<pre>" + html.escape("\n".join(tbl)) + "</pre></blockquote>",
            "",
            "<blockquote><b>1C Compounding (Today $5.00 Start · B0+R1+R2+R6)</b>\n"
            f"• <b>1C 20%:</b> <code>$5.00 → ${eq20:.2f}</code> (<code>{(eq20/5-1)*100:+.1f}%</code> · DD <code>{dd20:.1f}%</code>)\n"
            f"• <b>1C 15%:</b> <code>$5.00 → ${eq15:.2f}</code> (<code>{(eq15/5-1)*100:+.1f}%</code> · DD <code>{dd15:.1f}%</code>)</blockquote>",
        ])

    def cmd_recorder(self, now_ts: Optional[float] = None) -> str:
        rec = self._get_rec()
        if not rec:
            return "<b>Alphora Quant</b> · <i>Recorder Monitor</i>\n\n<blockquote>🟡 Unable to reach local recorder API (<code>127.0.0.1:8084</code>).</blockquote>"

        sess = rec.get("session", {}) or {}
        win = rec.get("window", {}) or {}
        mkt = rec.get("market", {}) or {}
        feeds = rec.get("feeds", {}) or {}
        st = rec.get("storage", {}) or {}
        dot = "🟢" if rec.get("status") == "RECORDING" else "🔴"
        basis = mkt.get("basis_usd")
        basis_s = f"${basis:+.2f}" if basis is not None else "--"

        title_rec = "24/7 Data Recorder" if sess.get("continuous") else "7-Day Data Recorder"
        mode_line = (
            "Mode      <code>24/7 Continuous (48h Prune)</code>"
            if sess.get("continuous")
            else f"Auto-Stop <code>{html.escape(str(sess.get('stop_eta_ist', '--')))}</code>"
        )
        return "\n".join([
            f"<b>Alphora Quant</b> · <i>{title_rec}</i>",
            f"<code>{_now_ist_str(now_ts)}</code>",
            "",
            f"<blockquote>{dot} <b>Session · {html.escape(str(rec.get('status')))}</b>\n"
            f"Elapsed   <code>{html.escape(str(sess.get('elapsed_formatted', '--')))}</code> ({sess.get('progress_pct', 0)}%)\n"
            f"{mode_line}\n"
            f"Disk      <code>{st.get('disk_free_gb', 0)} GB free</code> · <code>{st.get('raw_dir_mb', 0)} MB</code> raw ({st.get('compressed_windows', 0)} .tar.gz)</blockquote>",
            "",
            "<blockquote><b>Active 5m Window</b>\n"
            f"Slug      <code>{html.escape(str(win.get('slug', '--')))}</code> (<code>t+{win.get('elapsed_sec', 0)}s</code>)\n"
            f"Strike K  <code>${float(win.get('strike_K') or 0):,.2f}</code> · Spot <code>${float(mkt.get('chainlink_price') or 0):,.2f}</code>\n"
            f"Basis     <code>{basis_s}</code> · Queue <code>{win.get('writer_queue_size', 0)}</code>\n"
            f"Gaps      <code>CL:{feeds.get('chainlink', {}).get('gaps', 0)} · BN:{feeds.get('binance', {}).get('gaps', 0)} · CLOB:{'OK' if feeds.get('clob', {}).get('connected') else 'DOWN'}</code></blockquote>",
        ])

    def cmd_s3(self, now_ts: Optional[float] = None) -> str:
        s3 = _read_s3_status(self.status_file)
        if not s3:
            return "<b>Alphora Quant</b> · <i>S3 Cloud Archive</i>\n\n<blockquote>🟡 No sync status recorded yet. Run /sync_now to initialize.</blockquote>"

        st = s3.get("overall_status", "UNKNOWN")
        dot = "🟢" if st == "VERIFIED" else "🔴"
        prune_txt = f"Auto >{int(s3.get('prune_hours', 48))}h" if s3.get("prune_enabled") else "Held (Day 7)"

        tbl = [
            "Day   Date        Local   S3    Err  DB   Size",
            "───────────────────────────────────────────────",
        ]
        for row in reversed(s3.get("days_history", []) or []):
            err = (row.get("failed_count") or 0) + (row.get("corrupt_count") or 0)
            db_s = "OK" if row.get("db_backed_up") else "--"
            tbl.append(
                f"D{row.get('day_number', '?'):<3}  {row.get('ist_date', '--'):<10}  "
                f"{row.get('local_windows', 0):<5}  {row.get('s3_verified_windows', 0):<5}  "
                f"{err:<3}  {db_s:<3}  {float(row.get('size_mb', 0)):>5.0f}M"
            )

        return "\n".join([
            "<b>Alphora Quant</b> · <i>S3 Cloud Archive</i>",
            f"<code>Last Run: {html.escape(str(s3.get('last_run_ist', '--')))}</code>",
            "",
            f"<blockquote>{dot} <b>{html.escape(st)}</b> · <code>s3://{html.escape(str(s3.get('bucket')))}</code>\n"
            f"Verified <code>{s3.get('verified_total_count', 0)}</code> (+<code>{s3.get('uploaded_new_count', 0)}</code>) · "
            f"Size <code>{float(s3.get('s3_total_gb', 0)):.2f} GB</code>\n"
            f"Errors   <code>{s3.get('failed_count', 0)} failed / {s3.get('corrupt_count', 0)} corrupt</code> · "
            f"DBs <code>{s3.get('db_ok_count', 0)}/{s3.get('db_total_count', 0)} ok</code>\n"
            f"Days     <code>{s3.get('days_recorded', 0)} recorded ({s3.get('days_complete', 0)} complete)</code> · "
            f"Prune <code>{prune_txt}</code></blockquote>",
            "",
            "<pre>" + html.escape("\n".join(tbl)) + "</pre>",
        ])

    def cmd_sync_now(self, chat_id: str) -> str:
        self._tg_send(self.bot_token, chat_id, "⏳ <b>Running S3 sync &amp; MD5 verification...</b>")
        with acquire_sync_lock():
            res = self._run_sync(
                bucket=self.bucket,
                region=self.region,
                data_dir=self.data_dir,
                raw_dir=self.raw_dir,
                status_file=self.status_file,
                start_ist_date=self.start_ist_date,
                prune_enabled=False,
                send_telegram=False,
            )
        st = res.get("overall_status", "UNKNOWN")
        dot = "🟢" if st == "VERIFIED" else "🔴"
        return "\n".join([
            "<b>Alphora Quant</b> · <i>On-Demand S3 Verification</i>",
            f"<code>{html.escape(str(res.get('last_run_ist', '')))}</code>",
            "",
            f"<blockquote>{dot} <b>Status: {html.escape(st)}</b>\n"
            f"Uploaded <code>+{res.get('uploaded_new_count', 0)}</code> · Verified <code>{res.get('verified_total_count', 0)}</code>\n"
            f"Errors   <code>{res.get('failed_count', 0)} failed / {res.get('corrupt_count', 0)} corrupt</code>\n"
            f"DBs      <code>{res.get('db_ok_count', 0)}/{res.get('db_total_count', 0)} ok</code> · "
            f"Size <code>{float(res.get('s3_total_gb', 0)):.2f} GB</code> · Free <code>{res.get('ec2_free_gb', 0)} GB</code></blockquote>",
        ])

    def cmd_logs(self, service: str, now_ts: Optional[float] = None) -> str:
        svc = service.strip().lower()
        tail_lines: List[str] = []
        src_label = svc
        if svc == "s3":
            src_label = "s3_sync.log"
            if self.s3_log_file.exists():
                tail_lines = list(deque(self.s3_log_file.read_text(encoding="utf-8", errors="replace").splitlines(), maxlen=15))
        elif svc in LOG_TARGET_MAP:
            out_name, err_name = LOG_TARGET_MAP[svc]
            candidates = [self.pm2_log_dir / out_name, self.pm2_log_dir / err_name]
            non_empty = [p for p in candidates if p.exists() and p.stat().st_size > 0]
            if non_empty:
                target = max(non_empty, key=lambda p: p.stat().st_mtime)
                src_label = target.name
                tail_lines = list(deque(target.read_text(encoding="utf-8", errors="replace").splitlines(), maxlen=15))
            else:
                src_label = err_name
        else:
            valid = ", ".join(sorted(list(LOG_TARGET_MAP.keys()) + ["s3"]))
            return f"<b>Alphora Quant</b> · <i>Logs</i>\n\n<blockquote>Unknown target <code>{html.escape(svc)}</code>.\nAvailable: <code>{html.escape(valid)}</code></blockquote>"

        body = "\n".join(tail_lines) if tail_lines else "(empty or log file not present)"
        if len(body) > 3200:
            body = body[-3200:]
        return "\n".join([
            f"<b>Alphora Quant</b> · <i>Logs ({html.escape(src_label)})</i>",
            f"<code>{_now_ist_str(now_ts)}</code>",
            "",
            "<pre>" + html.escape(body) + "</pre>",
        ])

    def register_menu(self) -> bool:
        url = f"https://api.telegram.org/bot{self.bot_token}/setMyCommands"
        payload = json.dumps({"commands": TELEGRAM_MENU_COMMANDS}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return bool(json.loads(r.read().decode("utf-8")).get("ok"))
        except Exception as exc:
            log.warning("setMyCommands failed: %s", exc)
            return False

    def poll_forever(self) -> None:
        running = True

        def _stop(_sig, _frame):
            nonlocal running
            running = False

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

        self.register_menu()
        offset = 0
        # Flush backlog older than startup so stale messages don't replay on restart
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{self.bot_token}/getUpdates?timeout=0", timeout=10) as r:
                init_updates = json.loads(r.read().decode("utf-8")).get("result", [])
                if init_updates:
                    offset = int(init_updates[-1]["update_id"]) + 1
        except Exception:
            pass

        log.info("Telegram Commander online (whitelisted chat_id=%s)", self.allowed_chat_id)
        while running:
            try:
                url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates?timeout=25&offset={offset}"
                with urllib.request.urlopen(url, timeout=35) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                for upd in data.get("result", []):
                    offset = int(upd["update_id"]) + 1
                    msg = upd.get("message") or upd.get("edited_message")
                    if not msg:
                        continue
                    chat_id = (msg.get("chat") or {}).get("id")
                    text = msg.get("text") or ""
                    reply = self.handle_text(chat_id, text)
                    if reply:
                        self._tg_send(self.bot_token, str(chat_id), reply[:4090])
            except Exception as exc:
                log.warning("Telegram poll error: %s", exc)
                time.sleep(3.0)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    load_env_file(ROOT_DIR / ".env.s3")
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        log.error("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID in .env.s3")
        return 1

    commander = TelegramCommander(
        bot_token=token,
        allowed_chat_id=chat_id,
        data_dir=ROOT_DIR / "data",
        raw_dir=ROOT_DIR / "data" / "raw",
        status_file=ROOT_DIR / "data" / "s3_sync_status.json",
        bucket=os.getenv("S3_ARCHIVE_BUCKET", "alphora-polymarket-btc-archive"),
        region=os.getenv("AWS_REGION", "eu-west-1"),
    )
    commander.poll_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
