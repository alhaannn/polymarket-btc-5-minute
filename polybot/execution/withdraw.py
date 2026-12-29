"""
Automated Polymarket pUSD -> Destination Chain (default: BSC BEP20 USDT)
Withdrawal Pipeline via Polymarket Bridge API + Gasless Relayer V2 (`DepositWallet`).

Zero native POL required: `DepositWallet` transactions are relayed gaslessly via
`https://relayer-v2.polymarket.com` using Builder API L2 credentials, and Polymarket
Bridge (`https://bridge.polymarket.com`) swaps/bridges Polygon `pUSD` (`6` decimals)
into BEP20 `USDT` (`0x55d398326f99059fF775485246999027B3197955`) on BNB Smart Chain (`56`).
"""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

log = logging.getLogger("polybot.execution.withdraw")

POLYGON_CHAIN_ID = 137
POLYGON_PUSD_ADDRESS = "0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB"
BSC_CHAIN_ID = "56"
BSC_USDT_ADDRESS = "0x55d398326f99059fF775485246999027B3197955"

DEFAULT_BRIDGE_URL = "https://bridge.polymarket.com"
DEFAULT_RELAYER_URL = "https://relayer-v2.polymarket.com"

_EVM_ADDR_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
_BLOCKED_DESTINATIONS = {
    "0x0000000000000000000000000000000000000000",
    "0x000000000000000000000000000000000000dead",
}


def validate_evm_address(addr: str) -> str:
    """Validate and return a clean 42-char EVM address, rejecting empty/burn targets."""
    cleaned = str(addr or "").strip()
    if not _EVM_ADDR_RE.match(cleaned):
        raise ValueError(f"Invalid EVM address: {cleaned!r}")
    if cleaned.lower() in _BLOCKED_DESTINATIONS:
        raise ValueError(f"Refusing blocked/burn destination address: {cleaned}")
    return cleaned


def encode_erc20_transfer(to_address: str, raw_amount: int) -> str:
    """Encode ABI calldata for ERC-20 `transfer(address,uint256)` (`0xa9059cbb`)."""
    dest = validate_evm_address(to_address)[2:].lower().rjust(64, "0")
    amt = int(raw_amount)
    if amt <= 0:
        raise ValueError(f"ERC-20 transfer amount must be > 0 (got {amt})")
    return f"0xa9059cbb{dest}{amt:064x}"


@dataclass(frozen=True)
class BridgeQuote:
    quote_id: str
    input_usd: float
    est_output_usd: float
    min_received_usd: float
    total_impact_usd: float
    app_fee_usd: float
    gas_usd: float
    est_checkout_ms: int
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BridgeDepositTicket:
    evm_address: str
    raw_addresses: Dict[str, Any]
    note: str = ""
    warnings: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class WithdrawalExecutionResult:
    status: str  # "DRY_RUN" | "SUBMITTED" | "CONFIRMED" | "FAILED" | "NEEDS_MANUAL_CHECK"
    amount_usd: float
    est_output_usd: float = 0.0
    quote_impact_usd: float = 0.0
    bridge_deposit_addr: str = ""
    relayer_tx_id: str = ""
    relayer_tx_hash: str = ""
    bridge_status: str = ""
    tx_broadcast: bool = False
    error: str = ""


