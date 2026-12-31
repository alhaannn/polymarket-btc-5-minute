"""
Concrete Causal Predictors for Newly Introduced Models (`M16-M30`).

Implements every mathematical specification defined in `polybot/research/models.py`
with strict point-in-time causality and post-settlement online updates (`M21, M22, M30`).
"""
from __future__ import annotations

import dataclasses
import math
from typing import Dict, Tuple

import numpy as np
from scipy.special import stdtr  # type: ignore

from polybot.execution.fees import calculate_polymarket_5m_crypto_fee
from polybot.model import standard_normal_cdf
from polybot.research.features.pipeline import FeatureSnapshot
from polybot.research.features.session import SessionContext
from polybot.research.predictors.base import (
    BasePredictor,
    ModelPrediction,
    clamp_prob,
    effective_twap_tau,
    pick_spot_for_model,
    platt_calibrate,
    sigmoid,
)

_SQRT5 = math.sqrt(5.0)
_INV_PI = 1.0 / math.pi


def _fast_student_t_cdf(z: float, nu: float) -> float:
    """Exact closed-form Student-t CDF for nu=5 (machine epsilon) and fast C stdtr otherwise."""
    if nu == 5.0:
        r = 5.0 + z * z
        return 0.5 + (math.atan(z / _SQRT5) + (z * _SQRT5 / r) * (1.0 + (10.0 / 3.0) / r)) * _INV_PI
    return float(stdtr(nu, z))


def _signed_log_dist(spot: float, strike_k: float, side: str) -> float:
    if spot <= 0 or strike_k <= 0:
        return 0.0
    d = math.log(spot / strike_k)
    return d if side == "Up" else -d


class StudentTPredictor(BasePredictor):
    """M16_StudentT: Heavy-tail survival with nu=5 degrees of freedom."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        nu = float(self.spec.parameters.get("nu", 5.0))
        a = float(self.spec.parameters.get("platt_a", 0.92))
        b = float(self.spec.parameters.get("platt_b", 0.0))
        spot = pick_spot_for_model(snapshot, self.spec.prefer_binance_spot)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        vol = max(snapshot.vol_30s, 1e-6)
        scale = vol * math.sqrt(tau_eff)
        z_std = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(scale, 1e-9)
        z_t = math.sqrt(nu / (nu - 2.0)) * z_std
        p_raw = clamp_prob(_fast_student_t_cdf(z_t, nu))
        p_cal = platt_calibrate(p_raw, a, b)
        return self._build_prediction(snapshot, side, p_raw, p_cal, z_std, details={"nu": nu, "z_t": z_t})


class ParkinsonRangePredictor(BasePredictor):
    """M17_ParkinsonRange: Brownian bridge driven by 5s Parkinson range volatility blend."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        w_ewma = float(self.spec.parameters.get("blend_ewma_weight", 0.25))
        spot = pick_spot_for_model(snapshot, True)
        vol_blend = max(1e-6, (1.0 - w_ewma) * snapshot.vol_parkinson + w_ewma * snapshot.vol_30s)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        z = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(1.15 * vol_blend * math.sqrt(tau_eff), 1e-9)
        p_raw = clamp_prob(standard_normal_cdf(z))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return self._build_prediction(snapshot, side, p_raw, p_cal, z, details={"vol_parkinson": snapshot.vol_parkinson})


class OUMeanRevPredictor(BasePredictor):
    """M18_OUMeanRev: Ornstein-Uhlenbeck mean-reversion terminal bridge around 180s VWAP."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        spot = pick_spot_for_model(snapshot, True)
        eq = snapshot.vwap_180s if snapshot.vwap_180s > 0 else spot
        k = max(snapshot.strike_price_k, 1e-9)
        theta = max(0.001, min(float(self.spec.parameters.get("max_theta", 0.03)), snapshot.ou_theta))
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        vol = max(snapshot.vol_30s, 1e-6)

        x_t = math.log(max(spot, 1e-9) / k)
        x_eq = math.log(max(eq, 1e-9) / k)
        mean_xt = x_eq + (x_t - x_eq) * math.exp(-theta * tau_eff)
        var_xt = ((vol * vol) / (2.0 * theta)) * (1.0 - math.exp(-2.0 * theta * tau_eff))
        std_xt = max(1.15 * math.sqrt(max(var_xt, 1e-12)), 1e-9)
        z_up = mean_xt / std_xt
        z_side = z_up if side == "Up" else -z_up
        p_raw = clamp_prob(standard_normal_cdf(z_side))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return self._build_prediction(snapshot, side, p_raw, p_cal, z_side, details={"ou_theta": theta, "eq": eq})


class MomentumDriftPredictor(BasePredictor):
    """M19_MomentumDrift: Brownian bridge with bounded 15s damped drift numerator."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        rho = float(self.spec.parameters.get("drift_damping_rho", 0.25))
        cap_z = float(self.spec.parameters.get("drift_cap_z", 0.60))
        spot = pick_spot_for_model(snapshot, True)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        vol = max(snapshot.vol_30s, 1e-6)
        denom = max(1.15 * vol * math.sqrt(tau_eff), 1e-9)

        mu_hat = snapshot.ewma_drift_15s
        drift_term = rho * mu_hat * tau_eff
        max_drift = cap_z * vol * math.sqrt(tau_eff)
        drift_clipped = max(-max_drift, min(max_drift, drift_term))
        signed_drift = drift_clipped if side == "Up" else -drift_clipped

        z = (_signed_log_dist(spot, snapshot.strike_price_k, side) + signed_drift) / denom
        p_raw = clamp_prob(standard_normal_cdf(z))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return self._build_prediction(snapshot, side, p_raw, p_cal, z, details={"mu_hat": mu_hat})


