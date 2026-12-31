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
    {"command": "pnl", "description": "Clean Live + Paper Lab equity, WR, PF & DD"},
    {"command": "trades", "description": "Last fills & early exits (all or per bot)"},
    {"command": "streak", "description": "Win/loss streaks, PF & break-even WR health"},
    {"command": "losses", "description": "Today losing trades, exits & slippage"},
    {"command": "config", "description": "Active model, band, rules & caps per bot"},
    {"command": "audit", "description": "14-day Kaggle certification vs live fleet"},
    {"command": "status", "description": "PM2 fleet, feeds, EC2 disk & S3 health"},
    {"command": "compare", "description": "Rule ablation & compounding replay on today"},
    {"command": "recorder", "description": "24/7 capture, Strike K, Spot & queues"},
    {"command": "s3", "description": "Multi-day S3 cloud archive & DB ledger"},
    {"command": "sync_now", "description": "Run immediate S3 upload & MD5 verification"},
    {"command": "logs", "description": "Tail last 15 lines (live|paper|paper1|paper2|recorder|s3)"},
    {"command": "help", "description": "Show command directory"},
]

LOG_TARGET_MAP = {
    "live": ("polybot-live-out.log", "polybot-live-error.log"),
    "m08": ("polybot-live-out.log", "polybot-live-error.log"),
    "recorder": ("polybot-recorder-out.log", "polybot-recorder-error.log"),
    "paper": ("polybot-paper-out.log", "polybot-paper-error.log"),
    "m05": ("polybot-paper-out.log", "polybot-paper-error.log"),
    "b0": ("polybot-paper-out.log", "polybot-paper-error.log"),
    "paper1": ("polybot-paper1-out.log", "polybot-paper1-error.log"),
    "m10": ("polybot-paper1-out.log", "polybot-paper1-error.log"),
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


_SAFE_CONFIG_KEYS = frozenset({
    "STRATEGY", "STRATEGY_VARIANT", "BOT_LABEL", "SIZING_MODE", "RISK_OVERLAY",
    "STARTING_EQUITY_USD", "MICRO_STAKE_CAP_USD", "VAULT_MAX_STAKE_USD",
    "PRICE_MIN", "PRICE_MAX", "MIN_EDGE", "Z_MIN",
    "ENTRY_START_SEC", "ENTRY_END_SEC", "REQUIRE_TWAP_LEAD", "REQUIRE_OFI_ALIGN",
    "ENABLE_R48_CONF_TIER", "ENABLE_R50_WR_THROTTLE", "MIN_ER_120S",
    "R55_ADAPTIVE_ER", "MIN_VR_Q4", "R62_TWAP_GUARD", "EDGE_PREDICTOR_MODE",
    "ENABLE_R66_DEEP_BOOK", "R66_MIN_TOP2_USD", "R66_MIN_OBI_TOP3",
    "ENABLE_R65_BASIS_BLOCK", "R65_CLOSE_LEAD_USD",
    "AUTO_WITHDRAW_CELL_FLOOR_USD", "AUTO_WITHDRAW_SKIM_PCT",
    "TRAILING_PROB_STOP", "TRAILING_PROB_MAX_EXIT_PROB", "TRAILING_PROB_PERSIST_SEC",
    "STOP_LOSS_BID_MAX", "STOP_LOSS_BID_MIN", "STOP_LOSS_BID_PERSIST_SEC", "STOP_LOSS_REQUIRE_ADVERSE_SPOT",
    "C10_DAILY_LOSS_PCT", "C10_MIN_DAILY_BUDGET_USD", "C08_EMA_TRADES", "C08_MIN_MULTIPLIER",
})

_CELL_SHORT_NAMES: Dict[str, str] = {
    "bot6_ratchet33": "Bot6 33/67",
    "bot4_ratchet20": "Bot4 20/80",
    "baseline_m08": "Init M08",
    "live_bot6_20": "Live Bot6",
    "paper_bot6_20": "Paper M49",
    "paper1_bot6_20": "Paper1 M38",
    "paper2_bot6_20": "Paper2 M39",
}


def _short_cell_name(cell_id: str) -> str:
    return _CELL_SHORT_NAMES.get(str(cell_id or ""), str(cell_id or "Cell")[:10])

_BOT_SLOTS: Tuple[Tuple[str, str, str], ...] = (
    ("live", ".env", "live_ledger.db"),
    ("paper", ".env.paper", "paper_ledger.db"),
    ("paper1", ".env.paper1", "paper1_ledger.db"),
    ("paper2", ".env.paper2", "paper2_ledger.db"),
)


def _read_safe_env_dict(env_path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not env_path.exists():
        return out
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = raw.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        if k in _SAFE_CONFIG_KEYS:
            out[k] = v.strip().strip('"').strip("'")
    return out


def _short_sizing_tag(sizing_mode: str, risk_overlay: str) -> str:
    sm = (sizing_mode or "fixed").lower()
    ro = (risk_overlay or "none").lower()
    s_lbl = {
        "vault_10": "C4 Vault",
        "regime_kelly": "C11 Kelly",
        "inverse_risk": "C7 InvRisk",
        "smooth_10": "C2 Smooth",
        "vol_adapt": "C5 VolAdapt",
    }.get(sm, sm)
    o_lbl = {
        "c08_equity_ema": "C08 EMA20",
        "c10_daily_cap": "C10 Cap12%",
    }.get(ro, "")
    return f"{s_lbl} + {o_lbl}" if o_lbl else s_lbl


def _short_exit_tag(env: Dict[str, str]) -> str:
    bid_max = env.get("STOP_LOSS_BID_MAX", "")
    if bid_max and float(bid_max) > 0:
        adv = env.get("STOP_LOSS_REQUIRE_ADVERSE_SPOT", "").lower() in ("true", "1", "yes")
        p_s = env.get("STOP_LOSS_BID_PERSIST_SEC", "").strip()
        prefix = "SpotAdv≤" if adv else "BidStop≤"
        suf = f" {float(p_s):.1f}s" if (adv and p_s) else ""
        return f"{prefix}${float(bid_max):.2f}{suf}"
    if env.get("TRAILING_PROB_STOP", "").lower() in ("true", "1", "yes"):
        mx = env.get("TRAILING_PROB_MAX_EXIT_PROB", "")
        tp = env.get("TRAILING_PROB_PERSIST_SEC", "").strip()
        tp_suf = f" {float(tp):.1f}s" if (tp and float(tp) > 0) else ""
        return f"R46 P≤{float(mx):.2f}{tp_suf}" if mx else f"R46 Trail{tp_suf}"
    return "Hold"


def _compute_live_cells_summary(db_path: Path, d_start: float, d_end: float) -> List[Dict[str, Any]]:
    """Read-only summary of split Live Cells (`live_cells` + `live_cell_trade_allocations`)."""
    if not db_path.exists():
        return []
    try:
        cells = _ro_sqlite_query(db_path, "SELECT * FROM live_cells ORDER BY rowid ASC")
    except Exception:
        return []
    if not cells:
        return []
    try:
        allocs = _ro_sqlite_query(
            db_path,
            "SELECT cell_id, status, pnl_cents, exec_ts FROM live_cell_trade_allocations ORDER BY exec_ts ASC",
        )
    except Exception:
        allocs = []

    out: List[Dict[str, Any]] = []
    for c in cells:
        cid = str(c["cell_id"])
        c_allocs = [a for a in allocs if str(a["cell_id"]) == cid and a["status"] == "SETTLED" and a["pnl_cents"] is not None]
        day_allocs = [a for a in c_allocs if d_start <= float(a["exec_ts"] or 0.0) < d_end]
        dw = sum(1 for a in day_allocs if int(a["pnl_cents"]) > 0)
        dl = sum(1 for a in day_allocs if int(a["pnl_cents"]) < 0)
        dp = sum(int(a["pnl_cents"]) for a in day_allocs) / 100.0
        cw = sum(1 for a in c_allocs if int(a["pnl_cents"]) > 0)
        cl = sum(1 for a in c_allocs if int(a["pnl_cents"]) < 0)
        seed = int(c["seed_cents"]) / 100.0
        tot = int(c["total_cents"]) / 100.0
        roi = ((tot - seed) / seed * 100.0) if seed > 0 else 0.0
        out.append({
            "cell_id": cid,
            "label": str(c["label"]),
            "mode": str(c["mode"]),
            "seed_usd": seed,
            "total_usd": tot,
            "active_usd": int(c["active_cents"]) / 100.0,
            "protected_usd": int(c["protected_cents"]) / 100.0,
            "cycle_num": int(c["cycle_num"]),
            "paused": bool(c["paused"]),
            "stopped_today": bool(c["stopped_today"]),
            "daily_losses": int(c["daily_losses"]),
            "max_daily_losses": int(c["max_daily_losses"]),
            "roi_pct": roi,
            "day_w": dw,
            "day_l": dl,
            "day_pnl": dp,
            "cum_w": cw,
            "cum_l": cl,
            "withdrawn_usd": int(c.get("withdrawn_cents") or 0) / 100.0,
            "pending_withdraw_usd": int(c.get("pending_withdraw_cents") or 0) / 100.0,
        })
    return out


def _compute_rich_bot_stats(
    data_dir: Path,
    slot_key: str,
    env_name: str,
    db_name: str,
    d_start: float,
    d_end: float,
) -> Optional[Dict[str, Any]]:
    db_path = data_dir / db_name
    if not db_path.exists():
        return None
    env = _read_safe_env_dict(data_dir.parent / env_name)
    rep = query_bot_snapshot(db_path, d_start, d_end)
    if not rep:
        return None

    try:
        rows = _ro_sqlite_query(
            db_path,
            "SELECT * FROM paper_trades WHERE exec_ts >= COALESCE((SELECT MAX(created_at_ts) FROM capital_transactions "
            "WHERE idempotency_key LIKE 'equity-reset-%' OR idempotency_key LIKE 'init-fresh-%'), 0) "
            "ORDER BY exec_ts ASC",
        )
    except Exception:
        rows = []
    settled = [r for r in rows if r.get("status") == "SETTLED" and r.get("pnl_usd") is not None]
    day_settled = [r for r in settled if d_start <= float(r["exec_ts"] or 0) < d_end]

    def _agg(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        wins = [float(x["pnl_usd"]) for x in items if float(x["pnl_usd"]) > 0]
        losses = [float(x["pnl_usd"]) for x in items if float(x["pnl_usd"]) < 0]
        early = [x for x in items if x.get("winner") == "EXIT_EARLY"]
        early_pnl = sum(float(x["pnl_usd"]) for x in early)
        gross_w = sum(wins)
        gross_l = abs(sum(losses))
        avg_w = (gross_w / len(wins)) if wins else 0.0
        avg_l = (gross_l / len(losses)) if losses else 0.0
        pf = (gross_w / gross_l) if gross_l > 1e-9 else (99.0 if gross_w > 0 else 0.0)
        be_wr = (avg_l / (avg_w + avg_l) * 100.0) if (avg_w + avg_l) > 1e-9 else 0.0
        fees = sum(float(x.get("fee_usd") or 0.0) for x in items)
        return {
            "n": len(items),
            "w": len(wins),
            "l": len(losses),
            "wr": (len(wins) / len(items) * 100.0) if items else 0.0,
            "pnl": sum(float(x["pnl_usd"]) for x in items),
            "avg_w": avg_w,
            "avg_l": avg_l,
            "pf": pf,
            "be_wr": be_wr,
            "fees": fees,
            "early_n": len(early),
            "early_pnl": early_pnl,
        }

    streak_n = 0
    streak_dir = ""
    for r in reversed(settled):
        won = float(r["pnl_usd"]) > 0
        cur_d = "W" if won else "L"
        if not streak_dir:
            streak_dir = cur_d
            streak_n = 1
        elif streak_dir == cur_d:
            streak_n += 1
        else:
            break

    paused = False
    if slot_key == "live":
        ctrl_f = data_dir / "live_control_state.json"
        if ctrl_f.exists():
            try:
                paused = bool(json.loads(ctrl_f.read_text(encoding="utf-8")).get("paused", False))
            except Exception:
                paused = False

    seed_usd = float(env.get("STARTING_EQUITY_USD") or 10.0)
    try:
        anc_rows = _ro_sqlite_query(
            db_path,
            "SELECT idempotency_key, total_after_cents FROM capital_transactions "
            "WHERE idempotency_key LIKE 'equity-reset-anchor-%' ORDER BY created_at_ts DESC LIMIT 1",
        )
        if anc_rows:
            suf = str(anc_rows[0].get("idempotency_key") or "").rsplit("-", 1)[-1]
            seed_usd = round(int(suf) / 100.0, 2) if suf.isdigit() else round(float(anc_rows[0]["total_after_cents"]) / 100.0, 2)
    except Exception:
        pass
    eq_usd = float(rep["equity_usd"])
    acct_roi = ((eq_usd - seed_usd) / seed_usd * 100.0) if seed_usd > 0 else 0.0
    variant = env.get("STRATEGY_VARIANT") or {"live": "LIVE", "paper": "Paper", "paper1": "Paper1", "paper2": "Paper2"}[slot_key]
    slot_title = {"live": "Live", "paper": "Paper", "paper1": "Paper1", "paper2": "Paper2"}[slot_key]

    return {
        "slot": slot_key,
        "slot_title": slot_title,
        "variant": variant,
        "env": env,
        "rep": rep,
        "equity_usd": eq_usd,
        "active_usd": float(rep.get("active_usd", eq_usd)),
        "vault_usd": float(rep.get("vault_usd", 0.0)),
        "vault_next_ms": float(rep.get("vault_next_ms", 0.0)),
        "seed_usd": seed_usd,
        "acct_roi": acct_roi,
        "paused": paused,
        "day": _agg(day_settled),
        "cum": _agg(settled),
        "day_dd": float(rep["day"]["dd"]),
        "cum_dd": float(rep["cum"]["dd"]),
        "streak": f"{streak_n}{streak_dir}" if streak_n else "--",
        "recent": list(reversed(rows[-8:])),
    }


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
        if cmd in ("/trades", "/recent"):
            target = args[0].lower() if args else "all"
            return self.cmd_trades(target, now_ts=now_ts)
        if cmd in ("/streak", "/health", "/expectancy"):
            return self.cmd_streak(now_ts=now_ts)
        if cmd in ("/config", "/models", "/fleet"):
            return self.cmd_config(now_ts=now_ts)
        if cmd in ("/audit", "/research"):
            return self.cmd_audit(now_ts=now_ts)
        if cmd in ("/withdrawals", "/withdraw"):
            return self.cmd_withdrawals(now_ts=now_ts)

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
            "<blockquote><b>Performance &amp; Trades</b>\n"
            "<code>/pnl</code>         · Clean Live + Paper equity, W/L, PF &amp; DD\n"
            "<code>/withdrawals</code> · BSC USDT auto-withdrawals &amp; W35 accrued skim\n"
            "<code>/trades</code>      · Last fills &amp; early exits (<code>live|paper|paper1|paper2</code>)\n"
            "<code>/streak</code>    · Streaks, AvgWin/Loss, Break-Even WR &amp; PF\n"
            "<code>/losses</code>    · Today losing trades, exit price &amp; slippage\n"
            "<code>/compare</code>   · Rule ablation &amp; compounding replay today</blockquote>",
            "",
            "<blockquote><b>Strategy &amp; Infrastructure</b>\n"
            "<code>/config</code>    · Active model, band, rules, exit &amp; caps\n"
            "<code>/audit</code>     · 14-day Kaggle certification vs live fleet\n"
            "<code>/status</code>    · PM2 fleet, feeds, EC2 disk &amp; S3 health\n"
            "<code>/recorder</code>  · 24/7 capture, Strike K, Spot &amp; queues\n"
            "<code>/s3</code>        · Multi-day S3 cloud archive &amp; DB ledger\n"
            "<code>/sync_now</code>  · Run immediate S3 upload &amp; MD5 verify\n"
            "<code>/logs</code>      · Tail last 15 lines (<code>live|paper|paper1|paper2|recorder|s3</code>)</blockquote>",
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
        _, d_start, d_end = _today_ist_bounds(now_ts)
        live_cells = _compute_live_cells_summary(self.data_dir / "live_ledger.db", d_start, d_end)
        cells_block = ""
        if live_cells:
            c_rows = []
            for lc in live_cells:
                st_s = "PAUSED" if lc["paused"] else ("1L STOP" if lc["stopped_today"] else "ACTIVE")
                short_name = _short_cell_name(lc["cell_id"])
                c_rows.append(
                    f"{short_name:<10}  ${lc['total_usd']:>5.2f}  Act ${lc['active_usd']:>4.2f}  Vlt ${lc['protected_usd']:>4.2f}  {st_s}"
                )
            cells_block = (
                "\n\n<blockquote><b>Live Cells</b>\n<pre>"
                + html.escape("\n".join(c_rows))
                + "</pre></blockquote>"
            )
        lines.extend([
            "",
            "<blockquote><b>Infrastructure &amp; Feeds</b>\n"
            f"{feed_dot} Feeds      <code>{html.escape(str(feed_txt))}</code>\n"
            f"{s3_dot} S3 Backup  <code>{html.escape(s3_st)}</code> · <code>{(s3 or {}).get('days_recorded', 0)}d</code> · <code>{(s3 or {}).get('verified_total_count', 0)} files</code>\n"
            f"Disk Free   <code>{free_gb:.2f} / {total_gb:.1f} GB</code>\n"
            f"Memory Free {ram_str}</blockquote>" + cells_block,
        ])
        return "\n".join(lines)

    def cmd_pnl(self, now_ts: Optional[float] = None) -> str:
        day_str, d_start, d_end = _today_ist_bounds(now_ts)
        d_num = max(1, (datetime.date.fromisoformat(day_str) - datetime.date.fromisoformat(self.start_ist_date)).days + 1)

        bots: List[Dict[str, Any]] = []
        for slot_key, env_name, db_name in _BOT_SLOTS:
            st = _compute_rich_bot_stats(self.data_dir, slot_key, env_name, db_name, d_start, d_end)
            if st:
                bots.append(st)

        live_bot = next((b for b in bots if b["slot"] == "live"), None)
        paper_bots = [b for b in bots if b["slot"] != "live"]

        lines = [
            f"<b>Alphora Quant</b> · <i>Day {d_num} Performance</i>",
            f"<code>{day_str} · 00:00 IST → Now · {_now_ist_str(now_ts)}</code>",
            "",
        ]

        live_cells = _compute_live_cells_summary(self.data_dir / "live_ledger.db", d_start, d_end)
        if live_cells:
            # Only suppress standalone Paper/Paper1 rows when using legacy shared 3-cell DB viewers
            is_shared_three_cell = any(c["cell_id"] == "bot4_ratchet20" for c in live_cells)
            if is_shared_three_cell:
                paper_bots = [b for b in paper_bots if b["slot"] not in ("paper", "paper1")]
            tot_cells_eq = sum(c["total_usd"] for c in live_cells)
            tot_cells_seed = sum(c["seed_usd"] for c in live_cells)
            tot_cells_roi = ((tot_cells_eq - tot_cells_seed) / tot_cells_seed * 100.0) if tot_cells_seed > 0 else 0.0
            live_env = _read_safe_env_dict(self.data_dir.parent / ".env")
            live_cap_usd = float(live_env.get("MICRO_STAKE_CAP_USD") or 50.0)
            ctbl = [
                "Cell        Total   Act    Vault  Today   Out    ROI",
                "───────────────────────────────────────────────────────",
            ]
            c_sub: List[str] = []
            for c in live_cells:
                sname = _short_cell_name(c["cell_id"])
                dp_s = f"{'+' if c['day_pnl'] >= 0 else '-'}${abs(c['day_pnl']):.2f}"
                out_s = f"${c['withdrawn_usd']:.2f}"
                ctbl.append(
                    f"{sname:<10}  ${c['total_usd']:<5.2f}  ${c['active_usd']:<4.2f}  ${c['protected_usd']:<5.2f}  {dp_s:<6}  {out_s:<5}  {c['roi_pct']:+5.1f}%"
                )
                st_flag = "⏸ PAUSED" if c["paused"] else ("🛑 1L STOP" if c["stopped_today"] else "🟢 ACTIVE")
                pend_s = f" · Pend <code>${c['pending_withdraw_usd']:.2f}</code>" if c["pending_withdraw_usd"] > 0 else ""
                c_sub.append(
                    f"{st_flag} <b>{sname}</b> · Seed <code>${c['seed_usd']:.2f}</code> · "
                    f"<code>{c['cum_w']}W/{c['cum_l']}L</code> · C#<code>{c['cycle_num']}</code>{pend_s}"
                )
            header_lbl = (
                f"Live 3-Cell Portfolio (${tot_cells_eq:.2f} · {tot_cells_roi:+.1f}%)"
                if len(live_cells) > 1
                else f"Live Bot 6 · M39+DeepBook Hold (${tot_cells_eq:.2f} · {tot_cells_roi:+.1f}% · Cap ${live_cap_usd:.0f})"
            )
            lines.extend([
                f"<blockquote><b>{header_lbl}</b>\n"
                f"<pre>{html.escape(chr(10).join(ctbl))}</pre>\n"
                + "\n".join(c_sub)
                + "</blockquote>",
                "",
            ])
        elif live_bot:
            ld = live_bot["day"]
            lc = live_bot["cum"]
            env = live_bot["env"]
            op_dot = "⏸" if live_bot["paused"] else "🟢"
            op_s = "PAUSED" if live_bot["paused"] else "WORKING"
            wl_s = f"{ld['w']}/{ld['l']} ({ld['wr']:.0f}%)" if ld["n"] else "0/0 (--)"
            dp_s = f"{'+' if ld['pnl'] >= 0 else '-'}${abs(ld['pnl']):.2f}"
            cap_usd = float(env.get("MICRO_STAKE_CAP_USD") or 15.0)
            sz_s = _short_sizing_tag(env.get("SIZING_MODE", "regime_kelly"), env.get("RISK_OVERLAY", "c08_equity_ema"))
            ex_s = _short_exit_tag(env)
            pf_s = f"{lc['pf']:.2f}" if lc["pf"] < 99 else "∞"
            ltbl = [
                "Model            Eq($)    Today W/L    Day      Seed ROI",
                "─────────────────────────────────────────────────────────",
                f"{live_bot['variant']:<15}  ${live_bot['equity_usd']:<6.2f}  {wl_s:<11}  {dp_s:<7}  {live_bot['acct_roi']:+6.1f}%",
            ]
            vault_line = (
                f"Vault <code>${live_bot['vault_usd']:.2f}</code> · Next Sweep <code>${live_bot['vault_next_ms']:.2f}</code> · "
                if env.get("SIZING_MODE", "").lower() == "vault_10"
                else ""
            )
            lines.extend([
                f"<blockquote>{op_dot} <b>Live · {html.escape(live_bot['variant'])} ({op_s})</b>\n"
                f"<pre>{html.escape(chr(10).join(ltbl))}</pre>\n"
                f"<code>Sizing  {sz_s} · Cap ${cap_usd:.0f} · Exit {ex_s}</code>\n"
                f"<code>Stats   {lc['w']}W/{lc['l']}L ({lc['wr']:.1f}%) · PF {pf_s} · DD ${live_bot['cum_dd']:.2f} · Fees ${lc['fees']:.2f}</code>\n"
                f"{vault_line}<code>Streak  {live_bot['streak']} · EarlyExits {lc['early_n']} ({'+' if lc['early_pnl']>=0 else '-'}${abs(lc['early_pnl']):.2f})</code></blockquote>",
                "",
            ])

        if paper_bots:
            ptbl = [
                "Slot    Model             Eq($)    Today W/L   Day     Seed ROI",
                "───────────────────────────────────────────────────────────────",
            ]
            p_details: List[str] = []
            for b in paper_bots:
                d = b["day"]
                c = b["cum"]
                wl_s = f"{d['w']}/{d['l']} ({d['wr']:.0f}%)" if d["n"] else "0/0 (--)"
                dp_s = f"{'+' if d['pnl'] >= 0 else '-'}${abs(d['pnl']):.2f}"
                ptbl.append(
                    f"{b['slot_title']:<6}  {b['variant']:<16}  ${b['equity_usd']:<6.2f}  {wl_s:<10}  {dp_s:<7}  {b['acct_roi']:+6.1f}%"
                )
                pf_s = f"{c['pf']:.2f}" if c["pf"] < 99 else "∞"
                sz_s = _short_sizing_tag(b["env"].get("SIZING_MODE", "regime_kelly"), b["env"].get("RISK_OVERLAY", "none"))
                ex_s = _short_exit_tag(b["env"])
                p_details.append(
                    f"<b>{b['slot_title']}</b> (<code>{html.escape(b['variant'])}</code>) · <code>{sz_s}</code> · <code>{ex_s}</code>\n"
                    f"<code>  PF {pf_s} · DD ${b['cum_dd']:.2f} · AvgW +${c['avg_w']:.2f} / AvgL -${c['avg_l']:.2f} · Exits {c['early_n']} · {b['streak']}</code>"
                )

            p_seeds = {round(float(b["seed_usd"]), 0) for b in paper_bots}
            p_hdr = "Paper Lab ($20 Bot 6)" if p_seeds == {20.0} else "Paper Lab ($10 Seed)"
            lines.append(f"<blockquote><b>{p_hdr}</b>\n<pre>" + html.escape("\n".join(ptbl)) + "</pre></blockquote>")
            lines.extend(p_details)
        elif not live_bot:
            lines.append("<i>No settled trade databases found yet.</i>")

        return "\n".join(lines)

    def cmd_trades(self, target: str = "all", now_ts: Optional[float] = None) -> str:
        day_str, d_start, d_end = _today_ist_bounds(now_ts)
        alias_map = {
            "live": "live", "m39": "live", "r66": "live", "deepbook": "live", "m05": "live",
            "paper": "paper", "m49": "paper", "b0": "paper",
            "paper1": "paper1", "m38": "paper1", "m10": "paper1", "b9": "paper1",
            "paper2": "paper2", "r62": "paper2", "m08": "paper2", "b11": "paper2",
        }
        sel = alias_map.get(target.strip().lower(), "all")
        slots = [s for s in _BOT_SLOTS if sel == "all" or s[0] == sel]
        limit_per = 8 if sel != "all" else 3

        lines = [
            f"<b>Alphora Quant</b> · <i>Recent Trades ({sel.upper()})</i>",
            f"<code>{_now_ist_str(now_ts)}</code>",
            "",
        ]
        found_any = False
        for slot_key, env_name, db_name in slots:
            st = _compute_rich_bot_stats(self.data_dir, slot_key, env_name, db_name, d_start, d_end)
            if not st or not st["recent"]:
                continue
            found_any = True
            rows_txt = []
            for r in st["recent"][:limit_per]:
                ts = float(r.get("exec_ts") or 0.0)
                t_ist = datetime.datetime.fromtimestamp(ts, tz=IST).strftime("%H:%M") if ts else "--:--"
                side = str(r.get("side") or "?")[:4]
                px = float(r.get("avg_price") or 0.0)
                stk = float(r.get("stake_usd") or 0.0)
                if r.get("status") != "SETTLED":
                    res_s = "OPEN"
                else:
                    pnl = float(r.get("pnl_usd") or 0.0)
                    tag = "EXT" if r.get("winner") == "EXIT_EARLY" else "HLD"
                    res_s = f"{'+' if pnl>=0 else '-'}${abs(pnl):.2f} {tag}"
                rows_txt.append(f"{t_ist}  {side:<4} ${stk:>4.2f} @{px:.2f}  {res_s}")
            lines.append(
                f"<blockquote><b>{st['slot_title']} · {html.escape(st['variant'])}</b>\n"
                f"<pre>{html.escape(chr(10).join(rows_txt))}</pre></blockquote>"
            )
        if not found_any:
            lines.append("<blockquote><i>No recorded trades since latest reset.</i></blockquote>")
        return "\n".join(lines)

    def cmd_withdrawals(self, now_ts: Optional[float] = None) -> str:
        _, d_start, d_end = _today_ist_bounds(now_ts)
        db_path = self.data_dir / "live_ledger.db"
        cells = _compute_live_cells_summary(db_path, d_start, d_end)
        try:
            wds = _ro_sqlite_query(
                db_path, "SELECT * FROM live_withdrawals ORDER BY created_at_ts DESC LIMIT 10"
            )
        except Exception:
            wds = []

        lines = [
            "<b>Alphora Quant</b> · <i>Auto-Withdrawals (BSC USDT)</i>",
            f"<code>{_now_ist_str(now_ts)}</code>",
            "",
        ]
        if cells:
            live_env = _read_safe_env_dict(self.data_dir.parent / ".env")
            floor_usd = float(live_env.get("AUTO_WITHDRAW_CELL_FLOOR_USD") or 20.0)
            c_rows = []
            for c in cells:
                sname = _short_cell_name(c["cell_id"])
                c_rows.append(
                    f"{sname:<10}  Out ${c['withdrawn_usd']:>5.2f}  Pending ${c['pending_withdraw_usd']:>4.2f}  Eq ${c['total_usd']:>5.2f}"
                )
            lines.append(
                f"<blockquote><b>Cell Skim Balances (W35 · ${floor_usd:.0f} Floor)</b>\n<pre>"
                + html.escape("\n".join(c_rows))
                + "</pre></blockquote>"
            )
            lines.append("")

        if wds:
            w_rows = []
            for w in wds:
                amt = int(w["total_cents"]) / 100.0
                est = float(w.get("est_output_usd") or 0.0)
                st = str(w.get("status") or "?")[:9]
                w_rows.append(f"{w['ist_day']}  ${amt:>5.2f} -> ${est:>5.2f}  {st}")
            lines.append("<blockquote><b>Recent Payouts (Chain 56 USDT)</b>\n<pre>" + html.escape("\n".join(w_rows)) + "</pre></blockquote>")
        else:
            lines.append("<blockquote><i>No auto-withdrawals triggered yet (accrues at 00:00 IST, Bridge min $2.00).</i></blockquote>")
        return "\n".join(lines)

    def cmd_streak(self, now_ts: Optional[float] = None) -> str:
        _, d_start, d_end = _today_ist_bounds(now_ts)
        tbl = [
            "Slot    Strk  WR%    BE%    AvgW   AvgL    PF   Win/Loss",
            "─────────────────────────────────────────────────────────",
        ]
        for slot_key, env_name, db_name in _BOT_SLOTS:
            st = _compute_rich_bot_stats(self.data_dir, slot_key, env_name, db_name, d_start, d_end)
            if not st:
                continue
            c = st["cum"]
            pf_s = f"{c['pf']:.2f}" if c["pf"] < 99 else "∞"
            ratio = (c["avg_l"] / c["avg_w"]) if c["avg_w"] > 1e-9 and c["avg_l"] > 0 else 0.0
            ratio_s = f"{ratio:.1f}:1" if ratio > 0 else "--"
            tbl.append(
                f"{st['slot_title']:<6}  {st['streak']:<4}  {c['wr']:4.1f}%  {c['be_wr']:4.1f}%  "
                f"+${c['avg_w']:<4.2f} -${c['avg_l']:<5.2f}  {pf_s:<4} {ratio_s}"
            )
        return "\n".join([
            "<b>Alphora Quant</b> · <i>Expectancy &amp; Streak Health</i>",
            f"<code>{_now_ist_str(now_ts)}</code>",
            "",
            "<pre>" + html.escape("\n".join(tbl)) + "</pre>",
            "",
            "<code>BE% = Break-even Win Rate needed at realized AvgWin/AvgLoss</code>",
        ])

    def cmd_config(self, now_ts: Optional[float] = None) -> str:
        _, d_start, d_end = _today_ist_bounds(now_ts)
        blocks = [
            "<b>Alphora Quant</b> · <i>Active Fleet Configs</i>",
            f"<code>{_now_ist_str(now_ts)}</code>",
            "",
        ]
        for slot_key, env_name, db_name in _BOT_SLOTS:
            env = _read_safe_env_dict(self.data_dir.parent / env_name)
            if not env:
                continue
            title = {"live": "Live", "paper": "Paper", "paper1": "Paper1", "paper2": "Paper2"}[slot_key]
            var = env.get("STRATEGY_VARIANT", title)
            w0 = int(float(env.get("ENTRY_START_SEC", 220)))
            w1 = int(float(env.get("ENTRY_END_SEC", 285)))
            b0 = float(env.get("PRICE_MIN", 0.87))
            b1 = float(env.get("PRICE_MAX", 0.95))
            edge = float(env.get("MIN_EDGE", 0.025)) * 100.0
            zmin = float(env.get("Z_MIN", 1.3))
            cap = float(env.get("MICRO_STAKE_CAP_USD") or env.get("VAULT_MAX_STAKE_USD") or 25.0)
            rules = []
            pred_mode = (env.get("EDGE_PREDICTOR_MODE") or "brownian").lower()
            if pred_mode == "m49_dual_band":
                rules.append("M49 DualBand")
            elif pred_mode == "m38_strict_consensus":
                rules.append("M38 Kalman")
            if env.get("REQUIRE_TWAP_LEAD", "").lower() in ("true", "1"):
                rules.append("R07")
            if env.get("REQUIRE_OFI_ALIGN", "").lower() in ("true", "1"):
                rules.append("R31")
            if env.get("ENABLE_R48_CONF_TIER", "").lower() in ("true", "1"):
                rules.append("R48")
            if env.get("ENABLE_R50_WR_THROTTLE", "").lower() in ("true", "1"):
                rules.append("R50")
            min_er = float(env.get("MIN_ER_120S") or 0.0)
            if env.get("R55_ADAPTIVE_ER", "").lower() in ("true", "1"):
                rules.append("R55 ER")
            elif min_er > 0.0:
                rules.append(f"ER≥{min_er:.2f}")
            min_vr = float(env.get("MIN_VR_Q4") or 0.0)
            if min_vr > 0.0:
                rules.append(f"R56 VR≥{min_vr:.2f}")
            if env.get("ENABLE_R66_DEEP_BOOK", "").lower() in ("true", "1"):
                rules.append("R66 DeepBook")
            if env.get("ENABLE_R65_BASIS_BLOCK", "").lower() in ("true", "1"):
                rules.append("R65 Basis")
            exit_tag = _short_exit_tag(env)
            if env.get("R62_TWAP_GUARD", "").lower() in ("true", "1") and exit_tag != "Hold":
                exit_tag = f"R62+{exit_tag}"
            rules.append(exit_tag)
            sz_s = "Bot6 33/67 +40% (1L)" if env.get("STRATEGY_VARIANT", "").startswith(("M39", "M49", "M38")) else _short_sizing_tag(env.get("SIZING_MODE", "fixed"), env.get("RISK_OVERLAY", "none"))
            blocks.append(
                f"<blockquote><b>{title} · {html.escape(var)}</b>\n"
                f"<code>Win {w0}-{w1}s · Band {b0:.3f}-{b1:.3f} · Edge≥{edge:.1f}% · Z≥{zmin:.1f}</code>\n"
                f"<code>Rules  {', '.join(rules)}</code>\n"
                f"<code>Size   {sz_s} · Cap ${cap:.2f}</code></blockquote>"
            )
        return "\n".join(blocks)

    def cmd_audit(self, now_ts: Optional[float] = None) -> str:
        _, d_start, d_end = _today_ist_bounds(now_ts)
        bench = [
            ("live",   "M39+Deep", "98.01%", "100% OOS", "$182.25", "21G:4R"),
            ("paper",  "M49+VR",   "96.97%", "96.4% OOS", "$51.22",  "23G:3R"),
            ("paper1", "M38+Bas",  "95.90%", "94.2% OOS", "$122.65", "20G:5R"),
            ("paper2", "M39+R62",  "97.29%", "98.3% OOS", "$138.47", "19G:7R"),
        ]
        tbl = [
            "Slot    Model     Full WR  OOS WR     B6 W35   Days    Live Eq",
            "───────────────────────────────────────────────────────────────",
        ]
        for slot, mdl, fwr, owr, b6w, gr in bench:
            env_n = ".env" if slot == "live" else f".env.{slot}"
            db_n = f"{slot}_ledger.db"
            st = _compute_rich_bot_stats(self.data_dir, slot, env_n, db_n, d_start, d_end)
            eq_s = f"${st['equity_usd']:.2f}" if st else "--"
            tbl.append(f"{slot:<6}  {mdl:<8}  {fwr:<7}  {owr:<9}  {b6w:<7}  {gr:<6}  {eq_s}")
        return "\n".join([
            "<b>Alphora Quant</b> · <i>25-Day NB10 Ultra-WR Audit (7,067w)</i>",
            f"<code>ALL 4 DEPLOYED AT 0.00% MC RUIN · {_now_ist_str(now_ts)}</code>",
            "",
            "<pre>" + html.escape("\n".join(tbl)) + "</pre>",
            "",
            "<code>NB10 Milestones (Live Bot6 $50 Cap): $30 ~3d · $50 ~9d · $100 ~19d · $150 ~25d</code>",
        ])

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
            lines.append("<blockquote>🟢 <b>Zero Losses Today</b>\nAll 4 live &amp; paper bots are undefeated since 00:00 IST.</blockquote>")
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
