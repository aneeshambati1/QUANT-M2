"""Evaluation module for QUANT-NEXT."""

from .metrics import PerformanceMetrics
from .walk_forward import WalkForwardValidator, WalkForwardSplit, WalkForwardResult
from .purging import PurgingEngine, DependenceEstimator
from .baselines import (
    BaselineStrategy, BuyAndHoldBaseline, CashBaseline,
    MomentumBaseline, ZeroComplexityBenchmark
)
from .experiment_manifest import ExperimentManifest, ManifestBuilder
from .evidence_registry import (
    EvidenceRegistry, HypothesisRecord, ExperimentRecord,
    HypothesisStatus, EvidenceGrade
)
from .daily_mtm import DailyMTMCalculator, DailyMTMRecord
from .trial_ledger import (
    SQLiteTrialLedger, TrialLedgerError, TrialLedgerCorruptionError, TrialState,
)
from .pit_dataset import PITDatasetBuildReport, PITTrainingDatasetBuilder
from .pit_linear_baseline import (
    PITTrainingExample, PITLinearRidgeConfig, PITLinearRidgeBaseline,
    PITLinearBaselinePrediction,
)
from .forecast_calibration import (
    ForecastCalibrationObservation, ForecastCalibrationReport,
    evaluate_forecast_calibration,
)
# The forecaster imports discovery contracts; resolve these names lazily to
# keep discovery/research/evaluation package initialization acyclic.
_DISTRIBUTIONAL_EXPORTS = {
    'PITDistributionalConfig',
    'PITCalibrationApproval',
    'PITDistributionalTrainingReport',
    'PITDistributionalForecaster',
}


def __getattr__(name):
    if name in _DISTRIBUTIONAL_EXPORTS:
        from importlib import import_module
        module = import_module('.pit_distributional_forecaster', __name__)
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


from .spa_test import SPATestResult, hansen_spa_test
from .promotion_gate import (
    PromotionPolicy, PromotionEvidence, PromotionAssessment, TopKAttribution,
    assess_promotion_evidence, assess_promotion_evidence_against_ledger,
)
from .selection_bias import (
    DeflatedSharpeResult, PBOResult,
    probabilistic_sharpe_ratio, deflated_sharpe_ratio,
    combinatorially_symmetric_cross_validation,
)

__all__ = [
    # Metrics
    'PerformanceMetrics',
    
    # Walk-forward
    'WalkForwardValidator',
    'WalkForwardSplit',
    'WalkForwardResult',
    
    # Purging
    'PurgingEngine',
    'DependenceEstimator',
    
    # Baselines
    'BaselineStrategy',
    'BuyAndHoldBaseline',
    'CashBaseline',
    'MomentumBaseline',
    'ZeroComplexityBenchmark',
    
    # Manifests
    'ExperimentManifest',
    'ManifestBuilder',
    
    # Evidence
    'EvidenceRegistry',
    'HypothesisRecord',
    'ExperimentRecord',
    'HypothesisStatus',
    'EvidenceGrade',
    
    # MTM
    'DailyMTMCalculator',
    'DailyMTMRecord',
    'SQLiteTrialLedger',
    'TrialLedgerError',
    'TrialLedgerCorruptionError',
    'TrialState',
    'DeflatedSharpeResult',
    'PBOResult',
    'probabilistic_sharpe_ratio',
    'deflated_sharpe_ratio',
    'combinatorially_symmetric_cross_validation',
    'SPATestResult',
    'hansen_spa_test',
    'PromotionPolicy', 'PromotionEvidence', 'PromotionAssessment',
    'TopKAttribution', 'assess_promotion_evidence',
    'assess_promotion_evidence_against_ledger',
    'ForecastCalibrationObservation',
    'ForecastCalibrationReport',
    'evaluate_forecast_calibration',
    'PITDatasetBuildReport', 'PITTrainingDatasetBuilder',
    'PITTrainingExample', 'PITLinearRidgeConfig',
    'PITLinearRidgeBaseline', 'PITLinearBaselinePrediction',
    'PITDistributionalConfig', 'PITCalibrationApproval',
    'PITDistributionalTrainingReport', 'PITDistributionalForecaster',
]
