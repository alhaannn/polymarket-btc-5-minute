"""
Predictor Factory & Registry Mapping Every ModelSpec (`M01-M30`) to Its Adapter.
"""
from __future__ import annotations

from typing import Dict, Type

from polybot.research.models import get_model
from polybot.research.predictors.advanced_models import (
    BetaBinomialPredictor,
    ChangepointTwapPredictor,
    ChangepointVolPredictor,
    ConsensusMicroPredictor,
    CornishFisherPredictor,
    DualBandAlphaKellyPredictor,
    DualTwapAnchorPredictor,
    DynamicStackHighWRPredictor,
    HawkesOrderflowPredictor,
    KalmanBasisPredictor,
    KalmanStudentTPredictor,
    LockedTwapVaultPredictor,
    M31ConfluencePredictor,
    MicroBookConservativePredictor,
    MomentumDriftPredictor,
    NetUtilitySpreadPredictor,
    OUMeanRevPredictor,
    OnlineLogisticPredictor,
    OrderbookMicropricePredictor,
    ParkinsonRangePredictor,
    RegimeMixturePredictor,
    StackedMetaPredictor,
    StrictConsensusPredictor,
    StudentTConsPredictor,
    StudentTPredictor,
    TWAPBridgeVolPredictor,
    TrueTwapBridgePredictor,
    TwapLockLatePredictor,
    WorstCaseVolPredictor,
)
from polybot.research.predictors.base import BasePredictor
from polybot.research.predictors.baseline_models import BrownianPlattPredictor, PlattWFPredictor

PREDICTOR_CLASS_MAP: Dict[str, Type[BasePredictor]] = {
    "M01_B0": BrownianPlattPredictor,
    "M02_B9": BrownianPlattPredictor,
    "M03_B11": BrownianPlattPredictor,
    "M04_Wide180": BrownianPlattPredictor,
    "M05_180_245": BrownianPlattPredictor,
    "M06_200_255": BrownianPlattPredictor,
    "M07_E35_Z13": BrownianPlattPredictor,
    "M08_087_095": BrownianPlattPredictor,
    "M09_088_094": BrownianPlattPredictor,
    "M10_Z16": BrownianPlattPredictor,
    "M11_E45_Z11": BrownianPlattPredictor,
    "M12_240_280": BrownianPlattPredictor,
    "M13_BnLead": BrownianPlattPredictor,
    "M14_PlattWF": PlattWFPredictor,
    "M15_EarlyExit": BrownianPlattPredictor,
    "M16_StudentT": StudentTPredictor,
    "M17_ParkinsonRange": ParkinsonRangePredictor,
    "M18_OUMeanRev": OUMeanRevPredictor,
    "M19_MomentumDrift": MomentumDriftPredictor,
    "M20_OrderbookMicroprice": OrderbookMicropricePredictor,
    "M21_OnlineLogistic": OnlineLogisticPredictor,
    "M22_BetaBinomial": BetaBinomialPredictor,
    "M23_KalmanBasisLead": KalmanBasisPredictor,
    "M24_HawkesOrderflow": HawkesOrderflowPredictor,
    "M25_RegimeMixture": RegimeMixturePredictor,
    "M26_ChangepointVol": ChangepointVolPredictor,
    "M27_CornishFisher": CornishFisherPredictor,
    "M28_TWAPBridgeVol": TWAPBridgeVolPredictor,
    "M29_NetUtilitySpread": NetUtilitySpreadPredictor,
    "M30_StackedMeta": StackedMetaPredictor,
    "M31_M09_M10_Confluence": M31ConfluencePredictor,
    "M32_KalmanTight235": KalmanBasisPredictor,
    "M33_TWAPBridgeTight240": TWAPBridgeVolPredictor,
    "M34_KalmanStudentT": KalmanStudentTPredictor,
    "M35_LateZ16TWAP": BrownianPlattPredictor,
    "M36_HawkesTight230": HawkesOrderflowPredictor,
    "M37_TwapLockLate88": TwapLockLatePredictor,
    "M38_StrictConsensus88": StrictConsensusPredictor,
    "M39_HighConv90_96": BrownianPlattPredictor,
    "M40_UltraSafe91_97": BrownianPlattPredictor,
    "M41_ChanVolBridge87": WorstCaseVolPredictor,
    "M42_StudentT_Cons88": StudentTConsPredictor,
    "M43_WideVolTrend86": TwapLockLatePredictor,
    "M44_DualTwapAnchor87": DualTwapAnchorPredictor,
    "M45_MicroBook88": MicroBookConservativePredictor,
    "M46_M08_Refined88": TwapLockLatePredictor,
    "M47_TrueTwapBridge90": TrueTwapBridgePredictor,
    "M48_ChangepointTwap90": ChangepointTwapPredictor,
    "M49_DualBandAlphaKelly": DualBandAlphaKellyPredictor,
    "M50_ConsensusMicro90": ConsensusMicroPredictor,
    "M51_LockedTwapVault91": LockedTwapVaultPredictor,
    "M52_DynamicStackHighWR": DynamicStackHighWRPredictor,
}


def create_predictor(model_identifier: str) -> BasePredictor:
    """Instantiate unified causal `BasePredictor` for any of the 30 registered models."""
    spec = get_model(model_identifier)
    cls = PREDICTOR_CLASS_MAP[spec.model_id]
    return cls(spec)
