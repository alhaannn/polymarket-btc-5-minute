# Automated Polymarket Auto-Withdrawal Blueprint (`widhrawal.md`)

> **Status:** Researched & verified on Polygon Mainnet (`Chain ID 137`), EC2 (`3.252.144.120`), and Polymarket V2 APIs (`2026-12-29`). **Not deployed yet** — preserved here as the complete zero-human-intervention implementation spec when we deploy the next Bot architecture.

---

## 1. Verified On-Chain Reality of Our Live Account

Before writing any code, on-chain queries against `https://polygon-bor-rpc.publicnode.com` and `py_clob_client_v2` proved four critical facts that prevent silent failures:

| Component | Verified Address / Value | Implication |
|---|---|---|
| **Wallet Type (`POLY_SIG_TYPE=3`)** | Funder **`0x5923CFc24AA6f876f27bc9257890126a8c3E72B6`** (code len `294`, `nonce = 7`) | **Polymarket Protocol V2 `DepositWallet`** Beacon Proxy — **NOT** a Gnosis Safe (`POLY_SIG_TYPE=2`). |
| **Owner EOA (`owner()`)** | Signer **`0x284f018FfF5B0Ec392440693eB30d13ae5f2604F`** | Controls the `DepositWallet`. Currently holds **`0.000000 POL`** gas. |
| **Factory & Impls** | Factory `0x00000000000Fb5C9ADea0298D729A0CB3823Cc07` (impl `0x528cc05efac2b0d255e423272187efd41248abd7`) · Wallet impl `0x58ca52ebe0dadfdf531cde7062e76746de4db1eb` | EIP-712 domain: `name="DepositWallet"`, `version="1"`, `chainId=137`, `Call(address target,uint256 value,bytes data)` (`84fa2cf05cd88e992eae77e851af68a4ee278dcff6ef504e487a55b3baadfbe5`). |
| **Execution Gating (RPC Proven)** | `DepositWallet.execute(...)` (`0xe8c8bf64`) → **`OnlyFactory()` (`0x0c6d42ae`)**; `withdrawERC20(...)` (`0x44004cc1`) → **`NotPaused()` (`0x6cd60201`)**; `Factory.isOperator(owner)` = `0` | Direct EOA on-chain calls fail cleanly by design. Normal live transfers **must** go through **Polymarket's gasless Relayer V2 (`relayer-v2.polymarket.com`)** (`0.00 POL` needed). |
| **Collateral Token** | **`pUSD`** `0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB` (`6` decimals, balance `$21.159600`) | `USDC.e` (`0x2791...`) = `$0.00`; Native `USDC` (`0x3c49...`) = `$0.00`. **Never send raw `pUSD` to a CEX** (Binance/Bybit/CoinDCX/OKX/Coinbase) — convert via Bridge first! |

---

## 2. Two-Stage Zero-Human-Intervention Pipeline (`pUSD` → Native `USDC`)

### Stage A — Convert & Route via Polymarket Bridge API (`https://bridge.polymarket.com`)
- **Verified Live (`GET /supported-assets`, `POST /quote`):**
  - `minCheckoutUsd = $2.00` on Polygon (`USDC` / `pUSD`).
  - `POST /quote` (`10.00 pUSD` → Polygon Native `USDC` `0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359`): **`appFeeUsd = $0.00`**, `gasUsd ≈ $0.018`, `estOutput ≈ $9.9978`, `estCheckoutTimeMs ≈ 26,500 ms` (`~26.5s`).
  - Supports destination chains: **Polygon (`137`), Arbitrum (`42161`), Base (`8453`), Optimism (`10`), Ethereum (`1`), Solana**, etc.
- **Flow:**
  1. Call `POST https://bridge.polymarket.com/quote` and assert `totalImpactUsd` / fee is within safety cap (e.g. `<= max($0.50, 2% of payout)`).
  2. Call `POST https://bridge.polymarket.com/withdraw` with:
     - `address`: funder `0x5923CFc24AA6f876f27bc9257890126a8c3E72B6`
     - `toChainId` / `toTokenAddress`: target chain + **Native `USDC`** (`0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359` on Polygon)
     - `amount`: raw 6-decimal base units (`int(round(usd * 1_000_000))`)
     - `recipientAddr` / `toAddress`: user's destination wallet address
  3. Response returns a unique bridge deposit address (`evm` address) expecting that `pUSD` transfer.

