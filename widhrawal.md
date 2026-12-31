# Automated Polymarket Auto-Withdrawal (`widhrawal.md`)

> **Status:** **LIVE & VERIFIED END-TO-END IN PRODUCTION (`2026-12-31 00:00 IST`)** — First automated `00:00 IST` `W35` payout (`$2.23 pUSD` → **`~$2.2028 BSC BEP20 USDT`**) executed zero-touch via Bridge + Relayer V2 and **confirmed received in Binance**.

---

## 1. Verified On-Chain Reality (`POLY_SIG_TYPE=3`)

| Component | Verified Value | Implication |
|---|---|---|
| **Wallet (`DepositWallet` Beacon Proxy)** | `0x5923CFc24AA6f876f27bc9257890126a8c3E72B6` | `POLY_SIG_TYPE=3`, **NOT** Gnosis Safe (`2`). Factory: `0x00000000000Fb5C9ADea0298D729A0CB3823Cc07`. |
| **Owner EOA** | `0x284f018FfF5B0Ec392440693eB30d13ae5f2604F` | Holds `0.00 POL` gas; direct `execute()`/`withdrawERC20()` fail (`OnlyFactory`/`NotPaused`). Transfers must use **Relayer V2** (`type="WALLET"`). |
| **Collateral Token** | **`pUSD`** `0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB` (`6` dec) | Never send raw `pUSD` to a CEX — convert via Polymarket Bridge first. |

---

## 2. Two-Stage Zero-Touch Pipeline & Safeguards

1. **Polymarket Bridge (`https://bridge.polymarket.com`):**
   - `POST /quote` checks fee/impact cap (`minCheckoutUsd = $2.00`); `POST /withdraw` creates an EVM deposit address routing **`pUSD` → BSC (`56`) BEP20 `USDT`** (`0x55d398326f99059fF775485246999027B3197955`).
2. **Gasless Relayer V2 (`https://relayer-v2.polymarket.com`):**
   - Uses `py-builder-relayer-client` + `py-builder-signing-sdk` + Builder creds (`POLY_BUILDER_*` derived via `ensure_builder_api_creds`) to encode `pUSD.transfer(bridgeDepositAddr, amount)` inside `DepositWalletCall` (`0.00 POL` gas), polling Relayer + Bridge status until settled.
3. **Accounting & Safety Rules (`polybot/execution/withdraw.py` + `polybot/capital/live_cells.py`):**
   - Fires only at **`00:00 IST`** flat rollover (`open_positions == 0`, no sprint active).
   - Evaluates `W35` (**`35%` of positive IST-day profit** per eligible cell `bot6_ratchet33` & `bot4_ratchet20` above `$10.00` cell floor; `baseline_m08` compounds untouched). Sub-`$2.00` amounts accumulate in `pending_withdraw_cents` until combined `>= $2.00`.
   - Two-phase SQLite lock (`autowd-{ist_day}` in `live_withdrawals`) prevents duplicate sends across restarts and adjusts Cell `Active`/`Protected` balances *before* wallet sync so ROI & `C08` EMA never misread payouts as losses.
   - Destination whitelist under `polymarket.com → Settings → Account` is optional (currently disabled; if enabled, requires 1-time 48h allowlist wait).

---

## 3. Production Modules & First Verified Payout Receipt

- **Code:** `polybot/config.py` (`AutoWithdrawConfig`), `polybot/execution/withdraw.py` (`PolymarketBridgeClient`, `DepositWalletRelayerClient`, `AutoWithdrawExecutor`), `polybot/capital/live_cells.py`, `polybot/main.py`, `scripts/telegram_commander.py` (`/withdrawals`).
- **First Live Execution (`2026-12-31 00:00:00 IST`):**
  - `withdrawal_id`: `wd-2026-12-30-7b04a136` (`$2.23 pUSD` = `bot6 $1.41 + bot4 $0.82`)
  - Bridge impact `$0.0268` → **`$2.2028 BEP20 USDT`** on BSC (`56`) → `0x12d6...94ef` (**confirmed in Binance**)
  - Relayer tx: `0x3ea499e344998083eeef8b5a5ed941e75bd848d75d87e4a108a94074af61a2b3` (`0.00 POL` gas)
  - Post-withdrawal cells: `bot6 $12.61` (`$4.20/$8.41`), `bot4 $11.53` (`$2.31/$9.22`), `baseline_m08 $2.12` (combined `$26.26`).
