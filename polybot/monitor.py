"""
Monitoring, heartbeat tracking, and optional Telegram alerting service for polybot.
"""
from __future__ import annotations

import html
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

import requests

log = logging.getLogger("polybot.monitor")


def _read_env_key_fallback(key: str, fallback_file: Optional[Path] = None) -> str:
    val = os.getenv(key, "").strip()
    if val:
        return val
    candidates = [fallback_file] if fallback_file else [Path(".env.s3"), Path(__file__).resolve().parent.parent / ".env.s3"]
    for p in candidates:
        if p and p.exists():
            try:
                for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if k.strip() == key:
                        cleaned = v.strip().strip('"').strip("'")
                        if cleaned:
                            return cleaned
            except Exception:
                continue
    return ""


class TelegramAlerter:
    """Sends high-priority trading alerts to Telegram with graceful failure suppression."""

    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
        timeout: float = 5.0,
        env_fallback_file: Optional[Path] = None,
    ):
        self.bot_token = (
            bot_token
            if bot_token is not None
            else _read_env_key_fallback("TELEGRAM_BOT_TOKEN", env_fallback_file)
        )
        self.chat_id = (
            chat_id
            if chat_id is not None
            else _read_env_key_fallback("TELEGRAM_CHAT_ID", env_fallback_file)
        )
        self.timeout = timeout
        self.enabled = bool(self.bot_token and self.chat_id)

        if self.enabled:
            log.info("Telegram alerting enabled for chat %s", self.chat_id)
        else:
            log.debug("Telegram alerting disabled (TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing)")

    def send_message(self, text: str, parse_mode: str = "Markdown") -> bool:
        """Sends a text message via Telegram Bot API."""
        if not self.enabled:
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        try:
            r = requests.post(url, json=payload, timeout=self.timeout)
            return r.status_code == 200
        except Exception as e:
            log.warning("Telegram notification failed: %s", e)
            return False

    def send_html(self, html_text: str) -> bool:
        """Sends an Apple-style HTML formatted alert via Telegram Bot API."""
        return self.send_message(html_text, parse_mode="HTML")

    def send_live_entry_alert(
        self,
        slug: str,
        side: str,
        price: float,
        shares: float,
        cost_usd: float,
        p_cal: Optional[float] = None,
        z_score: Optional[float] = None,
        edge: Optional[float] = None,
        active_usd: float = 10.0,
        vault_usd: float = 0.0,
        next_sweep_usd: float = 15.0,
        label: str = "M09·C4+10",
    ) -> bool:
        p_s = f"{p_cal * 100:.1f}%" if p_cal is not None else "--"
        z_s = f"{z_score:.2f}" if z_score is not None else "--"
        e_s = f"{edge * 100:+.2f}%" if edge is not None else "--"
        msg = "\n".join([
            f"🟢 <b>LIVE · {html.escape(label)}</b> · <i>Entry Filled</i>",
            f"<code>{html.escape(slug)}</code>",
            "",
            "<blockquote>"
            f"Side     <b>{html.escape(side)}</b> @ <code>${price:.3f}</code>\n"
            f"Size     <code>${cost_usd:.2f}</code> (<code>{shares:.2f} sh</code>)\n"
            f"Model    P_cal <code>{p_s}</code> · Z <code>{z_s}</code> · Edge <code>{e_s}</code>\n"
            f"Capital  Active <code>${active_usd:.2f}</code> · Vault <code>${vault_usd:.2f}</code> · Next <code>${next_sweep_usd:.2f}</code>"
            "</blockquote>",
        ])
        return self.send_html(msg)

    def send_live_settlement_alert(
        self,
        slug: str,
        side: str,
        winner: str,
        payout_usd: float,
        pnl_usd: float,
        seed_equity_usd: float,
        total_equity_usd: float,
        active_usd: float,
        vault_usd: float,
        next_sweep_usd: float,
        c10_status: Optional[Dict[str, Any]] = None,
        label: str = "M09·C4+10",
    ) -> bool:
        won = winner == side
        icon = "✅" if won else "❌"
        roi_pct = ((total_equity_usd - seed_equity_usd) / seed_equity_usd * 100.0) if seed_equity_usd > 0 else 0.0
        c10 = c10_status or {}
        c10_line = (
            f"\nC10 Cap  Used <code>${float(c10.get('day_loss_usd', 0.0)):.2f}/${float(c10.get('daily_budget_usd', 2.05)):.2f}</code> · Left <code>${float(c10.get('remaining_budget_usd', 2.05)):.2f}</code>"
            if c10.get("active")
            else ""
        )
        msg = "\n".join([
            f"{icon} <b>LIVE · {html.escape(label)}</b> · <i>Position Settled</i>",
            f"<code>{html.escape(slug)}</code>",
            "",
            "<blockquote>"
            f"Result   <b>{html.escape(side)} → {html.escape(winner)}</b>\n"
            f"Payout   <code>${payout_usd:.2f}</code> · Net PnL <b>{pnl_usd:+.2f}</b>\n"
            f"Equity   <code>${total_equity_usd:.2f}</code> (Seed ROI <code>{roi_pct:+.2f}%</code>)\n"
            f"Pool     Active <code>${active_usd:.2f}</code> · Vault <code>${vault_usd:.2f}</code> · Next Sweep <code>${next_sweep_usd:.2f}</code>"
            f"{c10_line}"
            "</blockquote>",
        ])
        return self.send_html(msg)

    def send_live_r46_exit_alert(
        self,
        slug: str,
        side: str,
        exit_price: float,
        shares: float,
        payout_usd: float,
        pnl_usd: float,
        seed_equity_usd: float,
        total_equity_usd: float,
        active_usd: float,
        vault_usd: float,
        next_sweep_usd: float,
        label: str = "M09·C4+10",
    ) -> bool:
        roi_pct = ((total_equity_usd - seed_equity_usd) / seed_equity_usd * 100.0) if seed_equity_usd > 0 else 0.0
        msg = "\n".join([
            f"🛡️ <b>LIVE · {html.escape(label)}</b> · <i>R46 Trailing Stop Exit</i>",
            f"<code>{html.escape(slug)}</code>",
            "",
            "<blockquote>"
            f"Exit     <b>SELL {html.escape(side)}</b> @ <code>${exit_price:.3f}</code> (<code>{shares:.2f} sh</code>)\n"
            f"Salvage  <code>${payout_usd:.2f}</code> · Net PnL <b>{pnl_usd:+.2f}</b>\n"
            f"Equity   <code>${total_equity_usd:.2f}</code> (Seed ROI <code>{roi_pct:+.2f}%</code>)\n"
            f"Pool     Active <code>${active_usd:.2f}</code> · Vault <code>${vault_usd:.2f}</code> · Next Sweep <code>${next_sweep_usd:.2f}</code>"
            "</blockquote>",
        ])
        return self.send_html(msg)

    def send_live_vault_sweep_alert(
        self,
        locked_usd: float,
        total_vault_usd: float,
        active_usd: float,
        next_sweep_usd: float,
        label: str = "M09·C4+10",
    ) -> bool:
        msg = "\n".join([
            f"🏦 <b>LIVE · {html.escape(label)}</b> · <i>C04 Vault Sweep</i>",
            "",
            "<blockquote>"
            f"Locked   <code>+${locked_usd:.2f}</code> swept to Protected Vault\n"
            f"Vault    <b>${total_vault_usd:.2f}</b> (Immune to trading losses)\n"
            f"Active   <code>${active_usd:.2f}</code> · Next Sweep <code>${next_sweep_usd:.2f}</code>"
            "</blockquote>",
        ])
        return self.send_html(msg)

    def send_live_c10_pause_alert(
        self,
        day_loss_usd: float,
        daily_budget_usd: float,
        remaining_budget_usd: float,
        active_usd: float,
        vault_usd: float,
        label: str = "M09·C4+10",
    ) -> bool:
        msg = "\n".join([
            f"⏸️ <b>LIVE · {html.escape(label)}</b> · <i>C10 Daily Risk Cap Pause</i>",
            "",
            "<blockquote>"
            f"UTC Loss <code>-${day_loss_usd:.2f}</code> reached cap (Budget <code>${daily_budget_usd:.2f}</code> · Left <code>${remaining_budget_usd:.2f}</code>)\n"
            f"Action   New entries paused until <code>00:00 UTC</code> reset\n"
            f"Pool     Active <code>${active_usd:.2f}</code> · Vault <code>${vault_usd:.2f}</code>"
            "</blockquote>",
        ])
        return self.send_html(msg)

    def send_live_anchor_alert(
        self,
        target_usd: float,
        actual_equity_usd: float,
        label: str = "M08·C11+C8",
    ) -> bool:
        msg = "\n".join([
            f"🎯 <b>LIVE · {html.escape(label)}</b> · <i>${target_usd:.2f} Baseline Anchored</i>",
            "",
            "<blockquote>"
            f"Milestone <b>${target_usd:.2f}</b> reached (Wallet <code>${actual_equity_usd:.2f}</code>)\n"
            f"Stats     Performance Ledger, ROI%, &amp; C08 EMA now measure cleanly from <code>${target_usd:.2f}</code>"
            "</blockquote>",
        ])
        return self.send_html(msg)

    def send_live_sprint_alert(
        self,
        event: str,
        bullet: int,
        active_usd: float,
        protected_usd: float,
        total_usd: float,
        target_usd: float,
        label: str = "M08·SPRINT",
    ) -> bool:
        if event == "bullet1_started":
            title = "⚡ Sprint Bullet 1 Started"
            detail = f"Rolling <code>Active ${active_usd:.2f} → ${target_usd:.2f}</code> · Reserve locked at <code>${protected_usd:.2f}</code>"
        elif event == "bullet2_started":
            title = "🔄 Bullet 1 Loss → Bullet 2 Activated"
            detail = f"Reserve unlocked into <code>Active ${active_usd:.2f} → ${target_usd:.2f}</code> (Remnant <code>${protected_usd:.2f}</code>)"
        elif event == "sprint_completed":
            title = "🏁 Sprint Target Reached!"
            detail = f"Target <b>${target_usd:.2f}</b> hit! Total <b>${total_usd:.2f}</b> → Reverted safely to <code>C11+C08</code>"
        else:
            title = "🛑 Sprint Exhausted (2 Bullets Used)"
            detail = f"Total <code>${total_usd:.2f}</code> unlocked → Reverted cleanly to standard <code>C11+C08</code>"
        msg = "\n".join([
            f"<b>LIVE · {html.escape(label)}</b> · <i>{title}</i>",
            "",
            "<blockquote>"
            f"{detail}\n"
            f"Pool     Active <code>${active_usd:.2f}</code> · Prot <code>${protected_usd:.2f}</code> · Total <code>${total_usd:.2f}</code>"
            "</blockquote>",
        ])
        return self.send_html(msg)

    def send_live_withdrawal_alert(
        self,
        *,
        ist_day: str,
        status: str,
        amount_usd: float,
        est_output_usd: float,
        to_address: str,
        cell_splits: Dict[str, int],
        relayer_tx_hash: str = "",
        bridge_deposit_addr: str = "",
        quote_impact_usd: float = 0.0,
        note: str = "",
    ) -> bool:
        masked_addr = f"{to_address[:8]}...{to_address[-6:]}" if len(to_address) > 16 else to_address
        _cell_tag = {
            "bot6_ratchet33": "Bot6",
            "bot4_ratchet20": "Bot4",
            "live_bot6_20": "LiveBot6",
            "paper_bot6_20": "PaperM49",
            "paper1_bot6_20": "Paper1M38",
            "paper2_bot6_20": "Paper2M39",
        }
        splits_txt = " + ".join(
            f"{_cell_tag.get(cid, cid)} ${cents / 100:.2f}"
            for cid, cents in cell_splits.items()
        )
        icon = "💸" if status in ("CONFIRMED", "SUBMITTED") else ("🧪" if status == "DRY_RUN" else "⚠️")
        tx_line = f"\nTx       <code>{html.escape(relayer_tx_hash[:18])}...</code>" if relayer_tx_hash else ""
        br_line = f"\nBridge   <code>{html.escape(bridge_deposit_addr[:14])}...</code>" if bridge_deposit_addr else ""
        note_line = f"\nNote     <code>{html.escape(note)}</code>" if note else ""
        msg = "\n".join([
            f"{icon} <b>AUTO-WITHDRAW · BSC USDT</b> · <i>{html.escape(status)}</i>",
            f"<code>IST Day {html.escape(ist_day)} · W35 Skim</code>",
            "",
            "<blockquote>"
            f"Sent     <b>${amount_usd:.2f} pUSD</b> → <code>~${est_output_usd:.2f} USDT (BEP20)</code>\n"
            f"Impact   <code>${quote_impact_usd:.3f}</code> · Dest <code>{html.escape(masked_addr)}</code>\n"
            f"Cells    <code>{html.escape(splits_txt)}</code>"
            f"{tx_line}{br_line}{note_line}"
            "</blockquote>",
        ])
        return self.send_html(msg)

    def send_trade_alert(
        self,
        slug: str,
        side: str,
        price: float,
        shares: float,
        cost_usd: float,
        strategy: str,
        edge: float = 0.0,
    ) -> bool:
        msg = (
            f"🚀 *TRADE ENTERED*\n"
            f"• Market: `{slug}`\n"
            f"• Side: *{side}*\n"
            f"• Price: `{price:.3f}`\n"
            f"• Shares: `{shares:.2f}`\n"
            f"• Cost: `${cost_usd:.2f}`\n"
            f"• Strategy: `{strategy}` (Edge: `{edge:+.3f}`)"
        )
        return self.send_message(msg)

    def send_settlement_alert(
        self,
        slug: str,
        side: str,
        winner: str,
        payout_usd: float,
        pnl_usd: float,
        total_pnl_usd: float,
    ) -> bool:
        emoji = "✅" if winner == side else "❌"
        msg = (
            f"{emoji} *POSITION SETTLED*\n"
            f"• Market: `{slug}`\n"
            f"• Position: *{side}* | Winner: *{winner}*\n"
            f"• Payout: `${payout_usd:.2f}`\n"
            f"• Net PnL: *${pnl_usd:+.2f}*\n"
            f"• Cumulative PnL: *${total_pnl_usd:+.2f}*"
        )
        return self.send_message(msg)

    def send_risk_alert(self, reason: str) -> bool:
        msg = f"⚠️ *RISK CIRCUIT BREAKER TRIGGERED*\n• Reason: `{reason}`"
        return self.send_message(msg)

    def send_crash_alert(self, error_message: str) -> bool:
        msg = f"🚨 *CRITICAL BOT ALERT*\n• Error: `{error_message}`"
        return self.send_message(msg)

    def send_daily_summary(
        self,
        total_trades: int,
        wins: int,
        win_rate: float,
        daily_pnl: float,
    ) -> bool:
        msg = (
            f"📊 *DAILY SUMMARY REPORT*\n"
            f"• Total Trades: `{total_trades}`\n"
            f"• Wins: `{wins}`\n"
            f"• Win Rate: `{win_rate:.1f}%`\n"
            f"• Daily PnL: *${daily_pnl:+.2f}*"
        )
        return self.send_message(msg)