### Stage B — Execute Gasless `pUSD.transfer(...)` via Polymarket Relayer V2 (`https://relayer-v2.polymarket.com`)
- **Packages:** `py-builder-relayer-client` + `py-builder-signing-sdk` (alongside already-installed `eth_account`, `eth_abi`, `py_clob_client_v2`).
- **Builder Auth Credentials (`POLY_BUILDER_API_KEY`, `POLY_BUILDER_SECRET`, `POLY_BUILDER_PASSPHRASE` in `.env`):**
  - Generated programmatically via `py_clob_client_v2`'s `client.create_builder_api_key()` or from `https://polymarket.com/settings?tab=builder` (`100` gasless txs/day limit on unverified profiles).
- **Verified Endpoint Parity:** `GET https://relayer-v2.polymarket.com/nonce?address=0x284f018FfF5B0Ec392440693eB30d13ae5f2604F&type=WALLET` already returns `{"nonce":"7"}`, matching on-chain `DepositWallet.nonce()`.
- **Execution:**
  1. Encode `ERC-20 transfer(address bridgeDepositAddr, uint256 rawAmount)` (`0xa9059cbb...`) targeting `pUSD` (`0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB`).
  2. Wrap in a `DepositWalletCall` and submit via `RelayClient.execute_deposit_wallet_batch(...)` (`type = "WALLET"`).
  3. Poll `relayer-v2` receipt + `GET https://bridge.polymarket.com/status/<bridgeDepositAddr>` until confirmed.

---

## 3. CapitalManager, Sprint, Risk & Accounting Guardrails

Never let `sync_live_wallet_balance()` misinterpret an automated withdrawal as a trading loss:

1. **Trigger Window (`00:00 IST` Daily Rollover or Sweep):**
   - Only fires when `AUTO_WITHDRAW_ENABLED=true`, `open_positions == 0`, no pending order is in flight, and `sprint_active == False` (or Sprint explicitly completed).
   - Evaluates configured skim policy (e.g. `W35_From20`: **`35%` of positive IST-day realized profit** whenever `total_equity >= $20.00`, keeping `65%` compounding).
   - Clamps payout so `total_equity_after >= reserve_floor_usd` (`$20.00`), enforces `payout >= $2.00` (`minCheckoutUsd` on Bridge — smaller amounts accumulate untouched until `>= $2.00`), and enforces a hard `AUTO_WITHDRAW_MAX_DAILY_USD` cap.
2. **Idempotent Two-Phase SQLite Lock (`live_ledger.db`):**
   - Before broadcasting, write `WITHDRAWAL_PENDING` (unique daily `idempotency_key = f"autowd-{ist_day}"`) so container restarts never double-send.
   - Immediately deduct `payout_usd` from `CapitalManager` (`Active`/`Protected` rebalanced cleanly for the Bot's ratio, e.g. `33/67` or `20/80`) **before** wallet balance polling runs, so `Total Equity` & `C08` EMA track **trading PnL cleanly**, while dashboard shows **Cumulative Withdrawn Cash**.
3. **One-Time Account Prerequisite:**
   - Destination address (`AUTO_WITHDRAW_TO_ADDRESS`, `AUTO_WITHDRAW_CHAIN_ID`, `AUTO_WITHDRAW_TOKEN_ADDRESS`) stored in `.env`.
   - If Polymarket's optional **48-hour withdrawal whitelist** is enabled under `polymarket.com → Settings → Account`, the destination address must be added once in the UI (`48h` email lock cannot be bypassed via API).

---

## 4. Proposed Code Modules (When Ready to Build)

- `polybot/config.py`: `AutoWithdrawConfig` (`enabled`, `to_address`, `to_chain_id`, `to_token_address`, `skim_pct`, `reserve_floor_usd`, `min_withdraw_usd=2.0`, `max_daily_usd`, `wait_for_sprint_done=True`).
- `polybot/execution/withdraw.py`: `PolymarketBridgeClient` (`/quote`, `/withdraw`, `/status`) + `DepositWalletRelayerClient` (`py-builder-relayer-client` `type="WALLET"` wrapper) + full dry-run verification mode.
- `polybot/capital/manager.py` & `polybot/capital/ledger.py`: `TransactionType.WITHDRAWAL`, `record_external_withdrawal(...)`, and daily skim scheduler integrated with Bot 6 / Bot 4 midnight rebalance.
- `polybot/main.py` + `polybot/monitor.py` + Dashboard (`app.js`): `00:00 IST` zero-position withdrawal hook, Telegram withdrawal confirmation alert, and Workstation **Total Withdrawn** KPI pill.
