"""Discovery families for QUANT-NEXT.

Each family implements a specific economic mechanism for
identifying tradeable opportunities. Families are registered
with the mechanism registry and evaluated through the standard
validation pipeline.
"""

from .base import DiscoveryFamily, DiscoverySignal, SignalStrength
from .pit_pipeline import (
    PITDiscoveryPipeline,
    PITDiscoveryScanRejected,
    PITDiscoveryScanReport,
    PITDiscoveryScanResult,
)
from .disclosure_flow import DisclosureFlowFamily
from .pit_earnings_surprise import (
    EarningsEvidenceGrade,
    PITEarningsInputFiles,
    PITEarningsSourceFile,
    PITEarningsScanReport,
    PITEarningsScanResult,
    PITEarningsInputRejected,
    PITEarningsSurpriseFamily,
)

__all__ = [
    'DiscoveryFamily',
    'DiscoverySignal',
    'SignalStrength',
    'PITDiscoveryPipeline',
    'PITDiscoveryScanRejected',
    'PITDiscoveryScanReport',
    'PITDiscoveryScanResult',
    'DisclosureFlowFamily',
    'EarningsEvidenceGrade',
    'PITEarningsInputFiles',
    'PITEarningsSourceFile',
    'PITEarningsScanReport',
    'PITEarningsScanResult',
    'PITEarningsInputRejected',
    'PITEarningsSurpriseFamily',
]
