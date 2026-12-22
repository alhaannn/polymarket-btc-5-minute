"""
Polymarket Chainlink feed client supporting PolyBolt (ws-live-v2) and legacy RTDS payloads.
"""
from __future__ import annotations

import asyncio
from collections import deque
import json
import logging
import os
import time
from typing import Any, Callable, Deque, Dict, Optional, Tuple

import websockets

log = logging.getLogger("polybot.feeds.rtds")


def derive_polybolt_credentials(clob_rest_url: str = "https://clob.polymarket.com") -> Optional[Tuple[str, str, str]]:
    """Returns (api_key, secret, passphrase) from env vars or derived via POLY_PRIVATE_KEY."""
    api_key = os.getenv("CLOB_API_KEY") or ""
    secret = os.getenv("CLOB_SECRET") or ""
    passphrase = os.getenv("CLOB_PASS_PHRASE") or os.getenv("CLOB_PASSPHRASE") or ""
    if api_key and secret and passphrase:
        return api_key, secret, passphrase

    pk = os.getenv("POLY_PRIVATE_KEY")
    if not pk:
        return None

    funder = os.getenv("POLY_FUNDER_ADDRESS") or None
    sig_type = int(os.getenv("POLY_SIG_TYPE", "1"))
    chain_id = int(os.getenv("CHAIN_ID", "137"))

    for mod_name in ("py_clob_client_v2.client", "py_clob_client.client"):
        try:
            mod = __import__(mod_name, fromlist=["ClobClient"])
            client = mod.ClobClient(
                host=clob_rest_url,
                key=pk,
                chain_id=chain_id,
                signature_type=sig_type,
                funder=funder,
            )
            try:
                creds = client.derive_api_key()
            except Exception:
                creds = client.create_or_derive_api_key()
            return creds.api_key, creds.api_secret, creds.api_passphrase
        except Exception:
            continue
    return None