class OrderbookMicropricePredictor(BasePredictor):
    """M20_OrderbookMicroprice: 70/30 fusion of Brownian probability and CLOB microprice."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        w_spot = float(self.spec.parameters.get("spot_blend_weight", 0.70))
        spot = pick_spot_for_model(snapshot, True)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        vol = max(snapshot.vol_30s, 1e-6)
        z = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(tau_eff), 1e-9)
        p_brownian = platt_calibrate(clamp_prob(standard_normal_cdf(z)), self.spec.platt_a, self.spec.platt_b)

        micro = snapshot.side_book(side).get("microprice", math.nan)
        opp_micro = snapshot.side_book("Down" if side == "Up" else "Up").get("microprice", math.nan)
        if math.isfinite(micro) and math.isfinite(opp_micro) and (micro + opp_micro) > 0:
            micro_norm = clamp_prob(micro / (micro + opp_micro), eps=0.01)
        elif math.isfinite(micro):
            micro_norm = clamp_prob(micro, eps=0.01)
        else:
            micro_norm = p_brownian

        p_fair = clamp_prob(w_spot * p_brownian + (1.0 - w_spot) * micro_norm)
        return self._build_prediction(
            snapshot, side, p_brownian, p_fair, z, details={"micro_norm": micro_norm, "p_brownian": p_brownian}
        )


class OnlineLogisticPredictor(BasePredictor):
    """M21_OnlineLogistic: Causal L2-regularized SGD logistic probability estimator."""

    @staticmethod
    def build_feature_vector(snapshot: FeatureSnapshot) -> np.ndarray:
        vol = max(snapshot.vol_30s, 1e-6)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        denom = max(1.15 * vol * math.sqrt(tau_eff), 1e-9)
        z_bn = _signed_log_dist(pick_spot_for_model(snapshot, True), snapshot.strike_price_k, "Up") / denom
        twap_px = snapshot.cl_twap_60s if (math.isfinite(snapshot.cl_twap_60s) and snapshot.cl_twap_60s > 0) else snapshot.cl_spot
        z_twap = _signed_log_dist(twap_px, snapshot.strike_price_k, "Up") / max(vol * math.sqrt(60.0), 1e-9)
        basis_z = max(-4.0, min(4.0, snapshot.kalman_basis / max(snapshot.strike_price_k * vol * 3.0, 1.0)))
        ofi_norm = math.tanh(snapshot.ofi_15s / 5.0)
        log_tau = math.log1p(max(0.0, snapshot.tau_sec)) / 6.0
        vol_ratio = max(0.3, min(3.0, snapshot.vol_ratio)) - 1.0
        return np.array(
            [1.0, max(-5.0, min(5.0, z_bn)), max(-5.0, min(5.0, z_twap)), basis_z, ofi_norm, log_tau, vol_ratio],
            dtype=np.float64,
        )

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        x = self.build_feature_vector(snapshot)
        w = session.learners.logistic_weights
        p_up = clamp_prob(sigmoid(float(np.dot(w, x))))
        p_side = p_up if side == "Up" else (1.0 - p_up)
        z_eff = float(x[1]) if side == "Up" else -float(x[1])
        return self._build_prediction(
            snapshot, side, p_side, p_side, z_eff, details={"updates": session.learners.logistic_updates}
        )

    def on_window_settled(self, last_snapshot: FeatureSnapshot, winner: str, session: SessionContext) -> None:
        if winner not in ("Up", "Down"):
            return
        y_up = 1.0 if winner == "Up" else 0.0
        x = self.build_feature_vector(last_snapshot)
        w = session.learners.logistic_weights
        lr = float(self.spec.parameters.get("learning_rate", 0.03))
        l2 = float(self.spec.parameters.get("l2_lambda", 1.0)) * 0.01
        pred_up = sigmoid(float(np.dot(w, x)))
        grad = (pred_up - y_up) * x + l2 * w
        grad[0] -= l2 * w[0]  # do not regularize intercept
        session.learners.logistic_weights = w - lr * np.clip(grad, -2.0, 2.0)
        session.learners.logistic_updates += 1


class BetaBinomialPredictor(BasePredictor):
    """M22_BetaBinomial: Conjugate (|z|-bin, tau-bin) empirical Bayesian calibration."""

    @staticmethod
    def _cell_key(abs_z: float, tau_sec: float) -> Tuple[int, int]:
        z_bin = min(7, int(max(0.0, abs_z) / 0.5))
        tau_bin = min(3, int(max(0.0, tau_sec) / 30.0))
        return z_bin, tau_bin

    def _prior_and_z(self, snapshot: FeatureSnapshot, side: str) -> Tuple[float, float]:
        spot = pick_spot_for_model(snapshot, True)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        vol = max(snapshot.vol_30s, 1e-6)
        z_signed = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(tau_eff), 1e-9)
        p_prior = clamp_prob(standard_normal_cdf(z_signed))
        return p_prior, z_signed

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        p_prior, z_signed = self._prior_and_z(snapshot, side)
        kappa = float(self.spec.parameters.get("prior_strength_kappa", 25.0))
        unc_z = float(self.spec.parameters.get("uncertainty_penalty_z", 0.50))

        # Symmetric empirical calibration indexed by |z| for winning favorite (z > 0) or inverse
        key = self._cell_key(abs(z_signed), snapshot.tau_sec)
        wins, total = session.learners.beta_grid.get(key, [0.0, 0.0])
        if z_signed >= 0:
            w_cell, l_cell = wins, max(0.0, total - wins)
        else:
            w_cell, l_cell = max(0.0, total - wins), wins

        alpha_post = kappa * p_prior + w_cell
        beta_post = kappa * (1.0 - p_prior) + l_cell
        ab = alpha_post + beta_post
        mean_p = alpha_post / ab
        std_p = math.sqrt((alpha_post * beta_post) / ((ab * ab) * (ab + 1.0)))
        p_est = clamp_prob(mean_p - unc_z * std_p)
        return self._build_prediction(
            snapshot, side, p_prior, p_est, z_signed, details={"cell": key, "cell_n": total}
        )

    def on_window_settled(self, last_snapshot: FeatureSnapshot, winner: str, session: SessionContext) -> None:
        if winner not in ("Up", "Down"):
            return
        _, z_up = self._prior_and_z(last_snapshot, "Up")
        fav_side = "Up" if z_up >= 0 else "Down"
        fav_won = 1.0 if winner == fav_side else 0.0
        key = self._cell_key(abs(z_up), last_snapshot.tau_sec)
        counts = session.learners.beta_grid.setdefault(key, [0.0, 0.0])
        counts[0] += fav_won
        counts[1] += 1.0


class KalmanBasisPredictor(BasePredictor):
    """M23_KalmanBasisLead: Feeds 2-state Kalman filtered latent Chainlink price into TWAP bridge."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        latent_spot = snapshot.kalman_cl_latent if snapshot.kalman_cl_latent > 0 else pick_spot_for_model(snapshot, True)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        vol = max(snapshot.vol_30s, 1e-6)
        z = _signed_log_dist(latent_spot, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(tau_eff), 1e-9)
        p_raw = clamp_prob(standard_normal_cdf(z))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return self._build_prediction(
            snapshot, side, p_raw, p_cal, z, details={"kalman_x": latent_spot, "kalman_b": snapshot.kalman_basis}
        )


