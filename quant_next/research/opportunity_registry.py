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
from uuid import UUID, uuid4
from dataclasses import dataclass, field
from enum import Enum
import logging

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
    estimated_capacity: Decimal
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
            'estimated_capacity': str(self.estimated_capacity),
            'estimated_edge': str(self.estimated_edge) if self.estimated_edge else None,
            'confidence_score': self.confidence_score,
            'executability_assessment': self.executability_assessment,
            'circuit_risk': self.circuit_risk,
            'outcome': self.outcome.value,
            'outcome_reason': self.outcome_reason,
            'actual_return': str(self.actual_return) if self.actual_return else None,
            'causal_source_id': str(self.causal_source_id) if self.causal_source_id else None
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
        opp_id = record.opportunity_id
        self._opportunities[opp_id] = record
        
        # Update indexes
        sec_id = record.security_id
        if sec_id not in self._security_index:
            self._security_index[sec_id] = []
        self._security_index[sec_id].append(opp_id)
        
        family = record.family
        if family not in self._family_index:
            self._family_index[family] = []
        self._family_index[family].append(opp_id)
        
        disc_date = record.discovery_date
        if disc_date not in self._date_index:
            self._date_index[disc_date] = []
        self._date_index[disc_date].append(opp_id)
        
        logger.debug(
            f"Registered opportunity {opp_id}: {record.family} | "
            f"{record.security_id} | {record.outcome.value}"
        )
        
        return opp_id
    
    def update_outcome(self, opportunity_id: UUID,
                      outcome: OpportunityOutcome,
                      reason: str = "",
                      actual_return: Optional[Decimal] = None,
                      actual_hold_days: Optional[int] = None) -> None:
        """Update opportunity outcome."""
        if opportunity_id not in self._opportunities:
            raise KeyError(f"Opportunity {opportunity_id} not found")
        
        record = self._opportunities[opportunity_id]
        record.outcome = outcome
        record.outcome_reason = reason
        record.outcome_date = date.today()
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
