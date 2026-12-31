"""
Multi-Cell Live Capital Coordinator (`live_cells.py`).

Splits one live Polymarket wallet cleanly across isolated accounting Cells
(e.g., `$10.00` Bot 6 `33/67` Ratchet + `$10.00` Bot 4 `20/80` Ratchet + `$1.16` Initial M08 Baseline)
inside `data/live_ledger.db` (SQLite WAL), enabling:
- Independent per-cell `Active / Protected Vault` pools, `+40%` (1.40x) Ratchet Sweeps,
  and persistent `1L_MidStop` (`00:00 IST`) daily locks surviving restarts.
- Exact pro-rata atomic CLOB order merging & settlement/early-exit distribution down to the penny.
- Independent per-cell `paused` toggles & scoped dashboard views (`/`, `/paper/`, `/paper1/`).
"""
from __future__ import annotations

import datetime
import json
import logging
import math
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from polybot.tz import IST_TZ, ist_today_str

log = logging.getLogger("polybot.capital.live_cells")


@dataclass(frozen=True)
class LiveCellSpec:
    """Configuration template for one real-money Live Cell."""

    cell_id: str
    label: str
    mode: str  # "ratchet" | "kelly_c11"
    alloc_usd: float  # >0 fixed starting allocation; <=0 takes remaining wallet equity
    active_pct: float
    target_mult: float = 1.40
    roll_fraction: float = 0.985
    max_daily_losses: int = 1
    cap_usd: float = 25.00
    min_er_120s: float = 0.20
    min_bet_usd: float = 1.00


DEFAULT_THREE_LIVE_CELLS: Tuple[LiveCellSpec, ...] = (
    LiveCellSpec(
        cell_id="bot6_ratchet33",
        label="Bot 6 · 33/67 4w Ratchet",
        mode="ratchet",
        alloc_usd=10.00,
        active_pct=1.0 / 3.0,
        target_mult=1.40,
        roll_fraction=0.985,
        max_daily_losses=1,
        cap_usd=25.00,
        min_er_120s=0.20,
    ),
    LiveCellSpec(
        cell_id="bot4_ratchet20",
        label="Bot 4 · 20/80 4w Ratchet",
        mode="ratchet",
        alloc_usd=10.00,
        active_pct=0.20,
        target_mult=1.40,
        roll_fraction=0.985,
        max_daily_losses=1,
        cap_usd=25.00,
        min_er_120s=0.20,
    ),
    LiveCellSpec(
        cell_id="baseline_m08",
        label="Initial Live · M08 C11+C08 ($1+)",
        mode="kelly_c11",
        alloc_usd=0.0,  # Remainder above $20.00 ($1.16)
        active_pct=0.105,
        target_mult=0.0,
        roll_fraction=1.0,
        max_daily_losses=0,
        cap_usd=25.00,
        min_er_120s=0.20,
    ),
)

PAPER2_BOT6_20_CELLS: Tuple[LiveCellSpec, ...] = (
    LiveCellSpec(
        cell_id="paper2_bot6_20",
        label="Bot 6 · M39 R55+VR ($20 Shadow)",
        mode="ratchet",
        alloc_usd=20.00,
        active_pct=1.0 / 3.0,
        target_mult=1.40,
        roll_fraction=0.985,
        max_daily_losses=1,
        cap_usd=25.00,
        min_er_120s=0.0,
    ),
)

LIVE_BOT6_20_CELLS: Tuple[LiveCellSpec, ...] = (
    LiveCellSpec(
        cell_id="live_bot6_20",
        label="Bot 6 · M39 R55+VR+DeepBook ($20 Live)",
        mode="ratchet",
        alloc_usd=20.00,
        active_pct=1.0 / 3.0,
        target_mult=1.40,
        roll_fraction=0.985,
        max_daily_losses=1,
        cap_usd=50.00,
        min_er_120s=0.0,
    ),
)

PAPER_BOT6_20_CELLS: Tuple[LiveCellSpec, ...] = (
    LiveCellSpec(
        cell_id="paper_bot6_20",
        label="Bot 6 · M49 DualBand+R55+VR ($20 Paper)",
        mode="ratchet",
        alloc_usd=20.00,
        active_pct=1.0 / 3.0,
        target_mult=1.40,
        roll_fraction=0.985,
        max_daily_losses=1,
        cap_usd=50.00,
        min_er_120s=0.0,
    ),
)

PAPER1_BOT6_20_CELLS: Tuple[LiveCellSpec, ...] = (
    LiveCellSpec(
        cell_id="paper1_bot6_20",
        label="Bot 6 · M38 R55+VR+Basis ($20 Paper 1)",
        mode="ratchet",
        alloc_usd=20.00,
        active_pct=1.0 / 3.0,
        target_mult=1.40,
        roll_fraction=0.985,
        max_daily_losses=1,
        cap_usd=50.00,
        min_er_120s=0.0,
    ),
)


def resolve_cell_specs_for_profile(profile: str = "") -> Tuple[LiveCellSpec, ...]:
    """Return configured cell template list for Live or Paper shadow profiles."""
    key = str(profile or "").strip().lower()
    if key == "paper2_bot6_20":
        return PAPER2_BOT6_20_CELLS
    if key == "live_bot6_20":
        return LIVE_BOT6_20_CELLS
    if key == "paper_bot6_20":
        return PAPER_BOT6_20_CELLS
    if key == "paper1_bot6_20":
        return PAPER1_BOT6_20_CELLS
    return DEFAULT_THREE_LIVE_CELLS


def _split_pro_rata_cents(total_cents: int, weights: Sequence[Tuple[str, int]]) -> Dict[str, int]:
    """Deterministically distribute `total_cents` across `(cell_id, stake_cents)` summing exactly."""
    if not weights:
        return {}
    tot_w = sum(max(0, int(w)) for _, w in weights)
    if tot_w <= 0:
        out = {cid: 0 for cid, _ in weights}
        out[weights[0][0]] = int(total_cents)
        return out

    sign = -1 if total_cents < 0 else 1
    abs_tot = abs(int(total_cents))
    exact = [(cid, (abs_tot * max(0, int(w))) / tot_w, max(0, int(w))) for cid, w in weights]
    floors = {cid: int(math.floor(val)) for cid, val, _ in exact}
    rem = abs_tot - sum(floors.values())
    ranked = sorted(exact, key=lambda x: (x[1] - floors[x[0]], x[2], x[0]), reverse=True)
    for i in range(rem):
        floors[ranked[i % len(ranked)][0]] += 1
    return {cid: sign * val for cid, val in floors.items()}


def _compute_ratchet_split_cents(total_cents: int, active_pct: float, cap_cents: int, min_bet_cents: int) -> Tuple[int, int]:
    total = max(0, int(total_cents))
    if total < min_bet_cents:
        return total, 0
    desired = int(round(total * float(active_pct)))
    active = min(int(cap_cents), desired)
    if active < min_bet_cents:
        active = min(total, min_bet_cents)
    active = min(total, active)
    return active, max(0, total - active)


