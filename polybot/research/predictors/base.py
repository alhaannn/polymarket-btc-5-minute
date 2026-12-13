"""
Unified Causal Predictor Interface & Shared Math Helpers (`M01-M30`).
"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from polybot.execution.fees import calculate_polymarket_5m_crypto_fee
from polybot.model import ProbabilityModel
from polybot.research.features.pipeline import FeatureSnapshot
from polybot.research.features.session import SessionContext
from polybot.research.models import ModelSpec


@dataclass(frozen=True)
class ModelPrediction:
    model_id: str
    side: str  # "Up" | "Down"
    raw_prob: float
    p_cal: float
    z_score: float
    ask_price: float
    net_edge: float
    passes_model_band: bool
    details: Dict[str, Any] = field(default_factory=dict)


def clamp_prob(p: float, eps: float = 1e-6) -> float:
    return max(eps, min(1.0 - eps, float(p)))


def sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-min(x, 60.0))
        return 1.0 / (1.0 + z)
    z = math.exp(max(x, -60.0))
    return z / (1.0 + z)


def logit(p: float) -> float:
    cp = clamp_prob(p, 1e-6)
    return math.log(cp / (1.0 - cp))


def platt_calibrate(raw_prob: float, a: float, b: float) -> float:
    return clamp_prob(sigmoid(a * logit(raw_prob) + b), 1e-6)


def effective_twap_tau(tau_sec: float, twap_window_sec: float = 60.0) -> float:
    """Remaining effective Brownian TWAP variance time."""
    if tau_sec <= 0:
        return 1e-6
    if tau_sec >= twap_window_sec:
        return (tau_sec - twap_window_sec) + (twap_window_sec / 3.0)
    frac = tau_sec / twap_window_sec
    return max(1e-6, tau_sec * ((frac ** 2) / 3.0))


def compute_net_taker_edge(p_cal: float, ask_price: float) -> float:
    """Net expected edge after exact Polymarket 5m taker fee on 1 share."""
    if not (math.isfinite(ask_price) and 0.0 < ask_price < 1.0):
        return -1.0
    fee_per_share = calculate_polymarket_5m_crypto_fee(1.0, ask_price)
    return p_cal - ask_price - fee_per_share


def pick_spot_for_model(snapshot: FeatureSnapshot, prefer_binance: bool) -> float:
    if prefer_binance and math.isfinite(snapshot.bn_spot) and snapshot.bn_spot > 0:
        return snapshot.bn_spot
    if math.isfinite(snapshot.cl_spot) and snapshot.cl_spot > 0:
        return snapshot.cl_spot
    if math.isfinite(snapshot.bn_spot) and snapshot.bn_spot > 0:
        return snapshot.bn_spot
    return snapshot.strike_price_k


class BasePredictor(ABC):
    """Uniform causal point-in-time prediction contract across all 30 models."""

    def __init__(self, spec: ModelSpec):
        self.spec = spec
        self._prob_model = ProbabilityModel(
            platt_a=spec.platt_a,
            platt_b=spec.platt_b,
            fat_tail_multiplier=float(spec.parameters.get("fat_tail_multiplier", 1.15)),
        )

    @abstractmethod
    def predict_side(
        self,
        snapshot: FeatureSnapshot,
        session: SessionContext,
        side: str,
    ) -> ModelPrediction:
        pass

    def _build_prediction(
        self,
        snapshot: FeatureSnapshot,
        side: str,
        raw_prob: float,
        p_cal: float,
        z_score: float,
        net_edge_override: Optional[float] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> ModelPrediction:
        ask = snapshot.side_book(side).get("best_ask", math.nan)
        raw_c = clamp_prob(raw_prob)
        cal_c = clamp_prob(p_cal)
        edge = (
            float(net_edge_override)
            if net_edge_override is not None
            else compute_net_taker_edge(cal_c, ask)
        )
        in_time = self.spec.entry_start_sec <= snapshot.elapsed_sec <= self.spec.entry_end_sec
        in_price = math.isfinite(ask) and (self.spec.price_min <= ask <= self.spec.price_max)
        passes = (
            in_time
            and in_price
            and (edge >= self.spec.min_edge)
            and (z_score >= self.spec.z_min)
        )
        return ModelPrediction(
            model_id=self.spec.model_id,
            side=side,
            raw_prob=raw_c,
            p_cal=cal_c,
            z_score=float(z_score),
            ask_price=float(ask),
            net_edge=float(edge),
            passes_model_band=bool(passes),
            details=details or {},
        )

    def predict_best_side(
        self,
        snapshot: FeatureSnapshot,
        session: SessionContext,
    ) -> Optional[ModelPrediction]:
        up = self.predict_side(snapshot, session, "Up")
        dn = self.predict_side(snapshot, session, "Down")
        candidates = [p for p in (up, dn) if p.passes_model_band]
        if not candidates:
            return None
        candidates.sort(key=lambda p: (p.net_edge, p.p_cal), reverse=True)
        return candidates[0]

    def on_window_settled(
        self,
        last_snapshot: FeatureSnapshot,
        winner: str,
        session: SessionContext,
    ) -> None:
        """Hook called strictly after window settlement for causal online learners."""
        return None