class HawkesOrderflowPredictor(BasePredictor):
    """M24_HawkesOrderflow: Adds bounded Hawkes order-flow intensity log-odds tilt."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        c_h = float(self.spec.parameters.get("c_hawkes", 0.25))
        i_scale = float(self.spec.parameters.get("i_scale_btc", 8.0))
        spot = pick_spot_for_model(snapshot, True)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        vol = max(snapshot.vol_30s, 1e-6)
        z_base = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(tau_eff), 1e-9)
        signed_i = snapshot.hawkes_intensity if side == "Up" else -snapshot.hawkes_intensity
        delta_z = c_h * math.tanh(signed_i / max(i_scale, 1e-6))
        z_eff = z_base + delta_z
        p_raw = clamp_prob(standard_normal_cdf(z_eff))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return self._build_prediction(
            snapshot, side, p_raw, p_cal, z_base, details={"hawkes_intensity": snapshot.hawkes_intensity, "delta_z": delta_z}
        )


class RegimeMixturePredictor(BasePredictor):
    """M25_RegimeMixture: Smooth sigmoid-gated mixture of calm Brownian and stressed Student-t."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        slope = float(self.spec.parameters.get("gate_slope", 3.0))
        thresh = float(self.spec.parameters.get("gate_threshold", 1.35))
        nu = float(self.spec.parameters.get("stressed_nu", 4.5))
        spot = pick_spot_for_model(snapshot, True)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        vol = max(snapshot.vol_30s, 1e-6)
        z = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(tau_eff), 1e-9)

        w_hi = sigmoid(slope * (snapshot.vol_ratio - thresh))
        p_calm = platt_calibrate(clamp_prob(standard_normal_cdf(z)), self.spec.platt_a, self.spec.platt_b)
        z_t = math.sqrt(nu / (nu - 2.0)) * (_signed_log_dist(spot, snapshot.strike_price_k, side) / max(vol * math.sqrt(tau_eff), 1e-9))
        p_stressed = clamp_prob(_fast_student_t_cdf(z_t, nu))
        p_mix = clamp_prob((1.0 - w_hi) * p_calm + w_hi * p_stressed)
        return self._build_prediction(snapshot, side, p_mix, p_mix, z, details={"w_hi": w_hi})


class ChangepointVolPredictor(BasePredictor):
    """M26_ChangepointVol: Switches dynamically to fast 8s variance upon CUSUM break."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        spot = pick_spot_for_model(snapshot, True)
        vol = max(snapshot.vol_changepoint, 1e-6)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        z = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(tau_eff), 1e-9)
        p_raw = clamp_prob(standard_normal_cdf(z))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return self._build_prediction(snapshot, side, p_raw, p_cal, z, details={"vol_changepoint": vol})


class CornishFisherPredictor(BasePredictor):
    """M27_CornishFisher: Adjusts quantile z analytically using clipped skewness & excess kurtosis."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        spot = pick_spot_for_model(snapshot, True)
        vol = max(snapshot.vol_30s, 1e-6)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        z = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(tau_eff), 1e-9)
        skew = snapshot.skew_120s if side == "Up" else -snapshot.skew_120s
        kurt = snapshot.ex_kurt_120s
        # Damped moment expansion in core band to preserve well-behaved tail ordering
        z_c = max(-3.5, min(3.5, z))
        z_cf = (
            z
            + ((z_c ** 2 - 1.0) * skew) / 6.0
            + ((z_c ** 3 - 3.0 * z_c) * kurt) / 24.0
            - ((2.0 * (z_c ** 3) - 5.0 * z_c) * (skew ** 2)) / 36.0
        )
        p_raw = clamp_prob(standard_normal_cdf(z_cf))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return self._build_prediction(snapshot, side, p_raw, p_cal, z, details={"z_cf": z_cf, "skew": skew, "kurt": kurt})


