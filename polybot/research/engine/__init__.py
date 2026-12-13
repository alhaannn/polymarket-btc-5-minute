"""
Phase 2C Research Execution Engine (`R01-R50` Evaluators, `SimBroker`, `SessionRunner`).
"""
from polybot.research.engine.rule_evaluator import (
    ExitDecision,
    MultiRuleEvaluator,
    TickEvalDecision,
    apply_rule_sizing_modifiers,
    evaluate_post_entry_exits,
)
from polybot.research.engine.session_runner import (
    SessionRunner,
    SimulationReport,
    run_configurations_parallel,
)
from polybot.research.engine.sim_broker import SimBroker, SimOrder, SimPosition

__all__ = [
    "TickEvalDecision",
    "ExitDecision",
    "MultiRuleEvaluator",
    "apply_rule_sizing_modifiers",
    "evaluate_post_entry_exits",
    "SimOrder",
    "SimPosition",
    "SimBroker",
    "SimulationReport",
    "SessionRunner",
    "run_configurations_parallel",
]
