"""QUANT-M2 — point-in-time aware quantitative research framework.

Repository / project name
    **QUANT-M2**

Python package namespace
    **quant_next** (intentionally different from the project name; do not rename)

Design principles
    This top-level ``__init__.py`` deliberately performs **no** eager submodule
    imports and **no** I/O.  Importing ``quant_next`` must be cheap, side-effect
    free, and must not drag in optional third-party dependencies.

    Subpackages are imported explicitly by the caller::

        from quant_next.core import Security, PITTimestamp
        from quant_next.truth import BiTemporalStore
        from quant_next.accounting import TaxLotLedger, CashLedger
        from quant_next.execution import EventStore, OrderManager
        from quant_next.risk import RiskAuthority
        from quant_next.evaluation import WalkForwardValidator
        from quant_next.paper import PaperTradingEngine
        from quant_next.research import MechanismRegistry
        from quant_next.discovery import DisclosureFlowFamily

    There is **no** ``QuantSystem`` facade class in this codebase.  Earlier
    documentation referencing one was incorrect and has been corrected.
"""

from __future__ import annotations

__all__ = ["__version__", "PROJECT_NAME", "PACKAGE_NAME"]

#: Distribution version.  Keep synchronised with ``pyproject.toml``.
__version__ = "0.1.0"

#: Project / repository name.
PROJECT_NAME = "QUANT-M2"

#: Python import namespace (deliberately distinct from PROJECT_NAME).
PACKAGE_NAME = "quant_next"
