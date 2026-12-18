"""Portfolio allocation and adaptive position management.

Phase 3C: Lightweight allocator + adaptive exits.
This is a RESEARCH BENCHMARK allocator, NOT the final joint optimizer.
It provides functional capital competition between signals while
preserving the independent Risk Kernel's authority.
"""

from quant_next.portfolio.allocator import SignalAllocator, AllocationDecision
from quant_next.portfolio.adaptive_exit import AdaptiveExitEngine, ExitSignal
from quant_next.portfolio.scenario_generation import (
    HistoricalReturnObservation,
    PITHistoricalReturnPanel,
    MovingBlockBootstrapScenarioGenerator,
    ScenarioGenerationRejected,
)
from quant_next.portfolio.forecast_conditioning import (
    ScenarioConditioningRejected,
    condition_joint_scenarios,
)
from quant_next.portfolio.scenario_optimizer import (
    JointReturnScenario,
    JointScenarioSet,
    PortfolioCandidate,
    ScenarioAllocation,
    ScenarioOptimizationResult,
    ScenarioStabilityRun,
    ScenarioStabilityAssessment,
    ScenarioOptimizationRejected,
    ScenarioPortfolioOptimizer,
)

__all__ = [
    "SignalAllocator",
    "AllocationDecision",
    "AdaptiveExitEngine",
    "ExitSignal",
    "HistoricalReturnObservation",
    "PITHistoricalReturnPanel",
    "MovingBlockBootstrapScenarioGenerator",
    "ScenarioGenerationRejected",
    "JointReturnScenario",
    "JointScenarioSet",
    "PortfolioCandidate",
    "ScenarioAllocation",
    "ScenarioOptimizationResult",
    "ScenarioStabilityRun",
    "ScenarioStabilityAssessment",
    "ScenarioOptimizationRejected",
    "ScenarioPortfolioOptimizer",
    "ScenarioConditioningRejected",
    "condition_joint_scenarios",
]
