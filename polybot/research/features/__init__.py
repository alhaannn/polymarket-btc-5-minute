"""
Causal Feature Extraction & Cross-Window Session State (`Phase 2B`).
"""
from polybot.research.features.extractors import (
    ChangepointMomentTracker,
    DriftTrendTracker,
    KalmanBasisFilter,
    OUEquilibriumTracker,
    OrderflowHawkesTracker,
    ParkinsonRangeTracker,
    PartialTwapTracker,
    extract_side_book_metrics,
)
from polybot.research.features.pipeline import CausalFeaturePipeline, FeatureSnapshot
from polybot.research.features.precompute import (
    PrecomputedWindowPanel,
    precompute_window_feature_panels,
    strip_raw_ticks,
)
from polybot.research.features.replay_stream import stream_window_features
from polybot.research.features.session import (
    OnlineLearnerStates,
    SessionContext,
    SettledTradeOutcome,
    SettledWindowSummary,
)

__all__ = [
    "ParkinsonRangeTracker",
    "OUEquilibriumTracker",
    "DriftTrendTracker",
    "KalmanBasisFilter",
    "OrderflowHawkesTracker",
    "ChangepointMomentTracker",
    "PartialTwapTracker",
    "extract_side_book_metrics",
    "FeatureSnapshot",
    "CausalFeaturePipeline",
    "PrecomputedWindowPanel",
    "precompute_window_feature_panels",
    "strip_raw_ticks",
    "stream_window_features",
    "SessionContext",
    "SettledWindowSummary",
    "SettledTradeOutcome",
    "OnlineLearnerStates",
]