class TWAPBridgeVolPredictor(BasePredictor):
    """M28_TWAPBridgeVol: Exact conditional settlement variance integrating locked [240s, t] TWAP."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        spot = pick_spot_for_model(snapshot, True)
        vol = max(snapshot.vol_30s, 1e-6)
        alpha = snapshot.twap_locked_alpha
        if alpha > 0 and snapshot.twap_partial_mean is not None and snapshot.tau_sec <= 60.0:
            exp_final_twap = alpha * snapshot.twap_partial_mean + (1.0 - alpha) * spot
            rem_var_sec = max(1e-6, ((1.0 - alpha) ** 3) * 60.0 / 3.0)
            z = _signed_log_dist(exp_final_twap, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(rem_var_sec), 1e-9)
        else:
            tau_eff = effective_twap_tau(snapshot.tau_sec)
            z = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(tau_eff), 1e-9)
        p_raw = clamp_prob(standard_normal_cdf(z))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return self._build_prediction(snapshot, side, p_raw, p_cal, z, details={"twap_alpha": alpha})


class NetUtilitySpreadPredictor(BasePredictor):
    """M29_NetUtilitySpread: Evaluates net EV against depth-walked VWAP ask + 5m fee + liquidity penalty."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        kappa = float(self.spec.parameters.get("impact_kappa", 0.10))
        spot = pick_spot_for_model(snapshot, True)
        vol = max(snapshot.vol_30s, 1e-6)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        z = _signed_log_dist(spot, snapshot.strike_price_k, side) / max(1.15 * vol * math.sqrt(tau_eff), 1e-9)
        p_raw = clamp_prob(standard_normal_cdf(z))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)

        sb = snapshot.side_book(side)
        eff_cost = sb.get("effective_cost_per_share", math.nan)
        top2 = max(float(sb.get("top2_ask_usd", 0.0)), 0.1)
        if math.isfinite(eff_cost):
            impact_pen = kappa * p_cal * (1.0 - p_cal) / max(top2, 1.0)
            net_ev = p_cal - eff_cost - impact_pen
        else:
            net_ev = -1.0
        return self._build_prediction(
            snapshot, side, p_raw, p_cal, z, net_edge_override=net_ev, details={"eff_cost": eff_cost, "top2_depth": top2}
        )


class StackedMetaPredictor(BasePredictor):
    """M30_StackedMeta: Causal simplex convex blend across [M28_TWAPBridge, M21_OnlineLogistic, M20_Microprice]."""

    def __init__(self, spec):
        super().__init__(spec)
        from polybot.research.models import get_model

        self._twap_expert = TWAPBridgeVolPredictor(get_model("M28_TWAPBridgeVol"))
        self._log_expert = OnlineLogisticPredictor(get_model("M21_OnlineLogistic"))
        self._micro_expert = OrderbookMicropricePredictor(get_model("M20_OrderbookMicroprice"))

    def _expert_probs_up(self, snapshot: FeatureSnapshot, session: SessionContext) -> Tuple[np.ndarray, float]:
        p1 = self._twap_expert.predict_side(snapshot, session, "Up")
        p2 = self._log_expert.predict_side(snapshot, session, "Up")
        p3 = self._micro_expert.predict_side(snapshot, session, "Up")
        return np.array([p1.p_cal, p2.p_cal, p3.p_cal], dtype=np.float64), p1.z_score

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        probs_up, z_up = self._expert_probs_up(snapshot, session)
        w = session.learners.meta_weights
        p_up = clamp_prob(float(np.dot(w, probs_up)))
        p_side = p_up if side == "Up" else (1.0 - p_up)
        z_side = z_up if side == "Up" else -z_up
        return self._build_prediction(
            snapshot,
            side,
            p_side,
            p_side,
            z_side,
            details={"meta_weights": [round(float(v), 4) for v in w], "expert_probs_up": probs_up.tolist()},
        )

    def on_window_settled(self, last_snapshot: FeatureSnapshot, winner: str, session: SessionContext) -> None:
        if winner not in ("Up", "Down"):
            return
        y_up = 1.0 if winner == "Up" else 0.0
        probs_up, _ = self._expert_probs_up(last_snapshot, session)
        w = session.learners.meta_weights
        p_blend = float(np.dot(w, probs_up))
        # Exponentiated gradient update on Brier loss 0.5 * (p_blend - y_up)^2 keeping w on simplex
        grad = (p_blend - y_up) * probs_up
        eta = 0.08
        w_new = w * np.exp(-eta * np.clip(grad, -1.0, 1.0))
        s = float(np.sum(w_new))
        if s > 0 and np.all(np.isfinite(w_new)):
            session.learners.meta_weights = w_new / s
            session.learners.meta_updates += 1


class M31ConfluencePredictor(BasePredictor):
    """
    M31_M09_M10_Confluence: Chainlink M09 [0.88, 0.94] anchor requiring simultaneous
    dual-feed momentum confirmation (z_cl >= 1.30 AND z_bn >= 1.60 with sign agreement).
    """

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        vol = max(snapshot.vol_30s, 1e-6)
        cl_spot = (
            snapshot.cl_spot
            if (math.isfinite(snapshot.cl_spot) and snapshot.cl_spot > 0)
            else snapshot.strike_price_k
        )
        locked_twap = (
            snapshot.cl_twap_60s
            if (math.isfinite(snapshot.cl_twap_60s) and snapshot.cl_twap_60s > 0)
            else None
        )
        out_cl = self._prob_model.compute_twap_probability(
            current_price=cl_spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked_twap,
        )

        has_bn = math.isfinite(snapshot.bn_spot) and snapshot.bn_spot > 0
        if has_bn:
            out_bn = self._prob_model.compute_twap_probability(
                current_price=snapshot.bn_spot,
                strike_price_K=snapshot.strike_price_k,
                time_left_sec=snapshot.tau_sec,
                vol_per_sec=vol,
                side=side,
                twap_window_sec=60.0,
                locked_twap_price=None,
            )
            z_bn = float(out_bn.z_score)
        else:
            z_bn = 0.0

        cl_z_min = float(self.spec.parameters.get("cl_z_min", self.spec.z_min))
        bn_z_min = float(self.spec.parameters.get("bn_z_min", 1.60))
        z_cl = float(out_cl.z_score)
        confluence_ok = has_bn and (z_cl >= cl_z_min) and (z_bn >= bn_z_min)

        pred = self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=out_cl.p_raw,
            p_cal=out_cl.p_calibrated,
            z_score=z_cl,
            details={
                "spot_used": cl_spot,
                "bn_spot": snapshot.bn_spot,
                "z_cl": round(z_cl, 4),
                "z_bn": round(z_bn, 4),
                "confluence_ok": bool(confluence_ok),
            },
        )
        if not confluence_ok and pred.passes_model_band:
            return dataclasses.replace(pred, passes_model_band=False)
        return pred