class LiveCellCoordinator:
    """Persistent WAL SQLite coordinator & multi-cell accounting engine."""

    def __init__(
        self,
        db_path: Path | str = Path("data/live_ledger.db"),
        specs: Sequence[LiveCellSpec] = DEFAULT_THREE_LIVE_CELLS,
        read_only_viewer: bool = False,
    ):
        self.db_path = Path(db_path)
        self.specs = tuple(specs)
        self.spec_by_id: Dict[str, LiveCellSpec] = {s.cell_id: s for s in self.specs}
        self.read_only_viewer = bool(read_only_viewer)
        if not self.read_only_viewer:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS live_cells (
                    cell_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    seed_cents INTEGER NOT NULL,
                    total_cents INTEGER NOT NULL,
                    active_cents INTEGER NOT NULL,
                    protected_cents INTEGER NOT NULL,
                    cycle_start_active_cents INTEGER NOT NULL,
                    cycle_num INTEGER NOT NULL DEFAULT 1,
                    active_pct REAL NOT NULL,
                    target_mult REAL NOT NULL DEFAULT 1.40,
                    roll_fraction REAL NOT NULL DEFAULT 0.985,
                    max_daily_losses INTEGER NOT NULL DEFAULT 1,
                    cap_cents INTEGER NOT NULL DEFAULT 2500,
                    min_er_120s REAL NOT NULL DEFAULT 0.20,
                    min_bet_cents INTEGER NOT NULL DEFAULT 100,
                    daily_day_ist TEXT NOT NULL DEFAULT '',
                    daily_losses INTEGER NOT NULL DEFAULT 0,
                    stopped_today INTEGER NOT NULL DEFAULT 0,
                    paused INTEGER NOT NULL DEFAULT 1,
                    ema_equity_cents INTEGER NOT NULL DEFAULT 0,
                    trade_count_ema INTEGER NOT NULL DEFAULT 0,
                    pending_withdraw_cents INTEGER NOT NULL DEFAULT 0,
                    withdrawn_cents INTEGER NOT NULL DEFAULT 0,
                    withdraw_enabled INTEGER NOT NULL DEFAULT 0,
                    created_at_ts REAL NOT NULL,
                    updated_at_ts REAL NOT NULL
                )
            """)
            # Idempotent schema migrations for pre-existing live_ledger.db files
            existing_cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(live_cells)").fetchall()
            }
            if "pending_withdraw_cents" not in existing_cols:
                conn.execute("ALTER TABLE live_cells ADD COLUMN pending_withdraw_cents INTEGER NOT NULL DEFAULT 0")
            if "withdrawn_cents" not in existing_cols:
                conn.execute("ALTER TABLE live_cells ADD COLUMN withdrawn_cents INTEGER NOT NULL DEFAULT 0")
            if "withdraw_enabled" not in existing_cols:
                conn.execute("ALTER TABLE live_cells ADD COLUMN withdraw_enabled INTEGER NOT NULL DEFAULT 0")
                conn.execute("UPDATE live_cells SET withdraw_enabled = CASE WHEN mode = 'ratchet' THEN 1 ELSE 0 END")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS live_withdrawals (
                    withdrawal_id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    ist_day TEXT NOT NULL,
                    total_cents INTEGER NOT NULL,
                    cell_splits_json TEXT NOT NULL,
                    to_chain_id TEXT NOT NULL,
                    to_token_address TEXT NOT NULL,
                    to_address TEXT NOT NULL,
                    bridge_deposit_addr TEXT DEFAULT '',
                    relayer_tx_id TEXT DEFAULT '',
                    relayer_tx_hash TEXT DEFAULT '',
                    quote_impact_usd REAL DEFAULT 0.0,
                    est_output_usd REAL DEFAULT 0.0,
                    status TEXT NOT NULL,
                    error TEXT DEFAULT '',
                    created_at_ts REAL NOT NULL,
                    updated_at_ts REAL NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lc_wd_day ON live_withdrawals(ist_day, created_at_ts)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS live_cell_transactions (
                    tx_id TEXT PRIMARY KEY,
                    cell_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL,
                    active_before_cents INTEGER NOT NULL,
                    active_after_cents INTEGER NOT NULL,
                    protected_before_cents INTEGER NOT NULL,
                    protected_after_cents INTEGER NOT NULL,
                    total_after_cents INTEGER NOT NULL,
                    trade_order_id TEXT,
                    slug TEXT,
                    reason TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    created_at_ts REAL NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lc_tx_cell ON live_cell_transactions(cell_id, created_at_ts)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS live_cell_trade_allocations (
                    order_id TEXT NOT NULL,
                    cell_id TEXT NOT NULL,
                    slug TEXT NOT NULL,
                    side TEXT NOT NULL,
                    signal_type TEXT NOT NULL,
                    stake_cents INTEGER NOT NULL,
                    shares REAL NOT NULL,
                    avg_price REAL NOT NULL,
                    fee_cents INTEGER NOT NULL DEFAULT 0,
                    payout_cents INTEGER,
                    pnl_cents INTEGER,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    winner TEXT,
                    exec_ts REAL NOT NULL,
                    settled_at_ts REAL,
                    PRIMARY KEY (order_id, cell_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lcta_cell ON live_cell_trade_allocations(cell_id, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_lcta_slug ON live_cell_trade_allocations(slug, status)")
            conn.commit()

    def has_initialized_cells(self) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) FROM live_cells").fetchone()
            return bool(row and int(row[0]) > 0)

    def ensure_initialized(
        self,
        total_wallet_usd: float,
        default_paused: bool = True,
        reset_cells: bool = False,
        current_ts: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Initialize the configured Live Cells once (idempotent across restarts)."""
        now = float(current_ts) if current_ts is not None else time.time()
        today = ist_today_str(now)
        wallet_cents = max(0, int(round(float(total_wallet_usd) * 100.0)))

        with self._conn() as conn:
            if not reset_cells:
                cnt = int(conn.execute("SELECT COUNT(*) FROM live_cells").fetchone()[0])
                if cnt > 0:
                    return self.get_all_cells()
            else:
                conn.execute("DELETE FROM live_cells")
                conn.execute("DELETE FROM live_cell_transactions")
                conn.execute("DELETE FROM live_cell_trade_allocations")

            # Allocate fixed-seed cells first, then remainder cell (`alloc_usd <= 0`)
            rem_cents = wallet_cents
            allocs: Dict[str, int] = {}
            rem_cells = [s for s in self.specs if float(s.alloc_usd) <= 0.0]
            fixed_cells = [s for s in self.specs if float(s.alloc_usd) > 0.0]
            for s in fixed_cells:
                give = min(rem_cents, max(0, int(round(float(s.alloc_usd) * 100.0))))
                allocs[s.cell_id] = give
                rem_cents -= give
            for idx, s in enumerate(rem_cells):
                give = rem_cents if idx == len(rem_cells) - 1 else 0
                allocs[s.cell_id] = give
                rem_cents -= give

            for s in self.specs:
                seed_c = int(allocs.get(s.cell_id, 0))
                min_c = max(100, int(round(float(s.min_bet_usd) * 100.0)))
                cap_c = max(min_c, int(round(float(s.cap_usd) * 100.0)))
                if s.mode == "ratchet":
                    act_c, prot_c = _compute_ratchet_split_cents(seed_c, s.active_pct, cap_c, min_c)
                    cyc_start = act_c
                else:
                    act_c, prot_c = seed_c, 0
                    cyc_start = 0

                conn.execute("""
                    INSERT INTO live_cells (
                        cell_id, label, mode, seed_cents, total_cents, active_cents, protected_cents,
                        cycle_start_active_cents, cycle_num, active_pct, target_mult, roll_fraction,
                        max_daily_losses, cap_cents, min_er_120s, min_bet_cents,
                        daily_day_ist, daily_losses, stopped_today, paused,
                        ema_equity_cents, trade_count_ema,
                        pending_withdraw_cents, withdrawn_cents, withdraw_enabled,
                        created_at_ts, updated_at_ts
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, 0, 0, 0, ?, ?, ?)
                """, (
                    s.cell_id, s.label, s.mode, seed_c, seed_c, act_c, prot_c,
                    cyc_start, float(s.active_pct), float(s.target_mult), float(s.roll_fraction),
                    int(s.max_daily_losses), cap_c, float(s.min_er_120s), min_c,
                    today, 1 if default_paused else 0, seed_c,
                    1 if s.mode == "ratchet" else 0, now, now,
                ))
                conn.execute("""
                    INSERT INTO live_cell_transactions (
                        tx_id, cell_id, event_type, amount_cents, active_before_cents, active_after_cents,
                        protected_before_cents, protected_after_cents, total_after_cents,
                        trade_order_id, slug, reason, idempotency_key, created_at_ts
                    ) VALUES (?, ?, 'INITIAL_CAPITAL', ?, 0, ?, 0, ?, ?, NULL, NULL, ?, ?, ?)
                """, (
                    f"tx-lci-{s.cell_id}-{int(now * 1000)}",
                    s.cell_id, seed_c, act_c, prot_c, seed_c,
                    f"{s.label} initialized: Total=${seed_c / 100:.2f} (Active=${act_c / 100:.2f}, Vault=${prot_c / 100:.2f})",
                    f"lc-init-{s.cell_id}-{int(now * 1000) if reset_cells else 'initial'}",
                    now,
                ))
            conn.commit()
        return self.get_all_cells()

    def get_all_cells(self) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM live_cells ORDER BY rowid ASC").fetchall()
            return [dict(r) for r in rows]

    def get_cell(self, cell_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM live_cells WHERE cell_id = ?", (cell_id,)).fetchone()
            return dict(row) if row else None

    def any_cell_unpaused(self) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) FROM live_cells WHERE paused = 0").fetchone()
            return bool(row and int(row[0]) > 0)

    def set_cell_paused(self, cell_id: str, paused: bool, current_ts: Optional[float] = None) -> bool:
        now = float(current_ts) if current_ts is not None else time.time()
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE live_cells SET paused = ?, updated_at_ts = ? WHERE cell_id = ?",
                (1 if paused else 0, now, cell_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def set_all_paused(self, paused: bool, current_ts: Optional[float] = None) -> None:
        now = float(current_ts) if current_ts is not None else time.time()
        with self._conn() as conn:
            conn.execute(
                "UPDATE live_cells SET paused = ?, updated_at_ts = ?",
                (1 if paused else 0, now),
            )
            conn.commit()

    def check_ist_day_rollover(self, current_ts: Optional[float] = None) -> List[str]:
        """Reset `stopped_today` & `daily_losses` at `00:00 IST` and rebalance ratchet cells from Vault."""
        now = float(current_ts) if current_ts is not None else time.time()
        today = ist_today_str(now)
        rolled: List[str] = []
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM live_cells").fetchall()
            for r in rows:
                if r["daily_day_ist"] == today:
                    continue
                cid = str(r["cell_id"])
                tot_c = int(r["total_cents"])
                act_before = int(r["active_cents"])
                prot_before = int(r["protected_cents"])
                cyc_start = int(r["cycle_start_active_cents"])
                if r["mode"] == "ratchet":
                    new_act, new_prot = _compute_ratchet_split_cents(
                        tot_c, float(r["active_pct"]), int(r["cap_cents"]), int(r["min_bet_cents"])
                    )
                    cyc_start = new_act
                else:
                    new_act, new_prot = tot_c, 0

                conn.execute("""
                    UPDATE live_cells
                    SET daily_day_ist = ?, daily_losses = 0, stopped_today = 0,
                        active_cents = ?, protected_cents = ?, cycle_start_active_cents = ?,
                        updated_at_ts = ?
                    WHERE cell_id = ?
                """, (today, new_act, new_prot, cyc_start, now, cid))
                conn.execute("""
                    INSERT OR IGNORE INTO live_cell_transactions (
                        tx_id, cell_id, event_type, amount_cents, active_before_cents, active_after_cents,
                        protected_before_cents, protected_after_cents, total_after_cents,
                        trade_order_id, slug, reason, idempotency_key, created_at_ts
                    ) VALUES (?, ?, 'RESERVE_RELEASE_OPTION_B', 0, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
                """, (
                    f"tx-lcro-{cid}-{today}",
                    cid, act_before, new_act, prot_before, new_prot, tot_c,
                    f"00:00 IST rollover ({today}): daily lock cleared & rebalanced Active=${new_act / 100:.2f}, Vault=${new_prot / 100:.2f}",
                    f"lc-rollover-{cid}-{today}",
                    now,
                ))
                rolled.append(cid)
            conn.commit()
        return rolled

    def _compute_cell_stake_cents(
        self,
        cell: Dict[str, Any],
        er_120s: Optional[float],
        vol_ratio: float,
        model_prob: float,
        entry_price: float,
    ) -> int:
        if int(cell["paused"]) != 0 or int(cell["stopped_today"]) != 0:
            return 0
        min_er = float(cell["min_er_120s"] or 0.0)
        if min_er > 0.0 and er_120s is not None and math.isfinite(float(er_120s)) and float(er_120s) < min_er:
            return 0

        act_c = int(cell["active_cents"])
        tot_c = int(cell["total_cents"])
        seed_c = int(cell["seed_cents"])
        cap_c = int(cell["cap_cents"])
        min_bet_c = int(cell["min_bet_cents"])

        if act_c < min_bet_c or tot_c < min_bet_c:
            return 0

        if cell["mode"] == "ratchet":
            roll = float(cell["roll_fraction"] or 0.985)
            raw_c = int(math.floor(act_c * roll))
            if raw_c < min_bet_c and act_c >= min_bet_c:
                # Keep >= $1.00 when Active is just above $1.00 (leave <=1% Polymarket fee buffer)
                raw_c = min_bet_c if act_c >= (min_bet_c + 2) else 0
            return min(cap_c, act_c, raw_c) if raw_c >= min_bet_c else 0

        # Continuous C11 Regime-Filtered Kelly + C08 EMA (Initial M08 Baseline)
        act_usd = act_c / 100.0
        seed_usd = max(1.0, seed_c / 100.0)
        if act_c < seed_c:
            raw_c = min(act_c, min_bet_c)
            return raw_c if raw_c >= min_bet_c else 0

        er = float(er_120s) if (er_120s is not None and math.isfinite(float(er_120s))) else 0.50
        p = max(0.51, min(0.99, float(model_prob)))
        px = max(0.50, min(0.98, float(entry_price)))
        b_odds = max(0.02, (1.0 - px) / px)
        full_k = max(0.0, (p * b_odds - (1.0 - p)) / b_odds)
        if er < 0.20:
            mult = 0.08
        elif vol_ratio > 1.8:
            mult = 0.14
        else:
            mult = 0.26
        f = max(0.025, min(0.14, full_k * mult))
        stake_usd = act_usd * f
        ema_c = int(cell.get("ema_equity_cents") or tot_c)
        if int(cell.get("trade_count_ema") or 0) >= 5 and tot_c < ema_c and ema_c > 0:
            ratio = (tot_c / float(ema_c))
            ema_mult = max(0.50, min(1.0, 0.50 + 0.50 * (ratio - 0.85) / 0.15))
            stake_usd *= ema_mult
        raw_c = int(round(max(min_bet_c / 100.0, stake_usd) * 100.0))
        return min(cap_c, act_c, max(min_bet_c, raw_c))

    def get_cell_next_stake_usd(
        self,
        cell_id: str,
        er_120s: Optional[float] = None,
        vol_ratio: float = 1.0,
        model_prob: float = 0.94,
        entry_price: float = 0.91,
    ) -> float:
        cell = self.get_cell(cell_id)
        if not cell:
            return 0.0
        cents = self._compute_cell_stake_cents(
            cell,
            er_120s=er_120s,
            vol_ratio=vol_ratio,
            model_prob=model_prob,
            entry_price=entry_price,
        )
        return round(cents / 100.0, 2)

    def compute_combined_entry(
        self,
        er_120s: Optional[float] = None,
        vol_ratio: float = 1.0,
        model_prob: float = 0.94,
        entry_price: float = 0.91,
        current_ts: Optional[float] = None,
    ) -> Tuple[float, Dict[str, int]]:
        """Return `(total_stake_usd, {cell_id: planned_stake_cents})` for all active eligible cells."""
        now = float(current_ts) if current_ts is not None else time.time()
        self.check_ist_day_rollover(now)
        alloc: Dict[str, int] = {}
        for cell in self.get_all_cells():
            sc = self._compute_cell_stake_cents(
                cell,
                er_120s=er_120s,
                vol_ratio=vol_ratio,
                model_prob=model_prob,
                entry_price=entry_price,
            )
            if sc >= int(cell["min_bet_cents"]):
                alloc[str(cell["cell_id"])] = sc
        tot_cents = sum(alloc.values())
        return round(tot_cents / 100.0, 2), alloc

    def record_entry_placed(
        self,
        order_id: str,
        slug: str,
        side: str,
        signal_type: str,
        actual_cost_usd: float,
        total_shares: float,
        avg_price: float,
        total_fee_usd: float,
        planned_alloc_cents: Dict[str, int],
        exec_ts: float,
    ) -> Dict[str, int]:
        """Scale planned cell stakes to exact executed CLOB cost and store OPEN pro-rata allocations."""
        actual_cents = max(0, int(round(float(actual_cost_usd) * 100.0)))
        weights = [(cid, c) for cid, c in planned_alloc_cents.items() if int(c) > 0]
        if not weights:
            return {}
        final_stakes = _split_pro_rata_cents(actual_cents, weights)
        fee_total_c = max(0, int(round(float(total_fee_usd) * 100.0)))
        fee_splits = _split_pro_rata_cents(fee_total_c, [(cid, final_stakes[cid]) for cid, _ in weights])
        tot_final = max(1, sum(final_stakes.values()))

        with self._conn() as conn:
            for cid, _ in weights:
                st_c = int(final_stakes.get(cid, 0))
                sh = round(float(total_shares) * (st_c / tot_final), 6)
                conn.execute("""
                    INSERT OR REPLACE INTO live_cell_trade_allocations (
                        order_id, cell_id, slug, side, signal_type, stake_cents, shares,
                        avg_price, fee_cents, payout_cents, pnl_cents, status, winner, exec_ts, settled_at_ts
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 'OPEN', NULL, ?, NULL)
                """, (
                    order_id, cid, slug, side, signal_type, st_c, sh,
                    float(avg_price), int(fee_splits.get(cid, 0)), float(exec_ts),
                ))
            conn.commit()
        return final_stakes

    def get_open_allocations(self, slug: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            if slug:
                rows = conn.execute(
                    "SELECT * FROM live_cell_trade_allocations WHERE slug = ? AND status = 'OPEN'",
                    (slug,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM live_cell_trade_allocations WHERE status = 'OPEN'").fetchall()
            return [dict(r) for r in rows]

    def settle_order(
        self,
        order_id: Optional[str],
        slug: str,
        winner: str,
        total_payout_usd: float,
        total_pnl_usd: float,
        total_fee_usd: float,
        current_ts: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Settle OPEN allocations pro-rata and trigger each Cell's Ratchet Sweep or 1L_MidStop."""
        now = float(current_ts) if current_ts is not None else time.time()
        today = ist_today_str(now)
        events: List[Dict[str, Any]] = []

        with self._conn() as conn:
            if order_id:
                rows = conn.execute(
                    "SELECT * FROM live_cell_trade_allocations WHERE order_id = ? AND status = 'OPEN'",
                    (order_id,),
                ).fetchall()
            else:
                rows = []
            if not rows:
                rows = conn.execute(
                    "SELECT * FROM live_cell_trade_allocations WHERE slug = ? AND status = 'OPEN'",
                    (slug,),
                ).fetchall()
            if not rows:
                return []

            weights = [(str(r["cell_id"]), int(r["stake_cents"])) for r in rows]
            pnl_total_c = int(round(float(total_pnl_usd) * 100.0))
            pay_total_c = max(0, int(round(float(total_payout_usd) * 100.0)))
            fee_total_c = max(0, int(round(float(total_fee_usd) * 100.0)))

            pnl_map = _split_pro_rata_cents(pnl_total_c, weights)
            pay_map = _split_pro_rata_cents(pay_total_c, weights)
            fee_map = _split_pro_rata_cents(fee_total_c, weights)

            for row in rows:
                cid = str(row["cell_id"])
                oid = str(row["order_id"])
                c_pnl = int(pnl_map.get(cid, 0))
                c_pay = int(pay_map.get(cid, 0))
                c_fee = int(fee_map.get(cid, 0))

                conn.execute("""
                    UPDATE live_cell_trade_allocations
                    SET status = 'SETTLED', winner = ?, payout_cents = ?, pnl_cents = ?,
                        fee_cents = ?, settled_at_ts = ?
                    WHERE order_id = ? AND cell_id = ?
                """, (winner, c_pay, c_pnl, c_fee, now, oid, cid))

                cell_row = conn.execute("SELECT * FROM live_cells WHERE cell_id = ?", (cid,)).fetchone()
                if not cell_row:
                    continue

                act_before = int(cell_row["active_cents"])
                prot_before = int(cell_row["protected_cents"])
                tot_before = int(cell_row["total_cents"])
                cyc_start = int(cell_row["cycle_start_active_cents"])
                cyc_num = int(cell_row["cycle_num"])
                d_losses = int(cell_row["daily_losses"])
                d_stopped = int(cell_row["stopped_today"])
                ema_c = int(cell_row["ema_equity_cents"])
                ema_cnt = int(cell_row["trade_count_ema"])

                if cell_row["daily_day_ist"] != today:
                    d_losses = 0
                    d_stopped = 0

                if cell_row["mode"] == "ratchet":
                    if c_pnl >= 0:
                        roll_c = int(round(c_pnl * float(cell_row["roll_fraction"] or 0.985)))
                        buf_c = c_pnl - roll_c
                        new_act = act_before + roll_c
                        new_prot = prot_before + buf_c
                        new_tot = new_act + new_prot
                        ev_type = "PROFIT_ALLOCATION"
                        reason = f"Cell win +${c_pnl / 100:.2f} -> rolled +${roll_c / 100:.2f} Active, +${buf_c / 100:.2f} Vault"
                    else:
                        new_act = max(0, act_before + c_pnl)
                        new_prot = prot_before
                        new_tot = new_act + new_prot
                        ev_type = "LOSS_DEDUCTION"
                        d_losses += 1
                        if int(cell_row["max_daily_losses"]) > 0 and d_losses >= int(cell_row["max_daily_losses"]):
                            d_stopped = 1
                        reason = (
                            f"Cell loss -${abs(c_pnl) / 100:.2f} (Vault ${new_prot / 100:.2f} intact)"
                            + (f" -> 1L STOP till 00:00 IST" if d_stopped else "")
                        )

                    conn.execute("""
                        INSERT OR IGNORE INTO live_cell_transactions (
                            tx_id, cell_id, event_type, amount_cents, active_before_cents, active_after_cents,
                            protected_before_cents, protected_after_cents, total_after_cents,
                            trade_order_id, slug, reason, idempotency_key, created_at_ts
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        f"tx-lcs-{cid}-{uuid.uuid4().hex[:8]}", cid, ev_type, c_pnl,
                        act_before, new_act, prot_before, new_prot, new_tot,
                        oid, slug, reason, f"lc-settle-{oid}-{cid}", now,
                    ))

                    # Check +40% (1.40x) Ratchet Cycle Sweep!
                    target_c = int(round(cyc_start * float(cell_row["target_mult"] or 1.40)))
                    if cyc_start > 0 and new_act >= target_c:
                        sw_act, sw_prot = _compute_ratchet_split_cents(
                            new_tot, float(cell_row["active_pct"]), int(cell_row["cap_cents"]), int(cell_row["min_bet_cents"])
                        )
                        cyc_num += 1
                        cyc_start = sw_act
                        conn.execute("""
                            INSERT OR IGNORE INTO live_cell_transactions (
                                tx_id, cell_id, event_type, amount_cents, active_before_cents, active_after_cents,
                                protected_before_cents, protected_after_cents, total_after_cents,
                                trade_order_id, slug, reason, idempotency_key, created_at_ts
                            ) VALUES (?, ?, 'VAULT_SWEEP', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            f"tx-lcsw-{cid}-{cyc_num}", cid, new_act, sw_act, new_prot, sw_prot, new_tot,
                            oid, slug,
                            f"Ratchet Cycle #{cyc_num - 1} +40% Sweep! Rebalanced Total=${new_tot / 100:.2f} -> Active=${sw_act / 100:.2f}, Vault=${sw_prot / 100:.2f}",
                            f"lc-sweep-{oid}-{cid}-{cyc_num}", now,
                        ))
                        new_act, new_prot = sw_act, sw_prot
                        events.append({
                            "event": "ratchet_sweep",
                            "cell_id": cid,
                            "cycle_num": cyc_num,
                            "total_usd": new_tot / 100.0,
                            "active_usd": new_act / 100.0,
                            "protected_usd": new_prot / 100.0,
                        })
                    elif d_stopped:
                        events.append({
                            "event": "daily_stop",
                            "cell_id": cid,
                            "total_usd": new_tot / 100.0,
                            "active_usd": new_act / 100.0,
                            "protected_usd": new_prot / 100.0,
                        })
                else:
                    # Continuous Kelly C11+C08 cell
                    new_act = max(0, act_before + c_pnl)
                    new_prot = 0
                    new_tot = new_act
                    ema_cnt += 1
                    alpha = 2.0 / 21.0
                    ema_c = int(round(alpha * new_tot + (1.0 - alpha) * ema_c))
                    ev_type = "PROFIT_ALLOCATION" if c_pnl >= 0 else "LOSS_DEDUCTION"
                    conn.execute("""
                        INSERT OR IGNORE INTO live_cell_transactions (
                            tx_id, cell_id, event_type, amount_cents, active_before_cents, active_after_cents,
                            protected_before_cents, protected_after_cents, total_after_cents,
                            trade_order_id, slug, reason, idempotency_key, created_at_ts
                        ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?)
                    """, (
                        f"tx-lcs-{cid}-{uuid.uuid4().hex[:8]}", cid, ev_type, c_pnl,
                        act_before, new_act, new_tot, oid, slug,
                        f"Baseline C11+C08 PnL {'+' if c_pnl >= 0 else '-'}${abs(c_pnl) / 100:.2f} -> ${new_tot / 100:.2f}",
                        f"lc-settle-{oid}-{cid}", now,
                    ))

                conn.execute("""
                    UPDATE live_cells
                    SET total_cents = ?, active_cents = ?, protected_cents = ?,
                        cycle_start_active_cents = ?, cycle_num = ?,
                        daily_day_ist = ?, daily_losses = ?, stopped_today = ?,
                        ema_equity_cents = ?, trade_count_ema = ?,
                        pending_withdraw_cents = COALESCE(pending_withdraw_cents, 0),
                        withdrawn_cents = COALESCE(withdrawn_cents, 0),
                        updated_at_ts = ?
                    WHERE cell_id = ?
                """, (
                    new_tot, new_act, new_prot, cyc_start, cyc_num,
                    today, d_losses, d_stopped, ema_c, ema_cnt, now, cid,
                ))
            conn.commit()
        return events

    def sync_wallet_balance(self, live_wallet_usd: float, current_ts: Optional[float] = None) -> bool:
        """Adjust `baseline_m08` remainder cell when wallet dust/redemption differs cleanly, protecting Ratchet Vaults."""
        now = float(current_ts) if current_ts is not None else time.time()
        wallet_cents = max(0, int(round(float(live_wallet_usd) * 100.0)))
        with self._conn() as conn:
            cells = conn.execute("SELECT * FROM live_cells ORDER BY rowid ASC").fetchall()
            if not cells:
                return False
            cur_sum = sum(int(c["total_cents"]) for c in cells)
            diff = wallet_cents - cur_sum
            if abs(diff) <= 1:
                return False

            # Route small fee/CTF rounding or deposits into non-ratchet remainder cell first
            target_cell = next((c for c in reversed(cells) if str(c["mode"]) != "ratchet"), cells[-1])
            cid = str(target_cell["cell_id"])
            old_tot = int(target_cell["total_cents"])
            new_tot = max(0, old_tot + diff)
            new_act = new_tot if str(target_cell["mode"]) != "ratchet" else min(int(target_cell["active_cents"]) + diff, new_tot)
            new_act = max(0, new_act)
            new_prot = max(0, new_tot - new_act)
            conn.execute("""
                UPDATE live_cells SET total_cents = ?, active_cents = ?, protected_cents = ?, updated_at_ts = ?
                WHERE cell_id = ?
            """, (new_tot, new_act, new_prot, now, cid))
            conn.execute("""
                INSERT INTO live_cell_transactions (
                    tx_id, cell_id, event_type, amount_cents, active_before_cents, active_after_cents,
                    protected_before_cents, protected_after_cents, total_after_cents,
                    trade_order_id, slug, reason, idempotency_key, created_at_ts
                ) VALUES (?, ?, 'RECONCILIATION_ADJUSTMENT', ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
            """, (
                f"tx-lcsync-{int(now * 1000)}", cid, diff,
                int(target_cell["active_cents"]), new_act,
                int(target_cell["protected_cents"]), new_prot, new_tot,
                f"Wallet sync adjustment (${cur_sum / 100:.2f} -> ${wallet_cents / 100:.2f})",
                f"lc-sync-{cid}-{int(now * 1000)}", now,
            ))
            conn.commit()
            return True

    def get_totals_cents(self) -> Tuple[int, int, int]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(total_cents),0), COALESCE(SUM(active_cents),0), COALESCE(SUM(protected_cents),0) FROM live_cells"
            ).fetchone()
            return int(row[0]), int(row[1]), int(row[2])

    def get_cell_trades(self, cell_id: str, limit: int = 1000) -> List[Dict[str, Any]]:
        """Return cell-scoped trade rows shaped cleanly for Dashboard `/api/trades` & CSV."""
        with self._conn() as conn:
            rows = conn.execute("""
                SELECT a.order_id, a.slug, t.window_start, t.window_end, a.side, 'BUY' AS action,
                       COALESCE(t.order_type, 'taker') AS order_type, a.signal_type, t.linked_order_id,
                       ROUND(a.stake_cents / 100.0, 2) AS stake_usd,
                       a.shares, a.avg_price,
                       ROUND(a.fee_cents / 100.0, 4) AS fee_usd,
                       t.trigger_prob, t.counterpart_prob, t.data_receipt_ts, t.signal_detection_ts,
                       a.exec_ts, COALESCE(t.latency_ms, 0.0) AS latency_ms,
                       a.status, a.winner,
                       CASE WHEN a.payout_cents IS NOT NULL THEN ROUND(a.payout_cents / 100.0, 2) ELSE NULL END AS payout_usd,
                       CASE WHEN a.pnl_cents IS NOT NULL THEN ROUND(a.pnl_cents / 100.0, 2) ELSE NULL END AS pnl_usd,
                       a.settled_at_ts
                FROM live_cell_trade_allocations a
                LEFT JOIN paper_trades t ON a.order_id = t.order_id
                WHERE a.cell_id = ?
                ORDER BY a.exec_ts DESC
                LIMIT ?
            """, (cell_id, int(limit))).fetchall()
            return [dict(r) for r in rows]

    def get_cell_performance(self, cell_id: str, timezone_mode: str = "IST") -> Dict[str, Any]:
        """Compute clean cell-scoped performance KPIs matching `TradeLedger.get_performance_summary()`."""
        from polybot.tz import now_ist

        now_dt = now_ist()
        hour_start = now_dt.replace(minute=0, second=0, microsecond=0).timestamp()
        day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

        cell = self.get_cell(cell_id)
        all_trades = self.get_cell_trades(cell_id, limit=5000)

        def _calc_metrics(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
            total_trades = len(trades)
            initial_count = sum(1 for t in trades if t.get("signal_type") == "INITIAL")
            reversal_count = sum(1 for t in trades if t.get("signal_type") == "REVERSAL")
            settled = [t for t in trades if t.get("status") == "SETTLED" and t.get("pnl_usd") is not None]
            wins = [t for t in settled if float(t["pnl_usd"]) > 0.0]
            losses = [t for t in settled if float(t["pnl_usd"]) < 0.0]
            gross_profit = sum(float(t["pnl_usd"]) for t in wins)
            gross_loss = abs(sum(float(t["pnl_usd"]) for t in losses))
            net_pnl = gross_profit - gross_loss
            fees_paid = sum(float(t.get("fee_usd") or 0.0) for t in trades)
            total_staked = sum(float(t.get("stake_usd") or 0.0) for t in settled)
            roi_pct = (net_pnl / total_staked * 100.0) if total_staked > 0 else 0.0
            win_rate = (len(wins) / len(settled) * 100.0) if settled else 0.0
            latencies = [float(t["latency_ms"]) for t in trades if t.get("latency_ms") and float(t["latency_ms"]) > 0]
            avg_lat = (sum(latencies) / len(latencies)) if latencies else 0.0
            return {
                "total_trades": total_trades,
                "initial_trades": initial_count,
                "reversal_trades": reversal_count,
                "settled_trades": len(settled),
                "open_trades": total_trades - len(settled),
                "wins": len(wins),
                "losses": len(losses),
                "win_rate_pct": round(win_rate, 1),
                "gross_profit_usd": round(gross_profit, 2),
                "gross_loss_usd": round(gross_loss, 2),
                "net_pnl_usd": round(net_pnl, 2),
                "fees_paid_usd": round(fees_paid, 3),
                "total_staked_usd": round(total_staked, 2),
                "roi_pct": round(roi_pct, 2),
                "avg_latency_ms": round(avg_lat, 1),
            }

        hour_trades = [t for t in all_trades if float(t.get("exec_ts") or 0.0) >= hour_start]
        day_trades = [t for t in all_trades if float(t.get("exec_ts") or 0.0) >= day_start]
        return {
            "timezone": timezone_mode,
            "session_baseline_ts": float(cell["created_at_ts"]) if cell else None,
            "all_time_trades_count": len(all_trades),
            "markets_observed": len(set(t["slug"] for t in all_trades)),
            "reversal_events_detected": sum(1 for t in all_trades if t.get("signal_type") == "REVERSAL"),
            "hour": _calc_metrics(hour_trades),
            "day": _calc_metrics(day_trades),
            "lifetime": _calc_metrics(all_trades),
        }

    def get_cell_transactions(self, cell_id: str, limit: int = 1000) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM live_cell_transactions WHERE cell_id = ? ORDER BY created_at_ts DESC LIMIT ?",
                (cell_id, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_cell_capital_payload(self, cell_id: str, execution_mode: str = "live") -> Dict[str, Any]:
        """Build Dashboard `/api/capital` payload scoped to a single Live Cell."""
        import os
        from polybot.tz import now_ist

        cell = self.get_cell(cell_id)
        if not cell:
            return {"execution_mode": execution_mode, "total_equity": 0.0, "active_capital": 0.0, "protected_capital": 0.0}

        now_dt = now_ist()
        day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        day_end = day_start + 86400.0
        skim_pct = float(os.getenv("AUTO_WITHDRAW_SKIM_PCT", "0.35") or 0.35)
        floor_cents = max(100, int(round(float(os.getenv("AUTO_WITHDRAW_CELL_FLOOR_USD", "10.00") or 10.00) * 100.0)))
        min_wd_usd = float(os.getenv("AUTO_WITHDRAW_MIN_USD", "2.00") or 2.00)
        wd_enabled_env = os.getenv("AUTO_WITHDRAW_ENABLED", "false").lower() in ("true", "1", "yes")
        wd_dry_env = os.getenv("AUTO_WITHDRAW_DRY_RUN", "true").lower() in ("true", "1", "yes")
        dest_addr = os.getenv("AUTO_WITHDRAW_TO_ADDRESS", "").strip()
        dest_masked = (f"{dest_addr[:6]}...{dest_addr[-4:]}" if len(dest_addr) > 12 else dest_addr)

        with self._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(stake_cents),0) FROM live_cell_trade_allocations WHERE cell_id = ? AND status = 'OPEN'",
                (cell_id,),
            ).fetchone()
            open_cents = int(row[0]) if row else 0

            # Compute live today's IST realized PnL & preview W35 skim across all eligible cells
            all_cells = conn.execute("SELECT * FROM live_cells ORDER BY rowid ASC").fetchall()
            day_rows = conn.execute(
                """
                SELECT cell_id, COALESCE(SUM(pnl_cents), 0) AS dp
                FROM live_cell_trade_allocations
                WHERE status = 'SETTLED' AND exec_ts >= ? AND exec_ts < ?
                GROUP BY cell_id
                """,
                (day_start, day_end),
            ).fetchall()
            day_pnl_map = {str(r["cell_id"]): int(r["dp"] or 0) for r in day_rows}
            wd_count = int(conn.execute(
                "SELECT COUNT(*) FROM live_withdrawals WHERE status IN ('SUBMITTED', 'CONFIRMED')"
            ).fetchone()[0] or 0)

        this_day_pnl_c = day_pnl_map.get(cell_id, 0)
        this_tot_c = int(cell["total_cents"])
        this_pend_c = int(cell.get("pending_withdraw_cents") or 0)
        this_headroom = max(0, this_tot_c - floor_cents)
        this_raw_skim = int(round(this_day_pnl_c * skim_pct)) if (this_day_pnl_c > 0 and int(cell.get("withdraw_enabled") or 0)) else 0
        this_est_skim_c = min(this_raw_skim, max(0, this_headroom - this_pend_c))

        fleet_queue_c = 0
        fleet_withdrawn_c = 0
        for c in all_cells:
            cid_i = str(c["cell_id"])
            fleet_withdrawn_c += int(c["withdrawn_cents"] or 0)
            if not int(c["withdraw_enabled"] or 0):
                continue
            pend_i = int(c["pending_withdraw_cents"] or 0)
            tot_i = int(c["total_cents"])
            hr_i = max(0, tot_i - floor_cents)
            dp_i = day_pnl_map.get(cid_i, 0)
            raw_i = int(round(dp_i * skim_pct)) if dp_i > 0 else 0
            est_i = min(raw_i, max(0, hr_i - pend_i))
            fleet_queue_c += min(hr_i, pend_i + est_i)

        tot = int(cell["total_cents"]) / 100.0
        act = int(cell["active_cents"]) / 100.0
        prot = int(cell["protected_cents"]) / 100.0
        open_usd = round(open_cents / 100.0, 2)
        cyc_start = int(cell["cycle_start_active_cents"]) / 100.0
        target_usd = round(cyc_start * float(cell["target_mult"] or 1.40), 2)
        next_stake = self.get_cell_next_stake_usd(cell_id)

        payload = {
            "execution_mode": execution_mode,
            "sizing_mode": "ratchet_split" if cell["mode"] == "ratchet" else "regime_kelly",
            "risk_overlay": "daily_1l_stop" if int(cell["max_daily_losses"]) > 0 else "c08_equity_ema",
            "total_equity": round(tot, 2),
            "active_capital": round(act, 2),
            "protected_capital": round(prot, 2),
            "spendable_active_funds": max(0.0, round(act - open_usd, 2)),
            "active_funds_reserved": open_usd,
            "open_exposure": open_usd,
            "protected_funds": round(prot, 2),
            "unsettled_funds": open_usd,
            "current_initial_budget": next_stake,
            "current_reversal_budget": 0.0,
            "daily_shutdown_status": bool(cell["stopped_today"]),
            "daily_shutdown_reason": f"1L Daily Stop hit for {cell['daily_day_ist']} (unlocks 00:00 IST)" if cell["stopped_today"] else "",
            "live_cell_status": {
                "enabled": True,
                "cell_id": str(cell["cell_id"]),
                "label": str(cell["label"]),
                "mode": str(cell["mode"]),
                "seed_usd": round(int(cell["seed_cents"]) / 100.0, 2),
                "total_usd": round(tot, 2),
                "active_usd": round(act, 2),
                "protected_usd": round(prot, 2),
                "cycle_num": int(cell["cycle_num"]),
                "cycle_start_active_usd": round(cyc_start, 2),
                "cycle_target_active_usd": target_usd,
                "active_pct": float(cell["active_pct"]),
                "target_mult": float(cell["target_mult"]),
                "roll_fraction": float(cell["roll_fraction"]),
                "max_daily_losses": int(cell["max_daily_losses"]),
                "daily_losses": int(cell["daily_losses"]),
                "stopped_today": bool(cell["stopped_today"]),
                "paused": bool(cell["paused"]),
                "min_er_120s": float(cell["min_er_120s"]),
                "cap_usd": round(int(cell["cap_cents"]) / 100.0, 2),
                "next_stake_usd": next_stake,
                "withdraw_enabled": bool(cell["withdraw_enabled"]) if "withdraw_enabled" in cell else False,
                "pending_withdraw_usd": round(this_pend_c / 100.0, 2),
                "withdrawn_usd": round(int(cell.get("withdrawn_cents") or 0) / 100.0, 2),
                "today_realized_pnl_usd": round(this_day_pnl_c / 100.0, 2),
                "today_est_skim_usd": round(this_est_skim_c / 100.0, 2),
                "fleet_pending_plus_est_usd": round(fleet_queue_c / 100.0, 2),
                "fleet_withdrawn_usd": round(fleet_withdrawn_c / 100.0, 2),
                "min_withdraw_usd": round(min_wd_usd, 2),
                "skim_pct": round(skim_pct, 4),
                "withdraw_floor_usd": round(floor_cents / 100.0, 2),
                "withdraw_auto_live": bool(wd_enabled_env and not wd_dry_env),
                "withdraw_sim_paper": bool((execution_mode != "live") and wd_enabled_env),
                "withdraw_dest_masked": dest_masked,
                "withdrawals_count": wd_count,
            },
        }
        return payload

    def accrue_and_plan_daily_withdrawal(
        self,
        prev_ist_day: str,
        *,
        skim_pct: float = 0.35,
        floor_usd: float = 10.00,
        min_withdraw_usd: float = 2.00,
        max_daily_usd: float = 250.00,
        current_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Accrue `prev_ist_day` positive W35 profit skim above cell floor & return merged payout plan."""
        now = float(current_ts) if current_ts is not None else time.time()
        day_dt = datetime.datetime.combine(
            datetime.date.fromisoformat(prev_ist_day), datetime.time(0, 0), tzinfo=IST_TZ
        )
        d_start = day_dt.timestamp()
        d_end = d_start + 86400.0
        floor_cents = max(100, int(round(float(floor_usd) * 100.0)))
        min_wd_cents = max(200, int(round(float(min_withdraw_usd) * 100.0)))
        max_wd_cents = max(min_wd_cents, int(round(float(max_daily_usd) * 100.0)))

        with self._conn() as conn:
            cells = conn.execute("SELECT * FROM live_cells ORDER BY rowid ASC").fetchall()
            if not cells:
                return {"eligible": False, "reason": "no_cells", "total_cents": 0, "cell_splits": {}}

            # Idempotently accrue yesterday's positive day PnL skim once per cell per IST day
            for c in cells:
                cid = str(c["cell_id"])
                if not int(c["withdraw_enabled"] or 0):
                    continue
                acc_key = f"lc-accrue-{cid}-{prev_ist_day}"
                already = conn.execute(
                    "SELECT 1 FROM live_cell_transactions WHERE idempotency_key = ?", (acc_key,)
                ).fetchone()
                if already:
                    continue

                row = conn.execute(
                    """
                    SELECT COALESCE(SUM(pnl_cents), 0) AS day_pnl
                    FROM live_cell_trade_allocations
                    WHERE cell_id = ? AND status = 'SETTLED' AND exec_ts >= ? AND exec_ts < ?
                    """,
                    (cid, d_start, d_end),
                ).fetchone()
                day_pnl_c = int(row["day_pnl"]) if row and row["day_pnl"] is not None else 0
                tot_c = int(c["total_cents"])
                cur_pend = int(c["pending_withdraw_cents"] or 0)
                headroom = max(0, tot_c - floor_cents)
                raw_skim = int(round(day_pnl_c * float(skim_pct))) if day_pnl_c > 0 else 0
                add_skim = min(raw_skim, max(0, headroom - cur_pend))
                new_pend = min(headroom, cur_pend + add_skim)

                conn.execute(
                    "UPDATE live_cells SET pending_withdraw_cents = ?, updated_at_ts = ? WHERE cell_id = ?",
                    (new_pend, now, cid),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO live_cell_transactions (
                        tx_id, cell_id, event_type, amount_cents, active_before_cents, active_after_cents,
                        protected_before_cents, protected_after_cents, total_after_cents,
                        trade_order_id, slug, reason, idempotency_key, created_at_ts
                    ) VALUES (?, ?, 'WITHDRAWAL_ACCRUE', ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
                    """,
                    (
                        f"tx-lcacc-{cid}-{prev_ist_day}",
                        cid,
                        add_skim,
                        int(c["active_cents"]),
                        int(c["active_cents"]),
                        int(c["protected_cents"]),
                        int(c["protected_cents"]),
                        tot_c,
                        f"W{int(round(skim_pct*100))} accrue ({prev_ist_day}): dayPnL=${day_pnl_c/100:+.2f}, added=${add_skim/100:.2f}, pending=${new_pend/100:.2f}",
                        acc_key,
                        now,
                    ),
                )
            conn.commit()

            # Compute payout plan clamped against each cell's current headroom & daily max cap
            refreshed = conn.execute("SELECT * FROM live_cells ORDER BY rowid ASC").fetchall()
            splits: Dict[str, int] = {}
            for c in refreshed:
                cid = str(c["cell_id"])
                if not int(c["withdraw_enabled"] or 0):
                    continue
                pend = int(c["pending_withdraw_cents"] or 0)
                headroom = max(0, int(c["total_cents"]) - floor_cents)
                take = min(pend, headroom)
                if take > 0:
                    splits[cid] = take

            total_cents = sum(splits.values())
            if total_cents > max_wd_cents:
                splits = _split_pro_rata_cents(max_wd_cents, list(splits.items()))
                splits = {k: v for k, v in splits.items() if v > 0}
                total_cents = sum(splits.values())

            eligible = total_cents >= min_wd_cents
            return {
                "eligible": eligible,
                "reason": "ok" if eligible else ("below_min_checkout" if total_cents > 0 else "no_positive_skim"),
                "ist_day": prev_ist_day,
                "total_cents": total_cents,
                "total_usd": round(total_cents / 100.0, 2),
                "cell_splits": splits,
            }

    def reserve_withdrawal_lock(
        self,
        *,
        ist_day: str,
        total_cents: int,
        cell_splits: Dict[str, int],
        to_chain_id: str,
        to_token_address: str,
        to_address: str,
        dry_run: bool = True,
        current_ts: Optional[float] = None,
    ) -> Optional[str]:
        """Acquire two-phase idempotency lock before Bridge/Relayer call; returns `withdrawal_id` or `None`."""
        now = float(current_ts) if current_ts is not None else time.time()
        idem_key = f"autowd-{'dry-' if dry_run else ''}{ist_day}"
        wd_id = f"wd-{ist_day}-{'dry-' if dry_run else ''}{uuid.uuid4().hex[:8]}"
        with self._conn() as conn:
            existing = conn.execute(
                "SELECT withdrawal_id, status FROM live_withdrawals WHERE idempotency_key = ?",
                (idem_key,),
            ).fetchone()
            if existing:
                # Allow retrying only if previous attempt failed pre-broadcast
                if str(existing["status"]) != "FAILED":
                    return None
                conn.execute("DELETE FROM live_withdrawals WHERE idempotency_key = ?", (idem_key,))
            conn.execute(
                """
                INSERT INTO live_withdrawals (
                    withdrawal_id, idempotency_key, ist_day, total_cents, cell_splits_json,
                    to_chain_id, to_token_address, to_address, status, created_at_ts, updated_at_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                """,
                (
                    wd_id,
                    idem_key,
                    ist_day,
                    int(total_cents),
                    json.dumps(cell_splits, sort_keys=True),
                    str(to_chain_id),
                    str(to_token_address),
                    str(to_address),
                    now,
                    now,
                ),
            )
            conn.commit()
        return wd_id

    def finalize_withdrawal(
        self,
        withdrawal_id: str,
        *,
        status: str,
        est_output_usd: float = 0.0,
        quote_impact_usd: float = 0.0,
        bridge_deposit_addr: str = "",
        relayer_tx_id: str = "",
        relayer_tx_hash: str = "",
        error: str = "",
        current_ts: Optional[float] = None,
    ) -> None:
        """Finalize withdrawal lock; deduct balances & rebalance active/vault only for live broadcasts."""
        now = float(current_ts) if current_ts is not None else time.time()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM live_withdrawals WHERE withdrawal_id = ?", (withdrawal_id,)
            ).fetchone()
            if not row:
                return
            conn.execute(
                """
                UPDATE live_withdrawals
                SET status = ?, est_output_usd = ?, quote_impact_usd = ?,
                    bridge_deposit_addr = ?, relayer_tx_id = ?, relayer_tx_hash = ?,
                    error = ?, updated_at_ts = ?
                WHERE withdrawal_id = ?
                """,
                (
                    status,
                    float(est_output_usd),
                    float(quote_impact_usd),
                    bridge_deposit_addr,
                    relayer_tx_id,
                    relayer_tx_hash,
                    error,
                    now,
                    withdrawal_id,
                ),
            )
            if status in ("SUBMITTED", "CONFIRMED"):
                splits = json.loads(str(row["cell_splits_json"] or "{}"))
                ist_day = str(row["ist_day"])
                for cid, raw_amt in splits.items():
                    amt_c = max(0, int(raw_amt))
                    if amt_c <= 0:
                        continue
                    cell = conn.execute("SELECT * FROM live_cells WHERE cell_id = ?", (cid,)).fetchone()
                    if not cell:
                        continue
                    tot_before = int(cell["total_cents"])
                    act_before = int(cell["active_cents"])
                    prot_before = int(cell["protected_cents"])
                    new_tot = max(0, tot_before - amt_c)
                    if str(cell["mode"]) == "ratchet":
                        new_act, new_prot = _compute_ratchet_split_cents(
                            new_tot, float(cell["active_pct"]), int(cell["cap_cents"]), int(cell["min_bet_cents"])
                        )
                        cyc_start = new_act
                    else:
                        new_act, new_prot = new_tot, 0
                        cyc_start = int(cell["cycle_start_active_cents"])
                    new_pend = max(0, int(cell["pending_withdraw_cents"] or 0) - amt_c)
                    new_wd_tot = int(cell["withdrawn_cents"] or 0) + amt_c
                    conn.execute(
                        """
                        UPDATE live_cells
                        SET total_cents = ?, active_cents = ?, protected_cents = ?,
                            cycle_start_active_cents = ?, pending_withdraw_cents = ?,
                            withdrawn_cents = ?, updated_at_ts = ?
                        WHERE cell_id = ?
                        """,
                        (new_tot, new_act, new_prot, cyc_start, new_pend, new_wd_tot, now, cid),
                    )
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO live_cell_transactions (
                            tx_id, cell_id, event_type, amount_cents, active_before_cents, active_after_cents,
                            protected_before_cents, protected_after_cents, total_after_cents,
                            trade_order_id, slug, reason, idempotency_key, created_at_ts
                        ) VALUES (?, ?, 'WITHDRAWAL', ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
                        """,
                        (
                            f"tx-lcwd-{cid}-{uuid.uuid4().hex[:8]}",
                            cid,
                            -amt_c,
                            act_before,
                            new_act,
                            prot_before,
                            new_prot,
                            new_tot,
                            f"Auto-Withdraw BSC USDT (${amt_c / 100:.2f}, {ist_day}): rebalanced Active=${new_act / 100:.2f}, Vault=${new_prot / 100:.2f}",
                            f"lc-wd-{withdrawal_id}-{cid}",
                            now,
                        ),
                    )
            conn.commit()

    def get_withdrawals(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM live_withdrawals ORDER BY created_at_ts DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]