class PolymarketBridgeClient:
    """HTTP client for Polymarket Cross-Chain Bridge API (`https://bridge.polymarket.com`)."""

    def __init__(
        self,
        base_url: str = DEFAULT_BRIDGE_URL,
        session: Optional[requests.Session] = None,
        builder_code: str = "",
        timeout_sec: float = 12.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = float(timeout_sec)
        self.builder_code = builder_code.strip()
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "Mozilla/5.0")
        self.session.headers.setdefault("Accept", "application/json")
        if self.builder_code:
            self.session.headers["X-Builder-Code"] = self.builder_code

    def get_quote(
        self,
        amount_usd: float,
        recipient_address: str,
        to_chain_id: str = BSC_CHAIN_ID,
        to_token_address: str = BSC_USDT_ADDRESS,
        from_chain_id: str = str(POLYGON_CHAIN_ID),
        from_token_address: str = POLYGON_PUSD_ADDRESS,
    ) -> BridgeQuote:
        dest = validate_evm_address(recipient_address)
        raw_units = str(int(round(float(amount_usd) * 1_000_000)))
        if int(raw_units) <= 0:
            raise ValueError("Quote amount must be positive")
        payload = {
            "fromAmountBaseUnit": raw_units,
            "fromChainId": str(from_chain_id),
            "fromTokenAddress": str(from_token_address),
            "toChainId": str(to_chain_id),
            "toTokenAddress": validate_evm_address(to_token_address),
            "recipientAddress": dest,
        }
        resp = self.session.post(f"{self.base_url}/quote", json=payload, timeout=self.timeout_sec)
        if resp.status_code >= 400:
            raise RuntimeError(f"Bridge /quote HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        fees = data.get("estFeeBreakdown") or {}
        return BridgeQuote(
            quote_id=str(data.get("quoteId") or ""),
            input_usd=float(data.get("estInputUsd") or amount_usd),
            est_output_usd=float(data.get("estOutputUsd") or 0.0),
            min_received_usd=float(fees.get("minReceived") or 0.0),
            total_impact_usd=float(fees.get("totalImpactUsd") or 0.0),
            app_fee_usd=float(fees.get("appFeeUsd") or 0.0),
            gas_usd=float(fees.get("gasUsd") or 0.0),
            est_checkout_ms=int(data.get("estCheckoutTimeMs") or 0),
            raw=data,
        )

    def create_withdrawal_address(
        self,
        funder_address: str,
        recipient_address: str,
        to_chain_id: str = BSC_CHAIN_ID,
        to_token_address: str = BSC_USDT_ADDRESS,
    ) -> BridgeDepositTicket:
        funder = validate_evm_address(funder_address)
        dest = validate_evm_address(recipient_address)
        payload = {
            "address": funder,
            "toChainId": str(to_chain_id),
            "toTokenAddress": validate_evm_address(to_token_address),
            "recipientAddr": dest,
        }
        resp = self.session.post(f"{self.base_url}/withdraw", json=payload, timeout=self.timeout_sec)
        if resp.status_code >= 400:
            raise RuntimeError(f"Bridge /withdraw HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        addrs = data.get("address") or {}
        evm = validate_evm_address(str(addrs.get("evm") or ""))
        return BridgeDepositTicket(
            evm_address=evm,
            raw_addresses=addrs,
            note=str(data.get("note") or ""),
            warnings=list(data.get("warnings") or []),
        )

    def get_status(self, deposit_address: str) -> Dict[str, Any]:
        addr = validate_evm_address(deposit_address)
        resp = self.session.get(f"{self.base_url}/status/{addr}", timeout=self.timeout_sec)
        if resp.status_code >= 400:
            raise RuntimeError(f"Bridge /status HTTP {resp.status_code}: {resp.text[:300]}")
        return dict(resp.json())


class DepositWalletRelayerClient:
    """Submits gasless DepositWallet ERC-20 transfers via `relayer-v2.polymarket.com`."""

    def __init__(
        self,
        relayer_url: str = DEFAULT_RELAYER_URL,
        chain_id: int = POLYGON_CHAIN_ID,
        private_key: str = "",
        builder_key: str = "",
        builder_secret: str = "",
        builder_passphrase: str = "",
        rpc_url: Optional[str] = None,
        relay_factory: Optional[Callable[[], Any]] = None,
    ):
        self.relayer_url = relayer_url.rstrip("/")
        self.chain_id = int(chain_id)
        self.private_key = private_key
        self.builder_key = builder_key
        self.builder_secret = builder_secret
        self.builder_passphrase = builder_passphrase
        self.rpc_url = rpc_url
        self._relay_factory = relay_factory

    def _build_relay(self) -> Any:
        if self._relay_factory is not None:
            return self._relay_factory()
        if not self.private_key:
            raise ValueError("POLY_PRIVATE_KEY is required for Relayer V2 execution.")
        if not (self.builder_key and self.builder_secret and self.builder_passphrase):
            raise ValueError(
                "Builder API credentials (POLY_BUILDER_API_KEY, POLY_BUILDER_SECRET, "
                "POLY_BUILDER_PASSPHRASE) are required for gasless Relayer V2 execution."
            )
        from py_builder_relayer_client.client import RelayClient
        from py_builder_signing_sdk.config import BuilderApiKeyCreds, BuilderConfig

        builder_cfg = BuilderConfig(
            local_builder_creds=BuilderApiKeyCreds(
                key=self.builder_key,
                secret=self.builder_secret,
                passphrase=self.builder_passphrase,
            )
        )
        return RelayClient(
            relayer_url=self.relayer_url,
            chain_id=self.chain_id,
            private_key=self.private_key,
            builder_config=builder_cfg,
            rpc_url=self.rpc_url,
        )

    def transfer_pusd(
        self,
        funder_address: str,
        bridge_deposit_addr: str,
        amount_usd: float,
        wait_confirm: bool = True,
        deadline_sec: int = 300,
    ) -> Dict[str, Any]:
        """Execute gasless `pUSD.transfer(bridge_deposit_addr, raw_units)` via `DepositWallet`."""
        from py_builder_relayer_client.models import DepositWalletCall, RelayerTransactionState

        funder = validate_evm_address(funder_address)
        deposit = validate_evm_address(bridge_deposit_addr)
        raw_units = int(round(float(amount_usd) * 1_000_000))
        if raw_units <= 0:
            raise ValueError("Transfer amount must be > 0")

        relay = self._build_relay()
        expected = relay.get_expected_deposit_wallet()
        if str(expected).lower() != funder.lower():
            raise RuntimeError(
                f"Funder mismatch: derived DepositWallet {expected} != POLY_FUNDER_ADDRESS {funder}"
            )
        signer_addr = relay.signer.address()
        nonce_resp = relay.get_nonce(signer_addr, "WALLET")
        nonce = str(nonce_resp.get("nonce") if isinstance(nonce_resp, dict) else nonce_resp)
        deadline = str(int(time.time()) + max(60, int(deadline_sec)))
        calldata = encode_erc20_transfer(deposit, raw_units)

        resp = relay.execute_deposit_wallet_batch(
            calls=[DepositWalletCall(target=POLYGON_PUSD_ADDRESS, value="0", data=calldata)],
            wallet_address=funder,
            nonce=nonce,
            deadline=deadline,
        )
        tx_id = str(getattr(resp, "transaction_id", "") or "")
        tx_hash = str(getattr(resp, "transaction_hash", "") or "")
        state = "SUBMITTED"
        if wait_confirm and tx_id:
            try:
                polled = relay.poll_until_state(
                    tx_id,
                    [
                        RelayerTransactionState.STATE_CONFIRMED.value,
                        RelayerTransactionState.STATE_MINED.value,
                        RelayerTransactionState.STATE_EXECUTED.value,
                    ],
                    RelayerTransactionState.STATE_FAILED.value,
                    max_polls=20,
                    poll_frequency=2,
                )
                if isinstance(polled, dict):
                    tx_hash = str(polled.get("transactionHash") or tx_hash)
                    state = str(polled.get("state") or "CONFIRMED")
                else:
                    state = "CONFIRMED"
            except Exception as exc:
                log.warning("Relayer poll_until_state notice (tx_id=%s already broadcast): %s", tx_id, exc)

        return {
            "transaction_id": tx_id,
            "transaction_hash": tx_hash,
            "state": state,
            "tx_broadcast": bool(tx_id or tx_hash),
        }


class AutoWithdrawExecutor:
    """Validates policy guards, quotes Bridge impact, and submits gasless BSC USDT payouts."""

    def __init__(
        self,
        *,
        to_address: str,
        funder_address: str,
        to_chain_id: str = BSC_CHAIN_ID,
        to_token_address: str = BSC_USDT_ADDRESS,
        min_withdraw_usd: float = 2.00,
        max_daily_usd: float = 250.00,
        max_impact_pct: float = 0.03,
        max_impact_floor_usd: float = 0.50,
        dry_run: bool = True,
        bridge: Optional[PolymarketBridgeClient] = None,
        relayer: Optional[DepositWalletRelayerClient] = None,
    ):
        self.to_address = str(to_address or "").strip()
        self.funder_address = str(funder_address or "").strip()
        self.to_chain_id = str(to_chain_id or BSC_CHAIN_ID)
        self.to_token_address = str(to_token_address or BSC_USDT_ADDRESS)
        self.min_withdraw_usd = float(min_withdraw_usd)
        self.max_daily_usd = float(max_daily_usd)
        self.max_impact_pct = float(max_impact_pct)
        self.max_impact_floor_usd = float(max_impact_floor_usd)
        self.dry_run = bool(dry_run)
        self.bridge = bridge or PolymarketBridgeClient()
        self.relayer = relayer

    def execute(self, amount_usd: float, wait_bridge_poll: bool = True) -> WithdrawalExecutionResult:
        amt = round(float(amount_usd), 2)
        if amt < self.min_withdraw_usd - 1e-9:
            return WithdrawalExecutionResult(
                status="FAILED",
                amount_usd=amt,
                error=f"Amount ${amt:.2f} below Bridge minCheckoutUsd ${self.min_withdraw_usd:.2f}",
            )
        if amt > self.max_daily_usd + 1e-9:
            return WithdrawalExecutionResult(
                status="FAILED",
                amount_usd=amt,
                error=f"Amount ${amt:.2f} exceeds AUTO_WITHDRAW_MAX_DAILY_USD ${self.max_daily_usd:.2f}",
            )
        try:
            dest = validate_evm_address(self.to_address)
            funder = validate_evm_address(self.funder_address)
        except ValueError as exc:
            return WithdrawalExecutionResult(status="FAILED", amount_usd=amt, error=str(exc))

        try:
            quote = self.bridge.get_quote(
                amount_usd=amt,
                recipient_address=dest,
                to_chain_id=self.to_chain_id,
                to_token_address=self.to_token_address,
            )
        except Exception as exc:
            return WithdrawalExecutionResult(status="FAILED", amount_usd=amt, error=f"Bridge quote failed: {exc}")

        impact_cap = max(self.max_impact_floor_usd, amt * self.max_impact_pct)
        if quote.total_impact_usd > impact_cap:
            return WithdrawalExecutionResult(
                status="FAILED",
                amount_usd=amt,
                est_output_usd=quote.est_output_usd,
                quote_impact_usd=quote.total_impact_usd,
                error=f"Bridge impact ${quote.total_impact_usd:.4f} exceeds safety cap ${impact_cap:.2f}",
            )

        if self.dry_run:
            return WithdrawalExecutionResult(
                status="DRY_RUN",
                amount_usd=amt,
                est_output_usd=quote.est_output_usd,
                quote_impact_usd=quote.total_impact_usd,
                bridge_status="DRY_RUN_SIMULATED",
                tx_broadcast=False,
            )

        if self.relayer is None:
            return WithdrawalExecutionResult(
                status="FAILED",
                amount_usd=amt,
                est_output_usd=quote.est_output_usd,
                quote_impact_usd=quote.total_impact_usd,
                error="Relayer client not initialized",
            )

        try:
            ticket = self.bridge.create_withdrawal_address(
                funder_address=funder,
                recipient_address=dest,
                to_chain_id=self.to_chain_id,
                to_token_address=self.to_token_address,
            )
        except Exception as exc:
            return WithdrawalExecutionResult(
                status="FAILED",
                amount_usd=amt,
                est_output_usd=quote.est_output_usd,
                quote_impact_usd=quote.total_impact_usd,
                error=f"Bridge /withdraw ticket failed before broadcast: {exc}",
            )

        try:
            relay_res = self.relayer.transfer_pusd(
                funder_address=funder,
                bridge_deposit_addr=ticket.evm_address,
                amount_usd=amt,
                wait_confirm=True,
            )
        except Exception as exc:
            return WithdrawalExecutionResult(
                status="FAILED",
                amount_usd=amt,
                est_output_usd=quote.est_output_usd,
                quote_impact_usd=quote.total_impact_usd,
                bridge_deposit_addr=ticket.evm_address,
                tx_broadcast=False,
                error=f"Relayer submission failed: {exc}",
            )

        tx_id = str(relay_res.get("transaction_id") or "")
        tx_hash = str(relay_res.get("transaction_hash") or "")
        tx_broadcast = bool(relay_res.get("tx_broadcast", bool(tx_id or tx_hash)))
        bridge_st = "PENDING"
        if wait_bridge_poll and tx_broadcast:
            for _ in range(4):
                try:
                    st_resp = self.bridge.get_status(ticket.evm_address)
                    txs = st_resp.get("transactions") or []
                    if txs:
                        bridge_st = str(txs[0].get("status") or "PROCESSING")
                        if "COMPLET" in bridge_st.upper() or "SUCCESS" in bridge_st.upper():
                            break
                except Exception:
                    pass
                time.sleep(1.5)

        final_status = "CONFIRMED" if ("COMPLET" in bridge_st.upper() or "SUCCESS" in bridge_st.upper() or relay_res.get("state") in ("STATE_CONFIRMED", "CONFIRMED")) else "SUBMITTED"
        return WithdrawalExecutionResult(
            status=final_status,
            amount_usd=amt,
            est_output_usd=quote.est_output_usd,
            quote_impact_usd=quote.total_impact_usd,
            bridge_deposit_addr=ticket.evm_address,
            relayer_tx_id=tx_id,
            relayer_tx_hash=tx_hash,
            bridge_status=bridge_st,
            tx_broadcast=tx_broadcast,
        )


def ensure_builder_api_creds(clob_client: Any, env_path: Optional[Path] = None) -> Tuple[str, str, str]:
    """Return existing Builder API creds from env or create once via CLOB L2 auth cleanly."""
    key = os.getenv("POLY_BUILDER_API_KEY", "").strip()
    sec = os.getenv("POLY_BUILDER_SECRET", "").strip()
    pas = os.getenv("POLY_BUILDER_PASSPHRASE", "").strip()
    if key and sec and pas:
        return key, sec, pas

    resp = clob_client.create_builder_api_key()
    if not isinstance(resp, dict):
        raise RuntimeError(f"Unexpected create_builder_api_key response: {type(resp).__name__}")
    key = str(resp.get("key") or resp.get("apiKey") or "").strip()
    sec = str(resp.get("secret") or "").strip()
    pas = str(resp.get("passphrase") or "").strip()
    if not (key and sec and pas):
        raise RuntimeError("CLOB create_builder_api_key response missing credentials")

    os.environ["POLY_BUILDER_API_KEY"] = key
    os.environ["POLY_BUILDER_SECRET"] = sec
    os.environ["POLY_BUILDER_PASSPHRASE"] = pas

    if env_path is not None and env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
        updates = {
            "POLY_BUILDER_API_KEY": key,
            "POLY_BUILDER_SECRET": sec,
            "POLY_BUILDER_PASSPHRASE": pas,
        }
        seen = set()
        out: List[str] = []
        for raw in lines:
            if "=" in raw and not raw.lstrip().startswith("#"):
                k = raw.split("=", 1)[0].strip()
                if k in updates:
                    out.append(f"{k}={updates[k]}")
                    seen.add(k)
                    continue
            out.append(raw)
        for k, v in updates.items():
            if k not in seen:
                out.append(f"{k}={v}")
        env_path.write_text("\n".join(out) + "\n", encoding="utf-8")

    return key, sec, pas