class KalmanStudentTPredictor(BasePredictor):
    """M34_KalmanStudentT: Fuses 2-state Kalman latent Chainlink spot with Student-t (nu=5) heavy-tail CDF."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        nu = float(self.spec.parameters.get("nu", 5.0))
        a = float(self.spec.parameters.get("platt_a", 0.92))
        b = float(self.spec.parameters.get("platt_b", 0.0))
        latent_spot = (
            snapshot.kalman_cl_latent
            if snapshot.kalman_cl_latent > 0
            else pick_spot_for_model(snapshot, self.spec.prefer_binance_spot)
        )
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        vol = max(snapshot.vol_30s, 1e-6)
        z_std = _signed_log_dist(latent_spot, snapshot.strike_price_k, side) / max(vol * math.sqrt(tau_eff), 1e-9)
        z_t = math.sqrt(nu / (nu - 2.0)) * z_std
        p_raw = clamp_prob(_fast_student_t_cdf(z_t, nu))
        p_cal = platt_calibrate(p_raw, a, b)
        return self._build_prediction(
            snapshot,
            side,
            p_raw,
            p_cal,
            z_std,
            details={"kalman_x": latent_spot, "kalman_b": snapshot.kalman_basis, "nu": nu, "z_t": z_t},
        )


def _locked_partial_twap(snapshot: FeatureSnapshot) -> float | None:
    if (
        snapshot.twap_locked_alpha > 0.0
        and snapshot.twap_partial_mean is not None
        and math.isfinite(snapshot.twap_partial_mean)
        and snapshot.twap_partial_mean > 0.0
    ):
        return float(snapshot.twap_partial_mean)
    return None


class TwapLockLatePredictor(BasePredictor):
    """M37 / M43 / M46: Exact partial [240s, t] Chainlink TWAP Brownian-Platt bridge."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        spot = pick_spot_for_model(snapshot, self.spec.prefer_binance_spot)
        vol = max(snapshot.vol_30s, 1e-6)
        out = self._prob_model.compute_twap_probability(
            current_price=spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=_locked_partial_twap(snapshot),
        )
        min_alpha = float(self.spec.parameters.get("min_alpha", 0.0))
        pred = self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=out.p_raw,
            p_cal=out.p_calibrated,
            z_score=out.z_score,
            details={"twap_alpha": round(snapshot.twap_locked_alpha, 4), "spot": spot},
        )
        if min_alpha > 0.0 and snapshot.twap_locked_alpha < min_alpha and pred.passes_model_band:
            return dataclasses.replace(pred, passes_model_band=False)
        return pred


class StrictConsensusPredictor(BasePredictor):
    """M38_StrictConsensus88: Conservative min(Chainlink, Kalman latent) probability & z."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        cl_spot = pick_spot_for_model(snapshot, False)
        kf_spot = snapshot.kalman_cl_latent if snapshot.kalman_cl_latent > 0 else cl_spot
        vol = max(snapshot.vol_30s, 1e-6)
        locked = _locked_partial_twap(snapshot)
        out_cl = self._prob_model.compute_twap_probability(
            current_price=cl_spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked,
        )
        out_kf = self._prob_model.compute_twap_probability(
            current_price=kf_spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked,
        )
        p_raw = min(out_cl.p_raw, out_kf.p_raw)
        p_cal = min(out_cl.p_calibrated, out_kf.p_calibrated)
        z_cons = min(out_cl.z_score, out_kf.z_score)
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=p_raw,
            p_cal=p_cal,
            z_score=z_cons,
            details={"z_cl": round(out_cl.z_score, 4), "z_kf": round(out_kf.z_score, 4)},
        )


class WorstCaseVolPredictor(BasePredictor):
    """M41_ChanVolBridge87: Uses worst-case max(vol_30s, vol_changepoint, vol_parkinson)."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        spot = pick_spot_for_model(snapshot, False)
        vols = [v for v in (snapshot.vol_30s, snapshot.vol_changepoint, snapshot.vol_parkinson) if math.isfinite(v) and v > 0.0]
        vol = max(vols) if vols else 1e-6
        out = self._prob_model.compute_twap_probability(
            current_price=spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=_locked_partial_twap(snapshot),
        )
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=out.p_raw,
            p_cal=out.p_calibrated,
            z_score=out.z_score,
            details={"vol_max": vol},
        )


