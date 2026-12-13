"""
Predictors for Existing Baseline Models (`M01-M15`).

Wraps `polybot.model.ProbabilityModel` directly so existing models reproduce exact
baseline Brownian-TWAP-Platt behavior while exposing causal walk-forward Platt
adaptation (`M14_PlattWF`) without mutating live code.
"""
from __future__ import annotations

import math

from polybot.backtest.calibrate import fit_platt_scaling
from polybot.research.features.pipeline import FeatureSnapshot
from polybot.research.features.session import SessionContext
from polybot.research.predictors.base import (
    BasePredictor,
    ModelPrediction,
    clamp_prob,
    pick_spot_for_model,
    platt_calibrate,
)


class BrownianPlattPredictor(BasePredictor):
    """Unified adapter for M01-M13 and M15 wrapping live `ProbabilityModel`."""

    def predict_side(
        self,
        snapshot: FeatureSnapshot,
        session: SessionContext,
        side: str,
    ) -> ModelPrediction:
        spot = pick_spot_for_model(snapshot, self.spec.prefer_binance_spot)
        vol = max(snapshot.vol_30s, 1e-6)
        locked_twap = (
            snapshot.cl_twap_60s
            if (math.isfinite(snapshot.cl_twap_60s) and snapshot.cl_twap_60s > 0)
            else None
        )
        out = self._prob_model.compute_twap_probability(
            current_price=spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked_twap,
        )
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=out.p_raw,
            p_cal=out.p_calibrated,
            z_score=out.z_score,
            details={"spot_used": spot, "vol_used": vol},
        )


class PlattWFPredictor(BasePredictor):
    """M14_PlattWF: Expanding causal walk-forward Platt recalibrator on `Up` outcomes."""

    def _up_raw_and_z(self, snapshot: FeatureSnapshot, side: str):
        spot = pick_spot_for_model(snapshot, self.spec.prefer_binance_spot)
        vol = max(snapshot.vol_30s, 1e-6)
        locked_twap = (
            snapshot.cl_twap_60s
            if (math.isfinite(snapshot.cl_twap_60s) and snapshot.cl_twap_60s > 0)
            else None
        )
        out_up = self._prob_model.compute_twap_probability(
            current_price=spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side="Up",
            twap_window_sec=60.0,
            locked_twap_price=locked_twap,
        )
        z_side = out_up.z_score if side == "Up" else -out_up.z_score
        p_raw_side = out_up.p_raw if side == "Up" else (1.0 - out_up.p_raw)
        return clamp_prob(p_raw_side), z_side, clamp_prob(out_up.p_raw)

    def predict_side(
        self,
        snapshot: FeatureSnapshot,
        session: SessionContext,
        side: str,
    ) -> ModelPrediction:
        p_raw_side, z_side, p_raw_up = self._up_raw_and_z(snapshot, side)
        a_t = session.learners.platt_a
        b_t = session.learners.platt_b
        p_cal_up = platt_calibrate(p_raw_up, a_t, b_t)
        p_cal_side = p_cal_up if side == "Up" else (1.0 - p_cal_up)
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=p_raw_side,
            p_cal=p_cal_side,
            z_score=z_side,
            details={"platt_a": a_t, "platt_b": b_t},
        )

    def on_window_settled(
        self,
        last_snapshot: FeatureSnapshot,
        winner: str,
        session: SessionContext,
    ) -> None:
        if winner not in ("Up", "Down"):
            return
        _, _, p_raw_up = self._up_raw_and_z(last_snapshot, "Up")
        y_up = 1 if winner == "Up" else 0
        session.learners.platt_samples_prob.append(p_raw_up)
        session.learners.platt_outcomes.append(y_up)
        n = len(session.learners.platt_outcomes)
        if n >= 20 and (n == 20 or n % 5 == 0):
            a_new, b_new = fit_platt_scaling(
                session.learners.platt_samples_prob,
                session.learners.platt_outcomes,
                lr=0.05,
                epochs=400,
                l2=0.01,
            )
            session.learners.platt_a = max(0.30, min(2.00, float(a_new)))
            session.learners.platt_b = max(-0.50, min(0.50, float(b_new)))
