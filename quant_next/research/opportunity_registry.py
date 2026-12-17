"""Opportunity registry with full provenance tracking.

Every discovered candidate opportunity is recorded here, whether
it is ultimately traded, rejected, or missed. This enables:
- Missed opportunity analysis
- Selection bias measurement
- Counterfactual evaluation
- Causal-source deduplication
"""

from datetime import datetime, date
from decimal import Decimal
from typing import Dict, List, Optional, Any, Set
import json
from uuid import UUID, uuid4
from dataclasses import dataclass, field
from enum import Enum
import logging
import math

from quant_next.research.mechanism_spec import MechanismHorizon
from quant_next.research.causal_dedup import CausalDeduplicator

logger = logging.getLogger(__name__)


class OpportunityOutcome(Enum):
    """Final outcome of an opportunity."""
    TRADED = "traded"
    REJECTED_RISK = "rejected_risk"
    REJECTED_EVALUATION = "rejected_evaluation"
    REJECTED_CAPACITY = "rejected_capacity"
    MISSED_NO_SIGNAL = "missed_no_signal"
    MISSED_DATA_GAP = "missed_data_gap"
    EXPIRED = "expired"
    PENDING = "pending"


@dataclass
class OpportunityRecord:
    """Complete record of a discovered opportunity.
    
    Preserves the full decision context at discovery time,
    enabling later counterfactual analysis.
    """
    opportunity_id: UUID
    security_id: UUID
    mechanism_spec_id: UUID
    family: str
    discovered_at: datetime
    discovery_date: date
    
    # Decision context at discovery
    thesis: str
    supporting_evidence: List[str]
    contradicting_evidence: List[str]
    bear_case: str
    
    # Quantitative attributes
    expected_horizon: MechanismHorizon
    estimated_capacity: Optional[Decimal]
    estimated_edge: Optional[Decimal] = None
    confidence_score: Optional[float] = None
    
    # Execution attributes
    executability_assessment: str = ""
    liquidity_score: Optional[float] = None
    circuit_risk: bool = False
    
    # Outcome tracking
    outcome: OpportunityOutcome = OpportunityOutcome.PENDING
    outcome_reason: str = ""
    outcome_date: Optional[date] = None
    
    # Post-discovery tracking
    actual_return: Optional[Decimal] = None
    actual_hold_days: Optional[int] = None
    
    # Provenance
    causal_source_id: Optional[UUID] = None
    data_snapshot_id: str = ""
    model_version: str = ""
    
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name, value in (
            ("opportunity_id", self.opportunity_id),
            ("security_id", self.security_id),
            ("mechanism_spec_id", self.mechanism_spec_id),
        ):
            if not isinstance(value, UUID):
                raise TypeError(f"{name} must be a UUID")
        if not isinstance(self.family, str) or not self.family.strip():
            raise ValueError("family must be a non-empty string")
        if not isinstance(self.discovered_at, datetime) or self.discovered_at.tzinfo is None or self.discovered_at.utcoffset() is None:
            raise ValueError("discovered_at must be a timezone-aware datetime")
        if type(self.discovery_date) is not date:
            raise TypeError("discovery_date must be a datetime.date")
        for name, value in (
            ("thesis", self.thesis),
            ("bear_case", self.bear_case),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        for name, values in (
            ("supporting_evidence", self.supporting_evidence),
            ("contradicting_evidence", self.contradicting_evidence),
        ):
            if not isinstance(values, list) or any(
                not isinstance(item, str) or not item.strip() for item in values
            ):
                raise ValueError(f"{name} must be a list of non-empty strings")
        if not isinstance(self.expected_horizon, MechanismHorizon):
            raise TypeError("expected_horizon must be a MechanismHorizon")
        if self.estimated_capacity is not None and (
            not isinstance(self.estimated_capacity, Decimal)
            or not self.estimated_capacity.is_finite()
            or self.estimated_capacity <= 0
        ):
            raise ValueError("estimated_capacity must be a positive finite Decimal or None")
        if self.estimated_edge is not None and (
            not isinstance(self.estimated_edge, Decimal) or not self.estimated_edge.is_finite()
        ):
            raise ValueError("estimated_edge must be a finite Decimal or None")
        for name, value in (
            ("confidence_score", self.confidence_score),
            ("liquidity_score", self.liquidity_score),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or not 0.0 <= float(value) <= 1.0
            ):
                raise ValueError(f"{name} must be finite and in [0, 1], or None")
        if not isinstance(self.executability_assessment, str):
            raise TypeError("executability_assessment must be a string")
        if not isinstance(self.circuit_risk, bool):
            raise TypeError("circuit_risk must be a boolean")
        if not isinstance(self.outcome, OpportunityOutcome):
            raise TypeError("outcome must be an OpportunityOutcome")
        if not isinstance(self.outcome_reason, str):
            raise TypeError("outcome_reason must be a string")
        if self.outcome_date is not None and type(self.outcome_date) is not date:
            raise TypeError("outcome_date must be a datetime.date or None")
        if self.outcome is OpportunityOutcome.PENDING:
            if self.outcome_date is not None:
                raise ValueError("pending opportunity cannot have an outcome_date")
            if self.actual_return is not None or self.actual_hold_days is not None:
                raise ValueError("pending opportunity cannot have realized outcome metrics")
        elif self.outcome_date is None or self.outcome_date < self.discovery_date:
            raise ValueError("resolved opportunity requires an outcome_date on/after discovery_date")
        if self.actual_return is not None and (
            not isinstance(self.actual_return, Decimal) or not self.actual_return.is_finite()
        ):
            raise ValueError("actual_return must be a finite Decimal or None")
        if self.actual_hold_days is not None and (
            isinstance(self.actual_hold_days, bool)
            or not isinstance(self.actual_hold_days, int)
            or self.actual_hold_days < 0
        ):
            raise ValueError("actual_hold_days must be a non-negative integer or None")
        if self.causal_source_id is not None and not isinstance(self.causal_source_id, UUID):
            raise TypeError("causal_source_id must be a UUID or None")
        if not isinstance(self.data_snapshot_id, str) or not isinstance(self.model_version, str):
            raise TypeError("data_snapshot_id and model_version must be strings")
        if not isinstance(self.metadata, dict):
            raise TypeError("metadata must be a dictionary")
        try:
            json.dumps(self.metadata, sort_keys=True, allow_nan=False, default=str)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"metadata must be finite JSON-compatible data: {exc}") from exc

    def to_dict(self) -> Dict[str, Any]:
        return {
            'opportunity_id': str(self.opportunity_id),
            'security_id': str(self.security_id),
            'mechanism_spec_id': str(self.mechanism_spec_id),
            'family': self.family,
            'discovered_at': self.discovered_at.isoformat(),
            'discovery_date': self.discovery_date.isoformat(),
            'thesis': self.thesis,
            'supporting_evidence': self.supporting_evidence,
            'contradicting_evidence': self.contradicting_evidence,
            'bear_case': self.bear_case,
            'expected_horizon': self.expected_horizon.value,
            'estimated_capacity': str(self.estimated_capacity) if self.estimated_capacity is not None else None,
            'estimated_edge': str(self.estimated_edge) if self.estimated_edge is not None else None,
            'confidence_score': self.confidence_score,
            'executability_assessment': self.executability_assessment,
            'circuit_risk': self.circuit_risk,
            'outcome': self.outcome.value,
            'outcome_reason': self.outcome_reason,
            'actual_return': str(self.actual_return) if self.actual_return is not None else None,
            'causal_source_id': str(self.causal_source_id) if self.causal_source_id else None,
            'outcome_date': self.outcome_date.isoformat() if self.outcome_date else None,
            'actual_hold_days': self.actual_hold_days,
            'data_snapshot_id': self.data_snapshot_id,
            'model_version': self.model_version,
            'metadata': self.metadata,
        }