class StudentTConsPredictor(BasePredictor):
    """M42_StudentT_Cons88: Heavy-tail Student-t (nu=5) with worst-case fast changepoint vol + TWAP lock."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        nu = float(self.spec.parameters.get("nu", 5.0))
        spot = pick_spot_for_model(snapshot, False)
        locked = _locked_partial_twap(snapshot)
        alpha = max(0.0, min(1.0, float(snapshot.twap_locked_alpha)))
        if locked is not None and alpha > 0.0:
            s_eff = alpha * locked + (1.0 - alpha) * spot
        else:
            s_eff = spot
        vol = max(snapshot.vol_30s, snapshot.vol_changepoint, 1e-6)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        z_std = _signed_log_dist(s_eff, snapshot.strike_price_k, side) / max(1.10 * vol * math.sqrt(tau_eff), 1e-9)
        z_t = math.sqrt(nu / max(nu - 2.0, 0.5)) * z_std
        p_raw = clamp_prob(_fast_student_t_cdf(z_t, nu))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=p_raw,
            p_cal=p_cal,
            z_score=z_std,
            details={"vol_cons": vol, "alpha": alpha, "nu": nu},
        )


class DualTwapAnchorPredictor(BasePredictor):
    """M44_DualTwapAnchor87: Blends partial locked TWAP and Kalman latent spot by twap_locked_alpha."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        cl_spot = pick_spot_for_model(snapshot, False)
        kf_spot = snapshot.kalman_cl_latent if snapshot.kalman_cl_latent > 0 else cl_spot
        alpha = max(0.0, min(1.0, float(snapshot.twap_locked_alpha)))
        spot_blend = (1.0 - 0.5 * alpha) * kf_spot + (0.5 * alpha) * cl_spot
        vol = max(snapshot.vol_30s, 1e-6)
        out = self._prob_model.compute_twap_probability(
            current_price=spot_blend,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=_locked_partial_twap(snapshot),
        )
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=out.p_raw,
            p_cal=out.p_calibrated,
            z_score=out.z_score,
            details={"spot_blend": spot_blend, "alpha": alpha},
        )


class MicroBookConservativePredictor(BasePredictor):
    """M45_MicroBook88: Brownian TWAP p_cal penalized for wide spreads and negative book skew."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        spot = pick_spot_for_model(snapshot, False)
        vol = max(snapshot.vol_30s, 1e-6)
        out = self._prob_model.compute_twap_probability(
            current_price=spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=_locked_partial_twap(snapshot),
        )
        sb = snapshot.side_book(side)
        sp = sb.get("spread", 0.01)
        raw_imb = sb.get("imbalance", math.nan)
        if math.isfinite(raw_imb):
            imb = float(raw_imb)
        else:
            obi_top3 = sb.get("obi_top3", 0.5)
            imb = (2.0 * float(obi_top3) - 1.0) if math.isfinite(obi_top3) else 0.0
        sp_pen_k = float(self.spec.parameters.get("spread_penalty", 0.35))
        imb_pen_k = float(self.spec.parameters.get("imbalance_penalty", 0.015))
        sp_excess = max(0.0, (sp if math.isfinite(sp) else 0.04) - 0.02)
        imb_neg = max(0.0, -imb)
        penalty = sp_pen_k * sp_excess + imb_pen_k * imb_neg
        p_cal = clamp_prob(out.p_calibrated - penalty)
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=out.p_raw,
            p_cal=p_cal,
            z_score=out.z_score,
            details={"book_penalty": round(penalty, 5), "spread": sp, "imbalance": imb},
        )


def _twap_z_score(snapshot: FeatureSnapshot, side: str, vol: float) -> float:
    """Compute normalized [240s, t] partial TWAP buffer z-score."""
    locked = _locked_partial_twap(snapshot)
    if locked is None or snapshot.strike_price_k <= 0.0:
        return 0.0
    return _signed_log_dist(locked, snapshot.strike_price_k, side) / max(
        max(vol, 1e-6) * math.sqrt(max(snapshot.tau_sec, 1e-6)),
        1e-9,
    )


class TrueTwapBridgePredictor(BasePredictor):
    """M47_TrueTwapBridge90: Exact [240s, t] partial TWAP bridge + changepoint vol + Kalman lead guard."""

    def _compute_prob(self, snapshot: FeatureSnapshot, side: str) -> Tuple[float, float, float, float]:
        cl_spot = pick_spot_for_model(snapshot, False)
        kf_spot = snapshot.kalman_cl_latent if snapshot.kalman_cl_latent > 0 else cl_spot
        vol_cp = snapshot.vol_changepoint if (math.isfinite(snapshot.vol_changepoint) and snapshot.vol_changepoint > 0) else snapshot.vol_30s
        vol = max(snapshot.vol_30s, 0.85 * vol_cp, 1e-6)
        locked = _locked_partial_twap(snapshot)
        out_cl = self._prob_model.compute_twap_probability(
            current_price=cl_spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked,
        )
        out_kf = self._prob_model.compute_twap_probability(
            current_price=kf_spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked,
        )
        p_raw = min(out_cl.p_raw, out_kf.p_raw)
        p_cal = min(out_cl.p_calibrated, out_kf.p_calibrated)
        z_cons = min(out_cl.z_score, out_kf.z_score)
        return p_raw, p_cal, z_cons, vol

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        p_raw, p_cal, z_cons, vol = self._compute_prob(snapshot, side)
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=p_raw,
            p_cal=p_cal,
            z_score=z_cons,
            details={"vol_eff": vol, "alpha": snapshot.twap_locked_alpha},
        )


class ChangepointTwapPredictor(BasePredictor):
    """M48_ChangepointTwap90: Student-t heavy-tail CDF + worst-case changepoint/Parkinson vol + partial TWAP."""

    def _compute_prob(self, snapshot: FeatureSnapshot, side: str) -> Tuple[float, float, float, float]:
        nu = float(self.spec.parameters.get("nu", 5.0))
        spot = pick_spot_for_model(snapshot, False)
        locked = _locked_partial_twap(snapshot)
        alpha = max(0.0, min(1.0, float(snapshot.twap_locked_alpha)))
        s_eff = (alpha * locked + (1.0 - alpha) * spot) if (locked is not None and alpha > 0.0) else spot
        vols = [v for v in (snapshot.vol_30s, snapshot.vol_changepoint, snapshot.vol_parkinson) if math.isfinite(v) and v > 0.0]
        vol = max(vols) if vols else 1e-6
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        z_std = _signed_log_dist(s_eff, snapshot.strike_price_k, side) / max(1.08 * vol * math.sqrt(tau_eff), 1e-9)
        z_t = math.sqrt(nu / max(nu - 2.0, 0.5)) * z_std
        p_raw = clamp_prob(_fast_student_t_cdf(z_t, nu))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        return p_raw, p_cal, z_std, vol

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        p_raw, p_cal, z_std, vol = self._compute_prob(snapshot, side)
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=p_raw,
            p_cal=p_cal,
            z_score=z_std,
            details={"vol_cons": vol, "alpha": snapshot.twap_locked_alpha},
        )


class DualBandAlphaKellyPredictor(BasePredictor):
    """M49_DualBandAlphaKelly: Strict [0.90, 0.965] early; safely unlocks [0.875, 0.965] when TWAP + ER + VR + velocity lock."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        cl_spot = pick_spot_for_model(snapshot, False)
        kf_spot = snapshot.kalman_cl_latent if snapshot.kalman_cl_latent > 0 else cl_spot
        vol_cp = snapshot.vol_changepoint if (math.isfinite(snapshot.vol_changepoint) and snapshot.vol_changepoint > 0) else snapshot.vol_30s
        vol = max(snapshot.vol_30s, 0.85 * vol_cp, 1e-6)
        locked = _locked_partial_twap(snapshot)
        out_cl = self._prob_model.compute_twap_probability(
            current_price=cl_spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked,
        )
        out_kf = self._prob_model.compute_twap_probability(
            current_price=kf_spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked,
        )
        p_raw = min(out_cl.p_raw, out_kf.p_raw)
        p_cal = min(out_cl.p_calibrated, out_kf.p_calibrated)
        z_cons = min(out_cl.z_score, out_kf.z_score)

        pred = self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=p_raw,
            p_cal=p_cal,
            z_score=z_cons,
            details={"vol_eff": vol, "alpha": snapshot.twap_locked_alpha},
        )
        if not pred.passes_model_band:
            return pred

        early_min = float(self.spec.parameters.get("early_price_min", 0.90))
        early_z_min = float(self.spec.parameters.get("early_z_min", 1.55))
        unlock_el = float(self.spec.parameters.get("unlock_elapsed", 255.0))
        unlock_alpha = float(self.spec.parameters.get("unlock_alpha", 0.25))
        unlock_twap_z = float(self.spec.parameters.get("unlock_twap_z", 0.70))

        if pred.ask_price >= early_min and pred.z_score >= early_z_min:
            return pred

        sign = 1.0 if side == "Up" else -1.0
        twap_z = _twap_z_score(snapshot, side, vol)
        er_ok = math.isfinite(snapshot.kaufman_er_120s) and snapshot.kaufman_er_120s >= 0.20
        vr_ok = math.isfinite(snapshot.variance_ratio_q4) and snapshot.variance_ratio_q4 >= 1.00
        vel_ok = math.isfinite(snapshot.vel_15s) and (snapshot.vel_15s * sign) >= 0.0
        unlocked = (
            snapshot.elapsed_sec >= unlock_el
            and snapshot.twap_locked_alpha >= unlock_alpha
            and twap_z >= unlock_twap_z
            and er_ok
            and vr_ok
            and vel_ok
        )
        if not unlocked:
            return dataclasses.replace(pred, passes_model_band=False)
        return pred


