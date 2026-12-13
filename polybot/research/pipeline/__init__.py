"""
Consolidated End-to-End Quantitative Research Pipeline (`polybot/research/pipeline/`).
"""
from polybot.research.pipeline.unified_runner import (
    UnifiedPipelineConfig,
    UnifiedPipelineResult,
    UnifiedResearchPipeline,
    run_unified_pipeline,
)

__all__ = [
    "UnifiedPipelineConfig",
    "UnifiedPipelineResult",
    "UnifiedResearchPipeline",
    "run_unified_pipeline",
]