class OpportunityRegistry:
    """Registry for all discovered opportunities.
    
    Tracks every candidate regardless of outcome. Rejected and
    missed opportunities are as valuable as traded ones for
    measuring selection bias and improving discovery.
    """
    
    def __init__(self, deduplicator: Optional[CausalDeduplicator] = None):
        self._opportunities: Dict[UUID, OpportunityRecord] = {}
        self._dedup = deduplicator or CausalDeduplicator()
        self._security_index: Dict[UUID, List[UUID]] = {}
        self._family_index: Dict[str, List[UUID]] = {}
        self._date_index: Dict[date, List[UUID]] = {}
    
    @property
    def deduplicator(self) -> CausalDeduplicator:
        """Access the causal deduplicator."""
        return self._dedup
    
    def register(self, record: OpportunityRecord) -> UUID:
        """Register a new opportunity.
        
        Args:
            record: Complete opportunity record
            
        Returns:
            opportunity_id
        """
        if not isinstance(record, OpportunityRecord):
            raise TypeError("record must be an OpportunityRecord")
        opp_id = record.opportunity_id
        existing = self._opportunities.get(opp_id)
        if existing is not None:
            # Repeated scans may occur after restarts. Treat the same discovery
            # payload as idempotent, but never overwrite an existing outcome or
            # silently repurpose an ID for a different opportunity.
            existing_payload = existing.to_dict()
            new_payload = record.to_dict()
            for key in ("discovered_at", "outcome", "outcome_reason", "outcome_date", "actual_return", "actual_hold_days"):
                existing_payload.pop(key, None)
                new_payload.pop(key, None)
            if existing_payload != new_payload:
                raise ValueError(
                    f"opportunity_id {opp_id} is already registered with conflicting discovery content"
                )
            return opp_id

        self._opportunities[opp_id] = record

        sec_id = record.security_id
        self._security_index.setdefault(sec_id, []).append(opp_id)
        self._family_index.setdefault(record.family, []).append(opp_id)
        self._date_index.setdefault(record.discovery_date, []).append(opp_id)
        
        logger.debug(
            f"Registered opportunity {opp_id}: {record.family} | "
            f"{record.security_id} | {record.outcome.value}"
        )
        
        return opp_id
    
    def update_outcome(
        self,
        opportunity_id: UUID,
        outcome: OpportunityOutcome,
        outcome_date: date,
        reason: str = "",
        actual_return: Optional[Decimal] = None,
        actual_hold_days: Optional[int] = None,
    ) -> None:
        """Resolve an opportunity using an explicit, replayable event date."""
        if not isinstance(opportunity_id, UUID):
            raise TypeError("opportunity_id must be a UUID")
        if not isinstance(outcome, OpportunityOutcome) or outcome is OpportunityOutcome.PENDING:
            raise ValueError("outcome must be a terminal OpportunityOutcome")
        if type(outcome_date) is not date:
            raise TypeError("outcome_date must be a datetime.date")
        if not isinstance(reason, str):
            raise TypeError("reason must be a string")
        if actual_return is not None and (
            not isinstance(actual_return, Decimal) or not actual_return.is_finite()
        ):
            raise ValueError("actual_return must be a finite Decimal or None")
        if actual_hold_days is not None and (
            isinstance(actual_hold_days, bool)
            or not isinstance(actual_hold_days, int)
            or actual_hold_days < 0
        ):
            raise ValueError("actual_hold_days must be a non-negative integer or None")
        if opportunity_id not in self._opportunities:
            raise KeyError(f"Opportunity {opportunity_id} not found")

        record = self._opportunities[opportunity_id]
        if record.outcome is not OpportunityOutcome.PENDING:
            raise ValueError(f"opportunity {opportunity_id} already has terminal outcome {record.outcome.value}")
        if outcome_date < record.discovery_date:
            raise ValueError("outcome_date cannot precede discovery_date")

        # Validate first, then publish the terminal transition atomically.
        record.outcome = outcome
        record.outcome_reason = reason
        record.outcome_date = outcome_date
        record.actual_return = actual_return
        record.actual_hold_days = actual_hold_days
    
    def get(self, opportunity_id: UUID) -> Optional[OpportunityRecord]:
        """Get opportunity by ID."""
        return self._opportunities.get(opportunity_id)
    
    def get_by_security(self, security_id: UUID) -> List[OpportunityRecord]:
        """Get all opportunities for a security."""
        ids = self._security_index.get(security_id, [])
        return [self._opportunities[oid] for oid in ids]
    
    def get_by_family(self, family: str) -> List[OpportunityRecord]:
        """Get all opportunities from a family."""
        ids = self._family_index.get(family, [])
        return [self._opportunities[oid] for oid in ids]
    
    def get_by_date(self, disc_date: date) -> List[OpportunityRecord]:
        """Get all opportunities discovered on a date."""
        ids = self._date_index.get(disc_date, [])
        return [self._opportunities[oid] for oid in ids]
    
    def get_by_outcome(self, outcome: OpportunityOutcome) -> List[OpportunityRecord]:
        """Get all opportunities with a specific outcome."""
        return [
            r for r in self._opportunities.values()
            if r.outcome == outcome
        ]
    
    def get_missed_opportunities(self) -> List[OpportunityRecord]:
        """Get all missed/rejected opportunities.
        
        Critical for selection bias analysis.
        """
        missed_outcomes = {
            OpportunityOutcome.REJECTED_RISK,
            OpportunityOutcome.REJECTED_EVALUATION,
            OpportunityOutcome.REJECTED_CAPACITY,
            OpportunityOutcome.MISSED_NO_SIGNAL,
            OpportunityOutcome.MISSED_DATA_GAP
        }
        return [
            r for r in self._opportunities.values()
            if r.outcome in missed_outcomes
        ]
    
    def get_statistics(self) -> Dict:
        """Get registry statistics."""
        by_outcome = {}
        by_family = {}
        
        for record in self._opportunities.values():
            outcome_key = record.outcome.value
            by_outcome[outcome_key] = by_outcome.get(outcome_key, 0) + 1
            
            by_family[record.family] = by_family.get(record.family, 0) + 1
        
        traded = by_outcome.get('traded', 0)
        total = len(self._opportunities)
        
        return {
            'total_opportunities': total,
            'by_outcome': by_outcome,
            'by_family': by_family,
            'trade_rate': traded / total if total > 0 else 0,
            'missed_count': len(self.get_missed_opportunities()),
            'independence_stats': self._dedup.get_statistics()
        }