class ConsensusMicroPredictor(BasePredictor):
    """M50_ConsensusMicro90: Feed consensus + partial TWAP + changepoint vol + obi_top3 book penalty."""

    def _compute_prob(self, snapshot: FeatureSnapshot, side: str) -> Tuple[float, float, float, float]:
        cl_spot = pick_spot_for_model(snapshot, False)
        kf_spot = snapshot.kalman_cl_latent if snapshot.kalman_cl_latent > 0 else cl_spot
        vol_cp = snapshot.vol_changepoint if (math.isfinite(snapshot.vol_changepoint) and snapshot.vol_changepoint > 0) else snapshot.vol_30s
        vol = max(snapshot.vol_30s, vol_cp, 1e-6)
        locked = _locked_partial_twap(snapshot)
        out_cl = self._prob_model.compute_twap_probability(
            current_price=cl_spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked,
        )
        out_kf = self._prob_model.compute_twap_probability(
            current_price=kf_spot,
            strike_price_K=snapshot.strike_price_k,
            time_left_sec=snapshot.tau_sec,
            vol_per_sec=vol,
            side=side,
            twap_window_sec=60.0,
            locked_twap_price=locked,
        )
        p_raw = min(out_cl.p_raw, out_kf.p_raw)
        p_cons = min(out_cl.p_calibrated, out_kf.p_calibrated)
        z_cons = min(out_cl.z_score, out_kf.z_score)

        sb = snapshot.side_book(side)
        sp = sb.get("spread", 0.01)
        obi_top3 = sb.get("obi_top3", 0.5)
        obi_centered = (2.0 * float(obi_top3) - 1.0) if math.isfinite(obi_top3) else 0.0
        sp_pen_k = float(self.spec.parameters.get("spread_penalty", 0.35))
        obi_pen_k = float(self.spec.parameters.get("obi_penalty", 0.020))
        sp_excess = max(0.0, (sp if math.isfinite(sp) else 0.04) - 0.02)
        obi_neg = max(0.0, -obi_centered)
        penalty = sp_pen_k * sp_excess + obi_pen_k * obi_neg
        return p_raw, clamp_prob(p_cons - penalty), z_cons, penalty

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        p_raw, p_cal, z_cons, penalty = self._compute_prob(snapshot, side)
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=p_raw,
            p_cal=p_cal,
            z_score=z_cons,
            details={"book_penalty": round(penalty, 5)},
        )


