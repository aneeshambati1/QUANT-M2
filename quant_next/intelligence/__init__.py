"""Intelligence core: the layer that was missing.

Components:
- NewsEngine: event ingestion, impact scoring, novelty decay, entity sentiment
- PredictiveEngine: online-learning calibrated probability models per horizon
- ConvictionAllocator: fractional-Kelly sizing with evidence gates (up to 70%)
- ContrarianDetector: panic/overreaction detection with structural-decline filter
- IntradayScheduler: 4 daily checkpoints + event-triggered activation
- NightSystem: overnight research loop producing next-day battle plans

HONEST SCOPE: these provide CAPABILITY. Profitability is unproven until
real-data walk-forward validation. No component promises returns.
"""

from quant_next.intelligence.news_engine import NewsEngine, NewsEvent
from quant_next.intelligence.predictive_engine import PredictiveEngine, Prediction
from quant_next.intelligence.conviction_allocator import ConvictionAllocator, ConvictionDecision
from quant_next.intelligence.contrarian import ContrarianDetector, ContrarianSignal
from quant_next.intelligence.intraday_scheduler import IntradayScheduler
from quant_next.intelligence.night_system import NightSystem, BattlePlan
from quant_next.intelligence.evidence_verification import (
    EvidenceDocument, ClaimEvidenceSpan, VerifiedClaimEvidence,
    EvidenceVerificationError, SourceGrade, verify_claim_evidence,
)

__all__ = [
    "NewsEngine", "NewsEvent",
    "PredictiveEngine", "Prediction",
    "ConvictionAllocator", "ConvictionDecision",
    "ContrarianDetector", "ContrarianSignal",
    "IntradayScheduler",
    "NightSystem", "BattlePlan",
    "EvidenceDocument", "ClaimEvidenceSpan", "VerifiedClaimEvidence",
    "EvidenceVerificationError", "SourceGrade", "verify_claim_evidence",
]
