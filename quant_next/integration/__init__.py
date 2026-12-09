"""Integration layer connecting discovery → optimizer → execution → risk.

Phase 5: Wires all components into a live trading loop while preserving
the independent Risk Kernel's absolute authority. The orchestrator
proposes; the kernel disposes. No bypass path exists.
"""

from quant_next.integration.orchestrator import TradingOrchestrator, OrchestratorConfig

__all__ = ["TradingOrchestrator", "OrchestratorConfig"]
