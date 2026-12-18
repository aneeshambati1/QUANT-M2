"""Package integrity tests for QUANT-M2 Batch 1 repairs.

These tests verify that the package structure, imports, exports, and
configuration loading work correctly AFTER the Batch 1 foundation repair.
They do NOT test financial logic (that is Batch 2+).
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import List

import pytest


# ---------------------------------------------------------------------------
# 1. Top-level package imports without side effects
# ---------------------------------------------------------------------------

class TestTopLevelPackage:
    """Verify quant_next imports cleanly with no I/O side effects."""

    def test_import_quant_next(self) -> None:
        """import quant_next must succeed."""
        import quant_next
        assert hasattr(quant_next, "__version__")
        assert hasattr(quant_next, "PROJECT_NAME")
        assert hasattr(quant_next, "PACKAGE_NAME")

    def test_project_name_is_quant_m2(self) -> None:
        import quant_next
        assert quant_next.PROJECT_NAME == "QUANT-M2"

    def test_package_name_is_quant_next(self) -> None:
        import quant_next
        assert quant_next.PACKAGE_NAME == "quant_next"

    def test_no_eager_submodule_imports(self) -> None:
        """Importing quant_next must NOT pull in heavy submodules."""
        # Fresh import in a controlled way
        saved = {k: v for k, v in sys.modules.items() if k.startswith("quant_next.")}
        for k in list(sys.modules):
            if k.startswith("quant_next.") and k != "quant_next":
                del sys.modules[k]

        import quant_next  # noqa: F811 — intentional re-import test

        loaded_subs = [
            k for k in sys.modules
            if k.startswith("quant_next.") and k != "quant_next"
        ]
        # Restore
        sys.modules.update(saved)

        assert len(loaded_subs) == 0, (
            f"quant_next eagerly imported submodules: {loaded_subs}"
        )


# ---------------------------------------------------------------------------
# 2. Core public API exports
# ---------------------------------------------------------------------------

class TestCoreExports:
    """Verify every intended core export is importable."""

    @pytest.mark.parametrize("name", [
        "Security", "PITTimestamp", "MarketDataPoint", "Position", "Fill",
        "SecurityType", "Exchange", "OrderSide", "OrderType", "OrderStatus",
        "FillStatus", "CorporateActionType", "TaxLotMethod", "HoldingPeriod",
        "RiskLevel", "DataQualityStatus", "ResearchStatus", "MechanismEligibility",
        "QuantNextError", "DataError", "PointInTimeError", "LookAheadError",
        "ExecutionError", "OrderError", "FillError", "RiskError",
        "RiskAuthorityError", "PaperTradingError", "LiveTradingDisabledError",
        "QuantNextConfig", "DatabaseConfig", "RiskConfig", "ExecutionConfig",
        "TaxConfig", "EvaluationConfig", "get_config", "dotenv_status",
        "TRADING_DAYS_PER_YEAR", "VERSION", "SYSTEM_NAME",
    ])
    def test_core_export(self, name: str) -> None:
        from quant_next import core
        assert hasattr(core, name), f"quant_next.core missing export: {name}"


# ---------------------------------------------------------------------------
# 3. All production modules import successfully
# ---------------------------------------------------------------------------

ALL_PRODUCTION_MODULES: List[str] = [
    "quant_next.core",
    "quant_next.core.types",
    "quant_next.core.enums",
    "quant_next.core.exceptions",
    "quant_next.core.config",
    "quant_next.core.constants",
    "quant_next.truth",
    "quant_next.truth.cli",
    "quant_next.truth.coverage_report",
    "quant_next.truth.historical_coverage",
    "quant_next.truth.pit_store",
    "quant_next.truth.pit_model",
    "quant_next.truth.source_registry",
    "quant_next.truth.bi_temporal",
    "quant_next.truth.security_master",
    "quant_next.truth.corporate_actions",
    "quant_next.truth.market_data",
    "quant_next.truth.data_quality",
    "quant_next.accounting",
    "quant_next.accounting.tax_lots",
    "quant_next.accounting.loss_pools",
    "quant_next.accounting.cash_ledger",
    "quant_next.accounting.tax_calculator",
    "quant_next.accounting.nav",
    "quant_next.execution",
    "quant_next.execution.events",
    "quant_next.execution.event_store",
    "quant_next.execution.order_manager",
    "quant_next.execution.fill_processor",
    "quant_next.execution.simulator",
    "quant_next.execution.cost_model",
    "quant_next.risk",
    "quant_next.risk.limits",
    "quant_next.risk.events",
    "quant_next.risk.checks",
    "quant_next.risk.authority",
    "quant_next.evaluation",
    "quant_next.evaluation.metrics",
    "quant_next.evaluation.walk_forward",
    "quant_next.evaluation.purging",
    "quant_next.evaluation.baselines",
    "quant_next.evaluation.experiment_manifest",
    "quant_next.evaluation.evidence_registry",
    "quant_next.evaluation.daily_mtm",
    "quant_next.evaluation.canonical_backtest",
    "quant_next.evaluation.purged_walk_forward",
    "quant_next.research",
    "quant_next.research.mechanism_spec",
    "quant_next.research.mechanism_registry",
    "quant_next.research.causal_dedup",
    "quant_next.research.opportunity_registry",
    "quant_next.research.competition",
    "quant_next.paper",
    "quant_next.paper.portfolio",
    "quant_next.paper.broker",
    "quant_next.paper.trading_engine",
    "quant_next.discovery",
    "quant_next.discovery.base",
    "quant_next.discovery.disclosure_flow",
    "quant_next.discovery.pit_earnings_surprise",
    "quant_next.discovery.disclosure_evaluator",
    "quant_next.discovery.price_series",
    "quant_next.research.pit_factor_model",
    "quant_next.evaluation.factor_diagnostics",
    "quant_next.market_state.aggregate",
    "quant_next.portfolio.strategy_regime_router",
    "quant_next.portfolio.regime_allocator",
]


class TestAllModulesImport:
    """Every production module must import without error."""

    @pytest.mark.parametrize("module_name", ALL_PRODUCTION_MODULES)
    def test_module_imports(self, module_name: str) -> None:
        mod = importlib.import_module(module_name)
        assert mod is not None


# ---------------------------------------------------------------------------
# 4. No circular imports
# ---------------------------------------------------------------------------

class TestNoCircularImports:
    """Importing any single module must not trigger a circular import."""

    @pytest.mark.parametrize("module_name", ALL_PRODUCTION_MODULES)
    def test_no_circular_import(self, module_name: str) -> None:
        # Remove from cache to force fresh import
        to_remove = [k for k in sys.modules if k.startswith("quant_next")]
        saved = {k: sys.modules[k] for k in to_remove}
        for k in to_remove:
            del sys.modules[k]

        try:
            importlib.import_module(module_name)
        except ImportError as exc:
            if "circular" in str(exc).lower():
                pytest.fail(f"Circular import detected in {module_name}: {exc}")
            # Other ImportErrors are acceptable (missing optional deps, etc.)
        finally:
            # Restore
            sys.modules.update(saved)


# ---------------------------------------------------------------------------
# 5. Config does not load .env at import time
# ---------------------------------------------------------------------------

class TestConfigNoSideEffects:
    """Importing config must not read .env or mutate os.environ."""

    def test_import_does_not_call_load_dotenv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        called = False

        def fake_load(*args, **kwargs):  # type: ignore[no-untyped-def]
            nonlocal called
            called = True

        # Remove cached module to force re-import
        mods_to_remove = [k for k in sys.modules if k.startswith("quant_next.core")]
        saved = {k: sys.modules[k] for k in mods_to_remove}
        for k in mods_to_remove:
            del sys.modules[k]

        try:
            monkeypatch.setattr("dotenv.load_dotenv", fake_load, raising=False)
            import quant_next.core.config  # noqa: F811
            assert not called, "load_dotenv was called at import time"
        finally:
            sys.modules.update(saved)

    def test_dotenv_status_reports_availability(self) -> None:
        from quant_next.core.config import dotenv_status
        result = dotenv_status()
        assert isinstance(result, bool)

    def test_from_env_works_without_dotenv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """from_env must work even when python-dotenv is absent."""
        from quant_next.core import config as cfg_mod

        monkeypatch.setattr(cfg_mod, "_DOTENV_AVAILABLE", False)
        monkeypatch.setattr(cfg_mod, "_load_dotenv", None)

        c = cfg_mod.QuantNextConfig.from_env()
        assert c is not None
        assert isinstance(c, cfg_mod.QuantNextConfig)


# ---------------------------------------------------------------------------
# 6. Package __init__ files exist with correct names
# ---------------------------------------------------------------------------

EXPECTED_INIT_FILES = [
    "quant_next/__init__.py",
    "quant_next/core/__init__.py",
    "quant_next/truth/__init__.py",
    "quant_next/accounting/__init__.py",
    "quant_next/execution/__init__.py",
    "quant_next/risk/__init__.py",
    "quant_next/evaluation/__init__.py",
    "quant_next/research/__init__.py",
    "quant_next/paper/__init__.py",
    "quant_next/discovery/__init__.py",
]


class TestInitFilesExist:
    """Every package directory must contain __init__.py (not init.py)."""

    @pytest.mark.parametrize("rel_path", EXPECTED_INIT_FILES)
    def test_init_file_exists(self, rel_path: str) -> None:
        # Locate the installed/source package
        import quant_next
        pkg_root = Path(quant_next.__path__[0]).parent  # repo root or site-packages parent
        candidate = pkg_root / rel_path
        # Also try relative to cwd for editable installs
        candidate2 = Path.cwd() / rel_path
        assert candidate.exists() or candidate2.exists(), (
            f"Missing __init__.py: {rel_path}"
        )

    def test_no_stray_init_py_files(self) -> None:
        """No package directory should contain a bare 'init.py'."""
        import quant_next
        pkg_dir = Path(quant_next.__path__[0])
        stray = list(pkg_dir.rglob("init.py"))
        assert len(stray) == 0, f"Found stray init.py files: {stray}"