class RTDSFeed:
    """Consumes Chainlink BTC/USD spot and 60s TWAP ticks from Polymarket PolyBolt/RTDS WebSocket."""

    def __init__(
        self,
        ws_url: str = "wss://ws-live-v2.polymarket.com/ws",
        ping_interval_sec: float = 5.0,
        initial_reconnect_delay: float = 1.0,
        max_reconnect_delay: float = 30.0,
        on_tick: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_twap_tick: Optional[Callable[[Dict[str, Any]], None]] = None,
        clob_rest_url: str = "https://clob.polymarket.com",
        chainlink_api_key: Optional[str] = None,
        price_provider: Optional[str] = None,
    ):
        self.ws_url = ws_url
        self.ping_interval_sec = ping_interval_sec
        self.initial_reconnect_delay = initial_reconnect_delay
        self.max_reconnect_delay = max_reconnect_delay
        self.on_tick = on_tick
        self.on_twap_tick = on_twap_tick
        self.clob_rest_url = clob_rest_url
        self.chainlink_api_key = (
            chainlink_api_key
            if chainlink_api_key is not None
            else (os.getenv("CHAINLINK_API_KEY") or os.getenv("POLYBOLT_CHAINLINK_KEY") or "")
        ).strip()
        self.price_provider = (
            (price_provider if price_provider is not None else os.getenv("POLYBOLT_PRICE_PROVIDER", "auto"))
            .strip()
            .lower()
        )

        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._ping_task: Optional[asyncio.Task] = None
        self._active_ws: Any = None
        self._fallback_triggered: bool = False
        self._synthesizing_twap: bool = False
        self.active_provider: str = "chainlink"

        self.last_tick: Optional[Dict[str, Any]] = None
        self.last_twap_tick: Optional[Dict[str, Any]] = None
        self.twap_history: Deque[Tuple[int, float]] = deque(maxlen=1200)
        self._spot_history: Deque[Tuple[int, float]] = deque(maxlen=600)

    @property
    def _is_polybolt(self) -> bool:
        return "ws-live-v2" in self.ws_url

    async def start(self) -> None:
        """Start the background RTDS/PolyBolt connection loop."""
        self._running = True
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        """Stop connection and cleanup."""
        self._running = False
        if self._ping_task and not self._ping_task.done():
            self._ping_task.cancel()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _ping_loop(self, ws: Any) -> None:
        """Keepalive loop sending PING text frames for legacy RTDS."""
        try:
            while self._running:
                await asyncio.sleep(self.ping_interval_sec)
                await ws.send("PING")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.debug("RTDS ping error: %s", e)

    def _build_polybolt_auth_payload(self, creds: Tuple[str, str, str]) -> Dict[str, Any]:
        api_key, secret, passphrase = creds
        payload: Dict[str, Any] = {
            "op": "auth",
            "rid": "auth-1",
            "auth": {"apiKey": api_key, "secret": secret, "passphrase": passphrase},
        }
        if self.chainlink_api_key:
            payload["chainlink_api_key"] = self.chainlink_api_key
        return payload

    def _select_initial_subscriptions(self) -> Tuple[str, bool, list[Dict[str, Any]]]:
        """Select PolyBolt subscriptions based on explicit provider override and Chainlink key presence."""
        pref = self.price_provider or "auto"
        if pref in ("pyth", "binance"):
            return pref, True, [{"channel": "price.crypto", "filter": {"symbol": "btcusd", "provider": pref}}]
        if pref == "chainlink" or self.chainlink_api_key:
            return "chainlink", False, [
                {"channel": "price.crypto", "filter": {"symbol": "btcusd", "provider": "chainlink"}},
                {"channel": "price.crypto.twap", "filter": {"symbol": "btcusd", "window_seconds": 60, "provider": "chainlink"}},
            ]
        return "pyth", True, [{"channel": "price.crypto", "filter": {"symbol": "btcusd", "provider": "pyth"}}]

    async def _subscribe_fallback_pyth(self, ws: Any) -> None:
        try:
            self.active_provider = "pyth"
            self._synthesizing_twap = True
            await ws.send(json.dumps({
                "op": "subscribe",
                "rid": "sub-pyth-fallback",
                "subscriptions": [{"channel": "price.crypto", "filter": {"symbol": "btcusd", "provider": "pyth"}}],
            }))
            log.info("[POLYBOLT_FALLBACK] Subscribed to provider='pyth' (btcusd) with 60s rolling TWAP synthesis")
        except Exception as exc:
            log.warning("PolyBolt Pyth fallback subscribe failed: %s", exc)

    async def _run_loop(self) -> None:
        delay = self.initial_reconnect_delay
        creds: Optional[Tuple[str, str, str]] = None
        while self._running:
            try:
                if self._is_polybolt:
                    if creds is None:
                        creds = await asyncio.to_thread(derive_polybolt_credentials, self.clob_rest_url)
                    if creds is None:
                        log.warning("PolyBolt credentials unavailable (missing POLY_PRIVATE_KEY / CLOB_API_KEY); Chainlink feed paused.")
                        await asyncio.sleep(30.0)
                        continue

                    log.info("Connecting to PolyBolt WebSocket at %s...", self.ws_url)
                    async with websockets.connect(self.ws_url, ping_interval=20, ping_timeout=20) as ws:
                        self._active_ws = ws
                        self._fallback_triggered = False
                        await ws.send(json.dumps(self._build_polybolt_auth_payload(creds)))
                        ack_raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                        ack = json.loads(ack_raw)
                        if ack.get("op") == "error" or ack.get("type") == "error":
                            raise ConnectionError(f"PolyBolt auth failed: {ack}")

                        provider, synth_twap, subs = self._select_initial_subscriptions()
                        self.active_provider = provider
                        self._synthesizing_twap = synth_twap
                        log.info(
                            "Connected & authenticated to PolyBolt WebSocket (provider=%s, synth_twap=%s)",
                            provider,
                            synth_twap,
                        )
                        delay = self.initial_reconnect_delay

                        await ws.send(json.dumps({
                            "op": "subscribe",
                            "rid": "sub-prices-1",
                            "subscriptions": subs,
                        }))

                        async for message in ws:
                            if not self._running:
                                break
                            if not message:
                                continue
                            self._process_message(message)
                else:
                    log.info("Connecting to RTDS WebSocket at %s...", self.ws_url)
                    async with websockets.connect(self.ws_url, ping_interval=None) as ws:
                        log.info("Connected to RTDS WebSocket")
                        delay = self.initial_reconnect_delay

                        sub_msg = {
                            "action": "subscribe",
                            "subscriptions": [
                                {
                                    "topic": "crypto_prices_chainlink",
                                    "type": "update",
                                }
                            ],
                        }
                        await ws.send(json.dumps(sub_msg))

                        self._ping_task = asyncio.create_task(self._ping_loop(ws))

                        async for message in ws:
                            if not self._running:
                                break
                            if not message or message == "PONG":
                                continue

                            self._process_message(message)

            except asyncio.CancelledError:
                break
            except Exception as e:
                if not self._running:
                    break
                log.warning("RTDS/PolyBolt connection error: %s. Reconnecting in %.1fs...", e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2.0, self.max_reconnect_delay)
            finally:
                self._active_ws = None
                if self._ping_task and not self._ping_task.done():
                    self._ping_task.cancel()

    def _record_twap_sample(self, ts_ms: int, price: float) -> None:
        if price > 0 and ts_ms > 0:
            self.twap_history.append((int(ts_ms), float(price)))

    def get_twap_at_timestamp(self, target_ts: float, max_skew_sec: float = 5.0) -> Optional[Tuple[float, float]]:
        """Returns (price, abs_skew_sec) for the 60s TWAP tick closest to target_ts within max_skew_sec."""
        if not self.twap_history:
            return None
        target_ms = int(round(float(target_ts) * 1000.0))
        max_skew_ms = float(max_skew_sec) * 1000.0
        best_dist: Optional[int] = None
        best_after = False
        best_price: Optional[float] = None
        for ts_ms, px in self.twap_history:
            diff = ts_ms - target_ms
            dist = abs(diff)
            if dist > max_skew_ms:
                continue
            is_after = diff >= 0
            if best_dist is None or dist < best_dist or (dist == best_dist and is_after and not best_after):
                best_dist = dist
                best_after = is_after
                best_price = px
        if best_price is None or best_dist is None:
            return None
        return best_price, best_dist / 1000.0

    def _record_spot_for_twap(self, ts_ms: int, price: float) -> Optional[float]:
        """Record spot sample and compute 60-second rolling TWAP when official TWAP stream is absent."""
        if price <= 0 or ts_ms <= 0:
            return None
        self._spot_history.append((int(ts_ms), float(price)))
        cutoff = int(ts_ms) - 60000
        win = [px for t, px in self._spot_history if cutoff <= t <= int(ts_ms)]
        if not win:
            return None
        return sum(win) / len(win)

    def _emit_tick(self, feed_name: str, price: float, ts_ms: int, recv_ms: int, raw: Any) -> None:
        if price <= 0:
            return
        tick = {
            "received_at_ms": recv_ms,
            "timestamp_ms": ts_ms,
            "feed": feed_name,
            "price": price,
            "raw": raw,
        }
        if feed_name == "chainlink_twap":
            self._record_twap_sample(ts_ms, price)
            self.last_twap_tick = tick
            if self.on_twap_tick:
                self.on_twap_tick(tick)
        else:
            self.last_tick = tick
            if self.on_tick:
                self.on_tick(tick)

    def _process_message(self, message: str) -> None:
        try:
            recv_ms = int(time.time() * 1000)
            data = json.loads(message)
            if not isinstance(data, dict):
                return

            # PolyBolt envelope (v1 with channel)
            channel = data.get("channel")
            if channel:
                op = data.get("op")
                if op == "error":
                    log.warning("PolyBolt error on %s: %s", channel, data)
                    code = str(data.get("code") or "")
                    if code in ("chainlink_key_required", "chainlink_not_entitled") and not self._fallback_triggered:
                        self._fallback_triggered = True
                        if self._active_ws is not None:
                            try:
                                loop = asyncio.get_running_loop()
                                loop.create_task(self._subscribe_fallback_pyth(self._active_ws))
                            except RuntimeError:
                                pass
                    return
                if op in ("authed", "subscribed", "pong"):
                    if op == "subscribed" and data.get("provider"):
                        self.active_provider = str(data["provider"]).lower()
                        if self.active_provider in ("pyth", "binance"):
                            self._synthesizing_twap = True
                    return
                if channel not in ("price.crypto", "price.crypto.twap"):
                    return

                payload = data.get("payload")
                if not isinstance(payload, dict):
                    return

                feed_name = "chainlink_twap" if channel == "price.crypto.twap" else "chainlink"
                # Snapshot delivers {"data": [...]}; seed history buffer then emit latest sample
                if data.get("snapshot") and isinstance(payload.get("data"), list) and payload["data"]:
                    latest_twap: Optional[Tuple[int, float]] = None
                    for item in payload["data"]:
                        if not isinstance(item, dict):
                            continue
                        s_price = float(item.get("full_accuracy_value") or item.get("value") or 0.0)
                        s_ts = int(item.get("timestamp") or data.get("ts") or recv_ms)
                        if feed_name == "chainlink_twap":
                            self._record_twap_sample(s_ts, s_price)
                        elif self._synthesizing_twap and s_price > 0:
                            tw = self._record_spot_for_twap(s_ts, s_price)
                            if tw is not None:
                                self._record_twap_sample(s_ts, tw)
                                latest_twap = (s_ts, tw)
                    latest = payload["data"][-1]
                    price = float(latest.get("full_accuracy_value") or latest.get("value") or 0.0)
                    ts_ms = int(latest.get("timestamp") or data.get("ts") or recv_ms)
                    self._emit_tick(feed_name, price, ts_ms, recv_ms, data)
                    if feed_name == "chainlink" and latest_twap is not None:
                        self._emit_tick("chainlink_twap", latest_twap[1], latest_twap[0], recv_ms, {"synthesized_from": self.active_provider})
                    return

                symbol = str(payload.get("symbol", "")).lower()
                if symbol and symbol != "btcusd":
                    return
                source = str(payload.get("source") or "").lower()
                if source == "chainlink" and channel == "price.crypto.twap":
                    self._synthesizing_twap = False
                price = float(payload.get("full_accuracy_value") or payload.get("value") or 0.0)
                ts_ms = int(payload.get("timestamp") or data.get("ts") or recv_ms)
                self._emit_tick(feed_name, price, ts_ms, recv_ms, data)
                if feed_name == "chainlink" and (self._synthesizing_twap or source == "pyth"):
                    tw = self._record_spot_for_twap(ts_ms, price)
                    if tw is not None:
                        self._emit_tick("chainlink_twap", tw, ts_ms, recv_ms, {"synthesized_from": source or self.active_provider})
                return

            # Legacy RTDS payload
            payload = data.get("payload", {})
            if isinstance(payload, dict):
                symbol = str(payload.get("symbol", "")).lower()
                if symbol == "btc/usd":
                    price = float(payload.get("value", 0.0))
                    ts_ms = int(payload.get("timestamp", recv_ms))
                    self._emit_tick("chainlink", price, ts_ms, recv_ms, data)
        except Exception as e:
            log.debug("Error processing RTDS/PolyBolt message: %s", e)