class LockedTwapVaultPredictor(BasePredictor):
    """M51_LockedTwapVault91: Late settlement-locked specialist requiring twap_locked_alpha >= min_alpha + Student-t."""

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        nu = float(self.spec.parameters.get("nu", 6.0))
        min_alpha = float(self.spec.parameters.get("min_alpha", 0.13))
        spot = pick_spot_for_model(snapshot, False)
        locked = _locked_partial_twap(snapshot)
        alpha = max(0.0, min(1.0, float(snapshot.twap_locked_alpha)))
        s_eff = (alpha * locked + (1.0 - alpha) * spot) if (locked is not None and alpha > 0.0) else spot
        vol_cp = snapshot.vol_changepoint if (math.isfinite(snapshot.vol_changepoint) and snapshot.vol_changepoint > 0) else snapshot.vol_30s
        vol = max(snapshot.vol_30s, 0.90 * vol_cp, 1e-6)
        tau_eff = effective_twap_tau(snapshot.tau_sec)
        z_std = _signed_log_dist(s_eff, snapshot.strike_price_k, side) / max(vol * math.sqrt(tau_eff), 1e-9)
        z_t = math.sqrt(nu / max(nu - 2.0, 0.5)) * z_std
        p_raw = clamp_prob(_fast_student_t_cdf(z_t, nu))
        p_cal = platt_calibrate(p_raw, self.spec.platt_a, self.spec.platt_b)
        pred = self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=p_raw,
            p_cal=p_cal,
            z_score=z_std,
            details={"twap_alpha": round(alpha, 4), "vol_eff": vol},
        )
        if alpha < min_alpha and pred.passes_model_band:
            return dataclasses.replace(pred, passes_model_band=False)
        return pred


class DynamicStackHighWRPredictor(BasePredictor):
    """M52_DynamicStackHighWR: Causal expanding meta-blend of TrueTwapBridge, ChangepointStudentT & ConsensusMicro."""

    def __init__(self, spec):  # type: ignore[no-untyped-def]
        super().__init__(spec)
        self._exp_a = TrueTwapBridgePredictor(spec)
        self._exp_b = ChangepointTwapPredictor(spec)
        self._exp_c = ConsensusMicroPredictor(spec)

    def _expert_probs_up(self, snapshot: FeatureSnapshot) -> Tuple[np.ndarray, float]:
        _, p_a, z_a, _ = self._exp_a._compute_prob(snapshot, "Up")
        _, p_b, z_b, _ = self._exp_b._compute_prob(snapshot, "Up")
        _, p_c, z_c, _ = self._exp_c._compute_prob(snapshot, "Up")
        probs = np.array([clamp_prob(p_a), clamp_prob(p_b), clamp_prob(p_c)], dtype=np.float64)
        z_min_abs = min(abs(z_a), abs(z_b), abs(z_c))
        return probs, z_min_abs

    def predict_side(self, snapshot: FeatureSnapshot, session: SessionContext, side: str) -> ModelPrediction:
        _, p_a_up, z_a_up, _ = self._exp_a._compute_prob(snapshot, "Up")
        _, p_b_up, z_b_up, _ = self._exp_b._compute_prob(snapshot, "Up")
        _, p_c_up, z_c_up, _ = self._exp_c._compute_prob(snapshot, "Up")
        probs_up = np.array([clamp_prob(p_a_up), clamp_prob(p_b_up), clamp_prob(p_c_up)], dtype=np.float64)
        w = session.learners.high_wr_meta_weights
        p_up = clamp_prob(float(np.dot(w, probs_up)))
        p_cal = p_up if side == "Up" else clamp_prob(1.0 - p_up)
        if side == "Up":
            p_a_s, p_b_s, p_c_s = p_a_up, p_b_up, p_c_up
            z_a, z_b, z_c = z_a_up, z_b_up, z_c_up
        else:
            _, p_a_s, z_a, _ = self._exp_a._compute_prob(snapshot, side)
            _, p_b_s, z_b, _ = self._exp_b._compute_prob(snapshot, side)
            _, p_c_s, z_c, _ = self._exp_c._compute_prob(snapshot, side)
        z_side = min(z_a, z_b, z_c)
        p_raw = min(p_a_s, p_b_s, p_c_s)
        return self._build_prediction(
            snapshot=snapshot,
            side=side,
            raw_prob=clamp_prob(p_raw),
            p_cal=clamp_prob(min(p_cal, max(p_a_s, p_b_s))),
            z_score=z_side,
            details={"w": [round(float(x), 3) for x in w], "updates": session.learners.high_wr_meta_updates},
        )

    def on_window_settled(self, last_snapshot: FeatureSnapshot, winner: str, session: SessionContext) -> None:
        if winner not in ("Up", "Down"):
            return
        y_up = 1.0 if winner == "Up" else 0.0
        probs_up, _ = self._expert_probs_up(last_snapshot)
        w = session.learners.high_wr_meta_weights
        p_blend = float(np.dot(w, probs_up))
        grad = (p_blend - y_up) * probs_up
        eta = 0.08
        w_new = w * np.exp(-eta * np.clip(grad, -1.0, 1.0))
        s = float(np.sum(w_new))
        if s > 0 and np.all(np.isfinite(w_new)):
            session.learners.high_wr_meta_weights = w_new / s
            session.learners.high_wr_meta_updates += 1
